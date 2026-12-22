#!/usr/bin/env python3
"""One small durable commit at a time, and reopening, as the database grows.

  python3 bench/common/small_commits.py BINARY... [--rows 1000 10000] [--cpu 1] [--directory DIR]

For each size it loads the rows in one batch, then times 100 single inserts,
replacements and deletes and takes the median, and the time to open the database
again and count its rows. It does so without an index, with one index, and with
a maintained total per region. SQLite (Python's sqlite3 module, WAL,
synchronous=FULL, a prepared statement per change) runs the same changes, with
triggers keeping the total. ZetaDB's reopen time includes starting its process;
SQLite's does not. DIR should be on the disk to measure, not in memory."""
import argparse, json, os, pathlib, shutil, sqlite3, statistics, subprocess, tempfile, time

COMMITS = 100
TOTAL = [{"$group": {"_id": "$region", "n": {"$count": {}}, "sum": {"$sum": "$amount"}}}]
TRIGGERS = """
create table totals(region integer primary key, n int, s int);
create trigger a after insert on orders begin insert into totals values(new.region,1,new.amount) on conflict(region) do update set n=n+1,s=s+new.amount; end;
create trigger d after delete on orders begin update totals set n=n-1,s=s-old.amount where region=old.region; end;
create trigger u after update on orders begin update totals set n=n-1,s=s-old.amount where region=old.region;
  insert into totals values(new.region,1,new.amount) on conflict(region) do update set n=n+1,s=s+new.amount; end;"""

def document(i):
    return {"id": i, "region": i % 25, "customer": i * 7919 % 5000, "amount": i % 997, "name": f"customer {i % 5000}"}

def zeta(binary, work, kind, n, cpu):
    def run(commands):
        source = work / "commands.json"; source.write_text(json.dumps(commands)); started = time.monotonic()
        done = subprocess.run(["taskset", "-c", str(cpu)] * (cpu is not None) + [binary, str(work / "db"), str(source)], capture_output=True, text=True)
        elapsed = (time.monotonic() - started) * 1e3
        rows = [json.loads(line) for line in done.stdout.splitlines()]
        assert done.returncode == 0 and all(row["status"] == 0 for row in rows), (done.stderr[-300:], [r for r in rows if r["status"]][:2])
        return rows, elapsed
    c = {"collection": "orders", "benchmark": True}
    setup = [{"op": "create_collection", **c}]
    if kind == "indexed": setup.append({"op": "create_index", **c, "name": "c", "fields": {"customer": 1}})
    if kind == "maintained": setup.append({"op": "create_computed", "collection": "totals", "source": "orders", "pipeline": TOTAL})
    setup.append({"op": "batch", **c, "operations": [{"op": "insert", "collection": "orders", "key": f"k{i}", "document": document(i)} for i in range(n)]})
    out = [run(setup)[0][-1]["elapsed_ns"] / 1e6]
    for op, first in (("insert", n), ("upsert", 0), ("delete", 200)):
        rows = run([{"op": op, **c, "key": f"k{first + i}", **({} if op == "delete" else {"document": document(first + i + 1)})} for i in range(COMMITS)])[0]
        out.append(statistics.median(row["elapsed_ns"] for row in rows) / 1e3)
    counted = run([{"op": "count", **c}, {"op": "verify"}])[0]
    assert counted[0]["value"] == n, counted
    return out + [min(run([{"op": "count", **c}])[1] for _ in range(3))]

def sqlite(work, kind, n):
    path = work / "sqlite.db"
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("pragma journal_mode=wal"); db.execute("pragma synchronous=full")
    db.execute("create table orders(key text primary key, doc text, customer int, region int, amount int)")
    if kind == "indexed": db.execute("create index i on orders(customer)")
    if kind == "maintained": db.executescript(TRIGGERS)
    def row(key, i):
        d = document(i); return f"k{key}", json.dumps(d), d["customer"], d["region"], d["amount"]
    started = time.monotonic(); db.execute("begin"); db.executemany("insert into orders values(?,?,?,?,?)", (row(i, i) for i in range(n))); db.execute("commit")
    out = [(time.monotonic() - started) * 1e3]
    for statement, first in (("insert into orders values(?,?,?,?,?)", n), ("update orders set doc=?2,customer=?3,region=?4,amount=?5 where key=?1", 0), ("delete from orders where key=?1", 200)):
        times = []
        for i in range(COMMITS):
            values = row(first + i, first + i + 1); values = values[:1] if statement.startswith("delete") else values
            began = time.monotonic_ns(); db.execute(statement, values); times.append(time.monotonic_ns() - began)
        out.append(statistics.median(times) / 1e3)
    db.close(); started = time.monotonic(); db = sqlite3.connect(path)
    assert db.execute("select count(*) from orders").fetchone()[0] == n
    out.append((time.monotonic() - started) * 1e3); db.close(); return out

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("binary", nargs="+"); p.add_argument("--rows", nargs="+", type=int, default=[1000, 10000])
    p.add_argument("--cpu", type=int); p.add_argument("--directory")
    a = p.parse_args()
    if a.cpu is not None: os.sched_setaffinity(0, {a.cpu})
    print(f"{'':28}{'rows':>8}{'load ms':>10}{'insert us':>11}{'replace us':>11}{'delete us':>11}{'reopen ms':>11}")
    for n in a.rows:
        for kind in ("plain", "indexed", "maintained"):
            for name in a.binary + ["sqlite"]:
                work = pathlib.Path(tempfile.mkdtemp(prefix="small-commits-", dir=a.directory))
                try: load, insert, replace, delete, reopen = sqlite(work, kind, n) if name == "sqlite" else zeta(name, work, kind, n, a.cpu)
                finally: shutil.rmtree(work)
                print(f"{pathlib.Path(name).name[:16] + ' ' + kind:28}{n:8}{load:10.1f}{insert:11.0f}{replace:11.0f}{delete:11.0f}{reopen:11.1f}", flush=True)

if __name__ == "__main__": main()
