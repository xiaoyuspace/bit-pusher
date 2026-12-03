"""热点雷达：免登录热榜 + 采集窗口深度采集（关键词 / 对标博主），支持手动与定时采集。"""
import re
import threading
import time
import uuid

import store
from hotspot import sources

STATUSES = ('new', 'collecting', 'ready', 'published', 'ignored')
PLATFORMS = {'x': 'X', 'douyin': '抖音', 'weibo': '微博'}
MODES = {'keyword': '关键词', 'account': '对标博主'}
RETENTION_DAYS = 14

job = {'running': False, 'trigger': '', 'started': None, 'finished': None, 'message': '尚未采集。',
       'results': [], 'paused': False, 'new': 0, 'next_auto': None}
busy_profiles = set()
_run_lock = threading.Lock()
_stop = threading.Event()


# ---------- 热点条目 ----------

def classify(text, keywords):
    lowered = (text or '').lower()
    for category, words in keywords.items():
        for word in words:
            if word and word.lower() in lowered:
                return category, word
    return None, ''


def save_items(items):
    """去重写入；已存在的条目只刷新热度指标，保留人工状态与资源备注。返回新增数量。"""
    now = time.time()
    new = 0
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        for it in items:
            if not it.get('external_id') or not it.get('platform'):
                continue
            row = db.execute('SELECT id FROM hotspots WHERE platform=? AND external_id=?',
                             (it['platform'], it['external_id'])).fetchone()
            if row:
                db.execute('''UPDATE hotspots SET likes=?,comments=?,shares=?,views=?,heat=?,hot_rank=?,last_seen=?,
                              title=CASE WHEN ?<>'' THEN ? ELSE title END WHERE id=?''',
                           (it['likes'], it['comments'], it['shares'], it['views'], it['heat'], it['hot_rank'], now,
                            it['title'], it['title'], row['id']))
            else:
                db.execute('''INSERT INTO hotspots(platform,source,external_id,category,matched,author,title,content,url,
                              likes,comments,shares,views,heat,hot_rank,has_video,published_at,first_seen,last_seen)
                              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                           (it['platform'], it['source'], it['external_id'], it.get('category') or '其他',
                            it.get('matched', ''), it['author'], it['title'], it['content'], it['url'],
                            it['likes'], it['comments'], it['shares'], it['views'], it['heat'], it['hot_rank'],
                            int(bool(it['has_video'])), it['published_at'], now, now))
                new += 1
    return new


def list_items(limit=1500):
    with store.connect() as db:
        rows = db.execute('SELECT * FROM hotspots ORDER BY last_seen DESC, id DESC LIMIT ?', (limit,)).fetchall()
    items = [dict(row) for row in rows]
    for item in items:
        item['has_video'] = bool(item['has_video'])
    return items


def new_count():
    with store.connect() as db:
        return db.execute("SELECT COUNT(*) FROM hotspots WHERE status='new'").fetchone()[0]


def _check_ids(ids):
    if not isinstance(ids, list) or not 1 <= len(ids) <= 1000 or any(type(i) is not int for i in ids):
        raise ValueError('请选择 1–1000 条热点。')
    return list(dict.fromkeys(ids))


def update_items(ids, status=None, resource_note=None):
    ids = _check_ids(ids)
    sets, values = [], []
    if status is not None:
        if status not in STATUSES:
            raise ValueError('热点状态无效。')
        sets.append('status=?')
        values.append(status)
    if resource_note is not None:
        if len(ids) != 1 or not isinstance(resource_note, str) or len(resource_note) > 2000:
            raise ValueError('资源备注最多 2000 字，且一次只能编辑一条。')
        sets.append('resource_note=?')
        values.append(resource_note.strip())
    if not sets:
        raise ValueError('没有需要更新的内容。')
    with store.connect() as db:
        marks = ','.join('?' * len(ids))
        changed = db.execute(f'UPDATE hotspots SET {",".join(sets)} WHERE id IN ({marks})', (*values, *ids)).rowcount
    return changed


def delete_items(ids):
    ids = _check_ids(ids)
    with store.connect() as db:
        marks = ','.join('?' * len(ids))
        return db.execute(f'DELETE FROM hotspots WHERE id IN ({marks})', ids).rowcount


def prune():
    cutoff = time.time() - RETENTION_DAYS * 86400
    with store.connect() as db:
        db.execute("DELETE FROM hotspots WHERE status IN ('new','ignored') AND last_seen < ?", (cutoff,))


# ---------- 采集规则 ----------

def validate_rule(data):
    if not isinstance(data, dict):
        raise ValueError('规则格式无效。')
    platform, mode = data.get('platform'), data.get('mode')
    if platform not in PLATFORMS or mode not in MODES:
        raise ValueError('请选择有效的平台和规则类型。')
    target = str(data.get('target') or '').strip()
    if not 1 <= len(target) <= 200:
        raise ValueError('请填写关键词或博主（最多 200 字）。')
    if mode == 'account':
        from hotspot.browser_collect import douyin_sec_uid, x_handle
        {'x': x_handle, 'douyin': douyin_sec_uid, 'weibo': sources.weibo_uid}[platform](target)
    category = str(data.get('category') or '').strip()
    if not 1 <= len(category) <= 20:
        raise ValueError('请填写分类（1–20 字）。')
    min_likes = data.get('min_likes', 0)
    if type(min_likes) is not int or not 0 <= min_likes <= 100_000_000:
        raise ValueError('最低点赞数须为 0 或正整数。')
    enabled = data.get('enabled', True)
    if type(enabled) is not bool:
        raise ValueError('启用开关格式无效。')
    return dict(platform=platform, mode=mode, target=target, category=category, min_likes=min_likes, enabled=enabled)


def list_rules():
    with store.connect() as db:
        rows = db.execute('SELECT * FROM hotspot_rules ORDER BY created').fetchall()
    rules = [dict(row) for row in rows]
    for rule in rules:
        rule['enabled'] = bool(rule['enabled'])
    return rules


def save_rule(data):
    rule = validate_rule(data)
    rule_id = data.get('id')
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        if rule_id:
            if not isinstance(rule_id, str) or not re.fullmatch(r'[0-9a-f]{32}', rule_id):
                raise ValueError('规则编号无效。')
            try:
                changed = db.execute('''UPDATE hotspot_rules SET platform=?,mode=?,target=?,category=?,min_likes=?,enabled=?
                                        WHERE id=?''', (rule['platform'], rule['mode'], rule['target'], rule['category'],
                                                         rule['min_likes'], int(rule['enabled']), rule_id)).rowcount
            except Exception:
                raise ValueError('已存在相同平台、类型和目标的规则。') from None
            if not changed:
                raise ValueError('规则不存在或已删除。')
        else:
            if db.execute('SELECT COUNT(*) FROM hotspot_rules').fetchone()[0] >= 100:
                raise ValueError('最多保存 100 条采集规则。')
            rule_id = uuid.uuid4().hex
            try:
                db.execute('''INSERT INTO hotspot_rules(id,platform,mode,target,category,min_likes,enabled,created)
                              VALUES(?,?,?,?,?,?,?,?)''', (rule_id, rule['platform'], rule['mode'], rule['target'],
                                                          rule['category'], rule['min_likes'], int(rule['enabled']),
                                                          time.time()))
            except Exception:
                raise ValueError('已存在相同平台、类型和目标的规则。') from None
    return rule_id


def delete_rule(rule_id):
    if not isinstance(rule_id, str) or not re.fullmatch(r'[0-9a-f]{32}', rule_id):
        raise ValueError('规则编号无效。')
    with store.connect() as db:
        if not db.execute('DELETE FROM hotspot_rules WHERE id=?', (rule_id,)).rowcount:
            raise ValueError('规则不存在或已删除。')


def _record_rule(rule_id, result):
    with store.connect() as db:
        db.execute('UPDATE hotspot_rules SET last_run=?, last_result=? WHERE id=?', (time.time(), result[:300], rule_id))


# ---------- 采集任务 ----------

def _check_stop():
    if _stop.is_set():
        raise InterruptedError('采集已停止。')


def _reserve(pid):
    from worker import publisher
    import window_manager as wm

    with publisher.lock:
        if pid in publisher.reserved_profiles():
            raise ValueError('采集窗口正被发布队列占用，本轮跳过深度采集。')
        if wm.operation_lock.locked() and (wm.managed_profiles is None or pid in wm.managed_profiles):
            raise ValueError('采集窗口正在进行窗口管理操作，本轮跳过深度采集。')
        busy_profiles.add(pid)


def start(trigger='manual', scope=None):
    scope = scope if isinstance(scope, dict) else {}
    scope = {'hotlist': scope.get('hotlist', True) is not False, 'rules': scope.get('rules', True) is not False}
    if not scope['hotlist'] and not scope['rules']:
        raise ValueError('请至少选择一种采集范围。')
    if not _run_lock.acquire(blocking=False):
        raise ValueError('热点采集正在进行中，请稍候。')
    _stop.clear()
    job.update(running=True, trigger=trigger, started=time.time(), message='正在采集热点…', results=[],
               paused=False, new=0)
    try:
        threading.Thread(target=_run, args=(scope,), daemon=True).start()
    except Exception:
        job['running'] = False
        _run_lock.release()
        raise


def stop():
    if not job['running']:
        raise ValueError('当前没有进行中的采集。')
    _stop.set()


def _run(scope):
    results = []

    def log(message):
        results.append(message)
        job['results'] = results[-60:]
        job['message'] = message

    total_new = 0
    try:
        settings = store.get_settings()
        proxy = settings['hotspot_http_proxy']
        keywords = settings['hotspot_keywords']
        keep = settings['hotspot_keep_unmatched']
        if scope['hotlist']:
            for platform, enabled in settings['hotspot_hotlists'].items():
                if not enabled:
                    continue
                _check_stop()
                label, fetch = sources.HOTLISTS[platform]
                try:
                    items = fetch(proxy, settings['hotspot_x_region'])
                    kept = []
                    for item in items:
                        category, word = classify(item['title'] + ' ' + item['content'], keywords)
                        if not category:
                            if not keep:
                                continue
                            category, word = '其他', ''
                        item['category'], item['matched'] = category, word
                        kept.append(item)
                    new = save_items(kept)
                    total_new += new
                    log(f'{label}：抓取 {len(items)} 条，命中分类 {len(kept)} 条，新增 {new} 条。')
                except InterruptedError:
                    raise
                except Exception as exc:
                    log(f'{label}采集失败：{sources.short_error(exc)}')

        if scope['rules']:
            rules = [rule for rule in list_rules() if rule['enabled']]
            pid = settings['hotspot_profile']
            browser_rules = []

            def handle(rule, items, error):
                nonlocal total_new
                label = f"{PLATFORMS[rule['platform']]}·{MODES[rule['mode']]}「{rule['target']}」"
                if error:
                    _record_rule(rule['id'], error)
                    log(f'{label}：{error}')
                    return
                kept = [it for it in items if it['likes'] >= rule['min_likes'] or it['source'] == 'hotlist']
                for item in kept:
                    item['category'], item['matched'] = rule['category'], rule['target']
                new = save_items(kept)
                total_new += new
                summary = f'获取 {len(items)} 条，达标 {len(kept)} 条，新增 {new} 条。'
                _record_rule(rule['id'], summary)
                log(f'{label}：{summary}')

            for rule in rules:
                _check_stop()
                if rule['platform'] == 'weibo':
                    try:
                        handle(rule, sources.fetch_weibo_rule(rule, proxy=proxy), None)
                        continue
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        if not pid:
                            handle(rule, [], f'免登录接口不可用（{sources.short_error(exc)}），且未设置采集窗口。')
                            continue
                browser_rules.append(rule)

            if browser_rules and not pid:
                for rule in browser_rules:
                    handle(rule, [], '未设置采集窗口，已跳过。请在「策略与设置 → 热点采集」中指定。')
            elif browser_rules:
                from hotspot.browser_collect import run_browser_rules
                try:
                    _reserve(pid)
                except ValueError as exc:
                    log(str(exc))
                else:
                    try:
                        if run_browser_rules(pid, browser_rules, _check_stop, handle):
                            job['paused'] = True
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        log(f'采集窗口无法打开：{sources.short_error(exc)}')
                    finally:
                        busy_profiles.discard(pid)
        prune()
        job['new'] = total_new
        summary = f'采集完成 · 新增 {total_new} 条热点。'
        if job['paused']:
            summary = f'已暂停 · 新增 {total_new} 条。抖音需要人工验证，请在采集窗口完成后重新采集。'
        log(summary)
    except InterruptedError:
        job['new'] = total_new
        log(f'采集已停止 · 已新增 {total_new} 条。')
    except Exception as exc:
        log(f'采集异常：{sources.short_error(exc)}')
    finally:
        job.update(running=False, finished=time.time())
        _run_lock.release()


def scheduler_loop():
    """后台定时采集：启用后约 2 分钟首次运行，之后按设置的间隔重复。"""
    next_run = time.time() + 120
    while True:
        time.sleep(20)
        try:
            settings = store.get_settings()
            if not settings['hotspot_auto']:
                next_run = time.time() + 120
                job['next_auto'] = None
                continue
            job['next_auto'] = next_run
            if time.time() >= next_run and not job['running']:
                try:
                    start('auto')
                except ValueError:
                    pass
                next_run = time.time() + settings['hotspot_interval'] * 60
                job['next_auto'] = next_run
        except Exception:
            pass
