#!/usr/bin/env python3
"""The memory limit of a database (db_memory): at the limit only what makes the
database larger is refused, and quickly; many versions of a large document do
not fill it; and a database of more than 256 MiB is compacted, opened, backed
up and restored."""
import resource, subprocess, sys, tempfile
from concurrent import futures
from pathlib import Path
from documents_smoke import build, ENV
MIB = 1048576

def run(binary, *args, timeout=120):
    done = subprocess.run([str(binary), *map(str, args)], capture_output=True, text=True, env=ENV, timeout=timeout)
    assert done.returncode == 0, (args, done.returncode, done.stdout, done.stderr)
    return {name: int(value) for name, value in (line.split() for line in done.stdout.splitlines())}
def limit(binary, folder, shared):
    path = folder/('shared' if shared else 'own'); mode = ['shared'] if shared else []
    got = run(binary, 'limit', path, 8, *mode)
    if shared: assert got.pop('share') == 0
    assert 10000 < got['filled'] < 30000 and got['count'] == got['filled'], got
    assert got['full'] == got['larger'] == 27 and got['refused'] == 2000 and got['refused_ms'] < 1000, got
    assert not any(got[k] for k in ('get', 'smaller', 'same_size', 'deleted', 'again')) and got['list'] == 100, got
    assert got['end'] == got['filled']-1500+20, got
    # Opened with less than it takes: nothing can be added, the rest works.
    assert run(binary, 'open', path, 1) == {'put': 27, 'count': got['end'], 'delete': 0}
    assert run(binary, 'open', path) == {'put': 0, 'count': got['end'], 'delete': 0}
    assert run(binary, 'open', path, 0)['put'] == 22
def versions(binary, folder):
    got = run(binary, 'versions', folder/'versions', 32)
    assert got['versions_failed'] == 0 and got['version'] == 1499 and got['estimate'] < got['limit'] == 32*MIB, got
def parsed(binary, folder):
    info = folder/'meminfo'; info.write_text('MemTotal:       8000000 kB\nMemFree:   1 kB\n'); empty = folder/'none'; empty.write_text('')
    for source, group, wanted in ((info, 0, 8000000*1024//3), (info, 3*1024*MIB, 1024*MIB), (info, 2**62, 8000000*1024//3), (info, 200*MIB, 128*MIB), (empty, 0, 1024*MIB)):
        assert run(binary, 'parse', source, group) == {'memory': wanted}, (group, wanted)
def large(binary, folder):
    got = run(binary, 'large', folder/'large', 1500, 'own', folder/'copy')
    assert got == {'large': 290, 'compact': 0, 'saved': 0, 'closed': 0, 'reopened': 291, 'number': 289, 'backup': 0}, got
    assert (folder/'large'/'documents.axdb').stat().st_size > 268435456
    assert run(binary, 'open', folder/'copy', 1500) == {'put': 0, 'count': 292, 'delete': 0}
def beyond(binary, folder):
    # Documents that were written are read from the file and leave the memory.
    got = run(binary, 'large', folder/'beyond', 64, 'own', folder/'beyond-copy')
    assert got == {'large': 290, 'compact': 0, 'saved': 0, 'closed': 0, 'reopened': 291, 'number': 289, 'backup': 0}, got
    assert run(binary, 'open', folder/'beyond-copy', 64) == {'put': 0, 'count': 292, 'delete': 0}
if __name__ == '__main__':
    binary = build('tests/programs/memory_limit.neo', 'zetadb-memory-limit')
    with tempfile.TemporaryDirectory(prefix='zetadb-memory-') as name:
        folder = Path(name)
        with futures.ThreadPoolExecutor(3) as pool:
            for job in [pool.submit(limit, binary, folder, False), pool.submit(limit, binary, folder, True), pool.submit(versions, binary, folder), pool.submit(parsed, binary, folder)]: job.result()
        large(binary, folder); beyond(binary, folder)
        peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss/1024
    print(f'PASS refusal, deletes and opening at the limit, alone and shared; 1,500 versions of a large document; a database over 256 MiB, also with a limit of 64 (peak {peak:.0f} MB)', flush=True)
