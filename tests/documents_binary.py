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
    return prefix+(word_checksum(prefix+body) if magic in (b'AXDSB003',b'AXDTB003',b'AXDTB004',b'AXDSB004') else checksum(prefix+body))+body+u64(len(body)+48)+b'AXDONE01'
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

def main():
    binary=build('src/document_main.neo','zetadb-binary')
    with tempfile.TemporaryDirectory(prefix='zetadb-binary-') as folder:
        root=Path(folder)
        check_delete_delta_journal(binary, root)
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
