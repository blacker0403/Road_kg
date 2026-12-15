"""Compare simple stake/year lookup with frozen semantic evidence on T3 source rows."""
from pathlib import Path
import json
import duckdb
from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.research_support import read_jsonl, write_json, write_jsonl


def run():
    root=find_project_root();out=root/'results/research/four_module_evaluation'
    questions={q['id']:q for q in read_jsonl(root/'data/benchmark/four_modules_v2/reviewer/cases.jsonl') if q['task']=='T3'}
    contexts=[c for c in read_jsonl(out/'formal/contexts.jsonl') if c['method']=='D' and c['id'] in questions]
    db=duckdb.connect(str(root/'databases/pavement_knowledge.duckdb'),read_only=True)
    results=[]
    try:
        for ctx in contexts:
            q=questions[ctx['id']];request=ctx['request'];p=request['parsed']
            expected={r['源记录'] for r in q['source_rows']}
            route=p['route_ids'][0];start=min(p['stakes']);years=p['years']
            simple={r[0] for r in db.execute('''select source_record_id from inspections
                where route_id=? and start_stake_m=? and (not ? or evaluation_year in (select unnest(?::BIGINT[])))''',
                [route,start,bool(years),years]).fetchall()}
            simple|={r[0] for r in db.execute('select source_record_id from pavement_structures where route_id=? and start_stake_m=?',[route,start]).fetchall()}
            semantic={c.get('source_id') for c in ctx['cards'] if c['module']==1}
            for method,returned in [('stake_year_only',simple),('semantic_delivered',semantic)]:
                results.append({'id':q['id'],'group':q['group'],'method':method,'expected':sorted(expected),
                                'returned':sorted(x for x in returned if x),'hits':len(expected&returned),
                                'reference_sources':len(expected),'source_recall':len(expected&returned)/len(expected),
                                'extra_unjudged':len(returned-expected),
                                'scope':'registered raw source row coverage; extra unjudged rows are not assumed false'})
    finally:db.close()
    write_jsonl(out/'alignment_source_checks.jsonl',results)
    summary={m:{'questions':len(rs),'hits':sum(r['hits'] for r in rs),'reference_sources':sum(r['reference_sources'] for r in rs),
                'macro_source_recall':sum(r['source_recall'] for r in rs)/len(rs)}
             for m in ['stake_year_only','semantic_delivered'] if (rs:=[r for r in results if r['method']==m])}
    write_json(out/'alignment_source_summary.json',summary)
    print(json.dumps(summary,ensure_ascii=False))

if __name__=='__main__':run()
