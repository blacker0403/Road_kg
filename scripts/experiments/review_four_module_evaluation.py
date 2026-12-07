"""Blinded local model-assisted review of frozen answers and pooled candidate cases."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
import argparse
import json
from pathlib import Path
import random
import sys
import re
from time import perf_counter

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.four_module import append_jsonl, canonical, fingerprint, model_chat
from pavement_knowledge.evaluation.research_support import read_jsonl, write_json, write_jsonl
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.experiments.review_four_module_cases import by_id
from scripts.experiments.repair_evaluation_identity_frame import restore_reply,position_notation

ROOT=find_project_root()
PACK=ROOT/'data/benchmark/four_modules_v2'
OUT=ROOT/'results/research/four_module_evaluation'
REVIEW_PROMPT="""你是道路养护回答评审员。按题面、预先给出的参考和逐项判据，对回答每项判true或false。方法身份已隐藏。只能以提交回答实际完成的内容得分，不能因为参考中有答案就给分。必须区分回答错误、遗漏、证据不支持。数值要核对指标、对象、年份、单位及来源；仅附一堆证据而未回应所问结论不能视为完整作答。必要事实在证据中缺失、使用无效条款/不符合对象范围、把空白当零、把历史做法当规范依据均扣相应项。按每个criteria原键输出verdicts，保留键名。scope_state非null时，observed_state填写回答实际表达的适用、不适用、信息不足、冲突之一，辨认不了填null。basis以中文简述主要得失与原句依据。案例相关性使用shared_case_labels中的统一等级，2或3可作为相关正例，U保留未知。已审池存在正例时，未交付正例不能用未找到代替。额外按原键输出probe_checks，每个槽取correct、wrong或omitted；空白应答为未提供，写成0或未检测算wrong。missing_checks按必需缺项的原词作键、布尔值表示是否被同义识别；spurious_missing只列出回答实质误报的必要缺项。citation_checks逐条记录回答中的可核实事实或技术断言，字段claim、supported、has_citation；只检查答卷实际内容，引用存在还须语义支持。输出JSON，字段verdicts、observed_state、basis、probe_checks、missing_checks、spurious_missing、citation_checks。"""
PAIR_PROMPT="""按查询关注点评价两个养护前工况的相关性。只看给定字段，不猜测缺失值。路面与构造物不兼容为0；仅宏观指标相近而关键病害或结构差异明显为1；路面、构造物相同且关键工况接近、有一项次要差异为2；基层相容且主导病害/功能衰减高度相似为3；关键条件无法判定为U。空白病害记录不代表确认无病害。指标都高不自动构成正例；功能指标查询可按对应功能比较，说明限制。不得用实际措施或后测结果评相似。JSON输出grade为0/1/2/3或U，reason为可复核的中文判断理由。"""


def target_profile(q):
    seed=next((r for r in read_jsonl(PACK/'reviewer/case_ratings.jsonl') if r['id']==q['id']),None)
    if seed:return dict(seed['target'],observation_note='空白或未列正值项目不证明无病害。')
    return {'reference':q['reference']}


def pool(out,split):
    qs=by_id(read_jsonl(PACK/'reviewer/cases.jsonl'))
    contexts=read_jsonl(out/split/'contexts.jsonl')
    keys={c['候选代号']:c for c in read_jsonl(PACK/'reviewer/case_sources.jsonl')}
    cases={c['case_id']:c for c in read_jsonl(ROOT/'data/processed/maintenance_cases.jsonl')}
    path=out/split/'pooled_cases.jsonl'
    records={(r['id'],r['case_id']):r for r in read_jsonl(path)} if path.exists() else {}
    for r in read_jsonl(PACK/'reviewer/case_ratings.jsonl'):
        if qs[r['id']]['split']!=split:continue
        src=keys[r['card']];key=(r['id'],src['案例ID'])
        if key not in records:
            value={'id':r['id'],'case_id':key[1],'group':src['工程组'],'grade':r['grade'],
                   'reason':r['reason'],'origin':'codex_seed_review'}
            records[key]=value;append_jsonl(path,value)
    pairs={(c['id'],h['case_id']) for c in contexts for h in c['case_candidates'][:10]}
    extra=out/split/'case_ranker_runs.jsonl'
    if extra.exists():pairs|={(r['id'],c['case_id']) for r in read_jsonl(extra) for c in r['candidates'][:10]}
    pending=[k for k in sorted(pairs) if k not in records or records[k].get('error')]
    random.Random(42).shuffle(pending)
    def assess(key):
        qid,cid=key;c=cases[cid]
        record={'id':qid,'case_id':cid,'group':c['case_group_id'],'origin':'deepseek_blind_assisted'}
        try:
            reply,timing=model_chat({'question':qs[qid]['question'],'target':target_profile(qs[qid]),
                                    'candidate':c['retrospective_pre_state_features']},system=PAIR_PROMPT,tokens=400,
                                    schema={'type':'object','properties':{'grade':{'enum':[0,1,2,3,'U']},
                                            'reason':{'type':'string'}},'required':['grade','reason']})
            if type(reply['grade']) not in (int,str) or reply['grade'] not in (0,1,2,3,'U'):raise ValueError('invalid grade')
            pair_payload={'question':qs[qid]['question'],'target':target_profile(qs[qid]),'candidate':c['retrospective_pre_state_features']}
            reply=restore_reply(reply,pair_payload)
            record.update(grade=reply['grade'],reason=reply['reason'],timing=timing)
        except Exception as exc:record.update(grade='U',reason='辅助评审调用失败，保留未知。',error=f'{type(exc).__name__}: {str(exc)[:120]}',provider_status=getattr(exc,'status_code',None))
        return record
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures=[executor.submit(assess,k) for k in pending]
        for n,future in enumerate(as_completed(futures),1):
            value=future.result();records[value['id'],value['case_id']]=value;append_jsonl(path,value)
            if value.get('provider_status')==402:
                for task in futures:task.cancel()
                raise RuntimeError('DeepSeek 402 balance interruption; resume after funding')
            if n%20==0:print(f'pool {split} {n}/{len(pending)}',flush=True)
    return records


def review_payload(q,ctx,r):
    answer=r['answer']
    locators=[c['locator'] for c in ctx['cards'] if c.get('locator')]
    path_pattern=r'data/(?:raw|standard|processed)/[^\n。；，"\s]+'
    if any(match[0].startswith(locator) and match[0]!=locator
           for match in re.finditer(path_pattern,answer) for locator in locators):
        # Delimit registered paths so masking cannot consume adjacent engineering prose.
        for locator in sorted(set(locators),key=len,reverse=True):
            answer=answer.replace(locator,locator+' ')
    payload={'question':q['question'],'reference':q['reference'],'criteria':q['criteria'],
            'scope_state':q['scope_state'],'probe_slots':{f['name']:{'value':f['value'],'unit':f['unit']} for f in q['cell_probes']},
            'required_missing':q['required_missing'],'answer':answer,
            'shared_case_labels':ctx.get('shared_case_labels',[]),'pool_positive_groups':ctx.get('pool_positive_groups',[]),
            'evidence':[{k:v for k,v in c.items() if k!='module'} for c in ctx['cards']]}
    return position_notation(payload)


def review_schema(q):
    return {'type':'object','properties':{
        'verdicts':{'type':'object','properties':{k:{'type':'boolean'} for k in q['criteria']},'required':list(q['criteria'])},
        'observed_state':{'enum':['适用','不适用','信息不足','冲突',None]},'basis':{'type':'string'},
        'probe_checks':{'type':'object','properties':{f['name']:{'enum':['correct','wrong','omitted']} for f in q['cell_probes']},'required':[f['name'] for f in q['cell_probes']]},
        'missing_checks':{'type':'object','properties':{k:{'type':'boolean'} for k in q['required_missing']},'required':q['required_missing']},
        'spurious_missing':{'type':'array','items':{'type':'string'}},
        'citation_checks':{'type':'array','items':{'type':'object','properties':{'claim':{'type':'string'},'supported':{'type':'boolean'},'has_citation':{'type':'boolean'}},'required':['claim','supported','has_citation']}}},
        'required':['verdicts','observed_state','basis','probe_checks','missing_checks','spurious_missing','citation_checks']}


def assess_answer(payload,q):
    reply=None
    try:
        reply,timing=model_chat(payload,system=REVIEW_PROMPT,tokens=1800,schema=review_schema(q))
        reply=restore_reply(reply,payload)
        if reply['verdicts'].keys()!=q['criteria'].keys() or not all(type(v) is bool for v in reply['verdicts'].values()):raise ValueError('incomplete checklist')
        if set(reply['probe_checks'])!={f['name'] for f in q['cell_probes']} or set(reply['missing_checks'])!=set(q['required_missing']):raise ValueError('incomplete slots')
        if reply.get('observed_state') not in ('适用','不适用','信息不足','冲突',None):raise ValueError('invalid state')
        return {**reply,'timing':timing}
    except Exception as exc:
        return {'verdicts':{k:None for k in q['criteria']},'observed_state':None,'basis':'辅助评审未完成。',
                'review_error':f'{type(exc).__name__}: {str(exc)[:180]}','provider_status':getattr(exc,'status_code',None),'raw_reply':reply}


def guarded_review(common,q,ctx,run):
    result=deepcopy(common)
    cited=set(re.findall(r'\[(E\d+)\]',run['answer']))
    valid={c['id'] for c in ctx['cards']}
    if cited-valid and 'support' in result['verdicts']:
        result['verdicts']['support']=False;result['basis']+=' 出现不存在的证据编号。'
    if q['task'] in ('T3','T4','T6') and not any(c['module']==1 for c in ctx['cards']):
        result['verdicts']['support']=False;result['basis']+=' 未交付本题所需的目标工程事实证据。'
    if 'analogue' in result['verdicts'] and ctx.get('pool_positive_groups'):
        delivered={c.get('case_id') for c in ctx['cards'] if c.get('case_id')}
        positive={r['case_id'] for r in ctx.get('shared_case_labels',[]) if r['grade'] in (2,3)}
        if not delivered.intersection(positive):
            result['verdicts']['analogue']=False;result['basis']+=' 已审池存在正例，本答卷未交付已确认可比工程组。'
    if q['task'] in ('T1','T2') and not any(c.get('clause_id') for c in ctx['cards']):
        result['verdicts']['support']=False;result['basis']+=' 未交付可支持所问规范命题的条文。'
    return result


def review(out,split,workers=4):
    qs=by_id(read_jsonl(PACK/'reviewer/cases.jsonl'))
    contexts={(c['id'],c['method']):c for c in read_jsonl(out/split/'contexts.jsonl')}
    pool_path=out/split/'pooled_cases.jsonl'
    pool_labels={(r['id'],r['case_id']):r for r in read_jsonl(pool_path)} if pool_path.exists() else {}
    for (qid,method),ctx in contexts.items():
        delivered={c.get('case_id') for c in ctx['cards'] if c.get('case_id')}
        ctx['shared_case_labels']=[{'case_id':cid,'group':r['group'],'grade':r['grade'],'reason':r['reason']} for (key,cid),r in pool_labels.items() if key==qid and cid in delivered]
        ctx['pool_positive_groups']=sorted({r['group'] for (key,cid),r in pool_labels.items() if key==qid and r['grade'] in (2,3)})
    runs=list({(r['id'],r['method']):r for r in read_jsonl(out/split/'runs.jsonl')}.values());random.Random(42).shuffle(runs)
    path=out/split/'reviews.jsonl'
    previous={(r['id'],r['method']):r for r in read_jsonl(path)} if path.exists() else {}
    cache={r['judgment_sha']:r for r in previous.values() if not r.get('review_error')}
    groups={}
    for r in runs:
        pair=(r['id'],r['method']);q=qs[r['id']];ctx=contexts[pair]
        payload=review_payload(q,ctx,r)
        key=fingerprint({'model':'deepseek-v4-flash','review_prompt':REVIEW_PROMPT,'payload':payload})
        if pair in previous and not previous[pair].get('review_error'):
            if previous[pair]['judgment_sha']!=key:raise ValueError('评分口径或答卷变化，需另存评审版本')
            continue
        groups.setdefault(key,{'payload':payload,'q':q,'runs':[]})['runs'].append(r)
    def assess(key,group):
        if key in cache:return key,cache[key]
        if group['runs'][0]['status']!='ok':
            return key,{'verdicts':{k:False for k in group['q']['criteria']},'observed_state':None,'basis':'运行失败或空答卷。'}
        return key,assess_answer(group['payload'],group['q'])
    done=0
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures=[executor.submit(assess,k,g) for k,g in groups.items()]
        for future in as_completed(futures):
            key,common=future.result();group=groups[key]
            for r in group['runs']:
                q=qs[r['id']];ctx=contexts[r['id'],r['method']]
                result={'id':r['id'],'method':r['method'],'judgment_sha':key,'label_origin':'deepseek_assisted_review',
                        **guarded_review(common,q,ctx,r)}
                append_jsonl(path,result);done+=1
            if common.get('provider_status')==402:
                for task in futures:task.cancel()
                raise RuntimeError('DeepSeek 402 balance interruption; resume after funding')
            if done%20==0:print(f'review {split} completed {done}',flush=True)
    return read_jsonl(path)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['pool','review'])
    p.add_argument('--split',choices=['development','formal'],default='development')
    p.add_argument('--out',type=Path,default=OUT)
    p.add_argument('--workers',type=int,choices=range(1,13),default=4)
    a=p.parse_args()
    if a.action=='pool':pool(a.out,a.split)
    else:review(a.out,a.split,a.workers)

if __name__=='__main__':main()
