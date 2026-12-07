"""在真实 Chrome（无头）中加载前端，模拟后端接口，逐一点击四个分区与关键按钮，捕获运行时错误。

只读取本地 static/ 文件，接口全部由 page.route 模拟，不连外网。
沙箱内启动 Chrome 会卡住，需用 BypassSandbox 运行。新增按钮时请把它加入点击清单。
"""
import json
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

STATIC = Path(__file__).resolve().parents[4] / 'static'
BASE = 'http://127.0.0.1:8766'
now = time.time()
SETTINGS = {
    'humanize_pace': 'standard', 'queue_cooldown': True, 'x_pre_browse': True, 'chrome_path': '',
    'hotspot_auto': False, 'hotspot_interval': 60, 'hotspot_profile': '', 'hotspot_http_proxy': '',
    'hotspot_use_window_proxy': True,
    'hotspot_hotlists': {'weibo': True, 'douyin': True, 'bilibili': True, 'x': True}, 'hotspot_x_region': 'taiwan',
    'hotspot_keywords': {'无雾未删减漫剧': ['无雾', '未删减'], '海外版漫剧': ['海外版漫剧'], '抓三': ['抓三'],
                         '漫剧': ['漫剧', '短剧'], '吃瓜': ['吃瓜', '官宣']},
    'hotspot_exclude_keywords': ['招聘', '广告'],
    'hotspot_keep_unmatched': True,
}
STATE = {
    'version': 'test', 'batch_manual_check': True, 'editable_batch': True, 'text_only_batch': True,
    'bili_batch_options': True, 'bili_cover_folder': True, 'humanize': True, 'pid': 1, 'token': 't',
    'tasks': [], 'running': False, 'current': None, 'activity': None, 'closing_tasks': [], 'reserved_profiles': [],
    'window_job': {'running': False, 'results': []}, 'window_sync': '', 'window_sync_revision': 0,
    'settings': SETTINGS, 'presets': [], 'platforms': [], 'local_chrome': True, 'hotspot': True,
    'hotspot_job': {'running': False, 'trigger': 'manual', 'started': now - 60, 'finished': now - 30,
                    'message': '采集完成 · 新增 2 条热点。', 'results': ['微博热搜：抓取 50 条', '采集完成'],
                    'paused': False, 'new': 2, 'next_auto': None},
    'hotspot_new_count': 2,
}
PROFILES = {'profiles': [
    {'id': 'lc_0123456789abcdef', 'name': '自建1', 'seq': 10001, 'proxy_ip': '1.2.3.4', 'proxy_user': 'u',
     'remark': '', 'driver': 'local_chrome', 'fingerprint': '1440×900 · 8 核 · 8GB · zh-CN',
     'window_platform': 'x', 'startup_url': 'https://x.com/home',
     'state': 'ready', 'reason': '窗口已创建', 'checked': now},
    {'id': 'lc_fedcba9876543210', 'name': 'B站号', 'seq': 10002, 'proxy_ip': '1.2.3.5', 'proxy_user': 'u2',
     'remark': '', 'driver': 'local_chrome', 'fingerprint': '1280×800 · 4 核 · 4GB · zh-CN',
     'window_platform': 'bilibili', 'startup_url': 'https://www.bilibili.com/',
     'state': 'ready', 'reason': '窗口已创建（哔哩哔哩网址），默认可使用。', 'checked': now},
], 'drivers': {'bit_online': False, 'bit_error': '', 'bit_count': 0, 'local_count': 2}}
HOTSPOTS = {'items': [
    {'id': 1, 'platform': 'weibo', 'source': 'hotlist', 'external_id': 'hot:a', 'category': '吃瓜', 'matched': '官宣',
     'author': '微博文娱', 'author_url': '', 'cover_url': '', 'duration': '',
     'title': '某明星官宣', 'content': '', 'url': 'https://s.weibo.com/', 'likes': 0, 'comments': 0,
     'shares': 0, 'collects': 0, 'views': 0, 'heat': 123456, 'hot_rank': 1, 'has_video': False, 'published_at': '',
     'signals': ['吃瓜/现场'], 'comment_insight': None,
     'first_seen': now, 'last_seen': now, 'status': 'new', 'resource_note': '', 'cross_platforms': ['douyin']},
    {'id': 2, 'platform': 'bilibili', 'source': 'keyword', 'external_id': 'bv:74', 'category': '海外版漫剧', 'matched': '海外版漫剧',
     'author': '漫剧UP', 'author_url': 'https://space.bilibili.com/12345', 'cover_url': '', 'duration': '2:35',
     'title': '海外版漫剧无雾未删减全集', 'content': '漫剧合集\n第二行', 'url': 'https://www.bilibili.com/video/BV1',
     'likes': 8800, 'comments': 12, 'shares': 3, 'collects': 650, 'views': 99999, 'heat': 99999, 'hot_rank': 1, 'has_video': True,
     'published_at': '2026-12-03 10:00', 'signals': ['完整/未删减', '全集/合集', '高收藏'], 'comment_insight': None,
     'first_seen': now, 'last_seen': now, 'status': 'ready',
     'resource_note': 'https://pan.example.com/s/x', 'cross_platforms': []},
], 'rules': [{'id': 'a' * 32, 'platform': 'x', 'mode': 'keyword', 'target': '海外版漫剧', 'category': '海外版漫剧',
              'min_likes': 20, 'enabled': True, 'options': {'video_only': True, 'sort': 'top', 'days': 7, 'lang': 'zh', 'max_items': 30, 'duration': ''},
              'last_run': now, 'last_result': '免登录·获取 10 条'}], 'job': STATE['hotspot_job']}

BENCHMARKS = {'items': [{
    'platform': 'x', 'author': '@MangaBoss', 'author_url': 'https://x.com/MangaBoss', 'category': '海外版漫剧',
    'count': 3, 'max_likes': 1200, 'avg_likes': 600, 'avg_collects': 180, 'signal_hits': 2,
    'tag': '多篇稳定', 'reason': '命中 3 条内容，均赞 600。', 'monitor_target': '@MangaBoss', 'already_monitored': False,
    'top_items': [{'id': 2, 'title': '海外版漫剧合集', 'url': 'https://x.com/MangaBoss/status/1', 'likes': 1200, 'collects': 200}],
}]}
EXPAND = {
    'seed': '漫剧', 'mode': 'resource', 'total': 2,
    'stats': {'bilibili': {'found': 2, 'via': 'nologin'}, 'weibo': {'found': 1, 'via': 'nologin'}, 'douyin': {'found': 1, 'via': 'nologin'}},
    'items': [
        {'word': '海外版漫剧无雾全集', 'platforms': ['bilibili', 'douyin'], 'hits': 3, 'signals': ['完整/未删减', '全集/合集'], 'in_rules': []},
        {'word': '漫剧合集推荐', 'platforms': ['weibo'], 'hits': 1, 'signals': ['全集/合集'], 'in_rules': []},
    ],
}
COMMENTS = {
    'id': 2, 'title': '海外版漫剧无雾未删减全集', 'platform': 'bilibili', 'url': 'https://www.bilibili.com/video/BV1',
    'insight': {'total': 2, 'demand_count': 2, 'ratio': 100, 'level': '强需求', 'via': '免登录接口',
                'summary': '强需求 · 2/2 条热评在找资源（100%）',
                'samples': [{'author': '观众A', 'content': '求资源完整版在哪看', 'likes': 66, 'is_demand': True, 'matched': ['求资源', '完整版', '在哪看']}]},
}

MOCKS = {'/api/state': STATE, '/api/profiles': PROFILES, '/api/hotspots': HOTSPOTS}
posts = []
post_payloads = []


def handle(route):
    request = route.request
    path = request.url[len(BASE):].split('?')[0]
    files = {'/': ('index.html', 'text/html'), '/app.js': ('app.js', 'text/javascript'), '/style.css': ('style.css', 'text/css')}
    if path in files:
        name, mime = files[path]
        return route.fulfill(body=(STATIC / name).read_bytes(), content_type=mime + '; charset=utf-8')
    data = MOCKS.get(path)
    if request.method == 'POST':
        posts.append(path)
        try:
            post_payloads.append((path, request.post_data_json))
        except Exception:
            post_payloads.append((path, None))
        if path == '/api/hotspots/benchmarks':
            data = BENCHMARKS
        elif path == '/api/hotspots/expand':
            data = EXPAND
        elif path == '/api/hotspots/comments':
            data = COMMENTS
        else:
            data = {'ok': True, 'settings': SETTINGS, 'rules': HOTSPOTS['rules'], 'path': r'C:\chrome.exe',
                    'changed': 1, 'added': 18, 'skipped': 0}
    return route.fulfill(body=json.dumps(data or {}, ensure_ascii=False), content_type='application/json')


def main():
    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True)
        page = browser.new_page()
        page.on('pageerror', lambda exc: errors.append('pageerror: ' + str(exc)))
        page.on('console', lambda msg: msg.type == 'error' and errors.append('console: ' + msg.text))
        page.route(BASE + '/**', handle)
        page.goto(BASE + '/')
        page.wait_for_timeout(1500)

        checks = [('navHotspots', 'hotspotsPage', '热点雷达'), ('navSettings', 'settingsPage', '策略与设置'),
                  ('manageWindows', 'windowsPage', '窗口与环境'), ('navTasks', 'tasksPage', '发布工作台')]
        for nav, section, title in checks:
            page.click('#' + nav)
            page.wait_for_timeout(500)
            assert page.is_visible('#' + section), f'{nav} 点击后 {section} 未显示'
            assert page.inner_text('#pageTitle') == title
            print('PASS 导航', title)

        page.click('#navHotspots')
        page.wait_for_timeout(500)
        assert page.locator('#hotRows tr').count() == 2, '热点列表应显示 2 条'
        assert '跨平台共振' in page.inner_text('#hotRows') and '搜网盘' in page.inner_text('#hotRows')
        assert page.locator('#hotCategoryTabs button').count() >= 6
        page.check('#hotVideoOnly')
        assert page.locator('#hotRows tr').count() == 1, '仅看含视频应筛出 1 条'
        page.uncheck('#hotVideoOnly')
        assert page.locator('#hotRows tr').count() == 2
        page.check('#hotSignalOnly')
        assert page.locator('#hotRows tr').count() == 2
        page.uncheck('#hotSignalOnly')
        page.select_option('#hotSort', 'resource')
        assert '完整/未删减' in page.inner_text('#hotRows') and '藏 650' in page.inner_text('#hotRows')

        # 单条「查评论需求」弹窗
        page.get_by_role('button', name='查评论需求').first.click()
        page.wait_for_timeout(400)
        assert page.is_visible('#hotCommentsDialog') and '强需求' in page.inner_text('#hotCommentsSummary')
        page.click('#hotCommentsClose')
        assert not page.is_visible('#hotCommentsDialog')

        # 切换到「找对标同行」视图并一键加监控
        page.click('#hotViewBenchmarks')
        page.wait_for_timeout(400)
        assert page.is_visible('#hotBenchmarksSection') and '@MangaBoss' in page.inner_text('#benchList')
        page.get_by_role('button', name='＋加入对标监控').first.click()
        page.wait_for_timeout(300)
        assert '/api/hotspots/rules/save' in posts

        # 切换到「拓词挖资源」视图，点击快捷种子词并勾选一键加规则
        page.click('#hotViewExpand')
        page.wait_for_timeout(300)
        assert page.is_visible('#hotExpandSection')
        page.click('[data-seed="漫剧"]')
        page.wait_for_timeout(400)
        assert '/api/hotspots/expand' in posts and page.locator('#expandRows tr').count() == 2
        page.check('#expandAll')
        assert page.is_enabled('#expandAddRules')
        page.click('#expandAddRules')
        page.wait_for_timeout(400)

        # 切回热点池，测试单赛道采按钮与规则弹窗内抖音时长/试采按钮
        page.click('#hotViewFeed')
        page.locator('#hotCategoryTabs button').nth(1).click()
        assert page.is_visible('#hotCollectTrack')
        page.click('#hotCollectTrack')
        page.wait_for_timeout(300)
        page.locator('#hotCategoryTabs button').first.click()

        page.click('#hotRules')
        assert page.is_visible('#hotRulesDialog')
        assert page.locator('#hotRuleRows tr').count() == 1
        assert page.is_visible('#ruleLangField')
        page.select_option('#rulePlatform', 'douyin')
        assert page.is_visible('#ruleDurationField')
        page.select_option('#rulePlatform', 'bilibili')
        assert not page.is_visible('#ruleLangField') and not page.is_visible('#ruleDurationField')
        page.select_option('#rulePlatform', 'x')
        page.select_option('#ruleMode', 'list')
        page.click('[data-preset-pack="all"]')
        page.wait_for_timeout(300)
        assert '/api/hotspots/rules/presets' in posts and '已导入 18 条' in page.inner_text('#ruleStatus')
        page.get_by_role('button', name='试采').first.click()
        page.wait_for_timeout(300)
        assert any(p == '/api/hotspots/collect' and (b or {}).get('scope', {}).get('rule_id') for p, b in post_payloads)
        assert not page.is_visible('#hotRulesDialog')
        page.locator('#hotRows input[type=checkbox]').first.check()
        page.click('[data-hot-status="collecting"]')
        page.wait_for_timeout(300)
        assert '/api/hotspots/update' in posts
        print('PASS 热点雷达：三视图（热点池/找对标/拓词）、评论需求弹窗、单赛道与单规则试采、资源信号筛选')

        page.locator('#hotRows input[type=checkbox]').first.check()
        page.click('#hotToX')
        page.wait_for_timeout(500)
        assert page.is_visible('#batchDialog') and '已从热点带入' in page.inner_text('#batchCaptionStatus')
        page.click('#batchClose')
        print('PASS 热点带入 X 批量')

        page.click('#navSettings')
        page.wait_for_timeout(500)
        assert '海外版漫剧：海外版漫剧' in page.input_value('#hotKeywords')
        assert '招聘,广告' == page.input_value('#hotExcludeKeywords')
        assert page.is_checked('#hotListBili') and page.is_checked('#hotUseWindowProxy')
        assert page.input_value('#hotInterval') == '60'
        page.click('#chromeDetect')
        page.wait_for_timeout(300)
        assert 'chrome.exe' in page.inner_text('#chromeStatus')
        page.click('#hotSettingsSave')
        page.wait_for_timeout(300)
        assert '已保存' in page.inner_text('#hotSettingsStatus')
        print('PASS 策略与设置：表单回填、检测 Chrome、保存采集设置')

        page.click('#manageWindows')
        page.wait_for_timeout(500)
        list_text = page.inner_text('#windowList')
        assert '自建 Chrome' in list_text and '哔哩哔哩' in list_text
        page.click('#windowCreate')
        assert page.is_visible('#driverFields') and page.is_visible('#localFields')
        assert page.is_visible('#windowPlatform') and page.input_value('#windowPlatform') == 'x'
        assert page.is_visible('#tokensField') and page.is_enabled('#windowTokens')
        page.fill('#windowTokens', 'demo-pass-JBSWY3DPEHPK3PXP-abcdef1234567890abcdef1234567890')
        for plat, keyword in [('bilibili', '哔哩哔哩'), ('weibo', '微博'), ('collector', '采集窗口')]:
            page.select_option('#windowPlatform', plat)
            assert not page.is_visible('#tokensField'), f'{plat} 时应隐藏 X 登录信息'
            assert page.is_disabled('#windowTokens') and page.input_value('#windowTokens') == ''
            assert keyword in page.inner_text('#windowTargets')
        page.fill('#windowNames', '测试采集窗')
        page.click('#windowSubmit')
        page.wait_for_timeout(400)
        win_posts = [body for path, body in post_payloads if path == '/api/windows']
        assert win_posts and win_posts[-1]['platform'] == 'collector' and win_posts[-1]['tokens'] == '', win_posts
        page.click('#windowCreate')
        assert page.input_value('#windowPlatform') == 'x' and page.is_visible('#tokensField')
        page.select_option('#windowDriver', 'bitbrowser')
        assert not page.is_visible('#localFields')
        page.click('#windowsClose')
        print('PASS 窗口与环境：驱动列、平台网址切换与仅推特显示 X 登录信息')

        page.goto(BASE + '/#settings')
        page.wait_for_timeout(800)
        assert page.is_visible('#settingsPage') and '漫剧' in page.input_value('#hotKeywords')
        print('PASS 修改地址栏锚点可切换分区')
        page.click('#navHotspots')
        page.reload()
        page.wait_for_timeout(1500)
        assert page.is_visible('#hotspotsPage') and page.locator('#hotRows tr').count() == 2
        print('PASS 刷新后停留在原分区并正常加载')
        browser.close()
    if errors:
        raise AssertionError('前端运行时错误：\n' + '\n'.join(errors))
    print('UI_TESTS_PASSED')


if __name__ == '__main__':
    main()
