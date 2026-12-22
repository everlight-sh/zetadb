# Shared document-workflow benchmark

The default engine set is zetaDB (`native`), SQLite, PostgreSQL and MongoDB.
All adapters run the same ten phases: collection and
computed-field setup, ingest, source grouping, maintained totals and their read,
replacement of 10% of documents, updated totals, watch replay and checkpoint.
A fresh-process reopen checks both source and maintained results again.
The timed source group runs **before** the maintained collection is created,
so all engines group the source documents. SQLite stores the per-order
`total` as a generated column at write time, as the document engines do.
Reopen checks the existing state after the maintained totals have been created.

## Build and run

Use Go 1.25+, a C compiler for the SQLite adapter, Python 3.11+, GNU time and
`taskset`. Run timings on native Linux. From this directory:

```sh
env GOWORK=off CGO_ENABLED=1 go test .
env GOWORK=off CGO_ENABLED=1 go build -trimpath -ldflags='-s -w' -o ../../build/common-bench .
```

From the zetaDB root, an embedded-only comparison needs no database servers:

```sh
python3 bench/common/run.py \
  --native /absolute/path/to/linux/zetadb --common build/common-bench \
  --name zetaDB --engines native sqlite --rows 1000 10000 \
  --rounds 5 --memory-rounds 3 --cpu 1 --out build/benchmarks/NEW-COMMON-RUN
```

Omit `--engines` for all four databases. That additionally requires local
PostgreSQL with the benchmark's `sudo -u postgres psql` access and MongoDB with
a one-node `rs0` replica set and `mongosh`. Use a dedicated benchmark environment
and pin those server processes to the selected CPU as well; the runner pins
the driver processes. SQLite requires no server process or server memory
allowance.

Each engine's source and maintained results, every replayed document's final
value, event count and reopen results are checked before accepting timings.
Native watch events contain additional before/after metadata; the shared Go driver
checks events in memory and prints timings. These payload differences still
matter when interpreting whole-process timings.

The first trial is excluded as warm-up and subsequent trials alternate engine
order. Memory is measured in separate untimed runs, including the shared Go
driver's baseline. Outputs include phase/whole/reopen timings, allocated and
apparent disk usage, process/server memory and binary hashes. Use a fresh
output path. Rerun the matched engine set rather than
appending a new engine to historical measurements made with different binaries.

## Operation comparison

Use the same Linux binaries to measure key reads, bulk reads, filtered scans,
secondary-index lookups and deletes separately:

```sh
python3 bench/common/operations.py \
  --native /absolute/path/to/linux/zetadb --common build/common-bench \
  --native-typed build/typed-get \
  --rows 1000 10000 --lookups 1000 --rounds 5 --cpu 1 \
  --out build/benchmarks/NEW-OPERATIONS-RUN
```

Add `--engines native sqlite postgres mongo` to include the two servers. Use the same PostgreSQL and MongoDB setup as the workflow runner.

- **Key reads:** deterministic random hits and misses, reported separately.
  A hit returns the complete document. Build the typed key driver with
  `./neo build bench/common/typed_get.neo --opt-level 2 --library-root src/document --library-cache build/document-libraries -o build/typed-get`.
  Each engine warms the decoded keys against the same seeded collection, then
  times each batch of typed calls in one interval and checks all documents
  and misses. The sample also keeps one timing per command. For plain zetaDB
  gets, the CLI decodes the command before dispatch, matching the Go adapters'
  timing boundary. Older zetaDB CLI timings included member extraction during
  dispatch. The summary reports typed batch percentiles. Omit
  `--native-typed` to report command timings in the summary.
- **Bulk read:** one request returns all documents and their keys in key order.
- **Filtered scan:** eight unindexed queries, one per customer, with `qty >= 14`.
  Each returns all matching keys and full documents.
- **Secondary index:** equality hits and misses on a unique `sku` index, with
  index use checked. Each hit fetches the full document; index creation is
  excluded. SQLite verifies the seek with `EXPLAIN QUERY PLAN`.
- **Delete:** one synchronous batch removes 10% of the documents after the
  secondary index exists. After checkpoint and reopen the runner checks every
  survivor and verifies that every deleted key and SKU lookup is absent.

All selected engines receive the same command fixture. Seeding, read warm-up,
checkpoint, reopen, and model checks are outside the measured operation
totals. SQLite uses WAL with `synchronous=FULL`; its optional change capture
is off for this suite. zetaDB retains its native
journal. SQLite reuses prepared read statements. Timings include each API's
result construction and conversion to JSON-ready values, but exclude final
response emission. PostgreSQL and MongoDB timings include local driver round
trips. PostgreSQL checks the SKU plan with `EXPLAIN` and MongoDB supplies the
unique SKU index as a hint.

Each sample records individual request times. `median_total_ms` is the median
sum across measured trials; `p50_request_us` and `p95_request_us` are percentiles
over measured requests. A bulk read or delete batch is one request; its latency
is not a per-document latency. Trial zero is excluded, and engine order rotates.

## Small commits

`small_commits.py` times single inserts, replacements and deletes, each its own
durable commit, and reopening afterwards, against Python's sqlite3 module:

```sh
python3 bench/common/small_commits.py build/zetadb --rows 1000 10000 --cpu 1 --directory DIR
```

Give several binaries to compare builds. DIR must be on the disk to measure.
