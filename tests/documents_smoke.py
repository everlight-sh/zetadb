#!/usr/bin/env python3
"""Native document engine: independent models, durability and real SSE clients."""
import concurrent.futures
import hashlib
import http.client
import json
import os
from pathlib import Path
import random
import socket
import struct
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from toolchain import compiler_home
BUILD = Path(os.environ.get('ZETADB_DOCUMENT_BUILD', ROOT / 'build' / 'native-documents'))
ENV = {**os.environ, 'NEO_THREADS': '1'}


def build(source, name):
    BUILD.mkdir(parents=True, exist_ok=True)
    home = compiler_home(ROOT)
    binary = BUILD / name
    command = [str(ROOT/'neo'), 'build', source, '--opt-level', '2',
               '--library-cache', str(BUILD/'libraries')]
    for path in [home/'stdlib', home/'runtime', ROOT/'src/document']:
        command += ['--library-root', str(path)]
    command += ['-o', str(binary)]
    result = subprocess.run(command, cwd=ROOT, env={**os.environ, 'NEO_THREADS': '1'}, capture_output=True, text=True)
    (BUILD/(name+'.build.log')).write_text(result.stdout+result.stderr)
    if result.returncode:
        try:
            report = json.loads(result.stdout or result.stderr)
            raise AssertionError(report.get('errors', report.get('error')))
        except json.JSONDecodeError:
            raise AssertionError((result.stdout+result.stderr)[-3000:])
    assert not subprocess.check_output(['nm','-u',str(binary)],text=True).strip()
    if os.uname().sysname=='Linux':
        assert 'INTERP' not in subprocess.check_output(['readelf','-l',str(binary)],text=True)
        assert 'NEEDED' not in subprocess.check_output(['readelf','-d',str(binary)],text=True)
    return binary


def execute(binary, directory, commands, success=True):
    command_file = directory.parent/'commands.json'
    command_file.write_text(json.dumps(commands, ensure_ascii=False))
    result = subprocess.run([str(binary), str(directory), str(command_file)],
                            cwd=ROOT, env=ENV, capture_output=True, text=True, timeout=90)
    if success:
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        assert len(rows) == len(commands), (rows, commands)
        return rows
    assert result.returncode != 0, result.stdout
    return result


def cmd(op, collection='orders', **args):
    return {'op': op, 'collection': collection, **args}


def check_models(binary, root):
    path = root/'models'
    commands = [cmd('create_collection'),
                cmd('define_fields', fields={'total': {'$multiply': ['$qty', '$price']},
                                            'label': {'$lower': '$name'}}),
                cmd('create_index', name='unique_label', fields={'label': 1}, unique=True),
                cmd('insert', key='a', document={'name': 'ADA', 'qty': 3, 'price': 7, 'team': 'red'}),
                cmd('insert', key='b', document={'name': 'BOB', 'qty': 2, 'price': 5, 'team': 'blue'}),
                cmd('create_computed', 'totals', source='orders', pipeline=[{'$group': {
                    '_id': '$team', 'revenue': {'$sum': '$total'}, 'n': {'$count': {}}}}]),
                {'op': 'snapshot'}, {'op': 'begin'},
                {'op': 'stage', 'transaction': 0, 'operation': cmd('update', key='a', set={'qty': 4})},
                cmd('get', key='a', transaction=0),
                cmd('update', key='b', set={'qty': 3}), {'op': 'commit', 'transaction': 0},
                cmd('get', key='a'), cmd('get', key='b', snapshot=0),
                cmd('batch', operations=[cmd('update', key='a', set={'name': 'BOB'}),
                                         cmd('update', key='b', set={'name': 'ADA'})]),
                cmd('batch', operations=[cmd('insert', key='c', document={'name': 'ADA', 'qty': 1, 'price': 9}),
                                         cmd('delete', key='a')]),
                cmd('get', key='a'), cmd('get', key='c'),
                cmd('insert', key='overflow', document={'name': 'OVER', 'qty': 1<<62, 'price': 4}),
                cmd('upsert', 'totals', key='x', document={}), cmd('drop_collection'),
                cmd('find', 'totals', sort={'_id': 1}), cmd('watch', after=0),
                {'op': 'compact'}, cmd('find', sort={'label': 1}), cmd('stats')]
    rows = execute(binary, path, commands)
    expected_errors = {11:409, 15:17, 17:404, 18:34, 19:30, 20:409}
    for i, row in enumerate(rows):
        assert row['status'] == expected_errors.get(i, 0), (i, row)
    assert rows[9]['value']['total'] == 28
    assert rows[12]['value']['total'] == 21
    assert rows[13]['value']['total'] == 10
    assert rows[16]['value']['label'] == 'bob'
    assert [r['document'] for r in rows[21]['value']['records']] == [
        {'_id':'blue','revenue':15,'n':1}, {'_id':'red','revenue':21,'n':1}]
    events = rows[22]['value']
    assert events and all(e['key'] not in ('c', 'overflow') for e in events)
    last_source = [e for e in events if e['collection']=='orders'][-1]
    assert last_source['after']['label']=='ada'
    replay = execute(binary, path, [cmd('watch', after=0), cmd('find', 'totals', sort={'_id':1}), cmd('stats')])
    assert replay[0]['value'] == events
    assert replay[1]['value']['records'] == rows[21]['value']['records']
    assert replay[2]['value']['revision'] == rows[-1]['value']['revision']
    assert (path/'documents.axdb').exists() and not (path/'store.axkv').exists()
    backup=root/'backup'
    assert execute(binary,path,[{'op':'backup','path':str(backup)},{'op':'verify'}])==[{'status':0,'value':None},{'status':0,'value':None}]
    restored=root/'restored'
    restore=subprocess.run([str(binary),'restore',str(backup),str(restored)],capture_output=True,text=True,env=ENV)
    assert restore.returncode==0,(restore.stdout,restore.stderr)
    preserved=execute(binary,restored,[cmd('watch',after=0),cmd('find','totals',sort={'_id':1})])
    assert preserved[0]['value']==events and preserved[1]['value']['records']==rows[21]['value']['records']
    refused=subprocess.run([str(binary),'restore',str(backup),str(restored)],capture_output=True,text=True,env=ENV)
    assert refused.returncode!=0,'restore overwrote an existing directory'
    incomplete=root/'incomplete';incomplete.mkdir();(incomplete/'.restore-incomplete').write_text('incomplete')
    execute(binary,incomplete,[cmd('count')],success=False)
    print('PASS native collections, computed fields/collections, snapshots, read-your-writes, conflicts, final-state uniqueness, rollback, checkpoint, replay and verified backup/restore', flush=True)

    # Random source edits, checked against a model that knows no zetaDB internals.
    rng = random.Random(8417)
    model = {}
    operations = []
    answers = []
    for _ in range(100):
        key = 'r'+str(rng.randrange(15))
        if rng.randrange(4)==0:
            operations.append(cmd('delete', key=key)); model.pop(key, None)
        else:
            value = {'name':key.upper(), 'qty':rng.randrange(-8,9), 'price':rng.randrange(-8,9), 'team':str(rng.randrange(4))}
            operations.append(cmd('upsert', key=key, document=value)); model[key]=value
        operations.append(cmd('aggregate', pipeline=[{'$group':{'_id':'$team','total':{'$sum':'$total'},'n':{'$count':{}}}}, {'$sort':{'_id':1}}]))
        groups = {'blue': {'_id':'blue','total':15,'n':1}, 'red':{'_id':'red','total':21,'n':1}}
        for value in model.values():
            group = groups.setdefault(value['team'], {'_id':value['team'],'total':0,'n':0})
            group['total'] += value['qty']*value['price']; group['n'] += 1
        answers.append(sorted(groups.values(), key=lambda x:x['_id']))
    results = execute(binary, path, operations)
    for i, expected in enumerate(answers):
        assert results[i*2]['status']==0, results[i*2]
        assert results[i*2+1] == {'status':0,'value':expected}, (i, results[i*2+1], expected)
    print('PASS 100 independently modeled mutations and aggregation answers', flush=True)

    # General pipelines, exact numeric comparisons, multikey and compound indexes.
    commands = [cmd('create_collection','items'), cmd('create_collection','owners'),
                cmd('insert','owners',key='a',document={'id':1,'name':'Ada'}),
                cmd('insert','items',key='a',document={'owner':1,'tags':['x','x','y'],'big':9007199254740993,'score':10}),
                cmd('insert','items',key='b',document={'owner':1,'tags':['z'],'big':9007199254740992,'score':20}),
                cmd('create_index','items',name='tags',fields={'tags':1},unique=True),
                cmd('create_index','items',name='compound',fields={'owner':1,'big':-1},unique=True),
                cmd('find','items',filter={'tags':'y'},requireIndex=True),
                cmd('find','items',filter={'big':{'$gt':9007199254740992}},sort={'big':1}),
                cmd('aggregate','items',pipeline=[{'$lookup':{'from':'owners','localField':'owner','foreignField':'id','as':'person'}},
                      {'$unwind':'$person'},{'$project':{'who':'$person.name','score':1}}, {'$sort':{'score':-1}}, {'$skip':1},{'$limit':1}]),
                cmd('aggregate','items',pipeline=[{'$unwind':'$tags'},{'$group':{'_id':'$tags','n':{'$count':{}}}}, {'$sort':{'_id':1}}]),
                cmd('export')]
    results = execute(binary, path, commands)
    assert all(r['status']==0 for r in results), results
    assert [r['key'] for r in results[7]['value']['records']] == ['a']
    assert [r['key'] for r in results[8]['value']['records']] == ['a']
    assert results[9]['value'] == [{'who':'Ada','score':10}]
    assert results[10]['value'] == [{'_id':'x','n':2},{'_id':'y','n':1},{'_id':'z','n':1}]
    imported = root/'imported'
    imported_rows = execute(binary, imported, [{'op':'import','data':results[11]['value']}, cmd('get','items',key='a'), cmd('find','totals',sort={'_id':1})])
    assert all(r['status']==0 for r in imported_rows), imported_rows
    assert imported_rows[1]['value']['big']==9007199254740993
    print('PASS joins, unwind, projection, sorting, pagination stages, exact int64 comparisons, multikey/compound indexes and logical import', flush=True)


def check_unique_index_keys(binary, root):
    path = root / 'unique-index-keys'
    commands = []
    statuses = []

    def expect(op, collection, status=0, **args):
        commands.append(cmd(op, collection, **args))
        statuses.append(status)

    expect('create_collection', 'numbers')
    expect('create_index', 'numbers', name='tuple', fields={'value': 1, 'tag': 1}, unique=True)
    expect('insert', 'numbers', key='exact', document={'value': 9007199254740993, 'tag': 'a\0b'})
    expect('insert', 'numbers', key='near', document={'value': 9007199254740992.0, 'tag': 'a\0b'})
    expect('insert', 'numbers', 17, key='duplicate', document={'value': 9007199254740992, 'tag': 'a\0b'})
    expect('insert', 'numbers', key='positive-zero', document={'value': 0, 'tag': 'zero'})
    expect('insert', 'numbers', 17, key='negative-zero', document={'value': -0.0, 'tag': 'zero'})
    expect('insert', 'numbers', key='fraction', document={'value': 0.25, 'tag': 'fraction'})
    expect('insert', 'numbers', 17, key='duplicate-fraction', document={'value': 0.25, 'tag': 'fraction'})
    expect('delete', 'numbers', key='near')
    expect('insert', 'numbers', key='reused', document={'value': 9007199254740992, 'tag': 'a\0b'})

    for collection, options, duplicate_status in (
        ('nullable', {'nullsDistinct': True}, 0),
        ('sparse', {'sparse': True}, 17),
        ('strict', {}, 17),
    ):
        expect('create_collection', collection)
        expect('create_index', collection, name='tuple', fields={'a': 1, 'b': 1}, unique=True, **options)
        expect('insert', collection, key='missing', document={'b': 1})
        expect('insert', collection, 17 if collection == 'strict' else 0, key='also-missing', document={'b': 1})
        expect('insert', collection, key='null', document={'a': None, 'b': 2})
        expect('insert', collection, duplicate_status, key='also-null', document={'a': None, 'b': 2})
        expect('insert', collection, key='string-pair', document={'a': 'ab', 'b': 'c'})
        expect('insert', collection, key='other-pair', document={'a': 'a', 'b': 'bc'})
        expect('insert', collection, 17, key='duplicate-pair', document={'a': 'ab', 'b': 'c'})

    expect('create_collection', 'index-errors')
    expect('insert', 'index-errors', key='a', document={'x': 1})
    expect('insert', 'index-errors', key='b', document={'x': 1})
    expect('insert', 'index-errors', key='c', document={'x': {}})
    expect('create_index', 'index-errors', 17, name='x', fields={'x': 1}, unique=True)
    expect('delete', 'index-errors', key='b')
    expect('create_index', 'index-errors', 22, name='x', fields={'x': 1}, unique=True)

    results = execute(binary, path, commands)
    for command, status, result in zip(commands, statuses, results):
        assert result['status'] == status, (command, status, result)
    results = execute(binary, path, [
        cmd('get', 'numbers', key='near'),
        cmd('get', 'numbers', key='duplicate'),
        cmd('find', 'numbers', filter={'value': 9007199254740992.0, 'tag': 'a\0b'}, requireIndex=True),
    ])
    assert [result['status'] for result in results] == [404, 404, 0], results
    assert [record['key'] for record in results[2]['value']['records']] == ['reused'], results
    print('PASS unique compound keys preserve exact numbers, null and sparse rules, and reuse after delete', flush=True)


def check_incremental_index_deletes(binary, root):
    path = root / 'index-deletes'
    values = {
        'drop-a': {'tags': ['shared', 'removed'], 'region': 'west', 'sku': 'a'},
        'keep': {'tags': ['shared', 'kept'], 'region': 'west', 'sku': 'b'},
        'drop-c': {'tags': ['shared', 'removed'], 'region': 'west', 'sku': 'c'},
        'sparse': {'tags': ['kept'], 'sku': 'd'},
    }
    other = {'tags': ['shared'], 'region': 'east', 'sku': 'other'}
    setup = [cmd('create_collection'), cmd('create_collection', 'other')]
    setup += [cmd('insert', key=key, document=doc) for key, doc in values.items()]
    setup += [cmd('insert', 'other', key='drop-a', document=other),
              cmd('create_index', name='tags', fields={'tags': 1}),
              cmd('create_index', name='compound', fields={'region': 1, 'sku': 1}, unique=True, sparse=True),
              cmd('create_index', 'other', name='tags', fields={'tags': 1})]
    reads = [
        cmd('find', filter={'tags': 'shared'}, requireIndex=True),
        cmd('find', filter={'tags': {'$prefix': 'rem'}}, requireIndex=True),
        cmd('find', filter={'region': 'west', 'sku': 'b'}, requireIndex=True),
        cmd('find', 'other', filter={'tags': 'shared'}, requireIndex=True),
        cmd('verify'),
    ]

    def check(rows):
        assert all(row['status'] == 0 for row in rows), rows
        assert [row['value']['records'] for row in rows[:4]] == [
            [{'key': 'keep', 'document': values['keep']}], [],
            [{'key': 'keep', 'document': values['keep']}], [{'key': 'drop-a', 'document': other}],
        ], rows

    deletion = cmd('batch', operations=[cmd('delete', key='drop-c'), cmd('delete', key='drop-a'),
                                        cmd('delete', key='drop-c'), cmd('delete', key='absent')])
    old_read = cmd('find', filter={'tags': 'shared'}, requireIndex=True, snapshot=0)
    rows = execute(binary, path, setup + [{'op': 'snapshot'}, deletion] + reads + [old_read])
    assert all(row['status'] == 0 for row in rows), rows
    check(rows[-6:-1])
    assert [r['key'] for r in rows[-1]['value']['records']] == ['drop-a', 'drop-c', 'keep']
    check(execute(binary, path, reads))
    assert execute(binary, path, [cmd('checkpoint')])[0]['status'] == 0
    check(execute(binary, path, reads))
    watch = execute(binary, path, [cmd('watch', after=0)])[0]
    removed = [event for event in watch['value'] if event['operation'] == 'delete']
    assert [(event['key'], event['before'], event['after']) for event in removed] == [
        ('drop-a', values['drop-a'], None), ('drop-c', values['drop-c'], None),
    ], watch
    mixed = cmd('batch', operations=[cmd('delete', key='sparse'),
        cmd('insert', key='new', document={'tags': ['new'], 'sku': 'e'})])
    rows = execute(binary, path, [mixed, cmd('find', filter={'tags': 'new'}, requireIndex=True), cmd('verify')])
    assert all(row['status'] == 0 for row in rows), rows
    assert [r['key'] for r in rows[1]['value']['records']] == ['new']
    print('PASS incremental index deletes preserve shared buckets, compound and sparse indexes, snapshots and reopen', flush=True)


def check_sparse_delete_sequences(binary, root):
    path = root / 'sparse-deletes'
    setup = [cmd('create_collection'), cmd('create_index', name='sku', fields={'sku': 1}, unique=True)]
    setup += [cmd('insert', key=key, document={'sku': key, 'qty': i})
              for i, key in enumerate(('a', 'b', 'c', 'd', 'escaped"key'))]
    scan = cmd('find', limit=20)
    index = cmd('find', filter={'sku': {'$prefix': 'a'}}, requireIndex=True)
    reads = [cmd('get', key='a', benchmark=True), cmd('count'), cmd('stats'), scan,
             cmd('find', sort={'qty': 1}, project={'qty': 1}), index,
             cmd('aggregate', pipeline=[{'$sort': {'qty': 1}}]),
             cmd('aggregate', pipeline=[{'$group': {'_id': None, 'total': {'$sum': '$qty'}}}]),
             cmd('export'), cmd('verify')]
    rows = execute(binary, path, setup + [cmd('delete', key='a'), cmd('snapshot'),
                   cmd('batch', operations=[cmd('delete', key='b'), cmd('delete', key='a')])] +
                   reads + [cmd('get', key='b', snapshot=0), cmd('get', key='escaped"key', benchmark=True)])
    assert all(row['status'] == 0 for row in rows[:-len(reads)-2]), rows
    assert rows[-2]['value']['sku'] == 'b' and rows[-1]['value']['qty'] == 4, rows
    assert rows[-1]['elapsed_ns'] >= 0, rows
    live = rows[-len(reads)-2:-2]
    reopened = execute(binary, path, reads)
    for results in (live, reopened):
        assert results[0]['status'] == 404 and results[0]['value'] is None and results[0]['elapsed_ns'] >= 0
        assert all(row['status'] == 0 for row in results[1:]), results
        assert results[1]['value'] == results[2]['value']['records'] == 3, results
        assert [row['key'] for row in results[3]['value']['records']] == ['c', 'd', 'escaped"key'], results
        assert [row['document']['qty'] for row in results[4]['value']['records']] == [2, 3, 4], results
        assert results[5]['value']['records'] == [], results
        assert [row['qty'] for row in results[6]['value']] == [2, 3, 4], results
        assert results[7]['value'] == [{'_id': None, 'total': 9}], results
        assert [row['key'] for row in results[8]['value']['records']] == ['c', 'd', 'escaped"key'], results

    reuse = cmd('insert', key='a', document={'sku': 'a', 'qty': 20})
    rows = execute(binary, path, [reuse, index, cmd('checkpoint'), cmd('verify')])
    assert all(row['status'] == 0 for row in rows), rows
    assert rows[1]['value']['records'] == [{'key': 'a', 'document': {'sku': 'a', 'qty': 20}}], rows
    rows = execute(binary, path, [cmd('get', key='a'), cmd('get', key='b'), cmd('verify')])
    assert [row['status'] for row in rows] == [0, 404, 0] and rows[0]['value']['qty'] == 20, rows
    print('PASS consecutive sparse deletes, retained snapshots, all read shapes, replay and key reuse', flush=True)


def check_find_paths(binary, root):
    path = root / 'find-paths'
    values = {
        'z': {'qty': 1, 'sku': 'one', 'meta': {'zone': 'west'}},
        'é': {'qty': 1.0, 'sku': 'float'},
        '"quoted': {'qty': [1, 9], 'sku': 'array'},
        'a\t': {'qty': 1.5, 'sku': 'fraction'},
        'm': {'qty': 2, 'sku': 'two', 'meta': {'zone': 'west'}},
        'b': {'qty': None, 'sku': 'null'},
        'c': {'sku': 'missing'},
        'd': {'qty': '1', 'sku': 'string'},
        'e': {'qty': 9007199254740993, 'sku': 'large'},
    }
    setup = [cmd('create_collection'), cmd('create_collection', 'other'),
             cmd('insert', 'other', key='foreign', document={'qty': 1})]
    setup += [cmd('insert', key=key, document=document) for key, document in values.items()]
    rows = execute(binary, path, setup)
    assert all(row['status'] == 0 for row in rows), rows

    cases = [
        ({}, values.keys()),
        ({'qty': 1}, ['z', 'é', '"quoted']),
        ({'qty': {'$eq': 1, '$gt': 1}}, []),
        ({'qty': {'$gte': 1, '$lt': 2}}, ['z', 'é', '"quoted', 'a\t']),
        ({'qty': 9007199254740992.0}, []),
        ({'qty': None}, ['b', 'c']),
        ({'meta.zone': 'west'}, ['z', 'm']),
        ({'$or': [{'qty': 2}, {'sku': 'missing'}]}, ['m', 'c']),
    ]
    queries = [query for where, _ in cases for query in
               (cmd('find', filter=where), cmd('find', filter=where, sort={'unused': 1}))]
    results = execute(binary, path, queries)
    for i, (where, keys) in enumerate(cases):
        expected = [{'key': key, 'document': values[key]} for key in sorted(keys)]
        packed, general = results[2*i:2*i+2]
        assert packed == general and packed['status'] == 0, (where, packed, general)
        assert packed['value']['records'] == expected, (where, packed, expected)
        assert packed['value']['plan']['examined'] == len(values), packed

    name = 'SKU "exact"'
    results = execute(binary, path, [
        cmd('create_index', name=name, fields={'sku': 1}, unique=True),
        cmd('find', filter={'sku': 'one', 'qty': 2}, requireIndex=True),
        cmd('find', filter={'sku': 'one'}, requireIndex=True),
        cmd('find', filter={'sku': 'absent'}, requireIndex=True),
        cmd('find', limit=2),
    ])
    assert all(row['status'] == 0 for row in results), results
    rejected, hit, miss, page = [row['value'] for row in results[1:]]
    assert rejected['records'] == [] and rejected['plan']['examined'] == 1, rejected
    assert hit['records'] == [{'key': 'z', 'document': values['z']}], hit
    assert miss['records'] == [] and miss['plan']['examined'] == 0, miss
    assert all(row['plan']['index'] == name for row in (rejected, hit, miss)), results
    assert page['hasMore'] and json.loads(page['cursor'])['offset'] == 2, page
    assert [record['key'] for record in page['records']] == sorted(values)[:2], page
    print('PASS packed reads match general queries and the document model on shuffled keys, mixed fields and indexed hits and misses', flush=True)


def check_recovery(binary, root):
    base = root/'recovery-base'
    # Preserve exhaustive byte-stream tail repair for the legacy v1 format.
    # Reserved v2 root/corruption/kill cases have their own independent suite.
    from documents_binary import header
    base.mkdir();(base/'documents.axdb').write_bytes(header())
    execute(binary, base, [cmd('create_collection'),cmd('insert',key='base',document={'v':1})])
    prefix = (base/'documents.axdb').read_bytes()
    execute(binary, base, [cmd('batch', operations=[cmd('insert',key='a',document={'v':2}),cmd('insert',key='b',document={'v':3})])])
    complete = (base/'documents.axdb').read_bytes()
    tail = complete[len(prefix):]
    for cut in range(len(tail)):
        path = root/'torn'
        path.mkdir(exist_ok=True)
        (path/'documents.axdb').write_bytes(prefix+tail[:cut])
        result = execute(binary, path, [cmd('count'),cmd('get',key='a')])
        assert result == [{'status':0,'value':1},{'status':404,'value':None}], (cut,result)
    for at in [0, 8, 32, len(prefix)+24, len(prefix)+32, len(complete)-1]:
        path = root/'corrupt'
        path.mkdir(exist_ok=True)
        damaged = bytearray(complete); damaged[at] ^= 1
        (path/'documents.axdb').write_bytes(damaged)
        execute(binary, path, [cmd('count')], success=False)
    print(f'PASS all {len(tail)} native transaction truncation cuts and 6 complete-frame/header corruption cases', flush=True)


class Server:
    def __init__(self,binary,path):
        self.path=path
        with socket.socket() as s:
            s.bind(('127.0.0.1',0));self.port=s.getsockname()[1]
        self.token='native-documents-test-token'
        self.process=subprocess.Popen([str(binary),str(path),str(self.port)],cwd=ROOT,
             env={**ENV,'ZETADB_TOKEN':self.token},stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            if self.process.poll() is not None:raise AssertionError(self.process.communicate())
            try:
                with socket.create_connection(('127.0.0.1',self.port),timeout=.2):break
            except OSError:time.sleep(.02)
        else:raise AssertionError('server did not listen')

    def rpc(self,command,token=None):
        connection=http.client.HTTPConnection('127.0.0.1',self.port,timeout=20)
        connection.request('POST','/rpc',json.dumps(command),{'Authorization':'Bearer '+(token or self.token),'Content-Type':'application/json'})
        response=connection.getresponse();data=json.loads(response.read());status=response.status;connection.close()
        return status,data

    def watch(self,options,last_id=None):
        connection=http.client.HTTPConnection('127.0.0.1',self.port,timeout=10)
        headers={'Authorization':'Bearer '+self.token,'Content-Type':'application/json'}
        if last_id:headers['Last-Event-ID']=last_id
        connection.request('POST','/watch',json.dumps(options),headers)
        response=connection.getresponse()
        return connection,response

    def stop(self):
        if self.process.poll() is None:self.process.kill()
        self.process.communicate(timeout=10)


def event(response):
    fields={}
    while True:
        line=response.readline().decode().rstrip('\r\n')
        if line=='':
            if 'data' in fields:return fields
            continue
        if ':' in line:
            key,value=line.split(':',1);fields[key]=value.lstrip()


def check_server(binary,server_binary,root):
    server=Server(server_binary,root/'server')
    try:
        assert server.rpc(cmd('collections'),token='wrong-token')[0]==401
        assert server.rpc(cmd('create_collection'))[1]['status']==0
        assert server.rpc(cmd('define_fields',fields={'total':{'$multiply':['$qty','$price']}}))[1]['status']==0
        assert server.rpc(cmd('create_computed','totals',source='orders',pipeline=[{'$group':{'_id':'$customer','total':{'$sum':'$total'},'n':{'$count':{}}}}]))[1]['status']==0
        connection,response=server.watch({'collection':'orders','initial':True})
        assert response.status==200
        first=event(response);assert first['event']=='snapshot' and json.loads(first['data'])==[]
        initial_id=first['id']
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            outcomes=list(pool.map(server.rpc,[cmd('insert',key=str(i),document={'customer':i%4,'qty':i,'price':3}) for i in range(24)]))
        assert all(status==200 and answer['status']==0 for status,answer in outcomes),outcomes
        received=[event(response) for _ in range(24)]
        assert len({json.loads(e['data'])['key'] for e in received})==24
        assert all(json.loads(e['data'])['after']['total']==int(json.loads(e['data'])['key'])*3 for e in received)
        connection.close()
        replay_connection,replay=server.watch({'collection':'orders'},last_id=initial_id)
        assert replay.status==200
        repeated=[event(replay) for _ in range(24)]
        assert [e['id'] for e in repeated]==[e['id'] for e in received]
        replay_connection.close()
        status,groups=server.rpc(cmd('find','totals',sort={'_id':1}))
        assert groups['status']==0 and len(groups['value']['records'])==4
        expected=[{'_id':i,'total':sum(j*3 for j in range(24) if j%4==i),'n':6} for i in range(4)]
        assert [r['document'] for r in groups['value']['records']]==expected
        # Stable pages and bound cursor validation.
        _,page=server.rpc(cmd('find',sort={'qty':1},limit=7))
        _,second=server.rpc(cmd('find',sort={'qty':1},limit=7,cursor=page['value']['cursor']))
        assert [r['document']['qty'] for r in second['value']['records']]==list(range(7,14))
        assert server.rpc(cmd('insert',key='last',document={'customer':0,'qty':100,'price':3}))[1]['status']==0
        assert server.rpc(cmd('find',sort={'qty':1},limit=7,cursor=page['value']['cursor']))[1]['status']==409
        execute(binary,server.path,[cmd('count')],success=False)
        print('PASS authenticated HTTP, 8 concurrent writers, live SSE snapshot handoff, 24 events, reconnect replay, maintained summaries, pagination and exclusive ownership',flush=True)
    finally:server.stop()
    # SIGKILL happens after the durable HTTP acknowledgement.
    reopened=execute(binary,server.path,[cmd('get',key='last'),cmd('watch',after=0),cmd('count')])
    assert reopened[0]['value']['total']==300 and reopened[2]['value']==25
    print('PASS SIGKILL after acknowledgement retains source documents, computed rows and replay history',flush=True)


def main():
    binary=build('src/document_main.neo','zetadb')
    server_binary=build('src/document_server.neo','zetadb-server')
    contracts=build('tests/fixtures/document_contracts.neo','zetadb-contracts')
    client=build('tests/fixtures/document_client.neo','zetadb-client')
    with tempfile.TemporaryDirectory(prefix='zetadb-native-documents-') as temporary:
        root=Path(temporary)
        check_models(binary,root)
        check_unique_index_keys(binary,root)
        check_incremental_index_deletes(binary,root)
        check_sparse_delete_sequences(binary,root)
        check_find_paths(binary,root)
        check_recovery(binary,root)
        check_server(binary,server_binary,root)
        result=subprocess.run([str(contracts),str(root/'contracts')],capture_output=True,text=True,env=ENV,check=True)
        assert json.loads(result.stdout)=={'expired':410,'stale':409,'closed':0,'retained':{'v':1}},result.stdout
        server=Server(server_binary,root/'client-server')
        try:
            assert server.rpc(cmd('create_collection'))[1]['status']==0
            reply=subprocess.run([str(client),str(server.port)],capture_output=True,text=True,env=ENV,check=True,timeout=20)
            assert [json.loads(line) for line in reply.stdout.splitlines()]==[{'status':0,'count':0},{'status':0,'events':1}],reply.stdout
        finally:server.stop()
        print('PASS stale owner conflict, retained-history expiration, snapshots surviving close and the pure Neo HTTP/SSE client',flush=True)
    print('PASS native document suite',flush=True)


if __name__=='__main__':main()
