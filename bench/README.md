# Database benchmarks

[`common/`](common/README.md) runs one document workflow on zetaDB, SQLite,
PostgreSQL and MongoDB: every engine does the same ten phases with durable
commits on one pinned CPU, and every answer is checked before a timing is
accepted. A second runner there measures key reads, scans, index lookups and
deletes separately.

Run from the zetaDB root on native Linux. `NEO_HOME` selects the Neo compiler
(otherwise the version in `.neo-version`, then `../neo`, `../axon` or `~/.neo`). The Go driver for the other
engines needs Go 1.25+ and a C compiler for SQLite; `--engines native sqlite`
needs no database server.

`aggregate_fixtures.py` builds the inputs of `tests/aggregation_smoke.py`.

Published result sets are kept beside the runner, in `common/results/`, with
the machine, versions, raw samples and medians of each run.
