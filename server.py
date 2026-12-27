"""Web 入口：只做 HTTP 路由 + SSE + 静态文件，业务全部在 service.py。

端点：
  GET  /                      单页界面
  GET  /api/health
  GET  /api/config            POST /api/config
  POST /api/test
  POST /api/scan
  POST /api/translate
  GET  /api/jobs              GET /api/job?id=
  GET  /api/job/stream?id=    POST /api/job/stop
  POST /api/build
  POST /api/restore
  GET  /api/stats?path=
  GET  /api/fs/list?path=
  GET  /api/glossary          POST /api/glossary
"""
from __future__ import annotations

import json
import mimetypes
import sys
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import service
from core import __version__ as APP_VERSION
from core.job import drain

WEB = service.WEB


class Handler(BaseHTTPRequestHandler):
    server_version = 'minepack/1.3'
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        pass

    # ---------- 基础 ----------
    def _send(self, code: int, body: bytes, ctype: str = 'application/json; charset=utf-8'):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.send_header('Access-Control-Allow-Methods', 'GET,POST,OPTIONS')
        self.end_headers()
        self.wfile.write(body)

    def json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode('utf-8'))

    def err(self, msg: str, code: int = 400):
        self.json({'ok': False, 'error': msg}, code)

    def body(self) -> dict:
        n = int(self.headers.get('Content-Length') or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode('utf-8'))
        except Exception:
            return {}

    def do_OPTIONS(self):
        self._send(204, b'')

    # ---------- GET ----------
    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        arg = lambda k, d='': (q.get(k) or [d])[0]
        try:
            if u.path in ('/', '/index.html'):
                return self.static('index.html')
            if u.path.startswith('/static/'):
                return self.static(u.path[len('/static/'):])
            if u.path == '/api/health':
                return self.json({'ok': True, 'version': APP_VERSION, 'time': time.time(),
                                  'db': str(service.DB_PATH)})
            if u.path == '/api/config':
                return self.json({'ok': True, 'config': service.public_config()})
            if u.path == '/api/jobs':
                return self.json({'ok': True, 'jobs': service.manager().list()})
            if u.path == '/api/job':
                job = service.manager().get(arg('id'))
                if not job:
                    return self.err('任务不存在', 404)
                return self.json({'ok': True, 'job': job.snapshot()})
            if u.path == '/api/job/stream':
                return self.stream(arg('id'))
            if u.path == '/api/stats':
                return self.json({'ok': True, 'stats': service.stats(arg('path') or None)})
            if u.path == '/api/projects':
                return self.json({'ok': True, 'projects': service.list_projects()})
            if u.path == '/api/translations':
                res = service.review_translations(
                    project_root=arg('project_root') or None,
                    only_flagged=arg('only_flagged') in ('1', 'true', 'yes'),
                    flag=arg('flag') or None,
                    origin=arg('origin') or None,
                    provider=arg('provider') or None,
                    q=arg('q') or None,
                    source=(arg('source') or None),
                    bucket=arg('bucket') or None,
                    chapter=arg('chapter') or None,
                    limit=int(arg('limit', '50') or 50),
                    offset=int(arg('offset', '0') or 0),
                )
                return self.json({'ok': True, **res})
            if u.path == '/api/update/check':
                return self.json(service.check_update())
            if u.path == '/api/translations/export':
                data = service.export_translations(arg('project_root') or None)
                body = json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Disposition', 'attachment; filename="minepack-translations.json"')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if u.path == '/api/fs/list':
                return self.list_dir(arg('path') or str(Path.home()),
                                     arg('hidden') in ('1', 'true', 'yes'))
            if u.path == '/api/glossary':
                return self.json({'ok': True, 'glossary': service.glossary().map})
            if u.path == '/api/mcp/info':
                import mcp_server
                script = str(service.ROOT / 'mcp_server.py')
                py = sys.executable
                if getattr(sys, 'frozen', False):
                    py = 'python'
                    script = str(service.BASE / 'mcp_server.py')
                cfg = {
                    'mcpServers': {
                        'minepack': {
                            'command': py,
                            'args': [script],
                        }
                    }
                }
                return self.json({
                    'ok': True,
                    'version': APP_VERSION,
                    'transport': 'stdio',
                    'command': py,
                    'script': script,
                    'config': cfg,
                    'tools': [{'name': t['name'], 'description': t['description']} for t in mcp_server.TOOLS],
                })
            return self.err('未找到', 404)
        except Exception:
            return self.err(traceback.format_exc(limit=4), 500)

    # ---------- POST ----------
    def do_POST(self):
        u = urlparse(self.path)
        try:
            data = self.body()
            if u.path == '/api/config':
                cfg = data.get('config') or data
                merged = service.merge_config(cfg)
                service.save_config(merged)
                return self.json({'ok': True, 'config': service.public_config(merged)})
            if u.path == '/api/test':
                return self.json(service.test_llm(data.get('config') or data))
            if u.path == '/api/scan':
                path = (data.get('path') or '').strip().strip('"')
                if not path:
                    return self.err('请填写整合包目录或 jar/zip 文件路径')
                if not Path(path).exists():
                    return self.err(f'路径不存在: {path}')
                return self.json({'ok': True, 'scan': service.scan_summary(
                    path, data.get('include_embedded_json'), bool(data.get('refresh')))})
            if u.path == '/api/scan/upload':
                import base64, re as _re
                fname = _re.sub(r'[^A-Za-z0-9._\-\u4e00-\u9fff ]', '_', str(data.get('filename') or 'mod.jar'))
                b64 = str(data.get('content_b64') or '')
                if not b64:
                    return self.err('文件内容为空')
                up_dir = service.DATA / 'uploads'
                up_dir.mkdir(parents=True, exist_ok=True)
                dest = up_dir / fname
                dest.write_bytes(base64.b64decode(b64))
                return self.json({'ok': True, 'path': str(dest),
                                  'scan': service.scan_summary(str(dest), data.get('include_embedded_json'), True)})
            if u.path == '/api/fs/open':
                import os
                target = Path(str(data.get('path') or service.OUTPUT))
                if not target.exists():
                    target.mkdir(parents=True, exist_ok=True)
                if hasattr(os, 'startfile'):
                    os.startfile(str(target))
                    return self.json({'ok': True, 'path': str(target)})
                return self.err('当前系统不支持直接打开目录', 400)
            if u.path == '/api/translate':
                path = (data.get('path') or '').strip().strip('"')
                if not path:
                    return self.err('请填写整合包目录')
                snap = service.translate(path, int(data.get('limit') or 0),
                                         bool(data.get('retranslate')),
                                         data.get('config'),
                                         data.get('include_embedded_json'),
                                         data.get('scopes'),
                                         str(data.get('upgrade_from') or ''),
                                         data.get('namespaces'))
                return self.json({'ok': True, 'job': snap})
            if u.path == '/api/job/stop':
                job = service.manager().get(data.get('id') or '')
                if not job:
                    return self.err('任务不存在', 404)
                job.cancel.set()
                return self.json({'ok': True})
            if u.path == '/api/build':
                path = (data.get('path') or '').strip().strip('"')
                if not path:
                    return self.err('请填写整合包目录')
                rep = service.build_pack(
                    path,
                    out_dir=(data.get('out_dir') or '').strip() or None,
                    pack_name=(data.get('pack_name') or '').strip() or None,
                    pack_format=int(data.get('pack_format') or service.load_config().get('pack_format') or 34),
                    install=bool(data.get('install', True)),
                    write_kubejs=bool(data.get('write_kubejs', True)),
                    target_lang=(data.get('target_lang') or '').strip() or None,
                    enable_options=data.get('enable_options'),
                    bilingual=data.get('bilingual'),
                    bilingual_scopes=data.get('bilingual_scopes'))
                return self.json({'ok': True, 'report': rep})
            if u.path == '/api/restore':
                path = (data.get('path') or '').strip().strip('"')
                if not path:
                    return self.err('请填写整合包目录')
                rep = service.restore_pack(
                    path,
                    out_dir=(data.get('out_dir') or '').strip() or None,
                    pack_name=(data.get('pack_name') or '').strip() or None,
                    dry_run=bool(data.get('dry_run', False)))
                return self.json(rep)
            if u.path == '/api/projects':
                action = (data.get('action') or 'add').strip().lower()
                if action == 'add':
                    path = (data.get('path') or '').strip().strip('"')
                    if not path:
                        return self.err('请填写整合包目录')
                    proj = service.add_project(path, (data.get('name') or '').strip())
                    return self.json({'ok': True, 'project': proj})
                if action == 'relocate':
                    old_root = (data.get('old_root') or '').strip()
                    new_root = (data.get('new_root') or '').strip().strip('"')
                    if not old_root or not new_root:
                        return self.err('缺少原路径或新路径')
                    proj = service.relocate_project(old_root, new_root)
                    return self.json({'ok': True, 'project': proj})
                if action == 'delete':
                    root = (data.get('root') or '').strip()
                    if not root:
                        return self.err('缺少项目路径')
                    removed = service.delete_project(root)
                    return self.json({'ok': True, 'removed': removed})
                return self.err(f'未知操作: {action}')
            if u.path == '/api/translations/update':
                return self.json(service.update_translation(
                    str(data.get('id') or '').strip(),
                    data.get('dst_texts') or [],
                    bool(data.get('clear_flags', False))))
            if u.path == '/api/translations/undo':
                return self.json(service.undo_translation(str(data.get('id') or '').strip()))
            if u.path == '/api/translations/import-zip':
                import base64, tempfile
                zpath = (data.get('path') or '').strip().strip('"')
                if zpath:
                    return self.json(service.import_community_zip(Path(zpath), str(data.get('project_root') or '')))
                b64 = str(data.get('content_b64') or '')
                if not b64:
                    return self.err('请提供资源包 zip 文件')
                fname = str(data.get('filename') or 'community.zip')
                with tempfile.NamedTemporaryFile(suffix='.zip', delete=False) as tf:
                    tf.write(base64.b64decode(b64))
                    tmp = Path(tf.name)
                try:
                    res = service.import_community_zip(tmp, str(data.get('project_root') or ''))
                    res['file'] = fname
                    return self.json(res)
                finally:
                    tmp.unlink(missing_ok=True)
            if u.path == '/api/translations/confirm':
                return self.json(service.confirm_translations(data.get('ids') or []))
            if u.path == '/api/translations/retranslate':
                return self.json(service.retranslate_one(
                    str(data.get('id') or '').strip(),
                    data.get('config')))
            if u.path == '/api/translations/retranslate-batch':
                return self.json(service.retranslate_batch(
                    data.get('ids') or [],
                    data.get('config')))
            if u.path == '/api/translations/import':
                return self.json(service.import_translations(
                    data.get('records') or [],
                    str(data.get('project_root') or '')))
            if u.path == '/api/glossary':
                g = data.get('glossary') or {}
                target = service.GLOSSARY_PATH
                target.write_text(json.dumps(g, ensure_ascii=False, indent=2), encoding='utf-8')
                service.glossary(refresh=True)
                return self.json({'ok': True, 'count': len(service.glossary().map)})
            return self.err('未找到', 404)
        except ValueError as exc:
            return self.err(str(exc), 400)
        except Exception:
            return self.err(traceback.format_exc(limit=4), 500)

    # ---------- 静态 ----------
    def static(self, rel: str):
        p = (WEB / rel).resolve()
        if not str(p).startswith(str(WEB.resolve())) or not p.is_file():
            return self.err('文件不存在', 404)
        ctype = mimetypes.guess_type(p.name)[0] or 'application/octet-stream'
        if ctype.startswith('text/') or p.suffix in ('.js', '.css'):
            ctype += '; charset=utf-8'
        self._send(200, p.read_bytes(), ctype)

    # ---------- 业务 ----------
    def list_dir(self, path: str, show_hidden: bool = False):
        import os
        raw = Path(path).expanduser()
        p = raw
        while not p.is_dir() and p != p.parent:
            p = p.parent
        if not p.is_dir():
            p = Path.home()

        always_show = {'.minecraft', '.curseforge', '.modrinth', '.pcl', '.hmcl', '.fabric', '.minecraftx'}
        sys_skip = {'system volume information', '$recycle.bin', 'recovery', 'msocache', 'perflogs'}

        def _is_pack(d: Path) -> bool:
            try:
                return (d / 'mods').is_dir() or (d / 'config' / 'ftbquests').is_dir()
            except Exception:
                return False

        dirs = []
        try:
            for e in sorted(p.iterdir(), key=lambda x: x.name.lower()):
                name_low = e.name.lower()
                if e.name.startswith('$') or name_low in sys_skip:
                    continue
                if e.name.startswith('.') and name_low not in always_show and not show_hidden:
                    continue
                try:
                    if e.is_dir():
                        dirs.append({'name': e.name, 'path': str(e), 'is_pack': _is_pack(e)})
                except (PermissionError, OSError):
                    continue
        except PermissionError:
            return self.err('无权限访问该目录', 403)

        drives = []
        if os.name == 'nt':
            for ch in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ':
                root = f'{ch}:\\'
                try:
                    if Path(root).exists():
                        drives.append(root)
                except Exception:
                    pass
        else:
            drives = ['/']

        return self.json({
            'ok': True,
            'cwd': str(p),
            'parent': str(p.parent if p.parent != p else p),
            'drives': drives,
            'cwd_is_pack': _is_pack(p),
            'dirs': dirs[:500],
        })

    def stream(self, jid: str):
        job = service.manager().get(jid)
        if not job:
            return self.err('任务不存在', 404)
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
        self.send_header('Cache-Control', 'no-cache')
        self.send_header('Connection', 'keep-alive')
        self.send_header('X-Accel-Buffering', 'no')
        self.end_headers()
        try:
            self.wfile.write(f'data: {json.dumps({"type": "state", **job.snapshot()}, ensure_ascii=False)}\n\n'.encode())
            self.wfile.flush()
            last = time.time()
            while True:
                evs = drain(job, timeout=1.0)
                for ev in evs:
                    self.wfile.write(f'data: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n'.encode())
                if evs:
                    self.wfile.flush()
                    last = time.time()
                if job.state in ('done', 'error', 'stopped', 'interrupted') and not evs:
                    break
                if time.time() - last > 15:
                    self.wfile.write(b': ping\n\n')
                    self.wfile.flush()
                    last = time.time()
            self.wfile.write(b'event: close\ndata: {}\n\n')
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ValueError):
            pass


def main(host: str = '127.0.0.1', port: int = 8770):
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    print(f'[minepack] http://{host}:{port}  (Ctrl+C 退出)')
    print(f'[minepack] 数据库 {service.DB_PATH}')
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print('\n[minepack] 已退出')


if __name__ == '__main__':
    main(port=int(sys.argv[1]) if len(sys.argv) > 1 else 8770)

