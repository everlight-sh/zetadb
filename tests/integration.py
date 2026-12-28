#!/usr/bin/env python3
"""Run the database's own correctness, recovery and aggregation suites.
--keep-going runs the rest after a failure and lists the failures at the end."""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    failed = []
    for script in ('documents_history_span.py', 'documents_cache_budget.py', 'memory_limit.py', 'documents_materialized_groups.py', 'documents_reserved_journal.py', 'documents_primary_positions.py', 'documents_scalar_pack.py', 'documents_direct_groups.py', 'documents_small_sort.py', 'documents_decode_shapes.py', 'documents_compact_intern.py', 'documents_dirty.py', 'documents_integer_deltas.py', 'documents_bulk_commands.py', 'documents_json_shapes.py', 'documents_watch_encoding.py', 'documents_packed.py', 'documents_binary.py', 'documents_compact.py', 'documents_offsets.py', 'documents_reference.py', 'computed_plans.py', 'documents_delta.py', 'documents_smoke.py', 'documents_regressions.py', 'documents_group_commits.py','documents_small_commits.py', 'documents_put_one.py', 'documents_mapped.py', 'documents_faults.py', 'page_checksum_smoke.py', 'kvdb_smoke.py', 'aggregation_smoke.py', 'shared.py', 'ordered.py'):
        print('\nRUN ' + script, flush=True)
        if subprocess.run([sys.executable, str(ROOT/'tests'/script)], cwd=ROOT).returncode:
            failed.append(script)
            if '--keep-going' not in sys.argv: break
    if failed: sys.exit('FAILED ' + ' '.join(failed))


if __name__ == '__main__':
    main()
