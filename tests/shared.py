"""One database shared by the worker processes of a server (src/shared.neo):
concurrent writes, large documents, a crash of the owner, a kill of the whole
program, a restart while the old program is still ending, and neo db beside it."""
import concurrent.futures as cf, http.client, json, os, platform, random, signal, subprocess, sys, tempfile, threading, time
from pathlib import Path
from documents_smoke import build
from kvdb_smoke import fail_syscall

def port_free():
    import socket
    with socket.socket() as s: s.bind(('127.0.0.1', 0)); return s.getsockname()[1]
PROC = Path('/proc').is_dir()
def children(pid):
    """Its running children; one that has ended and is not yet collected is none."""
    found = []
    if not PROC:
        rows = [line.split() for line in subprocess.run(['ps', '-axo', 'pid=,ppid=,stat='], capture_output=True, text=True, check=True).stdout.splitlines()]
        return [int(child) for child, parent, state, *_ in rows if int(parent) == pid and state[0] != 'Z']
    # The kernel's own list. Looking through all processes takes long enough
    # beside busy threads to leave little time for the writes under test.
    try: listed = [int(child) for task in Path(f'/proc/{pid}/task').iterdir() for child in (task/'children').read_text().split()]
    except OSError: return []
    for child in listed:
        try:
            if Path(f'/proc/{child}/stat').read_text().rsplit(')', 1)[1].split()[0] != 'Z': found.append(child)
        except OSError: pass
    return found
def exists(pid):
    try: os.kill(pid, 0); return True
    except ProcessLookupError: return False
class Server:
    started = []
    def __init__(self, binary, folder, workers, port=None, preexec=None):
        self.port = port or port_free()
        self.process = subprocess.Popen([binary, str(self.port), str(workers)], env={**os.environ, 'DB_DIR': str(folder)}, stderr=subprocess.PIPE, start_new_session=True, preexec_fn=preexec)
        Server.started.append(self.process.pid)
        for _ in range(500):
            try: self.call('/'); break
            except OSError:
                if self.process.poll() is not None: raise AssertionError(self.process.stderr.read())
                time.sleep(.01)
        else: raise AssertionError('the server did not start')
        self.tree = [self.process.pid] + [k for c in children(self.process.pid) for k in [c, *children(c)]]
        # The keeper, its owner and the workers.
        assert workers == 0 or len(self.tree) > 3, self.tree
    def call(self, path, body=None, connection=None):
        c = connection or http.client.HTTPConnection('127.0.0.1', self.port, timeout=20)
        c.request('POST' if body is not None else 'GET', path, json.dumps(body) if body is not None else None)
        answer = c.getresponse(); body = answer.read()
        # The server could not save what the handler wrote, or cannot tell.
        value = {'status': 111} if answer.status == 500 else json.loads(body)
        if not connection: c.close()
        return value
    def owner(self):
        """The keeper's child: the process that has the database's lock. Where it
        was killed the keeper starts another one, at once."""
        deadline = time.time()+5
        while time.time() < deadline:
            for c in children(self.process.pid):
                for k in children(c): return k
            time.sleep(.002)
        raise AssertionError('no owner process after 5 seconds')
    def stop(self, sig=signal.SIGTERM):
        self.process.send_signal(sig); self.process.wait(20)
        deadline = time.time()+5
        while any(exists(p) for p in self.tree):
            assert time.time() < deadline, 'a process outlived the program'
            time.sleep(.005)

def fresh(s):
    """Workers keep what they read. After any write has returned, every worker
    must give the new data, whatever kind of write it was and whoever made it."""
    run = lambda **c: s.call('/run', c)
    # Connections stay with the worker that accepted them. On macOS one idle worker
    # may take all that come one by one, so they are opened together, until several
    # workers have some.
    held = {}
    def link(_):
        c = http.client.HTTPConnection('127.0.0.1', s.port, timeout=30); return s.call('/', connection=c)['worker'], c
    for _ in range(20):
        with cf.ThreadPoolExecutor(16) as pool:
            for worker, c in pool.map(link, range(16)): held.setdefault(worker, []).append(c)
        if len(held) > 1: break
    assert len(held) > 1, 'one worker took every connection'
    # In turn from each worker, so that the readers below are not all of one.
    links = [cs[i] for i in range(16) for cs in held.values() if i < len(cs)][:16]
    everywhere = lambda path, body=None: [s.call(path, body, c) for c in links]
    def rows(path, body=None):
        got = everywhere(path, body); values = [(g['status'], g['value']) for g in got]
        assert all(v == values[0] for v in values), (path, values)
        assert values[0][0] == 0, values[0]
        return {r['key']: r['document'] for r in values[0][1]}
    paths = lambda name: [(f'/list?in={name}&at=&n=100', None), (f'/back?in={name}&at=&n=100', None), (f'/find?in={name}&n=100', {'on': True}), (f'/find?in={name}&n=100', {})]
    def agree(name, model):
        for (path, body) in paths(name)+paths(name)[:1]:
            want = {k: d for k, d in model.items() if not body or d.get('on') is True}
            got = rows(path, body); assert got == want, (path, body, got, want)
            order = sorted(want, reverse=path.startswith('/back')); assert list(got) == order, (path, list(got))
        for key in ['a', 'b', 'c', 'none']:
            got = everywhere(f'/get?in={name}&id={key}')
            assert all((g['status'], g['value']) == ((0, model[key]) if key in model else (404, None)) for g in got), (name, key, got)
            if key in model: assert got[0]['v'] == model[key].get('v', 0) and got[0]['t'] == model[key].get('t', ''), got[0]
    agree('kept', {})
    model = {}; rng = random.Random(5)
    for step in range(60):
        key = rng.choice('abcdef'); kind = rng.choice(['put', 'put', 'delete', 'batch', 'update'])
        document = {'v': step, 't': rng.choice(['', 'é"\\\n', 'x'*300]), 'on': rng.random() < .5, 'in': [1, {'z': None}], 'f': 1.5}
        if kind == 'put':
            assert s.call('/run?new=1', {'collection': 'kept', 'key': key, 'document': document})['status'] == 0; model[key] = document
        elif kind == 'delete':
            got = run(op='delete', collection='kept', key=key); assert got['status'] in ((0,) if key in model else (0, 404)), (got, key in model); model.pop(key, None)
        elif kind == 'batch' and 'kept' in run(op='collections')['value']:
            assert run(op='batch', operations=[{'op': 'upsert', 'collection': 'kept', 'key': k, 'document': document} for k in 'ab'])['status'] == 0
            model['a'] = model['b'] = document
        elif kind == 'update' and key in model:
            got = run(op='replace', collection='kept', key=key, document=document); assert got['status'] == 0, got; model[key] = document
        agree('kept', model)
    # A computed collection changes when its source does.
    got = run(op='create_computed', collection='only', source='kept', pipeline=[{'$match': {'on': True}}]); assert got['status'] == 0, got
    for step in range(12):
        model['a'] = {'v': step, 'on': step % 2 == 0}
        assert s.call('/run?new=1', {'collection': 'kept', 'key': 'a', 'document': model['a']})['status'] == 0
        assert rows('/list?in=only&at=&n=100') == {k: d for k, d in model.items() if d.get('on')}, step
    # Dropped, and made again.
    assert run(op='drop_collection', collection='only')['status'] == 0; assert rows('/list?in=only&at=&n=100') == {}
    assert run(op='drop_collection', collection='kept')['status'] == 0; agree('kept', {})
    # Bad limits and filters are refused, and not remembered.
    for path, body in (('/list?in=notes&at=&n=0', None), ('/list?in=notes&at=&n=10001', None), ('/find?in=notes&n=5', {'v': {'$no': 1}})):
        assert {g['status'] for g in everywhere(path, body)} == {22}, path
    # Readers never see less than what was confirmed before they asked, while
    # owners are killed. A read that the server handles together with a save gets
    # that save's 500 when the owner dies before the disk has it: it could show
    # what was never saved. At most once for each reader and kill.
    confirmed, reads, refused, done = [0], [0], [], threading.Event()
    assert s.call('/set?id=clock&v=0')['status'] == 0
    def reader(link):
        while not done.is_set():
            before = confirmed[0]; got = s.call('/get?id=clock', connection=link)
            if got == {'status': 111}: refused.append(got); continue
            assert got['status'] == 0 and got['v'] >= before, (got, before); reads[0] += 1
    with cf.ThreadPoolExecutor(9) as pool:
        jobs = [pool.submit(reader, link) for link in links[:8]]
        begun = time.time(); i = 0; kills = 0
        while time.time()-begun < 4:
            i += 1; status = s.call(f'/set?id=clock&v={i}')['status']; assert status in (0, 111), status
            if status == 0: confirmed[0] = i
            if time.time()-begun > kills+1: kills += 1; os.kill(s.owner(), signal.SIGKILL)
            time.sleep(.002)
        done.set(); [j.result() for j in jobs]
    assert reads[0] > 500 and confirmed[0] > 100, (reads, confirmed)
    assert kills >= 3 and len(refused) <= 8*kills, (len(refused), kills)
    print(f'{confirmed[0]} saves and {reads[0]} reads beside {kills} kills, {len(refused)} reads refused', flush=True)
    s.tree = [p for p in s.tree if exists(p)]+[s.owner()]
    return reads[0]

def unsaved(binary, folder):
    """When the disk cannot save, no client is told that it did."""
    if platform.system() != 'Linux': return
    for workers in (0, 3):
        data = Path(folder)/f'unsaved{workers}'
        s = Server(binary, data, workers); assert s.call('/set?id=a&v=1')['status'] == 0; s.stop()
        s = Server(binary, data, workers, preexec=fail_syscall(83 if platform.machine() in ('arm64', 'aarch64') else 75, 5))
        def write(n):
            try: return s.call(f'/set?id=a&v={n}')['status']
            except (OSError, http.client.HTTPException): return 'no reply'
        with cf.ThreadPoolExecutor(12) as pool: told = list(pool.map(write, range(2, 40)))
        assert not {0, 'no reply'} & set(told), (workers, told)
        assert s.call('/get?id=none')['status'] in (0, 5, 16, 404, 111)
        s.stop(signal.SIGKILL)

def main():
    binary = build('tests/programs/shared_server.neo', 'zetadb-shared-server')
    command = build('src/command.neo', 'zetadb-command')
    with tempfile.TemporaryDirectory() as folder:
        data = Path(folder)/'db'
        s = Server(binary, data, 4)
        # Every client's confirmed writes are there, whichever worker took them.
        workers = set()
        def client(n):
            c = http.client.HTTPConnection('127.0.0.1', s.port, timeout=20)
            for i in range(200):
                assert s.call(f'/set?id={n}-{i%20}&v={i}', connection=c)['status'] == 0
                assert s.call(f'/get?id={n}-{i%20}', connection=c)['value'] == {'v': i}
            for _ in range(20): workers.add(s.call('/', connection=c)['worker'])
        with cf.ThreadPoolExecutor(12) as pool: list(pool.map(client, range(12)))
        assert len(workers) > 1, workers
        # Exactly one of several inserts of a key succeeds.
        with cf.ThreadPoolExecutor(12) as pool:
            for key in range(30):
                got = list(pool.map(lambda n: s.call('/run?new=1', {'collection': f'new{key}', 'key': str(n), 'document': {}})['status'], range(12)))
                assert got == [0]*12, got
                got = list(pool.map(lambda _: s.call('/run', {'op': 'insert', 'collection': 'notes', 'key': f'once{key}', 'document': {}})['status'], range(12)))
                assert sorted(got)[:2] == [0, 17], got
        # Documents much larger than a socket's buffers, both ways.
        assert s.call('/run', {'op': 'create_collection', 'collection': 'big'})['status'] == 0
        for size in (16300, 16370, 65500, 65530, 70000, 3000000):
            text = ''.join(random.choice('abcdefgh') for _ in range(1000))*(size//1000)+'x'*(size%1000)
            assert s.call('/run', {'op': 'upsert', 'collection': 'big', 'key': 'k', 'document': {'t': text}})['status'] == 0
            assert s.call('/run', {'op': 'get', 'collection': 'big', 'key': 'k'})['value'] == {'t': text}
        fresh(s)
        got = s.call('/run', {'op': 'nonsense'}); assert got['status'] not in (0, 5, 111), got
        # neo db works beside the program; a second program waits, then says so.
        shown = subprocess.run([command, 'show', data, 'notes'], capture_output=True, text=True)
        assert shown.returncode == 0 and shown.stdout.count('\n') == 12*20+30+1, shown
        assert subprocess.run([command, 'verify', data], capture_output=True).returncode == 0
        # The owner is killed while clients write: another starts, confirmed
        # writes stay, and a write that was cut off says that it may not.
        confirmed, unsure, stopping = {}, [], threading.Event()
        def writer(n):
            c = http.client.HTTPConnection('127.0.0.1', s.port, timeout=30); i = 0
            while not stopping.is_set():
                i += 1; status = s.call(f'/set?id=w{n}&v={i}', connection=c)['status']
                if status == 0: confirmed[n] = i
                else: assert status == 111, status; unsure.append(n)
        threads = [threading.Thread(target=writer, args=(n,)) for n in range(8)]
        for t in threads: t.start()
        for _ in range(8):
            time.sleep(.25); os.kill(s.owner(), signal.SIGKILL)
        time.sleep(.5); stopping.set(); [t.join() for t in threads]
        for n, i in confirmed.items():
            assert s.call(f'/get?id=w{n}')['value']['v'] >= i, (n, i)
        assert len(confirmed) == 8 and len(unsure) <= 8*8, unsure
        assert s.call('/run', {'op': 'verify'})['status'] == 0
        s.tree = [p for p in s.tree if exists(p)] + [s.owner()]
        # A replacement starts at once and takes over when the old one ends.
        slow = threading.Thread(target=lambda: s.call('/slow')); slow.start(); time.sleep(.05)
        s.process.send_signal(signal.SIGTERM)
        begun = time.time(); s2 = Server(binary, data, 2); slow.join(); s.stop(); taken = time.time()-begun
        assert s2.call('/get?id=0-0')['value'] == {'v': 180}
        # Everything is killed at once, then one worker opens the database itself.
        s2.call('/set?id=last&v=7'); os.killpg(s2.process.pid, signal.SIGKILL); s2.process.wait()
        s3 = Server(binary, data, 0)
        got = s3.call('/get?id=last'); assert got['status'] == 0 and got['value'] == {'v': 7}, got
        busy = subprocess.run([command, 'verify', data], capture_output=True, text=True)
        assert busy.returncode == 1 and 'another program' in busy.stderr, busy
        s3.stop()
        # The program alone is killed: its workers and the owner end too.
        unsaved(binary, folder)
        s4 = Server(binary, data, 3); s4.stop(signal.SIGKILL)
        assert subprocess.run([command, 'verify', data], capture_output=True).returncode == 0
        print(json.dumps({'ok': True, 'owner_crashes': 8, 'writes_cut_off': len(unsure), 'takeover_s': round(taken, 2)}))
if __name__ == '__main__':
    try: main()
    finally:
        for group in Server.started:
            try: os.killpg(group, signal.SIGKILL)
            except ProcessLookupError: pass

