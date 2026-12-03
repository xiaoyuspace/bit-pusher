"""免登录公开数据源：微博热搜、抖音热榜、X 趋势（trends24），以及微博免登录搜索接口。

参考 DailyHotApi / TrendRadar 的公开接口思路，全部为只读请求，不需要任何账号。
"""
import gzip
import html
import http.cookiejar
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36')
LIMIT = 5_000_000


class SourceBlocked(Exception):
    """数据源要求登录或访客验证，需要改用采集窗口。"""


def make_item(**fields):
    item = {
        'platform': '', 'source': 'hotlist', 'external_id': '', 'category': '', 'matched': '',
        'author': '', 'title': '', 'content': '', 'url': '', 'likes': 0, 'comments': 0,
        'shares': 0, 'views': 0, 'heat': 0, 'hot_rank': 0, 'has_video': False, 'published_at': '',
    }
    item.update(fields)
    item['title'] = str(item['title'] or '').strip()[:300]
    item['content'] = str(item['content'] or '').strip()[:4000]
    item['author'] = str(item['author'] or '').strip()[:100]
    item['external_id'] = str(item['external_id'])[:200]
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


def opener(proxy='', jar=None):
    handlers = [urllib.request.ProxyHandler({'http': proxy, 'https': proxy} if proxy else {})]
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


def fetch_weibo_hot(proxy=''):
    data = json.loads(read(opener(proxy), 'https://weibo.com/ajax/side/hotSearch', {'Referer': 'https://weibo.com/'}))
    items = []
    for index, row in enumerate((data.get('data') or {}).get('realtime') or [], 1):
        if row.get('is_ad') or row.get('topic_ad'):
            continue
        word = str(row.get('word') or row.get('note') or '').strip()
        if not word:
            continue
        items.append(make_item(
            platform='weibo', external_id='hot:' + word, author='微博热搜', title=word,
            content=str(row.get('label_name') or row.get('icon_desc') or ''),
            url='https://s.weibo.com/weibo?q=' + urllib.parse.quote('#' + word + '#'),
            heat=to_int(row.get('num')), hot_rank=index,
        ))
    if not items:
        raise ValueError('微博热搜返回为空')
    return items


def fetch_douyin_hot(proxy=''):
    jar = http.cookiejar.CookieJar()
    op = opener(proxy, jar)
    try:
        read(op, 'https://www.douyin.com/passport/general/login_guiding_strategy/?aid=6383',
             {'Referer': 'https://www.douyin.com/'})
    except Exception:
        pass
    url = ('https://www.douyin.com/aweme/v1/web/hot/search/list/?device_platform=webapp&aid=6383'
           '&channel=channel_pc_web&detail_list=1')
    data = json.loads(read(op, url, {'Referer': 'https://www.douyin.com/'}))
    items = []
    for index, row in enumerate(((data.get('data') or {}).get('word_list')) or [], 1):
        word = str(row.get('word') or '').strip()
        if not word:
            continue
        sentence = str(row.get('sentence_id') or '')
        items.append(make_item(
            platform='douyin', external_id='hot:' + (sentence or word), author='抖音热榜', title=word,
            url=(f'https://www.douyin.com/hot/{sentence}' if sentence
                 else 'https://www.douyin.com/search/' + urllib.parse.quote(word)),
            heat=to_int(row.get('hot_value')), hot_rank=index,
        ))
    if not items:
        raise ValueError('抖音热榜返回为空')
    return items


def fetch_x_trends(proxy='', region=''):
    url = 'https://trends24.in/' + (region.strip('/') + '/' if region else '')
    text = read(opener(proxy), url, {'Accept': 'text/html'}).decode('utf-8', 'replace')
    block = re.search(r'<ol[^>]*class="[^"]*trend-card__list[^"]*"[^>]*>(.*?)</ol>', text, re.S)
    if not block:
        raise ValueError('未解析到 X 趋势列表')
    items = []
    for index, li in enumerate(re.findall(r'<li[^>]*>(.*?)</li>', block.group(1), re.S), 1):
        anchor = re.search(r'<a[^>]*>(.*?)</a>', li, re.S)
        if not anchor:
            continue
        name = strip_html(anchor.group(1))
        if not name:
            continue
        count = re.search(r'data-count="(\d+)"', li)
        items.append(make_item(
            platform='x', external_id=f'trend:{region or "worldwide"}:{name}', author='X 趋势', title=name,
            url='https://x.com/search?' + urllib.parse.urlencode({'q': name, 'src': 'trend_click'}),
            heat=int(count.group(1)) if count else 0, hot_rank=index,
        ))
    if not items:
        raise ValueError('X 趋势列表为空')
    return items


HOTLISTS = {
    'weibo': ('微博热搜', lambda proxy, region: fetch_weibo_hot(proxy)),
    'douyin': ('抖音热榜', lambda proxy, region: fetch_douyin_hot(proxy)),
    'x': ('X 趋势', lambda proxy, region: fetch_x_trends(proxy, region)),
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
        items.append(make_item(
            platform='weibo', source=rule['mode'], external_id=mid, author=user.get('screen_name', ''),
            title=text.split('\n', 1)[0][:120], content=text, url=f'https://m.weibo.cn/detail/{mid}',
            likes=to_int(blog.get('attitudes_count')), comments=to_int(blog.get('comments_count')),
            shares=to_int(blog.get('reposts_count')),
            has_video=(blog.get('page_info') or {}).get('type') == 'video',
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
        return '网络不可达（如需访问境外源，请在设置中填写 HTTP 代理）'
    if isinstance(exc, (TimeoutError, OSError)) and 'timed out' in str(exc):
        return '请求超时'
    text = str(exc).strip()
    return (text or type(exc).__name__)[:120]


def now_text():
    return time.strftime('%Y-%m-%d %H:%M:%S')
