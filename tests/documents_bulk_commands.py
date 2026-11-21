#!/usr/bin/env python3
"""Bulk cursor fast path versus complete independently modeled write behavior."""
import json,os,random,subprocess,tempfile
from pathlib import Path
from documents_smoke import build,cmd,execute,ENV

def main():
 binary=build('src/document_main.neo','zetadb-bulk-commands');rng=random.Random(261105)
 with tempfile.TemporaryDirectory(prefix='zetadb-bulk-commands-') as temp:
  root=Path(temp)
  for trial in range(12):
   model={};commands=[cmd('create_collection'),cmd('create_collection','é😀')];expected=[]
   for batch in range(18):
    changes=[];next_model=dict(model)
    for _ in range(rng.randrange(12)):
     collection=rng.choice(['orders','é😀']);key=rng.choice(['x','y','a\x00b','\n"\\é😀','long'*30]);identity=(collection,key)
     operation=rng.choice(['insert','upsert','replace','delete'])
     if operation=='insert' and identity in next_model:operation='upsert'
     if operation=='replace' and identity not in next_model:operation='upsert'
     value={'n':rng.randrange(-100,100),'nested':[None,True,{'a':'\x00"\\é😀'}]}
     changes.append(cmd(operation,collection,key=key,document=value))
     if operation=='delete':next_model.pop(identity,None)
     else:next_model[identity]=value
    # Mixed commands take the general application path; an empty inner batch
    # changes no documents and keeps the same atomic outer transaction.
    if batch%3==0:changes.insert(0,cmd('batch',operations=[]))
    commands.extend([cmd('batch',operations=changes),cmd('find',limit=1000,sort={'n':1}),cmd('find','é😀',limit=1000,sort={'n':1})]);model=next_model
    for c in ['orders','é😀']:
     expected.append(sorted([dict(key=k,document=v) for (col,k),v in model.items() if col==c],key=lambda r:(r['document']['n'],r['key'])))
   rows=execute(binary,root/str(trial),commands);assert all(r['status']==0 for r in rows),rows
   actual=[rows[i]['value']['records'] for i in range(2,len(rows)) if (i-2)%3 in [1,2]];assert actual==expected,(trial,actual,expected)
  # Last duplicate command-envelope key wins, including escaped spellings.
  raw='''[{"op":"create_collection","collection":"orders"},{"op":"batch","operations":[{"op":"delete","op":"upsert","collection":"missing","collection":"orders","key":"wrong","\\u006bey":"right","document":0,"document":{"x":7}}]},{"op":"get","collection":"orders","key":"right"}]'''
  f=root/'raw.json';f.write_text(raw);r=subprocess.run([str(binary),str(root/'duplicates'),str(f)],capture_output=True,text=True,env=ENV,check=True);replies=[json.loads(x) for x in r.stdout.splitlines()];assert all(x['status']==0 for x in replies) and replies[2]['value']=={'x':7},replies
  bad=[cmd('upsert',key='',document={}),cmd('insert',key='a',document=0),cmd('replace',key='absent',document={}),cmd('upsert','absent',key='x',document={})]
  for i,(write,status) in enumerate(zip(bad,[22,22,404,404])):
   rows=execute(binary,root/('bad'+str(i)),[cmd('create_collection'),cmd('batch',operations=[cmd('upsert',key='first',document={'v':1}),write]),cmd('count')]);assert rows[1]['status']==status and rows[2]['value']==0,rows
 print('PASS 216 independently modeled pure/mixed atomic batches, nested values, binary Unicode identities, repeated keys, duplicate envelope keys and rollback on invalid writes',flush=True)
if __name__=='__main__':main()
