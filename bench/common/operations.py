#!/usr/bin/env python3
"""Matched embedded reads, queries and deletes; complete results checked outside timing."""
import argparse
import hashlib
import json
import math
import os
import platform
import random
import statistics
import tempfile
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from run import mongo_eval, mongo_target, postgres_target, prepare_server, psql, timed, timed_responses

HERE = Path(__file__).resolve().parent
ENGINES = ("native", "sqlite")
PHASES = ("key_hit", "key_miss", "bulk_read", "filtered_scan", "index_hit", "index_miss", "delete_batch")
UNCHECKED = object()  # Write result envelopes differ; persisted state is checked after reopen.


@dataclass
class Step:
    command: dict
    expected: object = UNCHECKED
    status: int = 0
    phase: str | None = None
    items: int = 0


def fixture(count, lookups):
    rng = random.Random(742_193 + count)
    key = lambda i: f"k{i:08d}"
    sku = lambda i: f"sku-{i:08d}"
    docs = {key(i): {"sku": sku(i), "customer": i % 8, "qty": i % 17, "name": f"user{i}"} for i in range(count)}
    hits = rng.sample(range(count), min(lookups, count))
    misses = rng.sample(range(count, count + len(hits)), len(hits))
    deleted = rng.sample(range(count), max(1, count // 10))

    def cmd(op, **args):
        return {"op": op, "collection": "orders", **args}

    def get(i, phase=None):
        value = docs.get(key(i))
        return Step(cmd("get", key=key(i)), value, 0 if value is not None else 404, phase, 1)

    def find(values, filter=None, indexed=False, phase=None, items=None):
        records = [{"key": k, "document": v} for k, v in sorted(values.items())]
        return Step(cmd("find", filter=filter or {}, limit=1 if indexed else count, requireIndex=indexed),
                    records, phase=phase, items=len(records) if items is None else items)

    def lookup(i, phase=None, missing=False):
        values = {key(i): docs[key(i)]} if key(i) in docs and not missing else {}
        return find(values, {"sku": sku(i)}, True, phase, items=1)

    def filtered(customer, phase=None):
        values = {k: v for k, v in docs.items() if v["customer"] == customer and v["qty"] >= 14}
        return find(values, {"customer": customer, "qty": {"$gte": 14}}, phase=phase)

    steps = [Step(cmd("create_collection")), Step(cmd("batch", operations=[cmd("upsert", key=k, document=v) for k, v in docs.items()]))]
    # Untimed warm-up covers the read shapes and prepares SQLite statements.
    steps += [find(docs), get(hits[0]), get(misses[0]), filtered(0)]
    steps += [get(i, "key_hit") for i in hits] + [get(i, "key_miss") for i in misses]
    steps += [find(docs, phase="bulk_read")]
    steps += [filtered(customer, "filtered_scan") for customer in range(8)]
    steps += [Step(cmd("create_index", name="by_sku", fields={"sku": 1}, unique=True)), lookup(hits[0]), lookup(misses[0])]
    steps += [lookup(i, "index_hit") for i in hits] + [lookup(i, "index_miss") for i in misses]
    steps += [Step(cmd("batch", operations=[cmd("delete", key=key(i)) for i in deleted]), phase="delete_batch", items=len(deleted)),
              Step(cmd("checkpoint"))]
    deleted_keys = {key(i) for i in deleted}
    survivors = {k: v for k, v in docs.items() if k not in deleted_keys}
    verify = [find(survivors)]
    verify += [Step(cmd("get", key=key(i)), None, 404) for i in deleted]
    verify += [lookup(i, missing=True) for i in deleted]
    verify += [lookup(int(k[1:])) for k in list(survivors)[:16]]
    return steps, verify


def commands(steps):
    return [dict(step.command, benchmark=step.phase is not None) for step in steps]


def validate(steps, rows):
    latencies = {phase: [] for phase in PHASES}
    for i, (step, row) in enumerate(zip(steps, rows, strict=True)):
        op = step.command["op"]
        assert row["status"] == step.status, (i, op, row)
        if op == "find":
            result = row["value"]
            assert result["records"] == step.expected and not result["hasMore"], (i, op, step.command)
            plan = result["plan"]
            if step.command["requireIndex"]:
                assert plan["index"] == "by_sku" and plan["access"] != "collection-scan", (i, plan)
            else:
                assert not plan["index"] and plan["access"] == "collection-scan", (i, plan)
        elif step.expected is not UNCHECKED:
            assert row["value"] == step.expected, (i, op, row)
        if step.phase:
            elapsed = row["elapsed_ns"]
            assert isinstance(elapsed, int) and elapsed > 0, (i, elapsed)
            latencies[step.phase].append(elapsed)
    return latencies


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@contextmanager
def operation_target(engine, directory):
    tag = "o" + uuid.uuid4().hex[:12]
    if engine == "postgres":
        psql(f"CREATE DATABASE {tag}")
        try:
            yield postgres_target(tag)
        finally:
            psql(f"DROP DATABASE {tag}")
    elif engine == "mongo":
        try:
            yield mongo_target(tag)
        finally:
            mongo_eval(tag, "db.dropDatabase()")
    else:
        yield str(directory)


def typed_reads(binaries, engine, target, seed, cases, cpu):
    if engine == "native":
        setup = [str(binaries["native"]), target]
        lookup = [str(binaries["native_typed"]), target]
    else:
        common = str(binaries["common"])
        setup = [common, "operations", engine, target]
        lookup = [common, "typed-reads", engine, target]
    _, seeded = timed(setup + [str(seed)], cpu)
    assert len(seeded) == 2 and all(r["status"] == 0 for r in seeded), seeded
    samples = {}
    for phase, (keys, steps) in cases.items():
        _, rows = timed(lookup + [str(keys), phase.removeprefix("key_")], cpu)
        expected = [{"status": s.status, "value": s.expected} for s in steps]
        assert len(rows) == 1 and rows[0]["results"] == expected, (engine, phase)
        elapsed = rows[0]["elapsed_ns"]
        assert isinstance(elapsed, int) and elapsed > 0, (engine, phase, elapsed)
        samples[phase] = [elapsed]
    return samples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, required=True)
    parser.add_argument("--common", type=Path, required=True)
    parser.add_argument("--native-typed", type=Path, help="typed_get.neo executable for batched primary key timing")
    parser.add_argument("--rows", type=int, nargs="+", default=[1000, 10000])
    parser.add_argument("--engines", nargs="+", choices=[*ENGINES, "postgres", "mongo"], default=ENGINES)
    parser.add_argument("--lookups", type=int, default=1000, help="maximum hits and misses per lookup phase")
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--cpu", type=int, default=1)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--resume", action="store_true", help="reuse verified trials from the same output directory")
    args = parser.parse_args()
    if platform.system() != "Linux" or args.cpu not in os.sched_getaffinity(0):
        parser.error("use Linux and select a CPU in the process's affinity")
    if args.lookups < 1 or args.rounds < 1 or any(n < 1 or n > 1000000 for n in args.rows):
        parser.error("lookups and rounds must be positive; row counts must be between 1 and 1000000")
    os.environ.update(GOMAXPROCS="1", NEO_THREADS="1")
    binaries = {name: path.resolve() for name, path in (("native", args.native), ("common", args.common))}
    if args.native_typed:
        binaries["native_typed"] = args.native_typed.resolve()
    inputs = {p.name: sha256(p) for p in HERE.iterdir() if p.suffix in (".go", ".py", ".neo") or p.name in ("go.mod", "go.sum")}
    metadata = {"platform": platform.uname()._asdict(), "cpu": args.cpu, "rounds": args.rounds, "rows": args.rows,
                "lookups": args.lookups, "threads": 1, "engines": list(args.engines), "sources": inputs,
                "primary_key_timing": "one interval over predecoded typed lookups" if args.native_typed else "one interval per command",
                "binaries": {k: {"path": str(p), "sha256": sha256(p)} for k, p in binaries.items()}}
    args.out.mkdir(parents=True, exist_ok=args.resume)
    meta_file = args.out / "metadata.json"
    progress = args.out / "progress.jsonl"
    if args.resume and meta_file.exists():
        assert json.loads(meta_file.read_text()) == metadata, "benchmark inputs changed"
    else:
        meta_file.write_text(json.dumps(metadata, indent=2))
    samples = [json.loads(line) for line in progress.read_text().splitlines()] if progress.exists() else []
    completed = {(sample["rows"], sample["trial"], sample["engine"]) for sample in samples}
    assert len(completed) == len(samples), "duplicate saved benchmark trial"
    summary = []
    for count in args.rows:
        steps, verify = fixture(count, args.lookups)
        phase_items = {phase: sum(s.items for s in steps if s.phase == phase) for phase in PHASES}
        with tempfile.TemporaryDirectory(prefix="zetadb-operations-") as directory:
            root = Path(directory)
            if args.native_typed:
                seed = root / "typed-seed.json"
                seed.write_text(json.dumps(commands(steps[:2])))
                typed_cases = {}
                for phase in ("key_hit", "key_miss"):
                    picked = [s for s in steps if s.phase == phase]
                    keys = root / f"typed-{phase}.json"
                    keys.write_text(json.dumps([s.command["key"] for s in picked]))
                    (args.out / f"typed-{phase}-{count}.json").write_text(keys.read_text())
                    typed_cases[phase] = (keys, picked)
            for name, program in (("operations", steps), ("verify", verify)):
                payload = json.dumps(commands(program))
                (root / f"{name}.json").write_text(payload)
                (args.out / f"{name}-{count}.json").write_text(payload)
            for trial in range(args.rounds + 1):
                offset = trial % len(args.engines)
                order = args.engines[offset:] + args.engines[:offset]
                for engine in order:
                    if (count, trial, engine) in completed:
                        continue
                    prepare_server(engine, fresh=engine == "mongo")
                    with tempfile.TemporaryDirectory(prefix=engine + "-", dir=root) as db_parent:
                        with operation_target(engine, Path(db_parent) / "db") as target:
                            base = [str(binaries["native"]), target] if engine == "native" else [str(binaries["common"]), "operations", engine, target]
                            with timed_responses(base + [str(root / "operations.json")], args.cpu) as (_, rows):
                                phases = validate(steps, rows)
                            with timed_responses(base + [str(root / "verify.json")], args.cpu) as (_, reopened):
                                validate(verify, reopened)
                        legacy_reads = {phase: phases[phase] for phase in ("key_hit", "key_miss")}
                        if args.native_typed:
                            if engine == "mongo" and count >= 1000000:
                                prepare_server(engine, fresh=True)
                            with operation_target(engine, Path(db_parent) / "typed-db") as target:
                                phases.update(typed_reads(binaries, engine, target, seed, typed_cases, args.cpu))
                    sample = {"rows": count, "trial": trial, "engine": engine, "warmup": trial == 0, "phase_ns": phases}
                    if args.native_typed:
                        sample["cli_key_reads_ns"] = legacy_reads
                    samples.append(sample)
                    checkpoint = progress.with_suffix(".tmp")
                    checkpoint.write_text("".join(json.dumps(row) + "\n" for row in samples))
                    checkpoint.replace(progress)
                    print(count, trial, engine, {k: round(sum(v) / 1e6, 3) for k, v in phases.items()}, flush=True)
        for engine in args.engines:
            measured = [s for s in samples if s["rows"] == count and s["engine"] == engine and not s["warmup"]]
            for phase in PHASES:
                trials = [s["phase_ns"][phase] for s in measured]
                merged = sorted(x for trial in trials for x in trial)
                batched = phase in ("key_hit", "key_miss") and bool(args.native_typed)
                unit = "batch" if batched else "request"
                summary.append({"rows": count, "engine": engine, "phase": phase,
                                "requests": phase_items[phase] if batched else len(trials[0]),
                                "items": phase_items[phase], "median_total_ms": statistics.median(map(sum, trials)) / 1e6,
                                f"p50_{unit}_us": statistics.median(merged) / 1e3,
                                f"p95_{unit}_us": merged[math.ceil(len(merged) * .95) - 1] / 1e3})
        prepare_server("native")
    assert all(sha256(HERE / name) == digest for name, digest in inputs.items()), "driver changed during measurement"
    assert all(sha256(path) == metadata["binaries"][name]["sha256"] for name, path in binaries.items()), "binary changed during measurement"
    (args.out / "samples.json").write_text(json.dumps(samples, indent=2))
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
