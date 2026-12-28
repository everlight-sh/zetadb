#!/usr/bin/env python3
"""One document written in place against the general commit.

The same random commands run twice: as plain writes, which may change the state
in place, and with every write staged in a transaction, which never does. The
answers, exports, events and the database files must be the same, held
snapshots must keep their rows, and both must reopen and verify.

Usage: documents_put_one.py [SEED [BINARY [OTHER_BINARY]]]
With OTHER_BINARY, an older build, the plain commands also run there, and it
opens and verifies the files this build wrote."""
import json, pathlib, random, re, shutil, subprocess, sys, tempfile
ROOT = pathlib.Path(__file__).resolve().parent.parent
SEEDS = [int(sys.argv[1])] if len(sys.argv) > 1 else range(1, 9)
BINARY = pathlib.Path(sys.argv[2] if len(sys.argv) > 2 else ROOT / 'build/zetadb')
OTHER = pathlib.Path(sys.argv[3]) if len(sys.argv) > 3 else None
WRITES = ('insert', 'upsert', 'replace', 'delete')

def run(binary, folder, commands):
    source = folder.parent / (folder.name + '.json')
    source.write_text(json.dumps(commands))
    done = subprocess.run([str(binary), str(folder), str(source)], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, (done.stdout[-300:], done.stderr[-300:])
    # A paging cursor names the database's random identity.
    return [json.loads(re.sub(r'\\"origin\\":\\"[0-9a-f]{32}', '', line)) for line in done.stdout.splitlines()]

def value(rng):
    if rng.random() < .03: return {'big': 'x' * rng.choice([3000, 70000, 300000])}
    if rng.random() < .05: return {}
    return {'n': rng.randrange(50), 'text': rng.choice(['', 'é"\\', 'plain', '\n']), 'list': [1, None, {'a': 2.5}][:rng.randrange(4)]}

def session(rng, count, rows):
    names = ['alpha', 'beta', 'computed', 'small']
    out, checks = [], []
    for step in range(count):
        roll = rng.random()
        name = rng.choices(names, [6, 6, 2, 1])[0]
        key = f'{name[0]}{rng.randrange(rows)}' if rng.random() < .97 else rng.choice(['', 'k"\\é', 'z' * 4032, 'z' * 4033])
        if roll < .86:
            op = rng.choices(WRITES, [2, 8, 3, .3])[0]
            command = {'op': op, 'collection': name, 'key': key}
            if op != 'delete': command['document'] = rng.choice([1, 'x', []]) if rng.random() < .01 else value(rng)
            out.append(command)
        elif roll < .93: out.append({'op': 'get', 'collection': name, 'key': key})
        elif roll < .95: out.append({'op': 'count', 'collection': name})
        elif roll < .97: out.append({'op': 'watch', 'after': max(0, step - 40), 'limit': 30})
        elif roll < .98: out.append({'op': 'snapshot'})
        elif roll < .985: out.append(rng.choice([{'op': 'checkpoint'}, {'op': 'compact', 'reserve': True}, {'op': 'compact'}]))
        else: out.append({'op': 'verify'})
    return out

def held(commands):
    """Read each held snapshot at the end: it must show the rows of its time."""
    count = sum(c['op'] == 'snapshot' for c in commands)
    return commands + [{'op': 'find', 'collection': name, 'snapshot': i} for i in range(count) for name in ('alpha', 'beta')] + \
        [{'op': 'export'}, {'op': 'verify'}, {'op': 'stats'}]

def staged(commands):
    out, spans, transaction = [], [], 0
    for command in commands:
        if command['op'] in WRITES:
            out += [{'op': 'begin'}, {'op': 'stage', 'transaction': transaction, 'operation': command}, {'op': 'commit', 'transaction': transaction}]
            transaction += 1; spans.append(3)
        else: out.append(command); spans.append(1)
    return out, spans

def answers(replies, spans):
    out, at = [], 0
    for span in spans:
        if span == 3 and replies[at + 1]['status'] != 0: out.append({'status': replies[at + 1]['status']})
        else: out.append(replies[at + span - 1])
        at += span
    return out

def journal(folder):
    """The journal without bytes 16 to 40, the random identity of each new database."""
    data = (folder / 'documents.axdb').read_bytes()
    return data[:16] + data[40:]

for seed in SEEDS:
    rng = random.Random(seed)
    with tempfile.TemporaryDirectory(prefix='zetadb-put-one-') as directory:
        base = pathlib.Path(directory); folders = [base / 'direct', base / 'staged'] + ([base / 'other'] if OTHER else [])
        rows = rng.choice([80, 150, 400])
        start = [{'op': 'create_collection', 'collection': n} for n in ('alpha', 'beta', 'small')] + \
            [{'op': 'create_collection', 'collection': 'computed', 'fields': {'twice': {'$add': ['$n', '$n']}}}] + \
            [{'op': 'insert', 'collection': n, 'key': f'{n[0]}{i}', 'document': {'n': i}} for i in range(70) for n in ('alpha', 'beta', 'computed')]
        direct = 0
        for part in range(4):
            commands = held((start if part == 0 else []) + session(rng, 350, rows))
            plain = run(BINARY, folders[0], commands)
            general, spans = staged(commands)
            other = answers(run(BINARY, folders[1], general), spans)
            for at, (command, a, b) in enumerate(zip(commands, plain, other, strict=True)):
                if command['op'] == 'stats':
                    # A put leaves up to an eighth of the rows marked as deleted; a transaction drops them.
                    marked, plainly = a['value'].pop('residentEstimate'), b['value'].pop('residentEstimate')
                    assert plainly <= marked <= plainly * 1.25 + 4096, (seed, part, at, marked, plainly)
                same = a['status'] == b['status'] if command['op'] in WRITES and a['status'] else a == b
                assert same, (seed, part, at, str(command)[:200], str(a)[:300], str(b)[:300])
            assert plain[-2]['status'] == 0, plain[-2]
            if OTHER:
                # An older build ignores "reserve" and leaves the version 1 file.
                old = run(OTHER, folders[2], commands)
                different = [(at, commands[at], str(a)[:200], str(b)[:200]) for at, (a, b) in enumerate(zip(plain, old, strict=True)) if a != b]
                assert not different, (seed, part, 'other binary', different[:3])
                read = base / 'read'; shutil.copytree(folders[0], read)
                assert run(OTHER, read, [{'op': 'export'}, {'op': 'verify'}]) == plain[-3:-1], (seed, part, 'older reader'); shutil.rmtree(read)
            direct += sum(c['op'] in WRITES and r['status'] == 0 for c, r in zip(commands, plain))
            files = [journal(folder) for folder in folders[:2]]
            assert files[0] and all(f == files[0] for f in files[1:]), (seed, part, 'files differ', [len(f) for f in files])
        print(f'seed {seed}: {direct} writes, {len(files[0])} bytes, equal')
print('one document in place equals the general commit')
