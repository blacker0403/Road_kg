"""Run frozen four-module contexts and local answers without exposing reviewer material."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import Counter
import json
import os
from pathlib import Path
import random
import shutil
from time import perf_counter

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.four_module import (
    METHODS, ANSWER_PROMPT, EvidenceRunner, append_jsonl, canonical, fingerprint, model_chat,
)
from pavement_knowledge.evaluation.research_support import read_jsonl, write_json, write_jsonl, sha256_file

ROOT=find_project_root()
PACK=ROOT/'data/benchmark/four_modules_v2'
OUT=ROOT/'results/research/four_module_evaluation'


def freeze(out):
    files=[*sorted((ROOT/'src').rglob('*.py')),*sorted((ROOT/'configs').rglob('*.yaml')),
           *sorted((ROOT/'ontology').rglob('*.yaml')),ROOT/'uv.lock',
           Path(__file__),ROOT/'data/benchmark/four_modules_v2/reviewer/package.sha256']
    files += [p for p in (ROOT/'ontology').glob('*.jsonl')]
    files += [p for p in (ROOT/'data/processed').glob('*') if p.is_file()]
    files += [ROOT/'databases/pavement_knowledge.duckdb']
    record={'files':{str(p.relative_to(ROOT)):sha256_file(p) for p in sorted(set(files))},
            'methods':METHODS,'model':'deepseek-v4-flash','provider':'DeepSeek','user_authorization':'external_api_authorization.json',
            'seed':42,'temperature':0,'context_length':12288,'max_evidence_chars':6000,
            'max_clauses':8,'max_cases':5,'max_paths':15,'candidate_depth':40,
            'answer_prompt':ANSWER_PROMPT,'privacy':'user-authorized deidentified evidence snippets via DeepSeek API',
            'timing':'shared frozen retrieval candidates; up to four concurrent API calls; excludes cold retrieval'}
    path=out/'freeze.json'
    if path.exists():
        previous=json.loads(path.read_text())
        if previous!=record:
            if (out/'formal/runs.jsonl').exists() or not (out/'development/summary.json').exists():
                raise ValueError('代码或数据已变化，需使用新的输出目录冻结另一轮运行')
            write_json(out/'calibration_freeze.json',previous)
            write_json(path,record)
    else:write_json(path,record)
    snapshot=out/'source_snapshot'
    for name,digest in record['files'].items():
        source=ROOT/name
        if source.suffix in ('.py','.yaml','.jsonl') and name.startswith(('src/','configs/','ontology/','scripts/')):
            target=snapshot/name
            if not target.exists():
                target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(source,target)
    return fingerprint(record)


def prepare(out, split):
    from pavement_knowledge.retrieval.model_client import close_all_model_clients
    for name in ('p7_index','p7_index_v2'):
        path=out/'indexes'/name
        if not path.exists():shutil.copytree(ROOT/'databases'/name,path,ignore=shutil.ignore_patterns('.lock'))
    version=freeze(out)
    path=out/split/'contexts.jsonl'
    old=read_jsonl(path) if path.exists() else []
    known={(r['id'],r['method']) for r in old}
    if any(r['freeze']!=version for r in old):raise ValueError('检索日志版本变化')
    runner=EvidenceRunner(ROOT,out)
    try:
        for item in read_jsonl(PACK/'answerer'/f'{split}.jsonl'):
            methods=list(METHODS)
            random.Random(42+int(item['id'][1:],16)).shuffle(methods)
            for method in methods:
                if (item['id'],method) in known:continue
                result=runner.retrieve(item,method)
                result['freeze']=version
                append_jsonl(path,result)
            print(f"contexts {split} {item['id']}",flush=True)
    finally:runner.close()


def run(out, split):
    version=freeze(out)
    path=out/split/'runs.jsonl'
    old=read_jsonl(path) if path.exists() else []
    known={(r['id'],r['method']) for r in old}
    contexts=read_jsonl(out/split/'contexts.jsonl')
    def execute(ctx):
        if ctx['freeze']!=version:raise ValueError('上下文冻结版本不符')
        start=perf_counter()
        result={'id':ctx['id'],'method':ctx['method'],'freeze':version,'context_sha':fingerprint(ctx)}
        try:
            reply,timing=model_chat({'question':ctx['question'],'instructions':ctx['instructions'],'evidence':ctx['cards']})
            answer=reply.get('answer')
            if not isinstance(answer,str) or not answer.strip():raise ValueError('empty answer')
            state=reply.get('state')
            if state not in ('适用','不适用','信息不足','冲突',None):raise ValueError('invalid state')
            result.update(answer=answer,state=state,status='ok',**timing)
        except Exception as exc:
            result.update(answer='',state=None,status='error',error=f'{type(exc).__name__}: {str(exc)[:240]}',
                          duration_ms=round((perf_counter()-start)*1000,2),raw_output=getattr(exc,'doc',None))
        return result
    pending=[c for c in contexts if (c['id'],c['method']) not in known]
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures=[pool.submit(execute,c) for c in pending]
        for position,future in enumerate(as_completed(futures),len(known)+1):
            result=future.result();append_jsonl(path,result)
            if position%14==0:print(f"answers {split} {position}/{len(contexts)} {result['status']}",flush=True)
    runs=read_jsonl(path)
    for method in METHODS:
        write_jsonl(out/split/method/'answers.jsonl',[
            {k:r[k] for k in ('id','answer','state','status')} for r in runs if r['method']==method])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['prepare','run','freeze'])
    p.add_argument('--split',choices=['development','formal'],default='development')
    p.add_argument('--out',type=Path,default=OUT)
    args=p.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    if args.action=='prepare':prepare(args.out,args.split)
    elif args.action=='run':run(args.out,args.split)
    else:print(freeze(args.out))

if __name__=='__main__':main()
