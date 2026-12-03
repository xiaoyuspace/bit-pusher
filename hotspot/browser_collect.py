"""采集窗口深度采集：在指定的浏览器窗口中执行关键词搜索与对标博主抓取。

- X：拦截 SearchTimeline / UserTweets 等 GraphQL 响应（需要采集窗口已登录 X）。
- 抖音：拦截网页版搜索与博主作品接口；出现人机验证时暂停并保留窗口，由用户手动完成，绝不自动破解。
- 微博：在 m.weibo.cn 页面上下文中调用公开接口（作为免登录直连失败后的兜底）。
"""
import json
import random
import re
import urllib.parse
from datetime import datetime

import humanize
from hotspot.sources import make_item, parse_weibo, to_int, weibo_api_url


class CollectBlocked(Exception):
    """需要人工处理（如未登录），本条规则跳过。"""


class CaptchaRequired(CollectBlocked):
    """出现人机验证，暂停本轮采集并保留窗口。"""


def x_handle(target):
    match = re.search(r'(?:x\.com/|twitter\.com/|^@?)([A-Za-z0-9_]{1,15})(?:$|[/?#])', target.strip())
    if not match:
        raise ValueError('X 博主请填写用户名（如 @example）或主页链接。')
    return match.group(1)


def douyin_sec_uid(target):
    match = re.search(r'(MS4wLj[A-Za-z0-9_\-]{10,200})', target.strip())
    if not match:
        raise ValueError('抖音博主请填写主页链接或 sec_uid（以 MS4wLj 开头）。')
    return match.group(1)


def _walk(obj, predicate):
    if isinstance(obj, dict):
        if predicate(obj):
            yield obj
        for value in obj.values():
            if isinstance(value, (dict, list)):
                yield from _walk(value, predicate)
    elif isinstance(obj, list):
        for value in obj:
            yield from _walk(value, predicate)


def _find_key(obj, key):
    for node in _walk(obj, lambda d: key in d):
        value = node.get(key)
        if isinstance(value, str) and value:
            return value
    return ''


def _scroll_collect(page, pace, checkpoint, rounds=3, on_round=None):
    humanize.human_sleep(random.uniform(2.5, 4.5), checkpoint)
    for _ in range(rounds):
        if on_round:
            on_round()
        humanize.human_scroll(page, pace, checkpoint, rounds=1)
        page.wait_for_timeout(1200)
    if on_round:
        on_round()


# ---------- X ----------

X_TIMELINE = re.compile(r'/graphql/[^/]+/(SearchTimeline|UserTweets|UserTweetsAndReplies|UserMedia)\b')


def parse_x_payloads(payloads, rule, handle=None):
    items, seen = [], set()
    for payload in payloads:
        for tweet in _walk(payload, lambda d: d.get('__typename') == 'Tweet' and 'legacy' in d and 'rest_id' in d):
            tweet_id = str(tweet.get('rest_id'))
            legacy = tweet.get('legacy') or {}
            if not tweet_id.isdigit() or tweet_id in seen or legacy.get('retweeted_status_result'):
                continue
            screen = _find_key(tweet.get('core') or {}, 'screen_name')
            if handle and screen.lower() != handle.lower():
                continue
            seen.add(tweet_id)
            note = (((tweet.get('note_tweet') or {}).get('note_tweet_results') or {}).get('result') or {}).get('text')
            text = note or legacy.get('full_text') or ''
            text = re.sub(r'\s*https://t\.co/\S+$', '', text).strip()
            media = (legacy.get('extended_entities') or {}).get('media') or []
            published = ''
            try:
                published = datetime.strptime(legacy.get('created_at', ''), '%a %b %d %H:%M:%S %z %Y') \
                    .astimezone().strftime('%Y-%m-%d %H:%M')
            except ValueError:
                pass
            items.append(make_item(
                platform='x', source=rule['mode'], external_id=tweet_id, author='@' + screen if screen else '',
                title=text.split('\n', 1)[0][:120], content=text,
                url=f'https://x.com/{screen or "i"}/status/{tweet_id}',
                likes=to_int(legacy.get('favorite_count')), comments=to_int(legacy.get('reply_count')),
                shares=to_int(legacy.get('retweet_count')), views=to_int((tweet.get('views') or {}).get('count')),
                has_video=any(m.get('type') in ('video', 'animated_gif') for m in media), published_at=published,
            ))
    return items


def _check_x_page(page):
    path = urllib.parse.urlparse(page.url).path
    if path.startswith('/i/flow/login') or path == '/login':
        raise CollectBlocked('采集窗口未登录 X，请先在该窗口登录后再采集 X 规则。')
    if path.startswith('/account/access'):
        raise CollectBlocked('X 要求采集账号完成访问检查，请在采集窗口手动处理。')


def collect_x(page, rule, checkpoint, pace):
    payloads = []

    def on_response(response):
        try:
            if X_TIMELINE.search(response.url) and response.request.method == 'GET':
                payloads.append(response.json())
        except Exception:
            pass

    handle = None
    if rule['mode'] == 'keyword':
        query = rule['target'] + (f" min_faves:{rule['min_likes']}" if rule['min_likes'] else '')
        url = 'https://x.com/search?' + urllib.parse.urlencode({'q': query, 'src': 'typed_query', 'f': 'top'})
    else:
        handle = x_handle(rule['target'])
        url = f'https://x.com/{handle}'
    page.on('response', on_response)
    try:
        page.goto(url, wait_until='domcontentloaded', timeout=45000)
        _check_x_page(page)
        _scroll_collect(page, pace, checkpoint, rounds=3, on_round=lambda: _check_x_page(page))
    finally:
        page.remove_listener('response', on_response)
    return parse_x_payloads(payloads, rule, handle)


# ---------- 抖音 ----------

DOUYIN_API = re.compile(r'douyin\.com/aweme/v1/web/(?:search/item|general/search/single|general/search/stream|'
                        r'search/stream|aweme/post)/')


def douyin_captcha(page):
    try:
        if page.locator('#captcha_container, .captcha_verify_container, .captcha-verify-container, '
                        'iframe[src*="verifycenter"], iframe[src*="captcha"]').count():
            return True
        body = page.locator('body').inner_text(timeout=3000)
        return '验证码' in body and any(word in body for word in ('拖动', '滑块', '请完成', '旋转'))
    except Exception:
        return False


def parse_douyin_payloads(payloads, rule):
    items, seen = [], set()
    for payload in payloads:
        for aweme in _walk(payload, lambda d: 'aweme_id' in d and isinstance(d.get('statistics'), dict)):
            aweme_id = str(aweme.get('aweme_id') or '')
            if not aweme_id.isdigit() or aweme_id in seen:
                continue
            seen.add(aweme_id)
            stats = aweme.get('statistics') or {}
            text = str(aweme.get('desc') or '').strip()
            created = aweme.get('create_time')
            published = datetime.fromtimestamp(int(created)).strftime('%Y-%m-%d %H:%M') if str(created).isdigit() else ''
            items.append(make_item(
                platform='douyin', source=rule['mode'], external_id=aweme_id,
                author=(aweme.get('author') or {}).get('nickname', ''), title=text.split('\n', 1)[0][:120] or '（无文案）',
                content=text, url=f'https://www.douyin.com/video/{aweme_id}',
                likes=to_int(stats.get('digg_count')), comments=to_int(stats.get('comment_count')),
                shares=to_int(stats.get('share_count')), views=to_int(stats.get('play_count')),
                has_video=not aweme.get('images'), published_at=published,
            ))
    return items


def collect_douyin(page, rule, checkpoint, pace):
    payloads = []

    def on_response(response):
        if not DOUYIN_API.search(response.url):
            return
        try:
            payloads.append(response.json())
        except Exception:
            try:
                for line in response.text().splitlines():
                    line = line.strip()
                    if line.startswith('{'):
                        payloads.append(json.loads(line))
            except Exception:
                pass

    def guard():
        if douyin_captcha(page):
            raise CaptchaRequired('抖音弹出了人机验证。请在采集窗口中手动完成验证，然后重新点击「一键采集」。')

    if rule['mode'] == 'keyword':
        url = 'https://www.douyin.com/search/' + urllib.parse.quote(rule['target']) + '?type=video'
    else:
        url = 'https://www.douyin.com/user/' + douyin_sec_uid(rule['target'])
    page.on('response', on_response)
    try:
        page.goto(url, wait_until='domcontentloaded', timeout=45000)
        _scroll_collect(page, pace, checkpoint, rounds=3, on_round=guard)
    finally:
        page.remove_listener('response', on_response)
    return parse_douyin_payloads(payloads, rule)


# ---------- 微博（页面上下文兜底） ----------

def collect_weibo(page, rule, checkpoint, pace):
    page.goto('https://m.weibo.cn/', wait_until='domcontentloaded', timeout=45000)
    humanize.human_sleep(random.uniform(2.0, 4.0), checkpoint)
    data = page.evaluate('''async (url) => {
        const r = await fetch(url, {credentials: 'include', headers: {
            'Accept': 'application/json, text/plain, */*', 'X-Requested-With': 'XMLHttpRequest', 'MWeibo-Pwa': '1'}});
        return await r.json();
    }''', weibo_api_url(rule))
    try:
        return parse_weibo(data, rule)
    except Exception:
        raise CollectBlocked('微博接口未返回数据，可在采集窗口登录 m.weibo.cn 后重试。') from None


COLLECTORS = {'x': collect_x, 'douyin': collect_douyin, 'weibo': collect_weibo}


def run_browser_rules(pid, rules, checkpoint, report):
    """在采集窗口中依次执行规则；report(rule, items, error)。返回 True 表示因人机验证暂停。"""
    import drivers
    from playwright.sync_api import sync_playwright

    pace = humanize.get_pace('standard')
    was_alive = drivers.is_alive(pid)
    paused = False
    with sync_playwright() as pw:
        endpoint = drivers.open_endpoint(pid)
        browser = pw.chromium.connect_over_cdp(endpoint, is_local=True, timeout=30000)
        page = drivers.new_page(browser, pid)
        page.set_default_timeout(20000)
        try:
            for index, rule in enumerate(rules):
                checkpoint()
                if index:
                    humanize.human_sleep(random.uniform(4.0, 9.0), checkpoint)
                try:
                    report(rule, COLLECTORS[rule['platform']](page, rule, checkpoint, pace), None)
                except CaptchaRequired as exc:
                    report(rule, [], str(exc))
                    paused = True
                    break
                except CollectBlocked as exc:
                    report(rule, [], str(exc))
                except InterruptedError:
                    raise
                except ValueError as exc:
                    report(rule, [], str(exc)[:150])
                except Exception as exc:
                    report(rule, [], f'采集失败（{type(exc).__name__}），请检查采集窗口的网络和登录状态。')
        finally:
            if not paused:
                try:
                    page.close()
                except Exception:
                    pass
    if not paused and not was_alive:
        try:
            drivers.close(pid)
        except Exception:
            pass
    return paused
