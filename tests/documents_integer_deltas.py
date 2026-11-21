#!/usr/bin/env python3
"""Typed incremental sums/counts against independent final-state models."""
import random,tempfile
from pathlib import Path
from documents_smoke import build,cmd,execute

def main():
 binary=build('src/document_main.neo','zetadb-integer-deltas');rng=random.Random(261106)
 plan=[{'$group':{'_id':'$team','sum':{'$sum':'$amount'},'n':{'$count':{}},'tagged':{'$countNonNull':'$tag'},'constant':{'$sum':3},'empty':{'$countNonNull':None}}}]
 commands=[cmd('create_collection'),cmd('create_computed','summary',source='orders',pipeline=plan)];model={};answers={}
 for turn in range(180):
  operations=[]
  for _ in range(rng.randrange(1,10)):
   key=str(rng.randrange(40))
   if rng.randrange(4)==0:operations.append(cmd('delete',key=key));model.pop(key,None)
   else:
    value={'team':rng.choice([None,-2,-1,0,1,2,2**62]+list(range(40))),'amount':rng.choice([None,rng.randrange(-10000,10000)])}
    if turn%13==0:value['team']=rng.choice(['red',False,1.25]) # general fallback
    if rng.randrange(3):value['tag']=rng.choice([None,True,False,[],{},'x',0])
    if rng.randrange(8)==0:value.pop('amount')
    if rng.randrange(8)==0:value.pop('team')
    operations.append(cmd('upsert',key=key,document=value));model[key]=value
  groups={}
  for value in model.values():
   # Types are distinct for bool/string group identifiers, matching DB equality.
   group=value.get('team');identity=(type(group).__name__,group)
   row=groups.setdefault(identity,{'_id':group,'sum':0,'n':0,'tagged':0,'constant':0,'empty':0})
   row['sum']+=value.get('amount') or 0;row['n']+=1;row['constant']+=3;row['tagged']+=value.get('tag') is not None
  commands.append(cmd('batch',operations=operations));commands.append(cmd('aggregate','summary',pipeline=[]));answers[len(commands)-1]=list(groups.values())
  commands.append(cmd('aggregate',pipeline=plan));answers[len(commands)-1]=list(groups.values())
  if turn%30==0:commands.append(cmd('checkpoint'))
 def canonical(rows):return sorted(rows,key=lambda r:(type(r['_id']).__name__,repr(r['_id'])))
 with tempfile.TemporaryDirectory(prefix='zetadb-integer-deltas-') as temp:
  root=Path(temp);rows=execute(binary,root/'model',commands);assert all(r['status']==0 for r in rows),[(i,r) for i,r in enumerate(rows) if r['status']]
  for at,wanted in answers.items():assert canonical(rows[at]['value'])==canonical(wanted),(at,rows[at],wanted)
  reopened=execute(binary,root/'model',[cmd('aggregate','summary',pipeline=[]),cmd('verify')]);assert canonical(reopened[0]['value'])==canonical(list(groups.values())) and reopened[1]['status']==0
  low,high=-(2**63),2**63-1
  simple=[{'$group':{'_id':'$team','sum':{'$sum':'$amount'},'n':{'$count':{}}}}]
  rows=execute(binary,root/'wide',[cmd('create_collection'),cmd('batch',operations=[cmd('upsert',key='a',document={'team':7,'amount':low}),cmd('upsert',key='b',document={'team':7,'amount':high})]),cmd('create_computed','summary',source='orders',pipeline=simple),cmd('snapshot'),cmd('batch',operations=[cmd('upsert',key='a',document={'team':7,'amount':high}),cmd('upsert',key='b',document={'team':7,'amount':low})]),cmd('aggregate','summary',pipeline=[]),cmd('aggregate','summary',pipeline=[],snapshot=0),cmd('upsert',key='b',document={'team':7,'amount':1}),cmd('get',key='b'),cmd('batch',operations=[cmd('delete',key='a'),cmd('delete',key='b')]),cmd('aggregate','summary',pipeline=[]),cmd('verify')])
  assert rows[5]['value']==rows[6]['value']==[{'_id':7,'sum':-1,'n':2}] and rows[7]['status']==34 and rows[8]['value']['amount']==low and rows[10]['value']==[] and rows[11]['status']==0,rows
 print('PASS 180 independent integer/null delta batches, constants/countNonNull, missing fields, key/group migrations, mixed-type fallback, checkpoints/reopen, wide cancellation, overflow rollback and retained snapshots',flush=True)
if __name__=='__main__':main()
