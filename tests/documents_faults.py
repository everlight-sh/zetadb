#!/usr/bin/env python3
"""Kernel faults against the native document journal, never a libc shim."""
import json,os,platform,resource,signal,struct,subprocess,tempfile
from pathlib import Path
from documents_smoke import ROOT,ENV,build,cmd,execute
from kvdb_smoke import fail_syscall

def main():
    if platform.system()!='Linux':
        print('SKIP native document syscall faults: Linux seccomp required');return
    binary=build('src/document_main.neo','zetadb-faults')
    arm=platform.machine() in ('arm64','aarch64')
    with tempfile.TemporaryDirectory(prefix='zetadb-document-faults-') as folder:
        root=Path(folder)
        def run(path,commands,preexec=None):
            source=root/'fault-commands.json';source.write_text(json.dumps(commands))
            result=subprocess.run([str(binary),str(path),str(source)],cwd=ROOT,env=ENV,capture_output=True,text=True,preexec_fn=preexec,timeout=30)
            return result,[json.loads(line) for line in result.stdout.splitlines()]
        def seed(path):
            assert all(row['status']==0 for row in execute(binary,path,[cmd('create_collection'),cmd('insert',key='base',document={'v':1})]))
        for name,install in [('ENOSPC',fail_syscall(64 if arm else 1,28,True)),('data-sync-EIO',fail_syscall(83 if arm else 75,5))]:
            path=root/name;seed(path)
            result,rows=run(path,[cmd('insert',key='uncertain',document={'v':2}),cmd('insert',key='later',document={'v':3})],install)
            assert result.returncode!=0 and len(rows)==2 and all(row['status']!=0 for row in rows),(name,result.returncode,rows,result.stderr)
            recovered=execute(binary,path,[cmd('get',key='base'),cmd('get',key='uncertain'),cmd('get',key='later'),{'op':'verify'}])
            assert recovered[0]['value']=={'v':1} and recovered[2]['status']==404 and recovered[3]['status']==0,recovered
            # A complete write followed by failed data sync has an uncertain outcome.
            if name=='ENOSPC':assert recovered[1]['status']==404,recovered
        path=root/'short-write';seed(path);raw=(path/'documents.axdb').read_bytes()
        if struct.unpack_from('<Q',raw,8)[0]==2:
            from documents_binary import checksum
            roots=[struct.unpack_from('<QQQ',raw,at+8) for at in [40,80] if raw[at:at+8]==b'AXDRT001' and checksum(raw[at:at+32])==raw[at+32:at+40]]
            assert roots;limit=max(roots,key=lambda r:r[2])[0]+60
        else:limit=len(raw)+60
        def restrict_size():
            signal.signal(signal.SIGXFSZ,signal.SIG_IGN);resource.setrlimit(resource.RLIMIT_FSIZE,(limit,limit))
        result,rows=run(path,[cmd('batch',operations=[cmd('insert',key='a',document={'value':'x'*256}),cmd('insert',key='b',document={'value':'y'*256})]),cmd('insert',key='later',document={'v':3})],restrict_size)
        assert result.returncode!=0 and len(rows)==2 and all(row['status']!=0 for row in rows),(result.returncode,rows,result.stderr)
        recovered=execute(binary,path,[cmd('count'),cmd('get',key='base'),{'op':'verify'}])
        assert recovered==[{'status':0,'value':1},{'status':0,'value':{'v':1}},{'status':0,'value':None}],recovered
        # compact publishes a rewritten file by rename; checkpoint writes its
        # reference frames in place and fails on the data sync instead.
        for name,op,number in [('compact-publication','compact',38 if arm else 82),('checkpoint-data-sync','checkpoint',83 if arm else 75)]:
            path=root/name;seed(path);assert execute(binary,path,[cmd('insert',key='ack',document={'v':2})])[0]['status']==0
            result,rows=run(path,[{'op':op}],fail_syscall(number,5))
            assert len(rows)==1 and rows[0]['status']!=0,(name,result.returncode,rows,result.stderr)
            recovered=execute(binary,path,[cmd('get',key='base'),cmd('get',key='ack'),{'op':'verify'}])
            assert [row['value'] for row in recovered[:2]]==[{'v':1},{'v':2}] and recovered[2]['status']==0,(name,recovered)
    print('PASS native journal ENOSPC, data-sync EIO, poisoned commits, actual short writes, atomic rollback/tail repair and failed compact/checkpoint publication',flush=True)
if __name__=='__main__':main()
