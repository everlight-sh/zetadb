# Run of 21 November 2026

Hetzner Cloud `cpx22`: 2 shared vCPUs (AMD EPYC Genoa), Ubuntu 24.04.5, Linux 6.8.0-147. zetaDB built
with Neo 0.2.14 (clang 18). SQLite through go-sqlite3 (WAL, synchronous=FULL), PostgreSQL 16.15
(synchronous commits), MongoDB 8.0.38 (one-node replica set, j:true); Go 1.25.14 for the shared driver.

Every engine and its server pinned to CPU 1; fresh database per trial; trial 0 is a warm-up; medians of
five rounds, memory from three separate untimed runs. `samples.json` has every trial, `memory.json` the
memory runs. The machine's vCPUs are shared, and separate runs of this harness on it differ by about 5%,
so compare engines within a run, not against the dedicated-CPU runs in the sibling directories.

Times in ms, memory in MiB, disk in MB; in brackets the other engine's figure divided by zetaDB's.

| 10,000 documents | zetaDB | SQLite | PostgreSQL | MongoDB |
| --- | ---: | ---: | ---: | ---: |
| Whole workflow | 44.5 ms | 101 (2.3x) | 203 (4.6x) | 492 (11.1x) |
| Ingest | 19.2 ms | 40.9 (2.1x) | 98.2 (5.1x) | 266 (13.9x) |
| Group over the source documents | 0.765 ms | 4.31 (5.6x) | 2.64 (3.5x) | 4.38 (5.7x) |
| Create the maintained collection | 1.79 ms | 4.63 (2.6x) | 4.44 (2.5x) | 8.85 (5.0x) |
| Replace 10% of the documents | 3.58 ms | 5.84 (1.63x) | 11.9 (3.3x) | 34.4 (9.6x) |
| Replay the change feed | 9.11 ms | 26.2 (2.9x) | 27.7 (3.0x) | 125 (13.8x) |
| Checkpoint | 0.474 ms | 4.19 (8.8x) | 32.8 (69.2x) | 30.7 (64.8x) |
| Reopen and read | 2.25 ms | 12.2 (5.4x) | 19.0 (8.4x) | 16.2 (7.2x) |
| Peak memory | 14.0 MiB | 21.5 (1.53x) | 105 (7.5x) | 343 (24.5x) |
| Disk | 2.36 MB | 1.51 (0.64x) | 3.82 (1.62x) | 0.586 (0.25x) |

| 1,000 documents | zetaDB | SQLite | PostgreSQL | MongoDB |
| --- | ---: | ---: | ---: | ---: |
| Whole workflow | 9.21 ms | 22.7 (2.5x) | 75.1 (8.2x) | 86.6 (9.4x) |
| Ingest | 2.17 ms | 4.70 (2.2x) | 11.6 (5.4x) | 30.7 (14.2x) |
| Group over the source documents | 0.169 ms | 0.487 (2.9x) | 0.836 (5.0x) | 1.26 (7.5x) |
| Create the maintained collection | 0.577 ms | 1.01 (1.75x) | 2.78 (4.8x) | 5.98 (10.4x) |
| Replace 10% of the documents | 0.618 ms | 1.09 (1.77x) | 2.18 (3.5x) | 4.65 (7.5x) |
| Replay the change feed | 0.999 ms | 2.57 (2.6x) | 2.85 (2.8x) | 12.4 (12.4x) |
| Checkpoint | 0.235 ms | 1.01 (4.3x) | 30.6 (130.3x) | 13.0 (55.6x) |
| Reopen and read | 1.86 ms | 6.93 (3.7x) | 11.4 (6.2x) | 9.87 (5.3x) |
| Peak memory | 4.75 MiB | 14.1 (3.0x) | 67.2 (14.1x) | 263 (55.4x) |
| Disk | 0.262 MB | 0.172 (0.66x) | 0.590 (2.2x) | 0.127 (0.48x) |
