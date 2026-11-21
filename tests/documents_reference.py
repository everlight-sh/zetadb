#!/usr/bin/env python3
"""Reference checkpoints: independent frame decoding, lazy/eager/fallback recovery and damage."""
import json,random,shutil,struct,tempfile
from pathlib import Path
from documents_smoke import build,cmd,execute
from documents_binary import word_checksum
from documents_packed import encode as packed

NAMES=['orders','é"\\\n']

def workload(rng):
    commands=[cmd('create_collection',name) for name in NAMES]
    commands+=[cmd('define_fields',fields={'total':{'$multiply':['$qty','$price']}}),
               cmd('create_computed','summary',source='orders',pipeline=[{'$group':{'_id':'$team','sum':{'$sum':'$total'},'n':{'$count':{}}}}])]
    keys=[f'k{i}\x00é' for i in range(120)]
    commands.append(cmd('batch',operations=[cmd('upsert',NAMES[i%2],key=k,document={'qty':i%9,'price':3,'team':i%5,'s':'😀'*(i%3)}) for i,k in enumerate(keys)]))
    for turn in range(6):
        ops=[]
        for _ in range(rng.randrange(3,15)):
            i=rng.randrange(len(keys))
            ops.append(cmd('delete',NAMES[i%2],key=keys[i]) if rng.randrange(5)==0 else cmd('upsert',NAMES[i%2],key=keys[i],document={'qty':rng.randrange(20),'price':3,'team':rng.randrange(5)}))
        commands.append(cmd('batch',operations=ops))
    commands.append(cmd('upsert',key='solo',document={'qty':4,'price':2,'team':1}))
    return commands

def queries():
    out=[cmd('aggregate','summary',pipeline=[{'$sort':{'_id':1}}]),
         cmd('aggregate',pipeline=[{'$group':{'_id':'$team','sum':{'$sum':'$total'},'n':{'$count':{}}}},{'$sort':{'_id':1}}])]
    out+=[cmd('find',name,limit=1000) for name in NAMES+['summary']]
    out+=[cmd('watch','',after=0,limit=100000),cmd('get',key='solo'),cmd('stats')]
    return out

def clean(rows):
    for row in rows:
        row.pop('elapsed_ns',None)
        if isinstance(row.get('value'),dict):row['value'].pop('cursor',None)
        if isinstance(row.get('value'),dict) and 'residentEstimate' in row['value']:row['value'].pop('residentEstimate')
    return rows

def frame_at(data):
    hint=struct.unpack_from('<Q',data,120)[0];assert data[hint:hint+8]==b'AXDSR005',hint
    length,revision,check=struct.unpack_from('<QqQ',data,hint+8);body=data[hint+32:hint+32+length]
    assert struct.unpack_from('<Q',data,hint+32+length)[0]==length+48 and data[hint+40+length:hint+48+length]==b'AXDONE01'
    assert word_checksum(data[hint:hint+24]+body)==struct.pack('<Q',check)
    return hint,revision,body

def decode(data,hint,body):
    at=0
    def number(width=8):
        nonlocal at
        value=int.from_bytes(body[at:at+width],'little');at+=width;return value
    def span():
        size=number();nonlocal at;raw=body[at:at+size];at+=size;return raw
    floor=number();catalog=json.loads(span());indexes=json.loads(span())
    records=[struct.unpack_from('<IIQIIQ',body,at+32*i) for i in range(number())];at+=32*len(records)
    names=[span().decode() for _ in range(number())];stats=[struct.unpack_from('<QQ',body,at+16*i) for i in range(len(names))];at+=16*len(names)
    history_at,history_size,count=struct.unpack_from('<QQQ',body,at);at+=24
    assert at==len(body)
    # The history frame immediately precedes the reference frame.
    assert history_at+history_size==hint and data[history_at:history_at+8]==b'AXDSH005'
    length=history_size-48;history=data[history_at+32:history_at+32+length]
    assert word_checksum(data[history_at:history_at+24]+history)==data[history_at+24:history_at+32]
    assert struct.unpack_from('<Q',history,0)[0]==count and length==8+64*count
    events=[struct.unpack_from('<qqIIQIIQQII',history,8+64*i) for i in range(count)]
    def piece(offset,size):
        assert 128<=offset and offset+size<=history_at;return data[offset:offset+size]
    rows=[(names[n],piece(ka,kl).decode(),piece(va,vl)) for n,kl,ka,vl,zero,va in records if zero==0]
    assert len(rows)==len(records)
    for i,name in enumerate(names):
        assert stats[i]==(sum(1 for r in rows if r[0]==name),sum(len(r[2]) for r in rows if r[0]==name)),(name,stats[i])
    changes=[]
    for seq,ordinal,flags,n,ka,kl,bl,ba,aa,al,zero in events:
        assert zero==0;changes.append((names[n],piece(ka,kl).decode() if kl else None,piece(ba,bl),piece(aa,al),flags&7,seq,ordinal,flags>=8))
    return floor,catalog,rows,changes

def check_lazy_checkpoint(binary, root, prior=None):
    path=root/'lazy-checkpoint'
    count=65536
    document={'team':0,'qty':1}
    seed=cmd('batch',operations=[cmd('insert',key=str(i),document=document) for i in range(count)])
    group={'$group':{'_id':'$team','sum':{'$sum':'$qty'},'n':{'$count':{}}}}
    source=cmd('aggregate',pipeline=[group,{'$sort':{'_id':1}}])
    maintained=cmd('aggregate','summary',pipeline=[{'$sort':{'_id':1}}])
    setup=[cmd('create_collection'),seed,cmd('create_computed','summary',source='orders',pipeline=[group])]
    rows=execute(binary,path,setup+[cmd('checkpoint'),source,maintained])
    expected={'status':0,'value':[{'_id':0,'sum':count,'n':count}]}
    assert all(row['status']==0 for row in rows) and rows[-2:]==[expected,expected],rows
    filename=path/'documents.axdb'
    data=filename.read_bytes()
    hint=-struct.unpack_from('<q',data,120)[0]
    assert 128<hint and data[hint:hint+8]==b'AXDSH005',hint
    length,revision=struct.unpack_from('<Qq',data,hint+8)
    body=data[hint+32:hint+32+length]
    assert revision==3 and len(body)<4096 and body[:8]==b'AXDLZ006'
    assert word_checksum(data[hint:hint+24]+body)==data[hint+24:hint+32]
    size=struct.unpack_from('<Q',body,8)[0]
    assert json.loads(body[16:16+size])=={'orders':[count,len(packed(document))*count]}
    assert execute(binary,path,[source,maintained])==[expected,expected]
    probe=[source,maintained,cmd('get',key='13',benchmark=True),cmd('get',key='missing',benchmark=True),
           cmd('count'),cmd('watch',after=0,limit=3)]
    recovered=clean(execute(binary,path,probe))
    assert [row['status'] for row in recovered]==[0,0,0,404,0,0],recovered
    assert recovered[2]['value']==document and recovered[4]['value']==count, recovered
    assert [e['after'] for e in recovered[-1]['value'] if e['key'] is not None]==[document,document]
    if prior is not None:
        assert clean(execute(prior,path,probe))==recovered
    corrupt=root/'lazy-corrupt'
    corrupt.mkdir()
    damaged=bytearray(data)
    damaged[hint+38]^=1
    (corrupt/'documents.axdb').write_bytes(damaged)
    result=execute(binary,corrupt,[source],success=False)
    assert result.stdout=='' and (corrupt/'documents.axdb').read_bytes()==damaged
    source_damage=root/'lazy-source-damage'
    source_damage.mkdir()
    damaged=bytearray(data)
    frame=128
    while struct.unpack_from('<Q',damaged,frame+16)[0]!=2:
        frame+=48+struct.unpack_from('<Q',damaged,frame+8)[0]
    damaged[frame+32+struct.unpack_from('<Q',damaged,frame+8)[0]//2]^=1
    (source_damage/'documents.axdb').write_bytes(damaged)
    result=execute(binary,source_damage,[source,cmd('get',key='13')],success=False)
    responses=[json.loads(line) for line in result.stdout.splitlines()]
    assert responses==[expected,{'status':84,'value':None}],responses
    stale=root/'lazy-stale'
    stale.mkdir()
    flipped=bytearray(data)
    struct.pack_into('<q',flipped,120,hint)
    (stale/'documents.axdb').write_bytes(flipped)
    assert clean(execute(binary,stale,probe))==recovered
    after=execute(binary,path,[cmd('snapshot'),cmd('upsert',key='new',document={'team':0,'qty':2}),
                               cmd('get',key='new'),cmd('get',key='new',snapshot=0),cmd('checkpoint')])
    assert [r['status'] for r in after]==[0,0,0,404,0] and after[2]['value']['qty']==2,after
    assert execute(binary,path,[source,maintained])==[
        {'status':0,'value':[{'_id':0,'sum':count+2,'n':count+1}]}]*2
    # Materialize the checkpoint before exercising the in-memory key filter.
    # Insert keys below and above the old prefix bounds, then force an
    # unhinted lookup and verify a retained snapshot cannot see the new keys.
    lower='\x00edge'
    upper='é-edge-long'
    edges=execute(binary,path,[cmd('snapshot'),cmd('get',key=lower),cmd('get',key=upper),
        cmd('get',key='13x'),cmd('upsert',key=lower,document=document),cmd('get',key=lower),
        cmd('upsert',key=upper,document=document),cmd('get',key=upper),
        cmd('get',key=lower,snapshot=0),cmd('get',key=upper,snapshot=0),cmd('get',key='13')])
    assert [row['status'] for row in edges]==[0,404,404,404,0,0,0,0,404,404,0],edges
    assert all(edges[i]['value']==document for i in (5,7,10)),edges
    print('PASS small lazy checkpoint, exact source statistics, older reader, damaged frame, stale hint, snapshots and later commits',flush=True)


def check_point_replay(binary, root):
    path=root/'point-replay'
    write=lambda name,key,value: cmd('upsert',name,key=key,document={'sku':key,'value':value})
    get=lambda name,key: cmd('get',name,key=key)
    commands=[cmd('create_collection'),cmd('create_collection','other'),
              cmd('create_index',name='sku',fields={'sku':1},unique=True),
              cmd('batch',operations=[write('orders','same',1),write('orders','gone',2),
                                      write('other','same',3),write('other','other',4)]),
              cmd('delete',key='gone'),write('orders','same',5),cmd('checkpoint')]
    assert all(row['status']==0 for row in execute(binary,path,commands))
    assert b'AXDTB004' in (path/'documents.axdb').read_bytes()
    reads=[get('orders','same'),get('other','same'),get('orders','gone'),get('orders','missing'),
           get('other','other'),get('orders','same')]
    values=[{'sku':'same','value':5},{'sku':'same','value':3},None,None,{'sku':'other','value':4},{'sku':'same','value':5}]
    assert execute(binary,path,reads)==[{'status':404 if value is None else 0,'value':value} for value in values]
    rows=execute(binary,path,[*reads,cmd('drop_collection'),get('orders','same'),
                              cmd('create_collection'),get('orders','same'),
                              write('orders','same',9),get('orders','same')])
    changed=rows[len(reads):]
    missing={'status':404,'value':None}
    assert all(row['status']==0 for row in changed[::2]),changed
    assert changed[1::2]==[missing,missing,{'status':0,'value':{'sku':'same','value':9}}],changed
    print('PASS cold point replay across replaces, delete frames, collection identities, full recovery and later collection changes',flush=True)


def main():
    binary=build('src/document_main.neo','zetadb-reference');rng=random.Random(291030)
    commands=workload(rng);queried=queries()
    with tempfile.TemporaryDirectory(prefix='zetadb-reference-') as temp:
        root=Path(temp);ref=root/'reference';twin=root/'twin'
        before=clean(execute(binary,ref,commands+queried))[len(commands):]
        assert execute(binary,ref,[cmd('checkpoint')])[0]['status']==0
        assert all(r['status']==0 for r in execute(binary,twin,commands+[cmd('compact')]))
        data=(ref/'documents.axdb').read_bytes()
        hint,revision,body=frame_at(data)
        floor,catalog,rows,changes=decode(data,hint,body)
        # Every record/event reference names exactly the typed bytes of the
        # independently queried state and history.
        found={(name,item['key']):item['document'] for name,result in zip(NAMES+['summary'],before[2:5]) for item in result['value']['records']}
        assert {(c,k):raw for c,k,raw in rows}=={identity:packed(doc) for identity,doc in found.items()}
        watched=before[5]['value']
        assert len(changes)==len(watched)
        op={'insert':1,'replace':2,'delete':3,'reset':4,'drop':5}
        for (c,k,b,a,operation,seq,ordinal,end),e in zip(changes,watched):
            assert (c,k,operation,seq,ordinal,end)==(e['collection'],e['key'],op[e['operation']],e['sequence'],e['ordinal'],e['endOfCommit'])
            assert b==packed(e['before']) and a==packed(e['after'])
        assert set(catalog)==set(NAMES+['summary']) and floor==0 and revision==len(commands)
        expected=clean(execute(binary,twin,queried))
        assert expected==before,'compacted twin differs from pre-checkpoint state'
        # Lazy reopen (aggregates first), eager full load (others) and repeated reopen.
        assert clean(execute(binary,ref,queried))==expected
        assert clean(execute(binary,ref,list(reversed(queried))))==list(reversed(expected))
        print(f'PASS independent AXDSR005 decode: {len(rows)} records and {len(changes)} events reference exact typed bytes; lazy and complete reopen equal a compacted twin',flush=True)
        def variant(name,mutate):
            target=root/name;shutil.copytree(ref,target);path=target/'documents.axdb'
            raw=bytearray(path.read_bytes());mutate(raw);path.write_bytes(bytes(raw));return target,path,bytes(raw)
        target,_,_=variant('bad-hint',lambda raw:raw.__setitem__(slice(120,128),struct.pack('<Q',hint+8)))
        assert clean(execute(binary,target,queried))==expected
        target,_,_=variant('old-hint',lambda raw:raw.__setitem__(slice(120,128),struct.pack('<Q',128)))
        assert clean(execute(binary,target,queried))==expected
        def tear(raw):
            ends=[(struct.unpack_from('<Q',raw,at+8)[0],at) for at in (40,80)];raw[max(ends)[1]+12]^=0x55
        target,_,_=variant('torn-root',tear)
        assert clean(execute(binary,target,queried))==expected
        print('PASS invalid/stale hints and a torn reference root fall back to journal replay with identical results',flush=True)
        def damage_frame(raw):raw[hint+32+len(body)//2]^=0x01
        target,path,damaged=variant('bad-frame',damage_frame)
        result=execute(binary,target,[cmd('get',key='solo')],success=False)
        assert result.returncode!=0 and path.read_bytes()==damaged,(result.returncode,result.stdout)
        # Damaged bytes of a source document in an earlier frame: a lazy open
        # still serves the maintained view, but anything needing the complete
        # state fails verification instead of returning data.
        first=struct.unpack_from('<IIQIIQ',body,24+struct.unpack_from('<Q',body,8)[0]+struct.unpack_from('<Q',body,16+struct.unpack_from('<Q',body,8)[0])[0]+8)
        def damage_value(raw):raw[first[5]]^=0x01
        target,path,damaged=variant('bad-value',damage_value)
        result=execute(binary,target,[queried[0],cmd('get',key='solo')],success=False)
        rows_out=[json.loads(line) for line in result.stdout.splitlines()]
        # Either the open itself rejects the damage (when the maintained rows
        # share the damaged frame) or only the lazily served aggregate succeeds;
        # no response ever carries data from the damaged frame.
        assert all(row['status']!=0 or row['value']==expected[0]['value'] for row in rows_out[:1]),rows_out[:1]
        assert all(row['status']!=0 for row in rows_out[1:]),rows_out
        print('PASS damaged reference frame is rejected unmodified; a damaged source document never reaches a query after lazy open',flush=True)
        # Further commits, a second reference checkpoint and reopen.
        more=[cmd('upsert',key='after',document={'qty':1,'price':1,'team':2}),cmd('delete',key='solo'),cmd('checkpoint')]
        assert all(r['status']==0 for r in execute(binary,ref,more))
        assert all(r['status']==0 for r in execute(binary,twin,more[:2]+[cmd('compact')]))
        assert clean(execute(binary,ref,queried))==clean(execute(binary,twin,queried))
        print('PASS commits after a reference checkpoint, a second checkpoint and reopen equal the compacted twin',flush=True)
        check_lazy_checkpoint(binary,root)
        check_point_replay(binary,root)
if __name__=='__main__':main()
