"""译文仓库：SQLite 后端，带原文指纹校验 + 旧 JSONL 自动迁移。

跨整合包复用：item_id = sha1(source|ns|key)，所以同一个模组的同一个键在另一个整合包里
能直接命中已有译文；同时记录 src_hash，原文一变就视为未翻译，避免拿到过期译文。
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from .db import DB


def src_hash(texts: list[str]) -> str:
    return hashlib.sha1('\n\u0001'.join(texts).encode('utf-8')).hexdigest()[:16]


def pack_key(path: str) -> str:
    return hashlib.sha1(str(path).lower().encode('utf-8')).hexdigest()[:10]


class TranslationStore:
    def __init__(self, db: DB, project_root: str = '', legacy_base: Path | None = None):
        self.db = db
        self.project_root = str(project_root or '')
        self.path = db.path
        self.migrated = 0
        if legacy_base and self.project_root:
            self._migrate_jsonl(Path(legacy_base))

    # ---------- 旧数据迁移 ----------
    def _migrate_jsonl(self, legacy_base: Path) -> None:
        legacy = legacy_base / 'packs' / pack_key(self.project_root) / 'translations.jsonl'
        if not legacy.exists():
            return
        mark = legacy.with_suffix('.jsonl.imported')
        if mark.exists():
            return
        rows = []
        try:
            for line in legacy.read_text(encoding='utf-8', errors='replace').splitlines():
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                iid, texts = rec.get('id'), rec.get('texts')
                if not iid or not isinstance(texts, list):
                    continue
                rows.append((iid, self.project_root, '', json.dumps(texts, ensure_ascii=False),
                             '', '', time.time(), None, None, 'migrated'))
        except Exception:
            return
        if rows:
            self.db.executemany(
                'INSERT INTO translations(item_id,project_root,src_hash,texts,provider,model,ts,qa_score,qa_flags,origin) '
                'VALUES(?,?,?,?,?,?,?,?,?,?) '
                'ON CONFLICT(item_id) DO NOTHING', rows)
            self.migrated = len(rows)
        try:
            legacy.rename(mark)
        except Exception:
            pass

    # ---------- 读 ----------
    def lookup(self, item) -> list[str] | None:
        row = self.db.one('SELECT texts, src_hash FROM translations WHERE item_id=?', (item['id'],))
        if not row:
            return None
        stored_hash = row['src_hash'] or ''
        if stored_hash and stored_hash != src_hash(item['texts']):
            return None          # 原文变了，旧译文作废
        try:
            val = json.loads(row['texts'])
        except Exception:
            return None
        return val if isinstance(val, list) and val else None

    def get(self, iid: str) -> list[str] | None:
        row = self.db.one('SELECT texts FROM translations WHERE item_id=?', (iid,))
        if not row:
            return None
        try:
            return json.loads(row['texts'])
        except Exception:
            return None

    def __contains__(self, iid: str) -> bool:
        return self.db.scalar('SELECT COUNT(*) FROM translations WHERE item_id=?', (iid,)) > 0

    def __len__(self) -> int:
        return int(self.db.scalar('SELECT COUNT(*) FROM translations', ()))

    @property
    def data(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for row in self.db.query('SELECT item_id, texts FROM translations'):
            try:
                out[row['item_id']] = json.loads(row['texts'])
            except Exception:
                continue
        return out

    def coverage(self, items) -> dict:
        """批量计算 items 覆盖率：单次查询加载指纹，避免逐条 SELECT。"""
        total = len(items)
        if not total:
            return {'items': 0, 'translated': 0, 'percent': 0.0}
        cache: dict[str, tuple[str, bool]] = {}
        for row in self.db.query('SELECT item_id, src_hash, texts FROM translations'):
            txt = row['texts'] or ''
            has_val = bool(txt and txt != '[]' and txt != 'null')
            cache[row['item_id']] = (row['src_hash'] or '', has_val)
        hit = 0
        for it in items:
            rec = cache.get(it['id'])
            if not rec or not rec[1]:
                continue
            stored_hash = rec[0]
            if stored_hash and stored_hash != src_hash(it['texts']):
                continue
            hit += 1
        return {'items': total, 'translated': hit,
                'percent': round(100 * hit / total, 1) if total else 0.0}

    def provider_map(self) -> dict[str, str]:
        return {r['item_id']: (r['provider'] or '') for r in self.db.query('SELECT item_id, provider FROM translations')}

    # ---------- 写 ----------
    def put(self, iid: str, texts: list[str], src_texts: list[str] | None = None,
            provider: str = '', model: str = '', qa: dict | None = None,
            origin: str = 'llm') -> None:
        flags = None
        score = None
        if qa:
            score = qa.get('score')
            f = list(qa.get('fails') or []) + list(qa.get('warns') or [])
            flags = json.dumps(f, ensure_ascii=False) if f else None
        self.db.execute(
            'INSERT INTO translations(item_id,project_root,src_hash,texts,provider,model,ts,qa_score,qa_flags,origin) '
            'VALUES(?,?,?,?,?,?,?,?,?,?) '
            'ON CONFLICT(item_id) DO UPDATE SET texts=excluded.texts, src_hash=excluded.src_hash, '
            'provider=excluded.provider, model=excluded.model, ts=excluded.ts, '
            'qa_score=excluded.qa_score, qa_flags=excluded.qa_flags, origin=excluded.origin',
            (iid, self.project_root, src_hash(src_texts) if src_texts else '',
             json.dumps(texts, ensure_ascii=False), provider, model, time.time(), score, flags, origin))

    def bulk_put(self, mapping: dict[str, list[str]], origin: str = 'llm') -> None:
        for k, v in mapping.items():
            self.put(k, v, origin=origin)

    def close(self) -> None:
        """连接由 service 统一持有，这里不关。"""
        return
