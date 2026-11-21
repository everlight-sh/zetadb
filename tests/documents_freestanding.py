#!/usr/bin/env python3
"""Native collection/computed/watch persistence in an empty Linux root."""
import argparse,json,os,platform,shutil,subprocess,tempfile
from pathlib import Path
from binary_audit import audit

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--binary',type=Path,required=True);args=parser.parse_args()
    assert platform.system()=='Linux' and os.geteuid()==0
    binary=args.binary.resolve();audit(binary)
    with tempfile.TemporaryDirectory(prefix='zetadb-document-empty-root-') as directory:
        root=Path(directory);shutil.copyfile(binary,root/'zetadb');(root/'zetadb').chmod(0o755)
        def run(commands):
            (root/'commands.json').write_text(json.dumps(commands))
            result=subprocess.run([shutil.which('chroot') or '/usr/sbin/chroot',str(root),'/zetadb','/data','/commands.json'],env={},capture_output=True,text=True,timeout=20)
            assert result.returncode==0,(result.stdout,result.stderr)
            return [json.loads(line) for line in result.stdout.splitlines()]
        commands=[{'op':'create_collection','collection':'orders'},
                  {'op':'define_fields','collection':'orders','fields':{'total':{'$multiply':['$qty','$price']}}},
                  {'op':'insert','collection':'orders','key':'a','document':{'qty':3,'price':7}},
                  {'op':'create_computed','collection':'summary','source':'orders','pipeline':[{'$group':{'_id':None,'total':{'$sum':'$total'},'n':{'$count':{}}}}]},
                  {'op':'checkpoint'}]
        assert all(row['status']==0 for row in run(commands))
        rows=run([{'op':'get','collection':'orders','key':'a'}, {'op':'get','collection':'summary','key':'null'},
                  {'op':'watch','after':0}, {'op':'verify'}, {'op':'backup','path':'/backup'}])
        assert rows[0]['value']=={'qty':3,'price':7,'total':21}
        assert rows[1]['value']=={'_id':None,'total':21,'n':1}
        assert len([event for event in rows[2]['value'] if event['key'] is not None])==2
        assert rows[3]['status']==rows[4]['status']==0
        assert {p.name for p in root.iterdir()}=={'zetadb','commands.json','data','backup'}
    print('PASS native documents, maintained collections, replay and verified backup in an empty root: no /lib, /usr, /proc or runtime assets')

if __name__=='__main__':main()
