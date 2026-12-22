#!/usr/bin/env python3
"""Sequences found by audit: each must keep its results and reopen cleanly."""
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import time
from documents_binary import checksum
from documents_smoke import ROOT, ENV, build, cmd

FAILED = []


def case(name):
    def wrap(run):
        CASES.append((name, run))
        return run
    return wrap


CASES = []


class Database:
    """Commands travel as ASCII JSON unless raw text is given."""
    def __init__(self, binary, root):
        self.binary, self.path, self.file = binary, root/'db', root/'commands.json'

    def raw(self, text, timeout=60):
        self.file.write_text(text)
        done = subprocess.run([str(self.binary), str(self.path), str(self.file)], cwd=ROOT, env=ENV,
                              capture_output=True, text=True, timeout=timeout)
        assert done.returncode == 0, (done.returncode, done.stdout[-300:], done.stderr[-300:])
        return [json.loads(line) for line in done.stdout.splitlines()]

    def __call__(self, *commands, **options):
        return self.raw(json.dumps(commands), **options)

    def ok(self, *commands, **options):
        rows = self(*commands, **options)
        assert all(row['status'] == 0 for row in rows), rows
        return [row['value'] for row in rows]


@case('a checkpoint after dropping a collection still in history')
def drop_then_checkpoint(db):
    db.ok(cmd('create_collection', 'a'), cmd('insert', 'a', key='k', document={'x': 1}), cmd('drop_collection', 'a'), {'op': 'checkpoint'})
    assert db.ok({'op': 'collections'}, {'op': 'verify'})[0] == {}
    db.ok(cmd('create_collection', 'b'), cmd('insert', 'b', key='k', document={'x': 1}), {'op': 'checkpoint'})
    assert db.ok(cmd('count', 'b'), {'op': 'verify'})[0] == 1


@case('an insert elsewhere after the last indexed row is deleted')
def delete_last_indexed(db):
    db.ok(cmd('create_collection', 'a'), cmd('create_collection', 'b'), cmd('create_index', 'a', name='x', fields={'x': 1}),
          cmd('insert', 'a', key='k', document={'x': 1}), cmd('delete', 'a', key='k'), cmd('insert', 'b', key='k', document={'x': 2}))
    assert db.ok(cmd('count', 'a'), cmd('get', 'b', key='k'), {'op': 'verify'})[:2] == [0, {'x': 2}]


@case('a maintained group key longer than a key may be')
def long_group_key(db):
    db.ok(cmd('create_collection'), cmd('create_computed', 'g', source='orders', pipeline=[{'$group': {'_id': '$text', 'n': {'$count': {}}}}]))
    row = db(cmd('insert', key='k', document={'text': 'x'*5000}))[0]
    assert row['status'] == 27, row
    assert db.ok(cmd('count'), cmd('insert', key='k', document={'text': 'x'*4030}), cmd('count', 'g'), {'op': 'verify'})[2] == 1
    assert db.ok(cmd('count', 'g'), {'op': 'verify'})[0] == 1


@case('an escaped string in an indexed find')
def escaped_find(db):
    db.ok(cmd('create_collection'), cmd('create_index', name='city', fields={'city': 1}),
          cmd('insert', key='a', document={'city': 'Zürich'}), cmd('insert', key='b', document={'city': 'a/b'}))
    assert [r['key'] for r in db.ok(cmd('find', filter={'city': 'Zürich'}))[0]['records']] == ['a']
    found = db.raw('[{"op":"find","collection":"orders","filter":{"city":"a\\/b"}},{"op":"find","collection":"orders","filter":{"city":{"$eq":"Z\\u00fcrich"}}}]')
    assert [[r['key'] for r in f['value']['records']] for f in found] == [['b'], ['a']], found


@case('an escaped constant in a maintained group')
def escaped_group(db):
    group = [{'$group': {'_id': {'$ifNull': ['$city', 'Non précisé']}, 'n': {'$count': {}}}}]
    db.ok(cmd('create_collection'), cmd('create_computed', 'g', source='orders', pipeline=group))
    db.ok(cmd('insert', key='a', document={'v': 1}), cmd('insert', key='b', document={'v': 2}), cmd('insert', key='c', document={'city': 'Non précisé'}))
    assert db.ok(cmd('find', 'g'))[0]['records'][0]['document'] == {'_id': 'Non précisé', 'n': 3}
    rows = db.ok(cmd('delete', key='a'), {'op': 'checkpoint'}, cmd('find', 'g'), {'op': 'verify'}, cmd('aggregate', pipeline=group))
    assert len(rows[2]['records']) == 1 and rows[2]['records'][0]['document']['n'] == 2, rows
    assert rows[4] == [{'_id': 'Non précisé', 'n': 2}], rows[4]
    assert db.ok(cmd('count', 'g'), {'op': 'verify'})[0] == 1


@case('a key deleted and inserted again in one batch')
def delete_reinsert(db):
    db.ok(cmd('create_collection'), cmd('create_index', name='x', fields={'x': 1}),
          *[cmd('insert', key=k, document={'x': i}) for i, k in enumerate('abc')],
          cmd('batch', operations=[cmd('delete', key='a'), cmd('insert', key='a', document={'x': 9})]))
    db.ok(cmd('get', key='a'), {'op': 'verify'})


@case('a maintained group whose number changes spelling')
def number_group(db):
    db.ok(cmd('create_collection'), cmd('create_computed', 'g', source='orders', pipeline=[{'$group': {'_id': '$x', 'n': {'$count': {}}}}]))
    db.raw('[{"op":"insert","collection":"orders","key":"a","document":{"x":1}},{"op":"insert","collection":"orders","key":"b","document":{"x":1.0}}]')
    db.ok(cmd('delete', key='a'), {'op': 'verify'})
    assert db.ok({'op': 'verify'}, cmd('count', 'g'))[1] == 1


@case('an import with a name no collection may have')
def import_names(db):
    for name in ('', 'n'*256):
        document = {'collection': name, 'key': 'k', 'document': {'v': 1}}
        entry = {'fields': {}, 'indexes': {}, 'source': None, 'pipeline': []}
        row = db({'op': 'import', 'data': {'format': 1, 'catalog': {name: entry}, 'records': [document]}})[0]
        assert row['status'] == 22, (name[:3], row)
    db.ok({'op': 'verify'})


@case('$exists on an empty array')
def exists_empty(db):
    db.ok(cmd('create_collection'), cmd('insert', key='a', document={'tags': []}), cmd('insert', key='b', document={'v': 1}))
    rows = db.ok(cmd('find', filter={'tags': {'$exists': True}}), cmd('find', filter={'tags': {'$exists': False}}))
    assert [[r['key'] for r in row['records']] for row in rows] == [['a'], ['b']], rows


@case('a dotted exclusion in a projection')
def dotted_exclusion(db):
    db.ok(cmd('create_collection'), cmd('insert', key='a', document={'a': {'b': 1, 'c': 2}, 'd': 3}))
    row = db(cmd('find', project={'a.b': 0}))[0]
    assert row['status'] == 0 and row['value']['records'][0]['document'] == {'a': {'c': 2}, 'd': 3}, row


@case('deeply nested $concat')
def nested_concat(db):
    value = '$v'
    for _ in range(28):
        value = {'$concat': [value, '']}
    db.ok(cmd('create_collection'), cmd('insert', key='a', document={'v': 'x'}))
    began = time.monotonic()
    assert db.ok(cmd('aggregate', pipeline=[{'$project': {'v': value}}]), timeout=20)[0] == [{'v': 'x'}]
    assert time.monotonic()-began < 5


def roots(raw):
    found = [(struct.unpack_from('<QQQ', raw, at+8), at) for at in (40, 80)
             if raw[at:at+8] == b'AXDRT001' and checksum(raw[at:at+32]) == raw[at+32:at+40]]
    return sorted(found, key=lambda item: item[0][1])


@case('a root on disk whose frame is not')
def torn_commit(db):
    db.ok(cmd('create_collection'), cmd('insert', key='a', document={'v': 1}), cmd('insert', key='b', document={'v': 2}))
    file = db.path/'documents.axdb'
    raw = bytearray(file.read_bytes())
    old, new = roots(raw)
    raw[old[0][0]:new[0][0]] = bytes(new[0][0]-old[0][0])
    file.write_bytes(raw)
    assert db.ok(cmd('count'), cmd('get', key='a'), {'op': 'verify'})[0] == 1
    db.ok(cmd('insert', key='c', document={'v': 3}))
    assert db.ok(cmd('count'), cmd('get', key='c'), {'op': 'verify'})[:2] == [2, {'v': 3}]


@case('a root on disk past the end of the file')
def torn_growth(db):
    db.ok(cmd('create_collection'), cmd('insert', key='a', document={'v': 1}))
    file = db.path/'documents.axdb'
    size = file.stat().st_size
    kept = file.read_bytes()[120:]
    db.ok(cmd('insert', key='big', document={'v': 'x'*400000}))
    raw = file.read_bytes()
    assert len(raw) > size
    file.write_bytes(raw[:120]+kept[:size-120-4096]+raw[size-4096:size])
    assert db.ok(cmd('count'), {'op': 'verify'})[0] == 1
    db.ok(cmd('insert', key='c', document={'v': 3}))
    assert db.ok(cmd('count'), {'op': 'verify'})[0] == 2


@case('damage to the last stored commit')
def damaged_commit(db):
    db.ok(cmd('create_collection'), cmd('insert', key='a', document={'v': 1}), cmd('insert', key='b', document={'v': 'x'*3000}))
    file = db.path/'documents.axdb'
    raw = bytearray(file.read_bytes())
    old, new = roots(raw)
    for at in range(old[0][0], new[0][0], 97):
        file.write_bytes(raw[:at]+bytes([raw[at] ^ 1])+raw[at+1:])
        db.file.write_text(json.dumps([cmd('count')]))
        done = subprocess.run([str(db.binary), str(db.path), str(db.file)], cwd=ROOT, env=ENV, capture_output=True, text=True, timeout=30)
        assert done.returncode != 0 and '84' in done.stderr, (at, done.stdout, done.stderr)


@case('a damaged length before later commits of a compacted file')
def damaged_length(db):
    db.ok(cmd('create_collection'), {'op': 'compact'})
    file = db.path/'documents.axdb'
    start = file.stat().st_size
    db.ok(*[cmd('insert', key=k, document={'v': k*100}) for k in 'abc'])
    raw = bytearray(file.read_bytes())
    for where, value in ((start, len(raw)), (start, len(raw)*4)):
        damaged = bytearray(raw)
        struct.pack_into('<Q', damaged, where+8, value)
        file.write_bytes(damaged)
        db.file.write_text(json.dumps([cmd('count')]))
        done = subprocess.run([str(db.binary), str(db.path), str(db.file)], cwd=ROOT, env=ENV, capture_output=True, text=True, timeout=30)
        assert done.returncode != 0 and '84' in done.stderr and file.read_bytes() == damaged, (value, done.stdout, done.stderr)


@case('the order of rows after a reopen')
def reopened_order(db):
    db.ok(cmd('create_collection'), cmd('create_computed', 'g', source='orders', pipeline=[{'$group': {'_id': '$x', 'n': {'$count': {}}}}]),
          *[cmd('insert', key=k, document={'x': i % 3}) for i, k in enumerate('abcdef')])
    live = db.ok(cmd('batch', operations=[cmd('delete', key='b'), cmd('delete', key='e'), cmd('insert', key='b', document={'x': 7}), cmd('insert', key='z', document={'x': 1})]),
                 cmd('find'), cmd('find', 'g'))[1:]
    assert db.ok(cmd('find'), cmd('find', 'g'), {'op': 'verify'})[:2] == live


class Server:
    def __init__(self, binary, path):
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            self.port = s.getsockname()[1]
        self.process = subprocess.Popen([str(binary), str(path), str(self.port)], cwd=ROOT,
                                        env={**ENV, 'ZETADB_TOKEN': 'regression-token-value'}, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        for _ in range(200):
            try:
                self.connect().close()
                return
            except OSError:
                time.sleep(.02)

    def connect(self):
        return socket.create_connection(('127.0.0.1', self.port), timeout=10)

    def post(self, path, body, headers='', length=None, until=None):
        data = json.dumps(body).encode()
        with self.connect() as s:
            s.sendall((f'POST {path} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer regression-token-value\r\n{headers}'
                       f'Content-Type: application/json\r\nContent-Length: {len(data) if length is None else length}\r\n\r\n').encode()+data)
            out = b''
            while until is None or not until(out):
                part = s.recv(65536)
                if not part:
                    break
                out += part
            return out

    def stop(self):
        self.process.terminate()
        return self.process.wait(timeout=10)


def check_server(binary, root):
    def expect(name, value, detail):
        print(('ok   ' if value else 'FAIL ')+name+('' if value else f': {detail}'), flush=True)
        if not value:
            FAILED.append(name)
    server = Server(binary, root/'served')
    try:
        for length in ('9223372036854775807', '9223372036854775800'):
            reply = server.post('/rpc', {}, length=length)
            expect(f'Content-Length {length} is refused', reply.startswith(b'HTTP/1.1 4') and server.process.poll() is None, (reply[:80], server.process.poll()))
            if server.process.poll() is not None:
                server = Server(binary, root/'served')
        run = lambda **c: json.loads(server.post('/rpc', c).split(b'\r\n\r\n', 1)[1])
        for c in (cmd('create_collection'), cmd('create_index', name='x', fields={'x': 1}), cmd('insert', key='a', document={'x': 1}),
                  cmd('insert', key='b', document={'x': 2}), cmd('delete', key='a')):
            reply = run(**c)
            assert reply['status'] == 0, reply
        first = server.post('/watch', {'collection': 'orders', 'initial': True}, until=lambda b: b'event: snapshot' in b and b'\n\n' in b)
        expect('a first watch leaves out deleted documents', b'"x":2' in first and b'"x":1' not in first, first[-300:])
        revision = run(op='stats')['value']['revision']
        for i in range(2):
            assert run(**cmd('upsert', key='big', document={'x': 3, 't': str(i)*450000}))['status'] == 0
        big = server.post('/watch', {'collection': 'orders', 'after': revision}, until=lambda b: b'1'*450000 in b or b'reset' in b)
        revision = run(op='stats')['value']['revision']
        assert run(**cmd('batch', operations=[cmd('insert', key=f'n{i}', document={'n': i}) for i in range(1000)]))['status'] == 0
        started = time.monotonic()
        many = server.post('/watch', {'collection': 'orders', 'after': revision}, until=lambda b: b.count(b'id: ') >= 1000)
        expect('a watcher catches up without waiting', many.count(b'event: change') == 1000 and time.monotonic()-started < 1, (many.count(b'event: change'), time.monotonic()-started))
        expect('large updates reach a watcher', b'1'*450000 in big and b'reset' not in big, (len(big), big[:300]))
    finally:
        server.stop()


def main():
    binary = build('src/document_main.neo', 'zetadb')
    for name, run in CASES:
        with tempfile.TemporaryDirectory(prefix='zetadb-regression-') as folder:
            try:
                run(Database(binary, Path(folder)))
                print('ok   '+name, flush=True)
            except (AssertionError, subprocess.TimeoutExpired, KeyError, IndexError, json.JSONDecodeError) as error:
                FAILED.append(name)
                print(f'FAIL {name}: {str(error)[:400]}', flush=True)
    with tempfile.TemporaryDirectory(prefix='zetadb-regression-') as folder:
        check_server(build('src/document_server.neo', 'zetadb-server'), Path(folder))
    assert not FAILED, FAILED
    print('PASS audit regressions', flush=True)


if __name__ == '__main__':
    main()
