# Run of 8 December 2026

Hetzner Cloud, 2 shared vCPUs (AMD EPYC Genoa), Debian 13, Linux 6.12.107. zetaDB built with Neo 0.2.16 (clang 19.1.7). SQLite through go-sqlite3 1.14.24 (WAL, synchronous=FULL), built
with clang; Go 1.25.14 for the shared driver. PostgreSQL and MongoDB were not run; their latest figures
are in `../2026-11-22b/`.

This build checks the store's last page when it loads a checkpoint, returns find results as response
bytes without parsing them again, and serves a find with one equality on an indexed field from the
lookup map. On the write path it reads a batch's repeated operation envelope by comparing bytes,
grows the file by an eighth more than a commit needs, and updates maintained rows without copying
the record array. The change history is kept in chunks of 64 events instead of 512, so a small
commit rebuilds at most 63 earlier events (this costs 0.4 MiB of peak memory at 10,000 documents),
and a maintained collection is first computed from the documents where they are.

Both engines pinned to CPU 1; fresh database per trial on ext4; trial 0 is a warm-up; medians of
eleven rounds, memory from three separate untimed runs. `summary.json`, `samples.json` and `memory.json`
are the workflow runner's output; `operations-summary.json` is the operation runner's summary (its raw
samples, 2.7 MB, are not kept here). The machine's vCPUs are shared, and separate runs differ by about
5%, so compare engines within a run.

Times in ms, memory in MiB, disk in MB; in brackets SQLite's figure divided by zetaDB's.

| 10,000 documents | zetaDB | SQLite |
| --- | ---: | ---: |
| Whole workflow | 42.8 ms | 97.6 (2.3x) |
| Ingest | 17.8 ms | 39.0 (2.2x) |
| Group over the source documents | 0.787 ms | 4.74 (6.0x) |
| Create the maintained collection | 1.85 ms | 5.35 (2.9x) |
| Read the maintained collection | 0.0216 ms | 0.0650 (3.0x) |
| Replace 10% of the documents | 2.25 ms | 5.87 (2.6x) |
| Replay the change feed | 7.59 ms | 25.7 (3.4x) |
| Checkpoint | 0.600 ms | 4.05 (6.8x) |
| Reopen and read | 2.27 ms | 11.7 (5.1x) |
| Peak memory | 13.3 MiB | 23.7 (1.78x) |
| Disk | 1.53 MB | 1.51 (0.98x) |

| 1,000 documents | zetaDB | SQLite |
| --- | ---: | ---: |
| Whole workflow | 8.76 ms | 20.3 (2.3x) |
| Ingest | 1.99 ms | 4.26 (2.1x) |
| Group over the source documents | 0.155 ms | 0.543 (3.5x) |
| Create the maintained collection | 0.482 ms | 1.01 (2.1x) |
| Read the maintained collection | 0.0114 ms | 0.0336 (2.9x) |
| Replace 10% of the documents | 0.472 ms | 1.05 (2.2x) |
| Replay the change feed | 0.928 ms | 1.98 (2.1x) |
| Checkpoint | 0.329 ms | 1.000 (3.0x) |
| Reopen and read | 1.87 ms | 6.14 (3.3x) |
| Peak memory | 4.66 MiB | 16.0 (3.4x) |
| Disk | 0.156 MB | 0.172 (1.11x) |

Operations, median total per phase:

| 10,000 documents | zetaDB | SQLite |
| --- | ---: | ---: |
| 1,000 key reads, hits | 0.379 ms | 6.10 (16.1x) |
| 1,000 key reads, misses | 0.0686 ms | 5.17 (75x) |
| Read every document | 2.57 ms | 7.99 (3.1x) |
| Eight filtered scans | 3.27 ms | 27.7 (8.5x) |
| 1,000 index lookups, hits | 2.09 ms | 7.63 (3.7x) |
| 1,000 index lookups, misses | 1.01 ms | 5.64 (5.6x) |
| Delete 10% of the documents | 1.29 ms | 5.93 (4.6x) |

| 1,000 documents | zetaDB | SQLite |
| --- | ---: | ---: |
| 1,000 key reads, hits | 0.356 ms | 5.90 (16.6x) |
| 1,000 key reads, misses | 0.0844 ms | 5.13 (61x) |
| Read every document | 0.259 ms | 0.705 (2.7x) |
| Eight filtered scans | 0.333 ms | 2.69 (8.1x) |
| 1,000 index lookups, hits | 1.87 ms | 7.75 (4.1x) |
| 1,000 index lookups, misses | 1.02 ms | 5.81 (5.7x) |
| Delete 10% of the documents | 0.510 ms | 1.59 (3.1x) |
