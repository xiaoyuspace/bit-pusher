"""拟人化交互引擎：模拟真实用户的键入节律、鼠标轨迹、阅读停顿与队列冷却。"""
from dataclasses import dataclass
import random
import re
import time


@dataclass(frozen=True)
class PaceConfig:
    name: str
    label: str
    char_delay: tuple[float, float]
    cjk_chunk: tuple[int, int]
    cjk_delay: tuple[float, float]
    newline_delay: tuple[float, float]
    typo_rate: float
    click_hover: tuple[float, float]
    mouse_steps: tuple[int, int]
    step_pause: tuple[float, float]
    pre_submit_pause: tuple[float, float]
    x_browse_seconds: tuple[float, float]
    x_browse_scrolls: tuple[int, int]
    x_post_like_delay: tuple[float, float]
    queue_cooldown: tuple[float, float]


PACES = {
    'standard': PaceConfig(
        name='standard',
        label='标准拟人',
        char_delay=(0.055, 0.145),
        cjk_chunk=(2, 5),
        cjk_delay=(0.20, 0.50),
        newline_delay=(0.18, 0.42),
        typo_rate=0.03,
        click_hover=(0.15, 0.35),
        mouse_steps=(10, 18),
        step_pause=(0.8, 1.9),
        pre_submit_pause=(1.8, 3.5),
        x_browse_seconds=(6.0, 14.0),
        x_browse_scrolls=(1, 3),
        x_post_like_delay=(3.0, 7.5),
        queue_cooldown=(25.0, 55.0),
    ),
    'fast': PaceConfig(
        name='fast',
        label='快速拟人',
        char_delay=(0.025, 0.068),
        cjk_chunk=(3, 6),
        cjk_delay=(0.09, 0.22),
        newline_delay=(0.08, 0.20),
        typo_rate=0.0,
        click_hover=(0.06, 0.16),
        mouse_steps=(5, 10),
        step_pause=(0.35, 0.85),
        pre_submit_pause=(0.8, 1.6),
        x_browse_seconds=(2.0, 5.0),
        x_browse_scrolls=(1, 1),
        x_post_like_delay=(1.5, 3.5),
        queue_cooldown=(10.0, 25.0),
    ),
}

# 常见 QWERTY 邻近按键映射，用于极低概率模拟手误后退格修正
_NEIGHBOR_KEYS = {
    'a': 'sqw', 'b': 'vgn', 'c': 'xdfv', 'd': 'serfcx', 'e': 'wsdr',
    'f': 'drtgvc', 'g': 'ftyhbv', 'h': 'gyujnb', 'i': 'ujko', 'j': 'huikmn',
    'k': 'jiolm', 'l': 'kop', 'm': 'njk', 'n': 'bhjm', 'o': 'iklp',
    'p': 'ol', 'q': 'wa', 'r': 'edft', 's': 'awedxz', 't': 'rfgy',
    'u': 'yhji', 'v': 'cfgb', 'w': 'qase', 'x': 'zsdc', 'y': 'tghu', 'z': 'asx',
}

_CJK_RE = re.compile(r'[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]')
_LAST_CURSOR: dict[int, tuple[float, float]] = {}


def get_pace(name: str | None = None) -> PaceConfig:
    if name in PACES:
        return PACES[name]
    return PACES['standard']


def _rand_range(bounds: tuple[float, float], rng=random) -> float:
    low, high = bounds
    if high <= low:
        return low
    # 使用截断高斯分布，让延迟更贴近真实人工节律（集中在中间，偶有稍慢）
    mid = (low + high) / 2.0
    sigma = (high - low) / 4.2
    value = rng.gauss(mid, sigma)
    return max(low, min(high, value))


def human_sleep(seconds: float, checkpoint=None, step: float = 0.25) -> None:
    """可随时被停止信号中断的等待。"""
    if seconds <= 0:
        if checkpoint:
            checkpoint()
        return
    deadline = time.monotonic() + seconds
    while True:
        if checkpoint:
            checkpoint()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(step, remaining))


def pause_step(pace: PaceConfig, checkpoint=None, scale: float = 1.0) -> None:
    human_sleep(_rand_range(pace.step_pause) * scale, checkpoint=checkpoint)


def pause_before_submit(pace: PaceConfig, checkpoint=None) -> None:
    human_sleep(_rand_range(pace.pre_submit_pause), checkpoint=checkpoint)


def _char_kind(ch: str) -> str:
    if ' ' <= ch <= '~':
        return 'ascii'
    if _CJK_RE.match(ch):
        return 'cjk'
    return 'symbol'


def segment_line(line: str, cjk_min: int = 2, cjk_max: int = 5, rng=random) -> list[tuple[str, str]]:
    """将单行文本切分为拟人输入片段：(类型, 文本)。

    类型分为：
    - ascii: 可打印 ASCII 字符，逐字按键输入
    - cjk: 中日韩文字，按词组长度模拟输入法上屏
    - symbol: Emoji 及其他 Unicode 标点/符号，走安全插入避免丢字
    """
    if not line:
        return []
    segments: list[tuple[str, str]] = []
    idx = 0
    length = len(line)
    while idx < length:
        kind = _char_kind(line[idx])
        if kind == 'ascii':
            end = idx + 1
            while end < length and _char_kind(line[end]) == 'ascii':
                end += 1
            segments.append(('ascii', line[idx:end]))
            idx = end
        elif kind == 'cjk':
            chunk_size = rng.randint(max(1, cjk_min), max(cjk_min, cjk_max))
            end = idx + 1
            while end < length and (end - idx) < chunk_size and _char_kind(line[end]) == 'cjk':
                end += 1
            segments.append(('cjk', line[idx:end]))
            idx = end
        else:
            end = idx + 1
            while end < length and _char_kind(line[end]) == 'symbol':
                end += 1
            segments.append(('symbol', line[idx:end]))
            idx = end
    return segments


def _bezier_points(
    start: tuple[float, float],
    end: tuple[float, float],
    steps: int,
    rng=random,
) -> list[tuple[float, float]]:
    sx, sy = start
    ex, ey = end
    dx, dy = ex - sx, ey - sy
    dist = max(1.0, (dx * dx + dy * dy) ** 0.5)
    # 控制点沿法线方向轻微弯曲，模拟手腕弧线轨迹
    spread = min(90.0, dist * 0.25)
    cx = (sx + ex) / 2.0 + rng.uniform(-spread, spread)
    cy = (sy + ey) / 2.0 + rng.uniform(-spread, spread)
    points: list[tuple[float, float]] = []
    for i in range(1, steps + 1):
        t = i / steps
        # 缓出速度曲线：先快后慢靠近目标
        ease = 1.0 - (1.0 - t) * (1.0 - t)
        inv = 1.0 - ease
        x = inv * inv * sx + 2 * inv * ease * cx + ease * ease * ex
        y = inv * inv * sy + 2 * inv * ease * cy + ease * ease * ey
        if i < steps:
            x += rng.uniform(-1.2, 1.2)
            y += rng.uniform(-1.2, 1.2)
        points.append((x, y))
    return points


def human_move_to(page, target_x: float, target_y: float, pace: PaceConfig, checkpoint=None) -> None:
    """使用缓出二次贝塞尔曲线移动鼠标到指定坐标。"""
    key = id(page)
    start = _LAST_CURSOR.get(key)
    if start is None:
        vp = page.viewport_size or {'width': 1280, 'height': 800}
        start = (
            random.uniform(vp['width'] * 0.25, vp['width'] * 0.75),
            random.uniform(vp['height'] * 0.25, vp['height'] * 0.75),
        )
    steps = random.randint(*pace.mouse_steps)
    for px, py in _bezier_points(start, (target_x, target_y), steps):
        if checkpoint:
            checkpoint()
        page.mouse.move(px, py)
        time.sleep(random.uniform(0.008, 0.024))
    _LAST_CURSOR[key] = (target_x, target_y)
    # 控制缓存规模，避免长期运行堆积旧 page id
    if len(_LAST_CURSOR) > 64:
        _LAST_CURSOR.clear()
        _LAST_CURSOR[key] = (target_x, target_y)


def human_click(page, locator, pace: PaceConfig, checkpoint=None, timeout: int = 15000) -> None:
    """滚入视口 → 贝塞尔移动鼠标至元素内部随机偏移点 → 悬停 → 点击。"""
    if checkpoint:
        checkpoint()
    try:
        locator.scroll_into_view_if_needed(timeout=min(timeout, 5000))
    except Exception:
        pass
    box = None
    try:
        box = locator.bounding_box(timeout=min(timeout, 5000))
    except Exception:
        box = None
    if box and box['width'] >= 4 and box['height'] >= 4:
        ox = random.uniform(box['width'] * 0.25, box['width'] * 0.75)
        oy = random.uniform(box['height'] * 0.25, box['height'] * 0.75)
        try:
            human_move_to(page, box['x'] + ox, box['y'] + oy, pace, checkpoint=checkpoint)
        except Exception:
            pass
        human_sleep(_rand_range(pace.click_hover), checkpoint=checkpoint)
        locator.click(position={'x': ox, 'y': oy}, timeout=timeout)
    else:
        human_sleep(_rand_range(pace.click_hover), checkpoint=checkpoint)
        locator.click(timeout=timeout)


def human_scroll(page, pace: PaceConfig, checkpoint=None, rounds: int | None = None) -> None:
    """模拟用户阅读页面时的分段滚轮浏览。"""
    total = rounds if rounds is not None else random.randint(*pace.x_browse_scrolls)
    for _ in range(max(0, total)):
        if checkpoint:
            checkpoint()
        distance = random.randint(260, 680)
        # 拆成 3~5 次小滚轮，贴近物理滚轮惯性
        chunks = random.randint(3, 5)
        per = distance / chunks
        for _ in range(chunks):
            page.mouse.wheel(0, per + random.uniform(-20, 20))
            human_sleep(random.uniform(0.05, 0.14), checkpoint=checkpoint)
        human_sleep(random.uniform(1.0, 2.8), checkpoint=checkpoint)


def human_type(
    page,
    locator,
    text: str,
    pace: PaceConfig,
    *,
    checkpoint=None,
    clear: bool = False,
    multiline: bool = True,
    allow_typo: bool = True,
    newline_key: str = 'Enter',
    timeout: int = 15000,
) -> None:
    """模拟真人在输入框/富文本编辑器中输入内容。

    - 自动按行与字符类型分段：ASCII 逐字键入，中文词组模拟 IME 上屏，Emoji 安全插入。
    - 超过 300 字符的长文本自动平滑加速，兼顾拟真度与任务时长。
    """
    normalized = text.replace('\r\n', '\n').replace('\r', '\n')
    human_click(page, locator, pace, checkpoint=checkpoint, timeout=timeout)
    human_sleep(random.uniform(0.12, 0.30), checkpoint=checkpoint)

    if clear:
        page.keyboard.press('Control+A')
        human_sleep(random.uniform(0.08, 0.18), checkpoint=checkpoint)
        page.keyboard.press('Backspace')
        human_sleep(random.uniform(0.12, 0.28), checkpoint=checkpoint)

    if not normalized:
        return

    # 长文本（如 B 站长简介或长推文）自动缩放延迟，防止超时
    speed_scale = 1.0
    total_len = len(normalized)
    if total_len > 600:
        speed_scale = 0.38
    elif total_len > 260:
        speed_scale = 0.58

    lines = normalized.split('\n') if multiline else [normalized.replace('\n', ' ')]
    can_typo = allow_typo and pace.typo_rate > 0 and total_len <= 400

    for line_idx, line in enumerate(lines):
        if checkpoint:
            checkpoint()
        segments = segment_line(line, pace.cjk_chunk[0], pace.cjk_chunk[1])
        for kind, chunk in segments:
            if checkpoint:
                checkpoint()
            if kind == 'ascii':
                for ch in chunk:
                    if checkpoint:
                        checkpoint()
                    lower = ch.lower()
                    if (
                        can_typo
                        and lower in _NEIGHBOR_KEYS
                        and random.random() < pace.typo_rate
                    ):
                        wrong = random.choice(_NEIGHBOR_KEYS[lower])
                        if ch.isupper():
                            wrong = wrong.upper()
                        page.keyboard.type(wrong)
                        human_sleep(random.uniform(0.16, 0.34) * speed_scale, checkpoint=checkpoint)
                        page.keyboard.press('Backspace')
                        human_sleep(random.uniform(0.09, 0.20) * speed_scale, checkpoint=checkpoint)
                    page.keyboard.type(ch)
                    delay = _rand_range(pace.char_delay) * speed_scale
                    if ch in ',.!?;:':
                        delay += random.uniform(0.08, 0.22) * speed_scale
                    human_sleep(delay, checkpoint=checkpoint)
            elif kind == 'cjk':
                # 模拟拼音敲击耗时后候选词上屏
                think = _rand_range(pace.cjk_delay) * speed_scale
                human_sleep(think * 0.65, checkpoint=checkpoint)
                page.keyboard.insert_text(chunk)
                human_sleep(think * 0.35, checkpoint=checkpoint)
            else:
                page.keyboard.insert_text(chunk)
                delay = _rand_range(pace.char_delay) * 1.4 * speed_scale
                if any(p in chunk for p in '，。！？；：'):
                    delay += random.uniform(0.12, 0.30) * speed_scale
                human_sleep(delay, checkpoint=checkpoint)

        if line_idx < len(lines) - 1:
            human_sleep(_rand_range(pace.newline_delay) * speed_scale, checkpoint=checkpoint)
            page.keyboard.press(newline_key)
            human_sleep(random.uniform(0.08, 0.22) * speed_scale, checkpoint=checkpoint)
