# Run of 22 November 2026

Hetzner Cloud `cpx22`: 2 shared vCPUs (AMD EPYC Genoa), Ubuntu 24.04.5, Linux 6.8.0-147. zetaDB built
with Neo 0.2.15 (clang 18). SQLite through go-sqlite3 (WAL, synchronous=FULL), PostgreSQL 16.15
(synchronous commits), MongoDB 8.0.38 (one-node replica set, j:true); Go 1.25.14 for the shared driver.
This build writes inserts and replacements as put frames (`AXDTB005`) and trims the file at a
checkpoint; the run in `../2026-11-22/` from earlier the same day is the build before those changes.

Every engine and its server pinned to CPU 1; fresh database per trial; trial 0 is a warm-up; medians of
eleven rounds, memory from three separate untimed runs. `samples.json` has every trial, `memory.json` the
memory runs. The machine's vCPUs are shared, and separate runs of this harness on it differ by about 5%,
so compare engines within a run, not against the dedicated-CPU runs in the sibling directories.

Times in ms, memory in MiB, disk in MB; in brackets the other engine's figure divided by zetaDB's.

| 10,000 documents | zetaDB | SQLite | PostgreSQL | MongoDB |
| --- | ---: | ---: | ---: | ---: |
| Whole workflow | 41.7 ms | 97.9 (2.3x) | 213 (5.1x) | 480 (11.5x) |
| Ingest | 18.0 ms | 39.4 (2.2x) | 104 (5.8x) | 264 (14.7x) |
| Group over the source documents | 0.781 ms | 4.21 (5.4x) | 2.78 (3.6x) | 5.05 (6.5x) |
| Create the maintained collection | 1.89 ms | 4.65 (2.5x) | 4.48 (2.4x) | 9.89 (5.2x) |
| Replace 10% of the documents | 3.32 ms | 6.20 (1.87x) | 12.3 (3.7x) | 30.6 (9.2x) |
| Replay the change feed | 7.15 ms | 26.0 (3.6x) | 27.9 (3.9x) | 116 (16.3x) |
| Checkpoint | 0.521 ms | 4.21 (8.1x) | 32.0 (61.4x) | 28.1 (54.0x) |
| Reopen and read | 2.30 ms | 12.5 (5.4x) | 19.4 (8.4x) | 14.9 (6.5x) |
| Peak memory | 13.9 MiB | 21.4 (1.54x) | 106 (7.6x) | 518 (37.3x) |
| Disk | 1.53 MB | 1.51 (0.98x) | 3.82 (2.5x) | 0.602 (0.39x) |

| 1,000 documents | zetaDB | SQLite | PostgreSQL | MongoDB |
| --- | ---: | ---: | ---: | ---: |
| Whole workflow | 8.83 ms | 23.1 (2.6x) | 73.3 (8.3x) | 87.8 (9.9x) |
| Ingest | 2.07 ms | 4.47 (2.2x) | 11.4 (5.5x) | 30.3 (14.6x) |
| Group over the source documents | 0.158 ms | 0.504 (3.2x) | 0.764 (4.8x) | 1.29 (8.2x) |
| Create the maintained collection | 0.542 ms | 1.02 (1.88x) | 2.33 (4.3x) | 6.39 (11.8x) |
| Replace 10% of the documents | 0.589 ms | 1.07 (1.82x) | 2.12 (3.6x) | 5.53 (9.4x) |
| Replay the change feed | 0.864 ms | 2.66 (3.1x) | 2.96 (3.4x) | 12.0 (13.9x) |
| Checkpoint | 0.302 ms | 1.05 (3.5x) | 29.0 (96.2x) | 15.0 (49.6x) |
| Reopen and read | 1.75 ms | 7.07 (4.0x) | 11.7 (6.7x) | 10.00 (5.7x) |
| Peak memory | 4.75 MiB | 14.2 (3.0x) | 67.7 (14.2x) | 413 (86.9x) |
| Disk | 0.156 MB | 0.172 (1.11x) | 0.590 (3.8x) | 0.127 (0.82x) |
