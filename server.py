import errno
import json
import secrets
import socket
import os
import subprocess
import sys
from threading import Lock, Thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse
import store
import batch
import drivers
import hotspot
import platforms
import window_manager as wm
import window_sync
from worker import profiles, publisher

VERSION = '2026-12-07-radar-pro'
PORT = 8766
TOKEN = secrets.token_urlsafe(32)
PICKER_LOCK = Lock()


def pick_batch_path(kind):
    if kind not in ('folder', 'cover_folder', 'text_file', 'title_file'):
        raise ValueError('无效的素材选择类型。')
    if not PICKER_LOCK.acquire(blocking=False):
        raise ValueError('已有选择窗口打开，请先完成或取消。')
    try:
        result = subprocess.run(
            [sys.executable, '-X', 'utf8', str(store.ROOT / 'server.py'), '--pick-batch-path', kind],
            capture_output=True, encoding='utf-8', check=True,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
        )
        return json.loads(result.stdout)
    except (OSError, subprocess.CalledProcessError, ValueError):
        raise ValueError('无法打开本地选择窗口，请确认在运行发布台的 Windows 桌面上操作。') from None
    finally:
        PICKER_LOCK.release()


def show_batch_picker(kind):
    from tkinter import Tk, filedialog

    root = Tk()
    try:
        root.withdraw()
        root.attributes('-topmost', True)
        if kind in ('folder', 'cover_folder'):
            title = '选择封面图片文件夹' if kind == 'cover_folder' else '选择视频文件夹'
            return filedialog.askdirectory(parent=root, title=title, mustexist=True)
        title = '选择标题 TXT 文件' if kind == 'title_file' else '选择文案 TXT 文件'
        return filedialog.askopenfilename(parent=root, title=title, filetypes=[('TXT 文本文件', '*.txt')])
    finally:
        root.destroy()


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*_):
        pass

    def send(self,value,status=200,mime='application/json; charset=utf-8'):
        data = value if isinstance(value,bytes) else json.dumps(value,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' https: data:; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def host_ok(self):
        return self.headers.get('Host') in (f'127.0.0.1:{PORT}',f'localhost:{PORT}')

    def do_GET(self):
        if not self.host_ok():
            return self.send({'error':'Host rejected'},403)
        path = urlparse(self.path).path
        if path == '/api/state':
            with publisher.lock:
                running = bool(publisher.thread and publisher.thread.is_alive())
                current = publisher.current
                activity = publisher.activity
                closing_tasks = publisher.closing_task_ids()
                reserved_profiles = sorted(publisher.reserved_profiles())
            return self.send({'version':VERSION,'batch_manual_check':True,'editable_batch':True,'text_only_batch':True,'bili_batch_options':True,'bili_cover_folder':True,'humanize':True,
                              'pid':os.getpid(),'token':TOKEN,'tasks':store.tasks(),
                              'running':running,'current':current,'activity':activity,
                              'closing_tasks':closing_tasks,'reserved_profiles':reserved_profiles,'window_job':wm.job,
                              'window_sync':window_sync.status,'window_sync_revision':window_sync.revision,
                              'settings':store.get_settings(),'presets':store.list_presets(),'platforms':platforms.list_platforms(),
                              'local_chrome':True,'hotspot':True,'hotspot_job':hotspot.job,'hotspot_new_count':hotspot.new_count()})
        if path == '/api/settings':
            return self.send({'settings':store.get_settings()})
        if path == '/api/presets':
            return self.send({'presets':store.list_presets()})
        if path == '/api/hotspots':
            return self.send({'items':hotspot.list_items(),'rules':hotspot.list_rules(),'preset_packs':hotspot.list_preset_packs(),'job':hotspot.job})
        if path == '/api/profiles':
            try:
                windows = wm.listing()
            except Exception:
                return self.send({'error':'读取窗口列表失败，请检查比特浏览器或本机数据目录。'},502)
            return self.send({'profiles':windows,'drivers':drivers.status})
        files = {'/':('index.html','text/html; charset=utf-8'),'/app.js':('app.js','text/javascript; charset=utf-8'),'/style.css':('style.css','text/css; charset=utf-8')}
        if path in files:
            name,mime = files[path]
            return self.send((store.ROOT/'static'/name).read_bytes(),mime=mime)
        return self.send({'error':'Not found'},404)

    def do_POST(self):
        if not self.host_ok() or self.headers.get('X-Publisher-Token') != TOKEN:
            return self.send({'error':'请求校验失败，请刷新页面。'},403)
        try:
            size = int(self.headers.get('Content-Length',0))
            limit = 1_000_000 if self.path == '/api/windows/credentials/import' else 200_000
            if self.path in ('/api/batch/preview','/api/batch/create'):
                limit = 12_000_000
            if not 0 <= size <= limit:
                raise ValueError('请求过大。')
            body = json.loads(self.rfile.read(size) or b'{}')
            if self.path == '/api/settings':
                return self.send({'settings': store.update_settings(body)})
            if self.path == '/api/presets/save':
                preset = store.save_preset(body.get('platform'), body.get('name'), body.get('data'))
                return self.send({'preset': preset, 'presets': store.list_presets()})
            if self.path == '/api/presets/delete':
                store.delete_preset(body.get('id'))
                return self.send({'ok': True, 'presets': store.list_presets()})
            if self.path == '/api/chrome/detect':
                from drivers.local_chrome import find_chrome
                return self.send({'path': find_chrome()})
            if self.path == '/api/windows/proxy-check':
                return self.send({'ip': wm.proxy_exit_ip(body.get('id'))})
            if self.path == '/api/hotspots/collect':
                hotspot.start('manual', body.get('scope'))
                return self.send({'ok': True, 'job': hotspot.job})
            if self.path == '/api/hotspots/stop':
                hotspot.stop()
                return self.send({'ok': True})
            if self.path == '/api/hotspots/update':
                changed = hotspot.update_items(body.get('ids'), body.get('status'), body.get('resource_note'))
                return self.send({'changed': changed})
            if self.path == '/api/hotspots/delete':
                return self.send({'deleted': hotspot.delete_items(body.get('ids'))})
            if self.path == '/api/hotspots/rules/save':
                rule_id = hotspot.save_rule(body)
                return self.send({'id': rule_id, 'rules': hotspot.list_rules()})
            if self.path == '/api/hotspots/rules/presets':
                return self.send(hotspot.import_preset_rules(body.get('pack') or 'all'))
            if self.path == '/api/hotspots/rules/delete':
                hotspot.delete_rule(body.get('id'))
                return self.send({'ok': True, 'rules': hotspot.list_rules()})
            if self.path == '/api/hotspots/benchmarks':
                return self.send(hotspot.benchmarks(body.get('platform') or 'all', body.get('category') or 'all'))
            if self.path == '/api/hotspots/expand':
                return self.send(hotspot.expand_keywords(body.get('seed'), body.get('platforms'), body.get('mode') or 'resource'))
            if self.path == '/api/hotspots/comments':
                return self.send(hotspot.inspect_comments(body.get('id')))
            if self.path == '/api/windows/credentials/export':
                return self.send({'records': wm.export_credentials()})
            if self.path == '/api/windows/credentials/import':
                if not wm.operation_lock.acquire(blocking=False):
                    raise ValueError('窗口操作正在执行，请稍后再导入。')
                try:
                    result = wm.import_credentials(body.get('records'))
                finally:
                    wm.operation_lock.release()
                return self.send(result)
            if self.path == '/api/windows/extract-logins':
                return self.send({'logins': wm.extract_logins(str(body.get('text', '')))})
            if self.path == '/api/windows/manual-check':
                wm.manual_check(body)
                return self.send({'ok':True})
            if self.path == '/api/windows/browse/stop':
                wm.stop_browsing()
                return self.send({'ok':True})
            if self.path == '/api/windows':
                wm.start(body)
                return self.send({'ok':True})
            if self.path in ('/api/bili/preview', '/api/bili/create'):
                import bilibili
                rows, signature = bilibili.plan(body, profiles())
                if self.path.endswith('/preview'):
                    return self.send({'rows': rows, 'signature': signature})
                if body.get('signature') != signature:
                    raise ValueError('视频、封面、标题、窗口或投稿配置已变化，请重新预览。')
                titles = body.get('titles')
                if not isinstance(titles, list) or len(titles) != len(rows):
                    raise ValueError('请重新预览标题。')
                with store.connect() as db:
                    db.execute('BEGIN IMMEDIATE')
                    ids = []
                    for row, title in zip(rows, titles):
                        row['text'] = bilibili.checked_title(title)
                        ids.append(store.create_task(row, db, platform='bilibili', tags=row['tags']))
                try:
                    publisher.run(ids)
                except ValueError as exc:
                    return self.send({'message': f'已保存 {len(ids)} 条草稿。{exc}'})
                return self.send({'message': f'已加入队列，共 {len(ids)} 条 B 站视频投稿。'})
            if self.path == '/api/batch/pick':
                return self.send({'path':pick_batch_path(body.get('kind'))})
            if self.path in ('/api/batch/preview','/api/batch/create'):
                available = profiles()
                prepared = batch.plan(body.get('folder'),body.get('text_file'),body.get('profiles'),
                                      available,body.get('generated',''),body.get('text_only') is True)
                if self.path == '/api/batch/preview':
                    wm.require_ready(body.get('profiles'))
                    return self.send(prepared)
                if body.get('signature') != prepared['signature']:
                    raise ValueError('素材或窗口信息已变化，请重新预览。')
                rows = batch.apply_edits(prepared, body.get('edits'), available)
                wm.require_ready([row['profile_id'] for row in rows])
                ids = batch.create(rows)
                started = body.get('run', True) is True
                warning = ''
                if started:
                    try:
                        publisher.run(ids)
                    except ValueError as e:
                        started = False
                        warning = str(e)
                return self.send({'ids':ids,'started':started,'warning':warning,
                                  'failure_folder':prepared['failure_folder']})
            if self.path == '/api/task':
                wm.require_ready([body.get('profile_id')])
                return self.send({'id':store.create_task(body)})
            if self.path == '/api/tasks/reassign':
                publisher.reassign_failed(body.get('id'), body.get('profile_id'))
                return self.send({'ok':True})
            if self.path == '/api/run':
                publisher.run(body.get('ids'))
            elif self.path == '/api/tasks/delete':
                with publisher.lock:
                    ids = body.get('ids')
                    if isinstance(ids, list) and any(tid in publisher.closing_task_ids() for tid in ids):
                        raise ValueError('所选任务仍在等待关窗，请稍后再删除。')
                    deleted = store.delete_tasks(ids, current=publisher.current)
                return self.send({'deleted':deleted})
            elif self.path == '/api/stop':
                publisher.stop()
            elif self.path == '/api/resolve':
                with publisher.lock:
                    store.resolve(body.get('id'),str(body.get('url','')).strip())
            else:
                return self.send({'error':'Not found'},404)
            return self.send({'ok':True})
        except (ValueError,TypeError,KeyError) as e:
            return self.send({'error':str(e)},400)
        except Exception:
            return self.send({'error':'本地操作失败，请检查文件路径及目录权限。'},500)


class LocalServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--pick-batch-path':
        print(json.dumps(show_batch_picker(sys.argv[2]), ensure_ascii=False))
        raise SystemExit(0)
    try:
        server = LocalServer(('127.0.0.1', PORT), Handler)
    except OSError as error:
        if error.errno != errno.EADDRINUSE and getattr(error, 'winerror', None) != 10048:
            raise
        print(f'端口 {PORT} 已被占用。若比特发布台已在运行，请直接打开 http://127.0.0.1:{PORT}。', file=sys.stderr)
        raise SystemExit(1) from None
    store.init()
    drivers.LOCAL.restore_bridges()
    Thread(target=window_sync.run, daemon=True).start()
    Thread(target=hotspot.scheduler_loop, daemon=True).start()
    print(f'Bit Publisher: http://127.0.0.1:{PORT}',flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        publisher.stop()
        server.server_close()
