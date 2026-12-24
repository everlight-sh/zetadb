"""One database shared by the worker processes of a server (src/shared.neo):
concurrent writes, large documents, a crash of the owner, a kill of the whole
program, a restart while the old program is still ending, and neo db beside it."""
import concurrent.futures as cf, http.client, json, os, random, signal, subprocess, sys, tempfile, threading, time
from pathlib import Path
from documents_smoke import build

def port_free():
    import socket
    with socket.socket() as s: s.bind(('127.0.0.1', 0)); return s.getsockname()[1]
def children(pid):
    found = []
    for entry in Path('/proc').iterdir() if Path('/proc').is_dir() else []:
        if entry.name.isdigit():
            try:
                if int((entry/'stat').read_text().rsplit(')', 1)[1].split()[1]) == pid: found.append(int(entry.name))
            except OSError: pass
    return found
class Server:
    started = []
    def __init__(self, binary, folder, workers, port=None):
        self.port = port or port_free()
        self.process = subprocess.Popen([binary, str(self.port), str(workers)], env={**os.environ, 'DB_DIR': str(folder)}, stderr=subprocess.PIPE, start_new_session=True)
        Server.started.append(self.process.pid)
        for _ in range(500):
            try: self.call('/'); break
            except OSError:
                if self.process.poll() is not None: raise AssertionError(self.process.stderr.read())
                time.sleep(.01)
        else: raise AssertionError('the server did not start')
        self.tree = [self.process.pid] + [k for c in children(self.process.pid) for k in [c, *children(c)]]
    def call(self, path, body=None, connection=None):
        c = connection or http.client.HTTPConnection('127.0.0.1', self.port, timeout=20)
        c.request('POST' if body is not None else 'GET', path, json.dumps(body) if body is not None else None)
        value = json.loads(c.getresponse().read())
        if not connection: c.close()
        return value
    def owner(self):
        """The keeper's child: the process that has the database's lock."""
        for c in children(self.process.pid):
            for k in children(c): return k
    def stop(self, sig=signal.SIGTERM):
        self.process.send_signal(sig); self.process.wait(20)
        deadline = time.time()+5
        while any(Path(f'/proc/{p}').exists() for p in self.tree):
            assert time.time() < deadline, 'a process outlived the program'
            time.sleep(.005)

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
        got = s.call('/run', {'op': 'nonsense'}); assert got['status'] not in (0, 5, 111), got
        # neo db works beside the program; a second program waits, then says so.
        shown = subprocess.run([command, 'show', data, 'notes'], capture_output=True, text=True)
        assert shown.returncode == 0 and shown.stdout.count('\n') == 12*20+30, shown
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
            time.sleep(.25); owner = s.owner(); assert owner; os.kill(owner, signal.SIGKILL)
        time.sleep(.5); stopping.set(); [t.join() for t in threads]
        for n, i in confirmed.items():
            assert s.call(f'/get?id=w{n}')['value']['v'] >= i, (n, i)
        assert len(confirmed) == 8 and len(unsure) <= 8*8, unsure
        assert s.call('/run', {'op': 'verify'})['status'] == 0
        s.tree = [self for self in s.tree if Path(f'/proc/{self}').exists()] + [s.owner()]
        # A replacement starts at once and takes over when the old one ends.
        slow = threading.Thread(target=lambda: s.call('/slow')); slow.start(); time.sleep(.05)
        s.process.send_signal(signal.SIGTERM)
        begun = time.time(); s2 = Server(binary, data, 2); slow.join(); s.stop(); taken = time.time()-begun
        assert s2.call('/get?id=0-0')['value'] == {'v': 180}
        # Everything is killed at once, then one worker opens the database itself.
        s2.call('/set?id=last&v=7'); os.killpg(s2.process.pid, signal.SIGKILL); s2.process.wait()
        s3 = Server(binary, data, 0)
        got = s3.call('/get?id=last'); assert got == {'status': 0, 'value': {'v': 7}}, got
        busy = subprocess.run([command, 'verify', data], capture_output=True, text=True)
        assert busy.returncode == 1 and 'another program' in busy.stderr, busy
        s3.stop()
        # The program alone is killed: its workers and the owner end too.
        s4 = Server(binary, data, 3); s4.stop(signal.SIGKILL)
        assert subprocess.run([command, 'verify', data], capture_output=True).returncode == 0
        print(json.dumps({'ok': True, 'owner_crashes': 8, 'writes_cut_off': len(unsure), 'takeover_s': round(taken, 2)}))
if __name__ == '__main__':
    try: main()
    finally:
        for group in Server.started:
            try: os.killpg(group, signal.SIGKILL)
            except ProcessLookupError: pass

