"""译文质检：占位符 / 格式码 / 段落数 / 漏译 / 长度突变 / 术语一致性。

分级：
- fail：一定要重翻（占位符丢失、空译文、未翻译、段落数不符）——进游戏会直接坏掉；
- warn：记下来供复核（长度突变、未命中术语表）——可以用，但值得看一眼。

只做“确定性检查”，不做回译/语义打分：那些要再烧一遍 token，性价比不对。
"""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

# 必须原样保留的记号（Titanium Shield 级保护）
PLACEHOLDER_RE = re.compile(
    r'%(?:\d+\$)?[sd]'          # %s %d %1$s
    r'|%\.\d+f'                 # %.2f
    r'|\{[A-Za-z0-9_.]{1,40}\}'  # {name} {0}
    r'|\$\([^)\n]{0,80}\)'       # Patchouli 宏 $(li) $(item) $(l:...)
    r'|<(?:item|block|fluid|entity|tag):[^>\n]{1,100}>'  # <item:minecraft:diamond>
    r'|&[0-9a-fk-orA-FK-OR]'    # &a &l &r
    r'|§[0-9a-fk-orA-FK-OR]'    # §6
    r'|\\n'                     # 字面 \n
    r'|\[\[[^\]\n]{1,80}\]\]'   # [[特殊标记]]
    r'|@[pafrs](?:\[[^\]\n]{0,60}\])?'  # @p @a[tag=x]
)

CJK_RE = re.compile(r'[\u4e00-\u9fff]')
LATIN_RE = re.compile(r'[A-Za-z]')
# FTB Quests 的整段结构标签：{@pagebreak}、{image:ftb:textures/... width:180 ...}、{image\:\:...}
# 这些不是给人读的文本，必须逐字节原样保留，也不该拿「未翻译」去判它失败。
STRUCTURAL_RE = re.compile(r'^\s*\{(?:@[A-Za-z_]+|[A-Za-z_]+\\?:[^{}\n]*)\}\s*$')

# 纯专名（模组名、物品名）机翻会原样吐回：EvilCraft / NauTec / Powah / FTB Skyline / &lNano Nook&r。
# 这类「译文==原文」不算失败，记 warn 放行；带虚词或超过 4 个词才当漏译。
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'\-]*")
_NAME_MAX_WORDS = 4
_EN_STOPWORDS = {
    'the', 'a', 'an', 'and', 'or', 'of', 'to', 'in', 'on', 'for', 'with', 'is', 'are', 'was', 'were',
    'be', 'been', 'you', 'your', 'it', 'its', 'this', 'that', 'these', 'those', 'not', 'no', 'can',
    'will', 'would', 'should', 'from', 'by', 'at', 'as', 'if', 'then', 'than', 'but', 'use', 'used',
    'using', 'all', 'any', 'each', 'into', 'they', 'their', 'them', 'has', 'have', 'had', 'do', 'does',
    'did', 'there', 'here', 'when', 'what', 'which', 'who', 'how', 'one', 'more', 'most', 'other',
    'only', 'also', 'just', 'now', 'so', 'up', 'out', 'about', 'over', 'after', 'before', 'while',
}


def is_kept_name(s: str) -> bool:
    """原文没被翻译，但仍像是专名/缩写（而不是漏译的句子）？"""
    plain = re.sub(r'[&§][0-9a-fk-orA-FK-OR]', '', s or '')
    plain = STRUCTURAL_RE.sub('', plain).strip()
    words = _WORD_RE.findall(plain)
    if not words or len(words) > _NAME_MAX_WORDS:
        return False
    if len(words) == 1 and len(words[0]) <= 3:
        # 文本组件切碎后的孤立片段（"A "、"to "、"of "），单独没法翻
        return True
    return not any(w.lower() in _EN_STOPWORDS for w in words)


@dataclass
class QA:
    ok: bool = True
    score: float = 100.0
    fails: list[str] = field(default_factory=list)
    warns: list[str] = field(default_factory=list)

    @property
    def flags(self) -> list[str]:
        return self.fails + self.warns

    def as_dict(self) -> dict:
        return {'ok': self.ok, 'score': round(self.score, 1),
                'fails': self.fails, 'warns': self.warns}


def placeholders(s: str) -> Counter:
    return Counter(PLACEHOLDER_RE.findall(s))


def check_text(src: str, dst: str) -> QA:
    qa = QA()
    s = (src or '').strip()
    d = (dst or '').strip()

    if not d:
        qa.ok = False
        qa.fails.append('empty')
        qa.score = 0
        return qa

    if STRUCTURAL_RE.match(s):
        # 任务书结构标签：原样保留，谈不上翻译
        return qa

    if s == d and LATIN_RE.search(s):
        if is_kept_name(s):
            qa.warns.append('kept_en')
            qa.score -= 5
            return qa
        qa.ok = False
        qa.fails.append('untranslated')
        qa.score = 0
        return qa

    sp, dp = placeholders(s), placeholders(d)
    if sp != dp:
        qa.ok = False
        lost = sp - dp
        extra = dp - sp
        if lost:
            qa.fails.append('lost:' + ','.join(k for k in lost))
        if extra:
            qa.fails.append('hallucinated:' + ','.join(k for k in extra))
        qa.score = 0
        return qa

    if LATIN_RE.search(s) and not CJK_RE.search(d):
        # 纯专名/缩写（LV、AE2）允许保留英文，不算失败，但要标出来
        if len(s) > 8:
            qa.warns.append('no_cjk')
            qa.score -= 15

    if len(s) >= 20:
        ratio = len(d) / max(1, len(s))
        if ratio < 0.18:
            qa.warns.append('too_short')
            qa.score -= 25
        elif ratio > 6:
            qa.warns.append('too_long')
            qa.score -= 20

    if '\n' in d and '\n' not in s:
        qa.warns.append('extra_newline')
        qa.score -= 10
    return qa


def check_item(src_texts: list[str], dst_texts: list[str]) -> QA:
    if len(src_texts) != len(dst_texts):
        q = QA(ok=False, score=0.0)
        q.fails.append(f'segments:{len(src_texts)}->{len(dst_texts)}')
        return q
    total = QA()
    for src, dst in zip(src_texts, dst_texts):
        q = check_text(src, dst)
        if not q.ok:
            total.ok = False
            total.fails.extend(q.fails)
        total.warns.extend(q.warns)
        total.score = min(total.score, q.score)
    total.fails = list(dict.fromkeys(total.fails))
    total.warns = list(dict.fromkeys(total.warns))
    return total


class Glossary:
    """术语表：{"Mekanism": ["通用机械"], "Fluix": ["福鲁伊克斯","荧石"]}

    命中源文但译文里没出现任一规定译名 → 记 'term:xxx' 警告。
    不强制改成规定译名（那会破坏句子通顺），只提示，方便复核。
    """

    def __init__(self, data: dict | None = None):
        self.map: dict[str, list[str]] = {}
        for k, v in (data or {}).items():
            if isinstance(v, str):
                v = [v]
            vals = [x for x in v if isinstance(x, str) and x.strip()]
            if vals:
                self.map[k] = vals

    @classmethod
    def load(cls, path: Path) -> 'Glossary':
        p = Path(path)
        if not p.exists():
            return cls({})
        try:
            return cls(json.loads(p.read_text(encoding='utf-8')))
        except Exception:
            return cls({})

    def check(self, src: str, dst: str) -> list[str]:
        out = []
        for en, zh_list in self.map.items():
            if en in src and not any(zh in dst for zh in zh_list):
                out.append('term:' + en)
        return out

    def apply(self, dst: str) -> str:
        """把译文里残留的英文术语整词替换成首选译名。

        只给机器翻译（必应这类不懂模组专名的通道）用：先按长度降序替换，
        避免 "Fluix Crystal" 被短词 "Fluix" 抢先切碎；只匹配整词，不碰句中英文缩写。
        """
        if not dst:
            return dst
        out = dst
        for en in sorted(self.map, key=len, reverse=True):
            if len(en) < 3:
                continue
            zh = self.map[en][0]
            if zh == en or zh in out:
                continue
            pattern = r'(?<![A-Za-z0-9])' + re.escape(en) + r'(?![A-Za-z0-9])'
            out = re.sub(pattern, zh, out)
        return out
