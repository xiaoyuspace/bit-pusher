"""Local profile lifecycle. Never persist tokens in the publisher database."""
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import time
import threading
from datetime import datetime
from urllib.parse import urlparse
import drivers
import store
from drivers.bitbrowser import browser_debug_endpoint, token_cookie_patch  # noqa: F401  兼容旧导入

operation_lock = threading.Lock()
managed_profiles = None
job = {'running': False, 'results': []}
DETECTION_WORKERS = 3
browse_stop = threading.Event()

def init():
    with store.connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS windows(id TEXT PRIMARY KEY,state TEXT NOT NULL,reason TEXT,checked REAL)")

        db.execute("CREATE TABLE IF NOT EXISTS window_proxies(id TEXT PRIMARY KEY,line TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS window_accounts(id TEXT PRIMARY KEY, username TEXT, password TEXT, twofa TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS window_platforms(id TEXT PRIMARY KEY, platform TEXT NOT NULL)")


def save_window_platform(pid, platform):
    if platform in drivers.WINDOW_PLATFORMS:
        init()
        with store.connect() as db:
            db.execute('INSERT OR REPLACE INTO window_platforms VALUES (?,?)', (pid, platform))


def save_account(pid, account):
    if account:
        with store.connect() as db:
            db.execute('INSERT OR REPLACE INTO window_accounts VALUES (?,?,?,?)', (pid, *account))


TOKEN_PATTERN = r'[a-zA-Z0-9_-]{20,512}'
ACCOUNT_PATTERN = re.compile(r'([A-Za-z0-9_]{1,15})-(.+)-([A-Za-z2-7]{16,64})-(' + TOKEN_PATTERN + r')')


def parse_login(line):
    match = ACCOUNT_PATTERN.fullmatch(line)
    if match:
        return match.groups()[:3], match[4]
    if re.fullmatch(TOKEN_PATTERN, line):
        return None, line
    raise ValueError('登录信息格式应为 账号-密码-2FA-token。')


def extract_logins(text):
    results = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        fields = re.split(r'——|----', line.strip(), maxsplit=3)
        tail = re.split(r'——|----', fields[-1])
        if len(fields) == 4 and len(tail) in (2, 3):
            username, password = fields[:2]
            twofa, token = tail[-2:]
            compact = '-'.join((username, password, twofa, token))
            if ACCOUNT_PATTERN.fullmatch(compact):
                results.append(compact)
                continue
        raise ValueError(f'第 {number} 行卡密格式不正确。')
    if not results:
        raise ValueError('请先粘贴或选择卡密 TXT。')
    return '\n'.join(results)


def save_proxy(pid, line):
    with store.connect() as db:
        db.execute('INSERT OR REPLACE INTO window_proxies VALUES (?,?)', (pid, line))


def export_credentials():
    from worker import profiles

    ids = {profile['id'] for profile in profiles()}
    init()
    with store.connect() as db:
        db.execute('BEGIN')
        proxies = dict(db.execute('SELECT id,line FROM window_proxies'))
        accounts = {row[0]: list(row[1:]) for row in db.execute(
            'SELECT id,username,password,twofa FROM window_accounts')}
    return {pid: {'proxy': proxies.get(pid), 'account': accounts.get(pid)}
            for pid in sorted(ids & (proxies.keys() | accounts.keys()))}


def import_credentials(records):
    from worker import profiles

    if not isinstance(records, dict) or not records:
        raise ValueError('凭据文件没有可导入的窗口。')
    for pid, record in records.items():
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', pid) or not isinstance(record, dict):
            raise ValueError('凭据文件格式无效。')
        line, account = record.get('proxy'), record.get('account')
        if line is not None:
            if not isinstance(line, str) or len(line) > 2048:
                raise ValueError('凭据文件中的代理记录无效。')
            proxy(line)
        if account is not None and (
            not isinstance(account, list) or len(account) != 3
            or any(not isinstance(value, str) or not value or len(value) > 2048 for value in account)
            or not re.fullmatch(r'[A-Za-z0-9_]{1,15}', account[0])
            or not re.fullmatch(r'[A-Za-z2-7]{16,64}', account[2])
        ):
            raise ValueError('凭据文件中的账号记录无效。')

    available = {profile['id'] for profile in profiles()}
    if drivers.status.get('bit_online') is False and any(not drivers.is_local(pid) for pid in records):
        raise ValueError('比特浏览器未连接，无法核对比特窗口。请启动比特浏览器后再导入。')
    counts = dict(imported=0, existing=0, missing=0)
    init()
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        for pid, record in records.items():
            if pid not in available:
                counts['missing'] += 1
                continue
            inserted = False
            if record.get('proxy'):
                inserted |= bool(db.execute('INSERT OR IGNORE INTO window_proxies VALUES (?,?)',
                                            (pid, record['proxy'])).rowcount)
            if record.get('account'):
                inserted |= bool(db.execute('INSERT OR IGNORE INTO window_accounts VALUES (?,?,?,?)',
                                            (pid, *record['account'])).rowcount)
            counts['imported' if inserted else 'existing'] += 1
    return counts


def state(pid):
    init()
    with store.connect() as db:
        row = db.execute('SELECT * FROM windows WHERE id=?',(pid,)).fetchone()
    return dict(row) if row else dict(id=pid,state='pending',reason='尚未检测，请配置或检测现有窗口。',checked=None)

def mark(pid, status, reason):
    init()
    with store.connect() as db:
        db.execute('INSERT OR REPLACE INTO windows VALUES(?,?,?,?)',(pid,status,reason,time.time()))

def listing():
    from worker import profiles
    init()
    with store.connect() as db:
        saved = dict(db.execute('SELECT id,line FROM window_proxies'))
        accounts = {row['id']: dict(row) for row in db.execute(
            'SELECT id, username, password AS account_password, twofa FROM window_accounts')}
        saved_platforms = dict(db.execute('SELECT id,platform FROM window_platforms'))
    windows = []
    for profile in profiles():
        line = saved.get(profile['id'])
        if line:
            host, _, username, password, _ = line.split('|')
            profile.update(proxy_ip=host, proxy_user=username, proxy_password=password)
        platform = saved_platforms.get(profile['id']) or profile.get('window_platform') or ''
        if platform in drivers.WINDOW_PLATFORMS:
            profile['window_platform'] = platform
            profile['window_platform_label'] = drivers.WINDOW_PLATFORMS[platform]['label']
        windows.append({**profile, **accounts.get(profile['id'], {}), **state(profile['id'])})
    return windows

def require_ready(ids):
    if not ids or any(state(i)['state'] != 'ready' for i in ids):
        raise ValueError('只能选择可使用窗口；请先在窗口管理中配置并检测。')

def proxy(value):
    parts = value.strip().split('|')
    if len(parts)!=5 or not parts[0].strip() or not parts[1].isdigit() or not 1<=int(parts[1])<=65535:
        raise ValueError('代理格式应为 主机|端口|用户名|密码|创建时间。')
    try:
        datetime.strptime(parts[4], '%Y-%m-%d %H:%M:%S')
    except ValueError:
        raise ValueError('代理创建时间格式应为 YYYY-MM-DD HH:MM:SS。') from None
    return dict(proxyMethod=2,proxyType='socks5',host=parts[0].strip(),port=int(parts[1]),proxyUserName=parts[2],proxyPassword=parts[3])

class PostCheckIncomplete(ValueError):
    pass


def check_own_post(page):
    from worker import check_access, handle_known_prompts, AccountUnavailable
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    page.goto('https://x.com/home', wait_until='domcontentloaded', timeout=45000)
    check_access(page)
    handle_known_prompts(page)
    profile_path = None
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        check_access(page)
        handle_known_prompts(page)
        candidate = page.evaluate("""() => {
            const link = document.querySelector('[data-testid="AppTabBar_Profile_Link"]');
            const switcher = document.querySelector('[data-testid="SideNav_AccountSwitcher_Button"]');
            const prefix = 'UserAvatar-Container-';
            const avatar = switcher?.querySelector('[data-testid^="' + prefix + '"]');
            return link?.getAttribute('href') ||
                   (avatar ? '/' + avatar.getAttribute('data-testid').slice(prefix.length) : '');
        }""")
        if candidate and re.fullmatch(r'/[A-Za-z0-9_]{1,15}', candidate):
            profile_path = candidate
            break
        page.wait_for_timeout(500)
    if not profile_path:
        raise PostCheckIncomplete('未能识别当前登录账号，暂无法确认冻结状态，请重试检测。')

    page.goto('https://x.com' + profile_path, wait_until='domcontentloaded', timeout=45000)
    check_access(page)
    primary = page.get_by_test_id('primaryColumn')
    handle_known_prompts(page)
    own_posts = primary.get_by_role('article').locator(f'a[href^="{profile_path}/status/" i]')
    try:
        own_posts.first.wait_for(state='visible', timeout=15000)
    except PlaywrightTimeout:
        check_access(page)
        raise PostCheckIncomplete('个人主页未找到本账号的作品，暂无法确认冻结状态。') from None

    paths = own_posts.evaluate_all("(links) => links.map(link => new URL(link.href).pathname)")
    post_path = next((path for path in paths if re.fullmatch(
        re.escape(profile_path) + r'/status/[0-9]+', path, re.I
    )), None)
    if not post_path:
        raise PostCheckIncomplete('未找到本账号的作品详情链接，暂无法确认冻结状态。')

    page.goto('https://x.com' + post_path, wait_until='domcontentloaded', timeout=45000)
    target_post = primary.get_by_role('article').filter(
        has=page.locator(f'a[href="{post_path}" i] time')
    )
    first_cell = primary.get_by_test_id('cellInnerDiv').first
    suspension = first_cell.get_by_text(re.compile(
        r'^This Post is from a suspended account\.?(?:\s+Learn more)?$', re.I
    ))
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        check_access(page)
        if urlparse(page.url).path.lower() != post_path.lower():
            break
        handle_known_prompts(page)
        if target_post.first.is_visible():
            return
        if suspension.first.is_visible():
            raise AccountUnavailable('账号已被冻结：打开本账号作品后，X 提示此作品来自已冻结的账号。')
        page.wait_for_timeout(500)
    raise PostCheckIncomplete('作品详情未正常加载，暂无法确认冻结状态，请重试检测。')


def save_token(pid, token, detail=None):
    # Verify login after loading the saved profile, as on a later reopen.
    drivers.driver_for(pid).update(pid, token=token)


def close_window_tabs(pid, keep_url=None):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        endpoint = drivers.open_endpoint(pid)
        browser = pw.chromium.connect_over_cdp(endpoint, is_local=True, timeout=30000)
        old_pages = [page for context in browser.contexts for page in context.pages]
        keep = next((page for page in old_pages if page.url == keep_url), None)
        if keep is None:
            # Keep Chromium open while closing the old tabs.
            keep = drivers.new_page(browser, pid)
            if keep_url:
                keep.goto(keep_url, wait_until='commit', timeout=15000)
        for page in old_pages:
            if page is not keep and not page.is_closed():
                page.close()
        if keep_url and (keep.is_closed() or keep.url != keep_url):
            raise RuntimeError('X 首页未能保留')


def close_window_on_home(pid):
    if drivers.is_alive(pid):
        close_window_tabs(pid, keep_url='https://x.com/home')
        drivers.close(pid)


def clear_window_data(pid):
    deadline = time.monotonic() + 15
    while drivers.is_alive(pid):
        if time.monotonic() >= deadline:
            raise TimeoutError('窗口未关闭')
        time.sleep(0.25)
    drivers.driver_for(pid).clear_data(pid)


def _has_socks_proxy(detail):
    return bool(detail.get('host') and detail.get('port') and detail.get('proxyType') == 'socks5')


def inspect_window(pid, token=''):
    from worker import check_access,handle_known_prompts,AccountUnavailable
    detail = drivers.driver_for(pid).detail(pid)
    local = drivers.is_local(pid)
    if token and (_has_socks_proxy(detail) or not local):
        save_token(pid, token, detail)
    if not _has_socks_proxy(detail):
        if local:
            message = '自建 Chrome 窗口需先配置 SOCKS5 代理，才能写入 X 登录信息并检测。' if token else '请先配置 SOCKS5 代理。'
        else:
            message = 'token 已保存至比特窗口，请配置 SOCKS5 代理后检测登录。' if token else '请先配置 SOCKS5 代理。'
        mark(pid,'pending',message)
        return
    from playwright.sync_api import sync_playwright

    page = None
    try:
        with sync_playwright() as pw:
            endpoint=drivers.open_endpoint(pid)
            browser=pw.chromium.connect_over_cdp(endpoint,is_local=True,timeout=30000)
            page=drivers.new_page(browser, pid)
            try:
                # The composer mask intercepts Cookie banner clicks on fresh profiles.
                check_own_post(page)
                try:
                    page.goto('https://x.com/compose/post',wait_until='domcontentloaded',timeout=60000)
                except Exception:
                    check_access(page)
                deadline=time.monotonic()+45
                while time.monotonic()<deadline:
                    check_access(page)
                    if '/i/flow/login' in page.url or '/login' == urlparse(page.url).path:
                        mark(pid,'pending','X 登录已失效，请重新配置 token。')
                        return
                    handle_known_prompts(page)
                    editor=page.get_by_test_id('tweetTextarea_0')
                    if editor.count() and editor.first.is_visible():
                        break
                    page.wait_for_timeout(750)
                else:
                    raise TimeoutError()
            finally:
                if page and not page.is_closed():
                    page.close()
    except AccountUnavailable as e:
        mark(pid,'delete',str(e))
    except PostCheckIncomplete as e:
        mark(pid,'pending',str(e))
    except Exception:
        # Inconclusive checks cannot certify eligibility, and never imply suspension.
        mark(pid,'pending','检测未完成：网络、页面或登录异常；请重试检测。')
    else:
        message = '检测通过：已登录，发帖框与本账号作品可正常打开。'
        try:
            close_window_on_home(pid)
        except Exception:
            message += ' 未能整理标签页并自动关窗，请手动检查。'
        else:
            message += ' 比特窗口已关闭。'
        mark(pid, 'ready', message)

def browse_window(pid, minutes):
    from playwright.sync_api import sync_playwright
    from worker import check_access, AccountUnavailable, LoginRequired

    opened_here = not drivers.is_alive(pid)
    endpoint = drivers.open_endpoint(pid)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(endpoint, is_local=True, timeout=15000)
            page = drivers.new_page(browser, pid)
            try:
                page.goto('https://x.com/home', wait_until='domcontentloaded', timeout=15000)
                check_access(page)
                if urlparse(page.url).hostname not in ('x.com', 'www.x.com'):
                    raise ValueError('X did not load')
                page.get_by_test_id('primaryColumn').get_by_role('article').first.wait_for(timeout=12000)
                deadline = time.monotonic() + minutes * 60
                while not browse_stop.is_set() and time.monotonic() < deadline:
                    check_access(page)
                    if urlparse(page.url).path != '/home':
                        return '浏览已停止：页面已离开 X 首页。'
                    page.mouse.wheel(0, 550)
                    browse_stop.wait(max(0, min(5, deadline - time.monotonic())))
                return '浏览已停止。' if browse_stop.is_set() else '已完成时间线浏览。'
            finally:
                page.close()
    except (AccountUnavailable, LoginRequired):
        return '浏览已停止：请手动检查登录、账号状态或安全验证。'
    finally:
        if opened_here:
            drivers.close(pid)


def stop_browsing():
    if not job['running'] or job.get('action') != 'browse':
        raise ValueError('当前没有运行中的养号任务。')
    browse_stop.set()


def prepare(body):
    from worker import profiles
    action=body.get('action')
    if action not in ('create','configure','edit','detect','delete','browse'):
        raise ValueError('无效窗口操作。')
    available={r['id']:r for r in profiles()}
    ids=body.get('ids',[])
    if not isinstance(ids,list) or len(set(ids))!=len(ids) or any(i not in available for i in ids):
        raise ValueError('窗口选择无效，请刷新。')
    ids=sorted(ids,key=lambda i:int(available[i].get('seq') or 0))
    names=[s.strip() for s in str(body.get('names','')).splitlines() if s.strip()]
    n=len(names) if action=='create' else len(ids)
    if not 1<=n<=200:
        raise ValueError('请选择 1–200 个窗口或每行填写一个新窗口名。')
    if action=='edit' and n!=1:
        raise ValueError('修改备注和代理时请选择一个窗口。')
    if any(len(s)>100 for s in names):
        raise ValueError('窗口名最长 100 字。')
    proxies=[s.strip() for s in str(body.get('proxies','')).splitlines() if s.strip()]
    tokens=[s.strip() for s in str(body.get('tokens','')).splitlines() if s.strip()]
    if action == 'create':
        opts = create_options(body)
        if tokens and not drivers.get_window_platform(opts['platform'])['allows_x_token']:
            raise ValueError('只有选择推特网址时，才可填写 X 登录信息（token）。')
    for values in (proxies,tokens):
        if values and len(values)!=n:
            raise ValueError('代理和 token 须各按行与窗口数量一致；不修改的整项可留空。')
    patches=[(s, proxy(s)) for s in proxies]
    tokens = [parse_login(line) for line in tokens]
    if action=='delete' and any(state(i)['state']!='delete' for i in ids):
        raise ValueError('只能删除待删除状态的窗口。')
    if action=='delete' and body.get('confirm') is not True:
        raise ValueError('请确认删除选中的窗口。')
    return action,ids,names,patches,tokens,str(body.get('remark',''))[:2000]

def require_unmanaged(ids):
    # A lock without a profile set belongs to a create or credential import.
    reserved = managed_profiles
    if operation_lock.locked() and (reserved is None or reserved.intersection(ids)):
        raise ValueError('所选窗口正在管理，请稍后再发布。')


def release_management():
    global managed_profiles
    managed_profiles = None
    operation_lock.release()


def manual_check(body):
    global managed_profiles
    from worker import profiles, publisher

    pid = body.get('id')
    action = body.get('action')
    if action not in ('open', 'confirm'):
        raise ValueError('无效的手动检测操作。')
    labels = {'pending': '待配置', 'ready': '可使用', 'delete': '待删除'}
    results = body.get('results', [{'id': pid, 'state': body.get('state')}])
    if action == 'open':
        results = [{'id': pid}]
    elif body.get('confirmed') is not True:
        raise ValueError('请确认手动检测结果。')
    if not isinstance(results, list) or not 1 <= len(results) <= 200:
        raise ValueError('请选择 1–200 个窗口。')
    ids = set()
    for row in results:
        target = row.get('id') if isinstance(row, dict) else None
        if not isinstance(target, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', target) or target in ids:
            raise ValueError('请选择有效且不重复的窗口。')
        if action == 'confirm' and (not isinstance(row.get('state'), str) or row['state'] not in labels):
            raise ValueError('请选择有效的窗口状态。')
        ids.add(target)

    with publisher.lock:
        if ids.intersection(publisher.reserved_profiles()):
            raise ValueError('所选窗口中有窗口已被发布队列占用。')
        if not operation_lock.acquire(blocking=False):
            raise ValueError('窗口操作正在执行，请稍候。')
        managed_profiles = ids
    try:
        if action == 'open':
            drivers.open_endpoint(pid)
            return
        if not ids.issubset(profile['id'] for profile in profiles()):
            raise ValueError('有窗口已不存在，请刷新列表。')
        init()
        checked = time.time()
        with store.connect() as db:
            db.executemany('INSERT OR REPLACE INTO windows VALUES(?,?,?,?)', [
                (row['id'], row['state'], f'人工检测：已手动标为「{labels[row["state"]]}」。', checked)
                for row in results
            ])
    finally:
        release_management()


def create_options(body):
    kind = body.get('driver') or 'bitbrowser'
    if kind not in drivers.DRIVERS:
        raise ValueError('浏览器驱动类型无效。')
    platform = body.get('platform') or 'x'
    drivers.get_window_platform(platform)
    language = body.get('language') or 'zh-CN'
    timezone = str(body.get('timezone') or '').strip()
    if kind == 'local_chrome':
        from drivers.local_chrome import validate_locale
        validate_locale(language, timezone)
    return {'driver': kind, 'platform': platform, 'language': language, 'timezone': timezone}


def proxy_exit_ip(pid):
    """经窗口所配置的上游 SOCKS5 访问检测服务，返回代理出口 IP。"""
    from drivers.proxy_bridge import probe_exit_ip

    if not isinstance(pid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', pid):
        raise ValueError('窗口编号无效。')
    upstream = None
    if drivers.is_local(pid):
        upstream = drivers.LOCAL.proxy_of(pid)
    else:
        init()
        with store.connect() as db:
            row = db.execute('SELECT line FROM window_proxies WHERE id=?', (pid,)).fetchone()
        if row:
            host, port, username, password, _ = row['line'].split('|')
            upstream = (host.strip(), int(port), username, password)
    if not upstream:
        raise ValueError('该窗口没有可检测的代理账密记录。比特窗口需先在本工具中配置过代理。')
    try:
        return probe_exit_ip(upstream)
    except Exception as exc:
        raise ValueError('代理检测失败：' + (str(exc)[:120] or type(exc).__name__)) from None


def start(body):
    global managed_profiles
    from worker import publisher

    args = prepare(body)
    action, ids, *_ = args
    create_opts = create_options(body) if action == 'create' else None
    minutes = body.get('minutes', 2)
    if action == 'browse' and (type(minutes) is not int or not 1 <= minutes <= 15):
        raise ValueError('每个窗口的浏览时长须为 1–15 分钟。')
    with publisher.lock:
        if action != 'create' and publisher.reserved_profiles().intersection(ids):
            raise ValueError('所选窗口中有窗口已被发布队列占用，请取消勾选后重试。')
        if not operation_lock.acquire(blocking=False):
            raise ValueError('窗口操作正在执行，请稍候。')
        try:
            managed_profiles = None if action == 'create' else set(ids)
            workers = min(DETECTION_WORKERS, len(ids)) if action == 'detect' else 1
            job.update(running=True, results=[], action=action, total=len(ids), workers=workers,
                       run_id=str(time.time_ns()), deleted_proxies=[], current=None)
            if action == 'browse':
                browse_stop.clear()
            threading.Thread(target=perform,args=args,kwargs={'minutes': minutes, 'create_opts': create_opts},daemon=True).start()
        except Exception:
            job['running'] = False
            release_management()
            raise

def detect_windows(ids, tokens):
    with ThreadPoolExecutor(max_workers=min(DETECTION_WORKERS, len(ids))) as pool:
        pending = {
            pool.submit(inspect_window, pid, tokens[index][1] if tokens else ''): pid
            for index, pid in enumerate(ids)
        }
        for future in as_completed(pending):
            pid = pending[future]
            try:
                future.result()
                message = state(pid)['reason']
            except Exception:
                message = '检测失败，请检查浏览器或重试。'
            job['results'].append({'id': pid, 'name': pid, 'message': message})


def perform(action,ids,names,patches,tokens,remark,minutes=2,create_opts=None):
    try:
        if action == 'detect':
            detect_windows(ids, tokens)
            return
        if action == 'browse':
            for pid in ids:
                if browse_stop.is_set():
                    message = '已取消，未打开窗口。'
                else:
                    job['current'] = pid
                    try:
                        message = browse_window(pid, minutes)
                    except Exception:
                        message = '浏览未完成，请检查浏览器窗口、登录状态和网络。'
                job['results'].append({'id': pid, 'message': message})
            return
        for index in range(len(names) if action=='create' else len(ids)):
            pid=None if action=='create' else ids[index]
            account, token = tokens[index] if tokens else (None, '')
            failure = '操作失败，请检查浏览器、窗口状态和输入；未输出凭据。'
            try:
                if action=='create':
                    opts = create_opts or {'driver': 'bitbrowser', 'platform': 'x'}
                    driver = drivers.get(opts['driver'])
                    platform = opts.get('platform') or 'x'
                    spec = drivers.get_window_platform(platform)
                    if not spec['allows_x_token']:
                        account, token = None, ''
                    proxy_patch = patches[index][1] if patches else None
                    if driver is drivers.LOCAL and token and not proxy_patch:
                        failure = '自建 Chrome 窗口写入 X 登录信息前需先填写 SOCKS5 代理。'
                        raise ValueError(failure)
                    if driver is drivers.LOCAL:
                        failure = '创建自建 Chrome 窗口失败，请检查语言、时区和代理格式。'
                    pid = driver.create(names[index], remark, proxy_patch,
                                        language=opts.get('language', 'zh-CN'),
                                        timezone=opts.get('timezone', ''),
                                        platform=platform)
                    save_window_platform(pid, platform)
                    mark(pid, 'ready', f'窗口已创建（{spec["label"]}），默认可使用。')
                    if patches:
                        save_proxy(pid, patches[index][0])
                    if token:
                        failure = '窗口已创建，但写入 X 登录信息失败，请在「配置」中重新提交。'
                        save_token(pid, token)
                        save_account(pid, account)
                elif action=='delete':
                    driver = drivers.driver_for(pid)
                    with store.connect() as db:
                        saved = db.execute('SELECT line FROM window_proxies WHERE id=?', (pid,)).fetchone()
                    if saved:
                        line = saved['line']
                    else:
                        detail = driver.detail(pid)
                        # BitBrowser may return an encoded password for an existing profile.
                        line = '|'.join(str(detail.get(field) or '') for field in
                                        ('host', 'port', 'proxyUserName')) + '||'
                        if not detail.get('host') or detail.get('proxyType') == 'noproxy':
                            line = ''
                    if driver.is_alive(pid):
                        driver.close(pid)
                    driver.delete(pid)
                    if line:
                        job['deleted_proxies'].append(line)
                    with store.connect() as db:
                        db.execute('DELETE FROM window_proxies WHERE id=?', (pid,))
                        db.execute('DELETE FROM window_accounts WHERE id=?', (pid,))
                        db.execute('DELETE FROM window_platforms WHERE id=?', (pid,))
                        db.execute('DELETE FROM windows WHERE id=?',(pid,))
                elif action in ('configure','edit'):
                    driver = drivers.driver_for(pid)
                    replace_account = action == 'configure' and bool(patches and token)
                    if patches or tokens:
                        mark(pid,'pending','配置已开始，等待重新检测。')
                        # Close before saving so a running session cannot overwrite the new settings.
                        if driver.is_alive(pid):
                            if replace_account:
                                failure = '关闭旧标签页失败，请关闭该浏览器窗口后重新提交代理和登录信息。'
                                close_window_tabs(pid)
                                failure = '关闭浏览器窗口失败，请关闭后重新提交代理和登录信息。'
                            driver.close(pid)
                    if replace_account:
                        failure = '清空窗口数据失败。请确认窗口已关闭、浏览器支持清理接口，再重新提交代理和登录信息。'
                        clear_window_data(pid)
                        failure = '旧窗口数据已清空，但保存新配置未完成。请重新提交代理和登录信息。'
                    driver.update(pid,
                                  proxy=patches[index][1] if patches else None,
                                  remark=remark if action == 'edit' else None,
                                  token=token if replace_account else None,
                                  fresh_session=replace_account)
                    if replace_account:
                        with store.connect() as db:
                            db.execute('INSERT OR REPLACE INTO window_proxies VALUES (?,?)', (pid, patches[index][0]))
                            if account:
                                db.execute('INSERT OR REPLACE INTO window_accounts VALUES (?,?,?,?)', (pid, *account))
                            else:
                                db.execute('DELETE FROM window_accounts WHERE id=?', (pid,))
                        failure = '新代理和登录信息已保存，但检测未完成，请重新检测。'
                    elif patches:
                        save_proxy(pid, patches[index][0])
                    if action == 'configure' or patches:
                        inspect_window(pid, '' if replace_account else token)
                        if not replace_account:
                            save_account(pid, account)
                current=state(pid) if action!='delete' else {'reason':'已删除'}
                job['results'].append({'id':pid,'name':names[index] if action=='create' else pid,'message':current['reason']})
            except Exception:
                job['results'].append({'id':pid,'message':failure})
    finally:
        tokens.clear()
        patches.clear()
        job['current'] = None
        job['running']=False
        release_management()
