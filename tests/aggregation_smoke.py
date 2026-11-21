#!/usr/bin/env python3
"""Independent document aggregation model, with optional differential checks against a second engine."""
import argparse,json,math,os,shlex,struct,subprocess,sys,tempfile
from pathlib import Path
from binary_audit import audit
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'bench'))
import aggregate_fixtures as fixtures
RUNNER=shlex.split(os.environ.get('NEO_RUNNER',''))

def compare(actual,expected):
    assert len(actual)==len(expected),(len(actual),len(expected))
    for a,b in zip(actual,expected):
        a=dict(a);b=dict(b);avg=a.pop('avg');want=b.pop('avg');assert a==b,(a,b)
        assert avg==want if avg is None or want is None else math.isclose(avg,want,abs_tol=1e-9,rel_tol=1e-12),(avg,want)

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--go-binary',type=Path);args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='zetadb-aggregation-test-') as t:
        root=Path(t);binary=root/'aggregate'
        subprocess.run([str(ROOT/'neo'),'build','src/aggregate_bench.neo','-o',str(binary)],cwd=ROOT,capture_output=True,text=True,check=True);audit(binary)
        for n in (0,1,41,1201):
            fixture=root/f'input-{n}';fixtures.generate(fixture,n);plans=fixtures.plans();queryfile=root/'queries.json';queryfile.write_text(json.dumps(plans));models=[fixtures.model(n,p) for p in plans]
            engines=[('zetaDB',RUNNER+[str(binary),str(n)])]
            if args.go_binary:engines.append(('Go',[str(args.go_binary.resolve()),'-n',str(n)]))
            for engine,command in engines:
                result=subprocess.run(command,env={**os.environ,'ZETADB_DIR':str(root/f'db-{n}-{engine}'),'ZETADB_FIXTURE':str(fixture),'ZETADB_QUERIES':str(queryfile),'NEO_THREADS':'1','GOMAXPROCS':'1'},capture_output=True,text=True,check=True,timeout=120)
                rows=[json.loads(l) for l in result.stdout.splitlines()];assert len(rows)==len(plans)
                for row,plan,model in zip(rows,plans,models):
                    assert row['phase']==plan['phase'] and row['status']==0 and row['repeats']==plan['repeats'];compare(row['rows'] or [],model)
        print('PASS 32 independent-model queries: empty/single/many rows, rotated document fields, missing/null integers, negative sums, 65/4097 groups, filters, updates/deletes, close/reopen'+(' against the second engine too' if args.go_binary else ''),flush=True)
        # Failures must return no partial result; these exceed the documented
        # narrow numeric API, while Go additionally supports wider numeric types.
        for label,values,maxgroups,group,want in [('overflow',[fixtures.encode({'amount':(1<<63)-1}),fixtures.encode({'amount':1})],8,'',34),('underflow',[fixtures.encode({'amount':-(1<<63)}),fixtures.encode({'amount':-1})],8,'',34),('malformed',[b'\xff'],8,'',22),('limit',[fixtures.encode({'amount':i,'g':i}) for i in range(10)],2,'g',27)]:
            fixture=root/'error-input'
            with fixture.open('wb') as f:
                for i,value in enumerate(values):f.write(struct.pack('<I',len(value))+i.to_bytes(8,'big')+value)
            plan=fixtures.plans()[0];plan.update(group=group,max_groups=maxgroups,repeats=1);queryfile=root/'error-query';queryfile.write_text(json.dumps([plan]))
            result=subprocess.run(RUNNER+[str(binary),str(len(values))],env={**os.environ,'ZETADB_DIR':str(root/label),'ZETADB_FIXTURE':str(fixture),'ZETADB_QUERIES':str(queryfile),'NEO_THREADS':'1'},capture_output=True,text=True,check=True,timeout=60)
            row=json.loads(result.stdout);assert row['status']==want and row['rows']==[],(label,row)
        life=root/'lifetimes';subprocess.run([str(ROOT/'neo'),'build','tests/fixtures/aggregate_lifetimes.neo','-o',str(life)],cwd=ROOT,capture_output=True,text=True,check=True);audit(life)
        result=subprocess.run(RUNNER+[str(life)],env={**os.environ,'ZETADB_DIR':str(root/'lifetimes-db')},capture_output=True,text=True,check=True);assert result.stdout.strip()=='0',result
        print('PASS overflow/underflow/malformed-document/group-limit rejection without partial results; owning aggregates survive database close',flush=True)
    print('AGGREGATION VERIFICATION PASS',flush=True)

if __name__=='__main__':main()
