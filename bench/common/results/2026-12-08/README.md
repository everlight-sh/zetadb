# Run of 8 December 2026

Hetzner Cloud, 2 shared vCPUs (AMD EPYC Genoa), Debian 13, Linux 6.12.107. zetaDB built with Neo 0.2.16 (clang 19.1.7). SQLite through go-sqlite3 1.14.24 (WAL, synchronous=FULL), built
with clang; Go 1.25.14 for the shared driver. PostgreSQL and MongoDB were not run; their latest figures
are in `../2026-11-22b/`.

This build checks the store's last page when it loads a checkpoint, returns find results as response
bytes without parsing them again, and serves a find with one equality on an indexed field from the
lookup map. On the write path it reads a batch's repeated operation envelope by comparing bytes,
grows the file by an eighth more than a commit needs, and updates maintained rows without copying
the record array.

Both engines pinned to CPU 1; fresh database per trial on ext4; trial 0 is a warm-up; medians of
eleven rounds, memory from three separate untimed runs. `summary.json`, `samples.json` and `memory.json`
are the workflow runner's output; `operations-summary.json` is the operation runner's summary (its raw
samples, 2.7 MB, are not kept here). The machine's vCPUs are shared, and separate runs differ by about
5%, so compare engines within a run.

Times in ms, memory in MiB, disk in MB; in brackets SQLite's figure divided by zetaDB's.

| 10,000 documents | zetaDB | SQLite |
| --- | ---: | ---: |
| Whole workflow | 40.6 ms | 96.5 (2.4x) |
| Ingest | 17.4 ms | 38.9 (2.2x) |
| Group over the source documents | 0.764 ms | 5.46 (7.1x) |
| Create the maintained collection | 1.95 ms | 5.96 (3.1x) |
| Read the maintained collection | 0.0162 ms | 0.0579 (3.6x) |
| Replace 10% of the documents | 2.15 ms | 5.85 (2.7x) |
| Replay the change feed | 7.30 ms | 25.1 (3.4x) |
| Checkpoint | 0.571 ms | 4.22 (7.4x) |
| Reopen and read | 2.44 ms | 11.5 (4.7x) |
| Peak memory | 12.8 MiB | 23.6 (1.85x) |
| Disk | 1.53 MB | 1.51 (0.98x) |

| 1,000 documents | zetaDB | SQLite |
| --- | ---: | ---: |
| Whole workflow | 8.65 ms | 20.1 (2.3x) |
| Ingest | 1.94 ms | 4.10 (2.1x) |
| Group over the source documents | 0.161 ms | 0.545 (3.4x) |
| Create the maintained collection | 0.592 ms | 1.11 (1.88x) |
| Read the maintained collection | 0.0096 ms | 0.0373 (3.9x) |
| Replace 10% of the documents | 0.584 ms | 1.09 (1.86x) |
| Replay the change feed | 0.874 ms | 2.03 (2.3x) |
| Checkpoint | 0.295 ms | 0.974 (3.3x) |
| Reopen and read | 1.73 ms | 6.12 (3.5x) |
| Peak memory | 4.77 MiB | 16.1 (3.4x) |
| Disk | 0.156 MB | 0.172 (1.11x) |

Operations, median total per phase:

| 10,000 documents | zetaDB | SQLite |
| --- | ---: | ---: |
| 1,000 key reads, hits | 0.391 ms | 6.01 (15.3x) |
| 1,000 key reads, misses | 0.0707 ms | 5.01 (71x) |
| Read every document | 2.64 ms | 8.48 (3.2x) |
| Eight filtered scans | 3.29 ms | 29.8 (9.0x) |
| 1,000 index lookups, hits | 2.37 ms | 7.69 (3.2x) |
| 1,000 index lookups, misses | 1.02 ms | 5.32 (5.2x) |
| Delete 10% of the documents | 1.50 ms | 6.36 (4.2x) |

| 1,000 documents | zetaDB | SQLite |
| --- | ---: | ---: |
| 1,000 key reads, hits | 0.358 ms | 5.78 (16.2x) |
| 1,000 key reads, misses | 0.0821 ms | 4.98 (61x) |
| Read every document | 0.261 ms | 0.722 (2.8x) |
| Eight filtered scans | 0.327 ms | 2.80 (8.5x) |
| 1,000 index lookups, hits | 1.86 ms | 7.81 (4.2x) |
| 1,000 index lookups, misses | 1.02 ms | 6.04 (5.9x) |
| Delete 10% of the documents | 0.391 ms | 1.48 (3.8x) |
