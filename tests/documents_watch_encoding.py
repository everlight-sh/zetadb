#!/usr/bin/env python3
"""Direct feed encoding versus the generic path and an independent event model."""
import json,random,tempfile
from pathlib import Path
from documents_smoke import build,execute,cmd,ENV

def check_large_commands(binary, root):
    import subprocess

    path=root/'large-commands'
    source=root/'large.json'
    insert=cmd('batch',operations=[cmd('insert',key=str(i),document={'qty':1}) for i in range(1100)])
    replace=cmd('batch',operations=[
        cmd('upsert',key='0',document={'qty':2}),
        cmd('replace',key='0',document={'qty':3}),
        cmd('replace',key='1',document={'qty':4}),
    ])
    commands=[cmd('create_collection'),insert,cmd('snapshot'),replace,
              cmd('get',key='0'),cmd('get',key='0',snapshot=0),
              cmd('watch',after=2,ordinal=510,limit=5000)]
    encoded=list(map(json.dumps,commands))
    encoded[1]=encoded[1].replace('"operations": [','"operations": ['+' '*(8*1024*1024),1)
    payload='[ '+','.join(encoded)+']'
    source.write_text(payload+'invalid trailing bytes')
    failed=subprocess.run([binary,path,source],env=ENV,capture_output=True,timeout=90)
    assert failed.returncode and not failed.stdout
    assert execute(binary,path,[cmd('get',key='0')])==[{'status':404,'value':None}]
    source.write_text(payload)
    output=subprocess.check_output([binary,path,source],env=ENV,timeout=90)
    replies=[json.loads(line) for line in output.splitlines()]
    assert len(replies)==len(commands) and all(reply['status']==0 for reply in replies)
    assert [r['value'] for r in replies[4:6]]==[{'qty':3},{'qty':1}]
    events=replies[-1]['value']
    assert events[0]['ordinal']==511 and len(events)==591
    assert [(e['key'],e['before'],e['after']) for e in events[-2:]]==[
        ('0',{'qty':1},{'qty':3}),('1',{'qty':1},{'qty':4})]
    assert execute(binary,path,[commands[-1]])==[replies[-1]]
    mixed=cmd('batch',operations=[cmd('replace',key='1',document={'qty':5}),
                                  cmd('upsert',key='new',document={'qty':6})])
    assert [r['value'] for r in execute(binary,path,[mixed,cmd('get',key='1'),cmd('get',key='new')])]==[
        4,{'qty':5},{'qty':6}]
    assert not list(path.glob('.commands-*'))
    print('PASS large script validation before execution, sparse replacements, mixed fallback, snapshots and compact history resume',flush=True)

def check(binary,root):
    rng=random.Random(261027)
    collection='orders\n"\\café'
    atoms=[None,False,True,0,-1,-2**63,2**63-1,1.25,1e120,'','\x00\t\n"\\é😀',[],{}]
    def value(depth=0):
        if depth>2 or rng.randrange(3)==0:return rng.choice(atoms)
        if rng.randrange(2):return [value(depth+1) for _ in range(rng.randrange(5))]
        return {f'field{i}\n"é':value(depth+1) for i in range(rng.randrange(5))}
    model={f'k{i}\n"\\é':{'value':value()} for i in range(180)}
    commands=[cmd('create_collection',collection),cmd('batch',collection,operations=[cmd('insert',collection,key=k,document=v) for k,v in model.items()])]
    changed={k:{'updated':value()} for k in list(model)[::3]}
    deleted=list(model)[1::7]
    commands += [cmd('batch',collection,operations=[cmd('replace',collection,key=k,document=v) for k,v in changed.items()]),cmd('batch',collection,operations=[cmd('delete',collection,key=k) for k in deleted])]
    requests=[dict(after=0),dict(after=0,limit=1),dict(after=1,limit=19),dict(after=2,ordinal=7,limit=33),dict(after=3,ordinal=0),dict(after=4)]
    for options in requests:
        commands += [cmd('watch',collection,**options),cmd('watch',collection,filter={'$and':[{}]},**options)]
    replies=execute(binary,root/'watch-encoding',commands)
    assert all(v['status']==0 for v in replies),replies
    for i in range(4,len(replies),2):
        assert replies[i]['value']==replies[i+1]['value'],(i,replies[i:i+2])
    events=[e for e in replies[4]['value'] if e['key'] is not None]
    expected={}
    for event in events:
        key=event['key']
        assert event['collection']==collection
        assert event['before']==expected.get(key),(key,event,expected.get(key))
        assert event['value']==(event['before'] if event['after'] is None else event['after'])
        if event['after'] is None:expected.pop(key,None)
        else:expected[key]=event['after']
    final={**model,**changed}
    for key in deleted:final.pop(key,None)
    assert expected==final
    assert len(events)==len(model)+len(changed)+len(deleted)
    print('PASS direct/generic watch equality, complete independent before/after/value model, escaped Unicode keys, nested values and six resume/limit boundaries',flush=True)

def main():
    import os
    binary=Path(os.environ['ZETADB_WATCH_BINARY']) if 'ZETADB_WATCH_BINARY' in os.environ else build('src/document_main.neo','zetadb-watch-encoding')
    with tempfile.TemporaryDirectory(prefix='zetadb-watch-encoding-') as tmp:
        root=Path(tmp)
        check(binary,root)
        check_large_commands(binary,root)
        documents=[cmd('insert',key=str(i),document={'text':'é"\n','i':i}) for i in range(4200)]
        prefix=[cmd('create_collection'),cmd('batch',operations=documents),cmd('snapshot')]
        options=[dict(after=1,limit=4130),dict(after=2,ordinal=3,limit=5000)]
        queries=[cmd('watch',**args,**view) for args in options for view in ({},{'snapshot':0})]
        replies=execute(binary,root/'watch-pages',prefix+queries)
        assert all(row['status']==0 for row in replies)
        assert replies[3]==replies[4] and len(replies[3]['value'])==4130
        assert replies[5]==replies[6] and len(replies[5]['value'])==4196
        print('PASS paged watch output matches the materialized snapshot feed across page, limit and resume boundaries',flush=True)

        path=root/'journal-cursor'
        text='é"\n'*85
        inserts=[cmd('insert',key=str(i),document={'sku':i,'text':text}) for i in range(4210)]
        changes=[cmd('replace',key='0',document={'sku':0,'text':'updated'}),
                 cmd('delete',key='1'),cmd('delete',key='2')]
        writes=[cmd('create_collection'),cmd('create_index',name='sku',fields={'sku':1},unique=True),
                cmd('batch',operations=inserts),changes[0],cmd('batch',operations=changes[1:]),cmd('snapshot')]
        watch=cmd('watch',after=3,ordinal=1,limit=5000)
        live=execute(binary,path,writes+[watch,{**watch,'snapshot':0},
                     cmd('watch','absent',limit=5000),cmd('checkpoint'),watch])
        assert all(reply['status']==0 for reply in live)
        assert live[6]==live[7]==live[10]
        assert live[8]['value']==[]
        events=live[6]['value']
        assert len(events)==4211 and events[0]['key']=='2'
        assert [event['operation'] for event in events[-3:]]==['replace','delete','delete']
        assert [event['before']['sku'] for event in events[-3:]]==[0,1,2]
        assert execute(binary,path,[watch])==[live[6]]
        print('PASS journal cursor crosses read windows and output batches, handles indexed deletes, and resumes after checkpoint and reopen',flush=True)
if __name__=='__main__':main()
