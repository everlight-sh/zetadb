#!/usr/bin/env python3
"""Documents read from a mapping of the file. Every 8 MiB of journal the ones
written since are swapped for the file's bytes, and compaction moves all of
them to a new file. Random writes of large documents cross that many times;
finds, an index, the change feed, held snapshots, verify and a backup must
equal a model, in the running database and after opening it again."""
import json, pathlib, random, subprocess, sys, tempfile
from concurrent import futures
ROOT = pathlib.Path(__file__).resolve().parents[1]
BINARY = ROOT/'build/zetadb'
SEEDS = [int(s) for s in sys.argv[1:]] or [1, 2, 3, 4]

def run(folder, commands):
    path = folder.parent/(folder.name + '.json'); path.write_text(json.dumps(commands))
    done = subprocess.run([BINARY, folder, path], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and not done.stderr, (done.returncode, done.stderr[:400])
    return [json.loads(line) for line in done.stdout.splitlines()]

def trial(seed):
    rng = random.Random(seed)
    with tempfile.TemporaryDirectory(prefix='zetadb-mapped-') as name:
        folder = pathlib.Path(name)/'db'; rows = {}; feed = []; fresh = 0; written = 0
        def document():
            size = rng.choice([10, 300, 20000, 60000]); return {'n': rng.randrange(40), 'text': chr(97+rng.randrange(26))*size}
        setup = [{'op': 'create_collection', 'collection': 'd'}]
        if seed % 2: setup.append({'op': 'create_index', 'collection': 'd', 'name': 'n', 'fields': {'n': 1}})
        assert all(r['status'] == 0 for r in run(folder, setup))
        for part in range(4):
            commands, wanted, held = [], [], {}; revision = run(folder, [{'op': 'stats'}])[0]['value']['revision']; feed = []; first = revision
            def expect(command, value): commands.append(command); wanted.append(value)
            for step in range(260):
                kind = rng.random()
                if kind < .55 or not rows:
                    key = rng.choice(sorted(rows)) if rows and rng.random() < .4 else f'k{fresh:05d}'; fresh += 1; value = document(); written += len(value['text'])
                    expect({'op': 'upsert', 'collection': 'd', 'key': key, 'document': value}, None); feed.append(('replace' if key in rows else 'insert', key)); rows[key] = value; revision += 1
                elif kind < .65:
                    key = rng.choice(sorted(rows)); expect({'op': 'delete', 'collection': 'd', 'key': key}, None); feed.append(('delete', key)); del rows[key]; revision += 1
                elif kind < .72:
                    batch = [(f'b{fresh:05d}x{i}', document()) for i in range(rng.randrange(2, 40))]; fresh += 1
                    expect({'op': 'batch', 'operations': [{'op': 'insert', 'collection': 'd', 'key': k, 'document': v} for k, v in batch]}, None)
                    for k, v in batch: rows[k] = v; feed.append(('insert', k)); written += len(v['text'])
                    revision += 1
                elif kind < .82:
                    key = rng.choice(sorted(rows)); expect({'op': 'get', 'collection': 'd', 'key': key}, ('document', rows[key]))
                elif kind < .9:
                    n = rng.randrange(40); expect({'op': 'find', 'collection': 'd', 'filter': {'n': n}, 'limit': 1000}, ('found', {k: v for k, v in rows.items() if v['n'] == n}))
                elif kind < .93 and len(held) < 3: held[len(held)] = dict(rows); expect({'op': 'snapshot'}, None)
                elif kind < .96 and held:
                    at = rng.choice(sorted(held)); key = rng.choice(sorted(held[at]) or ['none'])
                    if key in held[at]: expect({'op': 'get', 'collection': 'd', 'key': key, 'snapshot': at}, ('document', held[at][key]))
                elif kind < .97: expect({'op': 'compact', 'reserve': True} if rng.random() < .6 else {'op': rng.choice(['compact', 'checkpoint'])}, None)
                elif kind < .98: expect({'op': 'verify'}, None)
            for at in held: expect({'op': 'count', 'collection': 'd', 'snapshot': at}, ('value', len(held[at])))
            expect({'op': 'watch', 'collection': 'd', 'after': first, 'limit': 10000}, ('feed', list(feed)))
            for command, value, got in zip(commands, wanted, run(folder, commands), strict=True):
                where = (seed, part, str(command)[:150])
                assert got['status'] == 0, (where, str(got)[:200])
                if value is None: continue
                kind, value = value; got = got['value']
                if kind == 'document': got = got.get('document', got)
                elif kind == 'found': got = {r['key']: r['document'] for r in got['records']}
                elif kind == 'feed':
                    last = {}
                    for e in got: last[e['key']] = e
                    for k, e in last.items(): assert e['operation'] == 'delete' or e['after'] == rows[k], (where, k)
                    got = [(e['operation'], e['key']) for e in got]
                assert got == value, (where, str(got)[:300], str(value)[:300])
            back = folder.parent/f'copy{part}'
            for place, commands in ((folder, [{'op': 'verify'}, {'op': 'find', 'collection': 'd', 'filter': {}, 'limit': 10000}, {'op': 'backup', 'path': str(back)}]), (back, [{'op': 'verify'}, {'op': 'find', 'collection': 'd', 'filter': {}, 'limit': 10000}])):
                got = run(place, commands); assert [r['status'] for r in got] == [0]*len(commands), [r['status'] for r in got]
                assert {r['key']: r['document'] for r in got[1]['value']['records']} == rows, (seed, part, place.name)
        return f'seed {seed}: {fresh} writes, {written >> 20} MiB, {len(rows)} documents, equal'

if __name__ == '__main__':
    with futures.ThreadPoolExecutor(2) as pool:
        for line in pool.map(trial, SEEDS): print(line, flush=True)
    print('PASS documents from the mapped file equal a model through saves, deletes, snapshots, compaction and reopening')
