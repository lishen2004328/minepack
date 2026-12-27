"""扩展格式适配器：Patchouli 手册（en_us JSON）与 AE2 / GuideME Markdown 指南。

全部纯标准库实现，扫描阶段自动探测；构建阶段镜像输出 zh_cn 目录。
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

LATIN_RE = re.compile(r'[A-Za-z]')
CJK_RE = re.compile(r'[\u4e00-\u9fff]')

PATCHOULI_TEXT_KEYS = frozenset({'name', 'text', 'title', 'subtitle', 'landing_text', 'advancement_text', 'description'})


def _item_id(source: str, ns: str, key: str) -> str:
    return hashlib.sha1(f'{source}|{ns}|{key}'.encode('utf-8')).hexdigest()[:12]


def _translatable(s: str) -> bool:
    s = (s or '').strip()
    if not s:
        return False
    if not LATIN_RE.search(s) or CJK_RE.search(s):
        return False
    if s.startswith(('http://', 'https://', 'item:', 'minecraft:')) and ' ' not in s:
        return False
    return True


# ---------------- Patchouli ----------------
def _walk_patchouli(obj: Any, prefix: str, out: list[tuple[str, str]]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            sub = f'{prefix}.{k}' if prefix else k
            if isinstance(v, str) and k in PATCHOULI_TEXT_KEYS and _translatable(v):
                out.append((sub, v))
            elif isinstance(v, (dict, list)):
                _walk_patchouli(v, sub, out)
    elif isinstance(obj, list):
        for idx, elem in enumerate(obj):
            _walk_patchouli(elem, f'{prefix}[{idx}]', out)


def _apply_patchouli(obj: Any, prefix: str, trs: dict[str, str]) -> int:
    changed = 0
    if isinstance(obj, dict):
        for k, v in obj.items():
            sub = f'{prefix}.{k}' if prefix else k
            if isinstance(v, str) and sub in trs:
                obj[k] = trs[sub]
                changed += 1
            elif isinstance(v, (dict, list)):
                changed += _apply_patchouli(v, sub, trs)
    elif isinstance(obj, list):
        for idx, elem in enumerate(obj):
            changed += _apply_patchouli(elem, f'{prefix}[{idx}]', trs)
    return changed


def find_patchouli_en_dirs(root: Path) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    # kubejs/assets/<ns>/patchouli_books/<book>/en_us
    kj = root / 'kubejs' / 'assets'
    if kj.is_dir():
        for en_dir in sorted(kj.glob('*/patchouli_books/*/en_us')):
            if en_dir.is_dir():
                ns = en_dir.parents[2].name
                book = en_dir.parent.name
                found.append((f'{ns}:{book}', en_dir))
    # config/openloader/data or resources is rare; check direct patchouli_books if present
    pb = root / 'patchouli_books'
    if pb.is_dir():
        for en_dir in sorted(pb.glob('*/en_us')):
            if en_dir.is_dir():
                found.append((f'local:{en_dir.parent.name}', en_dir))
    return found


def scan_patchouli(root: Path) -> tuple[list[dict], dict]:
    dirs = find_patchouli_en_dirs(root)
    items: list[dict] = []
    files = 0
    for book_id, en_dir in dirs:
        for jf in sorted(en_dir.rglob('*.json')):
            rel = jf.relative_to(en_dir).as_posix()
            try:
                data = json.loads(jf.read_text(encoding='utf-8-sig'))
            except Exception:
                continue
            files += 1
            pairs: list[tuple[str, str]] = []
            _walk_patchouli(data, '', pairs)
            for field_path, text in pairs:
                key = f'{book_id}|{rel}|{field_path}'
                items.append({
                    'id': _item_id('patchouli', book_id, key),
                    'source': 'patchouli',
                    'ns': book_id,
                    'key': key,
                    'kind': 'json',
                    'texts': [text],
                    'file': str(jf.relative_to(root).as_posix()),
                })
    return items, {'books': len(dirs), 'files': files, 'items': len(items)}


def build_patchouli(root: Path, translations: dict[str, list[str]], out_dir: Path,
                    install: bool = True, on_before_write=None) -> dict:
    dirs = find_patchouli_en_dirs(root)
    if not dirs:
        return {}
    out_base = out_dir / 'patchouli_zh_cn'
    if out_base.exists():
        shutil.rmtree(out_base)
    files_written = 0
    replaced = 0
    for book_id, en_dir in dirs:
        zh_dir = en_dir.with_name('zh_cn')
        for jf in sorted(en_dir.rglob('*.json')):
            rel = jf.relative_to(en_dir)
            try:
                data = json.loads(jf.read_text(encoding='utf-8-sig'))
            except Exception:
                continue
            pairs: list[tuple[str, str]] = []
            _walk_patchouli(data, '', pairs)
            trs: dict[str, str] = {}
            for field_path, _ in pairs:
                key = f'{book_id}|{rel.as_posix()}|{field_path}'
                iid = _item_id('patchouli', book_id, key)
                tr = translations.get(iid)
                if tr and tr[0].strip():
                    trs[field_path] = tr[0]
            if not trs:
                continue
            replaced += _apply_patchouli(data, '', trs)
            txt = json.dumps(data, ensure_ascii=False, indent=2)
            dest = out_base / book_id.replace(':', '_') / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(txt, encoding='utf-8')
            if install:
                target = zh_dir / rel
                if on_before_write:
                    on_before_write(target)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(txt, encoding='utf-8')
            files_written += 1
    return {'books': len(dirs), 'files': files_written, 'replaced': replaced, 'out': str(out_base)}


# ---------------- GuideME / AE2 Markdown ----------------
def find_guide_dirs(root: Path) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    kj = root / 'kubejs' / 'assets'
    if kj.is_dir():
        for pattern in ('*/ae2guide', '*/guides', '*/guideme_guides'):
            for gd in sorted(kj.glob(pattern)):
                if gd.is_dir() and not gd.name.startswith('_zh'):
                    found.append((gd.parent.name, gd))
    return found


_LOCALE_DIR_RE = re.compile(r'^_[a-z]{2}_[a-z]{2}$', re.IGNORECASE)
_FM_TITLE_RE = re.compile(r'^(\s*title:\s*)(["\']?)(.+?)\2\s*$')


def _is_localized_guide_rel(rel_posix: str) -> bool:
    return any(_LOCALE_DIR_RE.match(p) for p in Path(rel_posix).parts)


def _guide_target_rel(gd: Path, rel: Path, locale: str) -> Path:
    """按 GuideME / AE2 规范计算本地化文件路径。

    - ae2guide/<page>.md -> ae2guide/_zh_cn/<page>.md
    - guides/<guide_ns>/<guide_id>/<page>.md -> guides/<guide_ns>/<guide_id>/_zh_cn/<page>.md
    """
    if gd.name != 'ae2guide' and len(rel.parts) >= 3:
        return Path(rel.parts[0]) / rel.parts[1] / locale / Path(*rel.parts[2:])
    return Path(locale) / rel


def _split_md_frontmatter_titles(text: str) -> list[tuple[int, str, str, str]]:
    """提取 YAML frontmatter 中的 title 字段：[(行号, 前缀, 引号, 标题文本)]。"""
    lines = text.splitlines()
    if not lines or lines[0].strip() != '---':
        return []
    out: list[tuple[int, str, str, str]] = []
    for idx in range(1, len(lines)):
        if lines[idx].strip() == '---':
            break
        m = _FM_TITLE_RE.match(lines[idx])
        if m and _translatable(m.group(3)):
            out.append((idx, m.group(1), m.group(2), m.group(3)))
    return out


def _split_md_lines(text: str) -> list[tuple[int, str]]:
    """提取可翻译的 Markdown 正文行（跳过 frontmatter 与围栏代码块）。"""
    lines = text.splitlines()
    out: list[tuple[int, str]] = []
    in_fm = False
    in_code = False
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if idx == 0 and stripped == '---':
            in_fm = True
            continue
        if in_fm:
            if stripped == '---':
                in_fm = False
            continue
        if stripped.startswith('```'):
            in_code = not in_code
            continue
        if in_code or not stripped:
            continue
        if stripped.startswith(('<', '![', '|---')):
            continue
        if _translatable(stripped):
            out.append((idx, line))
    return out


def scan_guides(root: Path) -> tuple[list[dict], dict]:
    dirs = find_guide_dirs(root)
    items: list[dict] = []
    files = 0
    for ns, gd in dirs:
        for mf in sorted(gd.rglob('*.md')):
            rel = mf.relative_to(gd).as_posix()
            if _is_localized_guide_rel(rel):
                continue
            try:
                text = mf.read_text(encoding='utf-8-sig', errors='replace')
            except Exception:
                continue
            files += 1
            for ln, _, _, title_txt in _split_md_frontmatter_titles(text):
                key = f'{ns}|{rel}#FM{ln + 1}'
                items.append({
                    'id': _item_id('guide', ns, key),
                    'source': 'guide',
                    'ns': ns,
                    'key': key,
                    'kind': 'md',
                    'texts': [title_txt],
                    'file': str(mf.relative_to(root).as_posix()),
                })
            for ln, line in _split_md_lines(text):
                key = f'{ns}|{rel}#L{ln + 1}'
                items.append({
                    'id': _item_id('guide', ns, key),
                    'source': 'guide',
                    'ns': ns,
                    'key': key,
                    'kind': 'md',
                    'texts': [line],
                    'file': str(mf.relative_to(root).as_posix()),
                })
    return items, {'guides': len(dirs), 'files': files, 'items': len(items)}


def build_guides(root: Path, translations: dict[str, list[str]], out_dir: Path,
                 install: bool = True, target_lang: str = 'zh_cn',
                 on_before_write=None) -> dict:
    dirs = find_guide_dirs(root)
    if not dirs:
        return {}
    locale = f'_{(target_lang or "zh_cn").lower()}'
    out_base = out_dir / 'guides_zh_cn'
    if out_base.exists():
        shutil.rmtree(out_base)
    files_written = 0
    replaced = 0
    for ns, gd in dirs:
        # 清理旧版本误写在 guides/_zh_cn/ 顶层的错误目录
        if install and gd.name != 'ae2guide':
            stale = gd / locale
            if stale.is_dir():
                shutil.rmtree(stale)
        for mf in sorted(gd.rglob('*.md')):
            rel = mf.relative_to(gd)
            if _is_localized_guide_rel(rel.as_posix()):
                continue
            try:
                text = mf.read_text(encoding='utf-8-sig', errors='replace')
            except Exception:
                continue
            lines = text.splitlines()
            changed = 0
            for ln, prefix, quote, _ in _split_md_frontmatter_titles(text):
                key = f'{ns}|{rel.as_posix()}#FM{ln + 1}'
                iid = _item_id('guide', ns, key)
                tr = translations.get(iid)
                if tr and tr[0].strip():
                    val = tr[0].strip().replace('\n', ' ')
                    q = quote or ('"' if ':' in val else '')
                    if q == '"':
                        val = val.replace('"', '\\"')
                    lines[ln] = f'{prefix}{q}{val}{q}'
                    changed += 1
            for ln, _ in _split_md_lines(text):
                key = f'{ns}|{rel.as_posix()}#L{ln + 1}'
                iid = _item_id('guide', ns, key)
                tr = translations.get(iid)
                if tr and tr[0].strip():
                    lines[ln] = tr[0]
                    changed += 1
            if not changed:
                continue
            replaced += changed
            out_txt = '\n'.join(lines) + ('\n' if text.endswith('\n') else '')
            target_rel = _guide_target_rel(gd, rel, locale)
            dest = out_base / ns / target_rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(out_txt, encoding='utf-8')
            if install:
                target = gd / target_rel
                if on_before_write:
                    on_before_write(target)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(out_txt, encoding='utf-8')
            files_written += 1
    return {'guides': len(dirs), 'files': files_written, 'replaced': replaced, 'out': str(out_base)}


# ---------------- JAR 内置 Patchouli / GuideME & KubeJS client_scripts ----------------
import io
import zipfile

_JAR_PATCHOULI_RE = re.compile(r'^assets/([^/]+)/patchouli_books/([^/]+)/en_us/(.+\.json)$')
_JAR_GUIDE_RE = re.compile(r'^assets/([^/]+)/(ae2guide|guides|guideme_guides)/(.+\.md)$')
_NESTED_JAR_RE = re.compile(r'^META-INF/(?:jarjar|jars)/.+\.jar$', re.IGNORECASE)
_KJS_LANG_RE = re.compile(
    r"""event\.(?:add|renameItem|renameBlock)\(\s*['"]([^'"]+)['"]\s*,\s*['"]((?:[^'"\\]|\\.)+)['"]\s*\)"""
)


def _scan_jar_docs_archive(zf: zipfile.ZipFile, label: str, items: list[dict], stats: dict, depth: int = 0) -> None:
    names = zf.namelist()
    name_set = set(names)
    for name in names:
        mp = _JAR_PATCHOULI_RE.match(name)
        if mp:
            ns, book, rel = mp.groups()
            # JAR 自带官方 zh_cn 手册则跳过，保留官方译文
            if f'assets/{ns}/patchouli_books/{book}/zh_cn/{rel}' in name_set:
                continue
            book_id = f'{ns}:{book}'
            try:
                data = json.loads(zf.read(name).decode('utf-8-sig', errors='replace'))
            except Exception:
                continue
            stats['pb_files'] += 1
            pairs: list[tuple[str, str]] = []
            _walk_patchouli(data, '', pairs)
            for field_path, text in pairs:
                key = f'{book_id}|{rel}|{field_path}'
                items.append({
                    'id': _item_id('patchouli', book_id, key),
                    'source': 'patchouli',
                    'ns': book_id,
                    'key': key,
                    'kind': 'json',
                    'texts': [text],
                    'file': f'{label}!{name}',
                })
            continue
        mg = _JAR_GUIDE_RE.match(name)
        if mg:
            ns, folder, rel = mg.groups()
            if _is_localized_guide_rel(rel):
                continue
            target_rel = _guide_target_rel(Path(folder), Path(rel), '_zh_cn').as_posix()
            if f'assets/{ns}/{folder}/{target_rel}' in name_set:
                continue
            try:
                text = zf.read(name).decode('utf-8-sig', errors='replace')
            except Exception:
                continue
            stats['md_files'] += 1
            for ln, _, _, title_txt in _split_md_frontmatter_titles(text):
                key = f'{ns}|{rel}#FM{ln + 1}'
                items.append({
                    'id': _item_id('guide', ns, key),
                    'source': 'guide',
                    'ns': ns,
                    'key': key,
                    'kind': 'md',
                    'texts': [title_txt],
                    'file': f'{label}!{name}',
                })
            for ln, line in _split_md_lines(text):
                key = f'{ns}|{rel}#L{ln + 1}'
                items.append({
                    'id': _item_id('guide', ns, key),
                    'source': 'guide',
                    'ns': ns,
                    'key': key,
                    'kind': 'md',
                    'texts': [line],
                    'file': f'{label}!{name}',
                })
    if depth >= 3:
        return
    for name in names:
        if not _NESTED_JAR_RE.match(name):
            continue
        try:
            if zf.getinfo(name).file_size > 64 * 1024 * 1024:
                continue
            with zipfile.ZipFile(io.BytesIO(zf.read(name))) as inner:
                _scan_jar_docs_archive(inner, f'{label}!{name}', items, stats, depth + 1)
        except Exception:
            continue


def _build_jar_docs_archive(
    zf: zipfile.ZipFile,
    root: Path,
    translations: dict[str, list[str]],
    out_dir: Path,
    install: bool,
    lang: str,
    locale: str,
    on_before_write,
    stats: dict,
    written_targets: set[str],
    depth: int = 0,
) -> None:
    names = zf.namelist()
    name_set = set(names)
    for name in names:
        mp = _JAR_PATCHOULI_RE.match(name)
        if mp:
            ns, book, rel = mp.groups()
            if f'assets/{ns}/patchouli_books/{book}/{lang}/{rel}' in name_set:
                continue
            target = root / 'kubejs' / 'assets' / ns / 'patchouli_books' / book / lang / rel
            tkey = str(target).lower()
            if tkey in written_targets:
                continue
            # 尊重实例已有的松散 kubejs 手册覆盖
            en_override = root / 'kubejs' / 'assets' / ns / 'patchouli_books' / book / 'en_us' / rel
            if en_override.is_file():
                continue
            try:
                data = json.loads(zf.read(name).decode('utf-8-sig', errors='replace'))
            except Exception:
                continue
            book_id = f'{ns}:{book}'
            pairs: list[tuple[str, str]] = []
            _walk_patchouli(data, '', pairs)
            trs: dict[str, str] = {}
            for field_path, _ in pairs:
                key = f'{book_id}|{rel}|{field_path}'
                iid = _item_id('patchouli', book_id, key)
                tr = translations.get(iid)
                if tr and tr[0].strip():
                    trs[field_path] = tr[0]
            if not trs:
                continue
            stats['patchouli_replaced'] += _apply_patchouli(data, '', trs)
            txt = json.dumps(data, ensure_ascii=False, indent=2)
            dest = out_dir / 'jar_patchouli_zh_cn' / f'{ns}_{book}' / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(txt, encoding='utf-8')
            if install:
                if on_before_write:
                    on_before_write(target)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(txt, encoding='utf-8')
            written_targets.add(tkey)
            stats['patchouli_files'] += 1
            continue

        mg = _JAR_GUIDE_RE.match(name)
        if mg:
            ns, folder, rel = mg.groups()
            if _is_localized_guide_rel(rel):
                continue
            target_rel = _guide_target_rel(Path(folder), Path(rel), locale)
            if f'assets/{ns}/{folder}/{target_rel.as_posix()}' in name_set:
                continue
            en_override = root / 'kubejs' / 'assets' / ns / folder / rel
            if en_override.is_file():
                continue
            target = root / 'kubejs' / 'assets' / ns / folder / target_rel
            tkey = str(target).lower()
            if tkey in written_targets:
                continue
            try:
                text = zf.read(name).decode('utf-8-sig', errors='replace')
            except Exception:
                continue
            lines = text.splitlines()
            changed = 0
            for ln, prefix, quote, _ in _split_md_frontmatter_titles(text):
                key = f'{ns}|{rel}#FM{ln + 1}'
                iid = _item_id('guide', ns, key)
                tr = translations.get(iid)
                if tr and tr[0].strip():
                    val = tr[0].strip().replace('\n', ' ')
                    q = quote or ('"' if ':' in val else '')
                    if q == '"':
                        val = val.replace('"', '\\"')
                    lines[ln] = f'{prefix}{q}{val}{q}'
                    changed += 1
            for ln, _ in _split_md_lines(text):
                key = f'{ns}|{rel}#L{ln + 1}'
                iid = _item_id('guide', ns, key)
                tr = translations.get(iid)
                if tr and tr[0].strip():
                    lines[ln] = tr[0]
                    changed += 1
            if not changed:
                continue
            stats['guide_replaced'] += changed
            out_txt = '\n'.join(lines) + ('\n' if text.endswith('\n') else '')
            dest = out_dir / 'jar_guides_zh_cn' / ns / folder / target_rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(out_txt, encoding='utf-8')
            if install:
                if on_before_write:
                    on_before_write(target)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(out_txt, encoding='utf-8')
            written_targets.add(tkey)
            stats['guide_files'] += 1

    if depth >= 3:
        return
    for name in names:
        if not _NESTED_JAR_RE.match(name):
            continue
        try:
            if zf.getinfo(name).file_size > 64 * 1024 * 1024:
                continue
            with zipfile.ZipFile(io.BytesIO(zf.read(name))) as inner:
                _build_jar_docs_archive(inner, root, translations, out_dir, install, lang, locale,
                                        on_before_write, stats, written_targets, depth + 1)
        except Exception:
            continue


def build_jar_docs(root: Path, translations: dict[str, list[str]], out_dir: Path,
                   install: bool = True, target_lang: str = 'zh_cn',
                   on_before_write=None) -> dict:
    """将 mods/*.jar 内置的 Patchouli 手册与 AE2/GuideME 指南译文写出到 kubejs/assets/...（跳过 JAR 自带官方中文与松散覆盖）。"""
    mods_dir = root / 'mods'
    if not mods_dir.is_dir():
        return {}
    lang = (target_lang or 'zh_cn').lower()
    locale = f'_{lang}'
    for sub in ('jar_patchouli_zh_cn', 'jar_guides_zh_cn'):
        p = out_dir / sub
        if p.exists():
            shutil.rmtree(p)
    stats = {'patchouli_files': 0, 'patchouli_replaced': 0, 'guide_files': 0, 'guide_replaced': 0}
    written_targets: set[str] = set()
    for jar in sorted(mods_dir.glob('*.jar')):
        try:
            with zipfile.ZipFile(jar) as zf:
                _build_jar_docs_archive(zf, root, translations, out_dir, install, lang, locale,
                                        on_before_write, stats, written_targets)
        except Exception:
            continue
    if not stats['patchouli_files'] and not stats['guide_files']:
        return {}
    stats['out'] = str(out_dir)
    return stats


def scan_jar_docs(jars: list[Path]) -> tuple[list[dict], dict]:
    """只读扫描 mods/*.jar（含内嵌 jarjar/jars）内置的 Patchouli 手册和 AE2 GuideME Markdown 指南。"""
    items: list[dict] = []
    stats = {'pb_files': 0, 'md_files': 0}
    for jar in jars:
        try:
            with zipfile.ZipFile(jar) as zf:
                _scan_jar_docs_archive(zf, jar.name, items, stats)
        except Exception:
            continue
    return items, {'jar_patchouli_files': stats['pb_files'], 'jar_guide_files': stats['md_files'], 'items': len(items)}


def scan_kubejs_scripts(root: Path) -> tuple[list[dict], dict]:
    """扫描 kubejs/client_scripts/**/*.js 中 ClientEvents.lang 的文案键。"""
    cs = root / 'kubejs' / 'client_scripts'
    if not cs.is_dir():
        return [], {'files': 0, 'items': 0}
    items: list[dict] = []
    seen: set[str] = set()
    files = 0
    for jf in sorted(cs.rglob('*.js')):
        files += 1
        try:
            text = jf.read_text(encoding='utf-8-sig', errors='replace')
        except Exception:
            continue
        if 'lang' not in text and 'renameItem' not in text and 'renameBlock' not in text:
            continue
        rel = jf.relative_to(root).as_posix()
        for m in _KJS_LANG_RE.finditer(text):
            k, v = m.group(1), m.group(2)
            if not _translatable(v):
                continue
            iid = _item_id('mods', 'kubejs', k)
            if iid in seen:
                continue
            seen.add(iid)
            items.append({
                'id': iid,
                'source': 'mods',
                'ns': 'kubejs',
                'key': k,
                'kind': 'json',
                'texts': [v],
                'file': rel,
            })
    return items, {'files': files, 'items': len(items)}
