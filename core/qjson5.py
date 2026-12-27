"""新版 FTB Quests 任务书语言文件（config/ftbquests/quests/lang/en_us/**.json5）的读写。

1.21 之后的 FTB Quests 不再用单个 en_us.snbt，而是按语言分目录：
    lang/en_us/chapter.json5           {"chapter.XXXX.title": "Welcome", ...}
    lang/en_us/chapter_group.json5
    lang/en_us/chapters/welcome.json5  {"quest.XXXX.title": "...", "quest.XXXX.quest_desc": ["段1", "", "段2", ...]}
值的形态有两种：单行字符串；字符串数组（每个元素一段，空串空行）。
个别段落是内嵌的 JSON 文本组件（`["", "Press ", {"keybind": ...}, " to open"]`），
只改里面的 text 字段，其余结构原样保留。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import snbt

LATIN_RE = re.compile(r'[A-Za-z]')


# ---------------------------------------------------------------- JSON5 读取

def strip_json5(text: str) -> str:
    """把 JSON5 收成严格 JSON：去注释、去尾逗号。"""
    text = re.sub(r'/\*.*?\*/', '', text, flags=re.S)
    lines = []
    for line in text.splitlines():
        in_str = False
        esc = False
        cut = None
        for i, ch in enumerate(line):
            if in_str:
                if esc:
                    esc = False
                elif ch == '\\':
                    esc = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == '/' and i + 1 < len(line) and line[i + 1] == '/':
                    cut = i
                    break
        lines.append(line if cut is None else line[:cut])
    text = '\n'.join(lines)
    return re.sub(r',(\s*[}\]])', r'\1', text)


def load_json5(path: Path) -> dict[str, Any]:
    data = json.loads(strip_json5(path.read_text(encoding='utf-8-sig', errors='replace')))
    return data if isinstance(data, dict) else {}


def dump_json5(data: dict[str, Any]) -> str:
    """严格 JSON 本身就是合法 JSON5，缩进 2 空格即可。"""
    return json.dumps(data, ensure_ascii=False, indent=2) + '\n'


# ---------------------------------------------------------------- 可译判定

def _translatable(s: str) -> bool:
    if not s or not s.strip():
        return False
    if not LATIN_RE.search(s):
        return False
    if snbt.has_cjk(s):
        return False
    if snbt.TRANSLATE_REF_RE.match(s.strip()):
        return False          # {"translate": "..."} 走语言键，不翻
    return True


def _json_piece(s: str):
    """若 s 是内嵌 JSON 文本组件，返回 (obj, [(path, text), ...])；否则 None。"""
    st = s.strip()
    if st[:1] not in ('[', '{'):
        return None
    try:
        obj = json.loads(st)
    except Exception:
        return None
    if not isinstance(obj, (list, dict)):
        return None
    keep = [(p, t) for p, t in snbt._component_paths(obj) if _translatable(t)]
    if not keep:
        return None
    return obj, keep


# ---------------------------------------------------------------- 展平与回填

def flatten(value: Any) -> list[str]:
    """按固定顺序把这个 json5 值里所有可译文本展开成一维列表。"""
    out: list[str] = []
    for seg in (value if isinstance(value, list) else [value]):
        if not isinstance(seg, str):
            continue
        jp = _json_piece(seg)
        if jp:
            out.extend(t for _, t in jp[1])
        elif _translatable(seg):
            out.append(seg)
    return out


def rebuild(value: Any, trs: list[str]):
    """用与 flatten 同序的译文列表重建这个值；没译文/不可译的原样留下。"""
    it = iter(trs or [])

    def one(seg):
        if not isinstance(seg, str):
            return seg
        jp = _json_piece(seg)
        if jp:
            obj, keep = jp
            for path, _ in keep:
                tr = next(it, None)
                if tr and str(tr).strip():
                    snbt._set_path(obj, path, tr)
            return json.dumps(obj, ensure_ascii=False)
        if _translatable(seg):
            tr = next(it, None)
            return tr if (tr and str(tr).strip()) else seg
        return seg

    if isinstance(value, list):
        return [one(s) for s in value]
    return one(value)


# ---------------------------------------------------------------- 目录扫描

@dataclass
class QuestEntry:
    rel: str            # 相对 en_us 的路径，如 'chapters/welcome.json5'
    key: str
    texts: list[str]


def iter_files(en_dir: Path) -> list[Path]:
    return sorted(en_dir.rglob('*.json5'))


def collect(en_dir: Path) -> list[QuestEntry]:
    """读出 en_us 目录下所有键，附带展平后的可译文本。"""
    out: list[QuestEntry] = []
    for f in iter_files(en_dir):
        rel = f.relative_to(en_dir).as_posix()
        for key, val in load_json5(f).items():
            texts = flatten(val)
            if texts:
                out.append(QuestEntry(rel, key, texts))
    return out


def write_zh_cn(en_dir: Path, zh_dir: Path, key_tr: dict[str, list[str]]) -> dict:
    """把译文写进 lang/zh_cn/：逐个文件重建，键与结构不变。返回统计。"""
    files = 0
    keys_done = 0
    zh_dir.mkdir(parents=True, exist_ok=True)
    for f in iter_files(en_dir):
        rel = f.relative_to(en_dir).as_posix()
        data = load_json5(f)
        out: dict[str, Any] = {}
        changed = False
        for key, val in data.items():
            trs = key_tr.get(key)
            if trs:
                new_val = rebuild(val, trs)
                if new_val != val:
                    changed = True
                out[key] = new_val
                keys_done += 1
            else:
                out[key] = val
        dst = zh_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(dump_json5(out), encoding='utf-8')
        files += 1
        _ = changed
    return {'files': files, 'keys': keys_done}