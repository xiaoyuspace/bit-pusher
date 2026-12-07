"""采集窗口深度采集引擎：抖音双通道拦截+原生筛选、X 高级检索+列表+趋势、动态增量滚动、评论抓取与下拉拓词。

- 抖音：注入 document_start 只读 fetch/XHR 缓存 + 响应拦截 + 瀑布流精准 DOM 归并，自动操作页面原生筛选面板
  （最多点赞/最新发布/一天内/一周内/视频时长），提取作者主页 sec_uid、封面、时长与收藏数；遇验证码暂停保留窗口。
- X：兼容 GET/POST GraphQL + DOM 兜底，支持 filter:videos / min_faves / since / lang、X 列表与 Explore 趋势直采，
  提取收藏数（bookmark_count）、封面与视频时长。
- 动态增量滚动：按规则目标条数（max_items）滚动，达标或连续无新增自动停止。
- 单条评论抓取：支持抖音/X/微博页面抓取热门评论，用于分析网盘拉新“求资源/剧名”需求强度。
"""
from datetime import datetime, timedelta
import json
import random
import re
import urllib.parse

import humanize
from hotspot.sources import fmt_duration, make_item, parse_weibo, safe_http_url, to_int, weibo_api_url


class CollectBlocked(Exception):
    """需要人工处理（如未登录），本条规则跳过或触发免登录兜底。"""


class CaptchaRequired(CollectBlocked):
    """出现人机验证，暂停本轮采集并保留窗口。"""


# ---------- 抖音 document_start 只读拦截器（内存缓存，不篡改请求） ----------

DOUYIN_INIT_SCRIPT = r'''(() => {
  if (window.__bp_dy_hooked) return;
  window.__bp_dy_hooked = true;
  window.__bp_dy_nodes = Object.create(null);
  window.__bp_dy_comments = [];

  const isAweme = (node) => {
    if (!node || typeof node !== 'object' || !node.aweme_id) return false;
    if (node.cid || node.comment_id || node.reply_comment) return false;
    return Boolean(node.statistics || node.desc != null || node.video || node.author);
  };

  const scan = (root) => {
    if (!root || typeof root !== 'object') return;
    const queue = [root];
    const seen = new Set();
    let steps = 0;
    while (queue.length && steps < 6000) {
      steps++;
      const cur = queue.shift();
      if (!cur || typeof cur !== 'object' || seen.has(cur)) continue;
      seen.add(cur);
      if (isAweme(cur)) {
        const id = String(cur.aweme_id);
        if (/^\d{8,}$/.test(id)) {
          const prev = window.__bp_dy_nodes[id] || {};
          window.__bp_dy_nodes[id] = Object.assign({}, prev, cur);
        }
      }
      if (cur.cid && typeof cur.text === 'string' && cur.text.trim()) {
        if (window.__bp_dy_comments.length < 120) {
          window.__bp_dy_comments.push({
            cid: String(cur.cid),
            author: (cur.user && cur.user.nickname) || '',
            content: cur.text.trim().slice(0, 400),
            likes: Number(cur.digg_count) || 0,
          });
        }
      }
      if (Array.isArray(cur)) {
        for (const item of cur) if (item && typeof item === 'object') queue.push(item);
      } else {
        for (const key of Object.keys(cur)) {
          const val = cur[key];
          if (val && typeof val === 'object') queue.push(val);
        }
      }
    }
  };

  const parseLoose = (text) => {
    if (!text || typeof text !== 'string') return;
    try {
      scan(JSON.parse(text));
      return;
    } catch (_) {}
    for (const line of text.split(/\r?\n/)) {
      const trimmed = line.trim();
      if (trimmed.startsWith('{') && trimmed.endsWith('}')) {
        try { scan(JSON.parse(trimmed)); } catch (_) {}
      }
    }
  };

  const hitUrl = (url) => typeof url === 'string' && (
    url.includes('/aweme/') || url.includes('/comment/') || url.includes('/search/')
  );

  if (typeof window.fetch === 'function') {
    const origFetch = window.fetch;
    window.fetch = new Proxy(origFetch, {
      apply(target, thisArg, args) {
        const req = args[0];
        const url = typeof req === 'string' ? req : (req && req.url) || '';
        const p = Reflect.apply(target, thisArg, args);
        if (hitUrl(url)) {
          p.then((res) => {
            if (res && res.ok) res.clone().text().then(parseLoose).catch(() => {});
          }).catch(() => {});
        }
        return p;
      }
    });
  }

  const origOpen = XMLHttpRequest.prototype.open;
  const origSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function(method, url, ...rest) {
    this.__bp_url = String(url || '');
    return origOpen.call(this, method, url, ...rest);
  };
  XMLHttpRequest.prototype.send = function(...args) {
    if (hitUrl(this.__bp_url)) {
      this.addEventListener('load', () => {
        try {
          if (this.responseType === '' || this.responseType === 'text') parseLoose(this.responseText);
          else if (this.responseType === 'json' && this.response) scan(this.response);
        } catch (_) {}
      });
    }
    return origSend.apply(this, args);
  };
})();'''


def x_handle(target):
    match = re.search(r'(?:x\.com/|twitter\.com/|^@?)([A-Za-z0-9_]{1,15})(?:$|[/?#])', target.strip())
    if not match:
        raise ValueError('X 博主请填写用户名（如 @example）或主页链接。')
    return match.group(1)


def x_list_id(target):
    match = re.search(r'(?:(?:x|twitter)\.com/i/lists/|^)(\d{6,25})(?:$|[/?#])', target.strip())
    if not match:
        raise ValueError('X 列表请填写列表链接（https://x.com/i/lists/123456）或纯数字列表 ID。')
    return match.group(1)


def douyin_sec_uid(target):
    match = re.search(r'(MS4wLj[A-Za-z0-9_\-]{10,200})', target.strip())
    if not match:
        raise ValueError('抖音博主请填写主页链接或 sec_uid（以 MS4wLj 开头）。')
    return match.group(1)


def build_x_search_query(rule, today=None):
    """按规则选项拼装 X 高级检索语句（视频、最低赞、时间范围、语言）。"""
    target = str(rule.get('target') or '').strip()
    lower = target.lower()
    parts = [target]
    options = rule.get('options') or {}
    min_likes = int(rule.get('min_likes') or 0)
    if min_likes > 0 and 'min_faves:' not in lower:
        parts.append(f'min_faves:{min_likes}')
    if options.get('video_only') and 'filter:videos' not in lower and 'filter:native_video' not in lower:
        parts.append('filter:videos')
    lang = str(options.get('lang') or '').strip().lower()
    if lang in ('zh', 'en', 'ja') and 'lang:' not in lower:
        parts.append(f'lang:{lang}')
    days = int(options.get('days') or 0)
    if days in (1, 3, 7) and 'since:' not in lower:
        base = today or datetime.now()
        parts.append('since:' + (base - timedelta(days=days)).strftime('%Y-%m-%d'))
    return ' '.join(p for p in parts if p)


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


def _scroll_collect(page, pace, checkpoint, rounds=4, on_round=None):
    humanize.human_sleep(random.uniform(2.2, 3.8), checkpoint)
    for _ in range(rounds):
        if on_round:
            on_round()
        humanize.human_scroll(page, pace, checkpoint, rounds=1)
        page.wait_for_timeout(1200)
    if on_round:
        on_round()


def _dynamic_scroll_collect(page, pace, checkpoint, count_fn, target_count=30, max_rounds=10,
                            stall_limit=2, on_round=None):
    """增量滚动：达到目标条数或连续无新增自动停止，避免盲滚浪费时间或触发风控。"""
    humanize.human_sleep(random.uniform(2.5, 4.0), checkpoint)
    if on_round:
        on_round()
    last_count = count_fn()
    stall = 0
    for _ in range(max_rounds):
        checkpoint()
        if last_count >= target_count:
            break
        humanize.human_scroll(page, pace, checkpoint, rounds=1)
        page.wait_for_timeout(random.randint(1200, 1900))
        if on_round:
            on_round()
        current = count_fn()
        if current > last_count:
            last_count = current
            stall = 0
        else:
            stall += 1
            if stall >= stall_limit and current > 0:
                break
            if stall >= stall_limit + 1:
                break


# ---------- X ----------

X_TIMELINE = re.compile(
    r'/graphql/[^/]+/(SearchTimeline|UserTweets|UserTweetsAndReplies|UserMedia|'
    r'ListLatestTweetsTimeline|GenericTimelineById|ExplorePage|ExploreSidebar|TweetDetail)\b'
)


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
            cover = ''
            duration = ''
            if media and isinstance(media[0], dict):
                cover = media[0].get('media_url_https') or ''
                dur_ms = (media[0].get('video_info') or {}).get('duration_millis')
                if dur_ms:
                    duration = fmt_duration(int(dur_ms) / 1000)
            published = ''
            try:
                published = datetime.strptime(legacy.get('created_at', ''), '%a %b %d %H:%M:%S %z %Y') \
                    .astimezone().strftime('%Y-%m-%d %H:%M')
            except ValueError:
                pass
            items.append(make_item(
                platform='x', source=rule['mode'], external_id=tweet_id,
                author='@' + screen if screen else '',
                author_url=(f'https://x.com/{screen}' if screen else ''),
                cover_url=cover, duration=duration,
                title=text.split('\n', 1)[0][:120] or '（无正文）', content=text,
                url=f'https://x.com/{screen or "i"}/status/{tweet_id}',
                likes=to_int(legacy.get('favorite_count')), comments=to_int(legacy.get('reply_count')),
                shares=to_int(legacy.get('retweet_count')), collects=to_int(legacy.get('bookmark_count')),
                views=to_int((tweet.get('views') or {}).get('count')),
                has_video=any(m.get('type') in ('video', 'animated_gif') for m in media), published_at=published,
            ))
    return items


def extract_x_dom(page, rule, handle=None):
    """GraphQL 拦截为空时的 DOM 兜底提取，避免 X 接口微调导致静默返回 0 条。"""
    try:
        raw = page.evaluate('''() => {
            const rows = [];
            for (const art of document.querySelectorAll('article[data-testid="tweet"]')) {
                const link = art.querySelector('a[href*="/status/"]');
                if (!link) continue;
                const href = link.getAttribute('href') || '';
                const text = (art.querySelector('[data-testid="tweetText"]')?.innerText || '').trim();
                const dt = art.querySelector('time')?.getAttribute('datetime') || '';
                const metric = (id) => {
                    const el = art.querySelector('[data-testid="' + id + '"]');
                    return (el?.innerText || el?.getAttribute('aria-label') || '').trim();
                };
                const video = art.querySelector('video');
                const img = art.querySelector('img[src*="pbs.twimg.com/media"], img[src*="ext_tw_video_thumb"]');
                const cover = (video && video.getAttribute('poster')) || (img && img.getAttribute('src')) || '';
                const hasVideo = Boolean(video || art.querySelector('[data-testid="videoPlayer"], [data-testid="playButton"]'));
                rows.push({href, text, dt, cover, likes: metric('like'), replies: metric('reply'),
                           retweets: metric('retweet'), bookmarks: metric('bookmark'), hasVideo});
            }
            return rows;
        }''')
    except Exception:
        return []
    items, seen = [], set()
    for row in raw or []:
        match = re.search(r'/([A-Za-z0-9_]{1,15})/status/(\d{10,22})', row.get('href') or '')
        if not match:
            continue
        screen, tid = match.group(1), match.group(2)
        if tid in seen or (handle and screen.lower() != handle.lower()):
            continue
        seen.add(tid)
        text = str(row.get('text') or '').strip()
        items.append(make_item(
            platform='x', source=rule['mode'], external_id=tid,
            author='@' + screen, author_url=f'https://x.com/{screen}',
            cover_url=row.get('cover') or '',
            title=text.split('\n', 1)[0][:120] or '（无正文）', content=text,
            url=f'https://x.com/{screen}/status/{tid}',
            likes=to_int(row.get('likes')), comments=to_int(row.get('replies')),
            shares=to_int(row.get('retweets')), collects=to_int(row.get('bookmarks')), views=0,
            has_video=bool(row.get('hasVideo')), published_at=str(row.get('dt') or '')[:16].replace('T', ' '),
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
            if X_TIMELINE.search(response.url) and response.request.method in ('GET', 'POST'):
                payloads.append(response.json())
        except Exception:
            pass

    handle = None
    options = rule.get('options') or {}
    target_count = max(10, min(80, int(options.get('max_items') or 30)))
    if rule['mode'] == 'keyword':
        query = build_x_search_query(rule)
        tab = 'live' if options.get('sort') == 'latest' else 'top'
        url = 'https://x.com/search?' + urllib.parse.urlencode({'q': query, 'src': 'typed_query', 'f': tab})
    elif rule['mode'] == 'list':
        url = 'https://x.com/i/lists/' + x_list_id(rule['target'])
    else:
        handle = x_handle(rule['target'])
        url = f'https://x.com/{handle}'
    page.on('response', on_response)
    try:
        page.goto(url, wait_until='domcontentloaded', timeout=45000)
        _check_x_page(page)
        _dynamic_scroll_collect(
            page, pace, checkpoint,
            count_fn=lambda: len(parse_x_payloads(payloads, rule, handle)) or len(extract_x_dom(page, rule, handle)),
            target_count=target_count, max_rounds=10, stall_limit=2,
            on_round=lambda: _check_x_page(page),
        )
        items = parse_x_payloads(payloads, rule, handle)
        if not items:
            items = extract_x_dom(page, rule, handle)
    finally:
        page.remove_listener('response', on_response)
    return items[:target_count]


def collect_x_trends(page, checkpoint, pace):
    """在已登录采集窗口中直采 X Explore 趋势页，彻底绕开第三方趋势站 Cloudflare 限制。"""
    page.goto('https://x.com/explore/tabs/trending', wait_until='domcontentloaded', timeout=45000)
    _check_x_page(page)
    _scroll_collect(page, pace, checkpoint, rounds=2, on_round=lambda: _check_x_page(page))
    raw = page.evaluate('''() => {
        const out = [];
        for (const node of document.querySelectorAll('[data-testid="trend"]')) {
            const lines = (node.innerText || '').split('\\n').map(s => s.trim()).filter(Boolean);
            if (!lines.length) continue;
            out.push(lines);
        }
        return out;
    }''')
    items, seen = [], set()
    for index, lines in enumerate(raw or [], 1):
        title = ''
        heat = 0
        for line in lines:
            if re.search(r'\b(posts|tweets|条帖子|帖)\b', line, re.I):
                heat = to_int(line)
            elif not re.match(r'^\d+\s*[·.]', line) and not re.search(r'Trending|趋势', line, re.I) and not title:
                title = line
        if not title and lines:
            title = lines[min(1, len(lines) - 1)]
        if not title or title in seen:
            continue
        seen.add(title)
        items.append(make_item(
            platform='x', source='hotlist', external_id='trend:explore:' + title,
            author='X 趋势（窗口）', title=title,
            url='https://x.com/search?' + urllib.parse.urlencode({'q': title, 'src': 'trend_click'}),
            heat=heat, hot_rank=index,
        ))
    return items


# ---------- 抖音（document_start 拦截 + 页面原生筛选 + 瀑布流精准 DOM 归并） ----------

DOUYIN_API = re.compile(
    r'douyin\.com/aweme/v1/web/(?:search/item|general/search/single|general/search/stream|'
    r'search/stream|aweme/post|aweme/detail|comment/list)/'
)


def douyin_captcha(page):
    try:
        title = page.title() or ''
        if '验证码中间页' in title:
            return True
        if page.locator('#captcha_container, .captcha_verify_container, .captcha-verify-container, '
                        'iframe[src*="verifycenter"], iframe[src*="captcha"]').count():
            return True
        body = page.locator('body').inner_text(timeout=3000)
        return ('请完成下列验证后继续' in body) or (
            '验证码' in body and any(word in body for word in ('拖动', '滑块', '请完成', '旋转'))
        )
    except Exception:
        return False


def _aweme_to_item(aweme, rule):
    aweme_id = str(aweme.get('aweme_id') or '')
    if not aweme_id.isdigit():
        return None
    stats = aweme.get('statistics') or {}
    author_obj = aweme.get('author') or {}
    sec_uid = str(author_obj.get('sec_uid') or '').strip()
    video_obj = aweme.get('video') or {}
    cover = ''
    for key in ('cover', 'origin_cover', 'dynamic_cover'):
        c = video_obj.get(key)
        if isinstance(c, dict) and isinstance(c.get('url_list'), list) and c['url_list']:
            cover = c['url_list'][0]
            break
    if not cover and isinstance(aweme.get('images'), list) and aweme['images']:
        first_img = aweme['images'][0]
        if isinstance(first_img, dict) and isinstance(first_img.get('url_list'), list) and first_img['url_list']:
            cover = first_img['url_list'][0]
    dur_ms = video_obj.get('duration') or aweme.get('duration') or 0
    duration = fmt_duration(int(dur_ms) / 1000) if str(dur_ms).isdigit() and int(dur_ms) > 0 else ''
    text = str(aweme.get('desc') or '').strip()
    created = aweme.get('create_time')
    published = datetime.fromtimestamp(int(created)).strftime('%Y-%m-%d %H:%M') if str(created).isdigit() else ''
    return make_item(
        platform='douyin', source=rule['mode'], external_id=aweme_id,
        author=author_obj.get('nickname', ''),
        author_url=(f'https://www.douyin.com/user/{sec_uid}' if sec_uid else ''),
        cover_url=cover, duration=duration,
        title=text.split('\n', 1)[0][:120] or '（无文案）',
        content=text, url=f'https://www.douyin.com/video/{aweme_id}',
        likes=to_int(stats.get('digg_count')), comments=to_int(stats.get('comment_count')),
        shares=to_int(stats.get('share_count')), collects=to_int(stats.get('collect_count')),
        views=to_int(stats.get('play_count')),
        has_video=not aweme.get('images'), published_at=published,
    )


def parse_douyin_payloads(payloads, rule):
    items, seen = [], set()
    for payload in payloads:
        for aweme in _walk(payload, lambda d: 'aweme_id' in d and isinstance(d.get('statistics'), dict)):
            item = _aweme_to_item(aweme, rule)
            if not item or item['external_id'] in seen:
                continue
            seen.add(item['external_id'])
            items.append(item)
    return items


def _read_douyin_hook_nodes(page, rule):
    try:
        nodes = page.evaluate('() => Object.values(window.__bp_dy_nodes || {})')
    except Exception:
        return []
    items, seen = [], set()
    for aweme in nodes or []:
        if not isinstance(aweme, dict):
            continue
        item = _aweme_to_item(aweme, rule)
        if not item or item['external_id'] in seen:
            continue
        seen.add(item['external_id'])
        items.append(item)
    return items


def apply_douyin_native_filters(page, options, checkpoint, pace):
    """参考 MediaClaw 策略：真正点击抖音搜索页原生筛选面板，保证排序/时间/时长生效。"""
    sort = options.get('sort') or 'top'
    days = int(options.get('days') or 0)
    duration = options.get('duration') or ''
    video_only = bool(options.get('video_only'))
    wanted = []
    if sort == 'latest':
        wanted.append(('最新发布', '最新'))
    elif sort == 'top':
        wanted.append(('最多点赞', '点赞最多'))
    if days == 1:
        wanted.append(('一天内', '最近一天'))
    elif days in (3, 7):
        wanted.append(('一周内', '最近一周'))
    if duration == 'under_1m':
        wanted.append(('1分钟以下', '1分钟以内'))
    elif duration == '1m_5m':
        wanted.append(('1-5分钟', '1～5分钟'))
    elif duration == 'over_5m':
        wanted.append(('5分钟以上',))
    if video_only:
        wanted.append(('视频',))
    if not wanted:
        return []

    applied = []
    try:
        # 点击「筛选」按钮展开筛选面板
        trigger = page.locator('#search-toolbar-container, main').get_by_text(re.compile(r'^\s*筛选\s*$')).first
        if trigger.is_visible(timeout=4000):
            humanize.human_click(page, trigger, pace, checkpoint=checkpoint, timeout=5000)
            page.wait_for_timeout(700)
        for labels in wanted:
            checkpoint()
            for label in labels:
                opt = page.locator('[class*="filter"], [class*="Filter"], [role="dialog"], #search-toolbar-container') \
                    .get_by_text(re.compile(r'^\s*' + re.escape(label) + r'\s*$')).first
                try:
                    if opt.is_visible(timeout=800):
                        humanize.human_click(page, opt, pace, checkpoint=checkpoint, timeout=4000)
                        applied.append(label)
                        page.wait_for_timeout(450)
                        break
                except Exception:
                    continue
        if applied:
            page.wait_for_timeout(1200)
    except Exception:
        pass
    return applied


def extract_douyin_dom(page, rule):
    """精准提取抖音搜索瀑布流或博主作品卡片，剔除相关搜索/推荐噪音，提取作者主页、点赞、封面与时长。"""
    is_account = rule.get('mode') == 'account'
    try:
        raw = page.evaluate('''(isAccount) => {
            const NON_RESULT = /(?:相关推荐|相关搜索|大家都在搜|大家还在搜|热门搜索|猜你想搜|相关视频|更多视频)/;
            const rootSel = isAccount
                ? ['[data-e2e="user-post-list"]', '[data-e2e="scroll-list"]', 'main']
                : ['#search-result-container', '#waterFallScrollContainer', '[data-e2e="scroll-list"]', 'main'];
            let root = document;
            for (const sel of rootSel) {
                const el = document.querySelector(sel);
                if (el && el.getClientRects().length) { root = el; break; }
            }
            const cardSel = isAccount
                ? 'a[href*="/video/"], a[href*="/note/"], [id^="waterfall_item_"], [data-e2e-aweme-id]'
                : '.search-result-card, [id^="waterfall_item_"], [data-e2e-aweme-id], [data-aweme-id], li:has(a[href*="/video/"])';
            const nodes = Array.from(root.querySelectorAll(cardSel));
            const out = [];
            const seen = new Set();
            for (const node of nodes) {
                const card = node.closest?.('.search-result-card, [id^="waterfall_item_"], [data-e2e-aweme-id], li') || node;
                if (!card || seen.has(card) || !card.getClientRects().length) continue;
                seen.add(card);
                const fullText = (card.innerText || '').trim();
                if (!fullText || NON_RESULT.test(fullText.slice(0, 60))) continue;

                let id = '';
                for (const attr of [card.id, card.getAttribute('data-e2e-aweme-id'), card.getAttribute('data-aweme-id'),
                                    card.getAttribute('data-item-id'), card.getAttribute('data-modal-id')]) {
                    const m = String(attr || '').match(/(\\d{10,22})/);
                    if (m) { id = m[1]; break; }
                }
                let href = '';
                const vlink = card.matches?.('a[href*="/video/"], a[href*="/note/"]')
                    ? card : card.querySelector?.('a[href*="/video/"], a[href*="/note/"], a[href*="modal_id="]');
                if (vlink) {
                    href = vlink.getAttribute('href') || vlink.href || '';
                    if (!id) {
                        const m = href.match(/(?:video\\/|note\\/|modal_id=)(\\d{10,22})/);
                        if (m) id = m[1];
                    }
                }
                if (!id) continue;

                const ulink = card.querySelector?.('a[href*="/user/"]');
                const authorUrl = ulink ? (ulink.href || ulink.getAttribute('href') || '') : '';
                const author = ulink ? (ulink.innerText || '').replace(/^@\\s*/, '').trim() : '';
                const img = card.querySelector?.('img[src*="douyinpic.com"], img[src*="byteimg.com"], img[src]');
                const cover = (img && img.getAttribute('src')) || '';
                const likeNode = card.querySelector?.('[data-e2e="video-like-count"], [class*="like"] span, .siuIMJAL');
                const likes = (likeNode && likeNode.innerText) || '';
                const lines = fullText.split(/\\n+/).map(s => s.trim()).filter(Boolean);
                const durLine = lines.find(l => /^\\d{1,2}:\\d{2}$/.test(l)) || '';
                const titleLine = lines.find(l => l.length >= 4 && !/^\\d{1,2}:\\d{2}$/.test(l)
                    && !/^[\\d.,]+[万wWkK]?$/.test(l) && l !== author && !l.startsWith('@')) || lines[0] || '';
                out.push({id, href, title: titleLine, author, authorUrl, cover, likes, duration: durLine,
                          isNote: href.includes('/note/')});
            }
            return out;
        }''', is_account)
    except Exception:
        return []

    items, seen = [], set()
    for row in raw or []:
        vid = str(row.get('id') or '')
        if not vid.isdigit() or vid in seen:
            continue
        seen.add(vid)
        title = str(row.get('title') or '').strip()
        if not title:
            continue
        author_url = safe_http_url(row.get('authorUrl') or '')
        if not author_url and str(row.get('authorUrl') or '').startswith('/user/'):
            author_url = 'https://www.douyin.com' + row['authorUrl']
        items.append(make_item(
            platform='douyin', source=rule['mode'], external_id=vid,
            author=str(row.get('author') or ''), author_url=author_url,
            cover_url=row.get('cover') or '', duration=str(row.get('duration') or ''),
            title=title[:120], content=title,
            url=f'https://www.douyin.com/video/{vid}',
            likes=to_int(row.get('likes')), has_video=not row.get('isNote'),
        ))
    return items


def _merge_douyin_sources(api_items, hook_items, dom_items):
    """三通道归并：API 响应 > document_start 钩子 > DOM 卡片，保留最完整的字段。"""
    merged = {}
    order = []
    for batch in (api_items, hook_items, dom_items):
        for item in batch or []:
            key = item['external_id']
            if key not in merged:
                merged[key] = dict(item)
                order.append(key)
            else:
                cur = merged[key]
                for field in ('author', 'author_url', 'cover_url', 'duration', 'published_at', 'content'):
                    if not cur.get(field) and item.get(field):
                        cur[field] = item[field]
                for num_field in ('likes', 'comments', 'shares', 'collects', 'views'):
                    if int(item.get(num_field) or 0) > int(cur.get(num_field) or 0):
                        cur[num_field] = item[num_field]
    return [merged[k] for k in order]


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

    # 重置页面内缓存节点，避免上一条规则的结果串入本条
    try:
        page.evaluate('() => { window.__bp_dy_nodes = Object.create(null); }')
    except Exception:
        pass

    options = rule.get('options') or {}
    target_count = max(10, min(80, int(options.get('max_items') or 30)))
    if rule['mode'] == 'keyword':
        params = {'type': 'video' if options.get('video_only') else 'general'}
        if options.get('sort') == 'latest':
            params['sort_type'] = '2'
        elif options.get('sort') == 'top':
            params['sort_type'] = '1'
        days = int(options.get('days') or 0)
        if days == 1:
            params['publish_time'] = '1'
        elif days in (3, 7):
            params['publish_time'] = '7'
        url = 'https://www.douyin.com/search/' + urllib.parse.quote(rule['target']) + '?' + urllib.parse.urlencode(params)
    else:
        url = 'https://www.douyin.com/user/' + douyin_sec_uid(rule['target'])

    page.on('response', on_response)
    try:
        page.goto(url, wait_until='domcontentloaded', timeout=45000)
        guard()
        if rule['mode'] == 'keyword':
            humanize.human_sleep(random.uniform(1.8, 3.0), checkpoint)
            guard()
            apply_douyin_native_filters(page, options, checkpoint, pace)
            # 筛选切换后清空切前的旧缓存，只保留筛选后的新结果
            if payloads:
                payloads.clear()
                try:
                    page.evaluate('() => { window.__bp_dy_nodes = Object.create(null); }')
                except Exception:
                    pass
        _dynamic_scroll_collect(
            page, pace, checkpoint,
            count_fn=lambda: len(_merge_douyin_sources(
                parse_douyin_payloads(payloads, rule),
                _read_douyin_hook_nodes(page, rule),
                extract_douyin_dom(page, rule),
            )),
            target_count=target_count, max_rounds=10, stall_limit=2, on_round=guard,
        )
        items = _merge_douyin_sources(
            parse_douyin_payloads(payloads, rule),
            _read_douyin_hook_nodes(page, rule),
            extract_douyin_dom(page, rule),
        )
    finally:
        page.remove_listener('response', on_response)
    return items[:target_count]


# ---------- 抖音下拉联想拓词（窗口兜底） ----------

def collect_douyin_suggestions(pid, seed, suffixes=('', ' ', '全集', '合集', '未删减')):
    """在采集窗口中模拟输入抖音搜索框，读取原生下拉联想词。"""
    import drivers
    from playwright.sync_api import sync_playwright

    was_alive = drivers.is_alive(pid)
    results = []
    with sync_playwright() as pw:
        endpoint = drivers.open_endpoint(pid)
        browser = pw.chromium.connect_over_cdp(endpoint, is_local=True, timeout=30000)
        page = drivers.new_page(browser, pid)
        page.set_default_timeout(15000)
        try:
            page.goto('https://www.douyin.com/', wait_until='domcontentloaded', timeout=45000)
            if douyin_captcha(page):
                raise CaptchaRequired('抖音弹出人机验证，请在采集窗口手动完成后重试拓词。')
            inp = page.locator('[data-e2e="searchbar-input"], input[type="search"], input[placeholder*="搜索"]').first
            inp.wait_for(state='visible', timeout=10000)
            for suf in suffixes:
                q = (seed + suf) if suf in ('', ' ') else f'{seed} {suf}'
                inp.click()
                inp.fill('')
                inp.type(q, delay=60)
                page.wait_for_timeout(1400)
                words = page.evaluate('''() => {
                    const sels = ['[data-e2e="searchbar-popup"] li', '.search-suggest-popup li',
                                  '[class*="suggestPopup"] li', '[class*="search-suggest"] li',
                                  '[data-e2e="searchbar-popup"] [class*="item"]'];
                    const out = [];
                    for (const sel of sels) {
                        for (const el of document.querySelectorAll(sel)) {
                            const text = (el.innerText || '').trim().split('\\n')[0].trim();
                            if (text && !out.includes(text)) out.push(text);
                        }
                        if (out.length) break;
                    }
                    return out.slice(0, 12);
                }''')
                results.append((q, words or []))
        finally:
            try:
                page.close()
            except Exception:
                pass
    if not was_alive:
        try:
            drivers.close(pid)
        except Exception:
            pass
    return results


# ---------- 单条作品热门评论抓取（抖音 / X / 微博） ----------

def collect_item_comments(pid, platform, url, checkpoint=None, limit=25):
    """在采集窗口打开单条热点链接，抓取前 20–30 条热门评论以核实网盘拉新需求。"""
    import drivers
    from playwright.sync_api import sync_playwright

    pace = humanize.get_pace('fast')
    was_alive = drivers.is_alive(pid)
    paused = False
    comments = []
    with sync_playwright() as pw:
        endpoint = drivers.open_endpoint(pid)
        browser = pw.chromium.connect_over_cdp(endpoint, is_local=True, timeout=30000)
        page = drivers.new_page(browser, pid)
        page.set_default_timeout(18000)
        if platform == 'douyin':
            page.add_init_script(DOUYIN_INIT_SCRIPT)
        try:
            if platform == 'douyin':
                page.goto(url, wait_until='domcontentloaded', timeout=45000)
                if douyin_captcha(page):
                    paused = True
                    raise CaptchaRequired('抖音弹出人机验证，请在采集窗口手动完成后再查评论。')
                humanize.human_sleep(3.2, checkpoint)
                humanize.human_scroll(page, pace, checkpoint, rounds=2)
                page.wait_for_timeout(1200)
                hooked = page.evaluate('() => (window.__bp_dy_comments || []).slice(0, 60)') or []
                seen = set()
                for row in hooked:
                    cid = row.get('cid') or row.get('content')
                    if cid in seen:
                        continue
                    seen.add(cid)
                    comments.append(row)
                if not comments:
                    dom_rows = page.evaluate('''() => {
                        const out = [];
                        for (const node of document.querySelectorAll('[data-e2e="comment-item"], [class*="comment-item"]')) {
                            const text = (node.innerText || '').trim();
                            if (text && text.length >= 2) out.push({author: '', content: text.slice(0, 300), likes: 0});
                        }
                        return out.slice(0, 30);
                    }''') or []
                    comments.extend(dom_rows)
            elif platform == 'x':
                payloads = []

                def on_resp(response):
                    try:
                        if 'TweetDetail' in response.url and response.request.method in ('GET', 'POST'):
                            payloads.append(response.json())
                    except Exception:
                        pass

                page.on('response', on_resp)
                try:
                    page.goto(url, wait_until='domcontentloaded', timeout=45000)
                    _check_x_page(page)
                    humanize.human_sleep(2.8, checkpoint)
                    humanize.human_scroll(page, pace, checkpoint, rounds=2)
                    page.wait_for_timeout(1000)
                    main_id_match = re.search(r'/status/(\d+)', url)
                    main_id = main_id_match.group(1) if main_id_match else ''
                    parsed = parse_x_payloads(payloads, {'mode': 'keyword'})
                    for row in parsed:
                        if row['external_id'] != main_id:
                            comments.append({'author': row['author'], 'content': row['content'], 'likes': row['likes']})
                    if not comments:
                        dom_rows = extract_x_dom(page, {'mode': 'keyword'})
                        for row in dom_rows:
                            if row['external_id'] != main_id:
                                comments.append({'author': row['author'], 'content': row['content'], 'likes': row['likes']})
                finally:
                    page.remove_listener('response', on_resp)
            elif platform == 'weibo':
                match = re.search(r'(?:detail/|status/|^)(\d{10,22})', url)
                if not match:
                    raise ValueError('该条微博缺少具体博文 ID。')
                mid = match.group(1)
                page.goto('https://m.weibo.cn/', wait_until='domcontentloaded', timeout=45000)
                humanize.human_sleep(2.0, checkpoint)
                data = page.evaluate('''async (mid) => {
                    const r = await fetch('https://m.weibo.cn/comments/hotflow?id=' + mid + '&mid=' + mid + '&max_id_type=0',
                        {credentials: 'include', headers: {'X-Requested-With': 'XMLHttpRequest', 'MWeibo-Pwa': '1'}});
                    return await r.json();
                }''', mid)
                from hotspot.sources import parse_weibo_comments
                comments = parse_weibo_comments(data, limit=limit)
            else:
                raise ValueError('该平台暂不支持窗口查评论。')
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
    return comments[:limit]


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


def run_browser_rules(pid, rules, checkpoint, report, collect_x_trending=False, on_x_trends=None):
    """在采集窗口中依次执行规则与可选 X 趋势直采；report(rule, items, error)。返回 True 表示因人机验证暂停。"""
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
        if any(r.get('platform') == 'douyin' for r in rules):
            page.add_init_script(DOUYIN_INIT_SCRIPT)
        try:
            if collect_x_trending and on_x_trends:
                checkpoint()
                try:
                    on_x_trends(collect_x_trends(page, checkpoint, pace), None)
                except InterruptedError:
                    raise
                except Exception as exc:
                    on_x_trends([], str(exc)[:150] or type(exc).__name__)
            for index, rule in enumerate(rules):
                checkpoint()
                if index or collect_x_trending:
                    humanize.human_sleep(random.uniform(3.5, 7.5), checkpoint)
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
