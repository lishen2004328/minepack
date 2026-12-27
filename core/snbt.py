"""SNBT 解析与重建（FTB Quests 语言文件格式）。

三个关键设计：
1. **解码**：SNBT 用 `\\` `\"` `\'` `\\n` 转义，解析时统一解成真实文本，交给模型的是干净中文/英文，
   而不是带反斜杠的 `\"The \\"` 这种东西。
2. **组件级改写**：值里可能内嵌 JSON 文本组件（`[\\"The \\", {\\"text\\":\\"Fusion Reactor\\",...}]`）。
   不把整个 JSON 丢给模型，而是抽出其中的 `text` 字段（含 extra/children 里的字符串）当普通句子翻，
   回填时只写回这些字段，`color`/`hoverEvent`/`clickEvent` 一个字节都不碰。
3. **排版保真**：重建时在原始 `raw` 内部按下标做局部替换（从后往前），换行缩进、元素分隔、
   未翻译条目全部原样保留。
"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field

_KEY_RE = re.compile(r'[A-Za-z0-9_.]+')

# ---------------------------------------------------------------- 转义

_ESC = {'n': '\n', 't': '\t', 'r': '\r', '"': '"', "'": "'", '\\': '\\'}


def unescape_snbt(s: str) -> str:
    """SNBT 字符串 → 真实文本。未知转义按字面保留字符本身。"""
    out: list[str] = []
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == '\\' and i + 1 < n:
            out.append(_ESC.get(s[i + 1], s[i + 1]))
            i += 2
            continue
        out.append(c)
        i += 1
    return ''.join(out)


def escape_snbt(s: str) -> str:
    """真实文本 → 可以放进 snbt 双引号里的形式。"""
    out = []
    for ch in s:
        if ch == '\\':
            out.append('\\\\')
        elif ch == '"':
            out.append('\\"')
        elif ch == '\n':
            out.append('\\n')
        elif ch == '\r':
            continue
        elif ch == '\t':
            out.append('\\t')
        else:
            out.append(ch)
    return ''.join(out)


# ---------------------------------------------------------------- 数据结构

@dataclass
class Piece:
    """值里的一个可编辑片段（对应一个数组元素，或单值条目本身）。"""
    rel_s: int                 # 相对 entry.raw 的起始下标（含引号）
    rel_e: int                 # 结束下标（不含）
    kind: str                  # 'text' 普通字符串 | 'json' 内嵌组件
    texts: list[str] = field(default_factory=list)   # 解码后的可译文本
    obj: object = None         # 'json' 时：解析出来的组件树
    paths: list = field(default_factory=list)        # 'json' 时：每段文本在 obj 里的路径


@dataclass
class Entry:
    key: str
    kind: str                  # 'str' | 'arr'
    vs: int                    # 值在整篇文本里的起始（含引号 / '['）
    ve: int                    # 结束（不含）
    texts: list[str] = field(default_factory=list)   # 展平后的可译文本
    raw: str = field(default='', repr=False)
    pieces: list[Piece] = field(default_factory=list)

    @property
    def has_backslash(self) -> bool:
        return '\\' in self.raw

    @property
    def has_json_piece(self) -> bool:
        return any(p.kind == 'json' for p in self.pieces)


def _skip_ws(s: str, p: int) -> int:
    n = len(s)
    while p < n and (s[p].isspace() or s[p] == ','):
        p += 1
    return p


def _read_quoted(s: str, p: int) -> tuple[str, int]:
    """p 指向开引号；返回 (引号内原始转义内容, 结束后位置)。"""
    p += 1
    buf: list[str] = []
    n = len(s)
    while p < n:
        c = s[p]
        if c == '\\':
            buf.append(c)
            if p + 1 < n:
                buf.append(s[p + 1])
                p += 2
                continue
            p += 1
            continue
        if c == '"':
            p += 1
            break
        buf.append(c)
        p += 1
    return ''.join(buf), p


# ---------------------------------------------------------------- 组件抽取

def _component_paths(obj, prefix=()) -> list[tuple[tuple, str]]:
    """递归找出组件树里所有可翻译的文本字段及其路径。"""
    out: list[tuple[tuple, str]] = []
    if isinstance(obj, str):
        if obj.strip():
            out.append((prefix, obj))
        return out
    if isinstance(obj, dict):
        text = obj.get('text')
        if isinstance(text, str) and text.strip():
            out.append((prefix + ('text',), text))
        for k in ('extra', 'children'):
            v = obj.get(k)
            if isinstance(v, list):
                for i, sub in enumerate(v):
                    out.extend(_component_paths(sub, prefix + (k, i)))
        return out
    if isinstance(obj, list):
        for i, sub in enumerate(obj):
            out.extend(_component_paths(sub, prefix + (i,)))
    return out


def _looks_like_component(obj) -> bool:
    if isinstance(obj, dict):
        return any(k in obj for k in ('text', 'extra', 'children', 'translate')) or bool(obj)
    if isinstance(obj, list):
        return any(isinstance(x, (dict, list, str)) for x in obj)
    return False


def _set_path(obj, path, value) -> None:
    cur = obj
    for step in path[:-1]:
        cur = cur[step]
    cur[path[-1]] = value


def _make_piece(text_raw: str, rel_s: int, rel_e: int) -> Piece | None:
    """把一个 SNBT 字符串元素做成 Piece：能解析成文本组件就拆字段，否则当普通文本。"""
    decoded = unescape_snbt(text_raw)
    if not decoded.strip():
        return None
    stripped = decoded.strip()
    if stripped[:1] in ('{', '['):
        try:
            obj = json.loads(stripped)
        except Exception:
            obj = None
        if obj is not None and _looks_like_component(obj):
            pairs = _component_paths(obj)
            if pairs:
                return Piece(rel_s, rel_e, 'json', [t for _, t in pairs], obj,
                             [p for p, _ in pairs])
            return None                     # 纯 {"translate": ...} 之类，翻不了，原样留着
    return Piece(rel_s, rel_e, 'text', [decoded])


# ---------------------------------------------------------------- 解析

def parse(text: str) -> list[Entry]:
    entries: list[Entry] = []
    n = len(text)
    p = 0
    while p < n:
        if text[p] != '\t':
            p += 1
            continue
        q = p + 1
        m = _KEY_RE.match(text, q)
        if not m:
            p += 1
            continue
        key = m.group(0)
        q = m.end()
        if q >= n or text[q] != ':':
            p += 1
            continue
        q = _skip_ws(text, q + 1)
        vs = q

        # --- 数组 ---
        if q < n and text[q] == '[':
            q += 1
            pieces: list[Piece] = []
            while True:
                q = _skip_ws(text, q)
                if q >= n:
                    break
                if text[q] == ']':
                    q += 1
                    break
                if text[q] == '"':
                    start = q
                    val, q2 = _read_quoted(text, q)
                    piece = _make_piece(val, start - vs, q2 - vs)
                    if piece:
                        pieces.append(piece)
                    q = q2
                else:                        # 裸 token（数字/布尔），原样保留
                    q += 1
            raw = text[vs:q]
            texts: list[str] = []
            for pc in pieces:
                texts.extend(pc.texts)
            entries.append(Entry(key=key, kind='arr', vs=vs, ve=q, texts=texts,
                                 raw=raw, pieces=pieces))
            p = q
            continue

        # --- 单值 ---
        if q < n and text[q] == '"':
            start = q
            val, q2 = _read_quoted(text, q)
            piece = _make_piece(val, 0, q2 - start)
            pieces = [piece] if piece else []
            texts = []
            for pc in pieces:
                texts.extend(pc.texts)
            entries.append(Entry(key=key, kind='str', vs=vs, ve=q2, texts=texts,
                                 raw=text[vs:q2], pieces=pieces))
            p = q2
            continue

        p += 1
    return entries


# ---------------------------------------------------------------- 重建

def serialize(texts: list[str]) -> str:
    parts = ['"{}"'.format(escape_snbt(t)) for t in texts]
    if len(parts) == 1:
        return parts[0]
    return '[' + ', '.join(parts) + ']'


def _rebuild_raw(entry: Entry, tr: list[str]) -> str | None:
    raw = entry.raw
    edits: list[tuple[int, int, str]] = []
    i = 0
    for pc in entry.pieces:
        cnt = len(pc.texts)
        seg = tr[i:i + cnt]
        i += cnt
        if pc.kind == 'json' and pc.obj is not None:
            obj = copy.deepcopy(pc.obj)
            try:
                for path, val in zip(pc.paths, seg):
                    _set_path(obj, path, val)
                payload = json.dumps(obj, ensure_ascii=False, separators=(',', ':'))
            except Exception:
                return None
        else:
            payload = seg[0] if seg else ''
        edits.append((pc.rel_s, pc.rel_e, '"' + escape_snbt(payload) + '"'))
    for s, e, val in sorted(edits, key=lambda x: x[0], reverse=True):
        raw = raw[:s] + val + raw[e:]
    return raw


def rebuild(text: str, entries: list[Entry], translations: dict[str, list[str]]) -> tuple[str, int, int]:
    """按 key 替换值，返回 (新文本, 替换数, 跳过数)。

    translations[key] 的长度必须等于 entry.texts 的长度（展平后的段数）；
    只给一段时按段数复制（单段译文套多段结构的兜底）。
    """
    done = skipped = 0
    for e in sorted(entries, key=lambda x: x.vs, reverse=True):
        tr = translations.get(e.key)
        if not tr:
            continue
        if not e.pieces:
            skipped += 1
            continue
        if len(tr) != len(e.texts):
            if len(tr) == 1 and e.texts:
                tr = tr * len(e.texts)
            else:
                skipped += 1
                continue
        new_raw = _rebuild_raw(e, tr)
        if new_raw is None:
            skipped += 1
            continue
        text = text[:e.vs] + new_raw + text[e.ve:]
        done += 1
    return text, done, skipped


CJK_RE = re.compile(r'[\u4e00-\u9fff]')
TRANSLATE_REF_RE = re.compile(r'^\s*\{\s*"translate"\s*:')


def has_cjk(s: str) -> bool:
    return bool(CJK_RE.search(s))
