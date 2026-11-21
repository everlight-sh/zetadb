#!/usr/bin/env python3
import json,random,subprocess
from documents_smoke import build,ENV

def main():
 binary=build('tests/fixtures/document_small_sort.neo','zetadb-small-sort');rng=random.Random(261111);cases=[];expected=[]
 atoms=[None,False,True,1.25,'\x00"\\é😀',[],{},[1,{'a':3}]]
 for n in [0,1,2,7,8,15,32,63,64,65,96]:
  for direction in [1,-1]:
   for turn in range(5):
    values=rng.sample(list(range(-10000,10000))+[-2**63,2**63-1],n);rows=[dict(n=v,label=rng.choice(atoms),nested={'i':i}) for i,v in enumerate(values)]
    rows=[dict(rng.sample(list(row.items()),len(row))) for row in rows]
    cases.append(dict(rows=rows,sort={'n':direction}));expected.append(dict(status=0,fast=n<=64,value=sorted(rows,key=lambda r:r['n'],reverse=direction==-1)))
 for direction in [1,-1]:
  rows=[dict(n=2**63-1),dict(n=-2**63),dict(n=0)];cases.append(dict(rows=rows,sort={'n':direction}));expected.append(dict(status=0,fast=True,value=sorted(rows,key=lambda r:r['n'],reverse=direction==-1)))
 for n in [2,8,64,65]:
  rows=[dict(n=0 if n==2 else i%2,label=str(i)) for i in range(n)];cases.append(dict(rows=rows,sort={'n':1}));expected.append(None)
 for value in atoms+[2**63]:
  rows=[dict(n=value),{'n':3},{'missing':1}];cases.append(dict(rows=rows,sort={'n':1}));expected.append(None)
 for sort in [{},{'n':0},{'n':2},{'n':True},{'n':1.0},{'n':'1'},{'n':1,'label':-1},{'nested.i':-1},{'':1},None,[]]:
  rows=[dict(n=i,label=str(i),nested={'i':i}) for i in range(8)];cases.append(dict(rows=rows,sort=sort));expected.append(None)
 for memory,maximum in [(1,1000),(100,1000),(1024,1),(0,1000),(1000,0),(-1,1000)]:
  cases.append(dict(rows=[dict(n=i,text='x'*200) for i in range(8)],sort={'n':1},memory=memory,maximum=maximum));expected.append(dict(status=22 if memory<1 or maximum<1 else 27,fast=True,value=None))
 # Cached names can outlive same-position replacements; ambiguous joins and
 # changed key order/width must take the regular checked serializer fallback.
 for n in [1,8,64]:
  for direction in [1,-1]:
   cached=[dict(n=i,a=1,bc=2) for i in range(n)];rows=[dict(n=n-i,ab=1,c=2,escaped='é😀\\"') for i in range(n)]
   cases.append(dict(rows=rows,cached_rows=cached,sort={'n':direction}));expected.append(dict(status=0,fast=True,value=sorted(rows,key=lambda r:r['n'],reverse=direction==-1)))
 for keys in [{('field'+str(i)):i for i in range(65)},{'x'*5000:'é😀'}, {'ab':1,'c':2}]:
  rows=[dict(n=i,**keys) for i in [3,1]];cases.append(dict(rows=rows,sort={'n':1}));expected.append(dict(status=0,fast=True,value=sorted(rows,key=lambda r:r['n'])))
 for start in range(0,len(cases),20):
  batch=cases[start:start+20];payload=''.join(json.dumps(x,ensure_ascii=False).encode().hex()+'\n' for x in batch)
  r=subprocess.run([str(binary)],input=payload,capture_output=True,text=True,env=ENV,timeout=90);assert r.returncode==0,(start,r.stderr)
  replies=[json.loads(x) for x in r.stdout.splitlines()];assert len(replies)==len(batch)
  for case,actual,wanted in zip(batch,replies,expected[start:start+20]):
   if wanted is not None:assert actual==wanted,(case,actual,wanted)
   elif actual['status']==0:
    assert sorted(json.dumps(x,sort_keys=True) for x in actual['value'])==sorted(json.dumps(x,sort_keys=True) for x in case['rows']),actual
    assert not actual['fast'],(case,actual)
 print(f'PASS {len(cases)} complete typed small sorts versus independent integer ordering and the general pipeline: signed extremes, unique/tied/missing/mixed keys, stable fallbacks, Unicode/nested payloads, size thresholds and resource limits',flush=True)
if __name__=='__main__':main()
