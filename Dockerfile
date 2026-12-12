# syntax=docker/dockerfile:1
# docker build --build-context neo=../neo-linux -t zetadb .
FROM ubuntu:24.04 AS build
RUN apt-get update && apt-get install -y --no-install-recommends python3 clang lld binutils && rm -rf /var/lib/apt/lists/*
COPY --from=neo /bin/neoc /toolchain/neo/bin/neoc
COPY --from=neo /runtime /toolchain/neo/runtime
COPY --from=neo /stdlib /toolchain/neo/stdlib
COPY --from=neo /neo /VERSION /toolchain/neo/
ENV NEO_HOME=/toolchain/neo
WORKDIR /project
COPY neo neo
COPY neo.toml .neo-version ./
RUN test "$(./neo --version)" = "Neo $(cat .neo-version)"
COPY src src
COPY scripts scripts
RUN sh scripts/build-documents.sh
RUN for binary in build/zetadb build/zetadb-server; do test -z "$(nm -u "$binary")" && ! readelf -l "$binary" | grep -q INTERP && ! readelf -d "$binary" | grep -q NEEDED || exit 1; done
RUN mkdir /data && chmod 700 /data

FROM build AS test-tools
COPY tests tests
COPY bench/aggregate_fixtures.py bench/aggregate_fixtures.py
CMD ["sh", "tests/verify_linux.sh"]

FROM scratch AS release-cli
COPY --from=build /project/build/zetadb /zetadb
COPY --from=build --chown=65532:65532 /data /data
USER 65532:65532
VOLUME ["/data"]
ENTRYPOINT ["/zetadb", "/data"]
CMD ["/commands.json"]

FROM scratch AS release
COPY --from=build /project/build/zetadb-server /zetadb-server
COPY --from=build --chown=65532:65532 /data /data
ENV ZETADB_HOST=0.0.0.0
USER 65532:65532
VOLUME ["/data"]
EXPOSE 8080
ENTRYPOINT ["/zetadb-server", "/data", "8080"]
