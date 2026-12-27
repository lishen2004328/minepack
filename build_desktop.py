"""构建 minepack 桌面端单文件可执行程序（dist/minepack.exe）。

用法：
  python build_desktop.py
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / 'assets'
ICON_PATH = ASSETS / 'minepack.ico'


def make_icon() -> Path:
    if ICON_PATH.is_file():
        print(f'[build] using existing icon: {ICON_PATH}')
        return ICON_PATH
    from PIL import Image, ImageDraw, ImageFont

    ASSETS.mkdir(parents=True, exist_ok=True)
    size = 256
    img = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([12, 12, size - 12, size - 12], radius=56, fill=(37, 99, 235, 255))
    drawn = False
    for font_path in (
        r'C:\Windows\Fonts\msyhbd.ttc',
        r'C:\Windows\Fonts\msyh.ttc',
        r'C:\Windows\Fonts\simhei.ttf',
    ):
        if not os.path.exists(font_path):
            continue
        try:
            font = ImageFont.truetype(font_path, 152)
            box = d.textbbox((0, 0), '译', font=font)
            x = (size - (box[2] - box[0])) / 2 - box[0]
            y = (size - (box[3] - box[1])) / 2 - box[1]
            d.text((x, y), '译', font=font, fill=(255, 255, 255, 255))
            drawn = True
            break
        except Exception:
            continue
    if not drawn:
        for i, y in enumerate((80, 124, 168)):
            d.rectangle([64, y, 192 - i * 32, y + 18], fill=(255, 255, 255, 255))

    img.save(ICON_PATH, format='ICO', sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
    print(f'[build] icon saved: {ICON_PATH}')
    return ICON_PATH


def build() -> int:
    icon = make_icon()
    cmd = [
        sys.executable, '-m', 'PyInstaller',
        '--noconfirm',
        '--clean',
        '--onefile',
        '--noconsole',
        '--name', 'minepack',
        '--icon', str(icon),
        '--add-data', f'{ROOT / "web"};web',
        '--collect-all', 'webview',
        '--hidden-import', 'pystray._win32',
        '--hidden-import', 'PIL.Image',
        '--hidden-import', 'PIL.ImageDraw',
        '--hidden-import', 'PIL.ImageFont',
        str(ROOT / 'desktop.py'),
    ]
    print('[build] running:', ' '.join(cmd))
    return subprocess.call(cmd, cwd=str(ROOT))


if __name__ == '__main__':
    raise SystemExit(build())
