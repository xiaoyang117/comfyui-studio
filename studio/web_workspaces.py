"""Persistent ownership indexes for anonymous browser workspaces.

The HTTP layer signs the opaque workspace ID. This module stores only ownership
and task data; it does not create accounts or authenticate browser cookies.
Reads use indexed keys rather than scans of the image or input directories.
"""
import copy
import json
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time

from .shared_drafts import DraftConflict
from .task_history import ACTIVE_STATUSES, HISTORY_LIMIT

WORKSPACE_ID = re.compile(r'[0-9a-f]{32}')
OUTPUT_NAME = re.compile(r'\d{8}_\d{6}_[0-9a-f]{8}\.png')


class WorkspaceStore:
    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root / 'data' / 'workspaces.sqlite3'
        self._connection = None
        self._lock = threading.RLock()

    @staticmethod
    def valid_workspace(owner):
        return isinstance(owner, str) and WORKSPACE_ID.fullmatch(owner) is not None

    @staticmethod
    def new_workspace():
        return secrets.token_hex(16)

    @classmethod
    def _owner(cls, owner):
        if not cls.valid_workspace(owner):
            raise ValueError('工作区无效，请刷新页面')
        return owner

    def _db(self, *, create=True):
        if self._connection is None:
            if not create and not self.path.is_file():
                return None
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._connection = sqlite3.connect(self.path, timeout=2, check_same_thread=False)
            self._connection.execute('PRAGMA journal_mode=WAL')
            self._connection.execute('PRAGMA busy_timeout=2000')
            self._connection.executescript('''
                CREATE TABLE IF NOT EXISTS shared_drafts (
                    module TEXT PRIMARY KEY, payload TEXT NOT NULL, revision INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS inputs (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL,
                    payload TEXT, updated REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS jobs_by_update ON jobs(updated DESC);
                CREATE INDEX IF NOT EXISTS jobs_by_owner ON jobs(owner, updated DESC);
                CREATE TABLE IF NOT EXISTS outputs (
                    name TEXT PRIMARY KEY, owner TEXT NOT NULL, job_id TEXT NOT NULL);
            ''')
            self._connection.commit()
        return self._connection

    @staticmethod
    def _input(key):
        if not isinstance(key, str) or WORKSPACE_ID.fullmatch(key) is None:
            raise ValueError('图片编号无效，请重新上传图片')
        return key

    def record_input(self, owner, key):
        owner, key = self._owner(owner), self._input(key)
        with self._lock:
            db = self._db()
            row = db.execute('SELECT owner FROM inputs WHERE id=?', (key,)).fetchone()
            if row and row[0] != owner:
                raise ValueError('图片不属于当前工作区')
            with db:
                db.execute('INSERT OR IGNORE INTO inputs(id,owner) VALUES(?,?)', (key, owner))

    def owns_input(self, owner, key):
        if (owner is not None and not self.valid_workspace(owner)) or not isinstance(key, str) or not WORKSPACE_ID.fullmatch(key):
            return False
        with self._lock:
            db = self._db(create=False)
            return db is not None and db.execute(
                'SELECT 1 FROM inputs WHERE id=?' + (' AND owner=?' if owner is not None else ''),
                (key, owner) if owner is not None else (key,)).fetchone() is not None

    def owns_output(self, owner, name):
        if (owner is not None and not self.valid_workspace(owner)) or not isinstance(name, str) or not OUTPUT_NAME.fullmatch(name):
            return False
        with self._lock:
            db = self._db(create=False)
            return db is not None and db.execute(
                'SELECT 1 FROM outputs WHERE name=?' + (' AND owner=?' if owner is not None else ''),
                (name, owner) if owner is not None else (name,)).fetchone() is not None

    def owns_job(self, owner, ident):
        if not self.valid_workspace(owner) or not isinstance(ident, str):
            return False
        with self._lock:
            db = self._db(create=False)
            return db is not None and db.execute(
                'SELECT 1 FROM jobs WHERE id=? AND owner=?', (ident, owner)).fetchone() is not None

    def _record(self, db, owner, record, *, replace):
        ident = record.get('id') if isinstance(record, dict) else record
        if not isinstance(ident, str) or not re.fullmatch(r'[0-9a-f]{12}', ident):
            raise ValueError('任务编号无效')
        row = db.execute('SELECT owner,payload FROM jobs WHERE id=?', (ident,)).fetchone()
        if row and row[0] != owner:
            raise ValueError('任务不属于当前工作区')
        payload = None
        if isinstance(record, dict):
            if record.get('owner') not in (None, owner):
                raise ValueError('任务不属于当前工作区')
            payload = json.dumps({**record, 'owner': owner}, ensure_ascii=False, allow_nan=False)
        if row is None:
            db.execute('INSERT INTO jobs(id,owner,payload,updated) VALUES(?,?,?,?)',
                       (ident, owner, payload, time.time()))
        elif payload is not None and (replace or row[1] is None):
            db.execute('UPDATE jobs SET payload=?,updated=? WHERE id=?', (payload, time.time(), ident))
        # Restoration must not replace a newer completion with an older file
        # snapshot; index any safely attributed assets either way.
        if not isinstance(record, dict):
            return
        keys = [record.get('input_id'), record.get('mask_id')]
        references = record.get('reference_ids')
        if isinstance(references, list):
            keys.extend(references)
        for key in keys:
            if isinstance(key, str) and WORKSPACE_ID.fullmatch(key):
                db.execute('INSERT OR IGNORE INTO inputs(id,owner) VALUES(?,?)', (key, owner))
        files = record.get('files')
        if isinstance(files, list):
            for value in files:
                if not isinstance(value, str):
                    continue
                path = Path(value)
                if (OUTPUT_NAME.fullmatch(path.name)
                        and path.resolve().parent == (self.root / 'data' / 'images').resolve()):
                    db.execute('INSERT OR IGNORE INTO outputs(name,owner,job_id) VALUES(?,?,?)',
                               (path.name, owner, ident))

    def record_job(self, owner, record):
        owner = self._owner(owner)
        with self._lock:
            db = self._db()
            with db:
                self._record(db, owner, record, replace=True)

    def sync_jobs(self, records):
        attributed = [record for record in records if isinstance(record, dict)
                      and self.valid_workspace(record.get('owner'))]
        if not attributed:
            return
        with self._lock:
            db = self._db()
            with db:
                for record in attributed:
                    self._record(db, record['owner'], record, replace=False)

    def jobs(self, owner, *, limit=HISTORY_LIMIT):
        if owner is not None:
            self._owner(owner)
        with self._lock:
            db = self._db(create=False)
            rows = [] if db is None else db.execute(
                'SELECT payload FROM jobs WHERE payload IS NOT NULL' + (' AND owner=?' if owner is not None else '')
                + ' ORDER BY updated DESC LIMIT ?',
                ((owner,) if owner is not None else ()) + (max(1, min(1000, int(limit))),)).fetchall()
        records = []
        for (payload,) in rows:
            try:
                record = json.loads(payload)
            except (ValueError, TypeError):
                continue
            if not isinstance(record, dict) or (owner is not None and record.get('owner') != owner):
                continue
            # Current in-memory tasks override this persisted view during a
            # live run. A restart can never show an old task as still running.
            if record.get('status') in ACTIVE_STATUSES:
                record['status'] = 'interrupted'
                record['error'] = '上次退出时未完成，请检查队列后再决定是否重新生成'
            records.append(record)
        return copy.deepcopy(records)

    def shared_draft(self, module, patch=None, *, expected_revision=None):
        with self._lock:
            db = self._db(create=patch is not None)
            row = db.execute('SELECT payload,revision FROM shared_drafts WHERE module=?', (module,)).fetchone() if db else None
            payload, revision = (json.loads(row[0]), row[1]) if row else ({}, 0)
            if patch is not None:
                if expected_revision is not None and expected_revision != revision:
                    raise DraftConflict('草稿已在其他页面修改，请重新读取后再操作')
                # Resolve append operations against the current draft under the same lock.
                payload.update(patch(payload) if callable(patch) else patch)
                revision += 1
                raw = json.dumps(payload, ensure_ascii=False, allow_nan=False)
                if len(raw.encode('utf-8')) > 256 * 1024:
                    raise ValueError('共享草稿过大，请精简内容')
                with db:
                    db.execute('INSERT OR REPLACE INTO shared_drafts VALUES(?,?,?)', (module, raw, revision))
            return {'draft': payload, 'revision': revision}

    def close(self):
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None
