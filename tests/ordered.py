"""Lists in key order (src/ordered.neo) against a model: random single writes,
batches, deletes, dropped collections, a maintained collection, paging in both
directions and restarts, with one process and through an owner."""
import http.client, os, random, signal, sys, tempfile
from pathlib import Path
from documents_smoke import build
from shared import Server

def check(server, model, name, rng):
    keys = sorted(model.get(name, {}), key=lambda k: k.encode())
    limit = rng.choice([1, 2, 7, 100, 700, 10000]); back = rng.random() < .5
    after = rng.choice(['', '', *(rng.sample(keys, 1) if keys else []), f'{rng.randrange(3000)}', 'zz', '!'])
    c = {'op': 'list', 'collection': name, 'limit': limit, **({'after': after} if after or rng.random() < .5 else {}), **({'back': True} if back else {})}
    got = server.call('/run', c, connection=server.kept)
    if name not in model: assert got['status'] == 404, got; return
    ordered = keys[::-1] if back else keys
    if after: ordered = [k for k in ordered if (k.encode() < after.encode() if back else k.encode() > after.encode())]
    want = [{'key': k, 'document': model[name][k]} for k in ordered[:limit]]
    assert got == {'status': 0, 'value': want}, (c, len(want), str(got)[:300])

def run(server, model, rng, steps):
    server.kept = http.client.HTTPConnection('127.0.0.1', server.port, timeout=20)
    def do(command, want=0):
        got = server.call('/run', command, connection=server.kept); assert got['status'] == want, (str(command)[:200], got)
    def write(name):
        key = str(rng.randrange(3000)) if rng.random() < .9 else rng.choice(['é', 'a"b', '日本', 'A', 'a', ' '])
        if key in model[name] and rng.random() < .4: model[name].pop(key); return {'op': 'delete', 'collection': name, 'key': key}
        d = {'n': rng.randrange(1000), 't': ''.join(rng.choices('abcdefgh"\\\n\x01\x1f \x7fé日', [9]*8+[1]*9, k=rng.randrange(40)))}; model[name][key] = d; return {'op': 'upsert', 'collection': name, 'key': key, 'document': d}
    for step in range(steps):
        what = rng.random(); name = rng.choice(['one', 'two'])
        if name not in model: do({'op': 'create_collection', 'collection': name}); model[name] = {}
        if what < .55: do(write(name))
        elif what < .62: do({'op': 'batch', 'operations': [write(rng.choice([n for n in ('one', 'two') if n in model])) for _ in range(rng.randrange(1, 200))]})
        elif what < .64 and model[name]:
            key = rng.choice(list(model[name])); model[name][key] = {**model[name][key], 'n': 5}; do({'op': 'update', 'collection': name, 'key': key, 'set': {'n': 5}})
        elif what < .65: do({'op': 'insert', 'collection': name, 'key': next(iter(model[name]), 'x'), 'document': {}}, 17) if model[name] else None
        elif what < .653: do({'op': 'drop_collection', 'collection': name}); del model[name]
        else: check(server, model, name, rng)

def main():
    binary = build('tests/programs/shared_server.neo', 'zetadb-shared-server')
    seed = int(sys.argv[1]) if len(sys.argv) > 1 else 7
    for workers in (0, 2):
        rng = random.Random(seed+workers); model = {}
        with tempfile.TemporaryDirectory() as folder:
            for _ in range(3):
                server = Server(binary, Path(folder)/'db', workers); run(server, model, rng, 1500); server.stop()
            # A maintained collection follows writes to its source.
            server = Server(binary, Path(folder)/'more', workers); call = lambda c: server.call('/run', c)
            call({'op': 'create_collection', 'collection': 's'})
            made = call({'op': 'create_computed', 'collection': 'big', 'source': 's', 'pipeline': [{'$match': {'n': {'$gt': 5}}}]}); assert made['status'] == 0, made
            for i in range(60):
                n = rng.randrange(10); call({'op': 'upsert', 'collection': 's', 'key': f'k{i%25}', 'document': {'n': n}})
                source = {r['key']: r['document'] for r in call({'op': 'list', 'collection': 's'})['value']}
                assert [r['key'] for r in call({'op': 'list', 'collection': 'big'})['value']] == sorted(k for k, d in source.items() if d['n'] > 5)
            assert call({'op': 'list', 'collection': 's', 'limit': 0})['status'] == 22
            server.stop()
    print('{"ok": true}')
if __name__ == '__main__':
    try: main()
    finally:
        for group in Server.started:
            try: os.killpg(group, signal.SIGKILL)
            except ProcessLookupError: pass
