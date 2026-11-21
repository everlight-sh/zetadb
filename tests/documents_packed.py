#!/usr/bin/env python3
"""Independent typed-document codec: exact bytes, full JSON, malformed offsets."""
import json,os,random,struct,subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def u32(x):return struct.pack('<I',x)
def encode(value):
    if value is None:return b'\1'
    if isinstance(value,bool):return b'\10' if value else b'\2'
    if isinstance(value,int) and -(1<<63)<=value<(1<<63):return b'\3'+struct.pack('<q',value)
    if isinstance(value,(int,float)):
        raw=json.dumps(value).encode();return b'\7'+u32(len(raw))+raw
    if isinstance(value,str):
        raw=value.encode();return b'\4'+u32(len(raw))+raw
    if isinstance(value,list):
        chunks=[encode(v) for v in value];at=9+4*len(chunks);offsets=[at]
        for v in chunks:at+=len(v);offsets.append(at)
        return b'\5'+u32(len(chunks))+b''.join(map(u32,offsets))+b''.join(chunks)
    keys=[k.encode() for k in value];chunks=[encode(v) for v in value.values()];at=13+8*len(keys);ko=[at]
    for k in keys:at+=len(k);ko.append(at)
    vo=[at]
    for v in chunks:at+=len(v);vo.append(at)
    return b'\6'+u32(len(keys))+b''.join(map(u32,ko+vo))+b''.join(keys+chunks)
def main():
    binary=Path(os.environ.get('ZETADB_PACKED_BINARY',ROOT/'build/document-packed-probe'))
    if 'ZETADB_PACKED_BINARY' not in os.environ:
        from documents_smoke import build
        binary=build('tests/document_packed_probe.neo','document-packed-probe')
    rng=random.Random(260263)
    atoms=[None,True,False,0,-1,1,2**63-1,-2**63,2**63,-2**63-1,1.0,1.5,1e300,'','café 🚀','\x00\n\t"\\',[],{}]
    def value(depth=0):
        if depth>3 or rng.randrange(3)==0:return rng.choice(atoms)
        if rng.randrange(2):return [value(depth+1) for _ in range(rng.randrange(8))]
        return {rng.choice(['a','é','\x00','"\\',''])+str(i):value(depth+1) for i in range(rng.randrange(8))}
    values=atoms+[value() for _ in range(350)]+[{'x':[{'nested':[1,None,'hello']}]}]
    cases=[{'value':v} for v in values]+[{'value':v,'bytes':encode(v).hex()} for v in values]
    malformed=[b'',b'\0',b'\11',b'\1x',b'\3'+b'\0'*7,b'\4'+u32(2)+b'a',b'\4'+u32(1)+b'\xff',b'\7'+u32(4)+b'true',b'\7'+u32(2)+b'01',b'\5'+u32(2**32-1)+b'\0'*4]
    for sample in [[],{},[1,2],{'a':1,'é':{'nested':None}}]:
        raw=encode(sample)
        for end in range(len(raw)):malformed.append(raw[:end])
        for at in range(5,9+4*(len(sample)) if isinstance(sample,list) else 13+8*len(sample),4):
            for invalid in [0,len(raw)+1,2**32-1]:malformed.append(raw[:at]+u32(invalid)+raw[at+4:])
    cases.extend({'value':None,'bytes':b.hex()} for b in malformed)
    for start in range(0,len(cases),30):
        batch=cases[start:start+30];payload=''.join(json.dumps(v,ensure_ascii=False).encode().hex()+'\n' for v in batch)
        run=subprocess.run([str(binary)],input=payload,text=True,capture_output=True,env={**os.environ,'NEO_THREADS':'1'},timeout=60)
        assert run.returncode==0,(start,run.returncode,run.stderr)
        replies=[json.loads(x) for x in run.stdout.splitlines()];assert len(replies)==len(batch),(start,run.stdout)
        for i,(case,reply) in enumerate(zip(batch,replies),start):
            if i>=2*len(values):assert not reply['ok'],(i,case,reply);continue
            v=case['value'];assert reply['ok'] and reply['value']==v,(i,case,reply)
            assert bytes.fromhex(reply['binary'])==encode(v),(i,case,reply)
            from documents_binary import word_checksum
            assert reply['hash']==int.from_bytes(word_checksum(bytes(range(24))+encode(v)),'little',signed=True),(i,case,reply)
            assert reply['fields']==(list(v.values()) if isinstance(v,dict) else []),(i,case,reply)
    print(f'PASS {2*len(values)} typed-document encode/decode cases and {len(malformed)} malformed spans')
if __name__=='__main__':main()
