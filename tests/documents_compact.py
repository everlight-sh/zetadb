#!/usr/bin/env python3
"""Independent compact snapshot bytes, table references and malformed frames."""
import json,random,struct,tempfile
from pathlib import Path
from documents_smoke import build,cmd,execute
from documents_binary import u64,blob,encode,frame,header,CAT,event
from documents_packed import encode as packed

def u32(value):return struct.pack('<I',value & 0xffffffff)
def compact_body(catalog,records,events,floor=0):
    strings=[];string_ids={};values=[];value_ids={}
    def string(value):
        raw=value.encode()
        if raw not in string_ids:string_ids[raw]=len(strings);strings.append(raw)
        return string_ids[raw]
    def document(value):
        raw=packed(value)
        if raw not in value_ids:value_ids[raw]=len(values);values.append(raw)
        return value_ids[raw]
    row_refs=[(string(c),string(k),document(d)) for c,k,d in records]
    event_refs=[(e['sequence'],e['ordinal'],e['operation']+(8 if e['endOfCommit'] else 0),string(e['collection']),string(e['key']),document(e['before']),document(e['after'])) for e in events]
    return table_body(catalog,strings,values,row_refs,event_refs,floor)
def table_body(catalog,strings,values,rows,events,floor=0):
    return (u64(floor)+blob(catalog if isinstance(catalog,bytes) else encode(catalog))+blob(b'[]')+u64(len(strings))+b''.join(blob(x) for x in strings)+u64(len(values))+b''.join(blob(x) for x in values)+u64(len(rows))+b''.join(b''.join(map(u32,r)) for r in rows)+u64(len(events))+b''.join(u64(e[0])+u64(e[1])+b''.join(map(u32,e[2:])) for e in events))
def read_snapshot(data):
    assert data[:8]==b'AXDOC001' and data[40:48]==b'AXDSB004'
    size=struct.unpack_from('<Q',data,48)[0];revision=struct.unpack_from('<Q',data,56)[0];body=data[72:72+size]
    assert len(data)==88+size and data==header()[:16]+data[16:40]+frame(b'AXDSB004',body,revision)
    at=8
    def number():
        nonlocal at
        value=struct.unpack_from('<Q',body,at)[0];at+=8;return value
    def span():
        nonlocal at
        size=number();raw=body[at:at+size];at+=size;assert len(raw)==size;return raw
    floor=struct.unpack_from('<Q',body,0)[0];catalog=json.loads(span());indexes=json.loads(span());assert indexes==[]
    strings=[span() for _ in range(number())];values=[span() for _ in range(number())]
    count=number();rows=[]
    for _ in range(count):rows.append(struct.unpack_from('<III',body,at));at+=12
    count=number();events=[]
    for _ in range(count):events.append(struct.unpack_from('<qqIIIII',body,at));at+=36
    assert at==len(body)
    return body,revision,catalog,strings,values,rows,events,floor

def main():
    binary=build('src/document_main.neo','zetadb-compact')
    rng=random.Random(261029)
    with tempfile.TemporaryDirectory(prefix='zetadb-compact-') as temp:
        root=Path(temp);names=['orders','é\n"\\'];keys=[f'k{i}\x00é' for i in range(80)]
        pool=[{'x':1,'label':'same'}, {'x':None,'nested':[True,False,[],{}]}, {'x':-2**63,'s':'\x00\n"\\😀'}, {'x':2**63-1,'f':1.25}]
        records=[(names[i%2],key,rng.choice(pool)) for i,key in enumerate(keys)]
        initial={(c,k):v for c,k,v in records};current=dict(initial)
        updates={identity:{'new':i,'nested':rng.choice(pool)} for i,identity in enumerate(initial) if i%3==0}
        deletes=[identity for i,identity in enumerate(initial) if i%7==0]
        commands=[cmd('create_collection',name) for name in names]
        commands += [cmd('batch',operations=[cmd('upsert',c,key=k,document=v) for c,k,v in records]),cmd('batch',operations=[cmd('replace',c,key=k,document=v) for (c,k),v in reversed(list(updates.items()))]),cmd('batch',operations=[cmd('delete',c,key=k) for c,k in reversed(deletes)]),cmd('watch','',after=0,limit=1000),cmd('compact')]
        expected=[]
        def append(changes,sequence):
            for i,(c,k,b,a,op) in enumerate(changes):expected.append(dict(collection=c,key=k,before=b,after=a,operation=op,sequence=sequence,ordinal=i,endOfCommit=i==len(changes)-1))
        for i,c in enumerate(names):append([(c,'',None,None,4)],i+1)
        append([(c,k,None,v,1) for c,k,v in records],3)
        append([(c,k,current[(c,k)],updates[(c,k)],2) for c,k,_ in records if (c,k) in updates],4);current.update(updates)
        append([(c,k,current[(c,k)],None,3) for c,k,_ in records if (c,k) in deletes],5)
        for identity in deletes:current.pop(identity)
        final=[(c,k,current[(c,k)]) for c,k,_ in records if (c,k) in current]
        path=root/'model';responses=execute(binary,path,commands);assert all(r['status']==0 for r in responses)
        body,revision,catalog,strings,values,row_refs,event_refs,floor=read_snapshot((path/'documents.axdb').read_bytes())
        assert revision==5 and set(catalog)==set(names) and floor==0
        catalog_raw=body[16:16+struct.unpack_from('<Q',body,8)[0]]
        assert json.loads(catalog_raw)==catalog
        assert body==compact_body(catalog_raw,final,expected),(len(body),len(compact_body(catalog_raw,final,expected)))
        assert len(strings)==len(set(strings)) and len(values)==len(set(values))
        assert [(strings[c].decode(),strings[k].decode(),values[d]) for c,k,d in row_refs]==[(c,k,packed(v)) for c,k,v in final]
        opnames={1:'insert',2:'replace',3:'delete',4:'reset',5:'drop'}
        for actual,wanted in zip(responses[5]['value'],expected):
            wanted={**wanted,'operation':opnames[wanted['operation']],'key':wanted['key'] or None,'value':wanted['before'] if wanted['after'] is None else wanted['after']}
            assert actual==wanted,(actual,wanted)
        assert len(responses[5]['value'])==len(expected)
        # Reopen compact state, append the existing journal format, checkpoint,
        # reopen again, and compare full records and history.
        c,k,_=final[0];updated={'saved':'after compact','n':42}
        responses=execute(binary,path,[cmd('get',c,key=k),cmd('replace',c,key=k,document=updated),cmd('watch','',after=5),cmd('compact')])
        assert responses[0]['value']==current[(c,k)] and responses[2]['value'][0]['after']==updated
        assert execute(binary,path,[cmd('get',c,key=k)])[0]['value']==updated
        print('PASS compact bytes exactly match independent encoder; shared tables, complete record/event model, escaped binary identities, nested values and compact/journal/checkpoint restart',flush=True)

        empty=root/'empty';assert execute(binary,empty,[cmd('compact'),cmd('verify')])[1]['status']==0
        decoded=read_snapshot((empty/'documents.axdb').read_bytes());assert decoded[1]==0 and decoded[3:7]==([],[],[],[])
        dropped=root/'dropped';rows=execute(binary,dropped,[cmd('create_collection','gone'),cmd('drop_collection','gone'),cmd('compact')]);assert all(r['status']==0 for r in rows)
        history=execute(binary,dropped,[cmd('watch','',after=0)])[0]['value'];assert [e['operation'] for e in history]==['reset','drop']
        print('PASS empty compact checkpoint and history for a dropped collection survive reopen',flush=True)

        good=table_body(CAT,[b'orders',b'a'],[packed(None),packed({'v':1})],[(0,1,1)],[(1,0,9,0,1,0,1)])
        malformed=[good+b'garbage']+[good[:i] for i in range(len(good))]
        for values in [[b'\0'],[packed([1])],[packed({'v':1})[:-1]]]:malformed.append(table_body(CAT,[b'orders',b'a'],values,[(0,1,0)],[]))
        for strings in [[b'orders',b'\xff'],[b'orders',b''],[b'unknown',b'a'],[b'x'*256,b'a']]:malformed.append(table_body(CAT,strings,[packed({'v':1})],[(0,1,0)],[]))
        for row in [(2,1,1),(0,2,1),(0,1,2),(0xffffffff,1,1)]:malformed.append(table_body(CAT,[b'orders',b'a'],[packed(None),packed({'v':1})],[row],[]))
        for ev in [(0,0,9,0,1,0,1),(2,0,9,0,1,0,1),(1,-1,9,0,1,0,1),(1,0,0,0,1,0,1),(1,0,14,0,1,0,1),(1,0,9,2,1,0,1),(1,0,9,0,2,0,1),(1,0,9,0,1,2,1),(1,0,9,0,1,0,2),(1,0,10,0,1,0,1)]:malformed.append(table_body(CAT,[b'orders',b'a'],[packed(None),packed({'v':1})],[(0,1,1)],[ev]))
        malformed.append(table_body(CAT,[b'orders',b'a'],[packed({'v':1})],[(0,1,0),(0,1,0)],[]))
        # Every count is bounded by the remaining checksummed body before allocation.
        at=8+len(blob(encode(CAT)))+len(blob(b'[]'));count_offsets=[at];at+=8
        for raw in [b'orders',b'a']:at+=len(blob(raw))
        count_offsets.append(at);at+=8
        for raw in [packed(None),packed({'v':1})]:at+=len(blob(raw))
        count_offsets.append(at);at+=8+12;count_offsets.append(at)
        for offset in count_offsets:
            for count in [-1,2**63-1,2**32]:malformed.append(good[:offset]+u64(count)+good[offset+8:])
        malformed += [u64(-1)+good[8:],u64(2)+good[8:]]
        for i,body in enumerate(malformed):
            path=root/f'bad-{i}';path.mkdir();(path/'documents.axdb').write_bytes(header()+frame(b'AXDSB004',body,1))
            result=execute(binary,path,[cmd('get',key='a')],success=False);assert 'open failed: 84' in result.stderr,(i,result.stderr)
        print(f'PASS {len(malformed)} checksummed compact frame truncations, invalid table indices/counts/UTF-8/value types/event metadata and duplicate records rejected',flush=True)
if __name__=='__main__':main()
