#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
mkdir -p build
./neo build src/document_main.neo --opt-level 2 --library-cache build/document-libraries --library-root src/document -o build/zetadb
./neo build src/document_server.neo --opt-level 2 --library-cache build/document-libraries --library-root src/document -o build/zetadb-server
