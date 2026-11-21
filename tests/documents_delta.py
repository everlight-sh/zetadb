#!/usr/bin/env python3
"""Incremental view maintenance against an independent final-state model."""
import random,tempfile
from pathlib import Path
from documents_smoke import build,cmd,execute

def main():
    binary=build('src/document_main.neo','zetadb-delta')
    rng=random.Random(19238);model={};commands=[cmd('create_collection')]
    group={'_id':'$team','total':{'$sum':'$amount'},'n':{'$count':{}},'tagged':{'$countNonNull':'$tag'}}
    pipeline=[{'$match':{'active':True}},{'$group':group}]
    commands.append(cmd('create_computed','summary',source='orders',pipeline=pipeline))
    expected={}
    for turn in range(160):
        operations=[]
        for _ in range(rng.randrange(1,8)):
            key=str(rng.randrange(30))
            if rng.randrange(4)==0:
                operations.append(cmd('delete',key=key));model.pop(key,None)
            else:
                value={'team':rng.choice(['red','blue',None,7]),'amount':rng.randrange(-1000,1000),'active':bool(rng.randrange(2))}
                if rng.randrange(2):value['tag']=rng.choice([None,'yes',True])
                model[key]=value;operations.append(cmd('upsert',key=key,document=value))
        commands.append(cmd('batch',operations=operations))
        groups={}
        for value in model.values():
            if not value['active']:continue
            row=groups.setdefault(value['team'],{'_id':value['team'],'total':0,'n':0,'tagged':0})
            row['total']+=value['amount'];row['n']+=1;row['tagged']+=value.get('tag') is not None
        commands.append(cmd('aggregate','summary',pipeline=[]));expected[len(commands)-1]=list(groups.values())
        commands.append(cmd('aggregate',pipeline=pipeline));expected[len(commands)-1]=list(groups.values())
    commands += [{'op':'checkpoint'},{'op':'verify'}]
    def canonical(rows):return sorted(rows,key=lambda r:repr(r['_id']))
    with tempfile.TemporaryDirectory(prefix='zetadb-delta-') as folder:
        root=Path(folder);rows=execute(binary,root/'random',commands)
        assert all(row['status']==0 for row in rows),[(i,r) for i,r in enumerate(rows) if r['status']]
        for at,wanted in expected.items():assert canonical(rows[at]['value'])==canonical(wanted),(at,rows[at],wanted)
        recovered=execute(binary,root/'random',[cmd('aggregate','summary',pipeline=[]),{'op':'verify'}])
        assert canonical(recovered[0]['value'])==canonical(list(groups.values())) and recovered[1]['status']==0
        low,high=-(2**63),2**63-1
        commands=[cmd('create_collection'),cmd('batch',operations=[cmd('insert',key='a',document={'team':'x','amount':low}),cmd('insert',key='b',document={'team':'x','amount':high})]),
                  cmd('create_computed','summary',source='orders',pipeline=[{'$group':{'_id':'$team','total':{'$sum':'$amount'},'n':{'$count':{}}}}]),
                  {'op':'snapshot'},cmd('batch',operations=[cmd('upsert',key='a',document={'team':'x','amount':high}),cmd('upsert',key='b',document={'team':'x','amount':low})]),
                  cmd('aggregate','summary',pipeline=[]),cmd('aggregate','summary',pipeline=[],snapshot=0),
                  cmd('upsert',key='b',document={'team':'x','amount':1}),cmd('get',key='b'),{'op':'verify'},
                  cmd('batch',operations=[cmd('delete',key='a'),cmd('delete',key='b')]),cmd('aggregate','summary',pipeline=[]),{'op':'verify'}]
        rows=execute(binary,root/'wide',commands)
        assert rows[5]['value']==rows[6]['value']==[{'_id':'x','total':-1,'n':2}],rows
        assert rows[7]['status']==34 and rows[8]['value']['amount']==low and rows[9]['status']==0,rows
        assert rows[11]['value']==[] and rows[12]['status']==0,rows
    print('PASS 160 random multi-write batches versus independent models and full grouping; filters, null/string/integer groups, repeated keys, delete/reinsert, countNonNull, wide cancellation, overflow rollback, snapshots and restart',flush=True)
if __name__=='__main__':main()
