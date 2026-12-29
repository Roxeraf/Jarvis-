"""SQLite ledger for what Hermes does not guarantee: durable acceptance, job evidence, client replay.

Hermes stays the owner of conversations, memory and agent runs. This file keeps the message outbox
(so an accepted request survives a restart of either side), external worker jobs and their evidence,
and an ordered event log that clients replay after a reconnect.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE conversations(
  id TEXT PRIMARY KEY, context TEXT NOT NULL, project TEXT, title TEXT NOT NULL,
  session_id TEXT NOT NULL UNIQUE, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE messages(
  id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id),
  kind TEXT NOT NULL, source TEXT NOT NULL, text TEXT NOT NULL, client_key TEXT NOT NULL,
  state TEXT NOT NULL, run_id TEXT, submitted_at REAL, reply TEXT, error TEXT, usage TEXT, runtime TEXT,
  heard_text TEXT, job_id TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL,
  UNIQUE(conversation_id, client_key));
CREATE INDEX messages_state ON messages(state);
CREATE TABLE jobs(
  id TEXT PRIMARY KEY, context TEXT NOT NULL, project TEXT NOT NULL, conversation_id TEXT,
  title TEXT NOT NULL, instructions TEXT NOT NULL, worker TEXT NOT NULL, reviewer TEXT NOT NULL,
  source TEXT NOT NULL, dedupe_key TEXT NOT NULL, fingerprint TEXT NOT NULL, state TEXT NOT NULL,
  outcome TEXT, attempt INTEGER NOT NULL DEFAULT 0, fix_round INTEGER NOT NULL DEFAULT 0,
  cancel_requested INTEGER NOT NULL DEFAULT 0, base_commit TEXT, result_commit TEXT, branch TEXT,
  tests_passed INTEGER, review_verdict TEXT, evaluation TEXT, worker_session TEXT, summary TEXT,
  pid INTEGER, pid_started REAL, kanban_id TEXT, kanban_synced TEXT, reported INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, finished_at REAL,
  UNIQUE(context, dedupe_key));
CREATE INDEX jobs_state ON jobs(state);
CREATE TABLE steers(
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL REFERENCES jobs(id), text TEXT NOT NULL,
  state TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE evidence(
  id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id), attempt INTEGER NOT NULL,
  kind TEXT NOT NULL, title TEXT NOT NULL, command TEXT, exit_code INTEGER, commit_ref TEXT,
  meta TEXT NOT NULL, content TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE approvals(
  id TEXT PRIMARY KEY, context TEXT NOT NULL, conversation_id TEXT, kind TEXT NOT NULL, ref TEXT NOT NULL,
  title TEXT NOT NULL, detail TEXT NOT NULL, payload TEXT NOT NULL, state TEXT NOT NULL,
  decided_by TEXT, created_at REAL NOT NULL, decided_at REAL, UNIQUE(kind, ref));
CREATE TABLE events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, context TEXT NOT NULL, conversation_id TEXT, job_id TEXT,
  kind TEXT NOT NULL, data TEXT NOT NULL, created_at REAL NOT NULL);
CREATE INDEX events_job ON events(job_id);
CREATE TABLE logins(
  id_sha256 TEXT PRIMARY KEY, client TEXT NOT NULL, expires_at REAL NOT NULL);
"""

ACTIVE_JOB_STATES = ("implementing", "testing", "reviewing", "evaluating")
FINAL_JOB_STATES = ("succeeded", "needs_attention", "failed", "cancelled")
JSON_COLUMNS = {"usage", "runtime", "meta", "payload", "data", "evaluation"}


class Conflict(Exception):
    """The same key was used for different content, or the record is in another state."""


class NotFound(Exception):
    pass


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


def fingerprint(*parts: str) -> str:
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()


def _decode(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(row)
    for key in JSON_COLUMNS & out.keys():
        if out[key]:
            out[key] = json.loads(out[key])
    return out


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._depth = 0
        self._pending: list[dict] = []
        self._listeners: set[Callable[[dict], None]] = set()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        path.chmod(0o600)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")  # an accepted request must survive power loss
        self._db.execute("PRAGMA foreign_keys=ON")
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            self._db.executescript(f"BEGIN;{SCHEMA}PRAGMA user_version={SCHEMA_VERSION};COMMIT;")
        elif version != SCHEMA_VERSION:
            raise RuntimeError(f"{path} uses schema {version}, this version needs {SCHEMA_VERSION}")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # -- plumbing ---------------------------------------------------------------------------------

    @contextmanager
    def tx(self):
        """One atomic change. Events written inside reach listeners only after the commit."""
        with self._lock:
            if self._depth == 0:
                self._db.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield self._db
            except BaseException:
                self._depth -= 1
                if self._depth == 0:
                    self._db.execute("ROLLBACK")
                    self._pending.clear()
                raise
            self._depth -= 1
            if self._depth == 0:
                self._db.execute("COMMIT")
                ready, self._pending = self._pending, []
                for event in ready:
                    self._notify(event)

    def _notify(self, event: dict) -> None:
        for listener in list(self._listeners):
            listener(event)

    def one(self, sql: str, *args: Any) -> dict | None:
        with self._lock:
            return _decode(self._db.execute(sql, args).fetchone())

    def all(self, sql: str, *args: Any) -> list[dict]:
        with self._lock:
            return [_decode(r) for r in self._db.execute(sql, args).fetchall()]

    def _update(self, table: str, row_id: str, fields: dict[str, Any]) -> None:
        fields = {k: json.dumps(v) if k in JSON_COLUMNS and v is not None else v for k, v in fields.items()}
        names = ", ".join(f"{k}=?" for k in fields)
        self._db.execute(f"UPDATE {table} SET {names} WHERE id=?", (*fields.values(), row_id))  # noqa: S608

    # -- events -----------------------------------------------------------------------------------

    def emit(
        self, context: str, kind: str, data: dict, *, conversation: str | None = None, job: str | None = None
    ) -> None:
        now = time.time()
        with self.tx() as db:
            cur = db.execute(
                "INSERT INTO events(context, conversation_id, job_id, kind, data, created_at) VALUES(?,?,?,?,?,?)",
                (context, conversation, job, kind, json.dumps(data), now),
            )
            self._pending.append(
                {
                    "id": cur.lastrowid,
                    "context": context,
                    "conversation_id": conversation,
                    "job_id": job,
                    "kind": kind,
                    "data": data,
                    "created_at": now,
                }
            )

    def broadcast(self, context: str, kind: str, data: dict, *, conversation: str | None = None) -> None:
        """A live-only event, such as a text delta. It is never stored and has no ID."""
        self._notify(
            {
                "id": None,
                "context": context,
                "conversation_id": conversation,
                "job_id": None,
                "kind": kind,
                "data": data,
                "created_at": time.time(),
            }
        )

    def last_event_id(self) -> int:
        return (self.one("SELECT MAX(id) AS n FROM events") or {}).get("n") or 0

    def events_after(self, after: int, contexts: Iterable[str], limit: int = 500) -> list[dict]:
        names = list(contexts)
        marks = ",".join("?" * len(names))
        return self.all(
            f"SELECT * FROM events WHERE id>? AND context IN ({marks}) ORDER BY id LIMIT ?",  # noqa: S608
            after,
            *names,
            limit,
        )

    def subscribe(self, listener: Callable[[dict], None]) -> Callable[[], None]:
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    # -- conversations and messages -----------------------------------------------------------------

    def create_conversation(self, context: str, title: str, project: str | None) -> dict:
        now, cid = time.time(), new_id("conv")
        with self.tx() as db:
            db.execute(
                "INSERT INTO conversations VALUES(?,?,?,?,?,?,?)",
                (cid, context, project, title, f"jarvis-{cid}", now, now),
            )
            self.emit(context, "conversation.created", {"title": title, "project": project}, conversation=cid)
        return self.conversation(cid)

    def conversation(self, cid: str) -> dict:
        row = self.one("SELECT * FROM conversations WHERE id=?", cid)
        if row is None:
            raise NotFound("Conversation not found")
        return row

    def accept_message(
        self,
        conversation: dict,
        text: str,
        client_key: str,
        *,
        source: str = "text",
        kind: str = "user",
        job_id: str | None = None,
    ) -> tuple[dict, bool]:
        """Durably accept one request. The same key returns the first message instead of a second one."""
        with self.tx() as db:
            old = self.one(
                "SELECT * FROM messages WHERE conversation_id=? AND client_key=?",
                conversation["id"],
                client_key,
            )
            if old:
                if old["text"] != text:
                    raise Conflict("This key was already used for a different message")
                return old, False
            now, mid = time.time(), new_id("msg")
            db.execute(
                "INSERT INTO messages(id, conversation_id, kind, source, text, client_key, state, job_id,"
                " created_at, updated_at) VALUES(?,?,?,?,?,?,'accepted',?,?,?)",
                (mid, conversation["id"], kind, source, text, client_key, job_id, now, now),
            )
            title = conversation["title"]
            if kind == "user" and not title:
                title = " ".join(text.split())[:60]
            db.execute(
                "UPDATE conversations SET updated_at=?, title=? WHERE id=?", (now, title, conversation["id"])
            )
            self.emit(
                conversation["context"],
                "message.accepted",
                {
                    "message_id": mid,
                    "text": text if kind == "user" else "",
                    "source": source,
                    "kind": kind,
                    "title": title,
                },
                conversation=conversation["id"],
                job=job_id,
            )
        return self.message(mid), True

    def message(self, mid: str) -> dict:
        row = self.one("SELECT * FROM messages WHERE id=?", mid)
        if row is None:
            raise NotFound("Message not found")
        return row

    def update_message(self, mid: str, event: str | None = None, **fields: Any) -> dict:
        with self.tx():
            self._update("messages", mid, {**fields, "updated_at": time.time()})
            row = self.message(mid)
            if event:
                conv = self.conversation(row["conversation_id"])
                self.emit(
                    conv["context"],
                    event,
                    {
                        "message_id": mid,
                        "state": row["state"],
                        "reply": row["reply"],
                        "error": row["error"],
                        "kind": row["kind"],
                        "usage": row["usage"],
                    },
                    conversation=conv["id"],
                    job=row["job_id"],
                )
        return row

    def open_messages(self) -> list[dict]:
        return self.all(
            "SELECT * FROM messages WHERE state IN ('accepted','running') ORDER BY created_at, rowid"
        )

    def active_user_message(self, session_id: str) -> tuple[dict, dict] | None:
        """The person's request that Hermes is answering in this session right now, if there is one."""
        conv = self.one("SELECT * FROM conversations WHERE session_id=?", session_id)
        if conv is None:
            return None
        msg = self.one(
            "SELECT * FROM messages WHERE conversation_id=? AND state='running'"
            " ORDER BY created_at, rowid LIMIT 1",
            conv["id"],
        )
        return (conv, msg) if msg and msg["kind"] == "user" else None

    # -- jobs ---------------------------------------------------------------------------------------

    def accept_job(
        self,
        *,
        context: str,
        project: str,
        title: str,
        instructions: str,
        worker: str,
        reviewer: str,
        source: str,
        dedupe_key: str,
        needs_approval: bool,
        conversation_id: str | None = None,
        reason: str = "",
    ) -> tuple[dict, bool]:
        print_ = fingerprint(project, instructions)
        with self.tx() as db:
            old = self.one("SELECT * FROM jobs WHERE context=? AND dedupe_key=?", context, dedupe_key)
            if old:
                if old["fingerprint"] != print_:
                    raise Conflict("This key was already used for a different job")
                return old, False
            now, jid = time.time(), new_id("job")
            state = "awaiting_approval" if needs_approval else "queued"
            db.execute(
                "INSERT INTO jobs(id, context, project, conversation_id, title, instructions, worker, reviewer,"
                " source, dedupe_key, fingerprint, state, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    jid,
                    context,
                    project,
                    conversation_id,
                    title,
                    instructions,
                    worker,
                    reviewer,
                    source,
                    dedupe_key,
                    print_,
                    state,
                    now,
                    now,
                ),
            )
            self.emit(
                context,
                "job.accepted",
                {"title": title, "project": project, "worker": worker, "state": state, "reason": reason},
                conversation=conversation_id,
                job=jid,
            )
            if needs_approval:
                self.request_approval(
                    context=context,
                    conversation_id=conversation_id,
                    kind="job",
                    ref=jid,
                    title=title,
                    detail=instructions,
                    payload={"project": project, "worker": worker, "reviewer": reviewer, "reason": reason},
                )
        return self.job(jid), True

    def job(self, jid: str) -> dict:
        row = self.one("SELECT * FROM jobs WHERE id=?", jid)
        if row is None:
            raise NotFound("Job not found")
        return row

    def update_job(
        self,
        jid: str,
        event: str | None = None,
        data: dict | None = None,
        *,
        expect: Iterable[str] | None = None,
        **fields: Any,
    ) -> dict:
        """Change a job and record the event with it. ``expect`` guards the transition against races."""
        with self.tx():
            row = self.job(jid)
            if expect is not None and row["state"] not in expect:
                raise Conflict(f"Job is {row['state']}")
            if fields.get("state") in FINAL_JOB_STATES:
                fields.setdefault("finished_at", time.time())
            self._update("jobs", jid, {**fields, "updated_at": time.time()})
            row = self.job(jid)
            if event:
                self.emit(
                    row["context"],
                    event,
                    {"state": row["state"], "title": row["title"], **(data or {})},
                    conversation=row["conversation_id"],
                    job=jid,
                )
        return row

    def jobs(self, contexts: Iterable[str], *, project: str | None = None, limit: int = 100) -> list[dict]:
        names = list(contexts)
        marks = ",".join("?" * len(names))
        extra, args = ("AND project=?", [project]) if project else ("", [])
        return self.all(
            f"SELECT * FROM jobs WHERE context IN ({marks}) {extra}"  # noqa: S608
            " ORDER BY created_at DESC, rowid DESC LIMIT ?",
            *names,
            *args,
            limit,
        )

    def claim_job(self, busy_projects: Iterable[str]) -> dict | None:
        busy = set(busy_projects)
        with self.tx():
            for row in self.all("SELECT * FROM jobs WHERE state='queued' ORDER BY created_at, rowid"):
                if row["project"] not in busy:
                    return self.update_job(
                        row["id"],
                        "job.started",
                        {"attempt": row["attempt"] + 1},
                        state="implementing",
                        attempt=row["attempt"] + 1,
                        fix_round=0,
                    )
        return None

    def add_steer(self, jid: str, text: str) -> int:
        with self.tx() as db:
            row = self.job(jid)
            if row["state"] not in ("awaiting_approval", "queued", "implementing"):
                raise Conflict(f"Job is {row['state']} and no longer takes guidance")
            cur = db.execute(
                "INSERT INTO steers(job_id, text, state, created_at) VALUES(?,?,'pending',?)",
                (jid, text, time.time()),
            )
            self.emit(
                row["context"],
                "job.steer_accepted",
                {"steer_id": cur.lastrowid, "text": text},
                conversation=row["conversation_id"],
                job=jid,
            )
            return cur.lastrowid

    def steers(self, jid: str, state: str) -> list[dict]:
        return self.all("SELECT * FROM steers WHERE job_id=? AND state=? ORDER BY id", jid, state)

    def set_steer(self, steer_id: int, state: str) -> None:
        with self.tx() as db:
            db.execute("UPDATE steers SET state=? WHERE id=?", (state, steer_id))
            steer = self.one("SELECT * FROM steers WHERE id=?", steer_id)
            row = self.job(steer["job_id"])
            self.emit(
                row["context"],
                f"job.steer_{state}",
                {"steer_id": steer_id},
                conversation=row["conversation_id"],
                job=row["id"],
            )

    def add_evidence(
        self,
        job: dict,
        kind: str,
        title: str,
        content: str,
        *,
        command: str | None = None,
        exit_code: int | None = None,
        commit: str | None = None,
        meta: dict | None = None,
    ) -> str:
        eid = new_id("ev")
        with self.tx() as db:
            db.execute(
                "INSERT INTO evidence VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    eid,
                    job["id"],
                    job["attempt"],
                    kind,
                    title,
                    command,
                    exit_code,
                    commit,
                    json.dumps(meta or {}),
                    content,
                    time.time(),
                ),
            )
            self.emit(
                job["context"],
                "job.evidence",
                {"evidence_id": eid, "kind": kind, "title": title, "exit_code": exit_code, "commit": commit},
                conversation=job["conversation_id"],
                job=job["id"],
            )
        return eid

    def evidence(self, jid: str) -> list[dict]:
        return self.all("SELECT * FROM evidence WHERE job_id=? ORDER BY created_at, rowid", jid)

    # -- approvals -----------------------------------------------------------------------------------

    def request_approval(
        self,
        *,
        context: str,
        conversation_id: str | None,
        kind: str,
        ref: str,
        title: str,
        detail: str,
        payload: dict,
    ) -> dict:
        with self.tx() as db:
            old = self.one("SELECT * FROM approvals WHERE kind=? AND ref=?", kind, ref)
            if old:
                return old
            aid = new_id("apr")
            db.execute(
                "INSERT INTO approvals VALUES(?,?,?,?,?,?,?,?,'pending',NULL,?,NULL)",
                (aid, context, conversation_id, kind, ref, title, detail, json.dumps(payload), time.time()),
            )
            self.emit(
                context,
                "approval.requested",
                {"approval_id": aid, "title": title, "kind": kind},
                conversation=conversation_id,
                job=ref if kind == "job" else None,
            )
        return self.approval(aid)

    def approval(self, aid: str) -> dict:
        row = self.one("SELECT * FROM approvals WHERE id=?", aid)
        if row is None:
            raise NotFound("Approval not found")
        return row

    def approvals(self, contexts: Iterable[str], state: str = "pending") -> list[dict]:
        names = list(contexts)
        marks = ",".join("?" * len(names))
        return self.all(
            f"SELECT * FROM approvals WHERE context IN ({marks}) AND state=? ORDER BY created_at",  # noqa: S608
            *names,
            state,
        )

    def approval_history(self, contexts: Iterable[str], limit: int = 50) -> list[dict]:
        names = list(contexts)
        marks = ",".join("?" * len(names))
        return self.all(
            f"SELECT * FROM approvals WHERE context IN ({marks}) AND decided_at IS NOT NULL"  # noqa: S608
            " ORDER BY decided_at DESC, rowid DESC LIMIT ?",
            *names,
            limit,
        )

    def open_approvals(self, kind: str, ref_prefix: str) -> list[dict]:
        rows = self.all("SELECT * FROM approvals WHERE kind=? AND state='pending'", kind)
        return [row for row in rows if row["ref"].startswith(ref_prefix)]

    def reserve_approval(self, aid: str, permission: dict | None = None) -> dict:
        """Only one decision may be on its way to Hermes. A permission counts from here, or from no approval at all."""
        with self.tx() as db:
            row = self.approval(aid)
            payload = {**row["payload"], "permission": permission}
            if not db.execute(
                "UPDATE approvals SET state='deciding', payload=? WHERE id=? AND state='pending'",
                (json.dumps(payload), aid),
            ).rowcount:
                raise Conflict("Another device is answering this right now")
        return self.approval(aid)

    def release_approvals(self, aid: str | None = None, tried: dict | None = None) -> list[dict]:
        """Hermes did not confirm the decision, so the question is open again, and no permission came from it."""
        with self.tx() as db:
            rows = self.all("SELECT * FROM approvals WHERE state='deciding' AND (?1 IS NULL OR id=?1)", aid)
            for row in rows:
                payload = {**row["payload"], "permission": None, "tried": tried}
                db.execute(
                    "UPDATE approvals SET state='pending', payload=? WHERE id=?",
                    (json.dumps(payload), row["id"]),
                )
        return rows

    def permissions(self, contexts: Iterable[str], now: float) -> list[dict]:
        names = list(contexts)
        marks = ",".join("?" * len(names))
        return self.all(
            f"SELECT * FROM approvals WHERE context IN ({marks}) AND state IN ('approved','deciding')"  # noqa: S608
            " AND json_extract(payload, '$.permission.until')>? ORDER BY created_at",
            *names,
            now,
        )

    def end_permission(self, aid: str, by: str) -> dict:
        with self.tx() as db:
            row = self.approval(aid)
            given = {**row["payload"]["permission"], "until": time.time(), "ended_by": by}
            db.execute(
                "UPDATE approvals SET payload=? WHERE id=?",
                (json.dumps({**row["payload"], "permission": given}), aid),
            )
            self.emit(
                row["context"],
                "permission.ended",
                {"approval_id": aid, "by": by},
                conversation=row["conversation_id"],
            )
        return self.approval(aid)

    def settle_approval(self, aid: str, state: str, by: str, **facts: Any) -> dict:
        """Record the one decision. ``facts`` are kept with it, such as a note or a permission with its end."""
        with self.tx() as db:
            row = self.approval(aid)
            if row["state"] not in ("pending", "deciding"):
                raise Conflict(f"Already {row['state']}")
            db.execute(
                "UPDATE approvals SET state=?, decided_by=?, decided_at=?, payload=? WHERE id=?",
                (state, by, time.time(), json.dumps({**row["payload"], **facts}), aid),
            )
            self.emit(
                row["context"],
                "approval.settled",
                {"approval_id": aid, "state": state, "by": by},
                conversation=row["conversation_id"],
                job=row["ref"] if row["kind"] == "job" else None,
            )
        return self.approval(aid)

    def expire_approvals(self, kind: str, ref_prefix: str) -> None:
        for row in self.open_approvals(kind, ref_prefix):
            self.settle_approval(row["id"], "expired", "system")

    # -- browser logins -------------------------------------------------------------------------------

    def create_login(self, client: str, ttl: float) -> str:
        token = secrets.token_urlsafe(32)
        with self.tx() as db:
            db.execute("DELETE FROM logins WHERE expires_at<?", (time.time(),))
            db.execute(
                "INSERT INTO logins VALUES(?,?,?)",
                (hashlib.sha256(token.encode()).hexdigest(), client, time.time() + ttl),
            )
        return token

    def login_client(self, token: str) -> str | None:
        row = self.one(
            "SELECT client FROM logins WHERE id_sha256=? AND expires_at>?",
            hashlib.sha256(token.encode()).hexdigest(),
            time.time(),
        )
        return row["client"] if row else None

    def delete_login(self, token: str) -> None:
        with self.tx() as db:
            db.execute("DELETE FROM logins WHERE id_sha256=?", (hashlib.sha256(token.encode()).hexdigest(),))


class Subscription:
    """An event queue for one client. A client that stops reading is dropped and replays later."""

    def __init__(self, store: Store, accept: Callable[[dict], bool], size: int = 2000):
        self._loop = asyncio.get_running_loop()
        self._queue: asyncio.Queue[dict | None] = asyncio.Queue()
        self._accept = accept
        self._size = size
        self._unsubscribe = store.subscribe(self._push)

    def _push(self, event: dict) -> None:
        if self._accept(event):
            self._loop.call_soon_threadsafe(self._put, event)

    def _put(self, event: dict) -> None:
        if self._queue.qsize() >= self._size:
            self.close()
            return
        self._queue.put_nowait(event)

    async def get(self, timeout: float) -> dict | None:  # noqa: ASYNC109
        """The next event, or None once the subscription was dropped. Raises TimeoutError when idle."""
        return await asyncio.wait_for(self._queue.get(), timeout)

    def close(self) -> None:
        self._unsubscribe()
        self._queue.put_nowait(None)
