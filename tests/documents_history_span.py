#!/usr/bin/env python3
"""Combined history versus independent changes, old history and exact journal bytes."""
from documents_dirty import main as check_models
from documents_smoke import build

if __name__ == '__main__':
    check_models(build('tests/fixtures/document_history_span.neo', 'zetadb-history-span-contracts'))
    print('PASS exact combined-history/journal equivalence, seven-revision expiry and retained input states', flush=True)
