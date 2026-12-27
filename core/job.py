"""任务编排：后台线程跑翻译，事件队列推 SSE，状态落 SQLite，带质检重试。

状态机：pending → running → done | error | stopped
进程被杀：下次启动把残留的 running/pending 标成 interrupted（译文不丢，重跑即可续）。
"""
from __future__ import annotations

import json
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from queue import Queue, Empty

from . import llm, validate
from .db import DB
from .store import TranslationStore, pack_key

__all__ = ['Job', 'JobManager', 'start_translate', 'drain', 'pack_key']


@dataclass
class Job:
    id: str
    kind: str
    path: str
    state: str = 'pending'          # pending | running | done | error | stopped | interrupted
    total: int = 0
    done: int = 0
    failed: int = 0
    chars_total: int = 0
    chars_done: int = 0
    message: str = ''
    created: float = field(default_factory=time.time)
    finished: float = 0.0
    events: Queue = field(default_factory=Queue, repr=False)
    cancel: threading.Event = field(default_factory=threading.Event, repr=False)
    result: dict = field(default_factory=dict)
    last_save: float = field(default=0.0, repr=False)

    def emit(self, event: dict) -> None:
        self.events.put(event)

    def snapshot(self) -> dict:
        if self.finished:
            elapsed = round(max(0.0, self.finished - self.created), 1)
        elif self.state in ('pending', 'running'):
            elapsed = round(max(0.0, time.time() - self.created), 1)
        else:
            elapsed = None
        return {
            'id': self.id, 'kind': self.kind, 'path': self.path, 'state': self.state,
            'total': self.total, 'done': self.done, 'failed': self.failed,
            'chars_total': self.chars_total, 'chars_done': self.chars_done,
            'percent': round(100 * self.done / self.total, 1) if self.total else 0.0,
            'message': self.message,
            'created': self.created, 'finished': self.finished or 0.0,
            'elapsed': elapsed,
            'result': self.result,
        }


class JobManager:
    def __init__(self, data_dir: Path | None = None, db: DB | None = None,
                 glossary: validate.Glossary | None = None):
        self.data_dir = Path(data_dir) if data_dir else None
        self.db = db
        self.glossary = glossary or validate.Glossary({})
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        if self.db:
            self.db.execute("UPDATE jobs SET state='interrupted', message='进程退出，任务中断' "
                            "WHERE state IN ('pending','running')")

    # ---------- 生命周期 ----------
    def create(self, kind: str, path: str) -> Job:
        job = Job(id=uuid.uuid4().hex[:12], kind=kind, path=path)
        with self._lock:
            self.jobs[job.id] = job
        self.persist(job, force=True)
        return job

    def get(self, jid: str) -> Job | None:
        job = self.jobs.get(jid)
        if job:
            return job
        if not self.db:
            return None
        row = self.db.one('SELECT * FROM jobs WHERE id=?', (jid,))
        if not row:
            return None
        return Job(
            id=row['id'], kind=row['kind'], path=row['path'], state=row['state'],
            total=row['total'] or 0, done=row['done'] or 0, failed=row['failed'] or 0,
            chars_total=row['chars_total'] or 0, chars_done=row['chars_done'] or 0,
            message=row['message'] or '', created=row['created'] or 0.0,
            finished=row['finished'] or 0.0,
            result=json.loads(row['result']) if row['result'] else {})

    def list(self, limit: int = 50) -> list[dict]:
        live = [j.snapshot() for j in self.jobs.values()]
        if not self.db:
            return sorted(live, key=lambda x: x['created'], reverse=True)[:limit]
        rows = self.db.query('SELECT * FROM jobs ORDER BY created DESC LIMIT ?', (limit,))
        out, seen = [], set()
        for r in rows:
            seen.add(r['id'])
            job = self.jobs.get(r['id'])
            if job:
                out.append(job.snapshot())
            else:
                st = r['state']
                created = r['created'] or 0.0
                finished = r['finished'] or 0.0
                if finished and created:
                    elapsed = round(max(0.0, finished - created), 1)
                elif st in ('pending', 'running') and created:
                    elapsed = round(max(0.0, time.time() - created), 1)
                else:
                    elapsed = None
                out.append({'id': r['id'], 'kind': r['kind'], 'path': r['path'], 'state': st,
                            'total': r['total'] or 0, 'done': r['done'] or 0, 'failed': r['failed'] or 0,
                            'chars_total': r['chars_total'] or 0, 'chars_done': r['chars_done'] or 0,
                            'percent': round(100 * (r['done'] or 0) / r['total'], 1) if r['total'] else 0.0,
                            'message': r['message'] or '',
                            'created': created, 'finished': finished,
                            'elapsed': elapsed,
                            'result': json.loads(r['result']) if r['result'] else {}})
        for j in live:
            if j['id'] not in seen:
                out.append(j)
        return out[:limit]

    def persist(self, job: Job, force: bool = False) -> None:
        if not self.db:
            return
        now = time.time()
        if not force and now - job.last_save < 1.5:
            return
        job.last_save = now
        self.db.execute(
            'INSERT INTO jobs(id,kind,path,state,total,done,failed,chars_total,chars_done,message,created,finished,result) '
            'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) '
            'ON CONFLICT(id) DO UPDATE SET state=excluded.state, total=excluded.total, done=excluded.done, '
            'failed=excluded.failed, chars_total=excluded.chars_total, chars_done=excluded.chars_done, '
            'message=excluded.message, finished=excluded.finished, result=excluded.result',
            (job.id, job.kind, job.path, job.state, job.total, job.done, job.failed,
             job.chars_total, job.chars_done, job.message, job.created, job.finished,
             json.dumps(job.result, ensure_ascii=False)))

    def store_for(self, path: str) -> TranslationStore:
        if not self.db:
            raise RuntimeError('JobManager 没有 DB，无法提供译文仓库')
        return TranslationStore(self.db, path, legacy_base=self.data_dir)


def start_translate(mgr: JobManager, path: str, items: list, cfg: llm.LLMConfig,
                    limit: int = 0, retranslate: bool = False,
                    upgrade_from: str = '', meta: dict | None = None) -> Job:
    job = mgr.create('translate', path)
    head = items[:limit] if limit else items
    job.total = len(head)
    job.chars_total = sum(sum(len(t) for t in it['texts']) for it in head)
    if meta:
        job.result = {'meta': dict(meta)}
    mgr.persist(job, force=True)
    t = threading.Thread(target=_run_translate,
                         args=(mgr, job, items, cfg, limit, retranslate, upgrade_from, meta), daemon=True)
    t.start()
    return job


def _fix_terms(cfg, glossary: validate.Glossary, texts: list[str]) -> list[str]:
    """机器翻译通道（必应 / Edge）不懂模组专名，落库前用术语表做整词替换。"""
    if getattr(cfg, 'provider', '') not in ('bing', 'edge') or not texts:
        return texts
    return [glossary.apply(t) for t in texts]


def _qa_apply(glossary: validate.Glossary, it, texts: list[str]) -> tuple[dict, bool]:
    qa = validate.check_item(list(it['texts']), texts)
    extra = []
    for src, dst in zip(it['texts'], texts):
        extra.extend(glossary.check(src, dst))
    if extra:
        qa.warns.extend(dict.fromkeys(extra))
        qa.score = max(0.0, qa.score - 5 * len(set(extra)))
    return qa.as_dict(), qa.ok


def _kept_original(it, texts: list[str]) -> bool:
    """译文去空白后与原文逐段相同？

    这类条目多半是格式占位符、数学符号、Java 方法名、纯缩进模板（` %s`、`  - %s`、`≥ %s`、
    `floorDiv`、`min`），本来就没有可翻译的内容。质检的 check_text 会先 strip 再比，
    判成 untranslated；若直接丢弃就会无限重试、永远不落库。
    所以：先让它重试一次，仍然相同就当「保留原文」落库，标记 origin='kept' 便于日后复查。
    落库时存**原文**（不是被翻译服务 strip 过的译文），缩进/前后空格才不会丢。
    """
    return all((a or '').strip() == (b or '').strip() for a, b in zip(it['texts'], texts))


def _run_translate(mgr: JobManager, job: Job, items: list, cfg: llm.LLMConfig,
                   limit: int, retranslate: bool, upgrade_from: str = '',
                   meta: dict | None = None) -> None:
    store = mgr.store_for(job.path)
    job.state = 'running'
    job.message = '准备中'
    job.emit({'type': 'state', **job.snapshot()})
    mgr.persist(job, force=True)

    errors: list[str] = []
    qa_failures: list[dict] = []

    def handle_error(iid: str, msg: str) -> None:
        errors.append(f'{iid}: {msg}')

    try:
        head = items[:limit] if limit else list(items)
        if retranslate:
            pending = head
        elif upgrade_from:
            pmap = store.provider_map()
            pending = [it for it in head if store.lookup(it) is None or pmap.get(it['id']) == upgrade_from]
        else:
            pending = [it for it in head if store.lookup(it) is None]
        skipped_cached = len(head) - len(pending)
        sample_keys = [f"{it.get('ns', '')}:{it.get('key', it['id'])}" if it.get('ns') else str(it.get('key', it['id'])) for it in pending[:8]]
        job.result = {
            **(job.result or {}),
            'skipped_cached': skipped_cached,
            'sample_keys': sample_keys,
            'meta': {
                **(meta or {}),
                'provider': cfg.provider,
                'model': cfg.model,
                'limit': limit,
                'retranslate': retranslate,
                'upgrade_from': upgrade_from,
            },
        }
        job.total = len(pending)
        job.chars_total = sum(sum(len(t) for t in it['texts']) for it in pending)
        job.message = f'待翻 {len(pending)} 条' + (f'（跳过已有 {skipped_cached}）' if skipped_cached else '')
        job.emit({'type': 'state', **job.snapshot()})
        mgr.persist(job, force=True)

        batches = llm.make_batches(pending, cfg.batch_chars, cfg.batch_items)
        retry: list = []
        tried_original: set[str] = set()   # 已经见过「译文==原文」一次的条目

        def consume(batch, mapping) -> None:
            got = 0
            for it in batch:
                texts = mapping.get(it['id'])
                if not texts:
                    continue
                texts = _fix_terms(cfg, mgr.glossary, texts)
                qa, ok = _qa_apply(mgr.glossary, it, texts)
                if not ok:
                    # 占位符/符号/方法名这类本来无需翻译，重试一次仍相同就原样收下
                    if _kept_original(it, texts) and it['id'] in tried_original:
                        store.put(it['id'], list(it['texts']), src_texts=list(it['texts']),
                                  provider=cfg.provider, model=cfg.model, qa=qa, origin='kept')
                        job.done += 1
                        job.chars_done += sum(len(t) for t in it['texts'])
                        got += 1
                        continue
                    if _kept_original(it, texts):
                        tried_original.add(it['id'])
                    retry.append(it)
                    continue
                store.put(it['id'], texts, src_texts=list(it['texts']),
                          provider=cfg.provider, model=cfg.model, qa=qa)
                job.done += 1
                job.chars_done += sum(len(t) for t in it['texts'])
                got += 1
            if got:
                job.emit({'type': 'progress', **job.snapshot()})
                mgr.persist(job)

        with ThreadPoolExecutor(max_workers=max(1, cfg.concurrency)) as pool:
            futures = {pool.submit(llm.translate_batch, cfg, b, handle_error): b for b in batches}
            for fut in as_completed(futures):
                if job.cancel.is_set():
                    for pending_fut in futures:
                        pending_fut.cancel()
                    break
                batch = futures[fut]
                try:
                    consume(batch, fut.result())
                except Exception as exc:
                    errors.append(str(exc))

        # ---- 质检不通过的批量重试一轮（按批而不是逐条，否则 1000+ 条要发 1000+ 请求）----
        if retry and not job.cancel.is_set():
            job.message = f'质检重试 {len(retry)} 条'
            job.emit({'type': 'state', **job.snapshot()})
            mgr.persist(job, force=True)
            retry_batches = llm.make_batches(retry, cfg.batch_chars, cfg.batch_items)
            with ThreadPoolExecutor(max_workers=max(1, min(cfg.concurrency, 4))) as pool:
                futures = {pool.submit(llm.translate_batch, cfg, b, handle_error): b
                           for b in retry_batches}
                for fut in as_completed(futures):
                    if job.cancel.is_set():
                        for pending_fut in futures:
                            pending_fut.cancel()
                        break
                    batch = futures[fut]
                    try:
                        mapping = fut.result()
                    except Exception as exc:
                        errors.append(str(exc))
                        continue
                    for it in batch:
                        texts = mapping.get(it['id'])
                        if not texts:
                            job.failed += 1
                            qa_failures.append({'id': it['id'], 'key': it['key'],
                                                'reason': 'no_result'})
                            continue
                        texts = _fix_terms(cfg, mgr.glossary, texts)
                        qa, ok = _qa_apply(mgr.glossary, it, texts)
                        if ok or _kept_original(it, texts):
                            # 重试后仍与原文相同 → 认定本体无可译内容，保留**原文**落库
                            origin = 'llm' if ok else 'kept'
                            saved = texts if ok else list(it['texts'])
                            store.put(it['id'], saved, src_texts=list(it['texts']),
                                      provider=cfg.provider, model=cfg.model, qa=qa,
                                      origin=origin)
                            job.done += 1
                            job.chars_done += sum(len(t) for t in it['texts'])
                        else:
                            job.failed += 1
                            qa_failures.append({'id': it['id'], 'key': it['key'],
                                                'reason': ';'.join(qa['fails']) or 'qa',
                                                'flags': qa['warns'][:6]})
                    job.emit({'type': 'progress', **job.snapshot()})
                    mgr.persist(job)

        job.result = {
            **(job.result or {}),
            'translated': job.done,
            'failed': job.failed,
            'skipped_cached': skipped_cached,
            'sample_keys': sample_keys,
            'errors': errors[:20],
            'qa_failures': qa_failures[:50],
            'store': str(store.path),
        }
        if job.cancel.is_set():
            job.state = 'stopped'
            job.message = f'已停止，本轮写入 {job.done} 条，进度已保存'
        else:
            job.state = 'done'
            job.message = f'完成 {job.done} 条' + (f'，失败 {job.failed} 条' if job.failed else '')
    except Exception:
        job.state = 'error'
        job.message = traceback.format_exc(limit=3)
    finally:
        job.finished = time.time()
        mgr.persist(job, force=True)
        job.emit({'type': 'final', **job.snapshot()})


def drain(job: Job, timeout: float = 0.0) -> list[dict]:
    out: list[dict] = []
    while True:
        try:
            out.append(job.events.get(timeout=timeout))
            timeout = 0
        except Empty:
            break
    return out
