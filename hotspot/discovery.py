"""热点深度挖掘：拉新资源信号识别、评论需求分析、对标同行自动发现与下拉联想拓词。"""
import re
import time

from hotspot import sources

# ---------- 网盘拉新资源需求信号 ----------

RESOURCE_SIGNAL_RULES = (
    ('完整/未删减', re.compile(r'无雾|未删减|无删减|完整版|加长版|原画|去雾|原版|导演剪辑', re.I)),
    ('全集/合集', re.compile(r'全集|合集|全套|打包|大合集|完结|连载|海外版|合辑|一口气看完', re.I)),
    ('网盘/引流', re.compile(r'网盘|夸克|百度云|百度网盘|迅雷|阿里云盘|提取码|自取|置顶|评论区|链接|主页', re.I)),
    ('吃瓜/现场', re.compile(r'实锤|原视频|完整视频|现场|聊天记录|曝光|塌房|抓小三|抓三|pdf', re.I)),
)

COMMENT_DEMAND_RE = re.compile(
    r'求资源|求链接|求发|求分享|求片名|求剧名|求名字|叫什么|啥名|什么剧|什么动漫|什么漫剧|'
    r'在哪看|哪里看|怎么看|怎么找|有资源|有没有资源|完整版|未删减|无删减|无雾|原视频|'
    r'网盘|夸克|提取码|发我|私我|私信|踢我|蹲一个|蹲资源|蹲链接|指路|求指路',
    re.I,
)

# 排除系统榜单名称，防止被误当作对标同行
SYSTEM_AUTHORS = {
    '', '微博热搜', '微博文娱', '抖音热榜', '抖音上升热点', 'X 趋势', 'X 趋势（窗口）',
    'B站热门', 'B站热搜', 'B站动画榜', 'B站影视榜',
}

RESOURCE_SUFFIXES = ('', ' ', '全集', '合集', '未删减', '完整版', '海外', '推荐', '现场', '无雾')
PINYIN_INITIALS = tuple('bcdfghjklmnpqrstwxyz')


def detect_resource_signals(text, collects=0, likes=0):
    """识别网盘拉新强信号标签，返回去重后的短标签列表。"""
    raw = str(text or '')
    tags = []
    for label, pattern in RESOURCE_SIGNAL_RULES:
        if pattern.search(raw):
            tags.append(label)
    collects_n = int(collects or 0)
    likes_n = int(likes or 0)
    if collects_n >= 200 or (collects_n >= 30 and likes_n > 0 and collects_n / likes_n >= 0.3):
        tags.append('高收藏')
    return tags[:4]


def analyze_comments(comments):
    """分析热门评论中的「求资源/问剧名/求完整版」需求强度。"""
    cleaned = []
    demand_hits = []
    for row in comments or []:
        content = str(row.get('content') or '').strip()
        if not content:
            continue
        matched = COMMENT_DEMAND_RE.findall(content)
        entry = {
            'author': str(row.get('author') or '')[:60],
            'content': content[:300],
            'likes': int(row.get('likes') or 0),
            'is_demand': bool(matched),
            'matched': list(dict.fromkeys(m.lower() for m in matched))[:3],
        }
        cleaned.append(entry)
        if entry['is_demand']:
            demand_hits.append(entry)
    total = len(cleaned)
    demand_count = len(demand_hits)
    ratio = round(demand_count / total * 100) if total else 0
    if demand_count >= 5 or (total >= 6 and ratio >= 30):
        level = '强需求'
    elif demand_count >= 2 or (total >= 5 and ratio >= 15):
        level = '中需求'
    elif demand_count == 1:
        level = '有信号'
    else:
        level = '需求弱'
    summary = f'{level} · {demand_count}/{total} 条热评在找资源（{ratio}%）' if total else '未抓到有效评论'
    # 优先把求资源评论置顶，再按点赞降序
    demand_hits.sort(key=lambda c: c['likes'], reverse=True)
    others = [c for c in cleaned if not c['is_demand']]
    others.sort(key=lambda c: c['likes'], reverse=True)
    return {
        'total': total,
        'demand_count': demand_count,
        'ratio': ratio,
        'level': level,
        'summary': summary,
        'samples': (demand_hits + others)[:20],
    }


# ---------- 对标同行自动发现 ----------

def _extract_monitor_target(platform, author, author_url):
    """尽量把作者信息解析为可直接写入 hotspot_rules 的标准目标。"""
    url = str(author_url or '').strip()
    name = str(author or '').strip()
    if platform == 'x':
        for candidate in (url, name):
            m = re.search(r'(?:(?:x|twitter)\.com/|^@)([A-Za-z0-9_]{1,15})(?:$|[/?#])', candidate)
            if m and m.group(1).lower() not in ('i', 'home', 'search', 'explore'):
                return '@' + m.group(1)
        return ''
    if platform == 'douyin':
        m = re.search(r'(MS4wLj[A-Za-z0-9_\-]{10,200})', url)
        return f'https://www.douyin.com/user/{m.group(1)}' if m else ''
    if platform == 'bilibili':
        m = re.search(r'space\.bilibili\.com/(\d{1,16})', url)
        return m.group(1) if m else ''
    if platform == 'weibo':
        m = re.search(r'weibo\.com/(?:u/)?(\d{5,12})', url)
        return m.group(1) if m else ''
    return ''


def _normalize_monitored_keys(rules):
    keys = set()
    for rule in rules or []:
        if rule.get('mode') != 'account':
            continue
        plat = rule.get('platform') or ''
        target = str(rule.get('target') or '').strip()
        resolved = _extract_monitor_target(plat, target, target) or target
        keys.add((plat, resolved.lower()))
    return keys


def discover_benchmarks(items, rules=None, platform='all', category='all', limit=30):
    """基于热点池聚合同行账号，发现高频稳定产出与高爆款密度的对标博主。"""
    monitored = _normalize_monitored_keys(rules)
    groups = {}
    for item in items or []:
        if item.get('source') == 'hotlist' and item.get('platform') != 'bilibili':
            continue
        plat = item.get('platform') or ''
        if platform != 'all' and plat != platform:
            continue
        if category != 'all' and item.get('category') != category:
            continue
        author = str(item.get('author') or '').strip()
        if not author or author in SYSTEM_AUTHORS:
            continue
        # B站热门作者常带"（分区名）"，清洗后用于展示和聚合
        clean_author = re.sub(r'（[^）]{1,12}）$', '', author).strip() or author
        author_url = str(item.get('author_url') or '').strip()
        key = (plat, (author_url or clean_author).lower())
        bucket = groups.get(key)
        if not bucket:
            bucket = {
                'platform': plat,
                'author': clean_author,
                'author_url': author_url,
                'categories': {},
                'items': [],
            }
            groups[key] = bucket
        elif not bucket['author_url'] and author_url:
            bucket['author_url'] = author_url
        cat = item.get('category') or '其他'
        bucket['categories'][cat] = bucket['categories'].get(cat, 0) + 1
        bucket['items'].append(item)

    candidates = []
    for bucket in groups.values():
        rows = sorted(
            bucket['items'],
            key=lambda x: int(x.get('likes') or 0) + int(x.get('collects') or 0) * 2 + int(x.get('shares') or 0) * 3,
            reverse=True,
        )
        count = len(rows)
        likes_list = [int(r.get('likes') or 0) for r in rows]
        collects_list = [int(r.get('collects') or 0) for r in rows]
        max_likes = max(likes_list, default=0)
        avg_likes = round(sum(likes_list) / count) if count else 0
        avg_collects = round(sum(collects_list) / count) if count else 0
        signal_hits = sum(1 for r in rows if r.get('signals'))
        # 至少上榜 2 次，或单篇高赞（>= 300）且带视频/资源信号，才值得推荐对标
        if count < 2 and max_likes < 300 and signal_hits == 0:
            continue

        if count >= 3 and avg_likes >= 100:
            tag = '多篇稳定'
            reason = f'命中 {count} 条内容，均赞 {avg_likes}，适合持续跟踪同赛道产出。'
        elif count >= 2 and signal_hits >= 1:
            tag = '垂直资源号'
            reason = f'命中 {count} 条且含拉新资源信号，疑似同行/资源聚合号。'
        elif max_likes >= 1000:
            tag = '单篇爆款'
            reason = f'最高赞 {max_likes}，单条爆款潜力强，可拆解选题与标题。'
        elif count >= 2:
            tag = '高频出现'
            reason = f'在当前热点池重复出现 {count} 次，建议观察其主页更新频率。'
        else:
            tag = '资源观察'
            reason = f'含网盘拉新资源特征（最高赞 {max_likes}），可点主页复核。'

        top_category = max(bucket['categories'].items(), key=lambda kv: kv[1])[0]
        monitor_target = _extract_monitor_target(bucket['platform'], bucket['author'], bucket['author_url'])
        already = bool(monitor_target and (bucket['platform'], monitor_target.lower()) in monitored)
        score = count * 100_000 + signal_hits * 30_000 + min(max_likes, 99_999) + avg_collects * 2
        candidates.append({
            'platform': bucket['platform'],
            'author': bucket['author'],
            'author_url': bucket['author_url'],
            'category': top_category,
            'count': count,
            'max_likes': max_likes,
            'avg_likes': avg_likes,
            'avg_collects': avg_collects,
            'signal_hits': signal_hits,
            'tag': tag,
            'reason': reason,
            'monitor_target': monitor_target,
            'already_monitored': already,
            'score': score,
            'top_items': [
                {
                    'id': r.get('id'),
                    'title': r.get('title') or '',
                    'url': r.get('url') or '',
                    'likes': int(r.get('likes') or 0),
                    'collects': int(r.get('collects') or 0),
                    'published_at': r.get('published_at') or '',
                }
                for r in rows[:3]
            ],
        })

    candidates.sort(key=lambda c: c['score'], reverse=True)
    return candidates[:limit]


# ---------- 下拉联想拓词 ----------

def expand_keywords(seed, platforms=None, mode='resource', proxy='', pid=''):
    """通过平台下拉搜索联想裂变长尾词，挖出用户正在搜的新剧名/瓜名/资源词。"""
    seed = str(seed or '').strip()
    if not 1 <= len(seed) <= 40:
        raise ValueError('请输入 1–40 字的种子词（例如：漫剧、无雾、吃瓜、抓三）。')
    allowed = ('douyin', 'web', 'bilibili', 'weibo')
    targets = [p for p in (platforms or list(allowed)) if p in allowed]
    if not targets:
        raise ValueError('请至少选择一个拓词平台（抖音 / 全网 / B 站 / 微博）。')
    if mode not in ('resource', 'az'):
        raise ValueError('拓词模式无效。')

    suffixes = RESOURCE_SUFFIXES if mode == 'resource' else ('',) + PINYIN_INITIALS[:12]
    queries = []
    for suf in suffixes:
        q = (seed + suf) if suf in ('', ' ') else f'{seed} {suf}'
        if q not in queries:
            queries.append(q)

    fetchers = {
        'douyin': sources.fetch_douyin_suggest,
        'web': sources.fetch_web_suggest,
        'bilibili': sources.fetch_bilibili_suggest,
        'weibo': sources.fetch_weibo_suggest,
    }

    word_map = {}
    platform_stats = {}
    need_douyin_browser = False

    def record(word, plat, source_query):
        cleaned = re.sub(r'\s+', ' ', str(word or '').strip())
        if not cleaned or len(cleaned) < 2 or len(cleaned) > 60:
            return
        if cleaned.lower() == seed.lower():
            return
        key = cleaned.lower()
        entry = word_map.get(key)
        if not entry:
            entry = {
                'word': cleaned,
                'platforms': [],
                'hits': 0,
                'signals': detect_resource_signals(cleaned),
                'from_query': source_query,
            }
            word_map[key] = entry
        if plat not in entry['platforms']:
            entry['platforms'].append(plat)
        entry['hits'] += 1

    for plat in targets:
        fetcher = fetchers[plat]
        found = 0
        errors = 0
        for q in queries:
            try:
                words = fetcher(q, proxy=proxy)
                for w in words:
                    record(w, plat, q)
                    found += 1
            except Exception:
                errors += 1
            time.sleep(0.08)
        if plat == 'douyin' and found == 0 and pid:
            need_douyin_browser = True
        platform_stats[plat] = {'found': found, 'errors': errors, 'via': 'nologin'}

    # 抖音免登录接口若空且用户配置了采集窗口，自动切采集窗口读取搜索框原生下拉建议
    if need_douyin_browser:
        try:
            from hotspot.browser_collect import collect_douyin_suggestions
            browser_words = collect_douyin_suggestions(pid, seed, suffixes=suffixes[:6])
            for q, words in browser_words:
                for w in words:
                    record(w, 'douyin', q)
            platform_stats['douyin'] = {
                'found': sum(len(ws) for _, ws in browser_words),
                'errors': 0,
                'via': 'window',
            }
        except Exception as exc:
            platform_stats['douyin']['error_msg'] = str(exc)[:120]

    items = list(word_map.values())
    items.sort(key=lambda x: (len(x['platforms']), len(x['signals']), x['hits']), reverse=True)
    return {
        'seed': seed,
        'mode': mode,
        'total': len(items),
        'stats': platform_stats,
        'items': items[:120],
    }
