"""扫描整合包实例，产出待翻译条目清单（mods jar 语言文件 + FTB Quests 任务书 + kubejs）。"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import zipfile
from dataclasses import dataclass, asdict
from pathlib import Path

from . import adapters, qjson5, snbt

LATIN_RE = re.compile(r'[A-Za-z]')
LANG_IN_JAR = re.compile(r'^assets/([^/]+)/lang/en_us\.json$')
LANG_LEGACY_IN_JAR = re.compile(r'^assets/([^/]+)/lang/en_us\.lang$')
ZH_IN_JAR = re.compile(r'^assets/([^/]+)/lang/zh_cn\.(json|lang)$')
NESTED_JAR_RE = re.compile(r'^META-INF/(?:jarjar|jars)/.+\.jar$', re.IGNORECASE)
_MAX_NESTED_JAR_BYTES = 64 * 1024 * 1024
_MAX_NESTED_DEPTH = 3

UI_PREFIXES = frozenset({
    'gui', 'screen', 'menu', 'container', 'button', 'tooltip', 'config',
    'options', 'key', 'hud', 'jei', 'rei', 'emi', 'jade', 'waila', 'top',
    'title', 'text', 'message', 'advancement', 'advancements', 'subtitle',
    'description', 'stat', 'stats', 'narration', 'controls', 'toast',
    'skill', 'skills', 'shopkeeper', 'talent', 'talents',
})

ITEM_PREFIXES = frozenset({
    'block', 'item', 'entity', 'biome', 'fluid', 'enchantment', 'effect',
    'potion', 'itemgroup', 'item_group', 'creative_mode_tab', 'creativetab',
    'tag', 'trim_material', 'trim_pattern', 'painting', 'sound',
})

SCOPE_DEFS = (
    ('quests_title', '任务书 · 标题/章节'),
    ('quests_desc',  '任务书 · 长描述'),
    ('mods_ui',      'Mod · 界面/提示/配置'),
    ('mods_items',   'Mod · 物品/方块/实体'),
    ('mods_other',   'Mod · 书籍/命令/其他'),
    ('docs',         '手册与指南（Patchouli / GuideME）'),
)

SCOPE_ALIASES = {
    'quests': ('quests_title', 'quests_desc'),
    'mods': ('mods_ui', 'mods_items', 'mods_other'),
}
ALL_SCOPES = frozenset(k for k, _ in SCOPE_DEFS)


def item_scope(it) -> str:
    src = it['source']
    key = str(it['key'] or '')
    if src == 'quests':
        return 'quests_desc' if key.endswith('.quest_desc') else 'quests_title'
    if src in ('patchouli', 'guide'):
        return 'docs'
    prefix = key.split('.', 1)[0].lower()
    if prefix in UI_PREFIXES:
        return 'mods_ui'
    if prefix in ITEM_PREFIXES:
        return 'mods_items'
    return 'mods_other'


def normalize_scopes(scopes) -> set[str] | None:
    if not scopes:
        return None
    if isinstance(scopes, str):
        raw = [s.strip().lower() for s in scopes.split(',') if s.strip()]
    else:
        raw = [str(s).strip().lower() for s in scopes if str(s).strip()]
    if not raw or 'all' in raw:
        return None
    out: set[str] = set()
    for s in raw:
        if s in SCOPE_ALIASES:
            out.update(SCOPE_ALIASES[s])
        elif s in ALL_SCOPES:
            out.add(s)
    return out or None


def filter_items(items, scopes, namespaces=None) -> list:
    allow = normalize_scopes(scopes)
    ns_allow = None
    if namespaces:
        if isinstance(namespaces, str):
            ns_list = [x.strip().lower() for x in namespaces.split(',') if x.strip()]
        else:
            ns_list = [str(x).strip().lower() for x in namespaces if str(x).strip()]
        if ns_list:
            ns_allow = set(ns_list)
    out = []
    for it in items:
        if allow and item_scope(it) not in allow:
            continue
        if ns_allow and str(it['ns'] or '').lower() not in ns_allow:
            continue
        out.append(it)
    return out


def scope_counts(items) -> dict[str, dict]:
    out = {k: {'label': label, 'count': 0, 'chars': 0} for k, label in SCOPE_DEFS}
    for it in items:
        sc = item_scope(it)
        bucket = out[sc]
        bucket['count'] += 1
        bucket['chars'] += sum(len(t) for t in it['texts'])
    return out


@dataclass
class Item:
    id: str
    source: str          # mods | quests | kubejs
    ns: str
    key: str
    kind: str            # json | snbt
    texts: list[str]
    file: str = ''

    def to_dict(self) -> dict:
        return asdict(self)

    # 兼容字典式访问，方便下游模块统一用 it['id'] / it['texts']
    def __getitem__(self, k: str):
        return getattr(self, k)

    def get(self, k: str, default=None):
        return getattr(self, k, default)

    def __iter__(self):
        return iter(asdict(self).items())


def item_id(source: str, ns: str, key: str) -> str:
    return hashlib.sha1(f'{source}|{ns}|{key}'.encode('utf-8')).hexdigest()[:12]


def load_lang(text: str) -> dict[str, str]:
    """优先严格 JSON，失败退回宽松正则（很多模组的 zh_cn.json 带注释/BOM/尾逗号）。"""
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items() if isinstance(v, str)}
    except Exception:
        pass
    out: dict[str, str] = {}
    for m in re.finditer(r'"((?:[^"\\]|\\.)*)"\s*:\s*"((?:[^"\\]|\\.)*)"', text):
        k, v = m.group(1), m.group(2)
        try:
            k = json.loads('"' + k + '"')
            v = json.loads('"' + v + '"')
        except Exception:
            continue
        out[k] = v
    return out


def load_legacy_lang(text: str) -> dict[str, str]:
    """解析旧版 Minecraft key=value 格式的 .lang 语言文件。"""
    out: dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith('#') or s.startswith('//'):
            continue
        if '=' not in s:
            continue
        k, v = s.split('=', 1)
        k, v = k.strip(), v.strip()
        if k and v:
            out[k] = v
    return out


def _read_zip_text(zf: zipfile.ZipFile, name: str) -> str:
    return zf.read(name).decode('utf-8-sig', errors='replace')


def _merge_en(en_by_ns: dict[str, tuple[dict[str, str], str]], ns: str, en: dict[str, str], origin: str, override: bool = False) -> None:
    if not en:
        return
    if ns not in en_by_ns:
        en_by_ns[ns] = (dict(en), origin)
        return
    cur = en_by_ns[ns][0]
    if override:
        merged = dict(cur)
        merged.update(en)
        en_by_ns[ns] = (merged, en_by_ns[ns][1])
    else:
        for k, v in en.items():
            cur.setdefault(k, v)


def _scan_jar_archive(
    zf: zipfile.ZipFile,
    label: str,
    en_by_ns: dict[str, tuple[dict[str, str], str]],
    add_covered,
    jar_zh: dict[str, set[str]],
    warnings: list[str],
    depth: int = 0,
) -> None:
    """扫描单个 JAR（及递归扫描 META-INF/jarjar 与 META-INF/jars 内嵌 JAR）的语言文件。"""
    names = zf.namelist()
    for name in names:
        m = LANG_IN_JAR.match(name)
        if m:
            ns = m.group(1)
            try:
                en = load_lang(_read_zip_text(zf, name))
            except Exception as exc:
                warnings.append(f'{label}: 读取 en_us 失败（{exc}）')
                continue
            _merge_en(en_by_ns, ns, en, f'{label}!{name}')
            continue
        ml = LANG_LEGACY_IN_JAR.match(name)
        if ml:
            ns = ml.group(1)
            en_l = load_legacy_lang(_read_zip_text(zf, name))
            _merge_en(en_by_ns, ns, en_l, f'{label}!{name}')
            continue
        mz = ZH_IN_JAR.match(name)
        if mz:
            ns, ext = mz.group(1), mz.group(2)
            zh_text = _read_zip_text(zf, name)
            zh = load_lang(zh_text) if ext == 'json' else load_legacy_lang(zh_text)
            if zh:
                add_covered(ns, zh.keys())
                jar_zh.setdefault(ns, set()).update(zh.keys())

    if depth >= _MAX_NESTED_DEPTH:
        return
    for name in names:
        if not NESTED_JAR_RE.match(name):
            continue
        try:
            info = zf.getinfo(name)
            if info.file_size > _MAX_NESTED_JAR_BYTES:
                warnings.append(f'{label}!{name}: 内嵌 JAR 超过大小限制，已跳过')
                continue
            raw = zf.read(name)
            with zipfile.ZipFile(io.BytesIO(raw)) as inner:
                _scan_jar_archive(inner, f'{label}!{name}', en_by_ns, add_covered, jar_zh, warnings, depth + 1)
        except (zipfile.BadZipFile, OSError, KeyError, RuntimeError) as exc:
            warnings.append(f'{label}!{name}: 读取内嵌 JAR 失败（{exc}）')


def scan_pack(root: str, include_embedded_json: bool = False, include_covered: bool = False) -> dict:
    """扫描整合包。

    include_covered=False（默认，翻译用）：只产出「还缺译文」的条目——jar 自带 zh_cn、
    已有资源包、kubejs 已经覆盖的键都跳过。
    include_covered=True（构建用）：连已被覆盖的键也一并产出。因为本工具上一轮装进实例的
    汉化包/资源包会把所有键标成「已覆盖」，若仍只拿待译清单去 build，mods 会被扫成 0 条，
    生成的资源包只剩 pack.mcmeta。已覆盖的键不计入 keys_todo。
    """
    base = Path(root)
    if not base.exists():
        raise FileNotFoundError(f'路径不存在：{root}')
    mods_dir = base / 'mods'
    quests_lang = base / 'config' / 'ftbquests' / 'quests' / 'lang'
    quests_file = quests_lang / 'en_us.snbt'
    kubejs_lang = base / 'kubejs' / 'assets'

    warnings: list[str] = []
    items: list[Item] = []

    # ---------- 1. 已覆盖的键（jar 自带 zh_cn + 资源包 + kubejs） ----------
    covered: dict[str, set[str]] = {}
    jar_zh: dict[str, set[str]] = {}       # jar 自带的官方 zh_cn：这些键质量最高，不让机翻覆盖

    def add_covered(ns: str, keys):
        covered.setdefault(ns, set()).update(keys)

    jars = sorted(mods_dir.glob('*.jar')) if mods_dir.exists() else []
    en_by_ns: dict[str, tuple[dict[str, str], str]] = {}
    embedded_json_keys = 0

    for jar in jars:
        try:
            with zipfile.ZipFile(jar) as zf:
                _scan_jar_archive(zf, jar.name, en_by_ns, add_covered, jar_zh, warnings)
        except zipfile.BadZipFile:
            warnings.append(f'{jar.name}: 不是有效的 zip')

    # 已有资源包（含官方汉化包与之前生成的补充包）
    rp_dir = base / 'resourcepacks'
    resourcepacks: list[str] = []
    if rp_dir.exists():
        for rp in sorted(rp_dir.iterdir()):
            if rp.suffix.lower() != '.zip':
                continue
            resourcepacks.append(rp.name)
            try:
                with zipfile.ZipFile(rp) as zf:
                    for name in zf.namelist():
                        m = re.match(r'^assets/([^/]+)/lang/(zh_cn)\.json$', name)
                        if m:
                            add_covered(m.group(1), load_lang(_read_zip_text(zf, name)).keys())
                            continue
                        me = LANG_IN_JAR.match(name)
                        if me:
                            ns = me.group(1)
                            rp_en = load_lang(_read_zip_text(zf, name))
                            if rp_en:
                                if ns in en_by_ns:
                                    merged = dict(en_by_ns[ns][0])
                                    for rk, rv in rp_en.items():
                                        merged.setdefault(rk, rv)
                                    en_by_ns[ns] = (merged, en_by_ns[ns][1])
                                else:
                                    en_by_ns[ns] = (rp_en, f'{rp.name}!{name}')
            except zipfile.BadZipFile:
                warnings.append(f'{rp.name}: 不是有效的 zip')

    # kubejs 注入的语言文件：zh_cn 记为已覆盖，en_us 合并进待译池（覆盖 jar 同名键）
    if kubejs_lang.exists():
        for f in kubejs_lang.glob('*/lang/zh_cn.json'):
            add_covered(f.parent.parent.name, load_lang(f.read_text(encoding='utf-8-sig', errors='replace')).keys())
        for f in sorted(kubejs_lang.glob('*/lang/en_us.json')):
            ns = f.parent.parent.name
            try:
                kj_en = load_lang(f.read_text(encoding='utf-8-sig', errors='replace'))
            except Exception as exc:
                warnings.append(f'{f}: 读取 en_us 失败（{exc}）')
                continue
            if not kj_en:
                continue
            origin = f'kubejs/assets/{ns}/lang/en_us.json'
            if ns in en_by_ns:
                merged = dict(en_by_ns[ns][0])
                merged.update(kj_en)
                en_by_ns[ns] = (merged, en_by_ns[ns][1])
            else:
                en_by_ns[ns] = (kj_en, origin)

    # ---------- 2. mods 待译条目 ----------
    mod_keys_total = mod_keys_todo = 0
    for ns, (en, origin) in sorted(en_by_ns.items()):
        have = covered.get(ns, set())
        for key, val in en.items():
            mod_keys_total += 1
            if key in have:
                # 构建：只把「被资源包/kubejs（多半是本工具上一轮产物）覆盖」的键补回来；
                # jar 自带的官方 zh_cn 不碰，官方译文比机翻好。
                if not include_covered or key in jar_zh.get(ns, ()):
                    continue
                if LATIN_RE.search(val) and not snbt.has_cjk(val):
                    items.append(Item(item_id('mods', ns, key), 'mods', ns, key, 'json', [val], origin))
                continue
            if not LATIN_RE.search(val) or snbt.has_cjk(val):
                continue
            mod_keys_todo += 1
            items.append(Item(item_id('mods', ns, key), 'mods', ns, key, 'json', [val], origin))

    # ---------- 3. FTB Quests 任务书 ----------
    quest_entries = quest_total = quest_todo = 0
    quest_desc_total = quest_desc_todo = 0
    quest_meta = {}
    quests_dir = quests_lang / 'en_us'          # 1.21+ 的分文件格式
    if quests_file.exists():
        text = quests_file.read_text(encoding='utf-8-sig', errors='replace')
        entries = snbt.parse(text)
        quest_entries = len(entries)
        for e in entries:
            quest_total += 1
            is_desc = e.key.endswith('.quest_desc')
            if is_desc:
                quest_desc_total += 1
            if not e.pieces:
                continue
            joined = ''.join(e.texts)
            if not LATIN_RE.search(joined) or snbt.has_cjk(joined):
                continue
            if snbt.TRANSLATE_REF_RE.match(joined):
                continue
            # 内嵌 JSON 文本组件（["The ", {"text":"...","color":"gold"}]）：
            # 现在支持组件级改写，只替换 text 字段，默认纳入。
            if e.has_json_piece and not include_embedded_json:
                embedded_json_keys += 1
                continue
            quest_todo += 1
            if is_desc:
                quest_desc_todo += 1
            items.append(Item(item_id('quests', 'ftbquests', e.key), 'quests', 'ftbquests',
                              e.key, 'snbt', list(e.texts), f'config/ftbquests/quests/lang/en_us.snbt'))
        quest_meta = {
            'file': str(quests_file),
            'format': 'snbt',
            'entries': quest_entries,
            'zh_cn_exists': (quests_lang / 'zh_cn.snbt').exists(),
        }
    elif quests_dir.is_dir():
        # 新版：lang/en_us/*.json5 按章节分文件，译文写回 lang/zh_cn/ 同名文件
        entries = qjson5.collect(quests_dir)
        seen_keys = set()
        for e in entries:
            if e.key in seen_keys:
                continue
            seen_keys.add(e.key)
            quest_entries += 1
            quest_total += 1
            is_desc = e.key.endswith('.quest_desc')
            if is_desc:
                quest_desc_total += 1
            quest_todo += 1
            if is_desc:
                quest_desc_todo += 1
            items.append(Item(item_id('quests', 'ftbquests', e.key), 'quests', 'ftbquests',
                              e.key, 'json5', list(e.texts),
                              f'config/ftbquests/quests/lang/en_us/{e.rel}'))
        quest_meta = {
            'file': str(quests_dir),
            'format': 'json5',
            'entries': quest_entries,
            'zh_cn_exists': (quests_lang / 'zh_cn').is_dir(),
        }
    else:
        warnings.append('未找到 config/ftbquests/quests/lang/en_us.snbt 或 lang/en_us/ 目录（该整合包可能没有任务书）')

    # ---------- 4. 扩展适配器：Patchouli 手册 & GuideME/AE2 指南 & KubeJS 脚本 ----------
    patch_items, patch_meta = adapters.scan_patchouli(base)
    seen_ids = {it.id for it in items}
    for d in patch_items:
        if d['id'] not in seen_ids:
            items.append(Item(**d))
            seen_ids.add(d['id'])
    guide_items, guide_meta = adapters.scan_guides(base)
    for d in guide_items:
        if d['id'] not in seen_ids:
            items.append(Item(**d))
            seen_ids.add(d['id'])
    jar_doc_items, jar_doc_meta = adapters.scan_jar_docs(jars)
    for d in jar_doc_items:
        if d['id'] not in seen_ids:
            items.append(Item(**d))
            seen_ids.add(d['id'])
    kjs_items, kjs_meta = adapters.scan_kubejs_scripts(base)
    for d in kjs_items:
        if d['id'] not in seen_ids:
            items.append(Item(**d))
            seen_ids.add(d['id'])

    chars = sum(sum(len(t) for t in it.texts) for it in items)

    return {
        'path': str(base),
        'jars': len(jars),
        'namespaces': len(en_by_ns),
        'resourcepacks': resourcepacks,
        'mods': {
            'keys_total': mod_keys_total,
            'keys_todo': mod_keys_todo,
            'coverage': round(100 * (mod_keys_total - mod_keys_todo) / mod_keys_total, 1) if mod_keys_total else 0.0,
        },
        'quests': {
            **quest_meta,
            'entries_to_translate': quest_todo,
            'desc_to_translate': quest_desc_todo,
            'desc_total': quest_desc_total,
        },
        'patchouli': {**patch_meta, 'jar_files': jar_doc_meta['jar_patchouli_files']},
        'guides': {**guide_meta, 'jar_files': jar_doc_meta['jar_guide_files']},
        'kubejs_scripts': kjs_meta,
        'items': items,
        'item_count': len(items),
        'char_count': chars,
        'scopes': scope_counts(items),
        'skipped_embedded_json': embedded_json_keys,
        'warnings': warnings,
    }


def scan_single_jar(jar_path: str, include_embedded_json: bool = True) -> dict:
    """扫描单个 .jar 或包含 assets/*/lang/en_us.json 的 .zip 压缩包（免完整实例目录）。"""
    jp = Path(jar_path)
    if not jp.is_file():
        raise FileNotFoundError(f'文件不存在：{jar_path}')
    items: list[Item] = []
    warnings: list[str] = []
    en_by_ns: dict[str, tuple[dict[str, str], str]] = {}
    jar_zh: dict[str, set[str]] = {}
    covered: dict[str, set[str]] = {}

    def add_covered(ns: str, keys):
        covered.setdefault(ns, set()).update(keys)

    with zipfile.ZipFile(jp) as zf:
        _scan_jar_archive(zf, jp.name, en_by_ns, add_covered, jar_zh, warnings)
    en_ns = set(en_by_ns.keys())
    mod_total = mod_todo = 0
    for ns, (en, origin) in sorted(en_by_ns.items()):
        zh_set = covered.get(ns, set())
        for k, v in en.items():
            mod_total += 1
            if k in zh_set or not LATIN_RE.search(v) or snbt.has_cjk(v):
                continue
            mod_todo += 1
            items.append(Item(item_id('mods', ns, k), 'mods', ns, k, 'json', [v], origin))
    doc_items, doc_meta = adapters.scan_jar_docs([jp])
    seen = {it.id for it in items}
    for d in doc_items:
        if d['id'] not in seen:
            items.append(Item(**d))
            seen.add(d['id'])
    chars = sum(sum(len(t) for t in it.texts) for it in items)
    return {
        'path': str(jp),
        'single_file': True,
        'jars': 1,
        'namespaces': len(en_ns),
        'resourcepacks': [],
        'mods': {
            'keys_total': mod_total,
            'keys_todo': mod_todo,
            'coverage': round(100 * (mod_total - mod_todo) / mod_total, 1) if mod_total else 0.0,
        },
        'quests': {'entries_to_translate': 0, 'desc_to_translate': 0, 'desc_total': 0},
        'patchouli': {'books': 0, 'files': 0, 'jar_files': doc_meta['jar_patchouli_files']},
        'guides': {'guides': 0, 'files': 0, 'jar_files': doc_meta['jar_guide_files']},
        'items': items,
        'item_count': len(items),
        'char_count': chars,
        'scopes': scope_counts(items),
        'skipped_embedded_json': 0,
        'warnings': warnings,
    }
