# db

Neo's document database, called zetaDB until 0.1. It is an extension of
[Neo](https://github.com/everlight-sh/neo) 0.3.1 or newer: `neo add db` puts it
inside your program ([below](#inside-an-application)). It also runs as a program
of its own, `zetadb-server`.

A standalone collection/document database written entirely in Neo. Collections,
JSON documents, computed fields, maintained collections, indexes, transactions,
snapshots and resumable watches are native database concepts. The engine in
`src/document/` does not import or wrap the historical key/value database.
The local checkout and package are named `zetadb`; the binaries are `zetadb`
and `zetadb-server`.

Linux binaries use kernel system calls directly: no C runtime, libc, shared
libraries or ELF interpreter. LLVM is a build tool, and the tests and
benchmarks are Python scripts. On macOS, Neo uses
`dladdr` from libSystem for stack traces. The binary audit allows only this
import on macOS and requires zero imports on Linux.

## Install and use

Download the [zetaDB 0.1.0 release](https://github.com/everlight-sh/zetadb/releases/tag/v0.1.0)
for Linux x86-64, Linux ARM64 or macOS ARM64. Verify the archive against
`SHA256SUMS`, then extract it and enter its directory. Each archive includes
`build/zetadb` and `build/zetadb-server`. Running them requires no Neo installation.

### Build from source

This source needs Neo 0.3.1 or newer, Clang and a linker; the 0.1.0 release was
built with [Neo 0.2.28](https://github.com/everlight-sh/neo/releases/tag/v0.2.28). The tests and benchmarks need Python 3.11 or newer.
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

## Inside an application

As Neo's `db` extension the database is a library and a command.
`neo add db` adds it to a project:

```neo
import "pkg:db"
import "std:json"

effect fn main() -> unit
  = let store=db("data") in
    let saved=db_put(store,"notes","one",json_parse("{\"title\":\"Hello\"}").value) in
    let note=db_get(store,"notes","one") in
    let shown=print_out(concat(db_text(note.document,"title"),"\n")) in noop()
```

| Call | What it does |
|---|---|
| `db_put(store,collection,key,document)` | saves a document; the first one creates its collection |
| `db_get(store,collection,key)` | one document, or status 404 |
| `db_delete(store,collection,key)` | removes one |
| `db_list(store,collection,after,limit)` | a page of records in key order, after the key `after` |
| `db_list_back(store,collection,before,limit)` | the same from the end, last first |
| `db_find(store,collection,filter,limit)` | the records that match a filter |
| `db_count(store,collection)` | how many documents there are |
| `db_command(store,command)` | any command of this document |
| `db_memory(db("data"),megabytes)` | a store with its own memory limit, see below |

Reads give a document as it is stored, without making JSON of it. `db_text`,
`db_int`, `db_bool` and `db_has` read one field of `note.document`, `db_field`
gives a field that is a document or a list itself, and `db_json` or
`db_json_text` give the whole as JSON. `db_get` returns a `status` and a
`document`; `db_list`, `db_list_back` and `db_find` return a `status` and
`records`, each with a `key` and a `document`.

A write that returns status 0 is on disk. `db_get`, `db_list`, `db_count` and
saves of one document take the same time in a large collection as in a small
one, so choose keys in the order you show records: a time that counts down puts
new ones first. `db_find` looks at every document unless the filter's field has
an index (`create_index`). An index does not slow saves down noticeably: with a
million small documents a save or a delete takes about 0.2 ms with a unique
index and without one.

Documents stay in the file and the system reads them from there, so a database
may be larger than the memory. What is in memory is the table of rows and the
indexes, about 500 bytes for each document, and the documents written since the
file was opened or compacted, up to a point where they too are read from the file.
200,000 documents of 3 KB, a file of 600 MB, need some 120 MB. For very small
documents that table is larger than the documents.

A database may use a third of the memory that the machine, container or service
has, but at least 128 MB, so a machine with 8 GB has room for some 5 million
documents. Where that memory cannot be told (macOS) the limit is 1 GB.
`db_memory(db("data"),2048)` sets another limit, in megabytes; with `db_share`
it is the store given to that call that counts. At the limit a write that would
make the database larger returns status 27. Reading, deleting, saving a smaller
document and opening the database go on, also with a limit that was lowered or
on a smaller machine.
`db_command(store,json_parse("{\"op\":\"stats\"}").value)` tells the size
(`residentEstimate`) and the limit (`memoryLimit`) in bytes. The estimate leaves
out the pages of the file that the system keeps, which it takes back when memory
is short. Compacting takes up to 2.5 times the estimate for a moment, which is why the
limit is only a third. With a million small documents opening takes 0.3 to 0.7 s, and
compacting, which happens now and then, holds up requests for about 1 s.
The most is 16,777,216 documents.

One process has the files open. A server with several workers calls
`db_share(store)` once before it starts them, in its startup hook for example.
That starts an owner process, and every worker sends it its commands over a
private socket in the database directory. Without `db_share`, start one worker
with `http_workers(1)`: a call is then a function call, which is faster, but a
request that computes for long, such as a password check, holds up all others.

Each process keeps the answers to its latest reads, at most 256 of them and
about 16 MB, and gives them again until somebody writes to that collection. The
workers and the owner share a page of memory with a counter for each
collection, so this needs no message to the owner. A read that starts after a
write has returned sees that write, whichever worker made it. A database with
computed collections drops all kept answers at every write.

- If the owner crashes, another one starts and recovers the database. Reads are
  repeated; a write that was cut off returns status 111, because it may or may
  not be saved.
- The owner ends when the last process of the program has ended. A new version
  of a server can start while the old one finishes: it waits up to ten seconds.
- `neo db` works beside a program that shares its database. Without sharing it
  says that another program has the database open.

| Command | What it does |
|---|---|
| `neo db show DIR [COLLECTION]` | lists collections, or the documents of one |
| `neo db verify DIR` | checks the whole database |
| `neo db backup DIR FILE` | saves a copy while programs keep working |
| `neo db restore FILE DIR` | makes a new database from a backup |
| `neo db compact DIR` | rewrites the file without old history |
| `neo db serve DIR [PORT]` | answers HTTP requests; needs `NEO_DB_TOKEN`, a password of at least 16 characters |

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

In the handlers of an HTTP server on Linux (epoll or io_uring), the saves of
requests that the server handles together share one sync. Each
writes its frame; then one root names the last of them, one sync covers them
all, and only then do the replies go out. So the rule for a client is the same
as before: a reply means that what the handler saved is on disk. Whatever else a
handler sends elsewhere waits for the same sync. If the sync fails, every client
of the group gets a plain 500 and the database is poisoned. A handler itself
sees status 0 before the sync. With several worker processes the owner of the
database does the same for all of them, one sync for each settle request.
Everywhere else (a program without a server, macOS, the poll loop, io_uring
before Linux 6.0, async pages and streams) each save syncs before it returns.

After a power loss a database shows either all commits of the last group or none
of them. A sector that is still zeros in one of the group's frames shows that
the sync never finished; the database then goes back to the root before it, and
remains of frames after the last root are cleared when the file is opened.
`tests/documents_group_commits.py` checks this with random mixes of written and
lost sectors.
New writes use typed binary journal (`AXDTB003`) and compact checkpoint
(`AXDSB004`) frames. A commit that only inserts and replaces documents in
collections without index entries writes a smaller put frame (`AXDTB005`),
which names the image a replaced document had in an earlier frame instead of
writing it again. With index entries, or with deletes as well, the same frame is
tagged `AXDTB006` and recovery derives the entries from the documents; a
delete-only commit with indexes writes `AXDTB004`. Compact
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

The rows and the indexes are in memory; the documents are read through a mapping
of the durable journal. There is no page-backed B+tree or background
checkpointing, so opening reads the whole file. Limits are the memory limit
above, a 256 MiB transaction frame, 16 MiB document and 1,024 retained
revisions, or fewer once these take a quarter of the memory limit. The estimate
is not a hard RSS cap.
A checkpoint, a compacted file or a backup holds the whole database in one
frame, which may be larger than 256 MiB; earlier versions cannot open such a file.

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

Latest run against SQLite: 22 December 2026, Neo 0.2.28, a cloud machine with
two shared vCPUs (AMD EPYC Genoa); medians of eleven rounds. In brackets is the
other engine's figure divided by zetaDB's, so a number above 1 means zetaDB is
ahead. Raw samples and the environment are in
[bench/common/results/2026-12-22](bench/common/results/2026-12-22/).

| 10,000 documents | zetaDB | SQLite |
| --- | ---: | ---: |
| Whole workflow | 42.7 ms | 110 (2.6x) |
| Ingest | 17.6 ms | 45.4 (2.6x) |
| Group over the source documents | 0.894 ms | 5.65 (6.3x) |
| Create the maintained collection | 1.73 ms | 5.53 (3.2x) |
| Replace 10% of the documents | 2.36 ms | 6.30 (2.7x) |
| Replay the change feed | 8.14 ms | 27.3 (3.4x) |
| Checkpoint | 0.636 ms | 4.13 (6.5x) |
| Reopen and read | 2.35 ms | 11.7 (5.0x) |
| Peak memory | 13.7 MiB | 23.7 (1.72x) |
| Disk | 1.53 MB | 1.51 (0.98x) |

At 1,000 documents the whole workflow is 2.4x faster than SQLite.

The operation runner on the same machine and build, also medians of eleven
rounds:

| 10,000 documents | zetaDB | SQLite |
| --- | ---: | ---: |
| 1,000 key reads, hits | 0.370 ms | 6.06 (16.4x) |
| 1,000 key reads, misses | 0.0722 ms | 5.15 (71x) |
| Read every document | 2.56 ms | 8.21 (3.2x) |
| Eight filtered scans | 3.35 ms | 26.4 (7.9x) |
| 1,000 index lookups, hits | 2.05 ms | 7.52 (3.7x) |
| 1,000 index lookups, misses | 0.907 ms | 5.62 (6.2x) |
| Delete 10% of the documents | 1.39 ms | 6.13 (4.4x) |

Key reads are timed as one interval over typed lookups in both engines; the
other rows are timed per command.

`bench/common/small_commits.py` times one small durable commit at a time, and
reopening afterwards:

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

zetaDB is less than twice as good as SQLite on these rows of the workflow:

- peak memory at 10,000 documents: 1.72x;
- disk at 10,000 documents: 0.98x;
- disk at 1,000 documents: 1.11x.

It is also behind or close to SQLite when one row changes per commit: most of
such a commit is its disk sync, and part of the rest still grows with the
database. Reopening reads the whole database, where SQLite opens a file.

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

Extract the Neo 0.3.1 **Linux** archive for the target architecture into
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
