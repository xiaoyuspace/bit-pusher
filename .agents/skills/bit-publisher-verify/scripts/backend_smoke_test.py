"""比特发布台后端冒烟测试（隔离临时数据库，不触碰本机真实 data 目录，不访问外网）。

用法（仓库根目录）：.venv\\Scripts\\python.exe .agents\\skills\\bit-publisher-verify\\scripts\\backend_smoke_test.py
"""
import io
import json
import shutil
import subprocess
import sys
import tempfile
import time
from email.message import Message
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))

import drivers
import hotspot
import humanize
import platforms
import server
import store
import window_manager as wm
from drivers import local_chrome
from hotspot import browser_collect, sources

PASSED = []


def ok(name):
    PASSED.append(name)
    print('PASS', name)


def expect_error(fn, *args, contains=''):
    try:
        fn(*args)
    except (ValueError, TypeError) as exc:
        assert contains in str(exc), f'错误信息不符：{exc}'
        return
    raise AssertionError(f'{fn.__name__} 应当抛出异常')


def invoke(method, path, payload=None, token=None):
    body = b'' if payload is None else json.dumps(payload).encode('utf-8')
    handler = object.__new__(server.Handler)
    handler.path, handler.command, handler.request_version = path, method, 'HTTP/1.1'
    headers = Message()
    headers['Host'] = f'127.0.0.1:{server.PORT}'
    headers['Content-Length'] = str(len(body))
    if token:
        headers['X-Publisher-Token'] = token
    handler.headers = headers
    handler.rfile, handler.wfile = io.BytesIO(body), io.BytesIO()
    captured = {}

    def send(value, status=200, mime='application/json; charset=utf-8'):
        captured['status'] = status
        captured['body'] = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode()

    handler.send = send
    handler.do_GET() if method == 'GET' else handler.do_POST()
    raw = captured['body']
    try:
        return captured['status'], json.loads(raw.decode('utf-8'))
    except ValueError:
        return captured['status'], raw.decode('utf-8', 'replace')


def test_settings():
    s = store.get_settings()
    assert s['humanize_pace'] == 'standard' and s['hotspot_interval'] == 60 and s['hotspot_auto'] is False
    assert set(s['hotspot_keywords']) == {'无雾未删减漫剧', '海外版漫剧', '抓三', '漫剧', '吃瓜'}
    assert s['hotspot_keep_unmatched'] is True and s['hotspot_use_window_proxy'] is True
    assert 'bilibili' in s['hotspot_hotlists'] and '招聘' in s['hotspot_exclude_keywords']
    s = store.update_settings({'humanize_pace': 'fast', 'hotspot_interval': 30, 'hotspot_hotlists': {'x': False}})
    assert s['humanize_pace'] == 'fast' and s['hotspot_interval'] == 30
    assert s['hotspot_hotlists'] == {'weibo': False, 'douyin': False, 'bilibili': False, 'x': False}
    store.update_settings({'hotspot_hotlists': {'weibo': True, 'douyin': True, 'bilibili': True, 'x': True},
                           'hotspot_exclude_keywords': ['招聘', '广告']})
    assert store.get_settings()['hotspot_exclude_keywords'] == ['招聘', '广告']
    expect_error(store.update_settings, {'hotspot_interval': 5}, contains='15–720')
    expect_error(store.update_settings, {'hotspot_http_proxy': 'socks5://1.2.3.4:1080'}, contains='HTTP 代理')
    expect_error(store.update_settings, {'chrome_path': r'C:\Windows\notepad.exe'}, contains='chrome.exe')
    expect_error(store.update_settings, {'hotspot_keywords': {'坏：名': ['a']}}, contains='冒号')
    expect_error(store.update_settings, {'hotspot_exclude_keywords': 'bad'}, contains='排除关键词')
    expect_error(store.update_settings, {'unknown_key': 1}, contains='未知配置项')
    store.update_settings({'hotspot_http_proxy': 'http://127.0.0.1:7890', 'hotspot_profile': 'lc_0123456789abcdef'})
    assert store.get_settings()['hotspot_http_proxy'] == 'http://127.0.0.1:7890'
    store.update_settings({'hotspot_http_proxy': '', 'hotspot_profile': ''})
    ok('settings 校验与读写')


def test_local_driver():
    script = local_chrome.fingerprint_script(local_chrome.generate_fingerprint('en-US', 'America/New_York'))
    fp_file = store.DATA / 'fp_check.js'
    fp_file.write_text(script, encoding='utf-8')
    if shutil.which('node'):
        result = subprocess.run(['node', '--check', str(fp_file)], capture_output=True, text=True)
        assert result.returncode == 0, '指纹脚本语法错误：' + result.stderr
    expect_error(local_chrome.generate_fingerprint, 'fr-FR', '', contains='浏览器语言')
    expect_error(local_chrome.generate_fingerprint, 'zh-CN', 'bad tz!', contains='时区')

    proxy = wm.proxy('1.2.3.4|1080|user|pass|2026-12-06 21:57:26')
    pid = drivers.LOCAL.create('测试窗口', '备注', proxy, language='zh-CN', timezone='')
    assert local_chrome.LOCAL_ID.fullmatch(pid) and drivers.is_local(pid)
    assert drivers.driver_for(pid) is drivers.LOCAL and drivers.driver_for('abc123') is drivers.BIT
    rows = drivers.LOCAL.list_profiles()
    assert rows[0]['seq'] == 10001 and rows[0]['proxy_ip'] == '1.2.3.4' and rows[0]['driver'] == 'local_chrome'
    assert drivers.LOCAL.detail(pid) == {'host': '1.2.3.4', 'port': 1080, 'proxyType': 'socks5', 'proxyUserName': 'user'}
    assert drivers.LOCAL.proxy_of(pid) == ('1.2.3.4', 1080, 'user', 'pass')
    assert drivers.LOCAL.is_alive(pid) is False

    drivers.LOCAL.update(pid, proxy=wm.proxy('5.6.7.8|2000|u2|p2|2026-12-06 21:57:26'), remark='新备注')
    assert drivers.LOCAL.proxy_of(pid) == ('5.6.7.8', 2000, 'u2', 'p2')

    # 比特浏览器离线时，合并列表仍返回自建窗口，不抛异常
    merged = drivers.list_profiles()
    assert drivers.status['bit_online'] is False and any(p['id'] == pid for p in merged)

    no_proxy = drivers.LOCAL.create('无代理', '', None)
    try:
        drivers.LOCAL.open(no_proxy)
        raise AssertionError('无代理窗口不应启动')
    except ValueError as exc:
        assert '拒绝启动' in str(exc)

    drivers.LOCAL.clear_data(pid)
    assert (local_chrome.profile_root() / pid / 'user-data').is_dir()
    drivers.LOCAL.delete(no_proxy)
    assert not (local_chrome.profile_root() / no_proxy).exists()
    assert wm.create_options({'driver': 'local_chrome', 'language': 'ja-JP', 'timezone': 'Asia/Tokyo'})['driver'] == 'local_chrome'
    assert wm.create_options({'driver': 'local_chrome'})['platform'] == 'x'
    for plat in ('x', 'bilibili', 'weibo', 'collector'):
        assert wm.create_options({'driver': 'local_chrome', 'platform': plat})['platform'] == plat
    expect_error(wm.create_options, {'driver': 'other'}, contains='驱动')
    expect_error(wm.create_options, {'driver': 'local_chrome', 'platform': 'tiktok'}, contains='平台网址')
    expect_error(wm.proxy_exit_ip, 'abc123', contains='代理账密')
    try:
        print('  本机 Chrome：', local_chrome.find_chrome())
    except ValueError as exc:
        print('  本机 Chrome 未检测到：', exc)
    ok('自建 Chrome 驱动（记录、指纹、代理校验、离线合并）')
    return pid


def test_parsers():
    x_payload = {'data': {'search_by_raw_query': {'search_timeline': {'timeline': {'instructions': [{'entries': [
        {'content': {'itemContent': {'tweet_results': {'result': {
            '__typename': 'Tweet', 'rest_id': '1900000000000000001',
            'core': {'user_results': {'result': {'core': {'screen_name': 'MangaHub'}}}},
            'views': {'count': '12345'},
            'legacy': {'full_text': '漫剧合集更新 https://t.co/abc', 'favorite_count': 520, 'retweet_count': 30,
                       'reply_count': 12, 'created_at': 'Wed Dec 03 08:00:00 +0000 2026',
                       'extended_entities': {'media': [{'type': 'video'}]}}}}}}},
        {'content': {'itemContent': {'tweet_results': {'result': {
            '__typename': 'TweetWithVisibilityResults', 'tweet': {
                '__typename': 'Tweet', 'rest_id': '1900000000000000002',
                'core': {'user_results': {'result': {'legacy': {'screen_name': 'Other'}}}},
                'legacy': {'full_text': '另一条', 'favorite_count': 3}}}}}}},
    ]}]}}}}}
    rule = {'mode': 'keyword', 'min_likes': 0}
    items = browser_collect.parse_x_payloads([x_payload], rule)
    assert len(items) == 2 and items[0]['url'] == 'https://x.com/MangaHub/status/1900000000000000001'
    assert items[0]['has_video'] and items[0]['likes'] == 520 and items[0]['views'] == 12345
    assert items[0]['content'] == '漫剧合集更新'
    only = browser_collect.parse_x_payloads([x_payload], {'mode': 'account'}, handle='mangahub')
    assert len(only) == 1

    douyin_payload = {'data': [{'aweme_info': {'aweme_id': '7400000000000000001', 'desc': '吃瓜现场\n第二行',
                                               'create_time': 1764748800, 'author': {'nickname': '瓜田'},
                                               'statistics': {'digg_count': 8800, 'comment_count': 120,
                                                              'share_count': 45, 'play_count': 99999}}}]}
    items = browser_collect.parse_douyin_payloads([douyin_payload], {'mode': 'keyword'})
    assert items[0]['title'] == '吃瓜现场' and items[0]['url'].endswith('/7400000000000000001') and items[0]['likes'] == 8800

    weibo = {'ok': 1, 'data': {'cards': [{'card_group': [{'mblog': {
        'id': '5100000000000001', 'text': '无删减<br/>完整版 <a href="#">链接</a>', 'user': {'screen_name': '博主'},
        'attitudes_count': '1.2万', 'comments_count': 30, 'reposts_count': 5, 'page_info': {'type': 'video'},
        'created_at': '12-03'}}]}]}}
    items = sources.parse_weibo(weibo, {'mode': 'keyword'})
    assert items[0]['likes'] == 12000 and items[0]['has_video'] and items[0]['content'] == '无删减\n完整版 链接'
    try:
        sources.parse_weibo({'ok': 0}, {'mode': 'keyword'})
        raise AssertionError('应提示需要访客验证')
    except sources.SourceBlocked:
        pass

    assert browser_collect.x_handle('https://x.com/Example_1/status/1') == 'Example_1'
    assert browser_collect.x_list_id('https://x.com/i/lists/1823456789012345678') == '1823456789012345678'
    assert browser_collect.douyin_sec_uid('https://www.douyin.com/user/MS4wLjABAAAAabcdefghijKLMN?from=1').startswith('MS4wLj')
    assert sources.weibo_uid('https://weibo.com/u/1234567890') == '1234567890'
    assert sources.bilibili_mid('https://space.bilibili.com/987654321') == '987654321'
    assert sources.to_int('3.5万') == 35000 and sources.to_int('1,234') == 1234 and sources.to_int(None) == 0

    from datetime import datetime as _dt
    q = browser_collect.build_x_search_query(
        {'target': '海外版漫剧', 'min_likes': 50, 'options': {'video_only': True, 'lang': 'zh', 'days': 3}},
        today=_dt(2026, 12, 5),
    )
    assert 'min_faves:50' in q and 'filter:videos' in q and 'lang:zh' in q and 'since:2026-12-02' in q

    html = ('<div><ol class="trend-card__list"><li><a href="https://twitter.com/search?q=%23A" class="trend-link">#漫剧</a>'
            '<span class="tweet-count" data-count="15000">15K</span></li><li><a href="x">吃瓜 &amp; 热议</a></li></ol>'
            '<ol class="trend-card__list"><li><a>旧的</a></li></ol></div>')
    gdt_html = '<table class="trends"><tr><td><a class="string">#海外版漫剧</a><span class="desc">25K tweets</span></td></tr></table>'
    assert [t['title'] for t in sources.parse_getdaytrends(gdt_html)] == ['#海外版漫剧']
    assert sources.parse_getdaytrends(gdt_html)[0]['heat'] == 25000
    original = sources.read
    sources.read = lambda *a, **k: html.encode('utf-8')
    try:
        trends = sources.fetch_x_trends('', 'taiwan')
    finally:
        sources.read = original
    assert [t['title'] for t in trends] == ['#漫剧', '吃瓜 & 热议'] and trends[0]['heat'] == 15000

    # 免登录 X 推文发现 + FxTwitter 解析
    ddg_html = '<a href="https://x.com/DramaBot/status/1900000000000000099">post</a>'
    assert sources.extract_x_status_links(ddg_html) == [('DramaBot', '1900000000000000099')]
    fx_item = sources.parse_fxtwitter({'tweet': {
        'id': '1900000000000000099', 'text': '无雾未删减漫剧全集', 'likes': 888, 'replies': 20, 'retweets': 50,
        'views': 99000, 'author': {'screen_name': 'DramaBot'}, 'media': {'videos': [{'url': 'v.mp4'}]},
    }}, {'mode': 'keyword'})
    assert fx_item['has_video'] is True and fx_item['likes'] == 888 and fx_item['author'] == '@DramaBot'

    # B 站热门 / 热搜 / 搜索解析
    bili_pop = sources.parse_bilibili_popular({'data': {'list': [
        {'bvid': 'BV1xx411c7mD', 'title': '海外版漫剧全集', 'owner': {'name': '漫剧君'}, 'tname': '动画',
         'desc': '无删减', 'pubdate': 1764748800, 'stat': {'view': 50000, 'like': 2300, 'reply': 88, 'share': 40}},
    ]}})
    assert len(bili_pop) == 1 and bili_pop[0]['has_video'] is True and bili_pop[0]['views'] == 50000
    assert sources.parse_bilibili_hotword({'list': [{'show_name': '抓小三名场面'}]})[0]['title'] == '抓小三名场面'
    bili_s = sources.parse_bilibili_search({'code': 0, 'data': {'result': [
        {'bvid': 'BV1aa411c7mD', 'title': '<em>漫剧</em>合集', 'author': 'UP1', 'play': '2.1万', 'like': 500, 'review': 12},
    ]}}, {'mode': 'keyword'})
    assert bili_s[0]['title'] == '漫剧合集' and bili_s[0]['views'] == 21000

    # 微博文娱榜 + 抖音上升热点解析
    wb_ent = sources.parse_weibo_mobile_hot({'data': {'cards': [{'card_group': [
        {'desc': '街头抓三热议', 'desc_extr': '120万', 'icon_desc': '热'}]}]}}, '微博文娱')
    assert wb_ent[0]['author'] == '微博文娱' and wb_ent[0]['heat'] == 1200000
    dy_hot = sources.parse_douyin_hot_data({'data': {
        'word_list': [{'word': '漫剧爆火', 'sentence_id': '1', 'hot_value': 9999}],
        'trending_list': [{'word': '抓三现场', 'sentence_id': '2', 'hot_value': 5555}],
    }})
    assert {i['author'] for i in dy_hot} == {'抖音热榜', '抖音上升热点'}
    ok('热点解析（X GraphQL/FxTwitter/多源趋势 / 抖音+上升 / 微博+文娱 / B站热门+搜索）')


def test_hotspot_store_and_job():
    keywords = store.get_settings()['hotspot_keywords']
    assert hotspot.classify('某某官宣恋情', keywords) == ('吃瓜', '官宣')
    assert hotspot.classify('海外版漫剧全集更新', keywords) == ('海外版漫剧', '海外版漫剧')
    assert hotspot.classify('无雾未删减漫剧合集', keywords) == ('无雾未删减漫剧', '无雾')
    assert hotspot.classify('原配街头抓三现场', keywords) == ('抓三', '抓三')
    assert hotspot.classify('今日天气', keywords) == (None, '')
    assert hotspot.is_excluded('某公司招聘广告', ['招聘', '广告']) is True

    fake = {
        'weibo': ('微博热搜+文娱', lambda proxy, region, socks=None: [
            sources.make_item(platform='weibo', external_id='hot:A', title='某明星官宣恋情', heat=100, hot_rank=1),
            sources.make_item(platform='weibo', external_id='hot:AD', title='某公司招聘启事', heat=90, hot_rank=2),
            sources.make_item(platform='weibo', external_id='hot:B', title='今日普通新闻', heat=50, hot_rank=3)]),
        'douyin': ('抖音热榜+上升', lambda proxy, region, socks=None: [
            sources.make_item(platform='douyin', external_id='hot:C', title='某明星官宣恋情实锤', heat=80, hot_rank=1),
            sources.make_item(platform='douyin', external_id='hot:D', title='国漫新番定档', heat=70, hot_rank=2)]),
        'bilibili': ('B 站热门+热搜', lambda proxy, region, socks=None: [
            sources.make_item(platform='bilibili', external_id='bv:BV1', title='海外版漫剧高能剪辑', heat=60000, hot_rank=1, has_video=True)]),
        'x': ('X 趋势', lambda proxy, region, socks=None: (_ for _ in ()).throw(OSError('timed out'))),
    }
    original = sources.HOTLISTS
    sources.HOTLISTS = fake
    try:
        hotspot.start('manual', {'hotlist': True, 'rules': False})
        deadline = time.time() + 10
        while hotspot.job['running'] and time.time() < deadline:
            time.sleep(0.05)
        # 招聘广告被排除；今日普通新闻保留在「其他」；共 5 条入池
        assert not hotspot.job['running'] and hotspot.job['new'] == 5, hotspot.job
        assert any('X 趋势采集失败' in line for line in hotspot.job['results'])
        items = hotspot.list_items()
        assert '某公司招聘启事' not in {i['title'] for i in items}
        assert {'吃瓜', '漫剧', '海外版漫剧', '其他'} <= {i['category'] for i in items}
        # 跨平台共振：微博与抖音都有「某明星官宣恋情」
        weibo_star = [i for i in items if i['external_id'] == 'hot:A'][0]
        assert 'douyin' in weibo_star['cross_platforms'], weibo_star
        # 再次采集：去重，只刷新热度，不重复新增
        hotspot.start('manual', {'hotlist': True, 'rules': False})
        deadline = time.time() + 10
        while hotspot.job['running'] and time.time() < deadline:
            time.sleep(0.05)
        assert hotspot.job['new'] == 0 and len(hotspot.list_items()) == 5
    finally:
        sources.HOTLISTS = original

    first = hotspot.list_items()[0]
    hotspot.update_items([first['id']], resource_note='https://pan.example.com/s/abc')
    hotspot.update_items([first['id']], status='ready')
    refreshed = [i for i in hotspot.list_items() if i['id'] == first['id']][0]
    assert refreshed['status'] == 'ready' and refreshed['resource_note'].endswith('/abc')
    expect_error(hotspot.update_items, [first['id']], 'bad', contains='状态')
    expect_error(hotspot.update_items, [], 'ready', contains='1–1000')

    # 规则 CRUD（含 X 列表、B站与 options）
    rule_id = hotspot.save_rule({'platform': 'x', 'mode': 'list', 'target': 'https://x.com/i/lists/1823456789012345678',
                                 'category': '海外版漫剧', 'min_likes': 50,
                                 'options': {'video_only': True, 'sort': 'latest', 'days': 7, 'lang': 'zh'}})
    expect_error(hotspot.save_rule, {'platform': 'weibo', 'mode': 'list', 'target': '12345678', 'category': '吃瓜'}, contains='只有 X')
    expect_error(hotspot.save_rule, {'platform': 'douyin', 'mode': 'account', 'target': 'bad', 'category': '漫剧'}, contains='sec_uid')
    saved_rule = hotspot.list_rules()[0]
    assert saved_rule['options']['video_only'] is True and saved_rule['options']['days'] == 7

    # 规则执行：未设采集窗口时，X 列表规则跳过并提示；X 关键词自动走免登录链路（mock）
    kw_id = hotspot.save_rule({'platform': 'x', 'mode': 'keyword', 'target': '抓三 现场', 'category': '抓三',
                               'min_likes': 10, 'options': {'video_only': True, 'sort': 'top', 'days': 7, 'lang': 'zh'}})
    orig_x_nologin = sources.fetch_x_rule_nologin
    sources.fetch_x_rule_nologin = lambda rule, proxy='', socks_upstream=None: [
        sources.make_item(platform='x', source='keyword', external_id='x999', author='@Gua',
                          title='抓三现场视频', content='抓三现场视频', url='https://x.com/Gua/status/999',
                          likes=120, has_video=True),
        sources.make_item(platform='x', source='keyword', external_id='x998', author='@Text',
                          title='纯文字无视频', content='纯文字', url='https://x.com/Text/status/998',
                          likes=200, has_video=False),
    ]
    try:
        hotspot.start('manual', {'hotlist': False, 'rules': True})
        deadline = time.time() + 10
        while hotspot.job['running'] and time.time() < deadline:
            time.sleep(0.05)
    finally:
        sources.fetch_x_rule_nologin = orig_x_nologin
    by_id = {r['id']: r for r in hotspot.list_rules()}
    assert '采集窗口' in by_id[rule_id]['last_result']
    assert '免登录' in by_id[kw_id]['last_result'] and '达标 1 条' in by_id[kw_id]['last_result'], by_id[kw_id]
    hotspot.delete_rule(rule_id)
    hotspot.delete_rule(kw_id)

    # 五赛道预设规则包一键导入与去重
    imported = hotspot.import_preset_rules('all')
    assert imported['added'] >= 15 and imported['skipped'] == 0
    again = hotspot.import_preset_rules('manju')
    assert again['added'] == 0 and again['skipped'] >= 4
    for r in hotspot.list_rules():
        hotspot.delete_rule(r['id'])
    assert hotspot.delete_items([first['id']]) == 1
    ok('热点入库去重、排除词、跨平台共振、免登录 X 规则与五赛道预设包')


def test_http_routes(local_pid):
    status, state = invoke('GET', '/api/state')
    assert status == 200 and state['hotspot'] is True and state['local_chrome'] is True and 'hotspot_job' in state
    token = state['token']
    status, page = invoke('GET', '/')
    assert status == 200 and all(k in page for k in ('hotspotsPage', 'settingsPage', 'windowDriverFilter', 'hotRulesDialog'))
    status, data = invoke('GET', '/api/profiles')
    assert status == 200 and data['drivers']['bit_online'] is False and any(p['id'] == local_pid for p in data['profiles'])
    assert any(p.get('fingerprint') for p in data['profiles'])
    status, data = invoke('GET', '/api/hotspots')
    assert status == 200 and isinstance(data['items'], list) and isinstance(data['rules'], list) and len(data['preset_packs']) == 5

    status, _ = invoke('POST', '/api/hotspots/collect', {})
    assert status == 403
    status, data = invoke('POST', '/api/hotspots/rules/presets', {'pack': 'zhuasan'}, token)
    assert status == 200 and data['added'] >= 3
    for r in data['rules']:
        invoke('POST', '/api/hotspots/rules/delete', {'id': r['id']}, token)
    status, data = invoke('POST', '/api/hotspots/rules/save',
                          {'platform': 'weibo', 'mode': 'keyword', 'target': '未删减', 'category': '无雾未删减漫剧'}, token)
    assert status == 200 and len(data['rules']) == 1
    rid = data['id']
    status, data = invoke('POST', '/api/hotspots/rules/delete', {'id': rid}, token)
    assert status == 200 and data['rules'] == []
    status, data = invoke('POST', '/api/hotspots/update', {'ids': [999999], 'status': 'ready'}, token)
    assert status == 200 and data['changed'] == 0
    status, data = invoke('POST', '/api/hotspots/stop', {}, token)
    assert status == 400 and '没有进行中' in data['error']
    status, data = invoke('POST', '/api/settings', {'hotspot_auto': True, 'hotspot_interval': 45}, token)
    assert status == 200 and data['settings']['hotspot_interval'] == 45
    status, data = invoke('POST', '/api/windows/proxy-check', {'id': 'not-local'}, token)
    assert status == 400 and '代理账密' in data['error']
    status, data = invoke('POST', '/api/chrome/detect', {}, token)
    assert status in (200, 400)
    ok('HTTP 路由（状态、窗口、热点、规则、设置、鉴权）')


def test_window_platforms():
    import drivers.bitbrowser as bb

    # 1. 自建 Chrome 四种平台网址的 startup_url 与识别
    expected_urls = {
        'x': 'https://x.com/home',
        'bilibili': 'https://www.bilibili.com/',
        'weibo': 'https://weibo.com/',
        'collector': 'about:blank',
    }
    created = {}
    for plat, url in expected_urls.items():
        pid = drivers.LOCAL.create(f'窗-{plat}', '', None, platform=plat)
        created[plat] = pid
    listed = {row['id']: row for row in drivers.LOCAL.list_profiles()}
    for plat, url in expected_urls.items():
        row = listed[created[plat]]
        assert row['startup_url'] == url and row['window_platform'] == plat, row
        drivers.LOCAL.delete(created[plat])

    # 2. 比特浏览器 create 载荷校验（模拟本地 API）
    calls = []
    original_bit = bb.bit
    def fake_bit(path, body):
        calls.append((path, body))
        return {'id': 'bit_' + str(len(calls))}
    bb.bit = fake_bit
    try:
        drivers.BIT.create('X窗', 'r1', platform='x')
        drivers.BIT.create('B窗', 'r2', platform='bilibili')
        drivers.BIT.create('微窗', 'r3', platform='weibo')
        drivers.BIT.create('采窗', 'r4', platform='collector')
    finally:
        bb.bit = original_bit
    assert calls[0][1]['platform'] == 'https://x.com' and calls[0][1]['url'] == 'https://x.com/home' and calls[0][1]['platformIcon'] == 'x.com'
    assert calls[1][1]['platform'] == 'https://www.bilibili.com' and calls[1][1]['url'] == 'https://www.bilibili.com/' and calls[1][1]['platformIcon'] == 'bilibili.com'
    assert calls[2][1]['platform'] == 'https://weibo.com' and calls[2][1]['url'] == 'https://weibo.com/' and calls[2][1]['platformIcon'] == 'weibo.com'
    assert calls[3][1]['platform'] == '' and calls[3][1]['url'] == '' and 'platformIcon' not in calls[3][1]

    # 3. 只有推特网址允许填入 X token；其他平台传 token 必须报错拒绝
    _, state = invoke('GET', '/api/state')
    token = state['token']
    sample_x_login = 'testuser-pass123-JBSWY3DPEHPK3PXP-abcdef1234567890abcdef1234567890'
    for plat in ('bilibili', 'weibo', 'collector'):
        status, data = invoke('POST', '/api/windows', {
            'action': 'create', 'driver': 'local_chrome', 'platform': plat,
            'names': f'测试-{plat}', 'tokens': sample_x_login,
        }, token)
        assert status == 400 and '只有选择推特网址' in data['error'], (plat, status, data)

    # 推特允许解析 X token
    prepared = wm.prepare({'action': 'create', 'driver': 'local_chrome', 'platform': 'x',
                           'names': '推特窗', 'tokens': sample_x_login})
    assert len(prepared[4]) == 1 and prepared[4][0][1] == 'abcdef1234567890abcdef1234567890'

    # 非推特平台不填 token 可正常创建并记录平台
    for plat, url in (('bilibili', 'https://www.bilibili.com/'), ('collector', 'about:blank')):
        status, data = invoke('POST', '/api/windows', {
            'action': 'create', 'driver': 'local_chrome', 'platform': plat,
            'names': f'实建-{plat}', 'tokens': '',
        }, token)
        assert status == 200 and data['ok'] is True, (plat, status, data)
        deadline = time.time() + 10
        while wm.job['running'] and time.time() < deadline:
            time.sleep(0.05)
        assert not wm.job['running'] and wm.job['results'], wm.job
        new_pid = wm.job['results'][0]['id']
        rows = {w['id']: w for w in wm.listing()}
        assert rows[new_pid]['window_platform'] == plat and rows[new_pid]['startup_url'] == url
        assert not rows[new_pid].get('username')
        drivers.LOCAL.delete(new_pid)
    ok('新建窗口平台网址选择与仅推特允许 X token 校验')


def test_radar_pro():
    from hotspot import discovery

    # 1. 抖音 document_start 拦截脚本 JS 语法检查
    dy_script = store.DATA / 'dy_hook_check.js'
    dy_script.write_text(browser_collect.DOUYIN_INIT_SCRIPT, encoding='utf-8')
    if shutil.which('node'):
        res = subprocess.run(['node', '--check', str(dy_script)], capture_output=True, text=True)
        assert res.returncode == 0, '抖音拦截脚本语法错误：' + res.stderr

    # 2. 资源需求信号打标 + 评论需求分析
    sigs = discovery.detect_resource_signals('海外版漫剧无雾未删减全集，夸克网盘评论区自取', collects=350, likes=500)
    assert '完整/未删减' in sigs and '全集/合集' in sigs and '网盘/引流' in sigs and '高收藏' in sigs
    insight = discovery.analyze_comments([
        {'author': 'u1', 'content': '求资源！完整版在哪看', 'likes': 88},
        {'author': 'u2', 'content': '叫什么剧名，求指路网盘', 'likes': 45},
        {'author': 'u3', 'content': '无雾未删减发我一下谢谢', 'likes': 32},
        {'author': 'u4', 'content': '蹲一个链接踢我', 'likes': 20},
        {'author': 'u5', 'content': '哈哈太好看了', 'likes': 10},
        {'author': 'u6', 'content': '哪里看全集？', 'likes': 19},
    ])
    assert insight['level'] == '强需求' and insight['demand_count'] == 5 and insight['total'] == 6

    # 3. 联想词与评论解析函数
    assert sources.parse_bilibili_suggest({'result': {'tag': [{'value': '漫剧全集'}, {'value': '海外版漫剧'}]}}) == ['漫剧全集', '海外版漫剧']
    assert sources.parse_weibo_suggest({'data': {'querys': [{'key': '吃瓜实锤'}]}}) == ['吃瓜实锤']
    assert sources.parse_douyin_suggest({'sug_list': [{'content': '无雾漫剧推荐'}]}) == ['无雾漫剧推荐']
    b_comments = sources.parse_bilibili_comments({'code': 0, 'data': {'replies': [
        {'rpid': 1, 'like': 20, 'member': {'uname': '小王'}, 'content': {'message': '求完整版在哪看'}},
    ]}})
    assert len(b_comments) == 1 and b_comments[0]['likes'] == 20
    w_comments = sources.parse_weibo_comments({'ok': 1, 'data': {'data': [
        {'id': '99', 'like_count': 12, 'user': {'screen_name': '吃瓜群众'}, 'text': '求原视频<br/>链接'},
    ]}})
    assert len(w_comments) == 1 and '原视频' in w_comments[0]['content']

    # 4. 抖音三通道合并（API > hook > DOM）与 X/抖音富字段提取
    dy_merged = browser_collect._merge_douyin_sources(
        [sources.make_item(platform='douyin', source='keyword', external_id='7401', title='T1', likes=100, collects=40)],
        [sources.make_item(platform='douyin', source='keyword', external_id='7401', title='T1',
                           author='大V', author_url='https://www.douyin.com/user/MS4wLjABAAAA1234567890',
                           cover_url='https://p3.douyinpic.com/a.jpg', duration='1:25', likes=120)],
        [sources.make_item(platform='douyin', source='keyword', external_id='7402', title='T2', likes=50)],
    )
    assert len(dy_merged) == 2 and dy_merged[0]['author_url'].endswith('MS4wLjABAAAA1234567890')
    assert dy_merged[0]['cover_url'] and dy_merged[0]['duration'] == '1:25' and dy_merged[0]['likes'] == 120

    # 5. 对标同行自动发现 + 拓词 HTTP 接口 + 单条评论接口 + 规则新选项
    hotspot.save_items([
        sources.make_item(platform='x', source='keyword', external_id='9001', category='漫剧',
                          author='@MangaBoss', author_url='https://x.com/MangaBoss',
                          cover_url='https://pbs.twimg.com/media/a.jpg', duration='0:45',
                          title='海外版漫剧无雾未删减全集', content='夸克网盘自取',
                          url='https://x.com/MangaBoss/status/9001', likes=600, collects=240, has_video=True),
        sources.make_item(platform='x', source='keyword', external_id='9002', category='漫剧',
                          author='@MangaBoss', author_url='https://x.com/MangaBoss',
                          title='新漫剧合集更新', content='完整版链接',
                          url='https://x.com/MangaBoss/status/9002', likes=420, collects=180, has_video=True),
    ])
    _, state = invoke('GET', '/api/state')
    token = state['token']
    status, data = invoke('POST', '/api/hotspots/benchmarks', {'platform': 'x', 'category': '漫剧'}, token)
    assert status == 200 and data['items'] and data['items'][0]['monitor_target'] == '@MangaBoss'
    assert data['items'][0]['count'] == 2 and data['items'][0]['avg_collects'] == 210

    # 模拟免登录拓词接口，验证 /api/hotspots/expand
    orig_b, orig_w, orig_d = sources.fetch_bilibili_suggest, sources.fetch_weibo_suggest, sources.fetch_douyin_suggest
    sources.fetch_bilibili_suggest = lambda q, proxy='': ['漫剧全集推荐', '海外版漫剧未删减']
    sources.fetch_weibo_suggest = lambda q, proxy='': ['漫剧全集推荐', '漫剧吃瓜']
    sources.fetch_douyin_suggest = lambda q, proxy='': ['漫剧无雾完整版']
    try:
        status, exp = invoke('POST', '/api/hotspots/expand', {'seed': '漫剧', 'platforms': ['bilibili', 'weibo', 'douyin'], 'mode': 'resource'}, token)
        assert status == 200 and exp['total'] >= 3
        assert exp['items'][0]['word'] == '漫剧全集推荐' and len(exp['items'][0]['platforms']) == 2
    finally:
        sources.fetch_bilibili_suggest, sources.fetch_weibo_suggest, sources.fetch_douyin_suggest = orig_b, orig_w, orig_d

    # 验证单条 B 站评论需求分析持久化
    hotspot.save_items([
        sources.make_item(platform='bilibili', source='keyword', external_id='bv:BV1test123456', category='漫剧',
                          author='UP1', author_url='https://space.bilibili.com/12345',
                          title='漫剧合集', url='https://www.bilibili.com/video/BV1test123456', likes=300, has_video=True),
    ])
    b_item = [i for i in hotspot.list_items() if i['external_id'] == 'bv:BV1test123456'][0]
    orig_bc = sources.fetch_bilibili_comments
    sources.fetch_bilibili_comments = lambda url, proxy='', limit=25: [
        {'author': 'a', 'content': '求资源完整版在哪看', 'likes': 50},
        {'author': 'b', 'content': '求网盘链接谢谢', 'likes': 30},
    ]
    try:
        status, cres = invoke('POST', '/api/hotspots/comments', {'id': b_item['id']}, token)
        assert status == 200 and cres['insight']['demand_count'] == 2
        reloaded = [i for i in hotspot.list_items() if i['id'] == b_item['id']][0]
        assert reloaded['comment_insight']['demand_count'] == 2
    finally:
        sources.fetch_bilibili_comments = orig_bc

    # 规则 max_items / duration 校验与单条规则试采
    status, saved = invoke('POST', '/api/hotspots/rules/save', {
        'platform': 'douyin', 'mode': 'keyword', 'target': '无雾漫剧测试', 'category': '无雾未删减漫剧',
        'min_likes': 50, 'enabled': True,
        'options': {'video_only': True, 'sort': 'top', 'days': 7, 'max_items': 50, 'duration': '1m_5m', 'lang': ''},
    }, token)
    assert status == 200 and saved['rules'][-1]['options']['max_items'] == 50 and saved['rules'][-1]['options']['duration'] == '1m_5m'
    test_rid = saved['id']
    status, c_res = invoke('POST', '/api/hotspots/collect', {'scope': {'rule_id': test_rid}}, token)
    assert status == 200
    deadline = time.time() + 10
    while hotspot.job['running'] and time.time() < deadline:
        time.sleep(0.05)
    invoke('POST', '/api/hotspots/rules/delete', {'id': test_rid}, token)
    ok('热点雷达升级（信号打标、评论需求、对标同行、下拉拓词、单条试采）')


def main():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        store.DATA, store.DB = tmp_path, tmp_path / 'test.sqlite3'
        store.init()
        wm.init()
        # 隔离比特浏览器：指向本机不存在的端口，模拟离线
        import drivers.bitbrowser as bb
        bb.API = 'http://127.0.0.1:9'
        test_settings()
        pid = test_local_driver()
        test_parsers()
        test_hotspot_store_and_job()
        test_http_routes(pid)
        test_window_platforms()
        test_radar_pro()
        assert humanize.get_pace('fast').queue_cooldown == (10.0, 25.0)
        assert [p['id'] for p in platforms.list_platforms()] == ['x', 'bilibili', 'weibo']
    print(f'ALL_TESTS_PASSED ({len(PASSED)} groups)')


if __name__ == '__main__':
    main()
