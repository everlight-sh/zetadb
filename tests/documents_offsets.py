#!/usr/bin/env python3
"""Recorded file offsets of keys and values match the stored bytes exactly."""
import json,random,subprocess,tempfile
from pathlib import Path
from documents_smoke import build,cmd,ENV

def run(binary,root,commands):
    f=root/'commands.json';f.write_text(json.dumps(commands))
    result=subprocess.run([str(binary),str(root/'db'),str(f)],capture_output=True,text=True,env=ENV,timeout=300)
    assert result.returncode==0,result.stderr[-2000:]
    return [json.loads(x) for x in result.stdout.splitlines()]

def main():
    binary=build('tests/fixtures/document_offsets.neo','zetadb-offsets');rng=random.Random(291029)
    commands=[cmd('create_collection'),cmd('define_fields',fields={'double':{'$multiply':['$n',2]}}),
              cmd('create_computed','summary',source='orders',pipeline=[{'$group':{'_id':'$team','sum':{'$sum':'$double'},'n':{'$count':{}}}}])]
    for turn in range(120):
        ops=[]
        for _ in range(rng.randrange(1,12)):
            key=str(rng.randrange(90))
            if rng.randrange(6)==0: ops.append(cmd('delete',key=key))
            else: ops.append(cmd('upsert',key=key,document={'n':rng.randrange(-50,50),'team':rng.randrange(5),'s':'é'*rng.randrange(3)}))
        commands.append(cmd('batch',operations=ops))
        if turn%60==30: commands.append(cmd('create_index',name='by_team'+str(turn),fields={'team':1}))
        if turn%3==0: commands.append(cmd('delete',key=str(rng.randrange(90))))
        if turn%7==0: commands.append(cmd('batch',operations=[cmd('delete',key=str(rng.randrange(90))) for _ in range(4)]))
        if turn%17==0: commands.append(cmd('upsert',key='solo'+str(turn),document={'n':turn,'team':1}))
        if turn%40==39: commands.append(cmd('checkpoint'))
    with tempfile.TemporaryDirectory(prefix='zetadb-offsets-') as temp:
        root=Path(temp);rows=run(binary,root,commands)
        assert len(rows)==len(commands)+1
        for command,row in zip([None]+commands,rows):
            assert row['status']==0,(command,row)
            assert row['bad']==0 and row['ebad']==0,(command,row)
            assert row['known']==row['records'] and row['eknown']==row['events'],(command,row)
        reopened=run(binary,root,[cmd('get',key='solo0')])
        assert reopened[0]['bad']==0 and reopened[0]['ebad']==0 and reopened[0]['known']==reopened[0]['records'] and reopened[0]['eknown']==reopened[0]['events'],reopened[0]
    print(f'PASS {len(commands)} commands: every record/event key and value offset names its exact file bytes after commits, deletes, derived rows, checkpoints and reopen',flush=True)
if __name__=='__main__':main()
