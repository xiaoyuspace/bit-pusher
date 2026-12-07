"""免登录多源公开数据引擎：微博（热搜+文娱）、抖音（热榜+上升）、B站（热门+热搜+分区+搜索）、X（多源趋势+搜索引擎/FxTwitter 免登录推文发现）。

参考 DailyHotApi / TrendRadar / x-tweet-fetcher 思路，全部使用 Python 标准库实现：
- 无 HTTP 代理时可自动借用本机已配置窗口的 SOCKS5 代理访问 X 与境外源；
- 单一接口失败时自动降级到备用数据源。
"""
from datetime import datetime
import gzip
import html
import http.client
import http.cookiejar
import json
import re
import ssl
import struct
import time
import urllib.error
import urllib.parse
import urllib.request

from drivers.proxy_bridge import connect_upstream, encode_domain

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36')
LIMIT = 5_000_000


class SourceBlocked(Exception):
    """数据源要求登录或访客验证，需要改用采集窗口。"""


def safe_http_url(value):
    text = str(value or '').strip()
    if text.startswith('//'):
        text = 'https:' + text
    if re.match(r'^https?://[^\s<>"\']+$', text, re.I):
        return text[:1000]
    return ''


def fmt_duration(seconds):
    try:
        total = int(float(seconds))
    except (TypeError, ValueError):
        return ''
    if total <= 0:
        return ''
    if total >= 3600:
        return f'{total // 3600}:{(total % 3600) // 60:02d}:{total % 60:02d}'
    return f'{total // 60}:{total % 60:02d}'


def make_item(**fields):
    item = {
        'platform': '', 'source': 'hotlist', 'external_id': '', 'category': '', 'matched': '',
        'author': '', 'author_url': '', 'cover_url': '', 'duration': '',
        'title': '', 'content': '', 'url': '', 'likes': 0, 'comments': 0,
        'shares': 0, 'collects': 0, 'views': 0, 'heat': 0, 'hot_rank': 0,
        'has_video': False, 'published_at': '', 'signals': [], 'comment_insight': '',
    }
    item.update(fields)
    item['title'] = str(item['title'] or '').strip()[:300]
    item['content'] = str(item['content'] or '').strip()[:4000]
    item['author'] = str(item['author'] or '').strip()[:100]
    item['author_url'] = safe_http_url(item.get('author_url'))
    item['cover_url'] = safe_http_url(item.get('cover_url'))
    item['duration'] = str(item.get('duration') or '').strip()[:20]
    item['external_id'] = str(item['external_id'])[:200]
    if not isinstance(item.get('signals'), list):
        item['signals'] = []
    return item


def to_int(value):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value or '').strip().replace(',', '')
    match = re.match(r'([0-9]+(?:\.[0-9]+)?)\s*([万亿wWkKmM]?)', text)
    if not match:
        return 0
    number = float(match.group(1))
    unit = match.group(2).lower()
    scale = {'万': 1e4, 'w': 1e4, '亿': 1e8, 'k': 1e3, 'm': 1e6}.get(unit, 1)
    return int(number * scale)


def strip_html(text):
    text = re.sub(r'<br\s*/?>', '\n', str(text or ''), flags=re.I)
    return html.unescape(re.sub(r'<[^>]+>', '', text)).strip()


# ---------- HTTP / SOCKS5 传输层 ----------

class _SocksHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port=None, upstream=None, **kwargs):
        super().__init__(host, port=port, **kwargs)
        self._upstream = upstream

    def connect(self):
        port = int(self.port or 80)
        sock = connect_upstream(self._upstream, 3, encode_domain(self.host), struct.pack('>H', port),
                                timeout=self.timeout or 15)
        sock.settimeout(self.timeout or 15)
        self.sock = sock


class _SocksHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port=None, upstream=None, **kwargs):
        super().__init__(host, port=port, **kwargs)
        self._upstream = upstream

    def connect(self):
        port = int(self.port or 443)
        raw = connect_upstream(self._upstream, 3, encode_domain(self.host), struct.pack('>H', port),
                               timeout=self.timeout or 15)
        raw.settimeout(self.timeout or 15)
        ctx = self._context if getattr(self, '_context', None) else ssl.create_default_context()
        self.sock = ctx.wrap_socket(raw, server_hostname=self.host)


class _SocksHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, upstream):
        super().__init__()
        self._upstream = upstream

    def http_open(self, req):
        return self.do_open(lambda host, **kw: _SocksHTTPConnection(host, upstream=self._upstream, **kw), req)


class _SocksHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, upstream):
        super().__init__(context=ssl.create_default_context())
        self._upstream = upstream

    def https_open(self, req):
        return self.do_open(lambda host, **kw: _SocksHTTPSConnection(host, upstream=self._upstream, **kw), req,
                            context=self._context)


def resolve_socks_upstream(preferred_pid=''):
    """从本机已保存窗口的 SOCKS5 代理中解析一个上游代理（优先使用采集窗口）。"""
    import drivers
    import store
    import window_manager as wm

    def lookup(pid):
        if not pid:
            return None
        if drivers.is_local(pid):
            try:
                return drivers.LOCAL.proxy_of(pid)
            except Exception:
                return None
        wm.init()
        with store.connect() as db:
            row = db.execute('SELECT line FROM window_proxies WHERE id=?', (pid,)).fetchone()
        if row:
            parts = row['line'].split('|')
            if len(parts) >= 4 and parts[0].strip() and parts[1].isdigit():
                return parts[0].strip(), int(parts[1]), parts[2], parts[3]
        return None

    found = lookup(preferred_pid)
    if found:
        return found
    wm.init()
    with store.connect() as db:
        for row in db.execute("SELECT proxy FROM local_profiles WHERE proxy<>'' ORDER BY seq"):
            try:
                p = json.loads(row['proxy'])
                if p.get('host') and p.get('port'):
                    return p['host'], int(p['port']), p.get('username') or '', p.get('password') or ''
            except Exception:
                continue
        for row in db.execute('SELECT line FROM window_proxies'):
            parts = row['line'].split('|')
            if len(parts) >= 4 and parts[0].strip() and parts[1].isdigit():
                return parts[0].strip(), int(parts[1]), parts[2], parts[3]
    return None


def opener(proxy='', jar=None, socks_upstream=None):
    if proxy:
        handlers = [urllib.request.ProxyHandler({'http': proxy, 'https': proxy})]
    elif socks_upstream:
        handlers = [urllib.request.ProxyHandler({}), _SocksHTTPHandler(socks_upstream), _SocksHTTPSHandler(socks_upstream)]
    else:
        handlers = [urllib.request.ProxyHandler({})]
    if jar is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(jar))
    return urllib.request.build_opener(*handlers)


def read(op, url, headers=None, timeout=15):
    request = urllib.request.Request(url, headers={
        'User-Agent': UA, 'Accept': 'application/json, text/plain, */*',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8', **(headers or {}),
    })
    with op.open(request, timeout=timeout) as response:
        data = response.read(LIMIT + 1)
        if response.headers.get('Content-Encoding') == 'gzip':
            data = gzip.decompress(data)
    if len(data) > LIMIT:
        raise ValueError('响应过大')
    return data


# ---------- 微博（热搜主榜 + 移动端兜底 + 文娱榜） ----------

def parse_weibo_mobile_hot(data, author='微博热搜'):
    items, seen = [], set()
    rank = 0
    for card in (data.get('data') or {}).get('cards') or []:
        for row in card.get('card_group') or []:
            word = str(row.get('desc') or '').strip()
            if not word or word in seen or row.get('promotion'):
                continue
            seen.add(word)
            rank += 1
            extra = str(row.get('desc_extr') or '')
            items.append(make_item(
                platform='weibo', external_id='hot:' + word, author=author, title=word,
                content=str(row.get('icon_desc') or ''),
                url='https://s.weibo.com/weibo?q=' + urllib.parse.quote('#' + word + '#'),
                heat=to_int(extra), hot_rank=rank,
            ))
    return items


def fetch_weibo_hot(proxy=''):
    op = opener(proxy)
    items, seen = [], set()
    try:
        data = json.loads(read(op, 'https://weibo.com/ajax/side/hotSearch', {'Referer': 'https://weibo.com/'}))
        for index, row in enumerate((data.get('data') or {}).get('realtime') or [], 1):
            if row.get('is_ad') or row.get('topic_ad'):
                continue
            word = str(row.get('word') or row.get('note') or '').strip()
            if not word or word in seen:
                continue
            seen.add(word)
            items.append(make_item(
                platform='weibo', external_id='hot:' + word, author='微博热搜', title=word,
                content=str(row.get('label_name') or row.get('icon_desc') or ''),
                url='https://s.weibo.com/weibo?q=' + urllib.parse.quote('#' + word + '#'),
                heat=to_int(row.get('num')), hot_rank=index,
            ))
    except Exception:
        pass
    if not items:
        mobile_url = ('https://m.weibo.cn/api/container/getIndex?'
                      'containerid=106003type%3D25%26t%3D3%26disable_hot%3D1%26filter_type%3Drealtimehot')
        data = json.loads(read(op, mobile_url, {'Referer': 'https://m.weibo.cn/', 'MWeibo-Pwa': '1'}))
        for item in parse_weibo_mobile_hot(data, '微博热搜'):
            if item['title'] not in seen:
                seen.add(item['title'])
                items.append(item)
    # 顺带抓取微博文娱榜（吃瓜/短剧/影视主力）
    try:
        ent_url = ('https://m.weibo.cn/api/container/getIndex?'
                   'containerid=106003type%3D25%26t%3D3%26disable_hot%3D1%26filter_type%3Dent')
        ent_data = json.loads(read(op, ent_url, {'Referer': 'https://m.weibo.cn/', 'MWeibo-Pwa': '1'}, timeout=10))
        for item in parse_weibo_mobile_hot(ent_data, '微博文娱'):
            if item['title'] not in seen:
                seen.add(item['title'])
                items.append(item)
    except Exception:
        pass
    if not items:
        raise ValueError('微博热搜返回为空')
    return items


# ---------- 抖音（热榜 + 实时上升热点 + 备用接口） ----------

def parse_douyin_hot_data(data):
    payload = data.get('data') if isinstance(data.get('data'), dict) else data
    items, seen = [], set()
    for field, author in (('word_list', '抖音热榜'), ('trending_list', '抖音上升热点')):
        for index, row in enumerate((payload.get(field)) or [], 1):
            word = str(row.get('word') or '').strip()
            if not word:
                continue
            sentence = str(row.get('sentence_id') or '')
            ext_id = 'hot:' + (sentence or word)
            if ext_id in seen:
                continue
            seen.add(ext_id)
            items.append(make_item(
                platform='douyin', external_id=ext_id, author=author, title=word,
                url=(f'https://www.douyin.com/hot/{sentence}' if sentence
                     else 'https://www.douyin.com/search/' + urllib.parse.quote(word)),
                heat=to_int(row.get('hot_value')), hot_rank=index,
            ))
    return items


def fetch_douyin_hot(proxy=''):
    jar = http.cookiejar.CookieJar()
    op = opener(proxy, jar)
    try:
        read(op, 'https://www.douyin.com/passport/general/login_guiding_strategy/?aid=6383',
             {'Referer': 'https://www.douyin.com/'}, timeout=10)
    except Exception:
        pass
    items = []
    primary = ('https://www.douyin.com/aweme/v1/web/hot/search/list/?device_platform=webapp&aid=6383'
               '&channel=channel_pc_web&detail_list=1')
    try:
        items = parse_douyin_hot_data(json.loads(read(op, primary, {'Referer': 'https://www.douyin.com/'})))
    except Exception:
        pass
    if not items:
        fallback = 'https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/word/'
        items = parse_douyin_hot_data(json.loads(read(op, fallback, {'Referer': 'https://www.iesdouyin.com/'})))
    if not items:
        raise ValueError('抖音热榜返回为空')
    return items


# ---------- B 站（全站热门 + 热搜 + 动画/影视分区 + 免登录搜索） ----------

def parse_bilibili_popular(data, author_prefix='B站热门', source='hotlist'):
    items, seen = [], set()
    rows = (data.get('data') or {}).get('list') or []
    for index, row in enumerate(rows, 1):
        bvid = str(row.get('bvid') or '').strip()
        title = strip_html(row.get('title'))
        if not bvid or not title or bvid in seen:
            continue
        seen.add(bvid)
        stat = row.get('stat') or {}
        owner_obj = row.get('owner') or {}
        owner = owner_obj.get('name') or ''
        mid = str(owner_obj.get('mid') or '').strip()
        tname = str(row.get('tname') or '').strip()
        desc = str(row.get('desc') or '').strip()
        pub = row.get('pubdate')
        published = datetime.fromtimestamp(int(pub)).strftime('%Y-%m-%d %H:%M') if str(pub).isdigit() else ''
        views = to_int(stat.get('view'))
        items.append(make_item(
            platform='bilibili', source=source, external_id='bv:' + bvid,
            author=(f'{owner}（{tname}）' if owner and tname else (owner or author_prefix)),
            author_url=(f'https://space.bilibili.com/{mid}' if mid.isdigit() else ''),
            cover_url=row.get('pic') or '',
            duration=fmt_duration(row.get('duration')),
            title=title, content=desc[:400], url=f'https://www.bilibili.com/video/{bvid}',
            likes=to_int(stat.get('like')), comments=to_int(stat.get('reply')),
            shares=to_int(stat.get('share')), collects=to_int(stat.get('favorite')),
            views=views, heat=views, hot_rank=index,
            has_video=True, published_at=published,
        ))
    return items


def parse_bilibili_hotword(data):
    items, seen = [], set()
    for index, row in enumerate(data.get('list') or [], 1):
        word = str(row.get('show_name') or row.get('keyword') or '').strip()
        if not word or word in seen:
            continue
        seen.add(word)
        items.append(make_item(
            platform='bilibili', source='hotlist', external_id='bhot:' + word,
            author='B站热搜', title=word,
            url='https://search.bilibili.com/all?keyword=' + urllib.parse.quote(word),
            heat=to_int(row.get('heat_score') or (100 - index) * 10000), hot_rank=index,
        ))
    return items


def fetch_bilibili_hot(proxy=''):
    op = opener(proxy)
    headers = {'Referer': 'https://www.bilibili.com/'}
    items, seen = [], set()

    def merge(batch):
        for item in batch:
            if item['external_id'] not in seen:
                seen.add(item['external_id'])
                items.append(item)

    try:
        popular = json.loads(read(op, 'https://api.bilibili.com/x/web-interface/popular?ps=30&pn=1', headers))
        merge(parse_bilibili_popular(popular, 'B站热门'))
    except Exception:
        pass
    try:
        hotword = json.loads(read(op, 'https://s.search.bilibili.com/main/hotword', headers, timeout=10))
        merge(parse_bilibili_hotword(hotword))
    except Exception:
        pass
    # 动画(1)与影视(181)分区热门（漫剧/影视未删减主力）
    for rid, tag in ((1, 'B站动画榜'), (181, 'B站影视榜')):
        try:
            rank_data = json.loads(read(op, f'https://api.bilibili.com/x/web-interface/ranking/v2?rid={rid}&type=all',
                                        headers, timeout=10))
            merge(parse_bilibili_popular(rank_data, tag)[:15])
        except Exception:
            pass
    if not items:
        raise ValueError('B 站热门返回为空')
    return items


def bilibili_mid(target):
    match = re.search(r'(?:space\.bilibili\.com/|^)(\d{1,16})(?:\b|/|$|\?)', target.strip())
    if not match:
        raise ValueError('B 站 UP 主请填写数字 UID 或空间链接（space.bilibili.com/12345）。')
    return match.group(1)


def parse_bilibili_search(data, rule):
    if not isinstance(data, dict) or data.get('code') != 0:
        raise SourceBlocked('B 站搜索接口暂时受限')
    items, seen = [], set()
    for row in (data.get('data') or {}).get('result') or []:
        bvid = str(row.get('bvid') or '').strip()
        title = strip_html(row.get('title'))
        if not bvid or not title or bvid in seen:
            continue
        seen.add(bvid)
        pub = row.get('pubdate')
        published = datetime.fromtimestamp(int(pub)).strftime('%Y-%m-%d %H:%M') if str(pub).isdigit() else ''
        views = to_int(row.get('play'))
        mid = str(row.get('mid') or '').strip()
        items.append(make_item(
            platform='bilibili', source=rule['mode'], external_id='bv:' + bvid,
            author=str(row.get('author') or ''),
            author_url=(f'https://space.bilibili.com/{mid}' if mid.isdigit() else ''),
            cover_url=row.get('pic') or '',
            duration=str(row.get('duration') or ''),
            title=title,
            content=strip_html(row.get('description'))[:400],
            url=f'https://www.bilibili.com/video/{bvid}',
            likes=to_int(row.get('like') or row.get('favorites')),
            comments=to_int(row.get('review')), shares=0,
            collects=to_int(row.get('favorites')), views=views, heat=views,
            has_video=True, published_at=published,
        ))
    return items


def fetch_bilibili_rule(rule, proxy=''):
    jar = http.cookiejar.CookieJar()
    op = opener(proxy, jar)
    try:
        read(op, 'https://www.bilibili.com/', {'Accept': 'text/html'}, timeout=10)
    except Exception:
        pass
    options = rule.get('options') or {}
    order = 'pubdate' if options.get('sort') == 'latest' else 'click'
    keyword = rule['target'] if rule['mode'] == 'keyword' else bilibili_mid(rule['target'])
    params = {'search_type': 'video', 'keyword': keyword, 'order': order, 'page': 1}
    url = 'https://api.bilibili.com/x/web-interface/search/type?' + urllib.parse.urlencode(params)
    data = json.loads(read(op, url, {'Referer': 'https://search.bilibili.com/'}))
    items = parse_bilibili_search(data, rule)
    if rule['mode'] == 'account':
        mid = bilibili_mid(rule['target'])
        rows = (data.get('data') or {}).get('result') or []
        allowed = {str(r.get('bvid')) for r in rows if str(r.get('mid') or '') == mid}
        if allowed:
            items = [it for it in items if it['external_id'] in {'bv:' + b for b in allowed}]
    return items


# ---------- X（多源免登录趋势 + 搜索引擎/FxTwitter 免登录推文发现） ----------

def parse_trends24(text, region=''):
    block = re.search(r'<ol[^>]*class="[^"]*trend-card__list[^"]*"[^>]*>(.*?)</ol>', text, re.S)
    if not block:
        return []
    items, seen = [], set()
    for index, li in enumerate(re.findall(r'<li[^>]*>(.*?)</li>', block.group(1), re.S), 1):
        anchor = re.search(r'<a[^>]*>(.*?)</a>', li, re.S)
        if not anchor:
            continue
        name = strip_html(anchor.group(1))
        if not name or name in seen:
            continue
        seen.add(name)
        count = re.search(r'data-count="(\d+)"', li)
        if not count:
            count_span = re.search(r'<span[^>]*class="[^"]*tweet-count[^"]*"[^>]*>(.*?)</span>', li, re.S)
            heat = to_int(strip_html(count_span.group(1))) if count_span else 0
        else:
            heat = int(count.group(1))
        items.append(make_item(
            platform='x', external_id=f'trend:{region or "worldwide"}:{name}', author='X 趋势', title=name,
            url='https://x.com/search?' + urllib.parse.urlencode({'q': name, 'src': 'trend_click'}),
            heat=heat, hot_rank=index,
        ))
    return items


def parse_getdaytrends(text, region=''):
    tbody = re.search(r'<table[^>]*class="[^"]*trends[^"]*"[^>]*>(.*?)</table>', text, re.S)
    scope = tbody.group(1) if tbody else text
    items, seen = [], set()
    for index, match in enumerate(re.finditer(
        r'<a[^>]*class="[^"]*string[^"]*"[^>]*>(.*?)</a>(?:.*?<span[^>]*class="[^"]*desc[^"]*"[^>]*>(.*?)</span>)?',
        scope, re.S,
    ), 1):
        name = strip_html(match.group(1))
        if not name or name in seen:
            continue
        seen.add(name)
        desc = strip_html(match.group(2) or '')
        heat_match = re.search(r'([0-9.,]+\s*[kKmM万亿]?)', desc)
        items.append(make_item(
            platform='x', external_id=f'trend:{region or "worldwide"}:{name}', author='X 趋势', title=name,
            url='https://x.com/search?' + urllib.parse.urlencode({'q': name, 'src': 'trend_click'}),
            heat=to_int(heat_match.group(1)) if heat_match else 0, hot_rank=index,
        ))
        if len(items) >= 50:
            break
    return items


def fetch_x_trends(proxy='', region='', socks_upstream=None):
    op = opener(proxy, socks_upstream=socks_upstream)
    slug = region.strip('/') + '/' if region else ''
    errors = []
    sources = [
        ('trends24', 'https://trends24.in/' + slug, parse_trends24),
        ('getdaytrends', 'https://getdaytrends.com/' + slug, parse_getdaytrends),
    ]
    for label, url, parser in sources:
        try:
            text = read(op, url, {'Accept': 'text/html'}, timeout=15).decode('utf-8', 'replace')
            items = parser(text, region)
            if items:
                return items
            errors.append(f'{label}: 未解析到列表')
        except Exception as exc:
            errors.append(f'{label}: {short_error(exc)}')
    raise ValueError('；'.join(errors) or 'X 趋势获取失败')


def extract_x_status_links(html_text, limit=15):
    """从搜索引擎 HTML 中提取去重后的 (handle, tweet_id) 列表。"""
    decoded = urllib.parse.unquote(html.unescape(html_text or ''))
    found, seen = [], set()
    for handle, tid in re.findall(r'https?://(?:www\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})/status/(\d{10,22})', decoded):
        if tid in seen or handle.lower() in ('i', 'web', 'intent', 'share', 'home'):
            continue
        seen.add(tid)
        found.append((handle, tid))
        if len(found) >= limit:
            break
    return found


def parse_fxtwitter(data, rule):
    tweet = (data or {}).get('tweet') if isinstance(data, dict) else None
    if not isinstance(tweet, dict) or not tweet.get('id'):
        return None
    author = tweet.get('author') or {}
    screen = str(author.get('screen_name') or '').strip()
    text = str(tweet.get('text') or '').strip()
    text = re.sub(r'\s*https://t\.co/\S+$', '', text).strip()
    media = tweet.get('media') or {}
    videos = media.get('videos') or []
    photos = media.get('photos') or []
    has_video = bool(videos) or any((m or {}).get('type') in ('video', 'gif') for m in (media.get('all') or []))
    cover = ''
    duration = ''
    if videos and isinstance(videos[0], dict):
        cover = videos[0].get('thumbnail_url') or ''
        duration = fmt_duration(videos[0].get('duration'))
    elif photos and isinstance(photos[0], dict):
        cover = photos[0].get('url') or ''
    published = ''
    raw_time = str(tweet.get('created_at') or '')
    try:
        published = datetime.strptime(raw_time, '%a %b %d %H:%M:%S %z %Y').astimezone().strftime('%Y-%m-%d %H:%M')
    except ValueError:
        published = raw_time[:16]
    tid = str(tweet['id'])
    return make_item(
        platform='x', source=rule['mode'], external_id=tid,
        author=('@' + screen if screen else str(author.get('name') or '')),
        author_url=(f'https://x.com/{screen}' if screen else ''),
        cover_url=cover, duration=duration,
        title=(text.split('\n', 1)[0][:120] or '（无正文）'), content=text,
        url=f'https://x.com/{screen or "i"}/status/{tid}',
        likes=to_int(tweet.get('likes')), comments=to_int(tweet.get('replies')),
        shares=to_int(tweet.get('retweets')), collects=to_int(tweet.get('bookmarks')),
        views=to_int(tweet.get('views')),
        has_video=has_video, published_at=published,
    )


def parse_syndication(data, rule):
    if not isinstance(data, dict) or not data.get('id_str'):
        return None
    user = data.get('user') or {}
    screen = str(user.get('screen_name') or '').strip()
    text = str(data.get('text') or '').strip()
    text = re.sub(r'\s*https://t\.co/\S+$', '', text).strip()
    media = data.get('mediaDetails') or []
    has_video = bool(data.get('video')) or any(m.get('type') in ('video', 'animated_gif') for m in media)
    cover = ''
    if media and isinstance(media[0], dict):
        cover = media[0].get('media_url_https') or ''
    elif isinstance(data.get('video'), dict):
        cover = data['video'].get('poster') or ''
    tid = str(data['id_str'])
    return make_item(
        platform='x', source=rule['mode'], external_id=tid,
        author=('@' + screen if screen else str(user.get('name') or '')),
        author_url=(f'https://x.com/{screen}' if screen else ''),
        cover_url=cover,
        title=(text.split('\n', 1)[0][:120] or '（无正文）'), content=text,
        url=f'https://x.com/{screen or "i"}/status/{tid}',
        likes=to_int(data.get('favorite_count')), comments=to_int(data.get('conversation_count')),
        shares=to_int(data.get('retweet_count')), views=0,
        has_video=has_video, published_at=str(data.get('created_at') or '')[:16],
    )


def fetch_x_rule_nologin(rule, proxy='', socks_upstream=None):
    """免登录 X 关键词/博主采集：搜索引擎 site:x.com 发现推文 + FxTwitter/Syndication 补全互动与视频标记。"""
    if rule['mode'] == 'list':
        raise SourceBlocked('X 列表规则需要在「策略与设置」指定已登录 X 的采集窗口。')
    op = opener(proxy, socks_upstream=socks_upstream)
    options = rule.get('options') or {}
    if rule['mode'] == 'account':
        from hotspot.browser_collect import x_handle
        handle = x_handle(rule['target'])
        q = f'site:x.com/{handle}/status'
    else:
        q = f'site:x.com/status {rule["target"]}'
        if options.get('video_only'):
            q += ' video'
        handle = None

    links = []
    search_urls = [
        'https://html.duckduckgo.com/html/?' + urllib.parse.urlencode({'q': q}),
        'https://www.bing.com/search?' + urllib.parse.urlencode({'q': q}),
    ]
    for search_url in search_urls:
        try:
            body = read(op, search_url, {'Accept': 'text/html'}, timeout=15).decode('utf-8', 'replace')
            links = extract_x_status_links(body, limit=12)
            if handle:
                links = [(h, tid) for h, tid in links if h.lower() == handle.lower()]
            if links:
                break
        except Exception:
            continue

    items = []
    for h, tid in links:
        item = None
        try:
            fx = json.loads(read(op, f'https://api.fxtwitter.com/{h}/status/{tid}', timeout=10))
            item = parse_fxtwitter(fx, rule)
        except Exception:
            try:
                syn = json.loads(read(op, f'https://cdn.syndication.twimg.com/tweet-result?id={tid}&token=1', timeout=10))
                item = parse_syndication(syn, rule)
            except Exception:
                continue
        if item:
            items.append(item)
    return items


HOTLISTS = {
    'weibo': ('微博热搜+文娱', lambda proxy, region, socks=None: fetch_weibo_hot(proxy)),
    'douyin': ('抖音热榜+上升', lambda proxy, region, socks=None: fetch_douyin_hot(proxy)),
    'bilibili': ('B 站热门+热搜', lambda proxy, region, socks=None: fetch_bilibili_hot(proxy)),
    'x': ('X 趋势', lambda proxy, region, socks=None: fetch_x_trends(proxy, region, socks_upstream=socks)),
}


# ---------- 微博关键词 / 博主（免登录接口优先） ----------

def weibo_uid(target):
    match = re.search(r'(?:weibo\.com/(?:u/)?|^)(\d{5,12})(?:\b|/|$)', target.strip())
    if not match:
        raise ValueError('微博博主请填写数字 UID 或主页链接（weibo.com/u/123456）。')
    return match.group(1)


def weibo_api_url(rule):
    if rule['mode'] == 'keyword':
        params = {'containerid': '100103type=1&q=' + rule['target'], 'page_type': 'searchall'}
    else:
        params = {'containerid': '107603' + weibo_uid(rule['target'])}
    return 'https://m.weibo.cn/api/container/getIndex?' + urllib.parse.urlencode(params)


def iter_mblogs(obj):
    if isinstance(obj, dict):
        if isinstance(obj.get('mblog'), dict):
            yield obj['mblog']
        for value in obj.values():
            if isinstance(value, (dict, list)):
                yield from iter_mblogs(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from iter_mblogs(value)


def parse_weibo(data, rule):
    if not isinstance(data, dict) or data.get('ok') != 1:
        raise SourceBlocked('微博接口要求访客验证或登录')
    items, seen = [], set()
    for blog in iter_mblogs(data.get('data') or {}):
        mid = str(blog.get('id') or blog.get('mid') or '')
        if not mid or mid in seen:
            continue
        seen.add(mid)
        text = strip_html(blog.get('text'))
        user = blog.get('user') or {}
        uid = str(user.get('id') or '').strip()
        page_info = blog.get('page_info') or {}
        pics = blog.get('pics') or []
        cover = (page_info.get('page_pic') or {}).get('url') if isinstance(page_info.get('page_pic'), dict) else (page_info.get('page_pic') or '')
        if not cover and pics and isinstance(pics[0], dict):
            cover = pics[0].get('url') or ''
        items.append(make_item(
            platform='weibo', source=rule['mode'], external_id=mid, author=user.get('screen_name', ''),
            author_url=(f'https://weibo.com/u/{uid}' if uid.isdigit() else ''),
            cover_url=cover,
            duration=fmt_duration((page_info.get('media_info') or {}).get('duration')),
            title=text.split('\n', 1)[0][:120], content=text, url=f'https://m.weibo.cn/detail/{mid}',
            likes=to_int(blog.get('attitudes_count')), comments=to_int(blog.get('comments_count')),
            shares=to_int(blog.get('reposts_count')),
            has_video=page_info.get('type') == 'video',
            published_at=str(blog.get('created_at') or ''),
        ))
    return items


def fetch_weibo_rule(rule, proxy=''):
    jar = http.cookiejar.CookieJar()
    op = opener(proxy, jar)
    data = json.loads(read(op, weibo_api_url(rule), {
        'Referer': 'https://m.weibo.cn/', 'X-Requested-With': 'XMLHttpRequest', 'MWeibo-Pwa': '1',
    }))
    return parse_weibo(data, rule)


def short_error(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return f'HTTP {exc.code}'
    if isinstance(exc, urllib.error.URLError):
        return '网络不可达（请在设置中填写 HTTP 代理，或开启自动借用窗口 SOCKS5 代理）'
    if isinstance(exc, (TimeoutError, OSError)) and 'timed out' in str(exc):
        return '请求超时'
    text = str(exc).strip()
    return (text or type(exc).__name__)[:120]


def now_text():
    return time.strftime('%Y-%m-%d %H:%M:%S')


# ---------- 免登录下拉联想拓词（B站 / 微博 / 抖音） ----------

def parse_bilibili_suggest(data):
    words, seen = [], set()
    if not isinstance(data, dict):
        return words
    candidates = []
    result = data.get('result')
    if isinstance(result, dict) and isinstance(result.get('tag'), list):
        candidates.extend(result['tag'])
    elif isinstance(result, list):
        candidates.extend(result)
    for value in data.values():
        if isinstance(value, dict) and ('value' in value or 'term' in value):
            candidates.append(value)
    for row in candidates:
        if not isinstance(row, dict):
            continue
        word = strip_html(row.get('value') or row.get('term') or row.get('name') or '')
        if word and word not in seen:
            seen.add(word)
            words.append(word)
    return words


def parse_baidu_suggest(data):
    words, seen = [], set()
    if not isinstance(data, dict):
        return words
    for row in data.get('g') or []:
        if not isinstance(row, dict):
            continue
        word = strip_html(row.get('q') or '')
        if word and word not in seen:
            seen.add(word)
            words.append(word)
    return words


def fetch_baidu_suggest(query, proxy=''):
    op = opener(proxy)
    url = 'https://www.baidu.com/sugrec?' + urllib.parse.urlencode({'prod': 'pc', 'wd': query})
    data = json.loads(read(op, url, {'Referer': 'https://www.baidu.com/'}, timeout=10))
    return parse_baidu_suggest(data)


def parse_bing_suggest(html_text):
    words, seen = [], set()
    for match in re.finditer(r'\bquery="([^"]+)"', str(html_text or '')):
        word = html.unescape(match.group(1)).strip()
        if word and word not in seen:
            seen.add(word)
            words.append(word)
    return words


def fetch_bing_suggest(query, proxy=''):
    op = opener(proxy)
    url = 'https://cn.bing.com/AS/Suggestions?' + urllib.parse.urlencode({'mkt': 'zh-cn', 'cvid': '1', 'qry': query})
    text = read(op, url, {'Accept': 'text/html'}, timeout=10).decode('utf-8', 'replace')
    return parse_bing_suggest(text)


def fetch_web_suggest(query, proxy=''):
    words, seen = [], set()
    for fn in (fetch_baidu_suggest, fetch_bing_suggest):
        try:
            for w in fn(query, proxy=proxy):
                if w not in seen:
                    seen.add(w)
                    words.append(w)
        except Exception:
            continue
    return words


def fetch_bilibili_suggest(query, proxy=''):
    op = opener(proxy)
    url = 'https://s.search.bilibili.com/main/suggest?' + urllib.parse.urlencode({'term': query, 'main_ver': 'v1'})
    try:
        data = json.loads(read(op, url, {'Referer': 'https://search.bilibili.com/'}, timeout=10))
        words = parse_bilibili_suggest(data)
        if words:
            return words
    except Exception:
        pass
    # B 站免登录 suggest 受限时，回退取全网「B站」相关下拉词
    return fetch_baidu_suggest(query + ' b站', proxy=proxy)


def parse_weibo_suggest(data):
    words, seen = [], set()
    if not isinstance(data, dict):
        return words
    payload = data.get('data') if isinstance(data.get('data'), dict) else data
    for row in (payload.get('querys') or []) + (payload.get('topics') or []):
        if not isinstance(row, dict):
            continue
        word = strip_html(row.get('key') or row.get('topic') or row.get('word') or '')
        if word and word not in seen:
            seen.add(word)
            words.append(word)
    return words


def fetch_weibo_suggest(query, proxy=''):
    op = opener(proxy)
    url = 'https://s.weibo.com/ajax/topsuggest.php?' + urllib.parse.urlencode({'key': query})
    try:
        raw = read(op, url, {'Referer': 'https://s.weibo.com/', 'X-Requested-With': 'XMLHttpRequest'}, timeout=10)
        text = raw.decode('utf-8', 'replace').strip()
        if text.startswith('try{') or '(' in text[:30]:
            match = re.search(r'\((\{.*\})\)', text, re.S)
            if match:
                text = match.group(1)
        words = parse_weibo_suggest(json.loads(text))
        if words:
            return words
    except Exception:
        pass
    # 微博免登录 topsuggest 返回空壳时，回退取全网「微博」相关下拉词
    return fetch_baidu_suggest(query + ' 微博', proxy=proxy)


def parse_douyin_suggest(data):
    words, seen = [], set()
    if not isinstance(data, dict):
        return words
    for row in data.get('sug_list') or (data.get('data') or {}).get('sug_list') or []:
        if not isinstance(row, dict):
            continue
        word = strip_html(row.get('content') or row.get('word') or '')
        if word and word not in seen:
            seen.add(word)
            words.append(word)
    return words


def fetch_douyin_suggest(query, proxy=''):
    jar = http.cookiejar.CookieJar()
    op = opener(proxy, jar)
    try:
        read(op, 'https://www.douyin.com/passport/general/login_guiding_strategy/?aid=6383',
             {'Referer': 'https://www.douyin.com/'}, timeout=8)
    except Exception:
        pass
    url = ('https://www.douyin.com/aweme/v1/web/search/sug/?' +
           urllib.parse.urlencode({'keyword': query, 'source': 'normal_search', 'aid': '6383',
                                   'device_platform': 'webapp'}))
    data = json.loads(read(op, url, {'Referer': 'https://www.douyin.com/'}, timeout=10))
    return parse_douyin_suggest(data)


# ---------- 免登录单条热门评论抓取（B站 / 微博） ----------

def parse_bilibili_comments(data, limit=25):
    if not isinstance(data, dict) or data.get('code') != 0:
        raise SourceBlocked('B 站评论接口暂时受限')
    payload = data.get('data') or {}
    rows = list(payload.get('hots') or []) + list(payload.get('replies') or [])
    items, seen = [], set()
    for row in rows:
        rpid = str(row.get('rpid') or '')
        text = strip_html((row.get('content') or {}).get('message'))
        if not text or (rpid and rpid in seen):
            continue
        if rpid:
            seen.add(rpid)
        items.append({
            'author': str((row.get('member') or {}).get('uname') or '')[:60],
            'content': text[:400],
            'likes': to_int(row.get('like')),
        })
        if len(items) >= limit:
            break
    return items


def fetch_bilibili_comments(url_or_bvid, proxy='', limit=25):
    match = re.search(r'(BV[A-Za-z0-9]{10})', str(url_or_bvid or ''))
    if not match:
        raise ValueError('未识别到 B 站 BV 号。')
    bvid = match.group(1)
    op = opener(proxy)
    headers = {'Referer': f'https://www.bilibili.com/video/{bvid}'}
    view = json.loads(read(op, f'https://api.bilibili.com/x/web-interface/view?bvid={bvid}', headers, timeout=10))
    aid = (view.get('data') or {}).get('aid')
    if not aid:
        raise SourceBlocked('无法读取 B 站稿件信息')
    reply = json.loads(read(op, f'https://api.bilibili.com/x/v2/reply?type=1&oid={aid}&sort=2&ps={min(limit, 30)}&pn=1',
                            headers, timeout=10))
    return parse_bilibili_comments(reply, limit=limit)


def parse_weibo_comments(data, limit=25):
    if not isinstance(data, dict) or data.get('ok') != 1:
        raise SourceBlocked('微博评论接口要求登录或访客验证')
    rows = (data.get('data') or {}).get('data') or []
    items, seen = [], set()
    for row in rows:
        cid = str(row.get('id') or '')
        text = strip_html(row.get('text'))
        if not text or (cid and cid in seen):
            continue
        if cid:
            seen.add(cid)
        items.append({
            'author': str((row.get('user') or {}).get('screen_name') or '')[:60],
            'content': text[:400],
            'likes': to_int(row.get('like_count')),
        })
        if len(items) >= limit:
            break
    return items


def fetch_weibo_comments(url_or_mid, proxy='', limit=25):
    match = re.search(r'(?:detail/|status/|^)(\d{10,22})', str(url_or_mid or ''))
    if not match:
        raise ValueError('该条微博缺少具体博文 ID（热搜话题请先点开看具体博文）。')
    mid = match.group(1)
    jar = http.cookiejar.CookieJar()
    op = opener(proxy, jar)
    url = f'https://m.weibo.cn/comments/hotflow?id={mid}&mid={mid}&max_id_type=0'
    data = json.loads(read(op, url, {'Referer': f'https://m.weibo.cn/detail/{mid}', 'MWeibo-Pwa': '1',
                                     'X-Requested-With': 'XMLHttpRequest'}, timeout=10))
    return parse_weibo_comments(data, limit=limit)
