#!/usr/bin/env python3
import json,os,random,subprocess
from pathlib import Path
from documents_smoke import build

def main():
    binary=build('tests/fixtures/doc_json_shapes.neo','doc-json-shapes');rng=random.Random(261103)
    values=[{},[],None,True,False,0,-2**63,2**63-1,2**63,1.25,'\x00"\\é😀',{'a':1,'bc':2},{'ab':3,'c':4},{'bc':5,'a':6},{'a':{'nested':[1,None,'x']},'bc':7},{'':0,'é':1}]
    cases=[(a,b) for a in values for b in values]
    for i in range(300):
        keys=['key'+str(j)+'é' for j in range(rng.randrange(15))];a={k:rng.choice(values[:11]) for k in keys};b={k:rng.choice(values) for k in keys}
        if i%3==0:b=dict(reversed(list(b.items())))
        cases.append((a,b))
    for start in range(0,len(cases),35):
        batch=cases[start:start+35];data=b''.join(json.dumps([a,b],ensure_ascii=False).encode().hex().encode()+b'\n' for a,b in batch)
        result=subprocess.run([str(binary)],input=data,capture_output=True,env={**os.environ,'NEO_THREADS':'1'},timeout=90)
        assert result.returncode==0,result.stderr;actual=[json.loads(x) for x in result.stdout.splitlines()];assert len(actual)==len(batch)
        for (a,b),reply in zip(batch,actual):assert reply==dict(value=b,matched=isinstance(a,dict) and isinstance(b,dict) and list(a)==list(b)),(a,b,reply)
    print(f'PASS {len(cases)} complete prepared document encodings: matching/rotated/different key layouts, identical concatenated names with different boundaries, empty/scalar/nested fallbacks and exact integers',flush=True)
if __name__=='__main__':main()
