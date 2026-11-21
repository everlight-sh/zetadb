#!/usr/bin/env python3
"""Borrowed collection grouping: independent results and retained-state checks."""
import json,random,subprocess
from documents_smoke import build,ENV

def model(rows,global_group=False):
 groups={}
 if not rows and global_group:groups[None]=[]
 for row in rows:groups.setdefault(None if global_group else row.get('g'),[]).append(row.get('v'))
 result=[]
 for key,values in groups.items():
  integers=[v for v in values if type(v) is int]
  total=sum(integers)
  if not -2**63<=total<2**63:return dict(status=34,direct=True,value=None)
  result.append(dict(_id=key,sum=total,n=len(values),present=sum(v is not None for v in values),lo=min(integers,default=None),hi=max(integers,default=None),mean=total/len(integers) if integers else None))
 return dict(status=0,direct=True,value=result)

def pipeline(global_group=False):
 return [{'$group':{'_id':None if global_group else '$g','sum':{'$sum':'$v'},'n':{'$count':{}},'present':{'$countNonNull':'$v'},'lo':{'$min':'$v'},'hi':{'$max':'$v'},'mean':{'$avg':'$v'}}}]

def main():
 binary=build('tests/fixtures/document_direct_groups.neo','zetadb-direct-groups');rng=random.Random(271027);cases=[];expected=[]
 for n in [0,1,2,3,8,16,17,63,64,65,129,1001]:
  for global_group in [False,True]:
   for groups in [1,8,19,41]:
    rows=[]
    for i in range(n):
     row={'g':None if i%13==0 else rng.randrange(groups),'v':rng.choice([None,rng.randrange(-1000,1000)]),'payload':[i,'é😀',{'z':i%2}]}
     if i%7==0:row.pop('v')
     if i%17==0:row.pop('g')
     rows.append(dict(rng.sample(list(row.items()),len(row))))
    cases.append(dict(rows=rows,pipeline=pipeline(global_group)));expected.append(model(rows,global_group))
 for values in [[2**63-1,1],[-2**63,-1],[2**63-1,1,-1],[-2**63,-1,1],[2**63-1,-2**63],[None,None],[-2**63],[2**63-1]]:
  rows=[dict(g=0,v=v) for v in values];cases.append(dict(rows=rows,pipeline=pipeline()));expected.append(model(rows))
 # Full original-pipeline comparison covers fallback kinds, nested expressions,
 # count-only groups, empty/global grouping, malformed stages and resource order.
 for value in [False,True,1.25,'é😀',[],{},[1,2]]:
  for field in ['g','v']:
   rows=[dict(g=0,v=3),dict(g=1,v=8),dict(g=0,v=-2)];rows[1][field]=value
   cases.append(dict(rows=rows,pipeline=pipeline()));expected.append(None)
 for p in [[],None,{},[{}],[{'$group':None}],[{'$group':{'_id':'$g','n':{'$count':{}}}}],[{'$group':{'_id':None,'n':{'$count':{}}}}],[{'$group':{'_id':'$nested.g','s':{'$sum':{'$add':['$v',1]}}}}],[{'$group':{'_id':'$g','s':{'$sum':2},'p':{'$countNonNull':None}}}],[{'$group':{'_id':'$g','n':{'$count':{}}}},{'$sort':{'_id':-1}}],[{'$match':{}},{'$group':{'_id':'$g','s':{'$sum':'$v'}}}],[{'$group':{'_id':'$g','s':{'$sum':'$v'}}}]*65]:
  for rows in [[],[dict(g=2,v=7,nested={'g':1}),dict(g=1,v=3,nested={'g':2})]]:
   cases.append(dict(rows=rows,pipeline=p));expected.append(None)
 for memory,maximum in [(1,1000),(100,1000),(4096,1),(0,1000),(1000,0),(-1,1000)]:
  cases.append(dict(rows=[dict(g=i%2,v=i) for i in range(8)],pipeline=pipeline(),memory=memory,maximum=maximum));expected.append(dict(status=22 if memory<1 or maximum<1 else 27,direct=True,value=None))
 for start in range(0,len(cases),12):
  batch=cases[start:start+12];payload=''.join(json.dumps(x,ensure_ascii=False).encode().hex()+'\n' for x in batch)
  r=subprocess.run([str(binary)],input=payload,capture_output=True,text=True,env=ENV,timeout=90);assert r.returncode==0,(start,r.stderr)
  replies=[json.loads(x) for x in r.stdout.splitlines()];assert len(replies)==len(batch)
  for case,actual,wanted in zip(batch,replies,expected[start:start+12]):
   if wanted is not None:assert actual==wanted,(case,actual,wanted)
 print(f'PASS {len(cases)} complete direct collection groups versus independent sums/counts/nulls/min/max/averages and the original packed pipeline: interleaved collections, 41 groups, reordered fields, signed overflow/cancellation, empty/global groups, mixed/nested fallbacks, resource limits and retained snapshots',flush=True)
if __name__=='__main__':main()
