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

模型配置与 Web 共用 data/config.json。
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
from core.job import drain          # noqa: E402

TOOLS = [
    {
        'name': 'scan_pack',
        'description': '扫描 Minecraft 整合包实例目录，返回模组语言键覆盖率、FTB 任务书待译条目数、待翻字符量，以及本地译文缓存已覆盖多少。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'path': {'type': 'string', 'description': '整合包实例根目录，例如 D:\\我的世界\\.minecraft\\versions\\FTB Continuum 2'},
                'include_embedded_json': {'type': 'boolean', 'description': '是否包含内嵌 JSON 文本组件的任务书条目，默认 false'},
                'refresh': {'type': 'boolean', 'description': '忽略缓存重新扫描'},
            },
            'required': ['path'],
        },
    },
    {
        'name': 'translate_pack',
        'description': '启动整合包一键翻译（后台任务），返回 job_id。已译条目自动跳过，质检不过的会单独重试一轮。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'path': {'type': 'string', 'description': '整合包实例根目录'},
                'limit': {'type': 'integer', 'description': '只翻前 N 条（试水用），0 表示全部'},
                'retranslate': {'type': 'boolean', 'description': '忽略已有译文强制重翻'},
                'config': {'type': 'object', 'description': '临时覆盖模型配置：provider/base_url/api_key/model/concurrency/batch_chars 等'},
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
        'name': 'build_pack',
        'description': '用缓存译文生成汉化资源包 zip、注入 kubejs/assets、回填 FTB 任务书 zh_cn.snbt，返回覆盖率报告。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'path': {'type': 'string', 'description': '整合包实例根目录'},
                'out_dir': {'type': 'string', 'description': '输出目录，留空用 output/<实例名>'},
                'pack_name': {'type': 'string'},
                'pack_format': {'type': 'integer'},
                'install': {'type': 'boolean', 'description': '是否直接装回实例（默认 true）'},
                'write_kubejs': {'type': 'boolean'},
            },
            'required': ['path'],
        },
    },
    {
        'name': 'get_stats',
        'description': '查看数据库统计：条目数、译文数、按来源分布、平均质检分、需复核条数，以及某整合包的缓存覆盖率。',
        'inputSchema': {'type': 'object', 'properties': {'path': {'type': 'string'}}},
    },
    {
        'name': 'set_model',
        'description': '设置翻译模型通道（OpenAI 兼容 / Anthropic / mock），写入 data/config.json 并可选实测连通。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'provider': {'type': 'string', 'enum': ['openai', 'anthropic', 'mock']},
                'base_url': {'type': 'string'},
                'api_key': {'type': 'string'},
                'model': {'type': 'string'},
                'concurrency': {'type': 'integer'},
                'batch_chars': {'type': 'integer'},
                'batch_items': {'type': 'integer'},
                'test': {'type': 'boolean', 'description': '保存后立刻发一条测试请求'},
            },
            'required': ['provider'],
        },
    },
    {
        'name': 'set_glossary',
        'description': '设置术语表（英文 → 允许的中文译名列表），翻译后质检会提示未命中术语的条目。',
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
        return text_result(service.scan_summary(path, bool(args.get('include_embedded_json')),
                                                bool(args.get('refresh'))))

    if name == 'translate_pack':
        path = args.get('path', '')
        if not Path(path).is_dir():
            return text_result({'error': f'目录不存在: {path}'}, True)
        snap = service.translate(path, int(args.get('limit') or 0),
                                 bool(args.get('retranslate')), args.get('config'))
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
            write_kubejs=bool(args.get('write_kubejs', True)))
        return text_result(rep)

    if name == 'get_stats':
        return text_result(service.stats(args.get('path') or None))

    if name == 'set_model':
        patch = {k: args[k] for k in ('provider', 'base_url', 'api_key', 'model',
                                      'concurrency', 'batch_chars', 'batch_items') if args.get(k) is not None}
        cfg = service.save_config(service.merge_config(patch))
        out = service.public_config(cfg)
        if args.get('test'):
            out['test'] = service.test_llm(None)
        return text_result(out)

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
            'serverInfo': {'name': 'minepack', 'version': '1.3.0'}}}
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

