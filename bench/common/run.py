#!/usr/bin/env python3
"""The native document workflow vs SQLite, PostgreSQL and MongoDB.

Every engine runs on the same single CPU (servers included), with synchronous
durable commits and a fresh database per trial; trial 0 is a warm-up. The native
engine's answers are checked here against the model in workflow.py; the others are
checked inside the Go driver (totals before and after updates, every change
event and final document) before their timings print. Disk is measured after each
timed run; memory in separate, untimed runs (see disk() and memory()).

  python3 bench/common/run.py --native build/zetadb --common bench/common/common \
      --rows 1000 10000 --rounds 5 --cpu 1 --out build/common-bench
"""
import argparse, hashlib, json, os, platform, shutil, statistics, subprocess, sys, tempfile, time, uuid
from contextlib import contextmanager
from pathlib import Path

from workflow import fixtures

HERE = Path(__file__).resolve().parent
PHASES = ("create_collection", "define_fields", "ingest", "source_aggregate", "create_computed",
          "maintained_aggregate", "replace_10_percent", "updated_maintained_aggregate", "watch", "checkpoint")


# Output goes to a memory-backed file read after the clock stops, so no engine's
# time includes a pipe reader keeping up with it (the native CLI prints every
# change event; the Go driver checks them in memory and prints only timings).
SHM = "/dev/shm" if os.path.isdir("/dev/shm") else None


@contextmanager
def timed_responses(cmd, cpu):
    with tempfile.TemporaryFile(dir=SHM) as out:
        started = time.monotonic_ns()
        r = subprocess.run(["taskset", "-c", str(cpu), *cmd], stdout=out, stderr=subprocess.PIPE, text=True, timeout=600)
        elapsed = (time.monotonic_ns() - started) / 1e6
        if r.returncode:
            out.seek(max(0, out.tell() - 1500))
            raise AssertionError((cmd, r.returncode, out.read().decode(errors="replace"), r.stderr[-1500:]))
        out.seek(0)
        yield elapsed, (json.loads(line) for line in out)


def timed(cmd, cpu):
    with timed_responses(cmd, cpu) as (elapsed, rows):
        return elapsed, list(rows)


def prepare_server(engine, fresh=False):
    control = os.environ.get("ZETA_BENCH_SERVER_CONTROL")
    if control:
        subprocess.run([control, engine, *(["fresh"] if fresh else [])], check=True)

def save_trials(path, samples):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(samples))
    temporary.replace(path)


def postgres_target(database):
    socket = os.environ.get("ZETA_POSTGRES_SOCKET", "/var/run/postgresql")
    port = os.environ.get("ZETA_POSTGRES_PORT", "5432")
    return f"postgres:///{database}?host={socket}&port={port}&user=postgres"


def psql(sql):
    command = (["psql", postgres_target("postgres")] if "ZETA_POSTGRES_SOCKET" in os.environ
               else ["sudo", "-u", "postgres", "psql"])
    return subprocess.run([*command, "-X", "-v", "ON_ERROR_STOP=1", "-qAtc", sql],
                          check=True, capture_output=True, text=True).stdout.strip()


def mongo_target(database):
    endpoint = os.environ.get("ZETA_MONGO_ENDPOINT", "127.0.0.1:27017")
    return f"mongodb://{endpoint}/{database}?replicaSet=rs0&directConnection=true"


def mongo_eval(tag, script):
    return subprocess.run(["mongosh", "--quiet", mongo_target(tag), "--eval", script],
                          check=True, capture_output=True, text=True).stdout.strip()


def disk(engine, db_dir, tag):
    """Bytes the database occupies after the workflow: (allocated, apparent).

    File engines: every file in their directory (allocated = blocks, as du counts).
    PostgreSQL: the database's growth over an empty one (template1), as pg_database_size.
    MongoDB: storageSize + indexSize of the database, as db.stats reports them."""
    if engine == "postgres":
        size = int(psql(f"SELECT pg_database_size('{tag}') - pg_database_size('template1')")); return size, size
    if engine == "mongo":
        size = int(mongo_eval(tag, "const s = db.stats(); print(s.storageSize + s.indexSize)")); return size, size
    files = [f.stat() for f in db_dir.rglob("*") if f.is_file()]
    return sum(f.st_blocks * 512 for f in files), sum(f.st_size for f in files)


def pss_kib(pids):
    total = 0
    for pid in pids:
        try:
            total += next(int(l.split()[1]) for l in open(f"/proc/{pid}/smaps_rollup") if l.startswith("Pss:"))
        except (OSError, StopIteration, ValueError):
            pass
    return total


def server_pids(engine):
    name = {"postgres": "postgres", "mongo": "mongod"}.get(engine)
    if name is None:
        return []
    out = []
    for d in os.listdir("/proc"):
        try:
            if d.isdigit() and open(f"/proc/{d}/comm").read().strip() == name: out.append(int(d))
        except OSError:
            pass
    return out


def memory(cmd, engine, cpu):
    """Peak memory of a run, in KiB: the engine process's own peak RSS, plus the largest
    PSS seen across the engine's server processes while it ran. GNU time reports the
    peak; it forks the engine from a small process, because a child forked straight
    from this harness would inherit the harness's (much larger) peak RSS."""
    with tempfile.NamedTemporaryFile(dir=SHM, mode="r") as peak:
        proc = subprocess.Popen(["/usr/bin/time", "-f", "%M", "-o", peak.name, "taskset", "-c", str(cpu), *cmd],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        server_peak = 0
        while proc.poll() is None:
            server_peak = max(server_peak, pss_kib(server_pids(engine)))
            time.sleep(0.004)
        if proc.returncode:
            raise AssertionError((cmd, proc.returncode))
        client = int(peak.read().split()[-1])
    return client, server_peak


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--native", type=Path, required=True); a.add_argument("--common", type=Path, required=True)
    a.add_argument("--name", default="Native"); a.add_argument("--rows", type=int, nargs="+", default=[1000, 10000])
    a.add_argument("--rounds", type=int, default=5); a.add_argument("--cpu", type=int, default=1)
    a.add_argument("--engines", nargs="+", choices=["native", "sqlite", "postgres", "mongo"],
                   default=["native", "sqlite", "postgres", "mongo"])
    a.add_argument("--memory-rounds", type=int, default=3)
    a.add_argument("--memory-only", action="store_true", help="skip the timed trials; write memory.json only")
    a.add_argument("--resume", action="store_true", help="reuse verified trials from the same output directory")
    a.add_argument("--out", type=Path, required=True)
    args = a.parse_args()
    if not sys.platform.startswith("linux"):
        a.error("benchmark timings require native Linux")
    if any(n < 1 for n in args.rows) or args.rounds < 1 or args.memory_rounds < 1:
        a.error("rows, rounds and memory-rounds must be positive")
    if args.cpu not in os.sched_getaffinity(0):
        a.error("--cpu must be in this process's CPU affinity")
    args.native = args.native.resolve(); args.common = args.common.resolve()
    args.out.mkdir(parents=True, exist_ok=True)
    metadata = {"platform": platform.uname()._asdict(),
                "environment": {key: os.environ.get(key) for key in ("GOMAXPROCS", "GOGC", "GOMEMLIMIT", "NEO_THREADS")},
                "engines": args.engines, "rows": args.rows, "rounds": args.rounds,
                "phase_order": list(PHASES), "memory_only": args.memory_only,
                "memory_rounds": args.memory_rounds, "cpu": args.cpu,
                "binaries": {name: {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                             for name, path in (("native", args.native), ("common", args.common))},
                "driver_sources": {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                   for p in HERE.iterdir() if p.suffix == ".go" or p.name in ("go.mod", "go.sum", "run.py")}}
    meta_file = args.out / "metadata.json"
    timed_progress = args.out / "timed-progress.json"
    memory_progress = args.out / "memory-progress.json"
    if args.resume and meta_file.exists():
        assert json.loads(meta_file.read_text()) == metadata, "benchmark inputs changed"
    else:
        meta_file.write_text(json.dumps(metadata, indent=2))
    records = json.loads(timed_progress.read_text()) if args.resume and timed_progress.exists() else []
    memory_records = json.loads(memory_progress.read_text()) if args.resume and memory_progress.exists() else []
    timed_done = {(row["rows"], row["engine"], row["trial"]) for row in records}
    memory_done = {(row["rows"], row["engine"], row["trial"]) for row in memory_records}
    assert len(timed_done) == len(records) and len(memory_done) == len(memory_records), "duplicate saved trial"
    for count in args.rows:
        commands, initial, final, model = fixtures(count)
        work = Path(tempfile.mkdtemp(prefix="docbench-"))
        command_file = work / "commands.json"
        with command_file.open("w") as output:
            json.dump(commands, output)
        reopen_file = work / "reopen.json"; reopen_file.write_text(json.dumps([commands[3], commands[7]]))
        expected_events = commands[8]["expected_events"]
        del commands
        for trial in range(0 if args.memory_only else args.rounds + 1):
            order = args.engines if trial % 2 == 0 else args.engines[::-1]
            for engine in order:
                if (count, engine, trial) in timed_done:
                    continue
                prepare_server(engine, fresh=engine == "mongo")
                tag = f"t{uuid.uuid4().hex[:10]}"
                db_dir = work / tag; db_dir.mkdir()
                if engine == "native":
                    whole, rows = timed([str(args.native), str(db_dir / "db"), str(command_file)], args.cpu)
                    assert len(rows) == len(PHASES) and all(r["status"] == 0 for r in rows), rows[:3]
                    assert rows[3]["value"] == initial and rows[5]["value"] == initial and rows[7]["value"] == final
                    events = [e for e in rows[8]["value"] if e.get("key") is not None]
                    assert len(events) == expected_events, len(events)
                    latest = {e["key"]: e.get("after", e.get("document")) for e in events}
                    assert latest == {key: {**value, "total": value["qty"] * value["price"]}
                                      for key, value in model.items()}, "native watch document model"
                    reopen_ms, reopened = timed([str(args.native), str(db_dir / "db"), str(reopen_file)], args.cpu)
                    assert len(reopened) == 2 and all(r["status"] == 0 and r["value"] == final for r in reopened)
                    phases = [r["elapsed_ns"] / 1e6 for r in rows]
                    del rows, events, latest
                    allocated, apparent = disk(engine, db_dir, tag)
                else:
                    if engine == "sqlite":
                        target = str(db_dir)
                    elif engine == "postgres":
                        psql(f"CREATE DATABASE {tag}"); target = postgres_target(tag)
                    else:
                        target = mongo_target(tag)
                    try:
                        whole, rows = timed([str(args.common), engine, target, str(count)], args.cpu)
                        reopen_ms, reopened = timed([str(args.common), engine, target, str(count), "reopen"], args.cpu)
                        assert len(reopened) == 2 and all(r["status"] == 0 for r in reopened)
                        allocated, apparent = disk(engine, db_dir, tag)
                    finally:
                        if engine == "postgres":
                            psql(f"DROP DATABASE {tag}")
                        elif engine == "mongo":
                            mongo_eval(tag, "db.dropDatabase()")
                    assert len(rows) == len(PHASES)
                    phases = [r["elapsed_ns"] / 1e6 for r in rows]
                shutil.rmtree(db_dir, ignore_errors=True)
                records.append({"engine": engine, "rows": count, "trial": trial, "warmup": trial == 0,
                                "whole_ms": whole, "reopen_ms": reopen_ms, "phases_ms": phases,
                                "disk_bytes": allocated, "disk_apparent_bytes": apparent})
                save_trials(timed_progress, records)
                print(f"{engine:9} {count:6} t{trial} whole {whole:9.2f} ms  reopen {reopen_ms:7.2f} ms", flush=True)
        for engine in args.engines:
            for trial in range(args.memory_rounds):
                if (count, engine, trial) in memory_done:
                    continue
                prepare_server(engine, fresh=engine == "mongo")
                tag = f"m{uuid.uuid4().hex[:10]}"
                db_dir = work / tag; db_dir.mkdir()
                if engine == "native":
                    cmd = [str(args.native), str(db_dir / "db"), str(command_file)]
                elif engine == "sqlite":
                    cmd = [str(args.common), engine, str(db_dir), str(count)]
                elif engine == "postgres":
                    psql(f"CREATE DATABASE {tag}"); cmd = [str(args.common), engine, postgres_target(tag), str(count)]
                else:
                    cmd = [str(args.common), engine, mongo_target(tag), str(count)]
                try:
                    idle = pss_kib(server_pids(engine))
                    client, server = memory(cmd, engine, args.cpu)
                finally:
                    if engine == "postgres":
                        psql(f"DROP DATABASE {tag}")
                    elif engine == "mongo":
                        mongo_eval(tag, "db.dropDatabase()")
                shutil.rmtree(db_dir, ignore_errors=True)
                memory_records.append({"engine": engine, "rows": count, "trial": trial, "client_kib": client,
                                       "server_kib": server, "server_idle_kib": idle})
                save_trials(memory_progress, memory_records)
                print(f"{engine:9} {count:6} m{trial} client {client/1024:7.1f} MiB  server {server/1024:7.1f} MiB (idle {idle/1024:.1f})", flush=True)
        shutil.rmtree(work, ignore_errors=True)
        prepare_server("native")
    if args.common.exists():
        # The Go driver's own floor: its runtime started and exited with no database work.
        floor = [memory([str(args.common), "baseline", "-", "0"], "sqlite", args.cpu)[0] for _ in range(3)]
        memory_records.append({"engine": "go-driver-floor", "rows": 0, "trial": 0, "client_kib": statistics.median(floor), "server_kib": 0, "server_idle_kib": 0})
    (args.out / "memory.json").write_text(json.dumps(memory_records, indent=2))
    if args.memory_only:
        for m in memory_records:
            print(json.dumps(m))
        return
    (args.out / "samples.json").write_text(json.dumps(records, indent=2))
    summary = []
    for count in args.rows:
        for engine in args.engines:
            v = [r for r in records if r["rows"] == count and r["engine"] == engine and not r["warmup"]]
            summary.append({"rows": count, "engine": engine, "whole_ms": statistics.median(r["whole_ms"] for r in v),
                            "reopen_ms": statistics.median(r["reopen_ms"] for r in v),
                            "disk_bytes": statistics.median(r["disk_bytes"] for r in v),
                            "disk_apparent_bytes": statistics.median(r["disk_apparent_bytes"] for r in v),
                            "memory_kib": statistics.median(m["client_kib"] + m["server_kib"] for m in memory_records if m["rows"] == count and m["engine"] == engine),
                            "client_kib": statistics.median(m["client_kib"] for m in memory_records if m["rows"] == count and m["engine"] == engine),
                            "phases_ms": dict(zip(PHASES, [statistics.median(r["phases_ms"][i] for r in v) for i in range(len(PHASES))]))})
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2))
    for s in summary:
        p = s["phases_ms"]
        print(f"{s['rows']:6} {s['engine']:9} whole {s['whole_ms']:9.2f}  reopen {s['reopen_ms']:7.2f}  "
              f"memory {s['memory_kib']/1024:7.1f} MiB  disk {s['disk_bytes']/1e6:7.2f} MB ({s['disk_apparent_bytes']/1e6:.2f} apparent)  ingest {p['ingest']:8.2f}  "
              f"src-agg {p['source_aggregate']:7.3f}  maint {p['maintained_aggregate']:7.3f}  replace {p['replace_10_percent']:7.2f}  "
              f"watch {p['watch']:8.2f}  ckpt {p['checkpoint']:7.2f}")


if __name__ == "__main__":
    main()
