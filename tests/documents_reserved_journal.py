"""Independent reserved-journal format, root recovery and real kernel faults."""
import argparse,ctypes,json,os,platform,resource,signal,struct,subprocess,tempfile,sys,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'tests'))
from documents_smoke import execute,cmd,ENV,build
from documents_binary import header,frame,put_body
from kvdb_smoke import fail_syscall
parser=argparse.ArgumentParser();parser.add_argument('--binary',type=Path);parser.add_argument('--legacy-binary',type=Path);args=parser.parse_args();BINARY=(args.binary or build('src/document_main.neo','zetadb-reserved-journal')).resolve()
def u64(x):return struct.pack('<Q',x)
def fnv(b):
 h=14695981039346656037
 for x in b:h=((h^x)*1099511628211)&((1<<64)-1)
 return h
def root_bytes(end,revision,generation=None):
 p=b'AXDRT001'+u64(end)+u64(revision)+u64(revision if generation is None else generation);return p+u64(fnv(p))
def roots(data):
 assert data[:8]==b'AXDOC001' and struct.unpack_from('<Q',data,8)[0]==2 and fnv(data[:32])==struct.unpack_from('<Q',data,32)[0]
 out=[]
 for at in [40,80]:
  raw=data[at:at+40]
  if len(raw)==40 and raw[:8]==b'AXDRT001' and fnv(raw[:32])==struct.unpack_from('<Q',raw,32)[0]:
   end,revision,generation=struct.unpack_from('<QQQ',raw,8);assert end>=128 and end<=len(data) and generation==revision;out.append((generation,end,revision,at))
 assert out;return sorted(out)
def publish(path,data):
 path.mkdir(exist_ok=True);(path/'documents.axdb').write_bytes(data)
def run(path,commands,preexec=None):
 source=path.parent/'fault-commands.json';source.write_text(json.dumps(commands));r=subprocess.run([str(BINARY),str(path),str(source)],cwd=ROOT,env=ENV,capture_output=True,text=True,preexec_fn=preexec,timeout=60);return r,[json.loads(x) for x in r.stdout.splitlines()]
def assert_bad(path,data,commands=None):
 publish(path,data);r,_=run(path,commands or [cmd('count')]);assert r.returncode!=0,(r.returncode,r.stdout,r.stderr);assert (path/'documents.axdb').read_bytes()==data
with tempfile.TemporaryDirectory(prefix='zetadb-reserved-check-') as t:
 p=Path(t);base=p/'base';expected={'a':{'v':1},'b':{'v':2}}
 commands=[cmd('create_collection'),cmd('batch',operations=[cmd('insert',key=k,document=v) for k,v in expected.items()]),cmd('replace',key='a',document={'v':3})]
 expected['a']={'v':3};replies=execute(BINARY,base,commands+[cmd('find',sort={'v':1}),cmd('watch','',after=0),{'op':'verify'}]);assert all(x['status']==0 for x in replies)
 assert [r['document'] for r in replies[3]['value']['records']]==[expected['b'],expected['a']],replies[3]
 watch=replies[4]['value']
 def event(key,before,after,operation,sequence,ordinal,end):return dict(collection='orders',key=key,before=before,after=after,value=before if after is None else after,operation=operation,sequence=sequence,ordinal=ordinal,endOfCommit=end)
 assert watch==[event(None,None,None,'reset',1,0,True),event('a',None,{'v':1},'insert',2,0,False),event('b',None,{'v':2},'insert',2,1,True),event('a',{'v':1},{'v':3},'replace',3,0,True)],watch
 data=(base/'documents.axdb').read_bytes();generation,end,revision,latest=roots(data)[-1];assert revision==3 and len(data)==262144 and data[end:end+32]==bytes(32)
 # The collection is a general frame; the inserts and the replacement are put
 # frames whose replacement names the image the batch already wrote.
 tags=[b'AXDTB003',b'AXDTB005',b'AXDTB005'];puts={2:put_body([('orders','a','insert',{'v':1}),('orders','b','insert',{'v':2})]),3:put_body([('orders','a','replace',{'v':3})])}
 frames=[];at=128
 while at<end:
  length,seq=struct.unpack_from('<QQ',data,at+8);body=data[at+32:at+32+length];raw=data[at:at+length+48];assert raw==frame(tags[len(frames)],body,seq) and body==puts.get(seq,body);frames.append((at,length,seq));at+=length+48
 assert at==end and len(frames)==3
 read=[cmd('get',key='a'),cmd('get',key='b'),cmd('watch','',after=0),{'op':'verify'}];wanted=[{'status':0,'value':expected['a']},{'status':0,'value':expected['b']},{'status':0,'value':watch},{'status':0,'value':None}]
 assert execute(BINARY,base,read)==wanted and (base/'documents.axdb').read_bytes()==data
 print('PASS exact independent header/root/frame bytes, reserved logical end, complete watch and read-only reopen',flush=True)
 for offset in range(40,120):
  raw=bytearray(data);raw[offset]^=1;path=p/'root-corrupt';publish(path,raw);assert execute(BINARY,path,read)==wanted,offset
  repaired=(path/'documents.axdb').read_bytes();assert len(roots(repaired))==2 and roots(repaired)[0][:3]==roots(repaired)[1][:3]==(revision,end,revision),offset
  assert repaired[128:]==data[128:],offset
 print('PASS all 80 single-byte commit-marker corruptions retain latest acknowledged rows/history and repair checked roots',flush=True)
 for slot in [40,80]:
  raw=bytearray(data);raw[slot:slot+40]=bytes(40);path=p/'zero-root';publish(path,raw);assert execute(BINARY,path,read)==wanted
 for a,b in [(40,80),(72,112),(48,88)]:
  raw=bytearray(data);raw[a]^=1;raw[b]^=1;assert_bad(p/'both-bad',raw)
 for start,length,seq in frames:
  for offset in [start,start+8,start+16,start+24,start+32,start+32+length-1,start+32+length,start+length+47]:
   raw=bytearray(data);raw[offset]^=1;assert_bad(p/'committed-corrupt',raw)
 for end_bad,rev_bad in [(129,revision),(end-1,revision),(end,revision+1),(128,revision)]:
  raw=bytearray(data);raw[latest:latest+40]=root_bytes(end_bad,rev_bad);assert_bad(p/'forged-root',raw)
 print('PASS corrupt acknowledged frames, both bad markers, forged logical boundaries/revisions reject without changing data',flush=True)
 # Legacy byte-stream torn-write recovery remains covered separately. A v2
 # trusted prefix cannot be physically truncated without rejecting the damage.
 for cut in [39,40,79,80,119,120,127,128,*[a+q for a,l,s in frames for q in [1,31,32,l+47]],end-1]:assert_bad(p/'truncated',data[:cut])
 # A complete transaction whose marker was never published remains unacknowledged.
 after=p/'after';publish(after,data);assert execute(BINARY,after,[cmd('insert',key='unacked',document={'payload':'z'*900})])[0]['status']==0
 complete=(after/'documents.axdb').read_bytes();newroot=roots(complete)[-1];assert newroot[0]==4
 raw=bytearray(complete);raw[40:120]=data[40:120];path=p/'unack';publish(path,raw)
 assert execute(BINARY,path,[cmd('get',key='unacked')])==[{'status':404,'value':None}]
 assert execute(BINARY,path,[cmd('insert',key='next',document={'v':4})])[0]['status']==0
 now=(path/'documents.axdb').read_bytes();gen,last,rev,marker=roots(now)[-1];assert now[last:last+32]==bytes(32)
 damaged=bytearray(now);damaged[marker+32]^=1;publish(path,damaged)
 result=execute(BINARY,path,[cmd('get',key='next'),cmd('get',key='unacked')]);assert result==[{'status':0,'value':{'v':4}},{'status':404,'value':None}],result
 print('PASS unpublished complete transaction rollback, shorter replacement and damaged-root recovery cannot resurrect stale tail data',flush=True)
 if platform.system()=='Linux':
  arm=platform.machine() in ('arm64','aarch64')
  for name,injector in [('write-ENOSPC',fail_syscall(64 if arm else 1,28,True)),('data-sync-EIO',fail_syscall(83 if arm else 75,5))]:
   path=p/name;publish(path,data);r,rows=run(path,[cmd('insert',key='uncertain',document={'v':9}),cmd('insert',key='later',document={'v':10})],injector)
   assert r.returncode!=0 and len(rows)==2 and all(x['status']!=0 for x in rows),(name,r.returncode,rows,r.stderr)
   recovered=execute(BINARY,path,[cmd('get',key='a'),cmd('get',key='b'),cmd('get',key='later'),{'op':'verify'}]);assert recovered[:2]==wanted[:2] and recovered[2]['status']==404 and recovered[3]['status']==0,recovered
  path=p/'short-write';publish(path,data);limit=end+60
  def restrict():signal.signal(signal.SIGXFSZ,signal.SIG_IGN);resource.setrlimit(resource.RLIMIT_FSIZE,(limit,limit))
  r,rows=run(path,[cmd('insert',key='short',document={'payload':'x'*256}),cmd('insert',key='later',document={'v':4})],restrict)
  assert r.returncode!=0 and len(rows)==2 and all(x['status']!=0 for x in rows),(r.returncode,rows,r.stderr)
  assert (path/'documents.axdb').read_bytes()[end:end+60]!=data[end:end+60]
  assert execute(BINARY,path,read)==wanted
  print('PASS actual partial write inside reserved space, ENOSPC, data-sync EIO, poisoned writes and acknowledged-prefix recovery',flush=True)
 if platform.system()=='Linux':
  class Filter(ctypes.Structure):_fields_=[('code',ctypes.c_ushort),('jt',ctypes.c_ubyte),('jf',ctypes.c_ubyte),('k',ctypes.c_uint)]
  class Program(ctypes.Structure):_fields_=[('len',ctypes.c_ushort),('filter',ctypes.POINTER(Filter))]
  def fail_root_write():
   libc=ctypes.CDLL(None,use_errno=True);rules=(Filter*6)(Filter(0x20,0,0,0),Filter(0x15,0,3,64 if arm else 1),Filter(0x20,0,0,32),Filter(0x15,0,1,40),Filter(0x06,0,0,0x50000|5),Filter(0x06,0,0,0x7fff0000));program=Program(6,rules)
   assert libc.prctl(38,1,0,0,0)==0 and libc.prctl(22,2,ctypes.byref(program))==0
  path=p/'root-publication-EIO';publish(path,data);r,rows=run(path,[cmd('insert',key='uncertain',document={'v':9}),cmd('insert',key='later',document={'v':4})],fail_root_write)
  assert r.returncode!=0 and len(rows)==2 and all(x['status']!=0 for x in rows),(r.returncode,rows,r.stderr)
  assert execute(BINARY,path,read)==wanted
  for name,number in [('reservation-growth-EIO',46 if arm else 77),('directory-sync-EIO',82 if arm else 74)]:
   path=p/name;publish(path,data);command=cmd('insert',key='large',document={'payload':'x'*300000}) if name.startswith('reservation') else {'op':'compact'}
   r,rows=run(path,[command],fail_syscall(number,5));assert r.returncode!=0 and len(rows)==1 and rows[0]['status']!=0,(name,r.returncode,rows,r.stderr)
   assert execute(BINARY,path,read)==wanted
  print('PASS failed commit-marker write, reservation growth and directory publication keep acknowledged state',flush=True)
  observed=0
  for trial in range(3):
   path=p/('kill-'+str(trial));publish(path,data);source=p/'kill-commands.json';source.write_text(json.dumps([cmd('batch',operations=[cmd('insert',key='kill-a',document={'payload':'a'*1000000}),cmd('insert',key='kill-b',document={'payload':'b'*1000000})])]))
   process=subprocess.Popen([str(BINARY),str(path),str(source)],cwd=ROOT,env=ENV,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
   fd=os.open(path/'documents.axdb',os.O_RDONLY);started=time.monotonic();seen=False
   try:
    while process.poll() is None and time.monotonic()-started<30:
     if os.pread(fd,16,end+32+1048576) not in (b'',bytes(16)):process.kill();seen=True;observed+=1;break
     time.sleep(.0001)
   finally:os.close(fd)
   output,error=process.communicate(timeout=30);assert seen and process.returncode==-signal.SIGKILL,(trial,seen,process.returncode,output,error)
   values=execute(BINARY,path,read+[cmd('get',key='kill-a'),cmd('get',key='kill-b')]);assert values[:2]==wanted[:2] and values[3]==wanted[3]
   assert values[2]['value'][:len(watch)]==watch
   assert (values[4]['status'],values[5]['status']) in [(404,404),(0,0)]
   if values[4]['status']==0:
    assert values[4]['value']=={'payload':'a'*1000000} and values[5]['value']=={'payload':'b'*1000000}
    recovered_events=[event('kill-a',None,{'payload':'a'*1000000},'insert',4,0,False),event('kill-b',None,{'payload':'b'*1000000},'insert',4,1,True)]
    assert values[2]['value']==watch+recovered_events
   else:assert values[2]['value']==watch
  assert observed==3
  print('PASS three SIGKILL trials after observing actual appended frame bytes: acknowledged rows/history survive and batches remain atomic',flush=True)
 # The first event exceeds the buffer and the next event crosses another
 # chunk boundary. Check the exact frame checksum and an older reader.
 documents={'stream-a':{'payload':'x'*1100001},'stream-b':{'payload':'é'*600007}}
 stream=cmd('batch',operations=[cmd('insert',key=k,document=v) for k,v in documents.items()])
 checks=[cmd('get',key=k) for k in documents]
 for name,previous,offset in [('reserved',data+bytes(8*1048576-len(data)),end),
                              ('legacy',header()+data[128:end],40+end-128)]:
  path=p/('stream-'+name);publish(path,previous)
  assert execute(BINARY,path,[stream])==[{'status':0,'value':4}]
  raw=(path/'documents.axdb').read_bytes()
  length,seq=struct.unpack_from('<QQ',raw,offset+8)
  assert length>2*1048576 and seq==4
  body=raw[offset+32:offset+32+length]
  assert raw[offset:offset+length+48]==frame(b'AXDTB005',body,seq)
  assert body==put_body([('orders',k,'insert',v) for k,v in documents.items()])
  assert execute((args.legacy_binary or BINARY).resolve(),path,checks)==[
      {'status':0,'value':value} for value in documents.values()]
  assert execute(BINARY,path,[cmd('watch',after=3)])==[{'status':0,'value':[
      event(key,None,value,'insert',4,i,i==len(documents)-1) for i,(key,value) in enumerate(documents.items())]}]
  if platform.system()=='Linux':
   path=p/('stream-short-'+name);publish(path,previous)
   def stop_in_second_chunk():
    limit=offset+32+1048576+257
    signal.signal(signal.SIGXFSZ,signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE,(limit,limit))
   process,replies=run(path,[stream,cmd('insert',key='later',document={'v':4})],stop_in_second_chunk)
   assert process.returncode!=0 and len(replies)==2 and all(row['status']!=0 for row in replies)
   interrupted=(path/'documents.axdb').read_bytes()
   assert interrupted[offset+32:offset+32+1048576+257]==body[:1048576+257]
   if name=='reserved':
    assert interrupted[40:120]==previous[40:120] and interrupted[offset:offset+32]==bytes(32)
   assert execute(BINARY,path,read+checks)==wanted+[{'status':404,'value':None}]*len(checks)
   assert execute(BINARY,path,[cmd('insert',key='retry',document={'v':4})])==[{'status':0,'value':4}]
   path=p/('stream-sync-'+name);publish(path,previous)
   process,replies=run(path,[stream],fail_syscall(83 if arm else 75,5))
   assert process.returncode!=0 and len(replies)==1 and replies[0]['status']!=0
   assert execute(BINARY,path,read+checks)==wanted+[{'status':404,'value':None}]*len(checks)
 print('PASS multi-chunk checksums, previous binary replay, partial second-chunk recovery, and failed pre-publication sync in both journal versions',flush=True)
 # Crossing the reservation and then checkpointing still gives the old fully
 # checked snapshot, which the preserved executable can read.
 path=p/'growth';publish(path,data);big={'payload':'é'*200000};assert execute(BINARY,path,[cmd('insert',key='big',document=big)])[0]['status']==0
 grown=(path/'documents.axdb').read_bytes();assert len(grown)>len(data) and len(grown)%131072==0 and roots(grown)[-1][2]==4
 assert execute(BINARY,path,[cmd('get',key='big')])[0]['value']==big
 assert execute(BINARY,path,[{'op':'checkpoint'}])[0]['status']==0
 snapshot=(path/'documents.axdb').read_bytes()
 if struct.unpack_from('<Q',snapshot,8)[0]==2:
  # A reference checkpoint retains the journal bytes, appends AXDSH005 and
  # AXDSR005 frames that point at them, republishes the same revision with a longer
  # end and records the frame in the offset-120 hint. Explicit compaction
  # must still produce the legacy-readable complete snapshot below.
  before=roots(grown)[-1];after=roots(snapshot)[-1];hint=struct.unpack_from('<Q',snapshot,120)[0]
  assert snapshot[128:before[1]]==grown[128:before[1]] and snapshot[before[1]:before[1]+8]==b'AXDSH005' and hint>before[1] and snapshot[hint:hint+8]==b'AXDSR005'
  assert after[0]==before[0] and after[2]==before[2] and after[1]>before[1]
  assert execute(BINARY,path,[cmd('get',key='big')])[0]['value']==big
  # The checkpoint gave back the reserve past its zero sentinel to the next
  # 4 KiB; a commit larger than what is left grows the file by whole chunks.
  assert len(snapshot)%4096==0 and after[1]+32<=len(snapshot)<after[1]+32+4096 and snapshot[after[1]:]==bytes(len(snapshot)-after[1])
  post=p/'growth-post';publish(post,snapshot);later={'payload':'p'*5000}
  assert execute(BINARY,post,[cmd('insert',key='post',document=later)])[0]['status']==0
  regrown=(post/'documents.axdb').read_bytes();assert len(regrown)>len(snapshot) and len(regrown)%131072==0 and regrown[128:after[1]]==snapshot[128:after[1]] and roots(regrown)[-1][2]==5
  assert execute(BINARY,post,[cmd('get',key='big'),cmd('get',key='post')])==[{'status':0,'value':big},{'status':0,'value':later}]
  assert execute(BINARY,path,[{'op':'compact'}])[0]['status']==0
  snapshot=(path/'documents.axdb').read_bytes()
 assert snapshot[:16]==header()[:16] and snapshot[40:48]==b'AXDSB004'
 assert execute((args.legacy_binary or BINARY).resolve(),path,[cmd('get',key='big')])[0]['value']==big
 print('PASS reservation growth, complete Unicode documents and backward-readable atomic checkpoint',flush=True)
print('RESERVED JOURNAL VERIFICATION PASS',flush=True)
