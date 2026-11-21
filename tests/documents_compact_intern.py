#!/usr/bin/env python3
"""Force collision fallback and check canonical first-use table indices."""
import json,os,random,subprocess
from documents_smoke import build,ENV
from documents_packed import encode

def main():
 rng=random.Random(261109);pool=[{'i':i,'text':'v'+str(i),'nested':[i,None,True]} for i in range(700)]
 cases=[[],[None]*20,pool[:7]+pool[:7],pool[:17]+pool[:17],pool+list(reversed(pool))+[rng.choice(pool) for _ in range(600)]]
 previous=os.environ.get('NEO_ALLOC_STATS');os.environ['NEO_ALLOC_STATS']='1'
 try:binary=build('tests/fixtures/document_compact_intern.neo','zetadb-compact-intern')
 finally:
  if previous is None:os.environ.pop('NEO_ALLOC_STATS',None)
  else:os.environ['NEO_ALLOC_STATS']=previous
 for mode in [0,1]:
  for values in cases:
   ids={};unique=[];refs=[]
   for value in values:
    raw=encode(value)
    if raw not in ids:ids[raw]=len(unique);unique.append(raw.hex())
    refs.append(ids[raw])
   result=subprocess.run([str(binary),str(mode)],input=json.dumps(values),capture_output=True,text=True,env=ENV,timeout=90);assert result.returncode==0,result.stderr
   reply=json.loads(result.stdout);assert reply['values']==unique and reply['references']==refs,(mode,reply)
   assert reply['allocations']<=8*len(values)+192 and reply['bytes']<=4096*len(values)+65536,(mode,reply)
 print('PASS canonical compact value interning against independent typed bytes/first-use indices; 700 distinct forced-collision values, repeated duplicates, 16-probe SipHash fallback and linear allocation bounds',flush=True)
if __name__=='__main__':main()
