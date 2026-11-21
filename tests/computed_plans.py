#!/usr/bin/env python3
"""Differential prepared expressions plus independent exact arithmetic answers."""
import json, random, subprocess, tempfile
from pathlib import Path
from documents_smoke import build, ENV

def main():
    binary=build('tests/fixtures/computed_plans.neo','computed-plans')
    cases=[]
    rng=random.Random(19287)
    values=[0,1,-1,2**53+1,2**63-1,-2**63]+[rng.randrange(-100000,100000) for _ in range(20)]
    for op in ['$add','$subtract','$multiply','$divide']:
        for a in values:
            for b in values[:6]:
                cases.append({'row':{'a':a,'b':b},'schema':{'result':{op:['$a','$b']}}})
    cases += [
        {'row':{'a':3,'b':7},'schema':{'second':{'$add':['$first',1]},'first':{'$multiply':['$a','$b']}}},
        {'row':{'inner':{'a':5},'text':'HéLLo'},'schema':{'x':{'$add':['$inner.a',4]},'label':{'$lower':'$text'}}},
        {'row':{},'schema':{'a':{'$literal':{'a':[1,None,True]}}}},
        {'row':{'a':None},'schema':{'result':{'$ifNull':['$a','default']}}},
        {'row':{'a':2},'schema':{'result':{'$multiply':['$missing',3]}}},
        {'row':{'a':1.5},'schema':{'result':{'$add':['$a',3]}}},
        {'row':{},'schema':{'a':'$b','b':'$a'}},
        {'row':{},'schema':{'a':{'$unknown':[]}}},
        {'row':{'x':'abc'},'schema':{'a':{'$concat':['$x',' def']}}},
        {'row':{'':3},'schema':{'a':{'$add':['$',4]}}},
    ]
    for _ in range(350):
        a,b=rng.randrange(-100000,100000),rng.randrange(-100000,100000)
        row={'a':a,'b':b,'result':rng.choice([None,False,'old',{'nested':[1,2]}]),'first':1,'second':'old','label':'\x00"\\é😀'}
        if rng.randrange(2):row.pop('result')
        if rng.randrange(2):row.pop('first')
        if rng.randrange(2):row.pop('second')
        row=dict(rng.sample(list(row.items()),len(row)))
        schema={'second':{'$add':['$first',b]},'result':{'$multiply':['$a','$b']},'first':{'$subtract':['$a',b]}}
        if rng.randrange(2):schema['é😀']={'$add':['$second',1]}
        cases.append({'row':row,'schema':schema})
    with tempfile.TemporaryDirectory(prefix='zetadb-computed-plans-') as folder:
        source=Path(folder)/'cases.json';source.write_text(json.dumps(cases))
        run=subprocess.run([str(binary),str(source)],capture_output=True,text=True,env=ENV,check=True)
        results=[json.loads(line) for line in run.stdout.splitlines()]
        assert len(results)==len(cases)
        for case,result in zip(cases,results):
            assert result['status']==result['oldStatus'] and (result['status']!=0 or result['value']==result['old']),(case,result)
            expr=case['schema'].get('result',{})
            if isinstance(expr,dict) and next(iter(expr),'') in ['$add','$subtract','$multiply'] and set(case['row'])=={'a','b'}:
                a,b=case['row']['a'],case['row']['b'];op=next(iter(expr))
                expected=a+b if op=='$add' else a-b if op=='$subtract' else a*b
                if -(2**63)<=expected<2**63:assert result['status']==0 and result['value']['result']==expected,(case,result)
                else:assert result['status']==34,(case,result)
    print('PASS',len(cases),'prepared/interpreted computed cases, dependencies, fallback, exact i64 arithmetic and errors',flush=True)
if __name__=='__main__':main()
