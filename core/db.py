"""SQLite 存储层：项目 / 条目 / 译文 / 任务，全部落一个库，零依赖（标准库 sqlite3）。

为什么不用 JSONL 了：
- 需要按包、按命名空间、按状态查询，JSONL 只能全量载入；
- 需要「同一模组同一键跨整合包复用译文」，必须能按 id 索引；
- 需要保存质检分数和问题标记，供复核；
- 进程重启后任务状态要能恢复。
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(
  root TEXT PRIMARY KEY,
  name TEXT,
  created REAL,
  last_scan REAL
);

CREATE TABLE IF NOT EXISTS items(
  id TEXT PRIMARY KEY,
  project_root TEXT,
  source TEXT,
  ns TEXT,
  key TEXT,
  kind TEXT,
  src_hash TEXT,
  texts TEXT,
  file TEXT,
  updated REAL
);
CREATE INDEX IF NOT EXISTS idx_items_proj ON items(project_root);

CREATE TABLE IF NOT EXISTS project_items(
  project_root TEXT NOT NULL,
  item_id TEXT NOT NULL,
  PRIMARY KEY(project_root, item_id)
);
CREATE INDEX IF NOT EXISTS idx_pi_item ON project_items(item_id);

CREATE TABLE IF NOT EXISTS translations(
  item_id TEXT PRIMARY KEY,
  project_root TEXT,
  src_hash TEXT,
  texts TEXT,
  provider TEXT,
  model TEXT,
  ts REAL,
  qa_score REAL,
  qa_flags TEXT,
  origin TEXT DEFAULT 'llm'
);

CREATE TABLE IF NOT EXISTS jobs(
  id TEXT PRIMARY KEY,
  kind TEXT,
  path TEXT,
  state TEXT,
  total INTEGER,
  done INTEGER,
  failed INTEGER,
  chars_total INTEGER,
  chars_done INTEGER,
  message TEXT,
  created REAL,
  finished REAL,
  result TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created DESC);

CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS translation_history(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id TEXT NOT NULL,
  texts TEXT,
  provider TEXT,
  model TEXT,
  origin TEXT,
  qa_score REAL,
  qa_flags TEXT,
  ts REAL
);
CREATE INDEX IF NOT EXISTS idx_th_item ON translation_history(item_id, id DESC);
"""


class DB:
    """一个连接 + 一把锁。sqlite 的写本身要串行，锁是必要的，不是退化。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30.0)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute('PRAGMA journal_mode=WAL')
            self.conn.execute('PRAGMA synchronous=NORMAL')
            self.conn.executescript(SCHEMA)
            # 历史库回填关联表，确保每个整合包独立统计不互抢共享键
            self.conn.execute(
                "INSERT OR IGNORE INTO project_items(project_root, item_id) "
                "SELECT project_root, id FROM items WHERE project_root IS NOT NULL AND project_root != ''"
            )
            self.conn.commit()

    # ---- 基础操作 ----
    def execute(self, sql: str, args=()):
        with self._lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur

    def executemany(self, sql: str, seq):
        with self._lock:
            cur = self.conn.executemany(sql, seq)
            self.conn.commit()
            return cur

    def query(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self.conn.execute(sql, args).fetchall())

    def one(self, sql: str, args=()):
        rows = self.query(sql, args)
        return rows[0] if rows else None

    def scalar(self, sql: str, args=(), default=0):
        row = self.one(sql, args)
        if row is None:
            return default
        val = row[0]
        return default if val is None else val

    # ---- 便捷 ----
    def meta_get(self, key: str, default=None):
        row = self.one('SELECT value FROM meta WHERE key=?', (key,))
        return row['value'] if row else default

    def meta_set(self, key: str, value: str) -> None:
        self.execute('INSERT INTO meta(key,value) VALUES(?,?) '
                     'ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, str(value)))

    def touch_project(self, root: str, name: str = '') -> None:
        import time
        now = time.time()
        self.execute(
            'INSERT INTO projects(root,name,created,last_scan) VALUES(?,?,?,?) '
            'ON CONFLICT(root) DO UPDATE SET name=excluded.name, last_scan=excluded.last_scan',
            (root, name or Path(root).name, now, now))

    def upsert_items(self, project_root: str, items) -> None:
        import time
        now = time.time()
        rows = []
        links = []
        for it in items:
            rows.append((
                it['id'], project_root, it['source'], it['ns'], it['key'], it['kind'],
                it.get('src_hash') or '', json.dumps(it['texts'], ensure_ascii=False),
                it.get('file') or '', now))
            links.append((project_root, it['id']))
        with self._lock:
            self.conn.executemany(
                'INSERT INTO items(id,project_root,source,ns,key,kind,src_hash,texts,file,updated) '
                'VALUES(?,?,?,?,?,?,?,?,?,?) '
                'ON CONFLICT(id) DO UPDATE SET project_root=excluded.project_root, texts=excluded.texts, '
                'src_hash=excluded.src_hash, file=excluded.file, updated=excluded.updated', rows)
            self.conn.executemany(
                'INSERT OR IGNORE INTO project_items(project_root, item_id) VALUES(?,?)', links)
            self.conn.commit()

    def stats(self, project_root: str | None = None) -> dict:
        if project_root:
            items = self.scalar(
                'SELECT COUNT(*) FROM project_items WHERE project_root=?', (project_root,))
            trans = self.scalar(
                'SELECT COUNT(*) FROM translations t JOIN project_items pi ON pi.item_id = t.item_id '
                'WHERE pi.project_root=?', (project_root,))
            scored = self.one(
                'SELECT AVG(t.qa_score) a, '
                'SUM(CASE WHEN t.qa_flags IS NOT NULL AND t.qa_flags!="[]" THEN 1 ELSE 0 END) f '
                'FROM translations t JOIN project_items pi ON pi.item_id = t.item_id '
                'WHERE pi.project_root=?', (project_root,))
            by_source = self.query(
                'SELECT i.source, COUNT(*) c FROM items i JOIN project_items pi ON pi.item_id = i.id '
                'WHERE pi.project_root=? GROUP BY i.source', (project_root,))
        else:
            items = self.scalar('SELECT COUNT(*) FROM items', ())
            trans = self.scalar('SELECT COUNT(*) FROM translations', ())
            scored = self.one('SELECT AVG(qa_score) a, '
                              'SUM(CASE WHEN qa_flags IS NOT NULL AND qa_flags!="[]" THEN 1 ELSE 0 END) f '
                              'FROM translations')
            by_source = self.query('SELECT source, COUNT(*) c FROM items GROUP BY source', ())
        return {
            'items': items,
            'translations': trans or 0,
            'by_source': {r['source']: r['c'] for r in by_source},
            'avg_qa': round(scored['a'], 1) if scored and scored['a'] is not None else None,
            'flagged': (scored['f'] or 0) if scored else 0,
        }

    def list_projects(self) -> list[dict]:
        rows = self.query(
            'SELECT root, name, created, last_scan FROM projects ORDER BY COALESCE(last_scan, created, 0) DESC'
        )
        out = []
        for r in rows:
            root = r['root']
            items = self.scalar('SELECT COUNT(*) FROM project_items WHERE project_root=?', (root,))
            trans = self.scalar(
                'SELECT COUNT(*) FROM translations t JOIN project_items pi ON pi.item_id = t.item_id '
                'WHERE pi.project_root=?', (root,))
            scored = self.one(
                'SELECT AVG(t.qa_score) a, '
                'SUM(CASE WHEN t.qa_flags IS NOT NULL AND t.qa_flags!="[]" THEN 1 ELSE 0 END) f '
                'FROM translations t JOIN project_items pi ON pi.item_id = t.item_id '
                'WHERE pi.project_root=?', (root,))
            jobs_count = self.scalar('SELECT COUNT(*) FROM jobs WHERE path=?', (root,))
            last_row = self.one(
                'SELECT id, kind, state, total, done, failed, chars_total, chars_done, '
                'message, created, finished FROM jobs WHERE path=? ORDER BY created DESC LIMIT 1',
                (root,))
            last_job = dict(last_row) if last_row else None
            if last_job:
                tot = last_job['total'] or 0
                dn = last_job['done'] or 0
                last_job['percent'] = round(100 * dn / tot, 1) if tot else 0.0
                last_job['elapsed'] = round((last_job['finished'] or last_job['created'] or 0) - (last_job['created'] or 0), 1)
            out.append({
                'root': root,
                'name': r['name'] or Path(root).name,
                'created': r['created'] or 0.0,
                'last_scan': r['last_scan'] or 0.0,
                'items': int(items or 0),
                'translated': int(trans or 0),
                'avg_qa': round(scored['a'], 1) if scored and scored['a'] is not None else None,
                'flagged': int((scored['f'] or 0) if scored else 0),
                'jobs_count': int(jobs_count or 0),
                'last_job': last_job,
            })
        return out

    def delete_project(self, root: str) -> int:
        with self._lock:
            self.conn.execute('DELETE FROM project_items WHERE project_root=?', (root,))
            cur = self.conn.execute('DELETE FROM projects WHERE root=?', (root,))
            self.conn.commit()
            return cur.rowcount or 0

    def relocate_project(self, old_root: str, new_root: str, name: str = '') -> None:
        import time
        new_name = name or Path(new_root).name
        now = time.time()
        with self._lock:
            self.conn.execute(
                'INSERT INTO projects(root,name,created,last_scan) VALUES(?,?,?,?) '
                'ON CONFLICT(root) DO UPDATE SET name=excluded.name, last_scan=excluded.last_scan',
                (new_root, new_name, now, now))
            self.conn.execute(
                'INSERT OR IGNORE INTO project_items(project_root, item_id) '
                'SELECT ?, item_id FROM project_items WHERE project_root=?',
                (new_root, old_root))
            self.conn.execute('DELETE FROM project_items WHERE project_root=?', (old_root,))
            self.conn.execute('UPDATE items SET project_root=? WHERE project_root=?', (new_root, old_root))
            self.conn.execute('UPDATE translations SET project_root=? WHERE project_root=?', (new_root, old_root))
            self.conn.execute('UPDATE jobs SET path=? WHERE path=?', (new_root, old_root))
            if new_root != old_root:
                self.conn.execute('DELETE FROM projects WHERE root=?', (old_root,))
            self.conn.commit()

    def _build_review_where(self, project_root: str | None = None, only_flagged: bool = False,
                            flag: str | None = None, origin: str | None = None,
                            provider: str | None = None, q: str | None = None,
                            source: str | None = None, bucket: str | None = None,
                            chapter: str | None = None):
        clauses = []
        args = []
        joins = 'FROM translations t LEFT JOIN items i ON i.id = t.item_id'
        if project_root:
            joins += ' JOIN project_items pi ON pi.item_id = t.item_id'
            clauses.append('pi.project_root = ?')
            args.append(project_root)
        if bucket == 'issues':
            clauses.append('(t.qa_flags IS NOT NULL AND t.qa_flags != "[]" AND t.origin != "kept")')
        elif bucket == 'kept':
            clauses.append('t.origin = "kept"')
        elif bucket == 'manual':
            clauses.append('t.origin = "manual"')
        elif only_flagged:
            clauses.append('(t.qa_flags IS NOT NULL AND t.qa_flags != "[]")')
        if flag:
            clauses.append('t.qa_flags LIKE ?')
            args.append(f'%{flag}%')
        if origin:
            clauses.append('t.origin = ?')
            args.append(origin)
        if provider:
            clauses.append('t.provider = ?')
            args.append(provider)
        if source:
            clauses.append('i.source = ?')
            args.append(source)
        if chapter:
            clauses.append('i.file LIKE ?')
            args.append(f'%{chapter}%')
        if q:
            like = f'%{q}%'
            clauses.append('(i.key LIKE ? OR i.ns LIKE ? OR i.texts LIKE ? OR t.texts LIKE ?)')
            args.extend([like, like, like, like])
        where = (' WHERE ' + ' AND '.join(clauses)) if clauses else ''
        return joins, where, args

    def list_quest_chapters(self, project_root: str | None = None) -> list[str]:
        if project_root:
            rows = self.query(
                "SELECT DISTINCT i.file FROM items i JOIN project_items pi ON pi.item_id = i.id "
                "WHERE pi.project_root=? AND i.source='quests' AND i.file IS NOT NULL AND i.file!='' ORDER BY i.file",
                (project_root,))
        else:
            rows = self.query(
                "SELECT DISTINCT file FROM items WHERE source='quests' AND file IS NOT NULL AND file!='' ORDER BY file"
            )
        return [r['file'] for r in rows]

    def record_history(self, item_id: str) -> None:
        row = self.one(
            'SELECT item_id, texts, provider, model, origin, qa_score, qa_flags, ts '
            'FROM translations WHERE item_id=?', (item_id,))
        if not row:
            return
        self.execute(
            'INSERT INTO translation_history(item_id,texts,provider,model,origin,qa_score,qa_flags,ts) '
            'VALUES(?,?,?,?,?,?,?,?)',
            (row['item_id'], row['texts'], row['provider'], row['model'],
             row['origin'], row['qa_score'], row['qa_flags'], row['ts']))

    def pop_history(self, item_id: str) -> dict | None:
        import time
        row = self.one(
            'SELECT id, texts, provider, model, origin, qa_score, qa_flags '
            'FROM translation_history WHERE item_id=? ORDER BY id DESC LIMIT 1', (item_id,))
        if not row:
            return None
        with self._lock:
            self.conn.execute(
                'UPDATE translations SET texts=?, provider=?, model=?, origin=?, qa_score=?, qa_flags=?, ts=? '
                'WHERE item_id=?',
                (row['texts'], row['provider'], row['model'], row['origin'],
                 row['qa_score'], row['qa_flags'], time.time(), item_id))
            self.conn.execute('DELETE FROM translation_history WHERE id=?', (row['id'],))
            self.conn.commit()
        try:
            dst = json.loads(row['texts']) if row['texts'] else []
            flags = json.loads(row['qa_flags']) if row['qa_flags'] else []
        except Exception:
            dst, flags = [], []
        return {
            'id': item_id, 'dst_texts': dst, 'provider': row['provider'] or '',
            'origin': row['origin'] or 'llm', 'qa_score': row['qa_score'], 'qa_flags': flags,
        }

    def history_count_map(self, item_ids: list[str]) -> dict[str, int]:
        if not item_ids:
            return {}
        marks = ','.join('?' for _ in item_ids)
        rows = self.query(
            f'SELECT item_id, COUNT(*) c FROM translation_history WHERE item_id IN ({marks}) GROUP BY item_id',
            tuple(item_ids))
        return {r['item_id']: int(r['c']) for r in rows}

    def review_counts(self, project_root: str | None = None) -> dict:
        if project_root:
            row = self.one(
                'SELECT COUNT(*) total, '
                'SUM(CASE WHEN t.qa_flags IS NOT NULL AND t.qa_flags!="[]" AND t.origin!="kept" THEN 1 ELSE 0 END) issues, '
                'SUM(CASE WHEN t.origin="kept" THEN 1 ELSE 0 END) kept, '
                'SUM(CASE WHEN t.origin="manual" THEN 1 ELSE 0 END) manual '
                'FROM translations t JOIN project_items pi ON pi.item_id = t.item_id '
                'WHERE pi.project_root=?', (project_root,))
        else:
            row = self.one(
                'SELECT COUNT(*) total, '
                'SUM(CASE WHEN qa_flags IS NOT NULL AND qa_flags!="[]" AND origin!="kept" THEN 1 ELSE 0 END) issues, '
                'SUM(CASE WHEN origin="kept" THEN 1 ELSE 0 END) kept, '
                'SUM(CASE WHEN origin="manual" THEN 1 ELSE 0 END) manual '
                'FROM translations')
        return {
            'total': int((row['total'] or 0) if row else 0),
            'issues': int((row['issues'] or 0) if row else 0),
            'kept': int((row['kept'] or 0) if row else 0),
            'manual': int((row['manual'] or 0) if row else 0),
        }

    def query_translations(self, project_root: str | None = None, only_flagged: bool = False,
                           flag: str | None = None, origin: str | None = None,
                           provider: str | None = None, q: str | None = None,
                           source: str | None = None, bucket: str | None = None,
                           chapter: str | None = None,
                           limit: int = 50, offset: int = 0) -> tuple[int, list[dict]]:
        joins, where, args = self._build_review_where(
            project_root=project_root, only_flagged=only_flagged, flag=flag,
            origin=origin, provider=provider, q=q, source=source, bucket=bucket, chapter=chapter)
        total = int(self.scalar(f'SELECT COUNT(*) {joins}{where}', tuple(args)))
        sql = (
            'SELECT t.item_id, t.texts AS dst_texts, t.provider, t.model, t.ts, t.qa_score, '
            't.qa_flags, t.origin, i.source, i.ns, i.key, i.kind, i.texts AS src_texts, i.file '
            f'{joins}{where} '
            'ORDER BY (CASE WHEN t.qa_flags IS NOT NULL AND t.qa_flags != "[]" THEN 0 ELSE 1 END), '
            'COALESCE(t.qa_score, 100) ASC, t.ts DESC LIMIT ? OFFSET ?'
        )
        rows = self.query(sql, tuple(args) + (max(1, min(200, int(limit))), max(0, int(offset))))
        out = []
        for r in rows:
            try:
                src = json.loads(r['src_texts']) if r['src_texts'] else []
            except Exception:
                src = []
            try:
                dst = json.loads(r['dst_texts']) if r['dst_texts'] else []
            except Exception:
                dst = []
            try:
                flags = json.loads(r['qa_flags']) if r['qa_flags'] else []
            except Exception:
                flags = []
            out.append({
                'id': r['item_id'],
                'source': r['source'] or '',
                'ns': r['ns'] or '',
                'key': r['key'] or r['item_id'],
                'kind': r['kind'] or '',
                'file': r['file'] or '',
                'src_texts': src,
                'dst_texts': dst,
                'provider': r['provider'] or '',
                'model': r['model'] or '',
                'ts': r['ts'] or 0.0,
                'qa_score': r['qa_score'],
                'qa_flags': flags,
                'origin': r['origin'] or 'llm',
            })
        return total, out

    def confirm_translations(self, item_ids: list[str]) -> int:
        import time
        clean = [str(i).strip() for i in (item_ids or []) if str(i).strip()]
        if not clean:
            return 0
        now = time.time()
        with self._lock:
            cur = self.conn.executemany(
                "UPDATE translations SET qa_score=100.0, qa_flags=NULL, origin='manual', ts=? WHERE item_id=?",
                [(now, iid) for iid in clean])
            self.conn.commit()
            return cur.rowcount or len(clean)

    def get_item_for_retranslate(self, item_id: str) -> dict | None:
        r = self.one('SELECT id, source, ns, key, kind, texts, file FROM items WHERE id=?', (item_id,))
        if not r:
            return None
        try:
            texts = json.loads(r['texts']) if r['texts'] else []
        except Exception:
            texts = []
        return {
            'id': r['id'], 'source': r['source'] or '', 'ns': r['ns'] or '',
            'key': r['key'] or '', 'kind': r['kind'] or '', 'texts': texts, 'file': r['file'] or '',
        }

    def export_translations(self, project_root: str | None = None) -> list[dict]:
        _, rows = self.query_translations(project_root=project_root, limit=200, offset=0)
        # Full export without 200 cap
        joins, where, args = self._build_review_where(project_root=project_root)
        sql = (
            'SELECT t.item_id, t.src_hash, t.texts AS dst_texts, t.provider, t.model, t.qa_score, '
            't.qa_flags, t.origin, i.source, i.ns, i.key, i.kind, i.texts AS src_texts '
            f'{joins}{where}'
        )
        out = []
        for r in self.query(sql, tuple(args)):
            try:
                src = json.loads(r['src_texts']) if r['src_texts'] else []
                dst = json.loads(r['dst_texts']) if r['dst_texts'] else []
                flags = json.loads(r['qa_flags']) if r['qa_flags'] else []
            except Exception:
                continue
            out.append({
                'id': r['item_id'], 'source': r['source'] or '', 'ns': r['ns'] or '',
                'key': r['key'] or '', 'kind': r['kind'] or '',
                'src_texts': src, 'dst_texts': dst, 'src_hash': r['src_hash'] or '',
                'provider': r['provider'] or '', 'model': r['model'] or '',
                'qa_score': r['qa_score'], 'qa_flags': flags, 'origin': r['origin'] or 'llm',
            })
        return out

    def close(self) -> None:
        with self._lock:
            try:
                self.conn.close()
            except Exception:
                pass
