# Second run, 31 October 2026: timing, memory and disk

Same instance type, region, image and versions as `../2026-10-31/` (Vultr `voc-c-2c-4gb-50s-amd`,
AMD EPYC Genoa, Ubuntu 24.04.5, Linux 6.8; SQLite 3.46.1, PostgreSQL 16.15, MongoDB 8.0.34),
on a fresh instance. Two harness changes since the first run:

- Every engine's output goes to a memory-backed file read after the clock stops. The native CLI
  prints all 11,000 change events (2.9 MB); through a pipe that cost it about 4 ms per run, which
  the Go driver, checking events in memory, never paid.
- Disk is measured after each timed run (`disk_bytes` allocated, `disk_apparent_bytes` length) and
  memory in separate untimed runs (`memory.json`: engine peak RSS via GNU time, server PSS sampled).
  `go-driver-floor` is the Go test driver started and exited with no database work.

`fs_read` in the standard library now reads a regular file at its size in one buffer instead of
64 KiB chunks. For the 1.6 MB command file the read step stayed at about 2 ms: faulting in fresh
memory for the buffer and its copy dominates, so this run's binaries include it without a measurable gain.

Native database after the workflow: 3.38 MB allocated (4.19 MB file length with reserved capacity);
after an explicit `compact`, 2.13 MB.
