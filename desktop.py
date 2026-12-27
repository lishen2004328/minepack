"""桌面壳（可选）：pywebview 原生窗口 + 系统托盘 + 任务完成通知。

设计原则：**壳是壳，引擎是引擎**。
- core / service / server 仍然零第三方依赖；
- 这里没装 pywebview / pystray 也能跑：自动降级成 Edge/Chrome 的 `--app` 无边框窗口；
- 关窗口默认缩到托盘，托盘菜单能打开界面 / 停止任务 / 打开输出目录 / 退出；
- 翻译跑完或报错，托盘弹通知（pystray 的 notify 走 Windows 气泡）。

用法：
  python desktop.py                 自动选：有 pywebview 用原生窗口
  python desktop.py --browser       强制用浏览器 --app 窗口
  python desktop.py --port 9000
  python desktop.py --no-tray       不要托盘，关窗即退出
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import service                      # noqa: E402
import server as web_server         # noqa: E402

APP_NAME = 'minepack'


def log(msg: str) -> None:
    try:
        print(f'[desktop] {msg}', flush=True)
    except Exception:
        pass


# ---------------------------------------------------------------- DPI 与屏幕
def dpi_aware() -> None:
    """声明 DPI 感知。

    默认**不调用**：实测在 4K@175% 上，若进程先声明 Per-Monitor aware，
    WebView2 的 `window.innerWidth` 会等于窗口物理宽（2208）而不是 1262，
    页面被按 1.75 倍放大、右栏被切掉一半。保持进程 DPI-unaware 时，
    系统做整体缩放、WebView2 报 CSS 视口 1259 + dpr 1.75，布局才是对的。
    需要强制开启时设环境变量 TRANSLATOR_DPI_AWARE=1。
    """
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)      # PER_MONITOR_AWARE
    except Exception:
        try:
            import ctypes
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def work_area() -> tuple[int, int, int, int]:
    """屏幕可用区域 (left, top, width, height)，已扣掉任务栏。"""
    try:
        import ctypes
        from ctypes import wintypes
        r = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0):
            return r.left, r.top, r.right - r.left, r.bottom - r.top
    except Exception:
        pass
    return 0, 0, 1280, 800


def dpi_scale() -> float:
    try:
        import ctypes
        hdc = ctypes.windll.user32.GetDC(0)
        dpi = ctypes.windll.gdi32.GetDeviceCaps(hdc, 88)     # LOGPIXELSX
        ctypes.windll.user32.ReleaseDC(0, hdc)
        return max(1.0, dpi / 96.0)
    except Exception:
        return 1.0


def physical_target() -> tuple[int, int]:
    """目标窗口物理尺寸：宽 58%、高 78% 屏幕，保证 4K@175% 下 CSS 视口也够宽。"""
    _, _, sw, sh = work_area()
    return int(sw * 0.58), int(sh * 0.78)


def window_geometry() -> dict:
    """创建窗口用保守的逻辑尺寸，随后在 GUI 就绪时按物理目标 resize 一次。

    pywebview 6 在 Windows 上按物理像素建窗，但会对超出工作区的请求做 clamp，
    所以「建小一点 + 起来后 resize」最稳。
    """
    return {'width': 1200, 'height': 800}


# ---------------------------------------------------------------- 端口与后端
def probe(port: int, timeout: float = 0.8) -> bool:
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=timeout) as r:
            return json.loads(r.read().decode('utf-8')).get('ok', False)
    except Exception:
        return False


def free_port(start: int = 8770) -> int:
    for p in range(start, start + 30):
        with socket.socket() as s:
            if s.connect_ex(('127.0.0.1', p)) != 0:
                return p
    raise RuntimeError('找不到可用端口')


def start_backend(port: int) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer(('127.0.0.1', port), web_server.Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True, name='http').start()
    return srv


# ---------------------------------------------------------------- 图标
def app_icon():
    """托盘/窗口图标：优先加载个性化 Minecraft 风格 minepack.png，缺失时退回绘制。"""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return None
    for candidate in (service.WEB / 'minepack.png', ROOT / 'assets' / 'minepack.png'):
        if candidate.is_file():
            try:
                return Image.open(candidate).convert('RGBA').resize((64, 64), Image.Resampling.LANCZOS)
            except Exception:
                continue
    img = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([3, 3, 61, 61], radius=15, fill=(79, 156, 249, 255))
    drawn = False
    for font_path in (r'C:\Windows\Fonts\msyhbd.ttc', r'C:\Windows\Fonts\msyh.ttc',
                      r'C:\Windows\Fonts\simhei.ttf'):
        if not os.path.exists(font_path):
            continue
        try:
            font = ImageFont.truetype(font_path, 40)
            box = d.textbbox((0, 0), '译', font=font)
            d.text(((64 - (box[2] - box[0])) / 2 - box[0], (64 - (box[3] - box[1])) / 2 - box[1]),
                   '译', font=font, fill=(255, 255, 255, 255))
            drawn = True
            break
        except Exception:
            continue
    if not drawn:                       # 兜底：三条白横线
        for i, y in enumerate((20, 31, 42)):
            d.rectangle([16, y, 48 - i * 8, y + 4], fill=(255, 255, 255, 255))
    return img


# ---------------------------------------------------------------- 浏览器降级
def find_browser() -> str | None:
    candidates = [
        r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Google\Chrome\Application\chrome.exe',
        r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return None


def open_as_app(url: str) -> subprocess.Popen | None:
    exe = find_browser()
    if not exe:
        import webbrowser
        webbrowser.open(url)
        return None
    profile = service.DATA / 'browser-profile'
    profile.mkdir(parents=True, exist_ok=True)
    return subprocess.Popen([exe, f'--app={url}', '--window-size=1320,900',
                             f'--user-data-dir={profile}', '--no-first-run',
                             '--no-default-browser-check'])


# ---------------------------------------------------------------- 托盘
class Tray:
    def __init__(self, url: str, on_show, on_quit, backend: ThreadingHTTPServer | None):
        self.url = url
        self.on_show = on_show
        self.on_quit = on_quit
        self.backend = backend
        self.icon = None
        self._seen: dict[str, str] = {}
        self._stop = threading.Event()

    def start(self) -> bool:
        try:
            import pystray
            from pystray import MenuItem as Item, Menu
        except Exception as exc:
            log(f'托盘不可用（{exc}），窗口关闭即退出')
            return False
        image = app_icon()
        if image is None:
            log('托盘不可用（缺 Pillow）')
            return False

        def stop_job(icon=None, item=None):
            jobs = service.manager().list(limit=10)
            running = [j for j in jobs if j['state'] == 'running']
            if not running:
                self.notify('当前没有运行中的任务')
                return
            for j in running:
                job = service.manager().get(j['id'])
                if job:
                    job.cancel.set()
            self.notify(f'已请求停止 {len(running)} 个任务')

        def open_output(icon=None, item=None):
            path = service.OUTPUT
            path.mkdir(parents=True, exist_ok=True)
            try:
                os.startfile(str(path))
            except Exception:
                self.notify(str(path))

        menu = Menu(
            Item('打开界面', lambda *_: self.on_show(), default=True),
            Item('停止当前任务', stop_job),
            Item('打开输出目录', open_output),
            Menu.SEPARATOR,
            Item('退出', lambda *_: self.on_quit()),
        )
        self.icon = pystray.Icon('minepack', image, APP_NAME, menu)
        threading.Thread(target=self.icon.run, daemon=True, name='tray').start()
        threading.Thread(target=self._watch, daemon=True, name='watch').start()
        return True

    def notify(self, msg: str, title: str = APP_NAME) -> None:
        if self.icon:
            try:
                self.icon.notify(msg, title)
                return
            except Exception:
                pass
        log(msg)

    def stop_watch(self) -> None:
        self._stop.set()
        if self.icon:
            try:
                self.icon.stop()
            except Exception:
                pass

    def _watch(self) -> None:
        """轮询任务状态，running → done/error 时弹通知。"""
        while not self._stop.is_set():
            try:
                for j in service.manager().list(limit=10):
                    prev = self._seen.get(j['id'])
                    if prev in ('pending', 'running') and j['state'] in ('done', 'error', 'stopped'):
                        if j['state'] == 'done':
                            self.notify(f"{j['message']}（{Path(j['path']).name}）")
                        elif j['state'] == 'error':
                            self.notify(f"任务出错：{(j['message'] or '')[:120]}")
                        else:
                            self.notify('任务已停止，进度已保存')
                    self._seen[j['id']] = j['state']
            except Exception:
                pass
            self._stop.wait(3)


# ---------------------------------------------------------------- 主流程
def main() -> None:
    ap = argparse.ArgumentParser(description='minepack 桌面版')
    ap.add_argument('--port', type=int, default=8770)
    ap.add_argument('--browser', action='store_true', help='强制用浏览器 --app 窗口')
    ap.add_argument('--no-tray', action='store_true', help='不启用托盘')
    ap.add_argument('--hidden', action='store_true',
                    help='静默启动：不显示窗口、不抢前台，只驻留托盘（隐含启用托盘）')
    args = ap.parse_args()
    if os.environ.get('TRANSLATOR_DPI_AWARE') == '1':
        dpi_aware()

    # 1. 已有实例就复用，避免开第二个服务抢数据库
    if probe(args.port) or probe(8770):
        port = args.port if probe(args.port) else 8770
        backend = None
        log(f'复用已在运行的后端 :{port}')
    else:
        port = free_port(args.port)
        backend = start_backend(port)
        log(f'后端已启动 :{port}')
    url = f'http://127.0.0.1:{port}/'

    state = {'window': None, 'quitting': False}

    def do_quit():
        if state['quitting']:
            return
        state['quitting'] = True
        tray.stop_watch()
        win = state['window']
        try:
            if win is not None:
                win.destroy()
        except Exception:
            pass
        if backend:
            try:
                backend.shutdown()
            except Exception:
                pass
        os._exit(0)

    def do_show():
        win = state['window']
        try:
            if win is not None:
                win.show()
                win.restore()
        except Exception:
            pass

    tray = Tray(url, do_show, do_quit, backend)

    # 2. 有 pywebview 就原生窗口
    use_webview = False
    if not args.browser:
        try:
            import webview
            use_webview = True
        except Exception as exc:
            log(f'pywebview 不可用（{exc}），改用浏览器窗口')

    if use_webview:
        import webview
        geo = window_geometry()
        target = physical_target()
        log(f'目标窗口 {target[0]}x{target[1]} 物理像素（DPI 缩放 {dpi_scale():.2f}x）')
        class DesktopAPI:
            def pick_folder(self, start_dir: str = '') -> str:
                import webview
                d = start_dir if (start_dir and os.path.isdir(start_dir)) else ''
                try:
                    res = window.create_file_dialog(webview.FOLDER_DIALOG, directory=d)
                    return res[0] if res else ''
                except Exception:
                    return ''

        window = webview.create_window(APP_NAME, url, min_size=(980, 700),
                                       text_select=True, hidden=args.hidden, js_api=DesktopAPI(), **geo)
        state['window'] = window
        tray_enabled = False if (args.no_tray and not args.hidden) else tray.start()
        if args.hidden and not tray_enabled:
            log('托盘不可用，已改为显示窗口')
            try:
                window.show()
            except Exception:
                pass

        def on_closing():
            if state['quitting']:
                return True
            if tray_enabled:
                window.hide()          # 缩到托盘
                tray.notify('窗口已最小化到托盘，双击图标可重新打开')
                return False
            do_quit()
            return False

        def on_ready():
            """GUI 线程就绪后按屏幕比例放大到目标尺寸（建窗时会被 clamp）。"""
            try:
                time.sleep(0.3)
                if not args.hidden:
                    window.resize(*target)
                time.sleep(0.6)
                log('视口 %s，设备像素比 %s' % (
                    window.evaluate_js('[window.innerWidth, window.innerHeight].join("x")'),
                    window.evaluate_js('window.devicePixelRatio')))
            except Exception as exc:
                log(f'自适应尺寸失败（忽略）：{exc}')

        window.events.closing += on_closing
        log('原生窗口启动')
        webview.start(on_ready)        # 阻塞到窗口销毁
        if not state['quitting']:
            do_quit()
    else:
        # 3. 降级：Edge/Chrome --app 窗口
        proc = open_as_app(url)
        log(f'浏览器窗口已打开：{url}')
        if args.no_tray:
            try:
                if proc:
                    proc.wait()
                else:
                    input('按回车退出…')
            finally:
                do_quit()
        else:
            if not tray.start():
                try:
                    if proc:
                        proc.wait()
                    else:
                        input('按回车退出…')
                finally:
                    do_quit()
            else:
                log('托盘已启用，关闭浏览器窗口不会退出程序；用托盘菜单退出')
                while not state['quitting']:
                    time.sleep(0.5)


if __name__ == '__main__':
    main()
