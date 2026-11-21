#!/usr/bin/env python3
import json,random,subprocess,tempfile
from pathlib import Path
from documents_smoke import build,cmd,ENV

def main(binary=None):
 binary=binary or build('tests/fixtures/document_dirty.neo','zetadb-dirty');rng=random.Random(261108)
 commands=[cmd('create_collection'),cmd('define_fields',fields={'double':{'$multiply':['$n',2]}}),cmd('create_computed','summary',source='orders',pipeline=[{'$group':{'_id':'$team','sum':{'$sum':'$double'},'n':{'$count':{}}}}])];expected=[{}, {}, {}];model={}
 for turn in range(260):
  before=dict(model);operations=[]
  for _ in range(rng.randrange(1,9)):
   key=str(rng.randrange(70))
   if rng.randrange(5)==0:operations.append(cmd('delete',key=key));model.pop(key,None)
   else:
    value={'n':rng.randrange(-1000,1000),'team':rng.randrange(13)}
    operations.append(cmd('upsert',key=key,document=value));model[key]={**value,'double':value['n']*2}
  if turn%11==0:operations.insert(0,cmd('batch',operations=[]))
  commands.append(cmd('batch',operations=operations))
  expected.append({k:(before.get(k),model.get(k)) for k in before.keys()|model.keys() if before.get(k)!=model.get(k)})
  if turn%25==0:
   commands.extend([cmd('create_index',name='n_index',fields={'n':1}),cmd('drop_index',name='n_index')]);expected.extend([{},{}])
 with tempfile.TemporaryDirectory(prefix='zetadb-dirty-') as temp:
  root=Path(temp);f=root/'commands.json';f.write_text(json.dumps(commands));result=subprocess.run([str(binary),str(root/'db'),str(f)],capture_output=True,text=True,env=ENV,timeout=120)
  assert result.returncode==0,result.stderr;rows=[json.loads(x) for x in result.stdout.splitlines()];assert len(rows)==len(expected)
  fast=0
  for command,row,wanted in zip(commands,rows,expected):
   assert row['status']==0,(command,row)
   actual={e['key']:(e['before'],e['after']) for e in row['events'] if e['key'] is not None}
   assert actual==wanted,(command,actual,wanted)
   fast+=row['prefix']
  assert fast>10,(fast,len(rows))
 print(f'PASS {len(commands)} complete commit event models and sparse/dense exact differential comparisons: inserts, replacements, duplicate writes, append-only computed rows, deletes, index metadata and mixed nested batches; {fast} preserved-prefix commits',flush=True)
if __name__=='__main__':main()
