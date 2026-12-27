#!/usr/bin/env python3
"""Commits that share one save: what a power loss may leave of them.

A group of commits writes its frames, then one root, then syncs. Until that sync
returns the disk may hold any of the sectors that were written, in any mix, a
sector as it was between two of the commits, and the new length of the file or
the old one. Whatever it holds, the database must
open, and show either the last saved state or the whole group. Each round goes on
with the file that the last one left, so that remains of a lost group, which are
still in the file, meet the next one."""
import json, pathlib, platform, random, struct, subprocess, sys, tempfile
from concurrent import futures
ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT/'tests'))
from documents_smoke import build, execute, cmd, ENV
from kvdb_smoke import fail_syscall
SECTOR = 512

def start(binary, path, commands, preexec=None):
    source = path.parent/'group-commands.json'; source.write_text(json.dumps(commands))
    done = subprocess.run([str(binary), str(path), str(source)], cwd=ROOT, env=ENV, capture_output=True, text=True, preexec_fn=preexec, timeout=60)
    return done.returncode, [json.loads(line) for line in done.stdout.splitlines()]
def group(rng, rows, fresh):
    """Some commits, and the rows after them."""
    after, commands = dict(rows), []
    for _ in range(rng.choice([1, 2, 3, 8, 20])):
        size = rng.choice([1, 1, 1, 1, 3]); operations = []
        for _ in range(size):
            fresh += 1; op = rng.choice(['insert', 'insert', 'replace', 'delete']); keys = list(after)
            if op == 'insert' or len(keys) < 3: op, key = 'insert', f'k{fresh}'
            else: key = rng.choice(keys)
            c = cmd(op, key=key)
            if op == 'delete': del after[key]
            else: after[key] = c['document'] = {'v': fresh, 't': rng.choice('xyz')*rng.choice([0, 5, 700, 700, 9000, 60000 if rng.random() < .2 else 3])}
            operations.append(c)
        commands.append(operations[0] if size == 1 else cmd('batch', operations=operations))
    return commands, after, fresh
def ends(old, new):
    """Where each frame of the group ends."""
    at, out = max(struct.unpack_from('<QQ', old, slot+8) for slot in (40, 80))[0], []
    while new[at:at+5] == b'AXDTB': at += struct.unpack_from('<Q', new, at+8)[0]+48; out.append(at)
    return out
def lost(rng, old, new):
    """The file after a power loss while new was on its way over old."""
    length = rng.choice([len(new), len(new), len(old), rng.randrange(len(old), len(new)+1)//4096*4096]); length = max(length, len(old))
    out = bytearray(old + bytes(length-len(old))); base = bytes(out)
    changed = [at for at in range(0, length, SECTOR) if base[at:at+SECTOR] != new[at:at+SECTOR]]
    kind = rng.randrange(5); share = rng.random()
    one = rng.choice(changed) if changed else 0
    between = {}
    for end in ends(old, new): between.setdefault(end//SECTOR*SECTOR, []).append(end)
    for at in changed:
        # Any mix; all but one; the root with a part of the frames; everything.
        if [rng.random() < share, at != one, at == 0 or rng.random() < share, True, at < one or at == 0][kind]:
            stop = rng.choice(between[at]) if at in between and rng.random() < .3 else at+SECTOR
            out[at:at+SECTOR] = new[at:stop]+bytes(at+SECTOR-stop)
    return bytes(out)
def trial(seed, plain, groups, path):
    rng = random.Random(seed); db = path/'db'; file = db/'documents.axdb'; rows, fresh, seen = {}, 0, [0, 0]
    assert start(groups, db, [cmd('create_collection'), {'op': 'settle'}]) == (0, [{'status': 0, 'value': 1}, {'status': 0, 'value': None}])
    for step in range(60):
        old = file.read_bytes(); commands, after, fresh = group(rng, rows, fresh)
        rooted = rng.random() < .8
        code, results = start(groups, db, commands + [{'op': 'settle'}]*rooted)
        assert code == 0 and all(r['status'] == 0 for r in results), (seed, step, results)
        new = file.read_bytes(); saved = rooted and rng.random() < .2
        file.write_bytes(new if saved else lost(rng, old, new))
        everything = [cmd('find', limit=1000), {'op': 'verify'}]
        found = execute(plain, db, everything)
        got = {r['key']: r['document'] for r in found[0]['value']['records']}
        assert found[1]['status'] == 0 and (got == after or got == rows and not saved), (seed, step, len(rows), len(after), len(got))
        assert rooted or got == rows, (seed, step, 'a group without its root')
        seen[got == after] += 1; rows = got
    return seen
def faults(plain, groups, path):
    """No commit of a group syncs by itself, and a failed save is told."""
    arm = platform.machine() in ('arm64', 'aarch64'); db = path/'faults'
    assert start(groups, db, [cmd('create_collection'), cmd('insert', key='base', document={'v': 1}), {'op': 'settle'}])[0] == 0
    code, rows = start(groups, db, [cmd('insert', key=k, document={'v': 2}) for k in 'ab'] + [{'op': 'settle'}, cmd('insert', key='c', document={'v': 3}), {'op': 'settle'}], fail_syscall(83 if arm else 75, 5))
    assert code == 5 and [r['status'] for r in rows[:2]] == [0, 0] and all(r['status'] for r in rows[2:]), rows
    left = execute(plain, db, [cmd('get', key='base'), cmd('get', key='c'), {'op': 'verify'}])
    assert left[0]['value'] == {'v': 1} and left[1]['status'] == 404 and left[2]['status'] == 0, left
def main():
    plain, groups = build('src/document_main.neo', 'zetadb-group-plain'), build('tests/programs/group_commits.neo', 'zetadb-group-commits')
    def one(seed):
        with tempfile.TemporaryDirectory(prefix='zetadb-groups-') as folder: return seed, *trial(seed, plain, groups, pathlib.Path(folder))
    with futures.ThreadPoolExecutor(3) as pool:
        for seed, old, new in pool.map(one, [int(a) for a in sys.argv[1:]] or range(1, 13)):
            print(f'PASS seed {seed}: 60 power losses in a group of commits, {old} left the last saved state and {new} the whole group', flush=True)
    if platform.system() == 'Linux':
        with tempfile.TemporaryDirectory(prefix='zetadb-groups-') as folder: faults(plain, groups, pathlib.Path(folder))
        print('PASS a group syncs once, and a failed sync fails the group and all after it', flush=True)
if __name__ == '__main__': main()
