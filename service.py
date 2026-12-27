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
    'prompt_preset': 'default',
    'target_lang': 'zh_cn',
    'last_pack': '',
    'include_embedded_json': True,
    'pack_name': '整合包汉化补丁',
    'pack_format': 34,
    'enable_options': False,
    'bilingual': 'off',
    'bilingual_scopes': [],
    'qa_enabled': True,
    'scope_providers': {},
}

_lock = threading.RLock()
_db: DB | None = None
_mgr: JobManager | None = None
_glossary: validate.Glossary | None = None
_scan_cache: dict[tuple[str, bool, bool], dict] = {}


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
    """扫整合包目录，或单个 .jar / .zip 压缩包。"""
    root = Path(path).expanduser()
    if include_embedded_json is None:
        include_embedded_json = bool(load_config().get('include_embedded_json'))
    key = (str(root.resolve()).lower(), bool(include_embedded_json), bool(include_covered))
    with _lock:
        if not refresh and key in _scan_cache:
            return _scan_cache[key]
    if root.is_file() and root.suffix.lower() in ('.jar', '.zip'):
        res = scanner.scan_single_jar(str(root), include_embedded_json=include_embedded_json)
    else:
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
            pass
    return res


def estimate_cost(chars: int, cfg: dict | None = None) -> dict:
    """根据待翻字符数和当前通道粗略估算 token 费用与耗时（供参考）。"""
    c = cfg or load_config()
    p = (c.get('provider') or 'openai').lower()
    m = (c.get('model') or '').lower()
    chars = max(0, int(chars or 0))
    # 约 1 token ≈ 3.5~4 英文字符，输出约为输入的 0.8~1.0 倍
    in_tok = chars / 3.8
    out_tok = chars / 4.0
    if p in ('edge', 'mock'):
        cost_rmb = 0.0
        cps = 900 if p == 'edge' else 50000
        note = '免费通道'
    elif p == 'bing':
        free = 2_000_000
        paid = max(0, chars - free)
        cost_rmb = round((paid / 1_000_000) * 72.0, 2)
        cps = 1200
        note = 'F0 每月前 200 万字符免费'
    else:
        # 粗略单价（人民币 / 百万 tokens：[输入, 输出]）
        if 'deepseek' in m:
            in_p, out_p = 2.0, 8.0
        elif 'qwen' in m:
            in_p, out_p = 2.0, 6.0
        elif 'moonshot' in m or 'kimi' in m:
            in_p, out_p = 12.0, 12.0
        elif 'claude' in m:
            in_p, out_p = 22.0, 110.0
        elif 'gpt-4o-mini' in m:
            in_p, out_p = 1.1, 4.4
        elif '127.0.0.1' in (c.get('base_url') or '') or 'localhost' in (c.get('base_url') or ''):
            in_p, out_p = 0.0, 0.0
        else:
            in_p, out_p = 3.0, 9.0
        cost_rmb = round((in_tok / 1_000_000) * in_p + (out_tok / 1_000_000) * out_p, 2)
        cps = max(80, 180 * max(1, int(c.get('concurrency') or 3)))
        note = '本地模型' if in_p == 0 else '按模型常见刊例价估算'
    est_sec = round(chars / max(1, cps)) if chars else 0
    return {
        'chars': chars,
        'provider': p,
        'model': c.get('model') or '',
        'cost_rmb': cost_rmb,
        'est_seconds': est_sec,
        'note': note,
    }


def scan_summary(path: str, include_embedded_json: bool | None = None, refresh: bool = False) -> dict:
    res = get_scan(path, include_embedded_json, refresh)
    slim = {k: v for k, v in res.items() if k != 'items'}
    try:
        cov = store_for(path).coverage(res['items'])
        slim['cached'] = cov
        remain_chars = int(round((res.get('char_count') or 0) * (1 - (cov.get('percent') or 0) / 100.0)))
    except Exception:
        remain_chars = res.get('char_count') or 0
    slim['estimate'] = estimate_cost(remain_chars)
    return slim


# ---------------- 仓库与任务 ----------------
def store_for(path: str) -> TranslationStore:
    return manager().store_for(path)


def translate(path: str, limit: int = 0, retranslate: bool = False,
              overrides: dict | None = None, include_embedded_json: bool | None = None,
              scopes: list[str] | str | None = None, upgrade_from: str = '',
              namespaces: list[str] | str | None = None) -> dict:
    cfg = merge_config(overrides)
    if include_embedded_json is not None:
        cfg['include_embedded_json'] = bool(include_embedded_json)
    save_config(cfg)
    # 若未显式覆盖 provider 且只选了单一范围，自动应用 scope_providers 路由偏好
    norm = scanner.normalize_scopes(scopes)
    if norm and len(norm) == 1 and not (overrides and overrides.get('provider')):
        sp = cfg.get('scope_providers') or {}
        mapped = sp.get(next(iter(norm)))
        if mapped:
            cfg['provider'] = mapped
    res = get_scan(path, bool(cfg.get('include_embedded_json')))
    all_items = res.get('items') or []
    if not all_items:
        raise ValueError('没有扫到可翻译条目，检查路径是否为整合包实例根目录')
    items = scanner.filter_items(all_items, scopes, namespaces=namespaces)
    if not items:
        raise ValueError('所选翻译范围或命名空间内没有待翻译条目')
    ns_list = [x.strip() for x in (namespaces.split(',') if isinstance(namespaces, str) else (namespaces or [])) if str(x).strip()]
    meta = {
        'scopes': sorted(norm) if norm else ['all'],
        'namespaces': ns_list,
        'provider': cfg.get('provider'),
        'model': cfg.get('model'),
        'upgrade_from': str(upgrade_from or ''),
        'retranslate': bool(retranslate),
        'limit': int(limit or 0),
    }
    job = start_translate(manager(), path, items, llm.LLMConfig.from_dict(cfg),
                          int(limit or 0), bool(retranslate), str(upgrade_from or ''), meta=meta)
    snap = job.snapshot()
    snap['scopes'] = sorted(norm) if norm else ['all']
    snap['provider'] = cfg.get('provider')
    return snap


# ---------------- 译文复核、搜索、单条/批量重翻、确认保留、导入导出 ----------------
def review_translations(project_root: str | None = None, only_flagged: bool = False,
                        flag: str | None = None, origin: str | None = None,
                        provider: str | None = None, q: str | None = None,
                        source: str | None = None, bucket: str | None = None,
                        chapter: str | None = None,
                        limit: int = 50, offset: int = 0) -> dict:
    d = db()
    total, rows = d.query_translations(
        project_root=project_root or None,
        only_flagged=bool(only_flagged),
        flag=(flag or '').strip() or None,
        origin=(origin or '').strip() or None,
        provider=(provider or '').strip() or None,
        q=(q or '').strip() or None,
        source=(source or '').strip() or None,
        bucket=(bucket or '').strip() or None,
        chapter=(chapter or '').strip() or None,
        limit=int(limit or 50),
        offset=int(offset or 0),
    )
    hmap = d.history_count_map([r['id'] for r in rows])
    for r in rows:
        r['history_count'] = hmap.get(r['id'], 0)
    return {
        'total': total,
        'items': rows,
        'counts': d.review_counts(project_root or None),
        'chapters': d.list_quest_chapters(project_root or None),
        'limit': int(limit or 50),
        'offset': int(offset or 0),
    }


def update_translation(item_id: str, dst_texts: list[str], clear_flags: bool = False) -> dict:
    d = db()
    it = d.get_item_for_retranslate(item_id)
    if not it:
        raise ValueError(f'条目不存在: {item_id}')
    if not isinstance(dst_texts, list) or not dst_texts:
        raise ValueError('译文不能为空')
    d.record_history(item_id)
    clean = [str(x) for x in dst_texts]
    qa = validate.check_item(list(it['texts']), clean)
    warns = [] if clear_flags else list(qa.warns)
    qa_out = {'score': 100.0, 'fails': [], 'warns': warns}
    store = store_for('')
    store.put(item_id, clean, src_texts=list(it['texts']),
              provider='manual', model='', qa=qa_out, origin='manual')
    return {
        'ok': True, 'id': item_id, 'qa_score': 100.0, 'qa_flags': warns,
        'origin': 'manual', 'provider': 'manual', 'dst_texts': clean, 'history_count': 1,
    }


def undo_translation(item_id: str) -> dict:
    rec = db().pop_history(item_id)
    if not rec:
        raise ValueError('没有可撤销的历史记录')
    return {'ok': True, **rec}


def confirm_translations(item_ids: list[str]) -> dict:
    d = db()
    for iid in (item_ids or []):
        if str(iid).strip():
            d.record_history(str(iid).strip())
    cnt = d.confirm_translations(item_ids)
    return {'ok': True, 'confirmed': cnt}


def retranslate_one(item_id: str, overrides: dict | None = None) -> dict:
    d = db()
    it = d.get_item_for_retranslate(item_id)
    if not it:
        raise ValueError(f'条目不存在: {item_id}')
    cfg = llm.LLMConfig.from_dict(merge_config(overrides))
    errs: list[str] = []
    mapping = llm.translate_batch(cfg, [it], lambda iid, msg: errs.append(msg))
    texts = mapping.get(item_id)
    if not texts:
        raise ValueError(errs[0] if errs else '模型未返回译文')
    if getattr(cfg, 'provider', '') in ('bing', 'edge'):
        texts = [glossary().apply(t) for t in texts]
    d.record_history(item_id)
    qa = validate.check_item(list(it['texts']), texts)
    store_for('').put(item_id, texts, src_texts=list(it['texts']),
                      provider=cfg.provider, model=cfg.model, qa=qa.as_dict(), origin='llm')
    return {
        'ok': True, 'id': item_id, 'dst_texts': texts, 'provider': cfg.provider,
        'model': cfg.model, 'origin': 'llm', 'qa_score': qa.score,
        'qa_flags': list(qa.fails) + list(qa.warns), 'qa': qa.as_dict(), 'history_count': 1,
    }


def retranslate_batch(item_ids: list[str], overrides: dict | None = None) -> dict:
    clean = [str(i).strip() for i in (item_ids or []) if str(i).strip()]
    if not clean:
        return {'ok': True, 'results': [], 'errors': []}
    d = db()
    items = [it for iid in clean if (it := d.get_item_for_retranslate(iid))]
    if not items:
        return {'ok': True, 'results': [], 'errors': ['未找到对应条目']}
    cfg = llm.LLMConfig.from_dict(merge_config(overrides))
    errs: list[str] = []
    mapping = llm.translate_batch(cfg, items, lambda iid, msg: errs.append(f'{iid}: {msg}'))
    store = store_for('')
    results = []
    for it in items:
        texts = mapping.get(it['id'])
        if not texts:
            errs.append(f"{it['id']}: 未返回译文")
            continue
        if getattr(cfg, 'provider', '') in ('bing', 'edge'):
            texts = [glossary().apply(t) for t in texts]
        d.record_history(it['id'])
        qa = validate.check_item(list(it['texts']), texts)
        store.put(it['id'], texts, src_texts=list(it['texts']),
                  provider=cfg.provider, model=cfg.model, qa=qa.as_dict(), origin='llm')
        results.append({
            'id': it['id'], 'dst_texts': texts, 'provider': cfg.provider,
            'origin': 'llm', 'qa_score': qa.score, 'qa_flags': list(qa.fails) + list(qa.warns), 'history_count': 1,
        })
    return {'ok': True, 'results': results, 'errors': errs[:20]}


def import_community_zip(zip_path: Path, project_root: str = '') -> dict:
    """导入 CFPA / 社区汉化资源包 .zip 中 assets/*/lang/zh_cn.json 到本地译文库。"""
    import re as _re
    import zipfile as _zf
    if not zip_path.is_file():
        raise ValueError(f'文件不存在：{zip_path}')
    pat = _re.compile(r'^assets/([^/]+)/lang/zh_cn\.json$')
    cjk = _re.compile(r'[\u4e00-\u9fff]')
    store = store_for(project_root)
    imported = 0
    namespaces = 0
    with _zf.ZipFile(zip_path) as zf:
        for name in zf.namelist():
            m = pat.match(name)
            if not m:
                continue
            ns = m.group(1)
            try:
                data = scanner.load_lang(zf.read(name).decode('utf-8-sig', errors='replace'))
            except Exception:
                continue
            if not data:
                continue
            namespaces += 1
            for k, v in data.items():
                val = str(v or '').strip()
                if not val or not cjk.search(val):
                    continue
                iid = scanner.item_id('mods', ns, k)
                store.put(iid, [val], src_texts=None,
                          provider='community', model=zip_path.name,
                          qa={'score': 100.0, 'fails': [], 'warns': []}, origin='community')
                imported += 1
    return {'ok': True, 'namespaces': namespaces, 'imported': imported, 'file': zip_path.name}


def check_update() -> dict:
    """检查 GitHub Release 最新版本（自动复用已配置代理，失败静默返回）。"""
    import urllib.request
    from core import __version__ as current
    url = 'https://api.github.com/repos/lishen2004328/minepack/releases/latest'
    proxy = (load_config().get('proxy') or '').strip()
    handlers = ([urllib.request.ProxyHandler({'http': proxy, 'https': proxy})] if proxy else [])
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers={'User-Agent': 'minepack/' + current, 'Accept': 'application/vnd.github+json'})
    try:
        with opener.open(req, timeout=6) as resp:
            data = json.loads(resp.read().decode('utf-8', errors='replace'))
        latest = str(data.get('tag_name') or '').lstrip('vV')
        def _ver(v):
            return tuple(int(x) for x in v.split('.') if x.isdigit())
        has_new = bool(latest and _ver(latest) > _ver(current))
        return {
            'ok': True,
            'current': current,
            'latest': latest or current,
            'has_update': has_new,
            'url': data.get('html_url') or 'https://github.com/lishen2004328/minepack/releases',
        }
    except Exception as exc:
        return {'ok': False, 'current': current, 'error': str(exc)}


def export_translations(project_root: str | None = None) -> list[dict]:
    return db().export_translations(project_root=project_root or None)


def import_translations(records: list[dict], project_root: str = '') -> dict:
    if not isinstance(records, list):
        raise ValueError('导入数据必须是数组')
    store = store_for(project_root)
    imported = 0
    for rec in records:
        if not isinstance(rec, dict):
            continue
        iid = str(rec.get('id') or '').strip()
        dst = rec.get('dst_texts') or rec.get('texts')
        if not iid or not isinstance(dst, list) or not dst:
            continue
        src = rec.get('src_texts') if isinstance(rec.get('src_texts'), list) else None
        store.put(iid, [str(x) for x in dst], src_texts=src,
                  provider=str(rec.get('provider') or 'imported'),
                  model=str(rec.get('model') or ''),
                  qa={'score': rec.get('qa_score', 100.0), 'fails': [], 'warns': rec.get('qa_flags') or []},
                  origin='imported')
        imported += 1
    return {'ok': True, 'imported': imported}


def build_pack(path: str, out_dir: str | None = None, pack_name: str | None = None,
               pack_format: int = 34, install: bool = True, write_kubejs: bool = True,
               target_lang: str | None = None, enable_options: bool | None = None,
               bilingual: str | bool | None = None,
               bilingual_scopes: list[str] | str | None = None) -> dict:
    cfg = load_config()
    res = get_scan(path, bool(cfg.get('include_embedded_json')), include_covered=True)
    store = store_for(path)
    trans = store.data
    if not trans:
        raise ValueError('还没有任何译文，先跑翻译')
    out = Path(out_dir) if out_dir else (OUTPUT / Path(path).stem)
    name = pack_name or cfg.get('pack_name') or '整合包汉化补丁'
    bi = bilingual if bilingual is not None else cfg.get('bilingual', 'off')
    bi_sc = bilingual_scopes if bilingual_scopes is not None else cfg.get('bilingual_scopes', [])
    report = builder.build(res, trans, out, pack_name=name,
                           pack_format=int(pack_format or cfg.get('pack_format') or 34),
                           install=install, write_kubejs=write_kubejs,
                           target_lang=target_lang or cfg.get('target_lang') or 'zh_cn',
                           enable_options=bool(enable_options if enable_options is not None else cfg.get('enable_options')),
                           bilingual=bi,
                           bilingual_scopes=bi_sc)
    # 覆盖率口径：分母 = 本轮 build 拿到的候选条目（已是「非官方自带汉化」的全部键）
    total = len(res.get('items') or [])
    applied = report.get('mods', {}).get('keys', 0) + report.get('quests', {}).get('keys', 0) \
        + report.get('quests', {}).get('replaced', 0)
    report['coverage_of_todo'] = round(100 * applied / total, 1) if total else 0.0
    return report


def restore_pack(path: str, out_dir: str | None = None, pack_name: str | None = None,
                 dry_run: bool = False) -> dict:
    cfg = load_config()
    root = Path(path).expanduser()
    out = Path(out_dir) if out_dir else (OUTPUT / root.stem)
    name = pack_name or cfg.get('pack_name') or '整合包汉化补丁'
    res = builder.restore(root, out, pack_name=name, dry_run=bool(dry_run))
    if not dry_run:
        with _lock:
            _scan_cache.clear()
    return res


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
            'has_manifest': (OUTPUT / Path(root).stem / builder.MANIFEST_NAME).is_file() or (OUTPUT / p['name'] / builder.MANIFEST_NAME).is_file(),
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
