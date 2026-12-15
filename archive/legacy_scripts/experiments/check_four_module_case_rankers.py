"""Fixed-weight and task-weighted case ranking on identical visible engineering features."""
from pathlib import Path
import json
import yaml

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.four_module import EvidenceRunner, visible_request, append_jsonl
from pavement_knowledge.evaluation.research_support import read_jsonl
from pavement_knowledge.retrieval.case_rankers import run_case_ranker
from pavement_knowledge.retrieval.text import semantic_text


def run():
    root=find_project_root();out=root/'results/research/four_module_evaluation'
    dest=out/'formal/case_ranker_runs.jsonl'
    done={(r['id'],r['method']) for r in read_jsonl(dest)} if dest.exists() else set()
    runner=EvidenceRunner(root,out)
    profiles=yaml.safe_load((root/'configs/research/protocol.yaml').read_text())['case_retrieval_p13']['task_profiles']
    try:
        for q in read_jsonl(root/'data/benchmark/four_modules_v2/answerer/formal.jsonl'):
            req=visible_request(q['question'],runner.engine.routes,runner.engine.taxonomy,runner.engine.concepts)
            if not req['needs_cases'] or req['strict']:continue
            _,_,data=runner.facts(req)
            features=dict(req['public_features'])
            rows=[r for r in data['inspection_history'] if r['source_table_type']=='PQI']
            if rows:
                row=max(rows,key=lambda r:r['evaluation_year']);raw=runner.source(row['source_record_id'])['raw']
                features.update({'pre_pavement_type':row['pavement_type'],
                    'pre_structure_category':{'路基':'subgrade','桥梁':'bridge','隧道':'tunnel'}.get(raw.get('构造物'),'unknown'),
                    **{'pre_'+k:row.get(k) for k in ('pci_standard','rqi','rdi','sri')},
                    'pre_distress_observation_status':row['distress_observation_status']})
                if data['structures']:features['pre_base_category']=data['structures'][0].get('base_category')
                ids={i['inspection_id'] for i in data['inspection_history'] if i['evaluation_year']==row['evaluation_year']}
                features['pre_distress_items']=[{k:r.get(k) for k in ('distress_code','severity','unit','measured_value','is_patch_trace')}
                    for r in data['distress'] if r['inspection_id'] in ids]
            phrase=semantic_text(features)
            if phrase not in runner.engine.index.semantic:runner.engine.index.semantic[phrase]=runner.engine.index.vector(phrase)
            query={'retrospective_pre_state_features':features,'decision_time_retrieval_features':{}}
            for method in ('E3-5','E3-6','E3-7'):
                if (q['id'],method) in done:continue
                hits,skipped,profile=run_case_ranker(method,query,list(runner.engine.cases.values()),runner.settings,
                    profiles,runner.engine.index.semantic,query_text=q['question'],limit=10)
                append_jsonl(dest,{'id':q['id'],'method':method,'query_features':features,'candidates':hits,
                                  'filter_counts':skipped,'task_profile':profile})
            print('rankers',q['id'],flush=True)
    finally:runner.close()

if __name__=='__main__':run()
