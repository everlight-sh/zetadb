# zetaDB

A standalone collection/document database written entirely in Neo. Collections,
JSON documents, computed fields, maintained collections, indexes, transactions,
snapshots and resumable watches are native database concepts. The engine in
`src/document/` does not import or wrap the historical key/value database.
The local checkout and package are named `zetadb`; the binaries are `zetadb`
and `zetadb-server`.

Linux binaries use kernel system calls directly: no C runtime, libc, shared
libraries or ELF interpreter. LLVM is a build tool, and the tests and
benchmarks are Python scripts. macOS binaries import no functions, but its
loader still requires a libSystem load command.

## Build and use

The `./neo` wrapper runs the external [Neo](https://github.com/everlight-sh/neo)
compiler: `NEO_HOME` if set, otherwise the first usable one of `../neo`,
`../axon` and `~/.neo` (a release, an install from Neo's `install.sh`, or a
checkout built with `compiler/bootstrap.sh`). The current sources are built and
tested with Neo 0.2.14. Neo needs only Clang and a linker; the test and
benchmark scripts here need Python 3.11+. From this directory:

```sh
sh scripts/build-documents.sh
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
(`AXDSB004`) frames. Compact checkpoints use bounded string/document table
references to share repeated values across current rows and retained history.
Logical backups retain the independently readable `AXDSB003` envelope. Documents have typed null/bool/integer/number/string/array/object values,
with relative offset tables for direct field access. Integer grouping reads
fixed-width values without JSON parsing; general queries materialize JSON when
needed. Recovery validates tags, lengths, offsets, UTF-8 and nested spans before
retaining immutable frame slices. Number spellings outside signed i64 remain
validated JSON numbers. The reader also accepts the original JSON frames
(`AXDTX001`, `AXDSNP01`) and the first binary envelopes containing JSON documents
(`AXDTB001`, `AXDSB001`), plus earlier typed frames (`AXDTB002`, `AXDSB002`, `AXDSB003`).
Versions 003 and 004 use a word-at-a-time MurmurHash64A checksum over the frame header
and body; older frames retain their FNV checksum. Mixed-version files are valid. A checkpoint converts an
old file to the new format. Old executables cannot read the new frame tags;
retain a backup before upgrading if rollback to an old executable is required.

The data file grows in 128 KiB chunks that are written when they are added, so
a later commit overwrites blocks the file already has and its sync has no new
blocks to map. A new file starts at 256 KiB.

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
runs the database in an empty Linux root. Runtime binary audits reject undefined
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

Latest run: 21 November 2026, Neo 0.2.14, a cloud machine with two shared
vCPUs (AMD EPYC Genoa); medians of five rounds. In brackets is the other
engine's figure divided by zetaDB's, so a number above 1 means zetaDB is ahead.
Raw samples and the environment are in
[bench/common/results/2026-11-21](bench/common/results/2026-11-21/).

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

At 1,000 documents the whole workflow is 2.5x faster than SQLite, 8.2x faster
than PostgreSQL and 9.4x faster than MongoDB.

zetaDB is less than twice as good as SQLite on these rows:

- replacing 10% of the documents: 1.63x at 10,000 documents, 1.77x at 1,000;
- creating the maintained collection at 1,000 documents: 1.75x;
- peak memory at 10,000 documents: 1.53x;
- disk: SQLite's files are smaller (0.64x at 10,000 documents, 0.66x at
  1,000), and so are MongoDB's compressed files.

Separate runs on this machine differ by about 5%.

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

```sh
docker build --build-context neo=../axon -t zetadb .
docker run --rm -p 8080:8080 -e ZETADB_TOKEN='a-local-development-token' zetadb
```

The release image contains the standalone server and runs as a non-root user.
Use the `release-cli` target for a command-file CLI image. `test-tools` includes
the Linux verification tools. The Dockerfile still takes its compiler from a Neo
checkout older than 0.2.5 as the `neo` build context; it has not been moved to
the native Neo releases yet. The historical raw KV implementation is retained
for compatibility; its separate instructions are in
[docs/legacy-kv.md](docs/legacy-kv.md). Build it explicitly from `src/main.neo`.
