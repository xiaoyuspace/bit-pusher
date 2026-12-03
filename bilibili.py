"""Bilibili Creator Center video submissions, one queue item per video."""
import hashlib
import json
import random
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

import humanize
import store
from batch import natural_key, read_txt


UPLOAD_URL = 'https://member.bilibili.com/platform/upload/video/frame'
HOME_URL = 'https://www.bilibili.com/'
COVER_TYPES = {'.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png'}
MAX_COVER_BYTES = 20 * 1024 * 1024


def checked_title(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 80 or len(value.strip().splitlines()) != 1:
        raise ValueError('每条标题须为一行，长度为 1–80 字。')
    return value.strip()


def batch_options(body):
    options = {}
    for key, label, limit in [('description', '简介', 2000), ('statement', '创作声明', 80),
                              ('category', '分区', 100), ('source', '转载来源', 200)]:
        value = body.get(key, '')
        if not isinstance(value, str) or len(value.strip()) > limit:
            raise ValueError(f'{label}最多可填 {limit} 字。')
        options[key] = value.strip()
    if not options['statement'] or not options['category']:
        raise ValueError('请选择创作声明并填写分区。')
    if options['statement'] == '内容为转载' and not options['source']:
        raise ValueError('请填写整批转载视频的实际来源。')
    return options


def read_cover(path):
    try:
        if path.stat().st_size > MAX_COVER_BYTES:
            raise ValueError(f'封面「{path.name}」超过 20 MB。')
        with path.open('rb') as source:
            data = source.read(MAX_COVER_BYTES + 1)
    except OSError as exc:
        raise ValueError(f'无法读取封面「{path.name}」，请检查图片路径。') from exc
    if len(data) > MAX_COVER_BYTES:
        raise ValueError(f'封面「{path.name}」超过 20 MB。')
    mime = COVER_TYPES.get(path.suffix.lower())
    header = b'\x89PNG\r\n\x1a\n' if mime == 'image/png' else b'\xff\xd8\xff'
    if not mime or not data.startswith(header):
        raise ValueError(f'封面「{path.name}」不是与扩展名匹配的 JPG 或 PNG 图片。')
    return data


def cover_files(folder, count):
    if not folder:
        return [None] * count
    root = Path(folder)
    if not root.is_absolute() or not root.is_dir():
        raise ValueError('请选择存在的封面图片文件夹。')
    covers = sorted((p for p in root.iterdir() if p.is_file() and p.suffix.lower() in COVER_TYPES),
                    key=lambda p: (natural_key(p), p.name))
    if len(covers) != count:
        raise ValueError(f'有 {count} 个视频、{len(covers)} 张 JPG/PNG 封面，每个视频需要一张封面。')
    return covers


def plan(body, profiles):
    ids = body.get('profiles')
    if not isinstance(ids, list) or not 1 <= len(ids) <= 200 or any(not isinstance(i, str) for i in ids):
        raise ValueError('请勾选 1–200 个投稿窗口。')
    selected = set(ids)
    targets = sorted((w for w in profiles if w['id'] in selected), key=lambda w: int(w['seq']))
    if len(selected) != len(ids) or len(targets) != len(ids):
        raise ValueError('窗口重复或已不存在，请刷新后重新选择。')
    root = Path(body.get('folder') or '')
    if not root.is_absolute() or not root.is_dir():
        raise ValueError('请选择本地视频文件夹。')
    tags = list(dict.fromkeys(t.strip() for t in re.split('[,，]', body.get('tags') or '') if t.strip()))
    if not 1 <= len(tags) <= 10 or any(len(t) > 20 for t in tags):
        raise ValueError('请填写 1–10 个标签，每个不超过 20 字。')
    files = sorted((p for p in root.iterdir() if p.is_file() and p.suffix.lower() in
                    ('.mp4', '.mov', '.webm')), key=lambda p: (natural_key(p), p.name))
    if not 1 <= len(files) <= 200:
        raise ValueError('请选择含有 1–200 个 MP4、MOV 或 WebM 文件的文件夹。')
    if len(files) != len(targets):
        raise ValueError(f'已选 {len(targets)} 个窗口，文件夹有 {len(files)} 个视频。每个窗口需要一个视频，请调整数量。')
    covers = cover_files(body.get('cover_folder'), len(files))
    options = batch_options(body)
    if body.get('title_file'):
        path = Path(body['title_file'])
        if not path.is_absolute() or path.suffix.lower() != '.txt' or not path.is_file() or path.stat().st_size > 5_000_000:
            raise ValueError('请选择不超过 5 MB 的本地标题 TXT 文件。')
        titles = re.split(r'(?m)^[^\S\n]*===[^\S\n]*$', read_txt(path))
        if len(titles) != len(files):
            raise ValueError(f'共有 {len(titles)} 条标题、{len(files)} 个视频，请用单独一行 === 分隔每条标题。')
        for i, title in enumerate(titles, 1):
            try:
                titles[i - 1] = checked_title(title)
            except ValueError as exc:
                raise ValueError(f'标题文件第 {i} 条有误。{exc}') from exc
    else:
        titles = [p.stem[:80] for p in files]
    rows = []
    for path, profile, title, cover in zip(files, targets, titles, covers):
        stat = path.stat()
        if not stat.st_size:
            raise ValueError(f'{path.name} 为空文件。')
        row_options = options
        if cover:
            row_options = dict(options, cover={'path': str(cover.resolve()),
                                               'sha256': hashlib.sha256(read_cover(cover)).hexdigest()})
        rows.append(dict(video=str(path.resolve()), filename=path.name, text=title, bili_options=row_options,
                         cover_name=cover.name if cover else '',
                         seq=profile['seq'], profile_id=profile['id'], profile_name=profile.get('name') or str(profile['seq']),
                         size=stat.st_size, modified=stat.st_mtime_ns, tags=','.join(tags)))
    signature = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
    return rows, signature


def is_submission(response):
    url = urlsplit(response.url)
    return (response.request.method == 'POST' and url.hostname == 'member.bilibili.com'
            and re.fullmatch(r'/x/(?:(?:v\d+|vu|vupre)/)?web/(?:(?:archives?|article)/)?add(?:/v\d+)?/?', url.path) is not None)


def checked_cover_bytes(cover):
    path = Path(cover['path'])
    data = read_cover(path)
    if hashlib.sha256(data).hexdigest() != cover['sha256']:
        raise ValueError(f'封面「{path.name}」在预览后已被替换，请重新预览并创建任务。')
    return data


def upload_cover(page, path, data, checkpoint, pace=None):
    from playwright.sync_api import Error, expect

    pace = pace or humanize.get_pace()
    image = {'name': path.name, 'mimeType': COVER_TYPES[path.suffix.lower()], 'buffer': data}
    slot = page.locator('.cover-module-main .cover-slot')
    editor = page.locator('.cover-editor:visible')
    responses = []

    def record_upload(response):
        url = urlsplit(response.url)
        if (response.request.method == 'POST' and url.hostname == 'member.bilibili.com'
                and url.path == '/x/vu/web/cover/up'):
            responses.append(response)

    stage = '打开主封面编辑器'
    try:
        humanize.pause_step(pace, checkpoint=checkpoint, scale=0.8)
        humanize.human_click(page, slot, pace, checkpoint=checkpoint)
        headings = editor.locator('.cover-editor-panel-canvas-title .text:visible')
        headings.first.wait_for()
        stage = '载入封面图片'
        area = editor.locator('.cover-upload .upload-area')
        # The domestic editor has two aspect ratios. Each can initially contain a video still.
        for heading in headings.all():
            checkpoint()
            humanize.pause_step(pace, checkpoint=checkpoint, scale=0.6)
            humanize.human_click(page, heading, pace, checkpoint=checkpoint)
            before = area.get_attribute('style') or ''
            humanize.human_sleep(random.uniform(0.25, 0.55), checkpoint=checkpoint)
            with page.expect_file_chooser() as picked:
                humanize.human_click(page, area, pace, checkpoint=checkpoint)
            picked.value.set_files(image)
            expect(area).to_have_attribute('style', re.compile('blob:'))
            if before:
                expect(area).not_to_have_attribute('style', before)
            panel = editor.locator('.cover-editor-panel-canvas > .active')
            panel.locator('.cover-editor-panel-canvas-image canvas').first.wait_for(state='attached')

        stage = '保存封面'
        checkpoint()
        humanize.pause_step(pace, checkpoint=checkpoint, scale=0.7)
        page.on('response', record_upload)
        try:
            finish = editor.locator('.cover-editor-button .submit:not(.submit-disabled)')
            humanize.human_click(page, finish, pace, checkpoint=checkpoint)
            sync_prompt = page.locator('.videoup-confirm-modal:visible').filter(has=page.locator('.sync-confirm-content'))
            deadline = time.monotonic() + 180
            uploaded_paths = set()
            while True:
                checkpoint()
                editing = editor.is_visible()
                while responses:
                    response = responses.pop(0)
                    result = response.json() if response.ok else {}
                    if result.get('code') != 0:
                        raise ValueError(f'B 站未接收封面「{path.name}」，请检查图片并重试。')
                    remote = (result.get('data') or {}).get('url')
                    if isinstance(remote, str) and urlsplit(remote).path not in ('', '/'):
                        uploaded_paths.add(urlsplit(remote).path)
                if not editing:
                    break
                if time.monotonic() >= deadline:
                    raise ValueError(f'等待 B 站保存封面「{path.name}」超时。')
                if sync_prompt.is_visible():
                    humanize.human_sleep(random.uniform(0.3, 0.7), checkpoint=checkpoint)
                    sync_btn = sync_prompt.locator('button, .bcc-button').filter(has_text=re.compile(r'^\s*(确认同步|確認同步)\s*$'))
                    humanize.human_click(page, sync_btn, pace, checkpoint=checkpoint)
                    sync_prompt.wait_for(state='hidden')
                    humanize.human_sleep(random.uniform(0.25, 0.55), checkpoint=checkpoint)
                    humanize.human_click(page, finish, pace, checkpoint=checkpoint)
                page.wait_for_timeout(250)
            stage = '核对已应用的主封面'
            preview = slot.locator('.cover-img')
            if not uploaded_paths:
                raise ValueError(f'未收到「{path.name}」的封面上传回执，已停止投稿。')
            assets = '|'.join(re.escape(asset) for asset in uploaded_paths)
            expect(preview).to_have_attribute('style', re.compile(rf'url\([^)]*(?:{assets})(?=["\')@?])'))
        finally:
            page.remove_listener('response', record_upload)
    except (Error, AssertionError) as exc:
        raise ValueError(f'封面「{path.name}」未能完成「{stage}」，请检查投稿页。') from exc


def fill_submission_fields(page, task, pace=None, checkpoint=None):
    from playwright.sync_api import Error, expect

    pace = pace or humanize.get_pace()
    options = json.loads(task['bili_options'])
    field = '标题'
    try:
        title = page.locator('input[placeholder*="标题"]:visible, .video-title input:visible').first
        humanize.pause_step(pace, checkpoint=checkpoint, scale=0.7)
        humanize.human_type(
            page, title, task['text'], pace,
            checkpoint=checkpoint, clear=True, multiline=False, allow_typo=True,
        )
        if options:
            field = '创作声明'
            humanize.pause_step(pace, checkpoint=checkpoint, scale=0.8)
            statement = page.locator('.creation-statement-container:visible')
            selected = statement.locator('.bcc-select-input-inner')
            if selected.input_value() != options['statement']:
                humanize.human_click(page, selected, pace, checkpoint=checkpoint)
                humanize.human_sleep(random.uniform(0.25, 0.6), checkpoint=checkpoint)
                opt = statement.locator('.bcc-option:not(.is-disabled)').get_by_text(options['statement'], exact=True)
                humanize.human_click(page, opt, pace, checkpoint=checkpoint)
            expect(selected).to_have_value(options['statement'])
            if options['statement'] == '内容为转载':
                field = '转载来源'
                humanize.pause_step(pace, checkpoint=checkpoint, scale=0.6)
                source = statement.locator('.statement-source input')
                humanize.human_type(
                    page, source, options['source'], pace,
                    checkpoint=checkpoint, clear=True, multiline=False, allow_typo=False,
                )
                expect(source).to_have_value(options['source'])

            field = '分区'
            humanize.pause_step(pace, checkpoint=checkpoint, scale=0.8)
            category = page.locator('.video-human-type:visible, .video-type:visible').first
            category_name = ' → '.join(part.strip() for part in options['category'].split('→'))
            current = category.locator('.select-item-cont')
            if current.inner_text().strip() != category_name:
                humanize.human_click(page, category.locator('.select-controller'), pace, checkpoint=checkpoint)
                humanize.human_sleep(random.uniform(0.25, 0.6), checkpoint=checkpoint)
                if ' → ' in category_name:
                    parent, child = category_name.split(' → ', 1)
                    humanize.human_click(page, category.locator('.drop-f-wrp').get_by_text(parent, exact=True), pace, checkpoint=checkpoint)
                    humanize.human_sleep(random.uniform(0.2, 0.45), checkpoint=checkpoint)
                    humanize.human_click(page, category.locator('.drop-t-wrp').get_by_text(child, exact=True), pace, checkpoint=checkpoint)
                else:
                    humanize.human_click(page, category.locator('.human-type-list').get_by_text(category_name, exact=True), pace, checkpoint=checkpoint)
            expect(current).to_have_text(category_name)

            field = '简介'
            humanize.pause_step(pace, checkpoint=checkpoint, scale=0.8)
            editor = page.locator('.desc-container:visible .ql-editor[contenteditable=true]')
            if options['description'] or editor.inner_text().strip():
                humanize.human_type(
                    page, editor, options['description'], pace,
                    checkpoint=checkpoint, clear=True, multiline=True, allow_typo=True,
                )
            editor.press('Tab')
            expect(editor).to_have_text(options['description'], use_inner_text=True)

        field = '标签'
        humanize.pause_step(pace, checkpoint=checkpoint, scale=0.8)
        tags = task['bili_tags'].split(',')
        group = page.locator('.tag-input-wrp:visible').filter(has=page.locator('input[placeholder*="标签"]'))
        labels = group.locator('.label-item-v2-content')
        for existing in labels.all_text_contents():
            if existing not in tags:
                remove_chip = group.locator('.label-item-v2-container').filter(has_text=re.compile('^' + re.escape(existing) + '$'))
                humanize.human_click(page, remove_chip, pace, checkpoint=checkpoint)
                expect(labels.filter(has_text=re.compile('^' + re.escape(existing) + '$'))).to_have_count(0, timeout=15000)
                humanize.human_sleep(random.uniform(0.15, 0.35), checkpoint=checkpoint)
        for tag in tags:
            if tag not in labels.all_text_contents():
                tag_input = group.locator('input')
                humanize.human_type(
                    page, tag_input, tag, pace,
                    checkpoint=checkpoint, clear=False, multiline=False, allow_typo=False,
                )
                humanize.human_sleep(random.uniform(0.15, 0.35), checkpoint=checkpoint)
                tag_input.press('Enter')
                expect(labels.filter(has_text=re.compile('^' + re.escape(tag) + '$'))).to_be_visible(timeout=15000)
                humanize.human_sleep(random.uniform(0.2, 0.45), checkpoint=checkpoint)
        if sorted(labels.all_text_contents()) != sorted(tags):
            raise ValueError('页面标签与整批配置不一致，请检查该窗口。')
        field = '标题'
        expect(title).to_have_value(task['text'])
    except (Error, AssertionError) as exc:
        raise ValueError(f'无法填写或核实「{field}」，请检查该窗口的投稿页和整批配置。') from exc


class SubmissionRejected(ValueError):
    pass


def submit_video(page, submit, click_pos=None):
    with page.expect_response(is_submission, timeout=60000) as received:
        if click_pos:
            submit.click(position=click_pos)
        else:
            submit.click()
    payload = received.value.json()
    if payload.get('code') != 0:
        message = 'B 站返回：' + str(payload.get('message') or '投稿未确认')[:150]
        if type(payload.get('code')) is int:
            raise SubmissionRejected(message)
        raise ValueError(message)
    data = payload.get('data') or {}
    bvid = str(data.get('bvid') or '')
    aid = str(data.get('aid') or '')
    if re.fullmatch(r'BV[A-Za-z0-9]{10}', bvid):
        video_id = bvid
    elif aid.isdigit() and int(aid) > 0:
        video_id = 'av' + aid
    else:
        raise ValueError('未收到稿件编号。')
    return 'https://www.bilibili.com/video/' + video_id


def dismiss_upload_notice(page):
    notice = page.locator('.videoup-notification-dialog:visible')
    if notice.is_visible():
        notice.locator('.vp-nd-f').click()
        notice.wait_for(state='hidden')


def upload_row(page, source):
    rows = page.locator('.file-list:visible .file-item:visible')
    if rows.count() != 1 or page.locator('.task-list-content-item:visible').count() != 1:
        raise ValueError('投稿页未显示唯一的视频任务，已停止投稿。')
    label = rows.locator('.title-text')
    if label.count() != 1 or label.inner_text().strip() != source.stem:
        raise ValueError('投稿页的视频文件名与本条任务不一致，已停止投稿。')
    return rows


def publish(publisher, task):
    from playwright.sync_api import sync_playwright
    from window_manager import browser_debug_endpoint, close_window_tabs
    from worker import bit

    tid, pid = task['id'], task['profile_id']
    settings = store.get_settings()
    pace = humanize.get_pace(settings.get('humanize_pace'))
    submitted = False

    def set_stage(label):
        publisher.activity = {'id': tid, 'label': label, 'since': time.time()}

    try:
        set_stage('等待同一窗口完成关窗')
        publisher.wait_for_previous_close(pid)
        publisher.checkpoint()
        set_stage('校验视频与封面素材')
        path, digest = store.file_hash(task['video'])
        if digest != task['file_hash']:
            raise ValueError('素材已变化，请重新创建任务。')
        cover = json.loads(task['bili_options']).get('cover')
        cover_data = checked_cover_bytes(cover) if cover else None
        with sync_playwright() as pw:
            set_stage('打开比特浏览器窗口')
            for attempt in range(3):
                endpoint = browser_debug_endpoint(bit('/browser/open', {'id': pid}))
                try:
                    browser = pw.chromium.connect_over_cdp(endpoint, is_local=True, timeout=30000)
                    page = browser.contexts[0].new_page()
                    break
                except Exception:
                    if attempt == 2:
                        raise
                    time.sleep(2)
            page.set_default_timeout(15000)
            set_stage('加载 B 站创作中心')
            page.goto(UPLOAD_URL, wait_until='domcontentloaded', timeout=60000)
            page.locator('input[name=buploader]').first.wait_for(state='attached')
            upload = page.locator('#video-up-app .upload-area:visible').filter(has=page.locator('.upload-btn'))
            upload.wait_for()
            if page.get_by_text('继续编辑', exact=True).first.is_visible():
                raise ValueError('该窗口有 B 站未提交的本地草稿，请先处理后重试。')
            humanize.pause_step(pace, checkpoint=publisher.checkpoint, scale=0.8)
            set_stage('上传视频至 B 站')
            store.update(tid, 'uploading', '正在上传至 B 站创作中心。')
            source = Path(path)
            file_input = path
            if source.stat().st_size <= 45 * 1024 * 1024:
                mime = {'.mp4': 'video/mp4', '.webm': 'video/webm', '.mov': 'video/quicktime'}[source.suffix.lower()]
                file_input = {'name': source.name, 'mimeType': mime,
                              'buffer': source.read_bytes()}
            dismiss_upload_notice(page)
            with page.expect_file_chooser() as chooser:
                humanize.human_click(page, upload, pace, checkpoint=publisher.checkpoint)
            chooser.value.set_files(file_input, timeout=120000)
            title = page.locator('input[placeholder*="标题"]:visible, .video-title input:visible').first
            deadline = time.monotonic() + 1200
            form_deadline = time.monotonic() + 90
            while not title.is_visible():
                publisher.checkpoint()
                dismiss_upload_notice(page)
                if time.monotonic() >= form_deadline or 'passport.bilibili.com' in page.url:
                    raise ValueError('未进入投稿编辑页，请检查 B 站登录和上传状态。')
                page.wait_for_timeout(500)
            dismiss_upload_notice(page)
            file_row = upload_row(page, source)
            uploaded = file_row.locator('.file-item-content-status-text .success')
            failure = file_row.locator('.file-item-content-status-text .fail')
            while not uploaded.is_visible():
                publisher.checkpoint()
                if failure.is_visible():
                    raise ValueError('视频上传失败：' + failure.inner_text().strip()[:120])
                if time.monotonic() >= deadline:
                    raise ValueError('视频上传未完成，请在窗口中检查。')
                page.wait_for_timeout(750)
            publisher.checkpoint()
            set_stage('模拟人工填写稿件信息')
            fill_submission_fields(page, task, pace=pace, checkpoint=publisher.checkpoint)
            if cover:
                set_stage('设置并核对自定义封面')
                store.update(tid, 'uploading', '正在设置并核对 B 站自定义封面。')
                upload_cover(page, Path(cover['path']), cover_data, publisher.checkpoint, pace=pace)
            if not upload_row(page, source).locator('.file-item-content-status-text .success').is_visible():
                raise ValueError('当前视频尚未上传完成，已停止投稿。')
            submit = page.get_by_text('立即投稿', exact=True).first
            submit.click(trial=True)
            set_stage('投稿前核对停顿')
            humanize.pause_before_submit(pace, checkpoint=publisher.checkpoint)
            click_pos = None
            box = submit.bounding_box(timeout=5000)
            if box and box['width'] >= 4 and box['height'] >= 4:
                ox = random.uniform(box['width'] * 0.25, box['width'] * 0.75)
                oy = random.uniform(box['height'] * 0.25, box['height'] * 0.75)
                humanize.human_move_to(page, box['x'] + ox, box['y'] + oy, pace, checkpoint=publisher.checkpoint)
                humanize.human_sleep(random.uniform(*pace.click_hover), checkpoint=publisher.checkpoint)
                click_pos = {'x': ox, 'y': oy}
            publisher.checkpoint()
            set_stage('提交 B 站稿件并等待回执')
            store.update(tid, 'submitting', '已准备提交 B 站稿件。')
            submitted = True
            url = submit_video(page, submit, click_pos=click_pos)
            store.update(tid, 'success', 'B 站已接收稿件，等待平台审核。', url)
            humanize.human_sleep(random.uniform(2.0, 4.5))
        try:
            close_window_tabs(pid, keep_url=HOME_URL)
            bit('/browser/close', {'id': pid})
        except Exception:
            store.update(tid, 'success', '投稿成功，标签页整理或关窗未完成。', url)
    except SubmissionRejected as exc:
        store.update(tid, 'failed', str(exc) + ' 本次未成功投稿。')
    except InterruptedError:
        store.update(tid, 'unknown' if submitted else 'cancelled', '任务已停止，请检查稿件状态。')
    except Exception as exc:
        reason = str(exc)[:180] if isinstance(exc, ValueError) else '创作中心页面、网络或必填项未就绪。'
        store.update(tid, 'unknown' if submitted else 'failed',
                     reason + (' 请到稿件管理核实，避免重复投稿。' if submitted else ' 本次未成功投稿。'))
