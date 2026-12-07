"""热点雷达：免登录多源热榜 + 免登录 X 推文发现 + 采集窗口深度采集（关键词 / 对标博主 / X 列表），支持手动与定时采集。"""
import json
import re
import threading
import time
import uuid

import store
from hotspot import discovery, sources

STATUSES = ('new', 'collecting', 'ready', 'published', 'ignored')
PLATFORMS = {'x': 'X', 'douyin': '抖音', 'weibo': '微博', 'bilibili': 'B站'}
MODES = {'keyword': '关键词', 'account': '对标博主', 'list': 'X 列表'}
RETENTION_DAYS = 14

PRESET_RULE_PACKS = {
    'manju': {
        'id': 'manju',
        'name': '漫剧',
        'rules': [
            {'platform': 'x', 'mode': 'keyword', 'target': '漫剧', 'category': '漫剧', 'min_likes': 50,
             'options': {'video_only': True, 'sort': 'top', 'days': 7, 'lang': 'zh'}},
            {'platform': 'douyin', 'mode': 'keyword', 'target': '漫剧 合集', 'category': '漫剧', 'min_likes': 100,
             'options': {'video_only': True, 'sort': 'top', 'days': 7}},
            {'platform': 'bilibili', 'mode': 'keyword', 'target': '漫剧 全集', 'category': '漫剧', 'min_likes': 0,
             'options': {'video_only': True, 'sort': 'latest'}},
            {'platform': 'weibo', 'mode': 'keyword', 'target': '漫剧', 'category': '漫剧', 'min_likes': 20,
             'options': {'video_only': False, 'sort': 'top'}},
        ],
    },
    'overseas_manju': {
        'id': 'overseas_manju',
        'name': '海外版漫剧',
        'rules': [
            {'platform': 'x', 'mode': 'keyword', 'target': '海外版漫剧', 'category': '海外版漫剧', 'min_likes': 20,
             'options': {'video_only': True, 'sort': 'top', 'days': 7, 'lang': 'zh'}},
            {'platform': 'x', 'mode': 'keyword', 'target': '漫剧 海外版', 'category': '海外版漫剧', 'min_likes': 20,
             'options': {'video_only': True, 'sort': 'latest', 'days': 7, 'lang': 'zh'}},
            {'platform': 'douyin', 'mode': 'keyword', 'target': '海外版漫剧', 'category': '海外版漫剧', 'min_likes': 50,
             'options': {'video_only': True, 'sort': 'top', 'days': 7}},
            {'platform': 'bilibili', 'mode': 'keyword', 'target': '海外版漫剧', 'category': '海外版漫剧', 'min_likes': 0,
             'options': {'video_only': True, 'sort': 'latest'}},
        ],
    },
    'uncensored_manju': {
        'id': 'uncensored_manju',
        'name': '无雾未删减漫剧',
        'rules': [
            {'platform': 'x', 'mode': 'keyword', 'target': '无雾 漫剧', 'category': '无雾未删减漫剧', 'min_likes': 20,
             'options': {'video_only': True, 'sort': 'top', 'days': 7, 'lang': 'zh'}},
            {'platform': 'x', 'mode': 'keyword', 'target': '未删减 漫剧', 'category': '无雾未删减漫剧', 'min_likes': 20,
             'options': {'video_only': True, 'sort': 'latest', 'days': 7, 'lang': 'zh'}},
            {'platform': 'douyin', 'mode': 'keyword', 'target': '无雾漫剧', 'category': '无雾未删减漫剧', 'min_likes': 50,
             'options': {'video_only': True, 'sort': 'top', 'days': 7}},
            {'platform': 'weibo', 'mode': 'keyword', 'target': '未删减 漫剧', 'category': '无雾未删减漫剧', 'min_likes': 10,
             'options': {'video_only': False, 'sort': 'top'}},
        ],
    },
    'chigua': {
        'id': 'chigua',
        'name': '吃瓜',
        'rules': [
            {'platform': 'x', 'mode': 'keyword', 'target': '吃瓜 爆料', 'category': '吃瓜', 'min_likes': 50,
             'options': {'video_only': False, 'sort': 'top', 'days': 3, 'lang': 'zh'}},
            {'platform': 'douyin', 'mode': 'keyword', 'target': '吃瓜 现场', 'category': '吃瓜', 'min_likes': 200,
             'options': {'video_only': True, 'sort': 'top', 'days': 3}},
            {'platform': 'weibo', 'mode': 'keyword', 'target': '吃瓜 实锤', 'category': '吃瓜', 'min_likes': 100,
             'options': {'video_only': False, 'sort': 'top'}},
        ],
    },
    'zhuasan': {
        'id': 'zhuasan',
        'name': '抓三',
        'rules': [
            {'platform': 'x', 'mode': 'keyword', 'target': '抓三 现场', 'category': '抓三', 'min_likes': 20,
             'options': {'video_only': True, 'sort': 'top', 'days': 7, 'lang': 'zh'}},
            {'platform': 'douyin', 'mode': 'keyword', 'target': '抓小三 现场', 'category': '抓三', 'min_likes': 100,
             'options': {'video_only': True, 'sort': 'top', 'days': 7}},
            {'platform': 'weibo', 'mode': 'keyword', 'target': '抓小三', 'category': '抓三', 'min_likes': 50,
             'options': {'video_only': False, 'sort': 'top'}},
        ],
    },
}

job = {'running': False, 'trigger': '', 'started': None, 'finished': None, 'message': '尚未采集。',
       'results': [], 'paused': False, 'new': 0, 'next_auto': None}
busy_profiles = set()
_run_lock = threading.Lock()
_stop = threading.Event()


# ---------- 热点条目与分类 ----------

def is_excluded(text, exclude_words):
    if not exclude_words:
        return False
    lowered = (text or '').lower()
    return any(word and word.lower() in lowered for word in exclude_words)


def classify(text, keywords, exclude=None):
    if exclude and is_excluded(text, exclude):
        return None, ''
    lowered = (text or '').lower()
    for category, words in keywords.items():
        for word in words:
            if word and word.lower() in lowered:
                return category, word
    return None, ''


def save_items(items):
    """去重写入；已存在的条目刷新热度并补齐缺失的作者链接/封面/时长/信号，保留人工状态与资源备注。"""
    now = time.time()
    new = 0
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        for it in items:
            if not it.get('external_id') or not it.get('platform'):
                continue
            signals = it.get('signals') or discovery.detect_resource_signals(
                (it.get('title') or '') + ' ' + (it.get('content') or ''),
                collects=it.get('collects') or 0,
                likes=it.get('likes') or 0,
            )
            sig_json = json.dumps(signals, ensure_ascii=False)
            author_url = it.get('author_url') or ''
            cover_url = it.get('cover_url') or ''
            duration = it.get('duration') or ''
            collects = int(it.get('collects') or 0)
            row = db.execute('SELECT id FROM hotspots WHERE platform=? AND external_id=?',
                             (it['platform'], it['external_id'])).fetchone()
            if row:
                db.execute('''UPDATE hotspots SET likes=?,comments=?,shares=?,collects=MAX(collects,?),views=?,
                              heat=?,hot_rank=?,last_seen=?,
                              title=CASE WHEN ?<>'' THEN ? ELSE title END,
                              author_url=CASE WHEN author_url='' AND ?<>'' THEN ? ELSE author_url END,
                              cover_url=CASE WHEN cover_url='' AND ?<>'' THEN ? ELSE cover_url END,
                              duration=CASE WHEN duration='' AND ?<>'' THEN ? ELSE duration END,
                              signals=CASE WHEN ?<>'[]' THEN ? ELSE signals END
                              WHERE id=?''',
                           (it['likes'], it['comments'], it['shares'], collects, it['views'], it['heat'],
                            it['hot_rank'], now, it['title'], it['title'], author_url, author_url,
                            cover_url, cover_url, duration, duration, sig_json, sig_json, row['id']))
            else:
                db.execute('''INSERT INTO hotspots(platform,source,external_id,category,matched,author,author_url,
                              cover_url,duration,title,content,url,likes,comments,shares,collects,views,heat,
                              hot_rank,has_video,published_at,signals,first_seen,last_seen)
                              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                           (it['platform'], it['source'], it['external_id'], it.get('category') or '其他',
                            it.get('matched', ''), it['author'], author_url, cover_url, duration,
                            it['title'], it['content'], it['url'], it['likes'], it['comments'], it['shares'],
                            collects, it['views'], it['heat'], it['hot_rank'], int(bool(it['has_video'])),
                            it['published_at'], sig_json, now, now))
                new += 1
    return new


def _topic_ngrams(title):
    cleaned = re.sub(r'[^0-9a-zA-Z\u4e00-\u9fff]+', '', str(title or '').lower())
    if len(cleaned) < 4:
        return {cleaned} if len(cleaned) >= 3 else set()
    grams = {cleaned}
    limit = min(len(cleaned) - 3, 24)
    for i in range(limit):
        grams.add(cleaned[i:i + 4])
    return grams


def _attach_resonance(items):
    """识别跨平台共振热点（同一话题出现在 2 个及以上平台）。"""
    index = {}
    item_grams = []
    for item in items:
        grams = _topic_ngrams(item.get('title'))
        item_grams.append(grams)
        plat = item.get('platform') or ''
        for gram in grams:
            bucket = index.setdefault(gram, set())
            bucket.add(plat)
    # 排除出现过于频繁的通用词片段
    gram_freq = {}
    for grams in item_grams:
        for gram in grams:
            gram_freq[gram] = gram_freq.get(gram, 0) + 1
    for item, grams in zip(items, item_grams):
        plat = item.get('platform') or ''
        others = set()
        for gram in grams:
            if gram_freq.get(gram, 0) <= 25:
                plats = index.get(gram)
                if plats and len(plats) > 1:
                    others.update(p for p in plats if p != plat)
        item['cross_platforms'] = sorted(others)


def list_items(limit=1500):
    with store.connect() as db:
        rows = db.execute('SELECT * FROM hotspots ORDER BY last_seen DESC, id DESC LIMIT ?', (limit,)).fetchall()
    items = [dict(row) for row in rows]
    for item in items:
        item['has_video'] = bool(item['has_video'])
        try:
            sigs = json.loads(item.get('signals') or '[]')
            if not isinstance(sigs, list):
                sigs = []
        except Exception:
            sigs = []
        if not sigs:
            sigs = discovery.detect_resource_signals(
                (item.get('title') or '') + ' ' + (item.get('content') or ''),
                collects=item.get('collects') or 0,
                likes=item.get('likes') or 0,
            )
        item['signals'] = sigs
        try:
            ci = json.loads(item.get('comment_insight') or 'null')
            item['comment_insight'] = ci if isinstance(ci, dict) else None
        except Exception:
            item['comment_insight'] = None
    _attach_resonance(items)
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


# ---------- 采集规则与预设包 ----------

def validate_rule_options(raw):
    if raw is None:
        return {'video_only': False, 'sort': 'top', 'days': 0, 'lang': '', 'max_items': 30, 'duration': ''}
    if not isinstance(raw, dict):
        raise ValueError('规则筛选选项格式无效。')
    video_only = raw.get('video_only', False)
    if type(video_only) is not bool:
        raise ValueError('「只要视频」开关格式无效。')
    sort = str(raw.get('sort') or 'top')
    if sort not in ('top', 'latest'):
        raise ValueError('排序方式无效。')
    days = raw.get('days', 0)
    if type(days) is not int or days not in (0, 1, 3, 7):
        raise ValueError('时间范围仅支持不限、1 天、3 天或 7 天。')
    lang = str(raw.get('lang') or '').strip().lower()
    if lang not in ('', 'zh', 'en', 'ja'):
        raise ValueError('语言筛选取值无效。')
    max_items = raw.get('max_items', 30)
    if type(max_items) is not int or max_items not in (15, 30, 50, 80):
        raise ValueError('目标采集条数仅支持 15、30、50 或 80。')
    duration = str(raw.get('duration') or '').strip()
    if duration not in ('', 'under_1m', '1m_5m', 'over_5m'):
        raise ValueError('视频时长筛选取值无效。')
    return {'video_only': video_only, 'sort': sort, 'days': days, 'lang': lang,
            'max_items': max_items, 'duration': duration}


def validate_rule(data):
    if not isinstance(data, dict):
        raise ValueError('规则格式无效。')
    platform, mode = data.get('platform'), data.get('mode')
    if platform not in PLATFORMS or mode not in MODES:
        raise ValueError('请选择有效的平台和规则类型。')
    if mode == 'list' and platform != 'x':
        raise ValueError('只有 X 平台支持列表（List）采集规则。')
    target = str(data.get('target') or '').strip()
    if not 1 <= len(target) <= 200:
        raise ValueError('请填写关键词、博主或 X 列表（最多 200 字）。')
    if mode == 'account':
        from hotspot.browser_collect import douyin_sec_uid, x_handle
        {'x': x_handle, 'douyin': douyin_sec_uid, 'weibo': sources.weibo_uid,
         'bilibili': sources.bilibili_mid}[platform](target)
    elif mode == 'list':
        from hotspot.browser_collect import x_list_id
        x_list_id(target)
    category = str(data.get('category') or '').strip()
    if not 1 <= len(category) <= 20:
        raise ValueError('请填写分类（1–20 字）。')
    min_likes = data.get('min_likes', 0)
    if type(min_likes) is not int or not 0 <= min_likes <= 100_000_000:
        raise ValueError('最低点赞数须为 0 或正整数。')
    enabled = data.get('enabled', True)
    if type(enabled) is not bool:
        raise ValueError('启用开关格式无效。')
    options = validate_rule_options(data.get('options'))
    return dict(platform=platform, mode=mode, target=target, category=category,
                min_likes=min_likes, enabled=enabled, options=options)


def list_rules():
    with store.connect() as db:
        rows = db.execute('SELECT * FROM hotspot_rules ORDER BY created').fetchall()
    rules = [dict(row) for row in rows]
    for rule in rules:
        rule['enabled'] = bool(rule['enabled'])
        try:
            rule['options'] = validate_rule_options(json.loads(rule.get('options') or '{}'))
        except Exception:
            rule['options'] = validate_rule_options(None)
    return rules


def list_preset_packs():
    return [{'id': p['id'], 'name': p['name'], 'count': len(p['rules'])} for p in PRESET_RULE_PACKS.values()]


def import_preset_rules(pack_id='all'):
    if pack_id == 'all':
        packs = list(PRESET_RULE_PACKS.values())
    elif pack_id in PRESET_RULE_PACKS:
        packs = [PRESET_RULE_PACKS[pack_id]]
    else:
        raise ValueError('未知的预设规则包。')
    added, skipped = 0, 0
    for pack in packs:
        for item in pack['rules']:
            try:
                save_rule({**item, 'enabled': True})
                added += 1
            except ValueError as exc:
                if '相同' in str(exc):
                    skipped += 1
                else:
                    raise
    return {'added': added, 'skipped': skipped, 'rules': list_rules()}


def save_rule(data):
    rule = validate_rule(data)
    rule_id = data.get('id')
    opts_json = json.dumps(rule['options'], ensure_ascii=False)
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        if rule_id:
            if not isinstance(rule_id, str) or not re.fullmatch(r'[0-9a-f]{32}', rule_id):
                raise ValueError('规则编号无效。')
            try:
                changed = db.execute('''UPDATE hotspot_rules SET platform=?,mode=?,target=?,category=?,min_likes=?,enabled=?,options=?
                                        WHERE id=?''', (rule['platform'], rule['mode'], rule['target'], rule['category'],
                                                         rule['min_likes'], int(rule['enabled']), opts_json, rule_id)).rowcount
            except Exception:
                raise ValueError('已存在相同平台、类型和目标的规则。') from None
            if not changed:
                raise ValueError('规则不存在或已删除。')
        else:
            if db.execute('SELECT COUNT(*) FROM hotspot_rules').fetchone()[0] >= 100:
                raise ValueError('最多保存 100 条采集规则。')
            rule_id = uuid.uuid4().hex
            try:
                db.execute('''INSERT INTO hotspot_rules(id,platform,mode,target,category,min_likes,enabled,options,created)
                              VALUES(?,?,?,?,?,?,?,?,?)''', (rule_id, rule['platform'], rule['mode'], rule['target'],
                                                              rule['category'], rule['min_likes'], int(rule['enabled']),
                                                              opts_json, time.time()))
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
    rule_id = str(scope.get('rule_id') or '').strip()
    category = str(scope.get('category') or '').strip()
    if rule_id:
        if not re.fullmatch(r'[0-9a-f]{32}', rule_id):
            raise ValueError('规则编号无效。')
        normalized = {'hotlist': False, 'rules': True, 'rule_id': rule_id, 'category': ''}
    else:
        normalized = {
            'hotlist': scope.get('hotlist', True) is not False,
            'rules': scope.get('rules', True) is not False,
            'rule_id': '',
            'category': '' if category in ('', 'all') else category[:20],
        }
    if not normalized['hotlist'] and not normalized['rules']:
        raise ValueError('请至少选择一种采集范围。')
    if not _run_lock.acquire(blocking=False):
        raise ValueError('热点采集正在进行中，请稍候。')
    _stop.clear()
    job.update(running=True, trigger=trigger, started=time.time(), message='正在采集热点…', results=[],
               paused=False, new=0)
    try:
        threading.Thread(target=_run, args=(normalized,), daemon=True).start()
    except Exception:
        job['running'] = False
        _run_lock.release()
        raise


def stop():
    if not job['running']:
        raise ValueError('当前没有进行中的采集。')
    _stop.set()


def _call_hotlist(fetch, proxy, region, socks_upstream):
    try:
        return fetch(proxy, region, socks_upstream)
    except TypeError:
        return fetch(proxy, region)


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
        pid = settings['hotspot_profile']
        socks_upstream = None
        if not proxy and settings.get('hotspot_use_window_proxy', True):
            try:
                socks_upstream = sources.resolve_socks_upstream(pid)
            except Exception:
                socks_upstream = None
        keywords = settings['hotspot_keywords']
        exclude = settings.get('hotspot_exclude_keywords') or []
        keep = settings['hotspot_keep_unmatched']
        need_browser_x_trends = False

        def ingest_hotlist(label, items):
            nonlocal total_new
            kept, excluded_count = [], 0
            for item in items:
                text = item['title'] + ' ' + item['content']
                if is_excluded(text, exclude):
                    excluded_count += 1
                    continue
                category, word = classify(text, keywords)
                if not category:
                    if not keep:
                        continue
                    category, word = '其他', ''
                item['category'], item['matched'] = category, word
                kept.append(item)
            new = save_items(kept)
            total_new += new
            extra = f'，排除噪音 {excluded_count} 条' if excluded_count else ''
            log(f'{label}：抓取 {len(items)} 条，入池 {len(kept)} 条{extra}，新增 {new} 条。')

        if scope['hotlist']:
            for platform, enabled in settings['hotspot_hotlists'].items():
                if not enabled or platform not in sources.HOTLISTS:
                    continue
                _check_stop()
                label, fetch = sources.HOTLISTS[platform]
                try:
                    items = _call_hotlist(fetch, proxy, settings['hotspot_x_region'], socks_upstream)
                    ingest_hotlist(label, items)
                except InterruptedError:
                    raise
                except Exception as exc:
                    if platform == 'x' and pid:
                        need_browser_x_trends = True
                        log(f'{label}免登录接口失败（{sources.short_error(exc)}），将改用采集窗口直采 X 趋势。')
                    else:
                        log(f'{label}采集失败：{sources.short_error(exc)}')

        browser_rules = []

        def handle_rule(rule, items, error, note=''):
            nonlocal total_new
            label = f"{PLATFORMS[rule['platform']]}·{MODES[rule['mode']]}「{rule['target']}」"
            if error:
                _record_rule(rule['id'], error)
                log(f'{label}：{error}')
                return
            opts = rule.get('options') or {}
            kept = []
            for it in items:
                if is_excluded(it['title'] + ' ' + it['content'], exclude):
                    continue
                if opts.get('video_only') and not it.get('has_video'):
                    continue
                if it['source'] != 'hotlist' and it['likes'] < rule['min_likes']:
                    continue
                it['category'], it['matched'] = rule['category'], rule['target']
                kept.append(it)
            new = save_items(kept)
            total_new += new
            prefix = f'{note}·' if note else ''
            summary = f'{prefix}获取 {len(items)} 条，达标 {len(kept)} 条，新增 {new} 条。'
            _record_rule(rule['id'], summary)
            log(f'{label}：{summary}')

        if scope['rules']:
            all_rules = list_rules()
            if scope.get('rule_id'):
                rules = [r for r in all_rules if r['id'] == scope['rule_id']]
                if not rules:
                    log('未找到指定的采集规则。')
            elif scope.get('category'):
                rules = [r for r in all_rules if r['enabled'] and r['category'] == scope['category']]
                if not rules:
                    log(f'赛道「{scope["category"]}」下暂无已启用的采集规则，仅执行热榜筛选。')
            else:
                rules = [rule for rule in all_rules if rule['enabled']]
            for rule in rules:
                _check_stop()
                if rule['platform'] == 'bilibili':
                    try:
                        handle_rule(rule, sources.fetch_bilibili_rule(rule, proxy=proxy), None, note='免登录')
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        handle_rule(rule, [], f'B 站免登录搜索失败（{sources.short_error(exc)}）。')
                    continue
                if rule['platform'] == 'weibo':
                    try:
                        handle_rule(rule, sources.fetch_weibo_rule(rule, proxy=proxy), None, note='免登录')
                        continue
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        if not pid:
                            handle_rule(rule, [], f'免登录接口不可用（{sources.short_error(exc)}），且未设置采集窗口。')
                            continue
                if rule['platform'] == 'x' and not pid:
                    if rule['mode'] == 'list':
                        handle_rule(rule, [], 'X 列表规则需要设置采集窗口。请在「策略与设置 → 热点采集」中指定。')
                    else:
                        try:
                            items = sources.fetch_x_rule_nologin(rule, proxy=proxy, socks_upstream=socks_upstream)
                            handle_rule(rule, items, None, note='免登录')
                        except InterruptedError:
                            raise
                        except Exception as exc:
                            handle_rule(rule, [], f'免登录 X 采集失败（{sources.short_error(exc)}），可配置采集窗口提升成功率。')
                    continue
                browser_rules.append(rule)

            if browser_rules and not pid:
                for rule in browser_rules:
                    handle_rule(rule, [], '未设置采集窗口，已跳过。请在「策略与设置 → 热点采集」中指定。')
                browser_rules = []

        if pid and (browser_rules or need_browser_x_trends):
            from hotspot.browser_collect import run_browser_rules
            try:
                _reserve(pid)
            except ValueError as exc:
                log(str(exc))
            else:
                def on_browser_rule(rule, items, error):
                    if error and rule['platform'] == 'x' and rule['mode'] != 'list' and '未登录' in error:
                        try:
                            fallback_items = sources.fetch_x_rule_nologin(rule, proxy=proxy, socks_upstream=socks_upstream)
                            if fallback_items:
                                handle_rule(rule, fallback_items, None, note='窗口未登录，已自动切免登录')
                                return
                        except Exception:
                            pass
                    handle_rule(rule, items, error)

                def on_x_trends(items, error):
                    if error:
                        log(f'X 趋势（窗口直采）失败：{error}')
                    elif items:
                        ingest_hotlist('X 趋势（窗口直采）', items)
                    else:
                        log('X 趋势（窗口直采）：未解析到趋势条目，请确认采集窗口已登录 X。')

                try:
                    if run_browser_rules(pid, browser_rules, _check_stop, on_browser_rule,
                                         collect_x_trending=need_browser_x_trends, on_x_trends=on_x_trends):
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


def benchmarks(platform='all', category='all', limit=30):
    if platform not in ('all', *PLATFORMS.keys()):
        raise ValueError('平台筛选无效。')
    return {
        'items': discovery.discover_benchmarks(list_items(limit=1500), list_rules(),
                                               platform=platform, category=category or 'all', limit=limit),
    }


def expand_keywords(seed, platforms=None, mode='resource'):
    settings = store.get_settings()
    proxy = settings['hotspot_http_proxy']
    pid = settings['hotspot_profile']
    result = discovery.expand_keywords(seed, platforms=platforms, mode=mode, proxy=proxy, pid=pid)
    existing = {(r['platform'], r['target'].strip().lower()) for r in list_rules() if r['mode'] == 'keyword'}
    for item in result['items']:
        word_low = item['word'].lower()
        item['in_rules'] = [p for p in item['platforms'] if (p, word_low) in existing]
    return result


def inspect_comments(item_id):
    """抓取单条热点的热门评论并分析网盘拉新“求资源/剧名”需求，结果持久化到数据库。"""
    if type(item_id) is not int or item_id <= 0:
        raise ValueError('热点编号无效。')
    with store.connect() as db:
        row = db.execute('SELECT * FROM hotspots WHERE id=?', (item_id,)).fetchone()
    if not row:
        raise ValueError('热点不存在或已被删除。')
    item = dict(row)
    plat, url = item['platform'], item['url']
    settings = store.get_settings()
    proxy = settings['hotspot_http_proxy']
    pid = settings['hotspot_profile']
    comments = None
    via = ''
    if plat == 'bilibili':
        comments = sources.fetch_bilibili_comments(url, proxy=proxy, limit=25)
        via = '免登录接口'
    elif plat == 'weibo':
        try:
            comments = sources.fetch_weibo_comments(url, proxy=proxy, limit=25)
            via = '免登录接口'
        except sources.SourceBlocked:
            if not pid:
                raise ValueError('微博评论接口需要登录，请先在「策略与设置」指定采集窗口。') from None
    if comments is None:
        if not pid:
            raise ValueError(f'{PLATFORMS.get(plat, plat)}查评论需要先在「策略与设置」指定采集窗口。')
        if plat in ('douyin', 'weibo', 'x') and item['source'] == 'hotlist' and '/search' in url:
            raise ValueError('该条是热搜词条而非具体作品，请先通过关键词采集具体作品后再查评论。')
        _reserve(pid)
        try:
            from hotspot.browser_collect import CollectBlocked, collect_item_comments
            try:
                comments = collect_item_comments(pid, plat, url, limit=25)
            except CollectBlocked as exc:
                raise ValueError(str(exc)) from None
            via = '采集窗口'
        finally:
            busy_profiles.discard(pid)

    insight = discovery.analyze_comments(comments)
    insight['via'] = via
    insight['checked_at'] = time.time()
    with store.connect() as db:
        db.execute('UPDATE hotspots SET comment_insight=? WHERE id=?',
                   (json.dumps(insight, ensure_ascii=False), item_id))
    return {'id': item_id, 'title': item['title'], 'platform': plat, 'url': url, 'insight': insight}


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
