#!/usr/bin/env python3
"""MurmurHash64A compatibility for all tails and page boundaries, unaligned."""
import os,shlex,subprocess,sys,tempfile
from pathlib import Path
from binary_audit import audit
ROOT=Path(__file__).resolve().parents[1]
def model(data):
    mask=(1<<64)-1;m=0xc6a4a7935bd1e995;h=len(data)*m&mask
    for i in range(len(data)//8):
        k=int.from_bytes(data[i*8:i*8+8],'little')*m&mask;k^=k>>47;k=k*m&mask;h=((h^k)*m)&mask
    if len(data)%8:h=((h^int.from_bytes(data[len(data)//8*8:],'little'))*m)&mask
    h^=h>>47;h=h*m&mask;h^=h>>47
    return (h+(1<<63))%(1<<64)-(1<<63)
def main():
    with tempfile.TemporaryDirectory(prefix='zetadb-page-checksum-') as t:
        binary=Path(t)/'hash';subprocess.run([str(ROOT/'neo'),'build','tests/fixtures/page_checksum.neo','-o',str(binary)],cwd=ROOT,capture_output=True,text=True,check=True);audit(binary)
        lengths=list(range(65))+[127,128,129,255,256,257,4095,4096]
        for n in lengths:
            expected=model(bytes((i*73+19)%256 for i in range(n)))
            for offset in (0,1,7,15):
                result=subprocess.run(shlex.split(os.environ.get('NEO_RUNNER',''))+[str(binary),str(n),str(offset)],capture_output=True,text=True,check=True)
                assert int(result.stdout)==expected,(n,offset,result.stdout,expected)
    print(f'PASS {len(lengths)*4} independent MurmurHash64A page/tail/alignment cases',flush=True)
if __name__=='__main__':main()
