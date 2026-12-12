# zetaDB

This is zetaDB, the standalone document database written in Neo. The local
checkout is named `zetadb`; keep its identity separate from the language.

- Database implementation: `src/`. Compiler and standard library: external
  Neo (native 0.2.4+ release, install or built checkout, or a Python-era
  checkout), selected by `NEO_HOME` (prefers the installed `.neo-version`,
  then tries `../neo`, `../axon` and `~/.neo`). `AXON_HOME` remains a compatibility fallback.
- Use `sh scripts/build-documents.sh` for `build/zetadb` and
  `build/zetadb-server`; use `python3 tests/integration.py` for all
  correctness suites.
- Keep runtime code entirely Neo. Linux executables must have no C runtime,
  libc, shared libraries or ELF interpreter. Python/LLVM are build tools.
- Preserve storage compatibility, crash recovery and durability guarantees.
- Published result sets are in `bench/common/results/`. Do not rewrite
  historical results as fresh measurements.
- Benchmark protocols must check complete results against independent models.
  Native Linux timing is required for cross-engine performance claims.

- Use `.neo` source files, `neo.toml` / `[tool.neo]`, `NEO_*` compiler
  settings, and `ZETADB_*` database settings. Preserve the legacy `./axon`
  launcher and server environment fallbacks while documented.
- Preserve on-disk names and magic bytes, including `documents.axdb`,
  `store.axkv`, and `index.axki`. A branding change is not a storage migration.
