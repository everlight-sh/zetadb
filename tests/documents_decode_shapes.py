#!/usr/bin/env python3
import json,random,struct,subprocess
from documents_smoke import build,ENV
from documents_packed import encode,u32

def main():
 rng=random.Random(261110);binary=build('tests/fixtures/document_decode_shapes.neo','zetadb-decode-shapes')
 atoms=[None,False,True,0,-2**63,2**63-1,1.25,'\x00"\\é😀',[],{},[1,{'a':False}]];refs=[{},None,{'a':1,'bc':2},{'ab':1,'c':2},{'a':{'x':1},'bc':['x']},{'é😀':0,'':1}];cases=[];expected=[]
 for ref in refs:
  for _ in range(90):
   value={k:rng.choice(atoms) for k in ref} if isinstance(ref,dict) else rng.choice(atoms)
   if rng.randrange(3)==0 and isinstance(value,dict):value=dict(reversed(list(value.items())))
   cases.append(dict(reference=ref,bytes=encode(value).hex()));expected.append(dict(ok=True,value=value))
 for ref in refs:
  if not isinstance(ref,dict):continue
  raw=encode(ref);damaged=[raw[:i] for i in range(len(raw))]+[raw+b'\0']
  for at in [1]+list(range(5,13+8*len(ref),4)):
   for replacement in [0,1,len(raw)+1,2**32-1]:
    if int.from_bytes(raw[at:at+4],'little')==replacement:continue
    candidate=raw[:at]+u32(replacement)+raw[at+4:]
    # All zero/one/out-of-bounds offsets violate the fixed table bounds.
    damaged.append(candidate)
  for value in damaged:cases.append(dict(reference=ref,bytes=value.hex()));expected.append(dict(ok=False,value=None))
 ref={'a':1,'s':'hi'};raw=encode(ref);count=2;table=9+4*count;integer_at=int.from_bytes(raw[table:table+4],'little');string_at=int.from_bytes(raw[table+4:table+8],'little')
 for at,replacement in [(integer_at,9),(string_at,9),(string_at+1,255),(string_at+5,255)]:
  bad=bytearray(raw);bad[at]=replacement;cases.append(dict(reference=ref,bytes=bad.hex()));expected.append(dict(ok=False,value=None))
 for depth in [126,127,128,129,140]:
  value=7
  for _ in range(depth):value=[value]
  cases.append(dict(reference={'deep':[]},bytes=encode({'deep':value}).hex(),onlyOk=True));expected.append(dict(ok=depth<=127,value=None))
 for start in range(0,len(cases),35):
  batch=cases[start:start+35];payload=''.join(json.dumps(x,ensure_ascii=False).encode().hex()+'\n' for x in batch)
  result=subprocess.run([str(binary)],input=payload,capture_output=True,text=True,env=ENV,timeout=90);assert result.returncode==0,(start,result.stderr)
  actual=[json.loads(x) for x in result.stdout.splitlines()];assert actual==expected[start:start+35],(start,next(((a,b,c) for a,b,c in zip(batch,actual,expected[start:start+35]) if b!=c),None))
 print(f'PASS {len(cases)} checked-layout decodes versus independent typed bytes and full validation: rotated/mismatched/ambiguous key layouts, malformed offsets/tags/UTF-8, depth boundaries and retained key aliases',flush=True)
if __name__=='__main__':main()
