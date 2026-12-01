from contextlib import contextmanager
from pathlib import Path
import json
import sqlite3

from ..model import Conflict, ContractError, Missing, encoded, fingerprint, identifier, integer, mapping, text
from .contracts import Snapshot, parse_changes


TABLES = '''
CREATE TABLE IF NOT EXISTS stream (
    offset INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    content INTEGER NOT NULL,
    clerk TEXT NOT NULL,
    detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS content_cache (digest TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS stream_kind ON stream(kind, content);
CREATE INDEX IF NOT EXISTS hold_key ON stream(json_extract(detail,'$.key')) WHERE kind='hold';
'''


class EventStore:
    def __init__(self, file):
        self.path = Path(file)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.begin() as store:
            store.executescript(TABLES)
        conn = sqlite3.connect(self.path)
        try:
            conn.execute('PRAGMA journal_mode=WAL')
        finally:
            conn.close()

    @contextmanager
    def begin(self, lock=False):
        connection = sqlite3.connect(self.path, isolation_level=None, timeout=8)
        try:
            connection.execute('BEGIN IMMEDIATE' if lock else 'BEGIN')
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()


def head(stream):
    return stream.execute('SELECT offset,content FROM stream ORDER BY offset DESC LIMIT 1').fetchone() or (0,0)


def verify(stream, body):
    offset, version = head(stream)
    if integer(body.get('expected_epoch'), 'expected_epoch') != offset:
        raise Conflict('STALE_EPOCH')
    return offset, version


def content(stream, version):
    if not version:
        return {'source':{},'stamp':{},'rules':{},'search':{}}, 0, ''
    sql = '''SELECT s.detail, c.body FROM stream s JOIN content_cache c
             ON c.digest=json_extract(s.detail,'$.digest') WHERE s.kind='publish' AND s.content=?'''
    hit = stream.execute(sql, (version,)).fetchone()
    if hit is None:
        raise Missing('UNKNOWN_GENERATION')
    detail, raw = hit
    identity = json.loads(detail)
    return json.loads(raw), identity['parent'], identity['digest']


def evolve(data, change):
    future = data['source'].copy()
    staged = data['stamp'].copy()
    for key, item in change.records.items():
        revision = item['revision']
        if staged.get(key, 0) >= revision and future.get(key) != item:
            raise Conflict(f'{key}: STALE_RECORD')
        future[key] = item
        staged[key] = revision
    for key, retired_revision in change.removed.items():
        if staged.get(key, 0) >= retired_revision:
            raise Conflict(f'{key}: STALE_TOMBSTONE')
        future.pop(key, None)
        staged[key] = retired_revision
    return future, staged


def emit(stream, kind, version, clerk, event):
    cur = stream.execute('INSERT INTO stream(kind,content,clerk,detail) VALUES (?,?,?,?)', (kind,version,clerk,encoded(event)))
    return cur.lastrowid


class Catalog:
    def __init__(self, file, compile_generation):
        self.database = EventStore(file)
        self.project = compile_generation

    def read(self):
        with self.database.begin() as stream:
            epoch, version = head(stream)
            body, parent, digest = content(stream, version)
            quarantine = {}
            for (event,) in stream.execute("SELECT detail FROM stream WHERE kind='hold' ORDER BY offset"):
                row = json.loads(event)
                quarantine[row.pop('key')] = row
        return Snapshot(epoch, version, parent, digest, body['search'], body['rules'], quarantine, body['source'])

    def promote(self, body):
        change = parse_changes(mapping(body,'change set'))
        with self.database.begin(lock=True) as stream:
            existing, version = verify(stream, body)
            previous, _, previous_digest = content(stream, version)
            future, stamp = evolve(previous, change)
            if len(future) > 3000:
                raise ContractError('CATALOG_CAPACITY')
            rules = mapping(body.get('policy',previous['rules']), 'publisher policy')
            search = self.project(future,rules,previous['search'],change.records.keys() | change.removed.keys())
            cache = dict(source=future,stamp=stamp,rules=rules,search=search)
            digest = fingerprint(cache)
            response = {'version':version,'epoch':existing,'digest':digest,'rejected':change.rejected}
            if digest == previous_digest:
                return response | {'unchanged': True}
            clerk = identifier(body.get('operator','desk'), 'clerk')
            edition = stream.execute("SELECT coalesce(max(content),0)+1 FROM stream WHERE kind='publish'").fetchone()[0]
            stream.execute('INSERT OR IGNORE INTO content_cache VALUES (?,?)', (digest, encoded(cache)))
            epoch = emit(stream,'publish',edition,clerk,dict(digest=digest,parent=version))
            return response | dict(version=edition,epoch=epoch,accepted=len(change.records),removed=len(change.removed))

    def restore(self, body):
        version = integer(body.get('version'),'rollback edition',1)
        clerk = identifier(body.get('operator','desk'),'clerk')
        with self.database.begin(lock=True) as stream:
            marker, prior = verify(stream,body)
            content(stream, version)
            if version != prior:
                marker = emit(stream,'rollback',version,clerk,dict(previous=prior))
        return dict(version=version,epoch=marker,previous=prior)

    def hold(self, body):
        key = identifier(body.get('key'),'restricted key')
        revision = integer(body.get('revision'),'turn',1)
        blocked = body.get('blocked')
        if type(blocked) is not bool:
            raise ContractError('blocked: BOOLEAN_REQUIRED')
        record = {'key':key,'revision':revision,'blocked':blocked,'reason':text(body.get('reason'),'cause',120)}
        holder = identifier(body.get('operator','desk'),'clerk')
        with self.database.begin(lock=True) as stream:
            _, now = verify(stream,body)
            sql = "SELECT json_extract(detail,'$.revision') FROM stream WHERE kind='hold' AND json_extract(detail,'$.key')=? ORDER BY offset DESC LIMIT 1"
            found = stream.execute(sql, (key,)).fetchone()
            if found and found[0] >= revision:
                raise Conflict('STALE_HOLD')
            position = emit(stream,'hold',now,holder,record)
        return record | {'version':now,'epoch':position}

    def history(self, after=0):
        with self.database.begin() as stream:
            sql = 'SELECT offset,content,kind,clerk FROM stream WHERE offset>? ORDER BY offset LIMIT 100'
            return [dict(zip(('epoch','version','operation','operator'), result)) for result in stream.execute(sql,(after,))]

    def release_info(self, version):
        with self.database.begin() as stream:
            state, parent, digest = content(stream, version)
        return dict(version=version,parent=parent,digest=digest,records=len(state['source']),
                    tombstones=len(state['stamp'].keys() - state['source'].keys()))
