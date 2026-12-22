# Run of 22 December 2026

Hetzner Cloud, 2 shared vCPUs (AMD EPYC Genoa), Debian 13, Linux 6.12.107. zetaDB built with Neo 0.2.28 (clang 19.1.7). SQLite through go-sqlite3 1.14.24 (WAL, synchronous=FULL), built
with clang; Go 1.25.14 for the shared driver. PostgreSQL and MongoDB were not run; their latest figures
are in `../2026-11-22b/`.

In this build a commit updates the read cache, index entries and lookup map for the rows it changes
instead of building them again for the whole database, and writes them as an `AXDTB006` frame without
the index entries. Reopening applies a run of such frames to one table.

Both engines pinned to CPU 1; fresh database per trial on ext4; trial 0 is a warm-up; medians of
eleven rounds, memory from three separate untimed runs. `summary.json`, `samples.json` and `memory.json`
are the workflow runner's output; `operations-summary.json` is the operation runner's summary;
`small-commits.txt` is the output of `small_commits.py`, one run, medians of 100 commits. The machine's
vCPUs are shared, and separate runs differ by about 5%, so compare engines within a run.

Times in ms, memory in MiB, disk in MB; in brackets SQLite's figure divided by zetaDB's.

| 10,000 documents | zetaDB | SQLite |
| --- | ---: | ---: |
| Whole workflow | 42.7 ms | 110 (2.6x) |
| Ingest | 17.6 ms | 45.4 (2.6x) |
| Group over the source documents | 0.894 ms | 5.65 (6.3x) |
| Create the maintained collection | 1.73 ms | 5.53 (3.2x) |
| Read the maintained collection | 0.0165 ms | 0.0504 (3.0x) |
| Replace 10% of the documents | 2.36 ms | 6.30 (2.7x) |
| Replay the change feed | 8.14 ms | 27.3 (3.4x) |
| Checkpoint | 0.636 ms | 4.13 (6.5x) |
| Reopen and read | 2.35 ms | 11.7 (5.0x) |
| Peak memory | 13.7 MiB | 23.7 (1.72x) |
| Disk | 1.53 MB | 1.51 (0.98x) |

| 1,000 documents | zetaDB | SQLite |
| --- | ---: | ---: |
| Whole workflow | 9.04 ms | 21.5 (2.4x) |
| Ingest | 1.97 ms | 4.34 (2.2x) |
| Group over the source documents | 0.159 ms | 0.557 (3.5x) |
| Create the maintained collection | 0.511 ms | 1.14 (2.2x) |
| Read the maintained collection | 0.0117 ms | 0.0349 (3.0x) |
| Replace 10% of the documents | 0.527 ms | 1.12 (2.1x) |
| Replay the change feed | 0.910 ms | 2.13 (2.3x) |
| Checkpoint | 0.315 ms | 1.18 (3.8x) |
| Reopen and read | 1.95 ms | 6.31 (3.2x) |
| Peak memory | 5.23 MiB | 16.0 (3.1x) |
| Disk | 0.156 MB | 0.172 (1.11x) |

Operations, median total per phase:

| 10,000 documents | zetaDB | SQLite |
| --- | ---: | ---: |
| 1,000 key reads, hits | 0.370 ms | 6.06 (16.4x) |
| 1,000 key reads, misses | 0.0722 ms | 5.15 (71x) |
| Read every document | 2.56 ms | 8.21 (3.2x) |
| Eight filtered scans | 3.35 ms | 26.4 (7.9x) |
| 1,000 index lookups, hits | 2.05 ms | 7.52 (3.7x) |
| 1,000 index lookups, misses | 0.907 ms | 5.62 (6.2x) |
| Delete 10% of the documents | 1.39 ms | 6.13 (4.4x) |

| 1,000 documents | zetaDB | SQLite |
| --- | ---: | ---: |
| 1,000 key reads, hits | 0.419 ms | 6.21 (14.8x) |
| 1,000 key reads, misses | 0.0814 ms | 5.39 (66x) |
| Read every document | 0.287 ms | 0.785 (2.7x) |
| Eight filtered scans | 0.348 ms | 2.89 (8.3x) |
| 1,000 index lookups, hits | 1.94 ms | 9.07 (4.7x) |
| 1,000 index lookups, misses | 1.10 ms | 7.07 (6.4x) |
| Delete 10% of the documents | 0.567 ms | 1.55 (2.7x) |

Single durable commits. zetaDB's reopen time includes starting its process, SQLite's does not; SQLite
here is Python's sqlite3 module.

| 10,000 documents, one change per commit | zetaDB | SQLite |
| --- | ---: | ---: |
| Insert, no index | 0.27 ms | 0.34 (1.23x) |
| Replace, no index | 0.24 ms | 0.34 (1.43x) |
| Delete, no index | 0.13 ms | 0.37 (3.0x) |
| Insert, one index | 0.41 ms | 0.39 (0.96x) |
| Replace, one index | 0.44 ms | 0.40 (0.92x) |
| Delete, one index | 0.16 ms | 0.15 (0.93x) |
| Insert, a maintained total | 0.35 ms | 0.41 (1.15x) |
| Replace, a maintained total | 0.34 ms | 0.39 (1.14x) |
| Delete, a maintained total | 0.66 ms | 0.36 (0.55x) |
| Reopen after 300 such commits, no index | 23.2 ms | 0.5 (0.02x) |
| Reopen after 300 such commits, one index | 58.3 ms | 0.5 (0.01x) |
| Reopen after 300 such commits, a maintained total | 24.5 ms | 0.5 (0.02x) |

| 1,000 documents, one change per commit | zetaDB | SQLite |
| --- | ---: | ---: |
| Insert, no index | 0.17 ms | 0.43 (2.4x) |
| Replace, no index | 0.18 ms | 0.39 (2.2x) |
| Delete, no index | 0.15 ms | 0.41 (2.8x) |
| Insert, one index | 0.21 ms | 0.43 (2.1x) |
| Replace, one index | 0.21 ms | 0.42 (1.98x) |
| Delete, one index | 0.15 ms | 0.39 (2.6x) |
| Insert, a maintained total | 0.23 ms | 0.39 (1.68x) |
| Replace, a maintained total | 0.23 ms | 0.38 (1.67x) |
| Delete, a maintained total | 0.26 ms | 0.38 (1.49x) |
| Reopen after 300 such commits, no index | 4.9 ms | 0.5 (0.10x) |
| Reopen after 300 such commits, one index | 8.7 ms | 0.4 (0.05x) |
| Reopen after 300 such commits, a maintained total | 5.6 ms | 0.4 (0.07x) |
