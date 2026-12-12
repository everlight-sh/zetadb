# Historical raw KV engine

These instructions describe the earlier engine. The default build and Docker
release now use the native collection/document database; see the root README.

# AxonKV

The historical single-owner embedded database, now built with Neo: binary keys/values,
atomic batches, replacement, deletes, ordered cursors, persistent indexes,
compaction, crash recovery, and numeric aggregation. Linux executables are
static ELF files without C, libc, a loader or shared-library dependencies.
On macOS, Neo 0.2.22 uses `dladdr` from libSystem for stack traces.
Python/LLVM remain build tools.

AxonKV is the historical name; the current document database is zetaDB.
The compiler and standard library are external Neo build dependencies. The
`./neo` helper prefers the installed version in `.neo-version`. Set `NEO_HOME` to override it.

## Layout

```text
src/             database engine, aggregation, CLI and Neo benchmark programs
tests/           correctness models, recovery/fault tests and binary audits
bench/           benchmark runners and fixtures
build/           local executables and caches
neo.toml        this project's package and test configuration
```

## Build and run

Run these commands from this project directory:

```sh
./neo build src/main.neo -o build/zetadb-kv
build/zetadb-kv /tmp/zetadb-example-db put greeting 'hello from Neo'
build/zetadb-kv /tmp/zetadb-example-db get greeting
build/zetadb-kv /tmp/zetadb-example-db delete greeting
```

The parent must exist. The database directory is created with mode 0700;
`LOCK` enforces one owning process. CLI commits use full synchronous durability
(Linux fsync; Darwin F_FULLFSYNC). A scratch image is also available:

The release images now run the document database. Build the legacy CLI from
`src/main.neo` explicitly as shown above; the `test-tools` image still verifies
both engines.

## Embedded API and ownership

Import `src/db.neo` (or use a relative path from your own module).
`kv_open(path, durable)` returns `{status, db}`; status zero
means success. Create `kv_batch()`, stage `kv_put(batch,key,value)` or
`kv_delete(batch,key)`, then `kv_commit(db,batch)` or `kv_abort(batch)`.
Commit/abort consume the batch, including on failure. Empty values differ
from missing keys. Deleting an absent key succeeds.

`kv_get` returns a detached owning value, surviving replacement, remapping and
close. `kv_get_into` copies into caller-owned raw storage after a capacity
check. `kv_get_span`, `kv_scan`, `kv_cursor_read` and `kv_next` borrow storage.
Spans expire at the next mutation, sync/checkpoint or close. A mutation or
compaction invalidates cursors; stale cursor reads return an error.
`kv_count` returns live count. `kv_sync` makes data durable and checkpoints it;
`kv_close` syncs and releases resources.

This is an explicit `unsafe` systems example. Use each handle on one thread,
close it exactly once, and use no aliases/spans/cursors after close. Do not
share handles across forked HTTP workers. Sealed records restrict construction,
but do not enforce linear ownership or provide synchronization.

## Storage, checkpoints and recovery

`store.axkv` retains format 1 (AXONKV01, little endian), including compatibility
with the previous example. Transactions have a length/count header, FNV-1a-64
checksum and commit footer. A commit writes completely and optionally fully
syncs before publication. Recovery checks complete frames before applying them;
a truncated final frame is discarded and repaired. Complete malformed frames
fail open. An I/O error poisons the handle; no later writes can succeed before
close/reopen. Failed fsync has an unknown commit outcome: inspect keys after
reopening before retrying.

`kv_sync` sorts live keys with a bounded-depth in-place radix index (full byte
comparison for equal eight-byte prefixes), writes a compact sorted generation
to `compact.tmp`, fully syncs it, atomically renames it, and syncs the directory.
It then persists `index.axki` through `index.tmp` using the same publication
sequence. A crash leaves a complete old or new data generation. Temporary files
are ignored/replaced on recovery. Compaction costs are included in timings.

Hash slots are eight bytes; sorted record offsets are four. Large index/sort
mappings are released directly instead of retained in allocator free lists.
Read-only private file mappings prevent Darwin timestamp changes on unmap;
Darwin refreshes the view after every append to avoid stale EOF-page contents.

Checkpoint version 2 binds file device/inode, size, mtime and ctime, and validates
its header. Missing, stale or malformed cache headers fall back to log replay.
Index **and data** pages have MurmurHash64A checksums implemented in Neo; pages
are verified on first access. Corruption rejects the read and invalidates the
cache on close. A first mutation after cached open verifies pages before
copying the index. Silent data corruption is checked even when timestamps
match. Cached reopen defers page checks; the benchmark explicitly times the
first scan immediately after reopening and full-value verification afterward.
Checksums detect accidental corruption and are not authentication.

Async commits send full records to the OS but omit fsync. Sync/close are durable
barriers. SIGKILL, torn writes, disk errors and failed publication are tested;
physical power failures are not. The OS/filesystem/device must honor flushes.
Limits: 4,026-byte keys, 16-MiB values, 64-MiB transaction payload, one million
operations per batch, 16 million live keys and a 4-GiB active data generation.

## Numeric aggregation example

Import `aggregate.neo` and call:

```neo
let result = kv_aggregate_i64(db, KvAggregatePlan {
  group = "category", value = "amount", filter = "active",
  minimum = 1, max_groups = 65536
}) in ...
```

An empty group name selects a global null group. An empty filter disables the
filter; otherwise it selects `field >= minimum`. Each result contains COUNT,
numeric COUNT, SUM, MIN, MAX and AVG, sorted by group (null first, then signed
integer). `kv_aggregate_row(result,i)` returns numeric fields and a `null_id`
flag. `numeric_count == 0` means MIN/MAX/AVG are null. The result owns its rows,
survives database close, and must be freed once with `kv_aggregate_release`.

Values use a small flat binary-document encoding. Field order can vary; missing and null
integer fields are supported. Fields/group keys are i64/null/missing, flat and
at most 255 bytes; documents are at most 65,535 bytes with unique field names.
The example returns errors for malformed/referred unsupported types, signed
sum overflow (including intermediate overflow), or more than `max_groups`.
The maximum group limit is 262,144. It recomputes results by scanning; it does
not cache aggregate answers. This subset has no generic JSON pipeline parser,
wide-number promotion, nested queries, joins or aggregate parallelism.

`aggregate_bench.neo` is an executable example. The shared Python fixture
encoder/model lives in `bench/aggregate_fixtures.py`. Plans and result
serialization are outside the query timer. The amount fixture is bounded to +/-1,000; its
nine-decimal average formatter is example serialization, not a general f64 API.

## Correctness protocol

`zetadb-kv DIRECTORY script COMMANDS.json` executes an array and prints a result
per command. `put`, `get`, `delete`, `batch`, `abort`, `scan`, `count`, `sync`
and `pause` are supported. Keys/values use hex, including embedded NUL/non-UTF-8:

```json
[{"op":"put","key":"6100ff","value":"00ff"},{"op":"get","key":"6100ff"},{"op":"scan"}]
```

```sh
sh scripts/build-documents.sh
python3 tests/integration.py
```

To run the full Linux correctness suite, including an
empty-root test, use the Docker test target:

```sh
docker build --build-context neo=../neo-linux --target test-tools -t zetadb-tests .
docker run --rm zetadb-tests
```
