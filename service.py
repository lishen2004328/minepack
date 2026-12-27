"""应用服务层：所有入口（Web / MCP / CLI）共用的唯一业务入口。

规矩：server.py、mcp_server.py、cli.py 里不许再出现业务逻辑，只做协议转换。
"""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

from core import build as builder
from core import llm, scan as scanner, validate
from core.db import DB
from core.job import JobManager, start_translate
from core.store import TranslationStore


def _resource_root() -> Path:
    """只读资源根：PyInstaller onefile 解包到 _MEIPASS，源码运行就是本目录。"""
    meipass = getattr(sys, '_MEIPASS', None)
    return Path(meipass) if meipass else Path(__file__).resolve().parent


def _writable_root() -> Path:
    """可写目录根：打包后是 exe 旁边，源码运行就是项目目录。"""
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    return _resource_root()


ROOT = _resource_root()
WEB = ROOT / 'web'
BASE = _writable_root()
DATA = BASE / 'data'
OUTPUT = BASE / 'output'
CONFIG_PATH = DATA / 'config.json'
DB_PATH = DATA / 'translator.db'
GLOSSARY_PATH = DATA / 'glossary.json'

DATA.mkdir(exist_ok=True)
OUTPUT.mkdir(exist_ok=True)

_DEFAULT_CONFIG = {
    'provider': 'openai',
    'base_url': 'https://api.deepseek.com/v1',
    'api_key': '',
    'model': 'deepseek-chat',
    'region': '',
    'proxy': '',
    'temperature': 0.2,
    'timeout': 120,
    'retries': 2,
    'concurrency': 3,
    'batch_chars': 3500,
    'batch_items': 20,
    'max_output_tokens': 8000,
    'extra_headers': {},
    'system_prompt': '',
    'last_pack': '',
    'include_embedded_json': True,
    'pack_name': '整合包汉化补丁',
    'pack_format': 34,
    'qa_enabled': True,
}

_lock = threading.RLock()
_db: DB | None = None
_mgr: JobManager | None = None
_glossary: validate.Glossary | None = None
_scan_cache: dict[tuple[str, bool], dict] = {}


# ---------------- 单例 ----------------
def db() -> DB:
    global _db
    with _lock:
        if _db is None:
            _db = DB(DB_PATH)
        return _db


def glossary(refresh: bool = False) -> validate.Glossary:
    global _glossary
    with _lock:
        if _glossary is None or refresh:
            _glossary = validate.Glossary.load(GLOSSARY_PATH)
        return _glossary


def manager() -> JobManager:
    global _mgr
    with _lock:
        if _mgr is None:
            _mgr = JobManager(DATA, db=db(), glossary=glossary())
        return _mgr


# ---------------- 配置 ----------------
def load_config() -> dict:
    cfg = dict(_DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
            cfg.update({k: v for k, v in saved.items() if k in cfg})
        except Exception:
            pass
    return cfg


def save_config(cfg: dict) -> dict:
    base = load_config()
    for k, v in (cfg or {}).items():
        if k in base:
            base[k] = v
    CONFIG_PATH.write_text(json.dumps(base, ensure_ascii=False, indent=2), encoding='utf-8')
    return base


def merge_config(overrides: dict | None) -> dict:
    """把前端传来的局部配置合进已保存配置；脱敏的 api_key 不覆盖真值。"""
    cfg = load_config()
    for k, v in (overrides or {}).items():
        if k not in cfg:
            continue
        if k == 'api_key' and (not v or '****' in str(v) or str(v).endswith('****')):
            continue
        cfg[k] = v
    return cfg


def public_config(cfg: dict | None = None) -> dict:
    out = dict(cfg or load_config())
    key = out.get('api_key') or ''
    out['api_key_set'] = bool(key)
    out['api_key'] = (key[:4] + '****' + key[-4:]) if len(key) > 10 else ('****' if key else '')
    return out


# ---------------- 扫描 ----------------
def get_scan(path: str, include_embedded_json: bool | None = None, refresh: bool = False,
             include_covered: bool = False) -> dict:
    """扫整合包。include_embedded_json 传 None 时跟随已保存配置（默认 True）。

    include_covered=True 只给 build 用：已被资源包/kubejs 覆盖的键也列出来，
    否则本工具自己装过的汉化包会把 mods 全标成「已覆盖」，build 出来的 zip 是空的。
    这种扫描不落库，避免把统计口径撑大。
    """
    root = Path(path).expanduser()
    if include_embedded_json is None:
        include_embedded_json = bool(load_config().get('include_embedded_json'))
    key = (str(root.resolve()).lower(), bool(include_embedded_json), bool(include_covered))
    with _lock:
        if not refresh and key in _scan_cache:
            return _scan_cache[key]
    res = scanner.scan_pack(str(root), include_embedded_json=include_embedded_json,
                            include_covered=include_covered)
    with _lock:
        _scan_cache[key] = res
    if not include_covered:
        try:
            d = db()
            d.touch_project(res['path'])
            d.upsert_items(res['path'], res['items'])
        except Exception:
            pass      # 落库失败不影响翻译，只是少了查询能力
    return res


def scan_summary(path: str, include_embedded_json: bool | None = None, refresh: bool = False) -> dict:
    res = get_scan(path, include_embedded_json, refresh)
    slim = {k: v for k, v in res.items() if k != 'items'}
    try:
        slim['cached'] = store_for(path).coverage(res['items'])
    except Exception:
        pass
    return slim


# ---------------- 仓库与任务 ----------------
def store_for(path: str) -> TranslationStore:
    return manager().store_for(path)


def translate(path: str, limit: int = 0, retranslate: bool = False,
              overrides: dict | None = None, include_embedded_json: bool | None = None,
              scopes: list[str] | str | None = None) -> dict:
    cfg = merge_config(overrides)
    if include_embedded_json is not None:
        cfg['include_embedded_json'] = bool(include_embedded_json)
    save_config(cfg)
    res = get_scan(path, bool(cfg.get('include_embedded_json')))
    all_items = res.get('items') or []
    if not all_items:
        raise ValueError('没有扫到可翻译条目，检查路径是否为整合包实例根目录')
    items = scanner.filter_items(all_items, scopes)
    if not items:
        raise ValueError('所选翻译范围内没有待翻译条目')
    job = start_translate(manager(), path, items, llm.LLMConfig.from_dict(cfg),
                          int(limit or 0), bool(retranslate))
    snap = job.snapshot()
    norm = scanner.normalize_scopes(scopes)
    snap['scopes'] = sorted(norm) if norm else ['all']
    return snap


def build_pack(path: str, out_dir: str | None = None, pack_name: str | None = None,
               pack_format: int = 34, install: bool = True, write_kubejs: bool = True) -> dict:
    cfg = load_config()
    res = get_scan(path, bool(cfg.get('include_embedded_json')), include_covered=True)
    store = store_for(path)
    trans = store.data
    if not trans:
        raise ValueError('还没有任何译文，先跑翻译')
    out = Path(out_dir) if out_dir else (OUTPUT / Path(path).name)
    name = pack_name or cfg.get('pack_name') or '整合包汉化补丁'
    report = builder.build(res, trans, out, pack_name=name,
                           pack_format=int(pack_format or cfg.get('pack_format') or 34),
                           install=install, write_kubejs=write_kubejs)
    # 覆盖率口径：分母 = 本轮 build 拿到的候选条目（已是「非官方自带汉化」的全部键）
    total = len(res.get('items') or [])
    applied = report.get('mods', {}).get('keys', 0) + report.get('quests', {}).get('keys', 0) \
        + report.get('quests', {}).get('replaced', 0)
    report['coverage_of_todo'] = round(100 * applied / total, 1) if total else 0.0
    return report


def stats(path: str | None = None) -> dict:
    d = db()
    out = d.stats(str(Path(path).resolve()) if path else None)
    out['db'] = str(d.path)
    if path:
        try:
            out['cache'] = store_for(path).coverage(get_scan(path).get('items') or [])
        except Exception:
            pass
    return out


# ---------------- 项目管理 ----------------
def _read_last_build(name: str) -> dict | None:
    rep = OUTPUT / name / 'report.json'
    if not rep.is_file():
        return None
    try:
        data = json.loads(rep.read_text(encoding='utf-8'))
        return {
            'pack_name': data.get('pack_name') or name,
            'finished': data.get('finished') or '',
            'mod_keys': (data.get('mods') or {}).get('keys', 0),
            'namespaces': (data.get('mods') or {}).get('namespaces', 0),
            'quest_keys': (data.get('quests') or {}).get('keys', 0) + (data.get('quests') or {}).get('replaced', 0),
        }
    except Exception:
        return None


def list_projects() -> list[dict]:
    d = db()
    live_jobs = [j.snapshot() for j in manager().jobs.values() if j.state == 'running']
    running_by_path = {j['path'].lower(): j for j in live_jobs if j.get('path')}
    out = []
    for p in d.list_projects():
        root = p['root']
        exists = Path(root).is_dir()
        live = running_by_path.get(root.lower())
        last_job = live or p.get('last_job')
        items = p['items']
        translated = p['translated']
        pct = round(100 * translated / items, 1) if items else 0.0
        last_state = (last_job or {}).get('state') or ''
        is_running = bool(live)
        incomplete = items > 0 and translated < items
        if is_running:
            status = 'running'
        elif last_state in ('interrupted', 'stopped', 'error'):
            status = last_state
        elif items > 0 and translated >= items:
            status = 'done'
        elif translated > 0:
            status = 'partial'
        else:
            status = 'idle'
        can_resume = exists and not is_running and (
            last_state in ('interrupted', 'stopped', 'error') or incomplete or items == 0
        )
        p.update({
            'exists': exists,
            'progress': pct,
            'remaining': max(0, items - translated),
            'is_running': is_running,
            'running_job_id': live['id'] if live else None,
            'last_job': last_job,
            'status': status,
            'can_resume': can_resume,
            'last_build': _read_last_build(p['name']),
        })
        out.append(p)
    return out


def add_project(path: str, name: str = '') -> dict:
    p = Path(path).expanduser()
    if not p.is_dir():
        raise ValueError(f'目录不存在: {path}')
    resolved = str(p.resolve())
    db().touch_project(resolved, name.strip() or p.name)
    return next((x for x in list_projects() if x['root'].lower() == resolved.lower()), {'root': resolved, 'name': name or p.name})


def relocate_project(old_root: str, new_root: str) -> dict:
    p = Path(new_root).expanduser()
    if not p.is_dir():
        raise ValueError(f'新目录不存在: {new_root}')
    resolved = str(p.resolve())
    db().relocate_project(old_root, resolved, p.name)
    with _lock:
        _scan_cache.clear()
    return next((x for x in list_projects() if x['root'].lower() == resolved.lower()), {'root': resolved, 'name': p.name})


def delete_project(root: str) -> bool:
    return db().delete_project(root) > 0


def test_llm(overrides: dict | None = None) -> dict:
    cfg = merge_config(overrides)
    c = llm.LLMConfig.from_dict(cfg)
    c.retries = 1
    try:
        if c.provider == 'bing':
            reply = llm.translate_bing(c, ['Usable'])
            got = (reply or [''])[0]
            return {'ok': bool(got.strip()), 'reply': got, 'model': 'Azure 必应翻译',
                    'provider': c.provider, 'region': c.region}
        if c.provider == 'edge':
            reply = llm.translate_edge(c, ['Usable'])
            got = (reply or [''])[0]
            return {'ok': bool(got.strip()), 'reply': got, 'model': 'Edge 客户端翻译（免密钥）',
                    'provider': c.provider, 'proxy': c.proxy or '(直连)'}
        reply = llm.chat(c, '只回复两个字：可用')
        return {'ok': True, 'reply': (reply or '').strip()[:200], 'model': c.model, 'provider': c.provider}
    except Exception as exc:
        return {'ok': False, 'error': str(exc), 'model': c.model, 'provider': c.provider}
