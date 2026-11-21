#!/usr/bin/env python3
"""Exact maintained-view substitution versus full scans and arithmetic models."""
import json,random,subprocess
from documents_smoke import build,ENV

def main():
 binary=build('tests/fixtures/document_materialized_groups.neo','zetadb-materialized-groups');cases=[];expected=[];rng=random.Random(271029)
 group={'$group':{'_id':'$g','sum':{'$sum':'$v'},'n':{'$count':{}}}}
 def add(rows,pipeline,mutations=None,view=None,eligible=True,memory=67108864,maximum=16777216,independent=True):
  mutations=mutations or [];view=view or [group];cases.append(dict(rows=rows,pipeline=pipeline,mutations=mutations,view=view,memory=memory,maximum=maximum));model={str(i):dict(r) for i,r in enumerate(rows)}
  for c in mutations:
   if c['op']=='delete':model.pop(c['key'],None)
   elif c['op'] in ['insert','replace','upsert']:model[c['key']]=c['document']
  if independent:
   groups={}
   for row in model.values():
    key=row.get('g');value=groups.setdefault(key,dict(_id=key,sum=0,n=0));value['sum']+=row.get('v') or 0;value['n']+=1
   result=list(groups.values());direction=pipeline[1]['$sort']['_id'];result.sort(key=lambda r:(r['_id'] is not None,r['_id'] or 0),reverse=direction==-1)
   if len(pipeline)>2 and '$limit' in pipeline[2]:result=result[:pipeline[2]['$limit']]
   expected.append(dict(status=0,eligible=eligible,value=result))
  else:expected.append(None)
 for count in [0,1,2,8,17,65,129,1001]:
  for groups in [1,8,19]:
   rows=[dict(g=None if i%11==0 else rng.randrange(-groups,groups),v=rng.randrange(-100,100),label='é😀') for i in range(count)]
   for direction in [1,-1]:
    pipeline=[group,{'$sort':{'_id':direction}}]
    add(rows,pipeline)
    mutations=[dict(op='delete',collection='items',key=str(i)) for i in range(0,count,5)]+[dict(op='upsert',collection='items',key='new',document=dict(g=2**63-1,v=17))]
    add(rows,pipeline,mutations)
 for value in [-2**63,2**63-1]:add([dict(g=value,v=value)],[group,{'$sort':{'_id':1}}])
 rows=[dict(g=0,v=1),dict(g=1,v=3),dict(g=0,v=-2)]
 for pipeline in [[group],[group,{'$sort':{'sum':1}}],[group,{'$sort':{'_id':1,'sum':1}}],[group,{'$sort':{'_id':1.0}}],[group,{'$sort':{'_id':True}}],[group,{'$sort':{'_id':0}}],[group,{'$sort':{'_id':2}}],[group,{'$sort':{'_id':1}},{'$limit':1}],[group,{'$sort':{'_id':1}},{'$match':{'n':{'$gte':2}}}],[{'$group':{'_id':'$g','sum':{'$sum':'$v'}}},{'$sort':{'_id':1}}]]:add(rows,pipeline,eligible=False,independent=False)
 # Mixed/tied numeric group identities preserve the original stable ordering;
 # they cannot use this optimization even when a derived collection exists.
 for key in [False,True,1.25,'x',[],{},[1]]:add([dict(g=0,v=1),dict(g=key,v=2)],[group,{'$sort':{'_id':1}}],eligible=False,independent=False)
 for memory,maximum in [(1,1000),(100,1000),(4096,1),(0,1000),(1000,0),(-1,1000)]:add(rows,[group,{'$sort':{'_id':1}}],memory=memory,maximum=maximum,independent=False)
 for extra in [[{'$limit':1}],[{'$skip':1}],[{'$project':{'_id':1,'sum':1}}]]:add(rows,[group,{'$sort':{'_id':1}},*extra],independent=False)
 # A different complete view cannot substitute for the requested group.
 add(rows,[group,{'$sort':{'_id':1}}],view=[{'$group':{'_id':'$v','sum':{'$sum':'$v'},'n':{'$count':{}}}}],eligible=False)
 for definition in [
  {'$group':{'_id':None,'sum':{'$sum':'$v'},'n':{'$count':{}}}},
  {'$group':{'_id':'$g','lo':{'$min':'$v'},'hi':{'$max':'$v'},'mean':{'$avg':'$v'},'present':{'$countNonNull':'$v'}}},
  {'$group':{'_id':'$g','sum':{'$sum':{'$add':['$v',1]}}}},
  {'$group':{'_id':'$g','constant':{'$sum':2}}},
 ]:
  for values in [[],rows,[dict(g=None,v=None),dict(g=1,v=1.25),dict(g=1,v=-2)]]:
   add(values,[definition,{'$sort':{'_id':1}}],view=[definition],independent=False)
 # Matching/grouping keys with different UTF-8 names and key order remain exact.
 wide={'$group':{'_id':'$g','s\x00é':{'$sum':'$v'},'n':{'$count':{}}}}
 add(rows,[wide,{'$sort':{'_id':-1}}],view=[wide],independent=False)
 add(rows,[group,{'$sort':{'_id':1}}],mutations=[dict(op='drop_collection',collection='summary')],eligible=False)
 add(rows,[group,{'$sort':{'_id':1}}],eligible=False);cases[-1]['extra_collections']=64
 add(rows,[group,{'$sort':{'_id':1}}]);cases[-1]['other_view']=[{'$group':{'_id':'$v','n':{'$count':{}}}}]
 add(rows,[group,{'$sort':{'_id':1}}],view=[group,{'$project':{'_id':1,'sum':1}}],eligible=False)
 for start in range(0,len(cases),8):
  batch=cases[start:start+8];payload=''.join(json.dumps(c,ensure_ascii=False).encode().hex()+'\n' for c in batch)
  r=subprocess.run([str(binary)],input=payload,text=True,capture_output=True,env=ENV,timeout=120);
  if r.returncode!=0:
   for offset,case in enumerate(batch):
    one=subprocess.run([str(binary)],input=json.dumps(case,ensure_ascii=False).encode().hex()+'\n',text=True,capture_output=True,env=ENV,timeout=120)
    if one.returncode!=0:raise AssertionError((start+offset,case,one.stderr))
   raise AssertionError((start,r.stderr))
  replies=[json.loads(x) for x in r.stdout.splitlines()];assert len(replies)==len(batch)
  for case,actual,wanted in zip(batch,replies,expected[start:start+8]):
   if wanted is not None:assert actual==wanted,(case,actual,wanted)
 print(f'PASS {len(cases)} maintained-group queries versus complete packed scans and independent sums/counts: inserts/deletes/replacements, Unicode, null/integer groups, signed extremes, total ordering, invalid/mixed fallbacks, resource limits, tail stages and retained snapshots',flush=True)
if __name__=='__main__':main()
