"""浏览器驱动抽象层：统一比特浏览器与自建 Chrome 的窗口生命周期操作。"""
from urllib.parse import urlparse

WINDOW_PLATFORMS = {
    'x': {
        'id': 'x',
        'label': '推特网址',
        'platform': 'https://x.com',
        'platform_icon': 'x.com',
        'url': 'https://x.com/home',
        'allows_x_token': True,
    },
    'bilibili': {
        'id': 'bilibili',
        'label': '哔哩哔哩网址',
        'platform': 'https://www.bilibili.com',
        'platform_icon': 'bilibili.com',
        'url': 'https://www.bilibili.com/',
        'allows_x_token': False,
    },
    'weibo': {
        'id': 'weibo',
        'label': '微博网址',
        'platform': 'https://weibo.com',
        'platform_icon': 'weibo.com',
        'url': 'https://weibo.com/',
        'allows_x_token': False,
    },
    'collector': {
        'id': 'collector',
        'label': '采集窗口',
        'platform': '',
        'platform_icon': '',
        'url': 'about:blank',
        'bit_url': '',
        'allows_x_token': False,
    },
}


def get_window_platform(platform='x'):
    key = 'x' if platform in (None, '') else platform
    spec = WINDOW_PLATFORMS.get(key)
    if not spec:
        raise ValueError('窗口平台网址类型无效。')
    return spec


def infer_window_platform(url):
    text = str(url or '').strip().lower()
    if text == 'about:blank':
        return 'collector'
    if not text:
        return ''
    host = (urlparse(text).hostname or text).lower()
    if 'bilibili.com' in host:
        return 'bilibili'
    if 'weibo.com' in host or 'weibo.cn' in host:
        return 'weibo'
    if 'x.com' in host or 'twitter.com' in host:
        return 'x'
    return ''


from drivers.bitbrowser import BitBrowserDriver  # noqa: E402
from drivers.local_chrome import LocalChromeDriver, is_local_id  # noqa: E402

BIT = BitBrowserDriver()
LOCAL = LocalChromeDriver()
DRIVERS = {BIT.kind: BIT, LOCAL.kind: LOCAL}
status = {'bit_online': None, 'bit_error': '', 'bit_count': 0, 'local_count': 0}


def is_local(pid):
    return is_local_id(pid)


def driver_for(pid):
    return LOCAL if is_local_id(pid) else BIT


def get(kind):
    try:
        return DRIVERS[kind]
    except KeyError:
        raise ValueError('浏览器驱动类型无效。') from None


def list_profiles():
    """合并两种驱动的窗口；比特浏览器离线时仍返回自建 Chrome 窗口。"""
    result = []
    try:
        bit_rows = BIT.list_profiles()
        status.update(bit_online=True, bit_error='', bit_count=len(bit_rows))
        result.extend(bit_rows)
    except Exception:
        status.update(bit_online=False, bit_error='比特浏览器未连接（本地 API 54345 未响应）。', bit_count=0)
    local_rows = LOCAL.list_profiles()
    status['local_count'] = len(local_rows)
    result.extend(local_rows)
    return result


def open_endpoint(pid):
    return driver_for(pid).open(pid)


def is_alive(pid):
    return driver_for(pid).is_alive(pid)


def close(pid):
    return driver_for(pid).close(pid)


def new_page(browser, pid):
    return driver_for(pid).new_page(browser, pid)
