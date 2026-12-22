#!/usr/bin/env python3
"""Small commits against a model: index entries, lookups and row order are brought
up to date from the changed rows alone, and must equal what a full build gives.

Runs random commits on collections with every kind of index and a maintained
group, and checks finds, counts, order and `verify` against Python after each
batch of commits, live and after a reopen, with and without checkpoints."""
import json, pathlib, random, subprocess, sys, tempfile
ROOT = pathlib.Path(__file__).resolve().parent.parent
BINARY = pathlib.Path(sys.argv[2] if len(sys.argv) > 2 else ROOT / 'build/zetadb')
SEEDS = [int(sys.argv[1])] if len(sys.argv) > 1 else [1, 2, 3, 4]

def run(path, commands):
    source = path / 'commands.json'
    source.write_text(json.dumps(commands))
    done = subprocess.run([str(BINARY), str(path / 'db'), str(source)], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, (done.stdout[-300:], done.stderr[-300:])
    return [json.loads(line) for line in done.stdout.splitlines()]

def identity(value):
    return ('b', value) if isinstance(value, bool) else ('n',) if value is None else ('s', value) if isinstance(value, str) else ('i', float(value))
def entries(document, fields, sparse):
    """The index tuples of one document."""
    if sparse and any(f not in document for f in fields): return []
    if len(fields) == 1 and isinstance(document.get(fields[0]), list):
        out = []
        for value in document[fields[0]]:
            if identity(value) not in out: out.append(identity(value))
        return [(v,) for v in out]
    return [tuple(identity(document.get(f)) for f in fields)]

INDEXES = {'a': {'by_kind': (['kind'], {}), 'by_tag': (['tags'], {'sparse': True}), 'by_pair': (['team', 'number'], {'unique': True})},
           'b': {'by_code': (['code'], {'unique': True, 'nullsDistinct': True})}, 'plain': {}}

def unique_ok(rows, name):
    for fields, options in INDEXES[name].values():
        if not options.get('unique'): continue
        seen = {}
        for key, document in rows.items():
            for entry in entries(document, fields, options.get('sparse')):
                if options.get('nullsDistinct') and ('n',) in entry: continue
                if seen.setdefault(entry, key) != key: return False
    return True

def document(rng, name):
    if name == 'plain': return {'kind': rng.randrange(5), 'v': rng.randrange(1000)}
    if name == 'b': return {'code': rng.choice([None, 1, 1.0, '1', 'é"\\'] + list(range(60)))} if rng.random() < .8 else {}
    made = {'kind': rng.choice([0, 1, 1.0, True, None, 'x', 'a"b', 2.5]), 'team': rng.randrange(3), 'number': rng.randrange(400)}
    if rng.random() < .6: made['tags'] = [rng.choice('abcd') for _ in range(rng.randrange(4))]
    if rng.random() < .2: del made['kind']
    return made

def write(rng, rows, name, fresh):
    keys = list(rows[name])
    op = rng.choice(['insert', 'insert', 'upsert', 'replace', 'delete'])
    if op == 'insert' or not keys: key, op = f'k{fresh}"' if fresh % 7 == 0 else f'k{fresh}', 'insert'
    else: key = rng.choice(keys)
    command = {'op': op, 'collection': name, 'key': key}
    if op != 'delete': command['document'] = document(rng, name)
    return command

def applied(rows, commands):
    """The collections after one commit, or None when a rule refuses it."""
    after = {name: dict(kept) for name, kept in rows.items()}
    for c in commands:
        if c['op'] == 'delete': after[c['collection']].pop(c['key'], None)
        else: after[c['collection']][c['key']] = c['document']
    if not all(unique_ok(after[name], name) for name in after): return None
    # A row deleted and written again in one commit keeps its place.
    return {name: {**{k: after[name][k] for k in rows[name] if k in after[name]}, **{k: v for k, v in after[name].items() if k not in rows[name]}} for name in after}

def checks(rng, rows):
    wanted = []
    for name in rows:
        wanted.append(({'op': 'aggregate', 'collection': name, 'pipeline': [{'$match': {}}]}, list(rows[name].values())))
        wanted.append(({'op': 'find', 'collection': name}, [{'key': k, 'document': d} for k, d in rows[name].items()]))
        wanted.append(({'op': 'count', 'collection': name}, len(rows[name])))
    for kind in (1, 'x', 'a"b', 2.5, True):
        wanted.append(({'op': 'find', 'collection': 'a', 'filter': {'kind': kind}}, [{'key': k, 'document': d} for k, d in rows['a'].items() if 'kind' in d and identity(d['kind']) == identity(kind)]))
    number = rng.randrange(400)
    for team in range(3):
        wanted.append(({'op': 'find', 'collection': 'a', 'filter': {'team': team, 'number': number}}, [{'key': k, 'document': d} for k, d in rows['a'].items() if (d['team'], d['number']) == (team, number)]))
    for code in (1, '1', 'é"\\', rng.randrange(60)):
        wanted.append(({'op': 'find', 'collection': 'b', 'filter': {'code': code}}, [{'key': k, 'document': d} for k, d in rows['b'].items() if 'code' in d and identity(d['code']) == identity(code)]))
    groups = {}
    for d in rows['plain'].values():
        entry = groups.setdefault(d['kind'], {'_id': d['kind'], 'n': 0, 'sum': 0}); entry['n'] += 1; entry['sum'] += d['v']
    wanted.append(({'op': 'find', 'collection': 'totals'}, groups))
    wanted.append(({'op': 'verify'}, None))
    return [({**c, 'limit': 1000} if c['op'] == 'find' else c, v) for c, v in wanted]

def found(command, value):
    """A find answers by key; an aggregate shows the order the rows are stored in."""
    return sorted(value, key=lambda row: row['key'].encode()) if command['op'] == 'find' and isinstance(value, list) else value

def check(wanted, results, where):
    for (command, value), result in zip(wanted, results, strict=True):
        got = result['value']
        got = got['records'] if isinstance(got, dict) and 'records' in got else got
        if command.get('collection') == 'totals': got = {d['document']['_id']: d['document'] for d in got}
        assert result['status'] == 0 and got == found(command, value), (where, command, got, value)

def trial(seed, path):
    rng = random.Random(seed)
    rows, fresh, revision = {name: {} for name in INDEXES}, 0, 0
    setup = [{'op': 'create_collection', 'collection': name} for name in INDEXES]
    for name, indexes in INDEXES.items():
        for index, (fields, options) in indexes.items():
            setup.append({'op': 'create_index', 'collection': name, 'name': index, 'fields': {f: 1 for f in fields}, **options})
    setup.append({'op': 'create_computed', 'collection': 'totals', 'source': 'plain', 'pipeline': [{'$group': {'_id': '$kind', 'n': {'$count': {}}, 'sum': {'$sum': '$v'}}}]})
    for c in range(rng.choice([0, 1, 300])):
        d = {'kind': c % 4, 'team': c % 3, 'number': c + 1000, 'tags': ['a', 'c']}; rows['a'][f's{c}'] = d
        setup.append({'op': 'insert', 'collection': 'a', 'key': f's{c}', 'document': d})
    batch = [c for c in setup if c['op'] == 'insert']
    setup = [c for c in setup if c['op'] != 'insert'] + ([{'op': 'batch', 'operations': batch}] if batch else [])
    assert all(row['status'] == 0 for row in run(path, setup))
    refused = 0
    for step in range(14):
        commands, wanted, transactions = [], [], 0
        for _ in range(12):
            size = rng.choice([1, 1, 1, 2, 5, 40])
            operations, shadow = [], {name: dict(kept) for name, kept in rows.items()}
            for _ in range(size):
                fresh += 1
                c = write(rng, shadow, rng.choice(['a', 'a', 'b', 'plain']), fresh)
                if c['op'] == 'delete': shadow[c['collection']].pop(c['key'])
                else: shadow[c['collection']][c['key']] = c['document']
                operations.append(c)
            after = applied(rows, operations)
            if size < 40 and rng.random() < .3:
                # The same writes staged one by one in a transaction.
                staged = [{'op': 'begin'}] + [{'op': 'stage', 'transaction': transactions, 'operation': c} for c in operations]
                commands += staged; wanted += [(c, True) for c in staged]
                commands.append({'op': 'commit', 'transaction': transactions}); transactions += 1
            else: commands.append(operations[0] if size == 1 else {'op': 'batch', 'operations': operations})
            wanted.append((commands[-1], after is not None)); refused += after is None
            if after is not None: rows = after
            if rng.random() < .3:
                probe = checks(rng, rows); commands += [c for c, _ in probe]; wanted += [(c, ('value', v)) for c, v in probe]
        if rng.random() < .3: commands.append({'op': rng.choice(['checkpoint', 'compact'])}); wanted.append((commands[-1], True))
        results = run(path, commands)
        for (command, value), result in zip(wanted, results, strict=True):
            if isinstance(value, bool): assert result['status'] == (0 if value else 17), (seed, step, command, result)
            else: check([(command, value[1])], [result], (seed, step, 'live'))
        probe = checks(rng, rows)
        check(probe, run(path, [c for c, _ in probe]), (seed, step, 'reopened'))
    return refused

if __name__ == '__main__':
    for seed in SEEDS:
        with tempfile.TemporaryDirectory(prefix='zetadb-small-commits-') as directory:
            print(f'PASS seed {seed}: 168 commits, {trial(seed, pathlib.Path(directory))} refused by a unique index; finds, order, groups and verify equal the model, live and reopened', flush=True)
