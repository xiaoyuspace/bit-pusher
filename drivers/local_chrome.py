"""自建 Chrome 驱动：独立用户目录 + 本地 SOCKS5 转发桥 + 固定种子指纹，免费多开并隔离 IP 与环境。

隔离边界（如实说明）：
- 内核级隔离：每个窗口使用独立 --user-data-dir（Cookie、缓存、登录态完全独立）。
- IP 隔离：流量经本地转发桥走该窗口的账密 SOCKS5；DNS 交由代理解析；关闭非代理 UDP，避免 WebRTC 泄漏。
- 指纹差异：窗口尺寸、语言、CPU 核数、内存、Canvas 噪声按窗口固定种子生成，每次启动保持一致。
  这些属于 JS/启动参数层面的轻量差异，不等同于商业指纹浏览器的内核级伪装。
"""
import base64
import json
import os
import random
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

import store
from drivers import get_window_platform, infer_window_platform
from drivers.proxy_bridge import ProxyBridge

PREFIX = 'lc_'
LOCAL_ID = re.compile(r'lc_[0-9a-f]{16}')
SEQ_BASE = 10000
LANGUAGES = ('zh-CN', 'zh-TW', 'en-US', 'ja-JP')
WINDOW_SIZES = ((1280, 800), (1366, 768), (1440, 900), (1536, 864), (1600, 900))
TIMEZONE_RE = re.compile(r'[A-Za-z_]+(?:/[A-Za-z0-9_+\-]+){0,2}')
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0

_lock = threading.RLock()
_bridges = {}
_monitor_started = False


def is_local_id(pid):
    return isinstance(pid, str) and pid.startswith(PREFIX)


def profile_root():
    return store.DATA / 'chrome-profiles'


def validate_locale(language, timezone):
    if language not in LANGUAGES:
        raise ValueError('浏览器语言仅支持 ' + '、'.join(LANGUAGES) + '。')
    if timezone and (len(timezone) > 64 or not TIMEZONE_RE.fullmatch(timezone)):
        raise ValueError('时区格式应为 IANA 名称，例如 America/New_York。')


def find_chrome():
    custom = store.get_settings().get('chrome_path') or ''
    candidates = [custom] if custom else []
    for env in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA'):
        base = os.environ.get(env)
        if base:
            candidates.append(os.path.join(base, 'Google', 'Chrome', 'Application', 'chrome.exe'))
    try:
        import winreg
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(root, r'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe') as key:
                    candidates.append(winreg.QueryValue(key, None))
            except OSError:
                pass
    except ImportError:
        pass
    for candidate in candidates:
        if candidate and os.path.isfile(candidate) and Path(candidate).name.lower() == 'chrome.exe':
            return candidate
    raise ValueError('未找到本机 Chrome，请在「策略与设置」中填写 chrome.exe 完整路径。')


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def _local_get(port, path, timeout=1.5):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f'http://127.0.0.1:{int(port)}{path}', timeout=timeout) as response:
        return json.load(response)


def debug_alive(port):
    if not port:
        return False
    try:
        data = _local_get(port, '/json/version')
        return isinstance(data, dict) and 'Browser' in data
    except Exception:
        return False


def cdp_browser_close(port, timeout=5):
    """通过最小化 WebSocket 客户端发送 CDP Browser.close，让 Chrome 正常退出并落盘 Cookie。"""
    info = _local_get(port, '/json/version', timeout=timeout)
    ws_url = urlparse(info['webSocketDebuggerUrl'])
    if ws_url.hostname not in ('127.0.0.1', 'localhost') or ws_url.port != int(port):
        raise RuntimeError('调试地址异常')
    sock = socket.create_connection(('127.0.0.1', int(port)), timeout=timeout)
    try:
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall((f'GET {ws_url.path} HTTP/1.1\r\nHost: 127.0.0.1:{int(port)}\r\nUpgrade: websocket\r\n'
                      f'Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n').encode())
        response = b''
        while b'\r\n\r\n' not in response and len(response) < 8192:
            chunk = sock.recv(1024)
            if not chunk:
                break
            response += chunk
        if b' 101 ' not in response.split(b'\r\n', 1)[0]:
            raise RuntimeError('WebSocket 握手失败')
        payload = json.dumps({'id': 1, 'method': 'Browser.close'}).encode()
        mask = os.urandom(4)
        frame = bytes([0x81, 0x80 | len(payload)]) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        sock.sendall(frame)
        try:
            sock.recv(1024)
        except OSError:
            pass
    finally:
        sock.close()


def taskkill(os_pid, force=False):
    args = ['taskkill', '/PID', str(int(os_pid)), '/T']
    if force:
        args.append('/F')
    subprocess.run(args, capture_output=True, creationflags=NO_WINDOW, timeout=20)


def generate_fingerprint(language='zh-CN', timezone=''):
    validate_locale(language, timezone)
    rng = random.SystemRandom()
    cores = os.cpu_count() or 8
    core_choices = [c for c in (4, 6, 8, 12, 16) if c <= max(4, cores)] or [4]
    width, height = rng.choice(WINDOW_SIZES)
    return {
        'window': [width, height],
        'cores': rng.choice(core_choices),
        'memory': rng.choice((4, 8)),
        'language': language,
        'timezone': timezone,
        'seed': rng.randrange(1, 2 ** 31 - 1),
    }


def fingerprint_summary(fp):
    width, height = fp['window']
    text = f"{width}×{height} · {fp['cores']} 核 · {fp['memory']}GB · {fp['language']}"
    return text + (f" · {fp['timezone']}" if fp.get('timezone') else '')


def fingerprint_script(fp):
    """生成固定种子的轻量指纹脚本：同一窗口每次一致，不同窗口互不相同。"""
    return '''(() => {
  const KEY = Symbol.for('bp.profile.isolation');
  if (window[KEY]) return;
  try { Object.defineProperty(window, KEY, {value: true}); } catch (e) { return; }
  const SEED = %d, CORES = %d, MEMORY = %d;
  const nativeToString = Function.prototype.toString;
  const disguised = new WeakMap();
  const disguise = (fn, original) => {
    disguised.set(fn, nativeToString.call(original));
    try { Object.defineProperty(fn, 'name', {value: original.name, configurable: true}); } catch (e) {}
    try { Object.defineProperty(fn, 'length', {value: original.length, configurable: true}); } catch (e) {}
    return fn;
  };
  const toString = function toString() {
    return disguised.has(this) ? disguised.get(this) : nativeToString.call(this);
  };
  disguised.set(toString, nativeToString.call(nativeToString));
  Function.prototype.toString = toString;
  const fixGetter = (proto, name, value) => {
    const desc = Object.getOwnPropertyDescriptor(proto, name);
    if (!desc || !desc.get) return;
    Object.defineProperty(proto, name, {...desc, get: disguise(function () { return value; }, desc.get)});
  };
  fixGetter(Navigator.prototype, 'hardwareConcurrency', CORES);
  fixGetter(Navigator.prototype, 'deviceMemory', MEMORY);
  const noise = (data) => {
    let s = SEED;
    for (let i = 0; i < data.length; i += 4) {
      s = (Math.imul(s, 1103515245) + 12345) & 0x7fffffff;
      if ((s & 255) < 3) data[i] ^= 1;
    }
  };
  const canvasProto = HTMLCanvasElement.prototype;
  const ctxProto = CanvasRenderingContext2D.prototype;
  const kinds = new WeakMap();
  const origGetContext = canvasProto.getContext;
  canvasProto.getContext = disguise(function getContext(type, ...rest) {
    const ctx = origGetContext.call(this, type, ...rest);
    if (ctx && !kinds.has(this)) kinds.set(this, String(type));
    return ctx;
  }, origGetContext);
  const origGetImageData = ctxProto.getImageData;
  ctxProto.getImageData = disguise(function getImageData(...args) {
    const image = origGetImageData.apply(this, args);
    if (image.data.length <= 4000000) noise(image.data);
    return image;
  }, origGetImageData);
  const noisyClone = (canvas) => {
    if (kinds.get(canvas) !== '2d') return null;
    const w = canvas.width, h = canvas.height;
    if (!w || !h || w * h > 1000000) return null;
    const ctx = origGetContext.call(canvas, '2d');
    const clone = document.createElement('canvas');
    clone.width = w; clone.height = h;
    const image = origGetImageData.call(ctx, 0, 0, w, h);
    noise(image.data);
    origGetContext.call(clone, '2d').putImageData(image, 0, 0);
    return clone;
  };
  const origToDataURL = canvasProto.toDataURL;
  canvasProto.toDataURL = disguise(function toDataURL(...args) {
    return origToDataURL.apply(noisyClone(this) || this, args);
  }, origToDataURL);
  const origToBlob = canvasProto.toBlob;
  canvasProto.toBlob = disguise(function toBlob(...args) {
    return origToBlob.apply(noisyClone(this) || this, args);
  }, origToBlob);
})();
''' % (int(fp['seed']), int(fp['cores']), int(fp['memory']))


class LocalChromeDriver:
    kind = 'local_chrome'
    label = '自建 Chrome'

    # ---------- 记录读写 ----------
    def _base(self, pid):
        if not LOCAL_ID.fullmatch(pid or ''):
            raise ValueError('自建窗口编号无效。')
        return profile_root() / pid

    def _row(self, pid):
        self._base(pid)
        with store.connect() as db:
            row = db.execute('SELECT * FROM local_profiles WHERE id=?', (pid,)).fetchone()
        if not row:
            raise ValueError('自建窗口不存在，请刷新窗口列表。')
        rec = dict(row)
        rec['proxy'] = json.loads(rec['proxy']) if rec['proxy'] else None
        rec['fingerprint'] = json.loads(rec['fingerprint'])
        return rec

    def _set_runtime(self, pid, os_pid=None, debug_port=None, bridge_port=None):
        with store.connect() as db:
            db.execute('UPDATE local_profiles SET os_pid=?,debug_port=?,bridge_port=? WHERE id=?',
                       (os_pid, debug_port, bridge_port, pid))

    def proxy_of(self, pid):
        proxy = self._row(pid)['proxy']
        if not proxy:
            return None
        return proxy['host'], int(proxy['port']), proxy['username'], proxy['password']

    def list_profiles(self):
        with store.connect() as db:
            rows = db.execute('SELECT id,seq,name,remark,proxy,fingerprint,startup_url FROM local_profiles ORDER BY seq').fetchall()
        result = []
        for row in rows:
            proxy = json.loads(row['proxy']) if row['proxy'] else None
            fp = json.loads(row['fingerprint'])
            startup_url = row['startup_url'] or ''
            result.append({
                'id': row['id'], 'name': row['name'], 'seq': row['seq'],
                'proxy_ip': proxy['host'] if proxy else '',
                'proxy_user': proxy['username'] if proxy else '',
                'remark': row['remark'] or '',
                'driver': self.kind,
                'fingerprint': fingerprint_summary(fp),
                'startup_url': startup_url,
                'window_platform': infer_window_platform(startup_url),
            })
        return result

    # ---------- 生命周期 ----------
    def create(self, name, remark, proxy=None, language='zh-CN', timezone='', platform='x', **_):
        spec = get_window_platform(platform)
        fp = generate_fingerprint(language, timezone)
        pid = PREFIX + secrets.token_hex(8)
        now = time.time()
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            seq = (db.execute('SELECT MAX(seq) FROM local_profiles').fetchone()[0] or SEQ_BASE) + 1
            db.execute('''INSERT INTO local_profiles(id,seq,name,remark,proxy,fingerprint,startup_url,created,updated)
                          VALUES(?,?,?,?,?,?,?,?,?)''',
                       (pid, seq, str(name)[:100], str(remark or '')[:2000], self._proxy_json(proxy),
                        json.dumps(fp), spec['url'], now, now))
        (self._base(pid) / 'user-data').mkdir(parents=True, exist_ok=True)
        return pid

    @staticmethod
    def _proxy_json(patch):
        if not patch:
            return ''
        return json.dumps({'host': patch['host'], 'port': int(patch['port']),
                           'username': patch.get('proxyUserName') or '',
                           'password': patch.get('proxyPassword') or ''}, ensure_ascii=False)

    def update(self, pid, *, proxy=None, remark=None, token=None, fresh_session=False):
        self._row(pid)
        sets, values = ['updated=?'], [time.time()]
        if proxy:
            sets.append('proxy=?')
            values.append(self._proxy_json(proxy))
        if remark is not None:
            sets.append('remark=?')
            values.append(str(remark)[:2000])
        if fresh_session:
            sets.append('startup_url=?')
            values.append('https://x.com/home')
        with store.connect() as db:
            db.execute(f'UPDATE local_profiles SET {",".join(sets)} WHERE id=?', (*values, pid))
        if token:
            self._set_x_token(pid, token)

    def _set_x_token(self, pid, token):
        was_alive = self.is_alive(pid)
        endpoint = self.open(pid)
        errors = []

        def work():
            try:
                from playwright.sync_api import sync_playwright
                with sync_playwright() as pw:
                    browser = pw.chromium.connect_over_cdp(endpoint, is_local=True, timeout=30000)
                    context = browser.contexts[0]
                    context.clear_cookies(name='auth_token')
                    context.add_cookies([{
                        'name': 'auth_token', 'value': token, 'domain': '.x.com', 'path': '/',
                        'secure': True, 'httpOnly': True, 'sameSite': 'None',
                        'expires': int(time.time() + 86400 * 365),
                    }])
            except Exception as exc:
                errors.append(exc)

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        worker.join(90)
        if not was_alive:
            try:
                self.close(pid)
            except Exception:
                pass
        if worker.is_alive():
            raise RuntimeError('写入 X 登录 Cookie 超时。')
        if errors:
            raise RuntimeError('写入 X 登录 Cookie 失败。') from errors[0]

    def _write_extension(self, pid, fp):
        ext = self._base(pid) / 'extension'
        ext.mkdir(parents=True, exist_ok=True)
        manifest = {
            'manifest_version': 3, 'name': 'Profile Isolation', 'version': '1.0',
            'content_scripts': [{'matches': ['<all_urls>'], 'js': ['fp.js'], 'run_at': 'document_start',
                                 'all_frames': True, 'match_about_blank': True, 'world': 'MAIN'}],
        }
        (ext / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        (ext / 'fp.js').write_text(fingerprint_script(fp), encoding='utf-8')
        return ext

    def _ensure_bridge(self, rec):
        bridge = _bridges.get(rec['id'])
        if bridge and bridge.running:
            return
        if not rec['proxy'] or not rec['bridge_port']:
            raise RuntimeError('自建窗口的代理转发桥未运行，请关闭该 Chrome 窗口后重新打开。')
        proxy = rec['proxy']
        bridge = ProxyBridge((proxy['host'], proxy['port'], proxy['username'], proxy['password']),
                             port=rec['bridge_port'])
        try:
            bridge.start()
        except OSError:
            raise RuntimeError('无法恢复代理转发端口，请关闭该 Chrome 窗口后重新打开。') from None
        _bridges[rec['id']] = bridge
        _ensure_monitor()

    def _stop_bridge(self, pid):
        bridge = _bridges.pop(pid, None)
        if bridge:
            bridge.stop()

    def open(self, pid):
        with _lock:
            rec = self._row(pid)
            if debug_alive(rec['debug_port']):
                self._ensure_bridge(rec)
                return f'http://127.0.0.1:{rec["debug_port"]}'
            self._stop_bridge(pid)
            proxy = rec['proxy']
            if not proxy:
                raise ValueError('该自建 Chrome 窗口未配置 SOCKS5 代理。为避免暴露本机 IP，已拒绝启动。')
            chrome = find_chrome()
            base = self._base(pid)
            user_data = base / 'user-data'
            user_data.mkdir(parents=True, exist_ok=True)
            fp = rec['fingerprint']
            extension = self._write_extension(pid, fp)
            bridge = ProxyBridge((proxy['host'], proxy['port'], proxy['username'], proxy['password']))
            bridge.start()
            try:
                port = free_port()
                width, height = fp['window']
                language = fp.get('language') or 'zh-CN'
                args = [
                    chrome,
                    f'--user-data-dir={user_data}',
                    f'--remote-debugging-port={port}',
                    f'--proxy-server=socks5://127.0.0.1:{bridge.port}',
                    '--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1',
                    '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
                    '--disable-blink-features=AutomationControlled',
                    '--disable-features=DisableLoadExtensionCommandLineSwitch',
                    f'--load-extension={extension}',
                    '--no-first-run',
                    '--no-default-browser-check',
                    f'--lang={language}',
                    f'--accept-lang={language},{language.split("-")[0]}',
                    f'--window-size={width},{height}',
                    rec['startup_url'] or 'https://x.com/home',
                ]
                flags = 0
                if os.name == 'nt':
                    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, close_fds=True, creationflags=flags)
                deadline = time.monotonic() + 25
                while time.monotonic() < deadline:
                    if debug_alive(port):
                        break
                    if process.poll() is not None:
                        raise RuntimeError('该窗口的 Chrome 已在其他进程中运行（非发布台启动），请先关闭后重试。')
                    time.sleep(0.3)
                else:
                    taskkill(process.pid, force=True)
                    raise RuntimeError('Chrome 启动超时，请检查 chrome.exe 路径。')
            except Exception:
                bridge.stop()
                raise
            _bridges[pid] = bridge
            self._set_runtime(pid, process.pid, port, bridge.port)
            _ensure_monitor()
            return f'http://127.0.0.1:{port}'

    def is_alive(self, pid):
        try:
            return debug_alive(self._row(pid)['debug_port'])
        except ValueError:
            return False

    def close(self, pid):
        with _lock:
            rec = self._row(pid)
            port = rec['debug_port']
            if debug_alive(port):
                try:
                    cdp_browser_close(port)
                except Exception:
                    if rec['os_pid']:
                        taskkill(rec['os_pid'])
                deadline = time.monotonic() + 12
                while debug_alive(port) and time.monotonic() < deadline:
                    time.sleep(0.3)
                if debug_alive(port) and rec['os_pid']:
                    taskkill(rec['os_pid'], force=True)
                    deadline = time.monotonic() + 5
                    while debug_alive(port) and time.monotonic() < deadline:
                        time.sleep(0.3)
            self._stop_bridge(pid)
            self._set_runtime(pid)

    def detail(self, pid):
        proxy = self._row(pid)['proxy']
        if not proxy:
            return {'proxyType': 'noproxy'}
        return {'host': proxy['host'], 'port': proxy['port'], 'proxyType': 'socks5',
                'proxyUserName': proxy['username']}

    def clear_data(self, pid):
        if self.is_alive(pid):
            raise RuntimeError('窗口未关闭')
        user_data = self._base(pid) / 'user-data'
        if user_data.exists():
            shutil.rmtree(user_data)
        user_data.mkdir(parents=True, exist_ok=True)

    def delete(self, pid):
        if self.is_alive(pid):
            self.close(pid)
        self._stop_bridge(pid)
        base = self._base(pid)
        if base.exists():
            shutil.rmtree(base)
        with store.connect() as db:
            db.execute('DELETE FROM local_profiles WHERE id=?', (pid,))

    def new_page(self, browser, pid):
        fp = self._row(pid)['fingerprint']
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        if not getattr(context, '_bp_isolation', False):
            context.add_init_script(fingerprint_script(fp))
            context._bp_isolation = True
        page = context.new_page()
        if fp.get('timezone'):
            try:
                session = context.new_cdp_session(page)
                session.send('Emulation.setTimezoneOverride', {'timezoneId': fp['timezone']})
                page._bp_cdp_session = session
            except Exception:
                pass
        return page

    def restore_bridges(self):
        """服务重启后，为仍在运行的自建 Chrome 恢复原端口上的代理转发桥。"""
        try:
            with store.connect() as db:
                ids = [row[0] for row in db.execute('SELECT id FROM local_profiles WHERE debug_port IS NOT NULL')]
        except Exception:
            return
        for pid in ids:
            try:
                rec = self._row(pid)
                if debug_alive(rec['debug_port']):
                    self._ensure_bridge(rec)
                else:
                    self._set_runtime(pid)
            except Exception:
                pass


def _ensure_monitor():
    global _monitor_started
    if _monitor_started:
        return
    _monitor_started = True

    def loop():
        while True:
            time.sleep(5)
            for pid in list(_bridges):
                try:
                    with store.connect() as db:
                        row = db.execute('SELECT debug_port FROM local_profiles WHERE id=?', (pid,)).fetchone()
                    if not row or not debug_alive(row[0]):
                        with _lock:
                            bridge = _bridges.pop(pid, None)
                            if bridge:
                                bridge.stop()
                            if row:
                                with store.connect() as db:
                                    db.execute('UPDATE local_profiles SET os_pid=NULL,debug_port=NULL,bridge_port=NULL WHERE id=?', (pid,))
                except Exception:
                    pass

    threading.Thread(target=loop, daemon=True).start()
