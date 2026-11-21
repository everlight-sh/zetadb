#!/usr/bin/env python3
"""Verify persistent binary KV in an otherwise empty Linux root filesystem."""
import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile

from binary_audit import audit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', type=Path, required=True)
    args = parser.parse_args()
    assert platform.system() == 'Linux' and os.geteuid() == 0
    chroot = shutil.which('chroot')
    assert chroot
    audit(args.binary.resolve())
    with tempfile.TemporaryDirectory(prefix='zetadb-kv-empty-root-') as temp:
        root = Path(temp)
        shutil.copyfile(args.binary.resolve(), root/'zetadb-kv')
        (root/'zetadb-kv').chmod(0o755)
        def run(operations):
            (root/'commands.json').write_text(json.dumps(operations))
            result = subprocess.run([chroot, str(root), '/zetadb-kv', '/data', 'script', '/commands.json'],
                                    env={}, capture_output=True, text=True, check=True, timeout=15)
            return [json.loads(line) for line in result.stdout.splitlines()]
        assert run([{'op':'put','key':'6100ff','value':'00ff80'}]) == [{'status':0}]
        assert run([{'op':'get','key':'6100ff'}, {'op':'scan'}]) == [
            {'status':0,'found':True,'value':'00ff80'}, {'status':0,'rows':[['6100ff','00ff80']]}]
        assert run([{'op':'delete','key':'6100ff'},{'op':'count'}]) == [{'status':0},{'status':0,'count':0}]
        assert {p.name for p in root.iterdir()} == {'zetadb-kv','commands.json','data'}
        assert {p.name for p in (root/'data').iterdir()} == {'LOCK','store.axkv','index.axki'}
    print('PASS persistent binary KV from empty root: executable, input and database only; no /lib, /usr, /proc or runtime files')


if __name__ == '__main__':
    main()
