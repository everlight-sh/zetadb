#!/usr/bin/env python3
"""Independent old/new storage encoders and checksummed malformed-frame corpus."""
import json,struct,tempfile
from pathlib import Path
from documents_smoke import build,cmd,execute
from documents_packed import encode as packed_encode

def u64(value):return struct.pack('<Q',value & ((1<<64)-1))
def checksum(data):
    value=14695981039346656037
    for byte in data:value=((value^byte)*1099511628211)&((1<<64)-1)
    return u64(value)
def encode(value):return json.dumps(value,separators=(',',':'),ensure_ascii=False).encode()
def blob(data):return u64(len(data))+data
def word_checksum(data):
    mask=(1<<64)-1;m=0xc6a4a7935bd1e995;h=(len(data)*m)&mask
    end=len(data)//8*8
    for at in range(0,end,8):
        k=(int.from_bytes(data[at:at+8],'little')*m)&mask;k^=k>>47;k=k*m&mask
        h=((h^k)*m)&mask
    if end<len(data):h=((h^int.from_bytes(data[end:],'little'))*m)&mask
    h^=h>>47;h=h*m&mask;h^=h>>47
    return u64(h)
def frame(magic,body,sequence):
    prefix=magic+u64(len(body))+u64(sequence)
    return prefix+(word_checksum(prefix+body) if magic in (b'AXDSB003',b'AXDTB003',b'AXDTB004',b'AXDTB005',b'AXDTB006',b'AXDSB004') else checksum(prefix+body))+body+u64(len(body)+48)+b'AXDONE01'
# Put frame (AXDTB005, or AXDTB006 with index entries or deletes): floor, event count, a packed null, the collection
# names, then per event one word (name index, operation, key and value
# lengths), the key and the packed value.
def put_head(names,count,floor=0,null=b'\1'):
    return u64(floor)+u64(count)+null+bytes([len(names)])+b''.join(bytes([len(n)])+n for n in names)
def put_event(name,operation,key,value):
    return u64(name|operation<<8|len(key)<<16|len(value)<<32)+key+value
def put_body(events,floor=0):
    """events: (collection, key, 'insert' or 'replace', document) in frame order."""
    names=[]
    for collection,_,_,_ in events:
        if collection.encode() not in names:names.append(collection.encode())
    return put_head(names,len(events),floor)+b''.join(
        put_event(names.index(c.encode()),{'insert':1,'replace':2}[op],k.encode(),packed_encode(d)) for c,k,op,d in events)
def header():
    prefix=b'AXDOC001'+u64(1)+bytes(range(16));return prefix+checksum(prefix)
CAT={'orders':{'fields':{},'indexes':{},'source':None,'pipeline':[]}}
def event(before,after,seq=1):return {'collection':'orders','key':'a','before':before,'after':after,'operation':'insert' if before is None else 'replace','sequence':seq,'ordinal':0,'endOfCommit':True}
def record_binary(collection=b'orders',key=b'a',raw=b'{"v":1}'):
    return u64(len(collection))+u64(len(key))+u64(len(raw))+collection+key+raw
def event_binary(before=b'null',after=b'{"v":1}',seq=1,ordinal=0,operation=1,ending=1):
    collection,key=b'orders',b'a'
    return b''.join(map(u64,[seq,ordinal,operation,ending,len(collection),len(key),len(before),len(after)]))+collection+key+before+after
def body(records=None,events=None,floor=0):
    if records is None:records=[record_binary()]
    if events is None:events=[event_binary()]
    return u64(floor)+blob(encode(CAT))+blob(b'[]')+u64(len(records))+b''.join(records)+u64(len(events))+b''.join(events)

def check_delete_delta_journal(binary, root, prior_binary=None):
    path = root / 'delete-delta'
    path.mkdir()
    journal = path / 'documents.axdb'
    journal.write_bytes(header())
    removed, retained = {'sku': 'gone'}, {'sku': 'kept'}
    setup = [cmd('create_collection'), cmd('batch', operations=[
        cmd('insert', key='a', document=removed), cmd('insert', key='b', document=retained)]),
        cmd('create_index', name='by_sku', fields={'sku': 1}, unique=True)]
    assert all(row['status'] == 0 for row in execute(prior_binary or binary, path, setup))
    prefix = journal.read_bytes()
    assert execute(binary, path, [cmd('delete', key='a')])[0]['status'] == 0
    identity = u64(6) + u64(1) + b'ordersa'
    delta = frame(b'AXDTB004', u64(0) + u64(1) + packed_encode(None) + identity, 4)
    assert journal.read_bytes() == prefix + delta
    reads = [cmd('get', key='a'), cmd('find', filter={'sku': 'kept'}, requireIndex=True),
             cmd('watch', after=3), cmd('verify')]
    rows = execute(binary, path, reads)
    assert [row['status'] for row in rows] == [404, 0, 0, 0], rows
    assert rows[1]['value']['records'] == [{'key': 'b', 'document': retained}], rows
    assert [e['before'] for e in rows[2]['value']] == [removed], rows
    assert execute(binary, path, [cmd('checkpoint')])[0]['status'] == 0
    assert execute(binary, path, reads) == rows

    for cut in (1, 32, len(delta)-1):
        journal.write_bytes(prefix + delta[:cut])
        assert execute(binary, path, [cmd('get', key='a')])[0]['value'] == removed
        assert journal.read_bytes() == prefix
    null = packed_encode(None)
    invalid = [u64(0) + u64(0) + null, u64(5) + u64(1) + null + identity,
        u64(0) + u64(1) + b'X' + identity,
        u64(0) + u64(1) + null + u64(6) + u64(1) + b'ordersz',
        u64(0) + u64(2) + null + identity + identity]
    for payload in invalid:
        damaged = prefix + frame(b'AXDTB004', payload, 4)
        journal.write_bytes(damaged)
        result = execute(binary, path, [cmd('get', key='a')], success=False)
        assert 'open failed: 84' in result.stderr, result
        assert journal.read_bytes() == damaged
    print('PASS exact delete delta bytes, legacy prefix replay, checkpoint, torn writes and checksummed invalid deletes', flush=True)

def check_put_journal(binary, root):
    path = root / 'put'
    path.mkdir()
    journal = path / 'documents.axdb'
    journal.write_bytes(header())
    assert all(row['status'] == 0 for row in execute(binary, path, [cmd('create_collection'), cmd('create_collection', 'items')]))
    prefix = journal.read_bytes()
    commits = [
        [cmd('batch', operations=[cmd('insert', key='a', document={'v': 1}), cmd('insert', 'items', key='x-é', document={'n': 'é'}),
                                  cmd('insert', key='b', document={'v': 2})])],
        [cmd('replace', key='a', document={'v': 3})],
        [cmd('batch', operations=[cmd('upsert', key='b', document={'v': 4}),
                                  cmd('insert', key='c', document={'v': [1, 2.5, 't', None, True]})])],
        [cmd('batch', operations=[cmd('insert', key='d', document={'v': 5}), cmd('replace', key='d', document={'v': 6}),
                                  cmd('replace', 'items', key='x-é', document={'n': 'ü'})])]]
    for operations in commits:
        assert all(row['status'] == 0 for row in execute(binary, path, operations))
    full = journal.read_bytes()
    watch = execute(binary, path, [cmd('watch', '', after=2)])[0]['value']
    sequences = list(range(3, 3 + len(commits)))
    assert sorted({e['sequence'] for e in watch}) == sequences, watch
    # Each image before a write is the one the earlier events left.
    latest = {}
    for e in watch:
        identity = (e['collection'], e['key'])
        assert e['before'] == latest.get(identity) and e['operation'] == ('insert' if e['before'] is None else 'replace'), e
        latest[identity] = e['after']
    assert latest == {('orders', 'a'): {'v': 3}, ('orders', 'b'): {'v': 4}, ('orders', 'c'): {'v': [1, 2.5, 't', None, True]},
                      ('orders', 'd'): {'v': 6}, ('items', 'x-é'): {'n': 'ü'}}, latest
    frames = [frame(b'AXDTB005', put_body([(e['collection'], e['key'], e['operation'], e['after'])
                                           for e in watch if e['sequence'] == s]), s) for s in sequences]
    assert full == prefix + b''.join(frames)
    reads = [cmd('get', key=k) for k in 'abcd'] + [cmd('get', 'items', key='x-é'), cmd('watch', '', after=0), cmd('verify')]
    rows = execute(binary, path, reads)
    assert all(row['status'] == 0 for row in rows), rows
    assert [row['value'] for row in rows[:5]] == [latest[('orders', k)] for k in 'abcd'] + [latest[('items', 'x-é')]], rows
    assert rows[5]['value'][-len(watch):] == watch, rows

    last = frames[-1]
    for cut in (1, 32, len(last) - 1):
        journal.write_bytes(full[:-len(last)] + last[:cut])
        assert execute(binary, path, [cmd('get', key='d')])[0]['status'] == 404
        assert journal.read_bytes() == full[:-len(last)]

    names = [b'orders']
    def one(name, operation, key, document):
        return put_event(name, operation, key, packed_encode(document))
    insert = one(0, 1, b'z', {'v': 1})
    valid = put_head(names, 1) + insert
    journal.write_bytes(full + frame(b'AXDTB005', valid, 7))
    assert execute(binary, path, [cmd('get', key='z'), cmd('watch', after=6)]) == [{'status': 0, 'value': {'v': 1}}, {'status': 0, 'value': [
        {'collection': 'orders', 'key': 'z', 'before': None, 'after': {'v': 1}, 'value': {'v': 1}, 'operation': 'insert',
         'sequence': 7, 'ordinal': 0, 'endOfCommit': True}]}]
    invalid = [put_head(names, 0),                                   # no events
        put_head(names, 1, floor=8) + insert,                          # floor after the sequence
        put_head(names, 1, null=b'\2') + insert,                       # not a packed null
        put_head([], 1) + insert,                                      # no names
        u64(0) + u64(1) + b'\1\1\0' + insert,                          # an empty name
        put_head([b'unknown'], 1) + insert,                            # not in the catalog
        put_head([b'orders', b'orders'], 1) + insert,                  # a repeated name
        put_head([b'\xff'], 1) + insert,                               # a name that is not UTF-8
        put_head(names, 1) + one(1, 1, b'z', {'v': 1}),                # name index past the table
        put_head(names, 1) + one(0, 0, b'z', {'v': 1}),                # operation 0
        put_head(names, 1) + one(0, 3, b'z', {'v': 1}),                # operation 3 (delete)
        put_head(names, 1) + one(0, 1, b'a', {'v': 1}),                # insert of a live key
        put_head(names, 1) + one(0, 2, b'z', {'v': 1}),                # replacement of a missing key
        put_head(names, 2) + insert + insert,                          # one key inserted twice
        put_head(names, 2) + one(0, 2, b'a', {'v': 7}) + one(0, 2, b'a', {'v': 8}),  # replaced twice
        put_head(names, 1) + one(0, 1, b'', {'v': 1}),                 # an empty key
        put_head(names, 1) + one(0, 1, b'\xff', {'v': 1}),             # a key that is not UTF-8
        put_head(names, 1) + one(0, 1, b'z', [1]),                     # not a document
        put_head(names, 1) + one(0, 1, b'z', None),
        put_head(names, 1) + put_event(0, 1, b'z', packed_encode({'v': 1})[:-1]),        # a cut value
        put_head(names, 1) + put_event(0, 1, b'z', packed_encode({'v': 1}) + b'x'),      # a value with a byte after it
        put_head(names, 1) + u64(1 << 8 | 1 << 16 | 1000 << 32) + b'z' + packed_encode({'v': 1}),  # value past the body
        put_head(names, 2) + insert,                                   # fewer events than counted
        valid + b'x',                                                  # bytes after the last event
        valid[:-1]]                                                    # a cut last event
    for i, payload in enumerate(invalid):
        damaged = full + frame(b'AXDTB005', payload, 7)
        journal.write_bytes(damaged)
        result = execute(binary, path, [cmd('get', key='a')], success=False)
        assert 'open failed: 84' in result.stderr, (i, result.returncode, result.stdout, result.stderr)
        assert journal.read_bytes() == damaged, i

    # A catalog change takes the general frame, which writes the entries of the
    # new index; an AXDTB005 frame after it is invalid.
    journal.write_bytes(full)
    assert execute(binary, path, [cmd('create_index', name='by_v', fields={'v': 1})])[0]['status'] == 0
    indexed = journal.read_bytes()
    assert indexed[len(full):len(full) + 8] == b'AXDTB003'
    damaged = indexed + frame(b'AXDTB005', valid, 8)
    journal.write_bytes(damaged)
    result = execute(binary, path, [cmd('get', key='a')], success=False)
    assert 'open failed: 84' in result.stderr and journal.read_bytes() == damaged, result

    # Later writes hold the documents alone (AXDTB006); recovery derives the
    # entries. A delete is an event with a key and no value.
    journal.write_bytes(indexed)
    assert execute(binary, path, [cmd('insert', key='e', document={'v': 9})])[0]['status'] == 0
    eight = frame(b'AXDTB006', put_body([('orders', 'e', 'insert', {'v': 9})]), 8)
    assert journal.read_bytes() == indexed + eight
    mixed = [cmd('delete', key='a'), cmd('replace', key='b', document={'v': 9.5}), cmd('insert', key='f', document={'v': 9})]
    assert execute(binary, path, [cmd('batch', operations=mixed)])[0]['status'] == 0
    nine = frame(b'AXDTB006', put_head(names, 3) + one(0, 2, b'b', {'v': 9.5}) + one(0, 1, b'f', {'v': 9}) + put_event(0, 3, b'a', b''), 9)
    assert journal.read_bytes() == indexed + eight + nine
    look = [cmd('get', key='a'), cmd('get', key='f'), cmd('find', filter={'v': 9}), cmd('find', filter={'v': 9.5}), cmd('find', filter={'v': 3}), cmd('watch', after=8), cmd('verify')]
    seen = execute(binary, path, look)
    assert seen[0] == {'status': 404, 'value': None} and seen[1]['value'] == {'v': 9} and seen[6]['status'] == 0, seen
    assert [[r['key'] for r in row['value']['records']] for row in seen[2:5]] == [['e', 'f'], ['b'], []], seen
    assert [(e['key'], e['before'], e['after'], e['operation'], e['endOfCommit']) for e in seen[5]['value']] == [
        ('b', {'v': 4}, {'v': 9.5}, 'replace', False), ('f', None, {'v': 9}, 'insert', False), ('a', {'v': 3}, None, 'delete', True)], seen
    for i, payload in enumerate([
            put_head(names, 1) + put_event(0, 3, b'z', b''),                              # a delete of a missing key
            put_head(names, 1) + put_event(0, 3, b'a', b'\0'),                            # a delete with a value
            put_head(names, 2) + put_event(0, 3, b'a', b'') + put_event(0, 3, b'a', b''),  # one key deleted twice
            put_head(names, 2) + put_event(0, 3, b'a', b'') + one(0, 1, b'a', {'v': 1}),   # deleted and inserted
            put_head(names, 2) + one(0, 2, b'a', {'v': 1}) + put_event(0, 3, b'a', b''),   # replaced and deleted
            put_head(names, 1) + one(0, 4, b'a', {'v': 1}),                                # operation 4
            put_head(names, 1) + one(0, 1, b'z', {'v': [[1]]}) + b'x',                     # bytes after the last event
            put_head(names, 1) + one(0, 1, b'z', {'v': {'w': 1}})]):                       # a value the index cannot hold
        damaged = indexed + frame(b'AXDTB006', payload, 8)
        journal.write_bytes(damaged)
        result = execute(binary, path, [cmd('get', key='b')], success=False)
        assert 'open failed: 84' in result.stderr, (i, result.returncode, result.stdout, result.stderr)
        assert journal.read_bytes() == damaged, i

    # A replacement after a checkpoint names the checkpoint's image.
    journal.write_bytes(full)
    assert execute(binary, path, [cmd('checkpoint')])[0]['status'] == 0
    assert execute(binary, path, reads[:5] + [cmd('verify')]) == rows[:5] + [rows[6]]
    checkpointed = journal.read_bytes()
    assert b'AXDTB005' not in checkpointed
    assert execute(binary, path, [cmd('replace', key='a', document={'v': 10})])[0]['status'] == 0
    assert journal.read_bytes().count(b'AXDTB005') == 1
    assert execute(binary, path, [cmd('get', key='a'), cmd('watch', after=6), cmd('verify')]) == [
        {'status': 0, 'value': {'v': 10}},
        {'status': 0, 'value': [{'collection': 'orders', 'key': 'a', 'before': {'v': 3}, 'after': {'v': 10}, 'value': {'v': 10},
                                 'operation': 'replace', 'sequence': 7, 'ordinal': 0, 'endOfCommit': True}]},
        rows[6]]
    print('PASS exact put frame bytes, before images from earlier frames and checkpoints, torn writes, general-frame fallback and',
          len(invalid), 'checksummed invalid puts', flush=True)

def main():
    binary=build('src/document_main.neo','zetadb-binary')
    with tempfile.TemporaryDirectory(prefix='zetadb-binary-') as folder:
        root=Path(folder)
        check_delete_delta_journal(binary, root)
        check_put_journal(binary, root)
        old={'catalog':CAT,'records':[{'collection':'orders','key':'a','document':{'v':1}}],'indexes':[],'events':[event(None,{'v':1})],'floor':0}
        update={'catalog':CAT,'indexes':[],'events':[event({'v':1},{'v':2},2)],'floor':0}
        for name,frames in [
            ('legacy',frame(b'AXDSNP01',encode(old),1)+frame(b'AXDTX001',encode(update),2)),
            ('packed-word',frame(b'AXDSB003',body(records=[record_binary(raw=packed_encode({'v':1}))],events=[event_binary(before=packed_encode(None),after=packed_encode({'v':1}))]),1)+frame(b'AXDTB003',body(records=[],events=[event_binary(before=packed_encode({'v':1}),after=packed_encode({'v':2}),seq=2,operation=2)]),2)),
            ('packed',frame(b'AXDSB002',body(records=[record_binary(raw=packed_encode({'v':1}))],events=[event_binary(before=packed_encode(None),after=packed_encode({'v':1}))]),1)+frame(b'AXDTB002',body(records=[],events=[event_binary(before=packed_encode({'v':1}),after=packed_encode({'v':2}),seq=2,operation=2)]),2)),
            ('binary',frame(b'AXDSB001',body(),1)+frame(b'AXDTB001',body(records=[],events=[event_binary(before=b'{"v":1}',after=b'{"v":2}',seq=2,operation=2)]),2)),
        ]:
            path=root/name;path.mkdir();(path/'documents.axdb').write_bytes(header()+frames)
            rows=execute(binary,path,[cmd('get',key='a'),cmd('upsert',key='a',document={'v':3}),{'op':'checkpoint'},cmd('watch',after=0),{'op':'verify'}])
            assert all(row['status']==0 for row in rows) and rows[0]['value']=={'v':2},rows
            assert [e['after'] for e in rows[3]['value']]==[{'v':1},{'v':2},{'v':3}],rows
            assert (path/'documents.axdb').read_bytes()[40:48]==b'AXDSB004'
            assert execute(binary,path,[cmd('get',key='a')])[0]['value']=={'v':3}
        malformed=[body(floor=-1),body(floor=2),body(records=[record_binary(key=b'')]),body(records=[record_binary(key=b'\xff')]),
                   body(records=[record_binary(collection=b'unknown')]),body(records=[record_binary(raw=b'[]')]),body(records=[record_binary(raw=b'{bad}')]),
                   body(records=[record_binary(),record_binary()]),body(events=[event_binary(seq=0)]),body(events=[event_binary(seq=2)]),
                   body(events=[event_binary(ordinal=-1)]),body(events=[event_binary(operation=99)]),body(events=[event_binary(ending=2)]),
                   body(events=[event_binary(before=b'[]')]),body(events=[event_binary(after=b'42')]),body()+b'garbage']
        good=body()
        for at in [8,8+len(blob(encode(CAT))),8+len(blob(encode(CAT)))+len(blob(b'[]'))]:
            malformed.append(good[:at]+u64((1<<63)-1)+good[at+8:])
            malformed.append(good[:at]+u64(-1)+good[at+8:])
        for i,invalid in enumerate(malformed):
            path=root/('bad-'+str(i));path.mkdir();(path/'documents.axdb').write_bytes(header()+frame(b'AXDSB001',invalid,1))
            result=execute(binary,path,[cmd('get',key='a')],success=False)
            assert 'open failed: 84' in result.stderr,(i,result.returncode,result.stdout,result.stderr)
        for i,raw in enumerate([b'\0',b'\6'+b'\xff'*12,packed_encode({'v':1})[:-1],packed_encode([1]),packed_encode({'v':1})+b'x']):
            path=root/('bad-packed-'+str(i));path.mkdir();(path/'documents.axdb').write_bytes(header()+frame(b'AXDSB003',body(records=[record_binary(raw=raw)],events=[]),1))
            result=execute(binary,path,[cmd('get',key='a')],success=False)
            assert 'open failed: 84' in result.stderr,(i,result.returncode,result.stderr)
        # Correct checksum, but invalid commit sequence/ordinal/end markers.
        for i,invalid_event in enumerate([event_binary(seq=1),event_binary(seq=2,ordinal=1),event_binary(seq=2,ending=0)]):
            path=root/('bad-journal-'+str(i));path.mkdir();(path/'documents.axdb').write_bytes(header()+frame(b'AXDSB001',body(),1)+frame(b'AXDTB001',body(records=[],events=[invalid_event]),2))
            execute(binary,path,[cmd('get',key='a')],success=False)
    print('PASS independent legacy JSON and binary checkpoints/journals, mixed-version updates, checkpoint conversion and restart;',len(malformed)+8,'checksummed malformed frames rejected',flush=True)
if __name__=='__main__':main()
