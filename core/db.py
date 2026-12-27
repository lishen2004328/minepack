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
        for it in items:
            rows.append((
                it['id'], project_root, it['source'], it['ns'], it['key'], it['kind'],
                it.get('src_hash') or '', json.dumps(it['texts'], ensure_ascii=False),
                it.get('file') or '', now))
        self.executemany(
            'INSERT INTO items(id,project_root,source,ns,key,kind,src_hash,texts,file,updated) '
            'VALUES(?,?,?,?,?,?,?,?,?,?) '
            'ON CONFLICT(id) DO UPDATE SET project_root=excluded.project_root, texts=excluded.texts, '
            'src_hash=excluded.src_hash, file=excluded.file, updated=excluded.updated', rows)

    def stats(self, project_root: str | None = None) -> dict:
        where, args = ('WHERE project_root=?', (project_root,)) if project_root else ('', ())
        items = self.scalar(f'SELECT COUNT(*) FROM items {where}', args)
        # 按项目口径统计：同一个 item_id 可能被多个整合包复用（同 mod 同 key），
        # 所以「已译数」必须用 join 限定在本项目的 items 上，不能直接数 translations。
        if project_root:
            trans = self.scalar(
                'SELECT COUNT(*) FROM translations t JOIN items i ON i.id = t.item_id '
                'WHERE i.project_root=?', (project_root,))
            scored = self.one(
                'SELECT AVG(t.qa_score) a, '
                'SUM(CASE WHEN t.qa_flags IS NOT NULL AND t.qa_flags!="[]" THEN 1 ELSE 0 END) f '
                'FROM translations t JOIN items i ON i.id = t.item_id '
                'WHERE i.project_root=?', (project_root,))
        else:
            trans = self.scalar('SELECT COUNT(*) FROM translations', ())
            scored = self.one('SELECT AVG(qa_score) a, '
                              'SUM(CASE WHEN qa_flags IS NOT NULL AND qa_flags!="[]" THEN 1 ELSE 0 END) f '
                              'FROM translations')
        by_source = self.query(
            f'SELECT source, COUNT(*) c FROM items {where} GROUP BY source', args)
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
            items = self.scalar('SELECT COUNT(*) FROM items WHERE project_root=?', (root,))
            trans = self.scalar(
                'SELECT COUNT(*) FROM translations t JOIN items i ON i.id = t.item_id '
                'WHERE i.project_root=?', (root,))
            scored = self.one(
                'SELECT AVG(t.qa_score) a, '
                'SUM(CASE WHEN t.qa_flags IS NOT NULL AND t.qa_flags!="[]" THEN 1 ELSE 0 END) f '
                'FROM translations t JOIN items i ON i.id = t.item_id '
                'WHERE i.project_root=?', (root,))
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
        cur = self.execute('DELETE FROM projects WHERE root=?', (root,))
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
            self.conn.execute('UPDATE items SET project_root=? WHERE project_root=?', (new_root, old_root))
            self.conn.execute('UPDATE translations SET project_root=? WHERE project_root=?', (new_root, old_root))
            self.conn.execute('UPDATE jobs SET path=? WHERE path=?', (new_root, old_root))
            if new_root != old_root:
                self.conn.execute('DELETE FROM projects WHERE root=?', (old_root,))
            self.conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self.conn.close()
            except Exception:
                pass
