#!/usr/bin/env python3
"""Independent byte-KV model, real Go differential checks and recovery faults."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import platform
import random
import resource
import selectors
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time

from binary_audit import audit, check_imports
ROOT=Path(__file__).resolve().parents[1]
RUNNER=shlex.split(os.environ.get('NEO_RUNNER',''))


def encode(ops):return json.dumps(ops,separators=(',',':'))
def put(key,value):return {'op':'put','key':key.hex(),'value':value.hex()}
def get(key):return {'op':'get','key':key.hex()}
def delete(key):return {'op':'delete','key':key.hex()}
def scan(model):return {'status':0,'rows':[[k.hex(),v.hex()] for k,v in sorted(model.items())]}

def model_command(model,op):
    name=op['op']
    if name=='scan':return scan(model)
    if name=='count':return {'status':0,'count':len(model)}
    if name in ('sync','pause'):return {'status':0}
    if name=='get':
        key=bytes.fromhex(op['key']);return {'status':0,'found':key in model,'value':model.get(key,b'').hex()}
    if name in ('batch','abort'):
        staged=dict(model)
        for entry in op['ops']:
            if not entry.get('key') or len(bytes.fromhex(entry['key']))>4026 or entry['op'] not in ('put','delete'):
                return {'status':22}
            model_command(staged,entry)
        if name=='batch':model.clear();model.update(staged)
        return {'status':0}
    key=bytes.fromhex(op['key'])
    if not key or len(key)>4026:return {'status':22}
    if name=='put':model[key]=bytes.fromhex(op['value'])
    elif name=='delete':model.pop(key,None)
    else:return {'status':22}
    return {'status':0}


def fnv(data,seed=14695981039346656037):
    for byte in data:seed=((seed^byte)*1099511628211)&((1<<64)-1)
    return seed

def frame(payload,count):
    header=struct.pack('<QQQ',3544386019788085313,len(payload),count)
    return header+struct.pack('<Q',fnv(payload,fnv(header)))+payload+struct.pack('<QQ',len(payload)+48,3544386015341008961)


def fail_syscall(number,error,files_only=False):
    def install():
        class Filter(ctypes.Structure):_fields_=[('code',ctypes.c_ushort),('jt',ctypes.c_ubyte),('jf',ctypes.c_ubyte),('k',ctypes.c_uint)]
        class Program(ctypes.Structure):_fields_=[('len',ctypes.c_ushort),('filter',ctypes.POINTER(Filter))]
        if files_only:
            items=[(0x20,0,0,0),(0x15,0,3,number),(0x20,0,0,16),(0x35,0,1,3),(0x06,0,0,0x50000|error),(0x06,0,0,0x7fff0000)]
        else:items=[(0x20,0,0,0),(0x15,0,1,number),(0x06,0,0,0x50000|error),(0x06,0,0,0x7fff0000)]
        instructions=(Filter*len(items))(*(Filter(*item) for item in items));program=Program(len(items),instructions)
        libc=ctypes.CDLL(None,use_errno=True)
        assert libc.prctl(38,1,0,0,0)==0
        assert libc.prctl(22,2,ctypes.byref(program),0,0)==0
    return install


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--go-binary',type=Path);args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='zetadb-kvdb-test-') as temp:
        root=Path(temp);binary=root/'zetadb-kv';probe=root/'fault-probe'
        for source,target in [('src/main.neo',binary),('src/fault_probe.neo',probe)]:
            result=subprocess.run([str(ROOT/'neo'),'build',source,'--report','-o',str(target)],cwd=ROOT,capture_output=True,text=True,check=True)
            check_imports(json.loads(result.stdout)['undefined_symbols'])
            audit(target)
        counter=0
        def execute(directory,ops,go=False,preexec=None,check=True):
            nonlocal counter
            counter+=1;source=root/f'commands-{counter}.json';source.write_text(encode(ops))
            command=[str(args.go_binary.resolve()),'-dir',str(directory),'-durable=true','-script',str(source)] if go else RUNNER+[str(binary),str(directory),'script',str(source)]
            result=subprocess.run(command,capture_output=True,text=True,timeout=90,preexec_fn=preexec)
            if check:assert result.returncode==0,(command,result.returncode,result.stdout[-2000:],result.stderr)
            rows=[json.loads(line) for line in result.stdout.splitlines()]
            return result,rows
        def compare(rows,expected):
            assert len(rows)==len(expected),(len(rows),len(expected))
            for actual,want in zip(rows,expected):
                if want['status']!=0:assert actual['status']!=0,(actual,want)
                else:assert actual==want,(actual,want)
        rng=random.Random(24102651);model={};native_dir=root/'model-zetadb';godir=root/'model-go'
        keys=[b'\0',b'\xff',b'a',b'a\0',b'a\xff',b'\xff'*8,b'\x80'+b'\0'*7,b'x'*4026]
        keys += [rng.randbytes(rng.randrange(1,49)) for _ in range(120)]
        operations=[]
        for key in keys:operations.append(put(key,rng.randbytes(rng.choice([0,1,7,8,9,31,255,1024]))))
        operations += [{'op':'scan'}]
        for _ in range(320):
            kind=rng.choice(['put','get','delete','batch','abort','scan']);key=rng.choice(keys)
            if kind=='put':op=put(key,rng.randbytes(rng.randrange(0,2049)))
            elif kind=='get':op=get(key)
            elif kind=='delete':op=delete(key)
            elif kind=='scan':op={'op':'scan'}
            else:
                entries=[]
                for _ in range(rng.randrange(0,8)):
                    key=rng.choice(keys);entries.append(put(key,rng.randbytes(rng.randrange(0,129))) if rng.randrange(2) else delete(key))
                op={'op':kind,'ops':entries}
            operations.append(op)
        operations += [{'op':'batch','ops':[put(b'rollback',b'no'),put(b'',b'bad')]},get(b'rollback'),{'op':'scan'}]
        for epoch in range(3):
            chunk=operations[epoch*len(operations)//3:(epoch+1)*len(operations)//3]
            expected=[model_command(model,op) for op in chunk]
            _,rows=execute(native_dir,chunk);compare(rows,expected)
            if args.go_binary:
                _,rows=execute(godir,chunk,go=True);compare(rows,expected)
        print(f'PASS {len(operations)} model operations: arbitrary binary keys/values, ordered scans, repeated keys, atomic/aborted/invalid batches and reopen'+(' against the second engine too' if args.go_binary else ''),flush=True)
        # Saturate tombstones repeatedly to exercise same-size rehash and slot reuse.
        directory=root/'tombstones'
        for cycle in range(5):
            entries=[put((cycle*500+i).to_bytes(8,'big'),i.to_bytes(2,'little')) for i in range(500)]
            deletes=[delete((cycle*500+i).to_bytes(8,'big')) for i in range(500)]
            _,rows=execute(directory,[{'op':'batch','ops':entries},{'op':'count'},{'op':'batch','ops':deletes},{'op':'count'}]);assert rows==[{'status':0},{'status':0,'count':500},{'status':0},{'status':0,'count':0}],rows
        print('PASS growth, repeated tombstone saturation and rehash',flush=True)
        lifetime=root/'lifetimes'
        subprocess.run([str(ROOT/'neo'),'build','tests/fixtures/kvdb_lifetimes.neo','-o',str(lifetime)],cwd=ROOT,capture_output=True,text=True,check=True)
        result=subprocess.run(RUNNER+[str(lifetime)],capture_output=True,text=True,check=True,timeout=30,env={**os.environ,'ZETADB_DIR':str(root/'lifetimes-db')})
        assert result.stdout.strip()=='0',(result.stdout,result.stderr)
        print('PASS owning reads survive remap/close, short output canaries, empty values and stale cursor rejection',flush=True)

        directory=root/'prefix-ties';tie_model={b'prefix00'+i.to_bytes(4,'big')+b'\0suffix':bytes([i%251]) for i in range(512)}
        tie_model.update({b'a'+b'\0'*i:bytes([i]) for i in range(1,16)})
        _,rows=execute(directory,[{'op':'batch','ops':[put(k,v) for k,v in reversed(list(tie_model.items()))]},{'op':'scan'}]);assert rows[-1]==scan(tie_model)
        _,rows=execute(directory,[{'op':'scan'}]);assert rows==[scan(tie_model)]
        print('PASS radix equal-prefix fallback and zero-padding/prefix ordering before checkpoint and after reopen',flush=True)
        limits=root/'limits-probe';subprocess.run([str(ROOT/'neo'),'build','tests/fixtures/kvdb_limits.neo','-o',str(limits)],cwd=ROOT,capture_output=True,text=True,check=True);audit(limits)
        result=subprocess.run(RUNNER+[str(limits)],env={**os.environ,'ZETADB_DIR':str(root/'limits-db')},capture_output=True,text=True,check=True);assert result.stdout.strip()=='0',result
        print('PASS compaction 4-GiB/negative-offset guards before publication and unsigned 32-bit record-offset boundaries',flush=True)
        # Every cut of a multi-row transaction must recover all of the prefix and
        # none of the incomplete transaction. Repair must permit a later commit.
        template=root/'template';prefix=[put(b'base',b'old')];batch=[put(b'one',b'1'*13),put(b'two',b'2'*17),delete(b'base')]
        execute(template,prefix);before=(template/'store.axkv').read_bytes()
        payload=b''.join(struct.pack('<ii',len(bytes.fromhex(op['key'])),-1 if op['op']=='delete' else len(bytes.fromhex(op['value'])))+bytes.fromhex(op['key'])+(b'' if op['op']=='delete' else bytes.fromhex(op['value'])) for op in batch)
        tail=frame(payload,len(batch));complete=before+tail
        for cut in range(len(tail)+1):
            directory=root/'cut';directory.mkdir(exist_ok=True);(directory/'store.axkv').write_bytes(before+tail[:cut]);wanted={b'base':b'old'}
            if cut==len(tail):
                for op in batch:model_command(wanted,op)
            _,rows=execute(directory,[{'op':'scan'},put(b'after',b'ok'),get(b'after')]);assert rows[0]==scan(wanted),(cut,rows[0],wanted);assert rows[-1]['value']==b'ok'.hex()
            assert (directory/'store.axkv').stat().st_size>len(before)
        print(f'PASS all {len(tail)+1} transaction truncation boundaries and append after repair',flush=True)
        # Fully framed corrupt records are rejected, even when an attacker fixes
        # the checksum but leaves invalid record lengths/counts.
        mutants=[]
        for offset in (0,8,16,100,4096,4096+24,len(complete)-17,len(complete)-8):
            data=bytearray(complete);data[offset]^=1;mutants.append(bytes(data))
        for kn,vn,payload,count in [(0,0,b'',1),(-1,0,b'',1),(1,-2,b'x',1),(1,16777217,b'x',1),(2,1,b'x',1),(1,0,b'x',2)]:
            mutants.append(before+frame(struct.pack('<ii',kn,vn)+payload,count))
        for i,data in enumerate(mutants):
            directory=root/f'corrupt-{i}';directory.mkdir();file=directory/'store.axkv';file.write_bytes(data)
            result,_=execute(directory,[{'op':'count'}],check=False);assert result.returncode==2 and 'open failed' in result.stderr,(i,result.returncode,result.stderr);assert file.read_bytes()==data
        print(f'PASS {len(mutants)} header/checksum/footer/forged-length corruption cases without partial publication',flush=True)
        # A cache may be absent/stale/truncated. The log remains authoritative.
        for variant in ('missing','truncated','header','forged-capacity','table','order','checksum'):
            directory=root/('index-'+variant);execute(directory,[put(b'cache-key',b'cache-value')]);index=directory/'index.axki';original=index.read_bytes();data=bytearray(original)
            if variant=='missing':index.unlink()
            elif variant=='truncated':index.write_bytes(data[:127])
            elif variant=='header':data[0]^=1;index.write_bytes(data)
            elif variant=='forged-capacity':
                struct.pack_into('<q',data,32,0);struct.pack_into('<Q',data,24,fnv(data[32:256],fnv(data[:24])));index.write_bytes(data)
            else:
                body_end=struct.unpack_from('<q',data,72)[0];table_size=struct.unpack_from('<q',data,56)[0]
                if variant=='table':
                    for at in range(256,256+table_size,4096):data[at]^=1
                elif variant=='order':data[256+table_size]^=1
                else:
                    # Only the index pages' checksums: a wrong checksum for the store's last page sends the open to the log instead.
                    for at in range(body_end,struct.unpack_from('<q',data,160)[0],8):data[at]^=1
                index.write_bytes(data)
            result,rows=execute(directory,[{'op':'scan'} if variant=='order' else get(b'cache-key')],check=False)
            if variant in ('table','order','checksum'):
                assert result.returncode!=0 and rows[0]['status']!=0,(variant,result.returncode,rows)
                assert not index.exists(),'poisoned cache must be invalidated on close'
                _,rows=execute(directory,[get(b'cache-key')])
            else:assert result.returncode==0,(variant,result.stderr)
            if variant!='order':assert rows[0]['value']==b'cache-value'.hex(),(variant,rows)
        directory=root/'external-log-change';execute(directory,[put(b'key',b'value')]);file=directory/'store.axkv';data=bytearray(file.read_bytes());data[-17]^=1;file.write_bytes(data)
        result,_=execute(directory,[get(b'key')],check=False);assert result.returncode!=0 and 'open failed' in result.stderr
        # A store rewritten with other bytes of the same size while its file times and
        # the checkpoint's stay equal (set here, as a coarse clock does by itself) is replayed from the log.
        directory=root/'same-size-rewrite';execute(directory,[put(b'key',b'old-value')]);file=directory/'store.axkv';index=directory/'index.axki'
        data=bytearray(file.read_bytes());at=data.index(b'old-value');payload_at=4096+32;size=struct.unpack_from('<Q',data,4096+8)[0];count=struct.unpack_from('<Q',data,4096+16)[0]
        data[at:at+9]=b'new-value';struct.pack_into('<Q',data,4096+24,fnv(bytes(data[payload_at:payload_at+size]),fnv(bytes(data[4096:4096+24]))));file.write_bytes(data)
        patched=bytearray(index.read_bytes());st=file.stat();struct.pack_into('<7q',patched,96,st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns//10**9,st.st_mtime_ns%10**9,st.st_ctime_ns//10**9,st.st_ctime_ns%10**9)
        struct.pack_into('<Q',patched,24,fnv(patched[32:256],fnv(patched[:24])));index.write_bytes(patched)
        _,rows=execute(directory,[get(b'key')]);assert rows[0]['value']==b'new-value'.hex(),rows
        print('PASS missing/stale/truncated/forged checkpoint fallback; lazy page corruption rejection and cache invalidation; a same-size rewrite and changed-log corruption cannot hide behind a checkpoint',flush=True)
        # The open hashes the last data page, so the damaged value sits in an earlier one:
        # the store keeps keys in order, and 'tail' sorts after 'silent'.
        directory=root/'silent-data-corruption';execute(directory,[put(b'silent',b'protected'),put(b'tail',__import__('random').Random(1).randbytes(9000))]);file=directory/'store.axkv';index=directory/'index.axki';data=bytearray(file.read_bytes());at=data.index(b'protected');assert at//4096<(len(data)-1)//4096;data[at]^=1;file.write_bytes(data)
        # Bind to the changed stat to simulate hardware corruption with unchanged
        # metadata. Per-data-page checksums must still reject the returned value.
        data=bytearray(index.read_bytes());st=file.stat();identity=(st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns//10**9,st.st_mtime_ns%10**9,st.st_ctime_ns//10**9,st.st_ctime_ns%10**9)
        struct.pack_into('<7q',data,96,*identity);struct.pack_into('<Q',data,24,fnv(data[32:256],fnv(data[:24])));index.write_bytes(data)
        result,rows=execute(directory,[get(b'silent')],check=False);assert result.returncode!=0 and rows and rows[0]['status']!=0,(result.returncode,rows,result.stderr)
        print('PASS lazy data-page checksums reject silent data corruption even with matching checkpoint metadata',flush=True)
        # Crash immediately after acknowledgement: no Close/checkpoint is allowed.
        directory=root/'ack-crash';execute(directory,[put(b'base',b'old')]);commands=root/'ack.json';commands.write_text(encode([{'op':'batch','ops':[put(b'ack1',b'durable'),put(b'ack2',b'bytes')]},{'op':'pause','ms':10000}]))
        process=subprocess.Popen(RUNNER+[str(binary),str(directory),'script',str(commands)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            ready=selectors.DefaultSelector();ready.register(process.stdout,selectors.EVENT_READ);assert ready.select(30),'no commit acknowledgement';line=process.stdout.readline();assert json.loads(line)=={'status':0},line
            contender,_=execute(directory,[{'op':'count'}],check=False);assert contender.returncode!=0 and 'open failed' in contender.stderr
        finally:process.kill();process.communicate(timeout=15)
        _,rows=execute(directory,[get(b'ack1'),get(b'ack2')]);assert [row['value'] for row in rows]==[b'durable'.hex(),b'bytes'.hex()]
        print('PASS exclusive directory ownership and SIGKILL after full-sync acknowledgement',flush=True)
        if platform.system()=='Linux' and not RUNNER:
            arm=platform.machine() in ('arm64','aarch64');write_nr=64 if arm else 1;sync_nr=82 if arm else 74
            for name,install in [('ENOSPC',fail_syscall(write_nr,28,True)),('sync-EIO',fail_syscall(sync_nr,5))]:
                directory=root/name;execute(directory,[put(b'base',b'old')]);result,rows=execute(directory,[put(b'failed',b'maybe'),put(b'later',b'forbidden')],preexec=install,check=False)
                assert result.returncode!=0 and len(rows)==2 and all(row['status']!=0 for row in rows),(name,result.returncode,rows,result.stderr)
                _,rows=execute(directory,[get(b'base'),get(b'failed'),get(b'later')]);assert rows[0]['value']==b'old'.hex() and not rows[2]['found'],rows
                if name=='ENOSPC':assert not rows[1]['found']
            directory=root/'short-write';execute(directory,[put(b'base',b'old')]);limit=(directory/'store.axkv').stat().st_size+80
            def restrict_size():signal.signal(signal.SIGXFSZ,signal.SIG_IGN);resource.setrlimit(resource.RLIMIT_FSIZE,(limit,limit))
            result,rows=execute(directory,[{'op':'batch','ops':[put(b'new1',b'a'*128),put(b'new2',b'b'*128)]},put(b'later',b'no')],preexec=restrict_size,check=False)
            assert result.returncode!=0 and all(row['status']!=0 for row in rows),(result.returncode,rows,result.stderr)
            _,rows=execute(directory,[{'op':'scan'}]);assert rows==[scan({b'base':b'old'})],rows
            directory=root/'compact-publish-failure';execute(directory,[put(b'base',b'old')]);rename_nr=38 if arm else 82
            result,rows=execute(directory,[put(b'ack',b'preserved'),{'op':'sync'}],preexec=fail_syscall(rename_nr,5),check=False)
            assert result.returncode!=0 and rows[0]['status']==0 and rows[1]['status']!=0,(result.returncode,rows,result.stderr)
            _,rows=execute(directory,[get(b'base'),get(b'ack')]);assert [row['value'] for row in rows]==[b'old'.hex(),b'preserved'.hex()]
            print('PASS failed atomic compaction publication preserves previously acknowledged commits',flush=True)
            print('PASS kernel-injected ENOSPC, fsync EIO, poisoned-write rejection, actual short writes and torn-tail repair',flush=True)
        # Kill a large transaction as its write extends the file. The recovered
        # index count must be exactly the prefix or the complete transaction.
        for attempt in range(3):
            directory=root/f'during-{attempt}';execute(directory,[put(b'base',b'old')]);size=(directory/'store.axkv').stat().st_size
            process=subprocess.Popen(RUNNER+[str(probe)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env={**os.environ,'ZETADB_DIR':str(directory)})
            try:
                ready=selectors.DefaultSelector();ready.register(process.stdout,selectors.EVENT_READ);assert ready.select(30);assert process.stdout.readline().strip()=='staged'
                deadline=time.monotonic()+30
                while (directory/'store.axkv').stat().st_size==size and time.monotonic()<deadline:time.sleep(.0002)
                assert (directory/'store.axkv').stat().st_size>size,'append did not begin'
            finally:process.kill();process.communicate(timeout=15)
            _,rows=execute(directory,[{'op':'count'},get(b'base')]);assert rows[0]['count'] in (1,513) and rows[1]['value']==b'old'.hex(),rows
        print('PASS 3 SIGKILL-after-append-start atomic recovery trials',flush=True)
        # Every row was acknowledged before compaction starts. Either complete
        # generation must survive a crash while the temporary file is growing
        # or immediately after its atomic publication.
        for attempt in range(2):
            directory=root/f'compact-crash-{attempt}';execute(directory,[put(b'base',b'old')]);old_inode=(directory/'store.axkv').stat().st_ino
            process=subprocess.Popen(RUNNER+[str(probe)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env={**os.environ,'ZETADB_DIR':str(directory),'ZETADB_CHECKPOINT':'1'})
            try:
                assert process.stdout.readline().strip()=='staged';assert process.stdout.readline().strip()=='committed'
                deadline=time.monotonic()+30;observed=False
                while time.monotonic()<deadline:
                    temporary=directory/'compact.tmp'
                    try:observed=temporary.stat().st_size>4096
                    except FileNotFoundError:pass
                    observed=observed or (directory/'store.axkv').stat().st_ino!=old_inode
                    if observed:break
                    time.sleep(.0001)
                assert observed,'compaction did not start'
            finally:process.kill();process.communicate(timeout=15)
            _,rows=execute(directory,[{'op':'count'},get(b'base')]);assert rows[0]['count']==513 and rows[1]['value']==b'old'.hex(),rows
        print('PASS 2 SIGKILL compaction-generation trials preserve all previously acknowledged rows',flush=True)

    print('KV DATABASE VERIFICATION PASS',flush=True)

if __name__=='__main__':main()
