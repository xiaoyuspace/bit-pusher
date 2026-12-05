"""比特浏览器驱动：封装 Local API（127.0.0.1:54345），保持原有行为。"""
import json
import time
import urllib.request
from urllib.parse import urlparse
from drivers import get_window_platform, infer_window_platform

API = 'http://127.0.0.1:54345'


def bit(path, body):
    req = urllib.request.Request(API + path, json.dumps(body).encode(), {'Content-Type': 'application/json'})
    # Local API must never be routed through an environment HTTP proxy.
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=60) as r:
        data = json.load(r)
    if data.get('success') is not True:
        raise RuntimeError('比特浏览器 API 失败：' + str(data.get('msg') or '请检查客户端状态')[:200])
    return data.get('data') or {}


def browser_debug_endpoint(opened):
    endpoint = opened.get('ws') or 'http://' + str(opened.get('http', ''))
    parsed = urlparse(endpoint)
    if parsed.hostname not in ('127.0.0.1', 'localhost', '::1') or parsed.scheme not in ('http', 'ws'):
        raise ValueError('比特浏览器未返回有效的本机调试地址。')
    return endpoint


def token_cookie_patch(token, detail):
    cookies = detail.get('cookie') or []
    if isinstance(cookies, str):
        cookies = json.loads(cookies)
    if not isinstance(cookies, list) or any(not isinstance(c, dict) for c in cookies):
        raise ValueError('窗口 Cookie 格式异常，未修改。')
    cookies = [c for c in cookies if not (
        c.get('name') == 'auth_token' and str(c.get('domain', '')).lstrip('.').lower() == 'x.com'
    )]
    cookies.append(dict(name='auth_token', value=token, domain='.x.com', path='/', secure=True, httpOnly=True,
                        expirationDate=time.time() + 86400 * 365))
    return {
        'cookie': json.dumps(cookies),
        'clearCookiesBeforeLaunch': False,
    }


class BitBrowserDriver:
    kind = 'bitbrowser'
    label = '比特浏览器'

    def list_profiles(self):
        result = []
        seen = set()
        for page in range(100):
            data = bit('/browser/list', {'page': page, 'pageSize': 100})
            rows = data.get('list', [])
            fresh = [r for r in rows if r.get('id') not in seen]
            for row in fresh:
                seen.add(row['id'])
                proxied = row.get('proxyType') != 'noproxy'
                raw_url = row.get('url') or row.get('platform') or ''
                result.append({**{k: row.get(k) for k in ('id', 'name', 'seq')},
                               'proxy_ip': (row.get('host') or '') if proxied else '',
                               'proxy_user': (row.get('proxyUserName') or '') if proxied else '',
                               'remark': row.get('remark') or '',
                               'driver': self.kind,
                               'startup_url': raw_url,
                               'window_platform': infer_window_platform(row.get('platform') or row.get('url') or '')})
            if not fresh or len(result) >= int(data.get('totalNum', len(result))):
                return result
        raise RuntimeError('窗口分页超出限制。')

    def open(self, pid):
        return browser_debug_endpoint(bit('/browser/open', {'id': pid}))

    def is_alive(self, pid):
        return bool(bit('/browser/pids/alive', {'ids': [pid]}).get(pid))

    def close(self, pid):
        bit('/browser/close', {'id': pid})

    def detail(self, pid):
        return bit('/browser/detail', {'id': pid})

    def create(self, name, remark, proxy=None, platform='x', **_):
        spec = get_window_platform(platform)
        payload = dict(name=name, platform=spec['platform'], url=spec.get('bit_url', spec['url']),
                       remark=remark, browserFingerPrint={}, **(proxy or {}))
        if spec['platform_icon']:
            payload['platformIcon'] = spec['platform_icon']
        result = bit('/browser/update', payload)
        return result['id']

    def update(self, pid, *, proxy=None, remark=None, token=None, fresh_session=False):
        patch = {'ids': [pid], 'browserFingerPrint': {}}
        if proxy:
            patch.update(proxy)
        if remark is not None:
            patch['remark'] = remark
        if token:
            patch.update(token_cookie_patch(token, {} if fresh_session else self.detail(pid)))
        if fresh_session:
            # Synced tabs and configured startup URLs can restore old pages.
            patch.update(syncTabs=False, url='https://x.com/home')
        bit('/browser/update/partial', patch)

    def clear_data(self, pid):
        bit('/cache/clear', {'ids': [pid]})
        bit('/browser/cookies/clear', {'browserId': pid, 'saveSynced': False})

    def delete(self, pid):
        bit('/browser/delete', {'id': pid})

    def new_page(self, browser, pid):
        if not browser.contexts:
            raise RuntimeError('浏览器没有可用上下文。')
        return browser.contexts[0].new_page()
