#!/usr/bin/env python3
"""MCP Server（stdio，换行分隔 JSON-RPC 2.0）：只做协议转换，业务全在 service.py。

挂到 Claude Desktop / Cursor / 任意 MCP host：
{
  "mcpServers": {
    "minepack": {
      "command": "python",
      "args": ["<路径>/minepack/mcp_server.py"]
    }
  }
}

模型配置与 Web 共用 data/config.json，项目/译文/任务共用 data/translator.db。
"""
from __future__ import annotations

import json
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import service                      # noqa: E402
from core import __version__ as APP_VERSION  # noqa: E402
from core.job import drain          # noqa: E402

TOOLS = [
    {
        'name': 'scan_pack',
        'description': '扫描 Minecraft 整合包实例目录，返回模组语言键覆盖率、FTB 任务书待译条目数、按范围拆分统计、待翻字符量，以及本地译文缓存覆盖率。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'path': {'type': 'string', 'description': '整合包实例根目录'},
                'include_embedded_json': {'type': 'boolean', 'description': '是否包含内嵌 JSON 文本组件的任务书条目（不传则跟随 data/config.json，默认 true）'},
                'refresh': {'type': 'boolean', 'description': '忽略缓存重新扫描'},
            },
            'required': ['path'],
        },
    },
    {
        'name': 'translate_pack',
        'description': '启动整合包翻译（后台任务），返回 job_id。支持按 scope 拆分翻译范围；已译条目自动跳过，支持中断续传。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'path': {'type': 'string', 'description': '整合包实例根目录'},
                'limit': {'type': 'integer', 'description': '只翻前 N 条（试水用），0 表示全部'},
                'retranslate': {'type': 'boolean', 'description': '忽略已有译文强制重翻'},
                'include_embedded_json': {'type': 'boolean', 'description': '是否包含内嵌 JSON 文本组件的任务书条目'},
                'scopes': {
                    'description': '可选翻译范围（数组或逗号分隔字符串）：quests, mods, quests_title, quests_desc, mods_ui, mods_items, mods_other, docs',
                    'oneOf': [
                        {'type': 'array', 'items': {'type': 'string'}},
                        {'type': 'string'},
                    ],
                },
                'upgrade_from': {'type': 'string', 'description': '可选：只重翻指定旧通道（如 edge）译出的条目，用于 LLM 精翻升级'},
                'config': {'type': 'object', 'description': '临时覆盖模型配置：provider/base_url/api_key/model/region/proxy/concurrency/batch_chars/batch_items 等'},
            },
            'required': ['path'],
        },
    },
    {
        'name': 'job_status',
        'description': '查询任务进度；不传 job_id 返回最近 50 个任务。',
        'inputSchema': {'type': 'object', 'properties': {'job_id': {'type': 'string'}}},
    },
    {
        'name': 'wait_job',
        'description': '阻塞等待任务结束并返回最终结果与质检失败清单，适合 Agent 里同步调用。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'job_id': {'type': 'string'},
                'timeout_sec': {'type': 'integer', 'description': '最长等待秒数，默认 3600'},
            },
            'required': ['job_id'],
        },
    },
    {
        'name': 'stop_job',
        'description': '停止指定运行中的翻译任务（立即取消未启动批次，已完成进度已落库可续传）。',
        'inputSchema': {
            'type': 'object',
            'properties': {'job_id': {'type': 'string'}},
            'required': ['job_id'],
        },
    },
    {
        'name': 'build_pack',
        'description': '用缓存译文生成汉化资源包 zip、注入 kubejs/assets、回填 FTB 任务书（snbt 或 1.21+ json5），返回覆盖率报告。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'path': {'type': 'string', 'description': '整合包实例根目录'},
                'out_dir': {'type': 'string', 'description': '输出目录，留空用 output/<实例名>'},
                'pack_name': {'type': 'string'},
                'pack_format': {'type': 'integer'},
                'install': {'type': 'boolean', 'description': '是否直接装回实例（默认 true）'},
                'write_kubejs': {'type': 'boolean'},
                'bilingual': {'type': 'string', 'enum': ['off', 'auto', 'paren', 'newline', 'en_first'],
                              'description': '中英对照版模式（off=纯译文，auto=智能对照，paren=括号，newline=换行，en_first=英中）'},
                'bilingual_scopes': {'type': 'array', 'items': {'type': 'string'},
                                     'description': '双语生效范围列表（如 ["mods_items","quests_title"]）；留空表示全部生效，未列入的范围保持纯中文'},
            },
            'required': ['path'],
        },
    },
    {
        'name': 'restore_pack',
        'description': '将整合包实例还原为 minepack 安装前的状态（优先使用 install_manifest.json 精准快照还原，旧版自动回退 .bak 兼容还原；绝不删除本地 SQLite 译文库）。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'path': {'type': 'string', 'description': '整合包实例根目录'},
                'out_dir': {'type': 'string', 'description': '构建输出目录，留空用 output/<实例名>'},
                'pack_name': {'type': 'string'},
                'dry_run': {'type': 'boolean', 'description': '仅预览将恢复/删除的文件，不实际执行'},
            },
            'required': ['path'],
        },
    },
    {
        'name': 'list_projects',
        'description': '列出已登记的整合包项目及其汉化进度、中断状态、历史任务数与上次构建信息。',
        'inputSchema': {'type': 'object', 'properties': {}},
    },
    {
        'name': 'add_project',
        'description': '登记一个新的整合包实例目录到项目管理列表。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'path': {'type': 'string', 'description': '整合包实例根目录'},
                'name': {'type': 'string', 'description': '可选项目显示名'},
            },
            'required': ['path'],
        },
    },
    {
        'name': 'relocate_project',
        'description': '将已记录的项目重绑到新的本机目录，保留条目、译文和历史任务关联。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'old_root': {'type': 'string', 'description': '原项目路径'},
                'new_root': {'type': 'string', 'description': '新的本机目录路径'},
            },
            'required': ['old_root', 'new_root'],
        },
    },
    {
        'name': 'delete_project',
        'description': '从项目管理列表中移除一条记录（不会删除整合包文件或可复用的译文缓存）。',
        'inputSchema': {
            'type': 'object',
            'properties': {'root': {'type': 'string', 'description': '项目根路径'}},
            'required': ['root'],
        },
    },
    {
        'name': 'get_stats',
        'description': '查看数据库统计：条目数、译文数、按来源分布、平均质检分、需复核条数，以及某整合包的缓存覆盖率。',
        'inputSchema': {'type': 'object', 'properties': {'path': {'type': 'string'}}},
    },
    {
        'name': 'set_model',
        'description': '设置翻译模型通道（openai / anthropic / bing / edge / mock），写入 data/config.json 并可选实测连通。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'provider': {'type': 'string', 'enum': ['openai', 'anthropic', 'bing', 'edge', 'mock']},
                'base_url': {'type': 'string'},
                'api_key': {'type': 'string'},
                'model': {'type': 'string'},
                'region': {'type': 'string', 'description': 'Azure 必应翻译区域，如 eastasia / global'},
                'proxy': {'type': 'string', 'description': 'HTTP 代理，如 http://127.0.0.1:7890'},
                'concurrency': {'type': 'integer'},
                'batch_chars': {'type': 'integer'},
                'batch_items': {'type': 'integer'},
                'test': {'type': 'boolean', 'description': '保存后立刻发一条测试请求'},
            },
            'required': ['provider'],
        },
    },
    {
        'name': 'get_glossary',
        'description': '读取当前术语表（英文 → 中文译名列表）。',
        'inputSchema': {'type': 'object', 'properties': {}},
    },
    {
        'name': 'set_glossary',
        'description': '设置术语表（英文 → 允许的中文译名列表），LLM 质检会提示未命中术语的条目，必应/Edge 通道落库前自动整词替换。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'glossary': {'type': 'object', 'description': '{"Mekanism": ["通用机械"], "Fluix": ["福鲁伊克斯"]}'},
            },
            'required': ['glossary'],
        },
    },
]


def text_result(obj, is_error: bool = False) -> dict:
    txt = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, indent=2)
    return {'content': [{'type': 'text', 'text': txt}], 'isError': is_error}


def call_tool(name: str, args: dict) -> dict:
    if name == 'scan_pack':
        path = args.get('path', '')
        if not Path(path).is_dir():
            return text_result({'error': f'目录不存在: {path}'}, True)
        inc = args.get('include_embedded_json')
        return text_result(service.scan_summary(path, inc if inc is None else bool(inc),
                                                bool(args.get('refresh'))))

    if name == 'translate_pack':
        path = args.get('path', '')
        if not Path(path).is_dir():
            return text_result({'error': f'目录不存在: {path}'}, True)
        inc = args.get('include_embedded_json')
        snap = service.translate(
            path,
            int(args.get('limit') or 0),
            bool(args.get('retranslate')),
            args.get('config'),
            inc if inc is None else bool(inc),
            args.get('scopes'),
            str(args.get('upgrade_from') or ''),
        )
        return text_result(snap)

    if name == 'job_status':
        jid = args.get('job_id')
        if not jid:
            return text_result({'jobs': service.manager().list()})
        job = service.manager().get(jid)
        return text_result(job.snapshot() if job else {'error': '任务不存在'})

    if name == 'wait_job':
        job = service.manager().get(args.get('job_id', ''))
        if not job:
            return text_result({'error': '任务不存在'}, True)
        deadline = time.time() + int(args.get('timeout_sec') or 3600)
        while job.state in ('pending', 'running') and time.time() < deadline:
            drain(job, timeout=1.0)
        snap = job.snapshot()
        snap['still_running'] = job.state in ('pending', 'running')
        return text_result(snap)

    if name == 'stop_job':
        jid = args.get('job_id', '')
        job = service.manager().get(jid)
        if not job:
            return text_result({'error': '任务不存在'}, True)
        job.cancel.set()
        return text_result({'ok': True, 'job_id': jid, 'message': '已请求停止，进度已保存'})

    if name == 'build_pack':
        path = args.get('path', '')
        if not Path(path).is_dir():
            return text_result({'error': f'目录不存在: {path}'}, True)
        rep = service.build_pack(
            path,
            out_dir=args.get('out_dir') or None,
            pack_name=args.get('pack_name') or None,
            pack_format=int(args.get('pack_format') or service.load_config().get('pack_format') or 34),
            install=bool(args.get('install', True)),
            write_kubejs=bool(args.get('write_kubejs', True)),
            bilingual=args.get('bilingual'),
            bilingual_scopes=args.get('bilingual_scopes'))
        return text_result(rep)

    if name == 'restore_pack':
        path = args.get('path', '')
        if not Path(path).is_dir():
            return text_result({'error': f'目录不存在: {path}'}, True)
        rep = service.restore_pack(
            path,
            out_dir=args.get('out_dir') or None,
            pack_name=args.get('pack_name') or None,
            dry_run=bool(args.get('dry_run', False)))
        return text_result(rep)

    if name == 'list_projects':
        return text_result({'projects': service.list_projects()})

    if name == 'add_project':
        return text_result({'ok': True, 'project': service.add_project(args.get('path', ''), args.get('name', ''))})

    if name == 'relocate_project':
        return text_result({'ok': True, 'project': service.relocate_project(args.get('old_root', ''), args.get('new_root', ''))})

    if name == 'delete_project':
        return text_result({'ok': True, 'removed': service.delete_project(args.get('root', ''))})

    if name == 'get_stats':
        return text_result(service.stats(args.get('path') or None))

    if name == 'set_model':
        patch = {k: args[k] for k in ('provider', 'base_url', 'api_key', 'model',
                                      'region', 'proxy',
                                      'concurrency', 'batch_chars', 'batch_items') if args.get(k) is not None}
        cfg = service.save_config(service.merge_config(patch))
        out = service.public_config(cfg)
        if args.get('test'):
            out['test'] = service.test_llm(None)
        return text_result(out)

    if name == 'get_glossary':
        return text_result({'glossary': service.glossary().map})

    if name == 'set_glossary':
        service.GLOSSARY_PATH.write_text(
            json.dumps(args.get('glossary') or {}, ensure_ascii=False, indent=2), encoding='utf-8')
        return text_result({'ok': True, 'count': len(service.glossary(refresh=True).map)})

    return text_result({'error': f'未知工具: {name}'}, True)


def handle(msg: dict):
    method, mid = msg.get('method'), msg.get('id')
    if method == 'initialize':
        return {'jsonrpc': '2.0', 'id': mid, 'result': {
            'protocolVersion': msg.get('params', {}).get('protocolVersion', '2024-11-05'),
            'capabilities': {'tools': {'listChanged': False}},
            'serverInfo': {'name': 'minepack', 'version': APP_VERSION}}}
    if method in ('notifications/initialized', 'initialized'):
        return None
    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': mid, 'result': {}}
    if method == 'tools/list':
        return {'jsonrpc': '2.0', 'id': mid, 'result': {'tools': TOOLS}}
    if method == 'tools/call':
        p = msg.get('params') or {}
        try:
            return {'jsonrpc': '2.0', 'id': mid,
                    'result': call_tool(p.get('name', ''), p.get('arguments') or {})}
        except Exception as exc:
            return {'jsonrpc': '2.0', 'id': mid,
                    'result': text_result({'error': str(exc), 'trace': traceback.format_exc(limit=3)}, True)}
    if mid is None:
        return None
    return {'jsonrpc': '2.0', 'id': mid, 'error': {'code': -32601, 'message': f'未知方法 {method}'}}


def main():
    if hasattr(sys.stdin, 'reconfigure'):
        sys.stdin.reconfigure(encoding='utf-8')
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        try:
            resp = handle(msg)
        except Exception as exc:
            resp = {'jsonrpc': '2.0', 'id': msg.get('id'), 'error': {'code': -32603, 'message': str(exc)}}
        if resp is not None:
            out.write(json.dumps(resp, ensure_ascii=False) + '\n')
            out.flush()


if __name__ == '__main__':
    main()
