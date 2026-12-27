#!/usr/bin/env python3
"""命令行入口：给批处理、定时任务和 CI 用。业务同样全部走 service.py。

用法：
  python cli.py scan     "D:\\...\\FTB Continuum 2"
  python cli.py translate "D:\\...\\FTB Continuum 2" --limit 20 --provider mock
  python cli.py translate "D:\\...\\FTB Continuum 2" --wait
  python cli.py build    "D:\\...\\FTB Continuum 2" --no-install
  python cli.py restore  "D:\\...\\FTB Continuum 2" --dry-run
  python cli.py stats
  python cli.py serve --port 8770
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import service                      # noqa: E402
from core.job import drain          # noqa: E402


def jprint(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def cmd_scan(args):
    jprint(service.scan_summary(args.path, args.embedded, args.refresh))


def cmd_translate(args):
    overrides = {}
    for k in ('provider', 'base_url', 'api_key', 'model', 'proxy', 'edge_ip'):
        v = getattr(args, k, None)
        if v:
            overrides[k] = v
    if args.concurrency:
        overrides['concurrency'] = args.concurrency
    if args.batch_chars:
        overrides['batch_chars'] = args.batch_chars
    if getattr(args, 'batch_items', None):
        overrides['batch_items'] = args.batch_items
    snap = service.translate(args.path, args.limit, args.retranslate, overrides, scopes=args.scope)
    print(f'任务 {snap["id"]} 已启动，共 {snap["total"]} 条 / {snap["chars_total"]} 字符')
    if not args.wait:
        print('加 --wait 可阻塞到结束')
        return
    job = service.manager().get(snap['id'])
    last = 0.0
    while job.state in ('pending', 'running'):
        drain(job, timeout=1.0)
        if time.time() - last > 5:
            last = time.time()
            print(f'  {job.done}/{job.total} ({job.snapshot()["percent"]}%) 失败 {job.failed}')
    jprint(job.snapshot())


def cmd_build(args):
    rep = service.build_pack(args.path, out_dir=args.out_dir, pack_name=args.pack_name,
                             install=not args.no_install, write_kubejs=not args.no_kubejs,
                             bilingual=args.bilingual,
                             bilingual_scopes=args.bilingual_scopes)
    jprint(rep)


def cmd_restore(args):
    rep = service.restore_pack(args.path, out_dir=args.out_dir, pack_name=args.pack_name,
                               dry_run=args.dry_run)
    jprint(rep)


def cmd_stats(args):
    jprint(service.stats(args.path))


def cmd_serve(args):
    import server
    server.main(port=args.port)


def main():
    ap = argparse.ArgumentParser(prog='minepack', description='整合包一键汉化')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('scan', help='扫描整合包')
    p.add_argument('path')
    p.add_argument('--embedded', dest='embedded', action='store_true', default=None,
                   help='包含内嵌 JSON 组件条目（默认跟随 data/config.json 的 include_embedded_json）')
    p.add_argument('--refresh', action='store_true')
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser('translate', help='一键翻译')
    p.add_argument('path')
    p.add_argument('--limit', type=int, default=0, help='只翻前 N 条，0=全部')
    p.add_argument('--scope', help='逗号分隔的翻译范围：quests,mods,quests_title,quests_desc,mods_ui,mods_items,mods_other')
    p.add_argument('--retranslate', action='store_true')
    p.add_argument('--wait', action='store_true', help='阻塞到任务结束')
    p.add_argument('--provider',
                   choices=['openai', 'anthropic', 'mock', 'bing', 'edge'],
                   help='edge=微软免密钥通道；bing=Azure 必应（需 key）')
    p.add_argument('--proxy', help='给 bing/edge 用的 HTTP 代理，如 http://127.0.0.1:7890')
    p.add_argument('--edge-ip', dest='edge_ip', help='固定 edge 通道出口 IP（域名被墙时用）')
    p.add_argument('--base-url', dest='base_url')
    p.add_argument('--api-key', dest='api_key')
    p.add_argument('--model')
    p.add_argument('--concurrency', type=int)
    p.add_argument('--batch-chars', dest='batch_chars', type=int)
    p.add_argument('--batch-items', dest='batch_items', type=int,
                   help='每次请求送多少条（edge 通道可以给到 400，大幅减少请求数）')
    p.set_defaults(func=cmd_translate)

    p = sub.add_parser('build', help='生成汉化包')
    p.add_argument('path')
    p.add_argument('--out-dir', dest='out_dir')
    p.add_argument('--pack-name', dest='pack_name')
    p.add_argument('--no-install', action='store_true', help='只生成到输出目录，不装回实例')
    p.add_argument('--no-kubejs', action='store_true')
    p.add_argument('--bilingual', choices=['off', 'auto', 'paren', 'newline', 'en_first'],
                   default=None, help='中英对照版输出模式（无需重翻，秒级切换）')
    p.add_argument('--bilingual-scopes', dest='bilingual_scopes', default=None,
                   help='逗号分隔的双语生效范围，如 mods_items,quests_title（未勾选项保持纯中文）')
    p.set_defaults(func=cmd_build)

    p = sub.add_parser('restore', help='还原整合包实例到汉化安装前状态（保留本地译文库）')
    p.add_argument('path')
    p.add_argument('--out-dir', dest='out_dir')
    p.add_argument('--pack-name', dest='pack_name')
    p.add_argument('--dry-run', dest='dry_run', action='store_true', help='仅预览将恢复和移除的文件，不实际修改')
    p.set_defaults(func=cmd_restore)

    p = sub.add_parser('stats', help='数据库统计')
    p.add_argument('path', nargs='?')
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser('serve', help='启动 Web 界面')
    p.add_argument('--port', type=int, default=8770)
    p.set_defaults(func=cmd_serve)

    args = ap.parse_args()
    args.func(args)


if __name__ == '__main__':
    main()
