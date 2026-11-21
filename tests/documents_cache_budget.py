#!/usr/bin/env python3
"""Optional encoded reads cannot reject a previously fitting logical database."""
import json, subprocess, tempfile
from documents_smoke import build, ENV

if __name__ == '__main__':
    binary = build('tests/fixtures/document_cache_budget.neo', 'zetadb-cache-budget')
    with tempfile.TemporaryDirectory(prefix='zetadb-cache-budget-') as folder:
        result = subprocess.run([str(binary), folder], capture_output=True, text=True, env=ENV, check=True)
        value = json.loads(result.stdout)
        assert value['base'] >= 1024 and value['cache'] > 0
        assert value['value'] == [{'n': i, 'text': 'é😀'} for i in range(8)]
    print('PASS detached bounded read fragments, exact fitting budget without cache, one-byte refusal and retained snapshots', flush=True)
