#!/usr/bin/env python3
"""Compound identity index: independent complete lookups through mutations."""
import json,random,subprocess,tempfile,os
from pathlib import Path
from documents_smoke import build,ENV

def main():
 binary=build('tests/fixtures/document_primary_positions.neo','zetadb-primary-positions');rng=random.Random(271028);tests=[];expected=[]
 names=['a','ab','orders','é😀','with\x00nul','long-collection'*12];keys=['c','bc','','\x00','é😀','a"\\','k'*4000]+[str(i) for i in range(36)]
 def add(records,commands,collisions):
  pairs=list(dict.fromkeys([(r['c'],r['k']) for r in records]+[(c['c'],c['k']) for c in commands if c.get('c') is not None]+[('missing','missing'),('a','bc'),('ab','c')]))
  rows=[dict(r) for r in records];model={(r['c'],r['k']):i for i,r in enumerate(rows)}
  def answer():return dict(count=len(model),answers=[[-1,None] if pair not in model else [model[pair],rows[model[pair]]['v']] for pair in pairs])
  expected.append(answer())
  for c in commands:
   op=c['op'];pair=(c.get('c'),c.get('k'));at=model.get(pair)
   if op=='delete':
    if at is not None:rows[at]=None;del model[pair]
   elif op=='put':
    row={k:c[k] for k in ['c','k','v']}
    if at is None:model[pair]=len(rows);rows.append(row)
    else:rows[at]=row
   elif op=='rebuild':rows=[r for r in rows if r is not None];model={(r['c'],r['k']):i for i,r in enumerate(rows)}
   expected.append(answer())
  tests.append(dict(records=records,commands=commands,queries=[dict(c=c,k=k) for c,k in pairs],collisions=collisions))
 for forced in [False,True]:
  for count in [0,1,7,8,31,64,129]:
   records=[dict(c=names[i%len(names)],k=str(i),v=i) for i in range(count)];commands=[]
   for turn in range(180):
    if turn%29==0:commands.append(dict(op='reserve',n=rng.choice([0,1,16,128,1024])))
    elif turn%31==0:commands.append(dict(op='rebuild'))
    else:
     c=rng.choice(names);k=rng.choice(keys);commands.append(dict(op=rng.choice(['put','put','delete']),c=c,k=k,v=rng.choice([-2**63,2**63-1,rng.randrange(-100000,100000)])))
   add(records,commands,forced)
  records=[dict(c='collision',k=str(i),v=i) for i in range(700)];commands=[dict(op='delete',c='collision',k=str(i)) for i in range(0,700,53)]+[dict(op='put',c='collision',k='new'+str(i),v=-i) for i in range(14)]+[dict(op='reserve',n=1200),dict(op='rebuild')];add(records,commands,forced)
  # Duplicate input rows retain the last position but a smaller distinct count,
  # allowing the storage decoder to reject the malformed checkpoint.
  add([dict(c='a',k='bc',v=1),dict(c='ab',k='c',v=2),dict(c='a',k='bc',v=3)],[],forced)
 with tempfile.TemporaryDirectory(prefix='zetadb-primary-positions-') as temp:
  p=Path(temp)/'cases.json';p.write_text(json.dumps(tests,ensure_ascii=False))
  for threads in ['1','4']:
   r=subprocess.run([str(binary),str(p)],capture_output=True,text=True,check=True,env={**ENV,'NEO_THREADS':threads},timeout=150)
   actual=[json.loads(line) for line in r.stdout.splitlines()];assert len(actual)==len(expected),(threads,len(actual),len(expected))
   for index,(row,want) in enumerate(zip(actual,expected)):
    slots=row.pop('slots');assert row==want,(threads,index,row,want)
    assert slots==0 if row['count']==0 and slots==0 else slots>=2*row['count'] and slots&(slots-1)==0,(index,slots,row['count'])
 print(f'PASS {len(expected)} complete primary-index states against independent tuple/position/value models: ambiguous compound names, UTF-8/NUL/long identities, 700 forced collisions, duplicates, growth, reserve/shrink, tombstones, reinsertion, dense rebuild and retained old snapshots; 1/4 workers',flush=True)
if __name__=='__main__':main()
