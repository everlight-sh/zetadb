# zetaDB

A standalone collection/document database written entirely in Neo. Collections,
JSON documents, computed fields, maintained collections, indexes, transactions,
snapshots and resumable watches are native database concepts. The engine in
`src/document/` does not import or wrap the historical key/value database.
The local checkout and package are named `zetadb`; the binaries are `zetadb`
and `zetadb-server`.

Linux binaries use kernel system calls directly: no C runtime, libc, shared
libraries or ELF interpreter. LLVM is a build tool, and the tests and
benchmarks are Python scripts. On macOS, Neo 0.2.22 uses
`dladdr` from libSystem for stack traces. The binary audit allows only this
import on macOS and requires zero imports on Linux.

## Install and use

Download the [zetaDB 0.1.0 release](https://github.com/everlight-sh/zetadb/releases/tag/v0.1.0)
for Linux x86-64, Linux ARM64 or macOS ARM64. Verify the archive against
`SHA256SUMS`, then extract it and enter its directory. Each archive includes
`build/zetadb` and `build/zetadb-server`. Running them requires no Neo installation.

### Build from source

The release uses [Neo 0.2.22](https://github.com/everlight-sh/neo/releases/tag/v0.2.22),
Clang and a linker. The tests and benchmarks need Python 3.11 or newer.
Set `NEO_HOME` to an extracted compiler release to select it explicitly.
Otherwise, `./neo` prefers the version named in `.neo-version` under
`~/.neo/versions/`, then tries `../neo`, `../axon` and `~/.neo`.

```sh
./neo --version
sh scripts/build-documents.sh
```

### Run a command file

From either the extracted release or the source directory after building, run

```sh
cat > /tmp/commands.json <<'JSON'
[
  {"op":"create_collection","collection":"orders"},
  {"op":"define_fields","collection":"orders","fields":{"total":{"$multiply":["$qty","$price"]}}},
  {"op":"insert","collection":"orders","key":"one","document":{"qty":3,"price":7}},
  {"op":"get","collection":"orders","key":"one"},
  {"op":"watch","collection":"orders","after":0},
  {"op":"checkpoint"}
]
JSON
build/zetadb /tmp/zetadb-orders /tmp/commands.json
```

Each input command produces a JSON `{status,value}` response. Status 0 means
success; a failed command does not publish a partial transaction. A batch uses
`{"op":"batch","operations":[...]}`. The parent directory must exist; the DB
creates its own directory and uses a lock to enforce one owning process.

## HTTP and realtime watches

```sh
ZETADB_TOKEN='a-local-development-token' build/zetadb-server /tmp/zetadb-http 8080
curl -H 'Authorization: Bearer a-local-development-token' \
  -H 'Content-Type: application/json' \
  -d '{"op":"create_collection","collection":"orders"}' http://127.0.0.1:8080/rpc
curl -N -H 'Authorization: Bearer a-local-development-token' \
  -H 'Content-Type: application/json' \
  -d '{"collection":"orders","initial":true}' http://127.0.0.1:8080/watch
```

The server requires a token of at least 16 characters. It binds localhost by
default; `ZETADB_HOST` overrides the address. One owning event loop serves
concurrent connections. SSE supports an initial snapshot, filtered/projected
changes, heartbeats, bounded pending output, and reconnect via
`Last-Event-ID: sequence:ordinal`. Expired retained history returns status 410;
the client must obtain a fresh snapshot. Filesystem backup paths and embedded
transaction handles are excluded from remote RPC. `src/client.neo` provides an
Neo HTTP/SSE client.

## Features and contracts

- Collection creation/drop, insert/upsert/replace/update/delete, atomic batches.
- Computed fields with dependency ordering and checked arithmetic. Bulk writes
  prepare expression plans once per schema rather than once per document.
- Maintained collections with leading `$match` stages and a final `$project`
  or `$group`; derived rows are read-only and committed with their source rows.
- Query filters, projection, stable pagination, compound/multikey indexes,
  final-state unique constraints, grouping, joins, unwind, sorting and limits.
- Embedded held snapshots and staged transactions, read-your-writes, revision
  conflicts, logical export/import, verification and backup/restore.

Snapshots retain immutable Neo buffers. Copy-on-write preserves their old
values after writes and even after closing the originating database. Explicit
borrowed parameters avoid ownership transfers in read-only helpers.

Integer sum/count/countNonNull views with a `$count` member metric can apply
staged before/after contributions incrementally. Wide signed accumulators check
only the final result, allowing cancelling intermediate overflow. Other supported
pipelines use full recomputation. This is an optimization boundary, not an API
restriction. The full recomputation path remains an independent verification
oracle for maintained results.

## Persistence and limits

`documents.axdb` has its own `AXDOC001` header, checked transaction frames and
atomic checkpoint frames. Successful durable commits write and fully sync before
publication. Recovery discards an incomplete trailing frame; complete malformed
frames fail open. Write/sync failures poison the handle. A failed sync has an
uncertain outcome: inspect the reopened database before retrying. Checkpoints
sync a temporary file, rename it, then sync the directory. Restore verification
uses an incomplete marker so an interrupted restore cannot be opened as valid.
New writes use typed binary journal (`AXDTB003`) and compact checkpoint
(`AXDSB004`) frames. A commit that only inserts and replaces documents in
collections without index entries writes a smaller put frame (`AXDTB005`),
which names the image a replaced document had in an earlier frame instead of
writing it again; a delete-only commit with indexes writes `AXDTB004`. Compact
checkpoints use bounded string/document table references to share repeated
values across current rows and retained history.
Logical backups retain the independently readable `AXDSB003` envelope. Documents have typed null/bool/integer/number/string/array/object values,
with relative offset tables for direct field access. Integer grouping reads
fixed-width values without JSON parsing; general queries materialize JSON when
needed. Recovery validates tags, lengths, offsets, UTF-8 and nested spans before
retaining immutable frame slices. Number spellings outside signed i64 remain
validated JSON numbers. The reader also accepts the original JSON frames
(`AXDTX001`, `AXDSNP01`) and the first binary envelopes containing JSON documents
(`AXDTB001`, `AXDSB001`), plus earlier typed frames (`AXDTB002`, `AXDSB002`, `AXDSB003`).
Versions 003 and later use a word-at-a-time MurmurHash64A checksum over the frame header
and body; older frames retain their FNV checksum. Mixed-version files are valid. A checkpoint converts an
old file to the new format. Old executables cannot read the new frame tags;
retain a backup before upgrading if rollback to an old executable is required.

The data file grows in 128 KiB chunks that are written when they are added, so
a later commit overwrites blocks the file already has and its sync has no new
blocks to map. A new file starts at 256 KiB. A checkpoint gives back the
unused reserve, so the file ends within 4 KiB of its last frame until the next
commit grows it again.

This is still an in-memory document engine backed by a durable journal. It has
no page-backed B+tree, background checkpointing or bounded-memory disk scans
yet. Record tables and indexes can still
need whole-buffer copies/rebuilds. Default limits are a 64 MiB logical state
estimate, 256 MiB transaction frame, 16 MiB document and 1,024 retained revisions.
The estimate is not a hard RSS cap. It is not yet a million-row production DB.

## Tests and benchmarks

```sh
sh scripts/build-documents.sh
python3 tests/integration.py
```

Tests cover independent result models, computed arithmetic, delta maintenance,
held snapshots, uniqueness/rollback, every cut of a sample transaction tail,
old/new storage interoperability, checksummed malformed binary frames,
authenticated concurrent HTTP clients, SSE replay, SIGKILL after
acknowledgement, and Linux syscall fault injection. `tests/documents_freestanding.py`
runs the database in an empty Linux root. Linux binary audits reject undefined
imports, ELF interpreters and shared-library dependencies.

[`bench/common`](bench/common/README.md) runs one document workflow on zetaDB,
SQLite, PostgreSQL and MongoDB: collection and computed-field setup, a durable
ingest, a group over the source documents, a maintained collection and its
read, replacement of 10% of the documents, replay of the change feed, a
checkpoint, and a reopen in a fresh process. Every engine commits durably, runs
on the same pinned CPU with a fresh database per trial, and has every answer
checked before a timing is accepted.

```sh
(cd bench/common && env GOWORK=off CGO_ENABLED=1 go build -trimpath -ldflags='-s -w' -o ../../build/common-bench .)
python3 bench/common/run.py --native "$PWD/build/zetadb" --common build/common-bench --name zetaDB \
  --rows 1000 10000 --rounds 5 --memory-rounds 3 --cpu 1 --out build/benchmarks/NEW-RUN
```

Latest run against SQLite: 8 December 2026, Neo 0.2.16, a cloud machine with
two shared vCPUs (AMD EPYC Genoa); medians of eleven rounds. In brackets is the
other engine's figure divided by zetaDB's, so a number above 1 means zetaDB is
ahead. Raw samples and the environment are in
[bench/common/results/2026-12-08](bench/common/results/2026-12-08/).

| 10,000 documents | zetaDB | SQLite |
| --- | ---: | ---: |
| Whole workflow | 42.8 ms | 97.6 (2.3x) |
| Ingest | 17.8 ms | 39.0 (2.2x) |
| Group over the source documents | 0.787 ms | 4.74 (6.0x) |
| Create the maintained collection | 1.85 ms | 5.35 (2.9x) |
| Replace 10% of the documents | 2.25 ms | 5.87 (2.6x) |
| Replay the change feed | 7.59 ms | 25.7 (3.4x) |
| Checkpoint | 0.600 ms | 4.05 (6.8x) |
| Reopen and read | 2.27 ms | 11.7 (5.1x) |
| Peak memory | 13.3 MiB | 23.7 (1.78x) |
| Disk | 1.53 MB | 1.51 (0.98x) |

At 1,000 documents the whole workflow is 2.3x faster than SQLite.

The operation runner on the same machine and build, also medians of eleven
rounds:

| 10,000 documents | zetaDB | SQLite |
| --- | ---: | ---: |
| 1,000 key reads, hits | 0.379 ms | 6.10 (16.1x) |
| 1,000 key reads, misses | 0.0686 ms | 5.17 (75x) |
| Read every document | 2.57 ms | 7.99 (3.1x) |
| Eight filtered scans | 3.27 ms | 27.7 (8.5x) |
| 1,000 index lookups, hits | 2.09 ms | 7.63 (3.7x) |
| 1,000 index lookups, misses | 1.01 ms | 5.64 (5.6x) |
| Delete 10% of the documents | 1.29 ms | 5.93 (4.6x) |

Key reads are timed as one interval over typed lookups in both engines; the
other rows are timed per command.

zetaDB is less than twice as good as SQLite on these rows:

- peak memory at 10,000 documents: 1.78x;
- disk: 0.98x at 10,000 documents (SQLite's file is smaller), 1.11x at 1,000
  documents.

At 1,000 documents creating the maintained collection is 2.1x faster than
SQLite and replacing 10% of the documents 2.2x; about a third of each of those
small commits is its one disk sync.

PostgreSQL and MongoDB were last measured on 22 November 2026 with Neo 0.2.15,
on a machine of the same kind; the four engines of that run are in
[bench/common/results/2026-11-22b](bench/common/results/2026-11-22b/).

| 10,000 documents, 22 November | zetaDB | PostgreSQL | MongoDB |
| --- | ---: | ---: | ---: |
| Whole workflow | 41.7 ms | 213 (5.1x) | 480 (11.5x) |
| Ingest | 18.0 ms | 104 (5.8x) | 264 (14.7x) |
| Group over the source documents | 0.781 ms | 2.78 (3.6x) | 5.05 (6.5x) |
| Create the maintained collection | 1.89 ms | 4.48 (2.4x) | 9.89 (5.2x) |
| Replace 10% of the documents | 3.32 ms | 12.3 (3.7x) | 30.6 (9.2x) |
| Replay the change feed | 7.15 ms | 27.9 (3.9x) | 116 (16.3x) |
| Checkpoint | 0.521 ms | 32.0 (61.4x) | 28.1 (54.0x) |
| Reopen and read | 2.30 ms | 19.4 (8.4x) | 14.9 (6.5x) |
| Peak memory | 13.9 MiB | 106 (7.6x) | 518 (37.3x) |
| Disk | 1.53 MB | 3.82 (2.5x) | 0.602 (0.39x) |

MongoDB's compressed files are smaller than zetaDB's and SQLite's. Separate
runs on these machines differ by about 5%, so compare engines within a run.

## Naming and compatibility

Source files use `.neo`, the package manifest is `neo.toml` (`[tool.neo]`),
and the CLI/server binaries are `build/zetadb` and `build/zetadb-server`.
Compiler/runtime settings use `NEO_*` (for example `NEO_THREADS`).
The server uses `ZETADB_TOKEN` and `ZETADB_HOST`. `./axon`, `AXON_HOME`,
and the server's `AXON_DB_TOKEN` / `AXON_DB_HOST` remain compatibility aliases;
the new names take precedence when both are set.

Storage file names (`documents.axdb`, `store.axkv`, `index.axki`) and magic
bytes retain their existing names so existing databases remain readable.

## Containers and historical KV

Extract the Neo 0.2.22 **Linux** archive for the target architecture into
`../neo-linux` so that `../neo-linux/bin/neoc` exists. From the source directory, run

```sh
docker build --build-context neo=../neo-linux -t zetadb .
docker run --rm -p 127.0.0.1:8080:8080 -e ZETADB_TOKEN='a-local-development-token' zetadb
```

The release image contains the standalone server and runs as a non-root user.
Use the `release-cli` target for a command-file CLI image. `test-tools` includes
the Linux verification tools. The historical raw KV implementation is retained
for compatibility; its separate instructions are in
[docs/legacy-kv.md](docs/legacy-kv.md). Build it explicitly from `src/main.neo`.
