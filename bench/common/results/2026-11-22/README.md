# Run of 22 November 2026

Hetzner Cloud `cpx22`: 2 shared vCPUs (AMD EPYC Genoa), Ubuntu 24.04.5, Linux 6.8.0-147. zetaDB built
with Neo 0.2.15 (clang 18). SQLite through go-sqlite3 (WAL, synchronous=FULL), PostgreSQL 16.15
(synchronous commits), MongoDB 8.0.38 (one-node replica set, j:true); Go 1.25.14 for the shared driver.
Same machine and harness as `../2026-11-21/`; zetaDB is built with Neo 0.2.15 instead of 0.2.14. Built from
the same sources and run in the same interleaved rounds, the 0.2.15 binary is about 5% faster than the
0.2.14 one (44.2 against 46.4 ms for the whole workflow at 10,000 documents). Two separate runs of the
harness differ by as much, so do not read that gain from this table and the previous one.

Every engine and its server pinned to CPU 1; fresh database per trial; trial 0 is a warm-up; medians of
five rounds, memory from three separate untimed runs. `samples.json` has every trial, `memory.json` the
memory runs. The machine's vCPUs are shared, and separate runs of this harness on it differ by about 5%,
so compare engines within a run, not against the dedicated-CPU runs in the sibling directories.

Times in ms, memory in MiB, disk in MB; in brackets the other engine's figure divided by zetaDB's.

| 10,000 documents | zetaDB | SQLite | PostgreSQL | MongoDB |
| --- | ---: | ---: | ---: | ---: |
| Whole workflow | 45.6 ms | 105 (2.3x) | 211 (4.6x) | 483 (10.6x) |
| Ingest | 18.5 ms | 41.1 (2.2x) | 107 (5.8x) | 272 (14.7x) |
| Group over the source documents | 0.803 ms | 4.51 (5.6x) | 2.72 (3.4x) | 5.09 (6.3x) |
| Create the maintained collection | 1.96 ms | 4.76 (2.4x) | 4.49 (2.3x) | 11.2 (5.7x) |
| Replace 10% of the documents | 3.52 ms | 6.06 (1.72x) | 12.5 (3.6x) | 30.3 (8.6x) |
| Replay the change feed | 8.34 ms | 27.6 (3.3x) | 27.2 (3.3x) | 113 (13.5x) |
| Checkpoint | 0.576 ms | 4.16 (7.2x) | 34.8 (60.4x) | 27.0 (46.8x) |
| Reopen and read | 2.23 ms | 12.8 (5.7x) | 20.0 (9.0x) | 16.6 (7.4x) |
| Peak memory | 14.1 MiB | 21.9 (1.55x) | 106 (7.5x) | 338 (23.9x) |
| Disk | 2.36 MB | 1.51 (0.64x) | 3.82 (1.62x) | 0.602 (0.26x) |

| 1,000 documents | zetaDB | SQLite | PostgreSQL | MongoDB |
| --- | ---: | ---: | ---: | ---: |
| Whole workflow | 8.63 ms | 23.2 (2.7x) | 75.4 (8.7x) | 85.9 (10.0x) |
| Ingest | 2.10 ms | 4.60 (2.2x) | 11.8 (5.6x) | 30.6 (14.6x) |
| Group over the source documents | 0.164 ms | 0.496 (3.0x) | 0.870 (5.3x) | 1.32 (8.0x) |
| Create the maintained collection | 0.587 ms | 1.02 (1.73x) | 2.47 (4.2x) | 5.92 (10.1x) |
| Replace 10% of the documents | 0.629 ms | 1.04 (1.65x) | 2.22 (3.5x) | 5.34 (8.5x) |
| Replay the change feed | 0.871 ms | 2.79 (3.2x) | 3.05 (3.5x) | 11.7 (13.4x) |
| Checkpoint | 0.253 ms | 1.07 (4.2x) | 30.1 (119.3x) | 14.0 (55.4x) |
| Reopen and read | 1.89 ms | 7.16 (3.8x) | 13.6 (7.2x) | 9.78 (5.2x) |
| Peak memory | 4.88 MiB | 14.1 (2.9x) | 67.3 (13.8x) | 278 (57.1x) |
| Disk | 0.262 MB | 0.172 (0.66x) | 0.590 (2.2x) | 0.127 (0.48x) |
