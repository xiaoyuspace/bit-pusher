import hashlib
import json
import re
import shutil
import sqlite3
import time
import uuid
from contextlib import contextmanager, nullcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data'
DB = DATA / 'publisher.sqlite3'


@contextmanager
def connect():
    DATA.mkdir(exist_ok=True)
    db = sqlite3.connect(DB, timeout=20)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def init():
    with connect() as db:
        db.executescript('''PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY,profile_id TEXT,profile_name TEXT,
          handle TEXT,text TEXT,video TEXT,file_hash TEXT,fingerprint TEXT UNIQUE,state TEXT,
          message TEXT,url TEXT DEFAULT '',created REAL,updated REAL);
        CREATE TABLE IF NOT EXISTS published_fingerprints(fingerprint TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS logs(id INTEGER PRIMARY KEY,task_id TEXT,time REAL,message TEXT);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL,updated REAL);
        CREATE TABLE IF NOT EXISTS presets(id TEXT PRIMARY KEY,platform TEXT NOT NULL,name TEXT NOT NULL,
          data TEXT NOT NULL,updated REAL,UNIQUE(platform,name));
        CREATE TABLE IF NOT EXISTS local_profiles(id TEXT PRIMARY KEY,seq INTEGER UNIQUE NOT NULL,name TEXT NOT NULL,
          remark TEXT NOT NULL DEFAULT '',proxy TEXT NOT NULL DEFAULT '',fingerprint TEXT NOT NULL,
          startup_url TEXT NOT NULL DEFAULT 'https://x.com/home',os_pid INTEGER,debug_port INTEGER,bridge_port INTEGER,
          created REAL,updated REAL);
        CREATE TABLE IF NOT EXISTS hotspot_rules(id TEXT PRIMARY KEY,platform TEXT NOT NULL,mode TEXT NOT NULL,
          target TEXT NOT NULL,category TEXT NOT NULL,min_likes INTEGER NOT NULL DEFAULT 0,enabled INTEGER NOT NULL DEFAULT 1,
          options TEXT NOT NULL DEFAULT '{}',last_run REAL,last_result TEXT NOT NULL DEFAULT '',created REAL,
          UNIQUE(platform,mode,target));
        CREATE TABLE IF NOT EXISTS hotspots(id INTEGER PRIMARY KEY AUTOINCREMENT,platform TEXT NOT NULL,source TEXT NOT NULL,
          external_id TEXT NOT NULL,category TEXT NOT NULL DEFAULT '其他',matched TEXT NOT NULL DEFAULT '',
          author TEXT NOT NULL DEFAULT '',author_url TEXT NOT NULL DEFAULT '',cover_url TEXT NOT NULL DEFAULT '',
          duration TEXT NOT NULL DEFAULT '',title TEXT NOT NULL DEFAULT '',content TEXT NOT NULL DEFAULT '',
          url TEXT NOT NULL DEFAULT '',likes INTEGER NOT NULL DEFAULT 0,comments INTEGER NOT NULL DEFAULT 0,
          shares INTEGER NOT NULL DEFAULT 0,collects INTEGER NOT NULL DEFAULT 0,views INTEGER NOT NULL DEFAULT 0,
          heat INTEGER NOT NULL DEFAULT 0,hot_rank INTEGER NOT NULL DEFAULT 0,has_video INTEGER NOT NULL DEFAULT 0,
          published_at TEXT NOT NULL DEFAULT '',signals TEXT NOT NULL DEFAULT '[]',comment_insight TEXT NOT NULL DEFAULT '',
          first_seen REAL,last_seen REAL,status TEXT NOT NULL DEFAULT 'new',resource_note TEXT NOT NULL DEFAULT '',
          UNIQUE(platform,external_id));
        ''')
        columns = {r['name'] for r in db.execute('PRAGMA table_info(tasks)')}
        if 'platform' not in columns:
            db.execute("ALTER TABLE tasks ADD COLUMN platform TEXT NOT NULL DEFAULT 'x'")
        if 'bili_tags' not in columns:
            db.execute("ALTER TABLE tasks ADD COLUMN bili_tags TEXT NOT NULL DEFAULT ''")
        if 'bili_options' not in columns:
            db.execute("ALTER TABLE tasks ADD COLUMN bili_options TEXT NOT NULL DEFAULT '{}'")
        rule_columns = {r['name'] for r in db.execute('PRAGMA table_info(hotspot_rules)')}
        if 'options' not in rule_columns:
            db.execute("ALTER TABLE hotspot_rules ADD COLUMN options TEXT NOT NULL DEFAULT '{}'")
        hot_columns = {r['name'] for r in db.execute('PRAGMA table_info(hotspots)')}
        for col, ddl in (
            ('author_url', "TEXT NOT NULL DEFAULT ''"),
            ('cover_url', "TEXT NOT NULL DEFAULT ''"),
            ('duration', "TEXT NOT NULL DEFAULT ''"),
            ('collects', 'INTEGER NOT NULL DEFAULT 0'),
            ('signals', "TEXT NOT NULL DEFAULT '[]'"),
            ('comment_insight', "TEXT NOT NULL DEFAULT ''"),
        ):
            if col not in hot_columns:
                db.execute(f'ALTER TABLE hotspots ADD COLUMN {col} {ddl}')
        db.execute("UPDATE tasks SET state='unknown',message='服务在提交期间中断；请核实账号时间线，禁止自动重试。' WHERE state='submitting'")
        db.execute("UPDATE tasks SET state='failed',message='服务中断，任务未提交。检查后可重新排队。' WHERE state IN ('preparing','uploading')")
        db.execute("UPDATE tasks SET state='draft',message='服务重启后已恢复草稿，请重新选择执行。' WHERE state='queued'")


def file_hash(path):
    path = Path(path).expanduser()
    if not path.is_absolute() or not path.is_file():
        raise ValueError('视频路径必须是存在的本地文件完整路径。')
    if path.suffix.lower() not in ('.mp4', '.mov', '.webm'):
        raise ValueError('请选择 MP4、MOV 或 WebM 视频。')
    if path.stat().st_size == 0:
        raise ValueError('视频文件为空。')
    digest = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            digest.update(chunk)
    return str(path.resolve()), digest.hexdigest()


def fingerprint(profile, text, digest):
    return hashlib.sha256(json.dumps([profile, text, digest], ensure_ascii=False).encode()).hexdigest()


def failed_archive(task_id):
    if not re.fullmatch(r'[0-9a-f]{32}', task_id):
        raise ValueError('失败任务编号无效。')
    parent = DATA.resolve() / 'failed'
    target = parent / task_id
    if target.resolve() != target:
        raise ValueError('失败归档路径无效。')
    return target


def archived_video(task):
    if not task['video']:
        return None
    try:
        path = failed_archive(task['id']) / Path(task['video']).name
        return path if path.resolve() == path and path.is_file() else None
    except (ValueError, OSError):
        return None


def reassign_failed(task_id, profile_id, profile_name):
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        task = db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
        if not task or task['platform'] != 'x' or task['state'] not in ('failed', 'blocked') or task['url']:
            raise ValueError('只可重新分配未发布的失败或受阻任务。')
        archive = archived_video(task)
        if not archive:
            raise ValueError('失败归档中找不到视频。')
        video, digest = file_hash(archive)
        if digest != task['file_hash']:
            raise ValueError('归档视频与原任务不一致。')
        fp = fingerprint(profile_id, task['text'], digest)
        if db.execute('SELECT 1 FROM published_fingerprints WHERE fingerprint=?', (fp,)).fetchone():
            raise ValueError('目标窗口曾提交过相同文案和视频。')
        now = time.time()
        message = '已重新分配，等待使用失败归档发帖。'
        try:
            db.execute('''UPDATE tasks SET profile_id=?,profile_name=?,video=?,fingerprint=?,
                          state='queued',message=?,updated=? WHERE id=?''',
                       (profile_id, profile_name, video, fp, message, now, task_id))
        except sqlite3.IntegrityError:
            raise ValueError('目标窗口已有相同文案和视频的任务。') from None
        db.execute('INSERT INTO logs(task_id,time,message) VALUES(?,?,?)', (task_id, now, message))


def create_task(data, db=None, *, platform='x', tags=''):
    handle = ''  # Retained column for compatibility with existing task databases.
    text = str(data.get('text', '')).strip()
    if not text or len(text) > 25000:
        raise ValueError('请填写文案，最大 25,000 字符；实际长度限制由 X 页面判断。')
    profile = str(data.get('profile_id', ''))
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', profile):
        raise ValueError('请选择浏览器窗口。')
    source = str(data.get('video', '')).strip().strip('"')
    video, digest = file_hash(source) if source else ('', '')
    fp = fingerprint(profile if platform == 'x' else 'bilibili:' + profile, text, digest)
    task_id, now = uuid.uuid4().hex, time.time()
    with (connect() if db is None else nullcontext(db)) as db:
        try:
            options = data.get('bili_options', {}) if platform == 'bilibili' else {}
            inserted = db.execute('''INSERT INTO tasks(id,profile_id,profile_name,handle,text,video,file_hash,fingerprint,state,message,created,updated,platform,bili_tags,bili_options)
                SELECT ?,?,?,?,?,?,?,?,?,?,?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM published_fingerprints WHERE fingerprint=?)''',
                (task_id,profile,str(data.get('profile_name', profile))[:150],handle,text,video,digest,fp,'draft','任务已保存，等待执行。',now,now,platform,tags,json.dumps(options, ensure_ascii=False),fp))
            if not inserted.rowcount:
                raise ValueError('此窗口曾提交过相同文案和视频，原任务记录已删除。')
        except sqlite3.IntegrityError:
            raise ValueError('该窗口已有相同文案和视频的任务，请使用原任务，避免重复发布。')
    return task_id


def tasks():
    with connect() as db:
        rows = [dict(r) for r in db.execute('SELECT * FROM tasks ORDER BY created DESC')]
    for task in rows:
        task['can_reassign'] = (
            task['platform'] == 'x' and task['state'] in ('failed', 'blocked') and not task['url'] and bool(archived_video(task))
        )
    return rows


def get(task_id):
    with connect() as db:
        row = db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
        if not row:
            raise ValueError('任务不存在。')
        return dict(row)


def update(task_id, state, message, url=''):
    with connect() as db:
        db.execute('UPDATE tasks SET state=?,message=?,url=CASE WHEN ?="" THEN url ELSE ? END,updated=? WHERE id=?', (state,message,url,url,time.time(),task_id))
        db.execute('INSERT INTO logs(task_id,time,message) VALUES(?,?,?)', (task_id,time.time(),message))
    if state in ('failed', 'blocked'):
        archive_failed(task_id)
    elif state == 'success':
        task = get(task_id)
        if task['url'] and Path(task['video']).parent == DATA.resolve() / 'failed' / task_id:
            try:
                target = failed_archive(task_id)
                if target.is_dir():
                    shutil.rmtree(target)
            except (OSError, ValueError):
                with connect() as db:
                    db.execute("UPDATE tasks SET message=message || ' 失败归档清理未完成。' WHERE id=?", (task_id,))


def enqueue(ids):
    if not isinstance(ids,list) or not ids:
        raise ValueError('请勾选要执行的任务。')
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        for tid in dict.fromkeys(ids):
            row = db.execute('SELECT state FROM tasks WHERE id=?', (tid,)).fetchone()
            if not row or row['state'] not in ('draft','failed','cancelled','blocked'):
                raise ValueError('只可执行草稿、已取消或提交前失败及受阻的任务。结果待核实任务不能重发。')
            db.execute("UPDATE tasks SET state='queued',message='已排队，等待执行。',updated=? WHERE id=?", (time.time(),tid))


def claim():
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute("SELECT * FROM tasks WHERE state='queued' ORDER BY created LIMIT 1").fetchone()
        if not row:
            return None
        db.execute("UPDATE tasks SET state='preparing',message='准备打开窗口',updated=? WHERE id=?", (time.time(),row['id']))
        return dict(row)


def delete_tasks(ids, current=None):
    if not isinstance(ids,list) or not ids or any(not isinstance(i,str) for i in ids):
        raise ValueError('请选择要删除的任务。')
    ids = list(dict.fromkeys(ids))
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        for tid in ids:
            row = db.execute('SELECT state,fingerprint FROM tasks WHERE id=?',(tid,)).fetchone()
            if tid == current or not row or row['state'] not in ('draft','success','failed','blocked','cancelled','unknown'):
                raise ValueError('所选任务已变更，或仍在排队、执行。请刷新后重新选择。')
            if row['state'] in ('success', 'unknown'):
                db.execute('INSERT OR IGNORE INTO published_fingerprints VALUES (?)',(row['fingerprint'],))
            db.execute('DELETE FROM logs WHERE task_id=?',(tid,))
            db.execute('DELETE FROM tasks WHERE id=?',(tid,))
    return len(ids)


def cancel_queued():
    with connect() as db:
        db.execute("UPDATE tasks SET state='cancelled',message='已停止排队。',updated=? WHERE state='queued'", (time.time(),))


def resolve(task_id, url):
    from platforms import get_adapter

    task = get(task_id)
    get_adapter(task['platform']).validate_url(url)
    if task['state'] != 'unknown':
        raise ValueError('仅待核实任务可以手动确认。')
    update(task_id, 'success', '用户已人工核实发布成功。', url)


DEFAULT_HOTSPOT_KEYWORDS = {
    '无雾未删减漫剧': ['无雾', '未删减', '无删减', '去圣光', '无圣光', '无修', '无修版', '完整版', '删减片段', '加长版'],
    '海外版漫剧': ['海外版漫剧', '海外版', '海外漫剧', '国际版', '外网漫剧', '海外短剧', '韩漫', '生肉', '英字'],
    '抓三': ['抓三', '抓小三', '原配', '小三', '捉奸', '正宫', '手撕小三', '街头抓三', '现场抓三', '第三者'],
    '漫剧': ['漫剧', '短剧', '动漫', '国漫', '动态漫', '漫画', '番剧', '动画', '全集', '合集'],
    '吃瓜': ['吃瓜', '塌房', '官宣', '离婚', '出轨', '恋情', '曝光', '实锤', '翻车', '黑料', '爆料', '热议', '回应', '反转'],
}

DEFAULT_HOTSPOT_EXCLUDE = ['招聘', '股市', 'A股', '基金', '天气预报', '气象']

DEFAULT_SETTINGS = {
    'humanize_pace': 'standard',
    'queue_cooldown': True,
    'x_pre_browse': True,
    'chrome_path': '',
    'hotspot_auto': False,
    'hotspot_interval': 60,
    'hotspot_profile': '',
    'hotspot_http_proxy': '',
    'hotspot_use_window_proxy': True,
    'hotspot_hotlists': {'weibo': True, 'douyin': True, 'bilibili': True, 'x': True},
    'hotspot_x_region': 'taiwan',
    'hotspot_keywords': DEFAULT_HOTSPOT_KEYWORDS,
    'hotspot_exclude_keywords': DEFAULT_HOTSPOT_EXCLUDE,
    'hotspot_keep_unmatched': True,
}

PRESET_LIMITS = {
    'bilibili': {
        'statement': 80, 'category': 100, 'source': 200, 'tags': 400,
        'description': 2000, 'folder': 500, 'cover_folder': 500, 'title_file': 500,
    },
    'x': {
        'mode': 20, 'folder': 500, 'text_file': 500, 'template': 25000, 'pasted_text': 25000,
    },
}


def _v_bool(label):
    def check(value):
        if type(value) is not bool:
            raise ValueError(f'{label}开关格式无效。')
        return value
    return check


def _v_choice(label, choices):
    def check(value):
        if value not in choices:
            raise ValueError(f'{label}取值无效。')
        return value
    return check


def _v_int(label, low, high):
    def check(value):
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f'{label}须为 {low}–{high} 的整数。')
        return value
    return check


def _v_chrome_path(value):
    if not isinstance(value, str) or len(value) > 500:
        raise ValueError('Chrome 路径格式无效。')
    value = value.strip().strip('"')
    if value:
        path = Path(value)
        if not path.is_absolute() or path.name.lower() != 'chrome.exe' or not path.is_file():
            raise ValueError('请填写本机存在的 chrome.exe 完整路径，或留空自动检测。')
    return value


def _v_profile(value):
    if not isinstance(value, str) or (value and not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', value)):
        raise ValueError('采集窗口编号无效。')
    return value


def _v_http_proxy(value):
    if not isinstance(value, str) or len(value) > 300:
        raise ValueError('HTTP 代理格式无效。')
    value = value.strip()
    if value and not re.fullmatch(r'https?://(?:[^\s:@/]+(?::[^\s@/]*)?@)?[A-Za-z0-9.\-]+(?::\d{1,5})?/?', value):
        raise ValueError('HTTP 代理格式应为 http://127.0.0.1:7890。')
    return value


def _v_hotlists(value):
    keys = ('weibo', 'douyin', 'bilibili', 'x')
    if not isinstance(value, dict) or any(k not in keys or type(v) is not bool for k, v in value.items()):
        raise ValueError('热榜开关格式无效。')
    return {key: value.get(key, False) for key in keys}


def _v_exclude_keywords(value):
    if not isinstance(value, list) or len(value) > 80:
        raise ValueError('排除关键词最多设置 80 个。')
    items = []
    for word in value:
        if not isinstance(word, str) or not 1 <= len(word.strip()) <= 30:
            raise ValueError('每个排除关键词长度为 1–30 字。')
        cleaned = word.strip()
        if cleaned not in items:
            items.append(cleaned)
    return items


def _v_region(value):
    if not isinstance(value, str) or (value and not re.fullmatch(r'[a-z][a-z-]{1,39}', value)):
        raise ValueError('X 趋势地区格式无效。')
    return value


def _v_keywords(value):
    if not isinstance(value, dict) or not 1 <= len(value) <= 12:
        raise ValueError('请保留 1–12 个热点分类。')
    cleaned = {}
    for name, words in value.items():
        name = str(name).strip()
        if not 1 <= len(name) <= 20 or re.search(r'[:：,，\n]', name):
            raise ValueError('分类名长度为 1–20 字，且不能包含冒号或逗号。')
        if not isinstance(words, list) or not 1 <= len(words) <= 60:
            raise ValueError(f'分类「{name}」需要 1–60 个关键词。')
        items = []
        for word in words:
            if not isinstance(word, str) or not 1 <= len(word.strip()) <= 20:
                raise ValueError(f'分类「{name}」的关键词长度为 1–20 字。')
            if word.strip() not in items:
                items.append(word.strip())
        cleaned[name] = items
    return cleaned


SETTING_VALIDATORS = {
    'humanize_pace': _v_choice('拟人配速', ('standard', 'fast')),
    'queue_cooldown': _v_bool('队列冷却'),
    'x_pre_browse': _v_bool('X 发前轻浏览'),
    'chrome_path': _v_chrome_path,
    'hotspot_auto': _v_bool('定时采集'),
    'hotspot_interval': _v_int('采集间隔（分钟）', 15, 720),
    'hotspot_profile': _v_profile,
    'hotspot_http_proxy': _v_http_proxy,
    'hotspot_use_window_proxy': _v_bool('借用窗口代理'),
    'hotspot_hotlists': _v_hotlists,
    'hotspot_x_region': _v_region,
    'hotspot_keywords': _v_keywords,
    'hotspot_exclude_keywords': _v_exclude_keywords,
    'hotspot_keep_unmatched': _v_bool('保留未命中热榜'),
}


def get_settings():
    import copy

    result = copy.deepcopy(DEFAULT_SETTINGS)
    with connect() as db:
        rows = db.execute('SELECT key, value FROM settings').fetchall()
    for row in rows:
        validator = SETTING_VALIDATORS.get(row['key'])
        if not validator:
            continue
        try:
            result[row['key']] = validator(json.loads(row['value']))
        except (ValueError, TypeError):
            pass
    return result


def update_settings(patch):
    if not isinstance(patch, dict) or not patch:
        raise ValueError('配置格式无效。')
    current = get_settings()
    for key, value in patch.items():
        validator = SETTING_VALIDATORS.get(key)
        if not validator:
            raise ValueError(f'未知配置项：{key}')
        current[key] = validator(value)
    now = time.time()
    with connect() as db:
        db.executemany(
            'INSERT OR REPLACE INTO settings(key,value,updated) VALUES(?,?,?)',
            [(k, json.dumps(v, ensure_ascii=False), now) for k, v in current.items()],
        )
    return current


def list_presets(platform=None):
    with connect() as db:
        if platform:
            rows = db.execute(
                'SELECT id,platform,name,data,updated FROM presets WHERE platform=? ORDER BY updated DESC',
                (platform,),
            ).fetchall()
        else:
            rows = db.execute(
                'SELECT id,platform,name,data,updated FROM presets ORDER BY updated DESC'
            ).fetchall()
    items = []
    for row in rows:
        try:
            payload = json.loads(row['data'])
        except ValueError:
            payload = {}
        items.append({
            'id': row['id'],
            'platform': row['platform'],
            'name': row['name'],
            'data': payload,
            'updated': row['updated'],
        })
    return items


def save_preset(platform, name, data):
    if platform not in PRESET_LIMITS:
        raise ValueError('不支持为该平台保存预设模板。')
    title = str(name or '').strip()
    if not 1 <= len(title) <= 50:
        raise ValueError('预设名称长度为 1–50 个字符。')
    if not isinstance(data, dict):
        raise ValueError('预设内容无效。')
    cleaned = {}
    for key, limit in PRESET_LIMITS[platform].items():
        value = data.get(key, '')
        if not isinstance(value, str):
            raise ValueError(f'预设字段「{key}」格式无效。')
        if len(value) > limit:
            raise ValueError(f'预设字段「{key}」超过最大长度限制。')
        cleaned[key] = value.strip() if key not in ('template', 'pasted_text', 'description') else value
    if platform == 'x' and cleaned.get('mode') not in ('', 'video', 'text'):
        raise ValueError('X 预设模式无效。')
    now = time.time()
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        existing = db.execute(
            'SELECT id FROM presets WHERE platform=? AND name=?', (platform, title)
        ).fetchone()
        if existing:
            pid = existing['id']
            db.execute(
                'UPDATE presets SET data=?, updated=? WHERE id=?',
                (json.dumps(cleaned, ensure_ascii=False), now, pid),
            )
        else:
            count = db.execute('SELECT COUNT(*) FROM presets').fetchone()[0]
            if count >= 50:
                raise ValueError('最多保存 50 条发布预设，请先删除不常用的预设。')
            pid = uuid.uuid4().hex
            db.execute(
                'INSERT INTO presets(id,platform,name,data,updated) VALUES(?,?,?,?,?)',
                (pid, platform, title, json.dumps(cleaned, ensure_ascii=False), now),
            )
    return {'id': pid, 'platform': platform, 'name': title, 'data': cleaned, 'updated': now}


def delete_preset(preset_id):
    if not isinstance(preset_id, str) or not re.fullmatch(r'[0-9a-f]{32}', preset_id):
        raise ValueError('预设编号无效。')
    with connect() as db:
        deleted = db.execute('DELETE FROM presets WHERE id=?', (preset_id,)).rowcount
    if not deleted:
        raise ValueError('该预设不存在或已被删除。')
    return True


def archive_failed(task_id):
    task = get(task_id)
    try:
        target = failed_archive(task_id)
        target.mkdir(parents=True, exist_ok=True)
        (target / '文案.txt').write_text(task['text'], encoding='utf-8-sig')
        (target / '失败原因.txt').write_text(task['profile_name'] + '\n' + task['message'], encoding='utf-8-sig')
        (target / '任务.json').write_text(json.dumps(task, ensure_ascii=False, indent=2), encoding='utf-8')
        if not task['video']:
            return
        source = Path(task['video'])
        destination = target / source.name
        if source.is_file() and (not destination.exists() or destination.stat().st_size != source.stat().st_size):
            temporary = target / (source.name + '.copying')
            shutil.copy2(source, temporary)
            temporary.replace(destination)
        elif not source.is_file():
            raise FileNotFoundError('原视频已不存在')
        if task['platform'] == 'bilibili':
            cover = json.loads(task['bili_options']).get('cover')
            if cover:
                from bilibili import checked_cover_bytes
                image = checked_cover_bytes(cover)
                destination = target / Path(cover['path']).name
                temporary = destination.with_suffix(destination.suffix + '.copying')
                temporary.write_bytes(image)
                temporary.replace(destination)
    except Exception as exc:
        with connect() as db:
            db.execute('UPDATE tasks SET message=message || ? WHERE id=?', ('；失败素材归档未完成：' + str(exc)[:200], task_id))
