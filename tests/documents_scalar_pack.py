#!/usr/bin/env python3
"""Checked scalar packing versus independent arithmetic and typed wire bytes."""
import json,random,subprocess,tempfile
from pathlib import Path
from documents_smoke import build,ENV
from documents_packed import encode

def compute(row,schema):
 out=dict(row);pending=list(schema)
 while pending:
  selected=None
  for name in pending:
   args=next(iter(schema[name].values()))
   refs=[a[1:] for a in args if isinstance(a,str) and a.startswith('$')]
   if not any(ref in schema and ref in pending for ref in refs):selected=name;break
  if selected is None:return 22,None
  op,args=next(iter(schema[selected].items()));values=[out.get(a[1:]) if isinstance(a,str) and a.startswith('$') else a for a in args]
  if any(type(v) is not int for v in values):return 22,None
  a,b=values;value=a+b if op=='$add' else a-b if op=='$subtract' else a*b
  if not -2**63<=value<2**63:return 34,None
  out[selected]=value;pending.remove(selected)
 return 0,out

def main():
 binary=build('tests/fixtures/document_scalar_pack.neo','zetadb-scalar-pack');rng=random.Random(271027);cases=[];expected=[]
 values=[0,1,-1,2**63-1,-2**63,9007199254740993]+[rng.randrange(-100000,100000) for _ in range(14)]
 for op in ['$add','$subtract','$multiply']:
  for a in values:
   for b in values[:6]:
    row={'a':a,'b':b,'text':'\x00"\\é😀','flag':rng.choice([False,True]),'nothing':None};schema={'x':{op:['$a','$b']}}
    cases.append(dict(row=row,schema=schema));expected.append((*compute(row,schema),True))
 for _ in range(380):
  row={'a':rng.randrange(-100000,100000),'b':rng.randrange(-100000,100000),'x':rng.choice([None,False,'old',7]),'y':'old','é😀':'\x00"\\é😀'}
  row=dict(rng.sample(list(row.items()),len(row)));schema={'y':{'$add':['$x',3]},'x':{'$multiply':['$a','$b']}}
  if rng.randrange(2):schema['é😀']={'$subtract':['$y',7]}
  if rng.randrange(2):schema['']={'$add':['$a',5]}
  cases.append(dict(row=row,schema=schema));expected.append((*compute(row,schema),True))
 for n in [0,1,63,64,65,128]:
  row={('é😀'+str(i)):rng.choice([None,False,True,str(i),i]) for i in range(n)};cases.append(dict(row=row,schema={}));expected.append((0,row,n<=64))
 for key in ['', '\x00', 'a"\\', 'é😀', 'x'*6000]:
  row={key:3,'b':4};schema={'computed':{'$add':['$'+key,'$b']}};cases.append(dict(row=row,schema=schema));expected.append((*compute(row,schema),True))
 for row,schema in [({'a':1,'x':[1,{'deep':'é😀'}]},{}),({'a':1.25},{}),({'a':1,'v':{'a':2}},{}),({}, {'x':{'$literal':[1,None,True]}}),({'a':3},{'x':{'$divide':['$a',2]}}),({}, {'a':'$b','b':'$a'})]:
  cases.append(dict(row=row,schema=schema));expected.append(None)
 for raw,status in [('{"a":1,"a":2}',22),('{"a":1,"\\u0061":2}',22),('{"a":9223372036854775808,"a":1}',34),('{"a":1,"a":9223372036854775808}',22),('{"a":-9223372036854775809}',34),('{"a":1e999}',34),('[]',22),('null',22),('1',22),('9223372036854775808',34)]:
  cases.append(dict(rowRaw=raw,schema={}));expected.append((status,None,None))
 nested=1
 for _ in range(18):nested=[nested]
 cases.append(dict(row={'a':1,'overwritten':nested},schema={'overwritten':{'$add':['$a',1]}}));expected.append((27,None,False))
 # Flat objects packed straight from their text, and inputs that must leave
 # that packer for the general one: the result is the same either way.
 texts=[None]*len(cases);chain={'x':{'$multiply':['$a','$b']},'y':{'$add':['$x',3]},'z':{'$subtract':['$y','$x']}}
 wide='{'+','.join('"k%d":%d'%(i,i) for i in range(64))+'}'
 for raw,schema,text in [('{"a":1,"b":2}',{},True),('{ "a" : 1 ,\n "b" : "x" }',{},True),('{}',{},True),
   ('{"a":999999999999999999,"b":-999999999999999999,"c":0,"t":true,"f":false,"n":null,"s":"é😀 plain","e":"","":7}',{},True),
   ('{"a":6,"b":7,"name":"user1"}',chain,True),('{"name":"user10","b":-3,"a":12345678}',chain,True),(wide,{},True),(wide,{'sum':{'$add':['$k63','$k1']}},True),
   ('{"é😀":4,"b":5,"long key with spaces and more than eight bytes":"a longer text value, more than one word"}',{'p':{'$multiply':['$é😀','$b']}},True),
   ('{"a":1000000000000000000}',{},False),('{"a":-0}',{},False),('{"a":1.5}',{},False),('{"a":1e2}',{},False),('{"a":"x\\n"}',{},False),('{"\\u0061":1}',{},False),
   ('{"a":[1]}',{},False),('{"a":{"b":1}}',{},False),('{"a":1,"x":2,"b":3}',chain,False),('{"a":4611686018427387904,"b":4}',chain,False),('{"a":"1","b":2}',chain,False),
   ('{"b":2}',chain,False),(wide[:-1]+',"k64":64}',{},False)]:
  row=json.loads(raw);cases.append(dict(rowRaw=raw,schema=schema));texts.append(text)
  expected.append(None if any(type(v) is float for v in row.values()) else (*compute(row,schema),None))
 with tempfile.TemporaryDirectory(prefix='zetadb-scalar-pack-') as temp:
  p=Path(temp)/'cases.json';p.write_text(json.dumps(cases,ensure_ascii=False));r=subprocess.run([str(binary),str(p)],capture_output=True,text=True,check=True,env=ENV,timeout=90)
  replies=[json.loads(line) for line in r.stdout.splitlines()];assert len(replies)==len(cases)
  for case,actual,text in zip(cases,replies,texts):
   if text is not None:assert actual['text']==text,(case,actual,text)
  for case,actual,want in zip(cases,replies,expected):
   if want is None:continue
   status,value,direct=want;assert actual['status']==status and actual['value']==value,(case,actual,want)
   if direct is not None:assert actual['direct']==direct,(case,actual,want)
   if status==0:assert bytes.fromhex(actual['bytes'])==encode(value),(case,actual)
 print(f'PASS {len(cases)} checked scalar/computed encodings versus independent arithmetic and typed bytes: integer limits, overflow, dependencies, replaced/escaped/Unicode/null/boolean fields, duplicate/invalid input precedence, width limits, nested/floating fallbacks, retained sources, and flat objects packed straight from their text',flush=True)
if __name__=='__main__':main()
