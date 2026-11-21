#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
./neo test
sh scripts/build-documents.sh
python3 tests/documents_freestanding.py --binary build/zetadb
./neo build src/main.neo -o build/zetadb-kv-legacy
python3 tests/kvdb_freestanding.py --binary build/zetadb-kv-legacy
