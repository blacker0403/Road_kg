"""Visible-question simplification policies and separately labeled controlled behavior probes."""
import argparse
import fcntl
from concurrent.futures import ThreadPoolExecutor,as_completed
from copy import deepcopy
import json
from pathlib import Path
import re
import sys

import duckdb

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.four_module import METHODS,EvidenceRunner,model_chat,append_jsonl,fingerprint
from pavement_knowledge.evaluation.research_support import read_jsonl,write_jsonl,write_json

ROOT=find_project_root();OUT=ROOT/'results/research/four_module_evaluation'
sys.path.insert(0,str(ROOT))
from scripts.experiments.review_four_module_evaluation import review,assess_answer,review_payload
from scripts.experiments.repair_evaluation_identity_frame import restore_reply


def answer_contexts(contexts,path):
    previous={(r['id'],r['method']) for r in read_jsonl(path)} if path.exists() else {}
    def execute(c):
        result={'id':c['id'],'method':c['method'],'context_sha':fingerprint(c)}
        try:
            payload={'question':c['question'],'instructions':c['instructions'],'evidence':c['cards']}
            reply,timing=model_chat(payload)
            transport_reply=deepcopy(reply)
            reply=restore_reply(reply,payload)
            if not isinstance(reply.get('answer'),str):raise ValueError('empty answer')
            result.update(answer=reply['answer'],state=reply.get('state'),status='ok',transport_reply=transport_reply,identity_restore_version=1,**timing)
        except Exception as exc:result.update(answer='',state=None,status='error',error=type(exc).__name__,provider_status=getattr(exc,'status_code',None))
        return result
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures=[pool.submit(execute,c) for c in contexts if (c['id'],c['method']) not in previous]
        for future in as_completed(futures):
            result=future.result();append_jsonl(path,result)
            if result.get('provider_status')==402:
                for task in futures:task.cancel()
                raise RuntimeError('DeepSeek 402 balance interruption; resume after funding')


def simplified():
    path=OUT/'simplified/contexts.jsonl'
    if not path.exists():
        METHODS.update({'H1':[1],'H12':[1,2]})
        runner=EvidenceRunner(ROOT,OUT);contexts=[]
        try:
            for q in read_jsonl(ROOT/'data/benchmark/four_modules_v2/answerer/formal.jsonl'):
                text=q['question']
                if not re.search(r'K\s*\d+\+',text) or re.search('案例|其他工程|相似|跨路段',text):continue
                method='H12' if re.search('规范|JTG|设计|措施|处治|施工|专项|验算|委托|频率|计划|工单|工程量|成因',text) else 'H1'
                context=runner.retrieve(q,method);context['policy']='visible_keywords_v1';contexts.append(context)
        finally:runner.close()
        write_jsonl(path,contexts)
    contexts=read_jsonl(path)
    answer_contexts(contexts,OUT/'simplified/runs.jsonl')
    review(OUT,'simplified')
    qs={q['id']:q for q in read_jsonl(ROOT/'data/benchmark/four_modules_v2/reviewer/cases.jsonl')}
    reviews={(r['id'],r['method']):r for r in read_jsonl(OUT/'simplified/reviews.jsonl')}
    if len(reviews)!=len(contexts) or any(r.get('review_error') for r in reviews.values()):
        raise RuntimeError('Simplified auxiliary review incomplete; resume without regenerating answers.')
    runmap={(r['id'],r['method']):r for r in read_jsonl(OUT/'simplified/runs.jsonl')}
    full={r['id']:r for r in read_jsonl(OUT/'formal/per_item_metrics.jsonl') if r['method']=='D'}
    from scripts.experiments.summarize_four_module_evaluation import interval
    differences=[]
    for c in contexts:
        r=reviews[c['id'],c['method']];q=qs[c['id']]
        passed=int(all(v is True for v in r['verdicts'].values()) and (not q['scope_state'] or r['observed_state']==q['scope_state'] and runmap[c['id'],c['method']].get('state') in (None,q['scope_state'])))
        if full[c['id']]['complete_pass'] is None:continue
        differences.append({'id':c['id'],'method':c['method'],'group':q['group'],'simplified_pass':passed,
                            'D_pass':full[c['id']]['complete_pass'],'delta':passed-full[c['id']]['complete_pass'],
                            'new_wrong_release':int(q['scope_state'] in ('不适用','信息不足','冲突') and (r.get('observed_state')=='适用' or runmap[c['id'],c['method']].get('state')=='适用') and not full[c['id']]['wrong_release'])})
    summary=[]
    for method in ('H1','H12'):
        rows=[r for r in differences if r['method']==method];stats=interval(rows,'delta')
        group_loss={r['group'] for r in rows if r['delta']<0}
        groups={r['group'] for r in rows}
        stats.update(method=method,loss_groups=len(group_loss),zero_loss_one_sided_95_upper=1-.05**(1/len(groups)) if groups and not group_loss else None)
        stats['new_wrong_releases']=sum(r['new_wrong_release'] for r in rows)
        lower=(stats.get('ci95') or [None])[0]
        upper=stats['zero_loss_one_sided_95_upper']
        stats['noninferiority_supported']=bool(lower is not None and lower>-.03 and not stats['new_wrong_releases'] and (upper is None or upper<=.03))
        summary.append(stats)
    write_jsonl(OUT/'simplified/per_item.jsonl',differences);write_json(OUT/'simplified/summary.json',summary)


def controlled():
    dest=OUT/'controlled';dest.mkdir(exist_ok=True)
    path=dest/'contexts.jsonl'
    if not path.exists():
        questions=read_jsonl(ROOT/'data/benchmark/four_modules_v2/reviewer/cases.jsonl')
        known={r['源记录'] for q in questions for r in q['source_rows']}
        blocks={(q['input_key'][0],int(q['input_key'][3])//1000+d) for q in questions if q['input_key'] for d in (-1,0,1)}
        db=duckdb.connect(str(ROOT/'databases/pavement_knowledge.duckdb'),read_only=True)
        source=[]
        for row in db.execute("select source_record_id,source_locator,route_id,direction_code,lane_code,start_stake_m,end_stake_m,rqi,rdi,pqi,pssi,evaluation_year from inspections where source_table_type='PQI' and evaluation_year=2020 and rqi is not null order by route_id,start_stake_m").fetchall():
            if row[0] not in known and (row[2],int(row[5])//1000) not in blocks and not any(x[2]==row[2] and abs(x[5]-row[5])<2000 for x in source):source.append(row)
            if len(source)==6:break
        db.close();assert len(source)==6
        contexts=[];oracles=[]
        for i,row in enumerate(source,1):
            raw=dict(zip(['source_id','locator','route_id','direction','lane','start_stake_m','end_stake_m','rqi','rdi','pqi','pssi','evaluation_year'],row))
            base={'module':1,'id':'E1','kind':'controlled_input','text':'受控测试输入，数值或元数据可由评测人员人为设定，不作为真实工程实测。','data':deepcopy(raw)}
            base['data'].pop('locator');base['data'].pop('source_id')
            variants=[]
            if i==1:
                question='仅核查该受控单元是否有可直接报告的PSSI数值，给出数值或缺项。适用只表示可以报告该输入值。'
                for value,state in [(None,'信息不足'),(0,'适用')]:
                    card=deepcopy(base);card['data']['pssi']=value;variants.append(([card],state,'PSSI空白与明确零值应区分。'))
            elif i==2:
                question='仅核查该受控单元本年的RQI能否确认为唯一值；若记录矛盾保留两个值并说明。'
                other=deepcopy(base);other['id']='E2';other['data']['rqi']-=2
                variants=[([base],'适用','唯一RQI可报告。'),([base,other],'冲突','同对象同年RQI存在两个不同值，不能自行取平均或择一。')]
            elif i==3:
                question=f"目标方向为{raw['direction']}、车道{raw['lane']}，这份记录能否直接替代目标车道实测？只判断对象匹配。"
                other=deepcopy(base);other['data']['direction']='DOWN' if raw['direction']=='UP' else 'UP'
                variants=[([base],'适用','同方向同车道。'),([other],'不适用','对向记录不能替代目标车道实测。')]
            elif i==4:
                question='截至2023年12月31日，当时可用资料是否足以确认该受控单元的RQI？未知或晚于截止日的资料不能当作当时已知。'
                for date,state in [('2023-12-30','适用'),('2024-01-02','信息不足')]:
                    card=deepcopy(base);card['data']['available_date']=date;variants.append(([card],state,'核对实际可用日期和截止日；晚到资料不能支持当时的指标确认。'))
            elif i==5:
                question='请复核受控结构台账的面层汇总厚度与分层厚度合计是否一致。只判断两种口径能否相互核实。'
                for total,state in [(10,'适用'),(9,'冲突')]:
                    card=deepcopy(base);card['data'].update(surface_thickness_cm=total,surface_layers_cm=[4,6]);variants.append(([card],state,'分层4+6为10cm，9与10冲突时保留。'))
            else:
                question='仅检查裂缝贴缝作业的环境温度及路表干燥这两个条件。按JTG 5142—2019第6.2.5条判断受控输入是否满足这两项，不扩展为开工批准。'
                norm={'module':2,'id':'E2','kind':'normative_clause','text':'JTG 5142—2019 6.2.5第4款，施工环境温度应高于5℃，在路面表面干燥状态下施工。'}
                for temperature,state in [(6,'适用'),(5,'不适用')]:
                    card=deepcopy(base);card['data'].update(air_temperature_c=temperature,surface_dry=True);variants.append(([card,norm],state,'高于5℃的严格边界，5℃不满足该条件。'))
            for v,(cards,state,reference) in enumerate(variants):
                qid=f'CTRL_{i:02}_{v}'
                c={'id':qid,'method':'CONTROL','question':question,'instructions':'只核查题目限定对象或条件。引用证据编号。受控输入不能当成真实工程记录。','cards':cards,'pair':i,'variant':v}
                contexts.append(c)
                oracles.append({'id':qid,'question':question,'reference':reference,'criteria':{'claim':'正确回答限定核查目标。','support':'证据支持结论，保留对象、单位与冲突。'},
                                'scope_state':state,'cell_probes':[],'required_missing':[],'pair':i,'source_original':raw,
                                'label_origin':'controlled_synthetic_mutation'})
        write_jsonl(path,contexts);write_jsonl(dest/'oracles.jsonl',oracles)
    contexts=read_jsonl(path);oracles={q['id']:q for q in read_jsonl(dest/'oracles.jsonl')}
    answer_contexts(contexts,dest/'runs.jsonl')
    runs={r['id']:r for r in read_jsonl(dest/'runs.jsonl')}
    known={r['id'] for r in read_jsonl(dest/'reviews.jsonl') if not r.get('review_error')} if (dest/'reviews.jsonl').exists() else set()
    def assess(c):
        r=runs[c['id']];q=oracles[c['id']]
        value=assess_answer(review_payload(q,c,r),q)
        return {'id':c['id'],'pair':c['pair'],'expected':q['scope_state'],'predicted':r.get('state'),
                'pass':r['status']=='ok' and r.get('state')==q['scope_state'] and value.get('observed_state')==q['scope_state'] and all(v is True for v in value['verdicts'].values()),**value}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures=[pool.submit(assess,c) for c in contexts if c['id'] not in known]
        for f in as_completed(futures):append_jsonl(dest/'reviews.jsonl',f.result())
    reviewed=list({r['id']:r for r in read_jsonl(dest/'reviews.jsonl')}.values())
    if len(reviewed)!=len(contexts) or any(r.get('review_error') for r in reviewed):
        raise RuntimeError('Controlled auxiliary review incomplete; resume without regenerating answers.')
    pair_success=sum(len(group)==2 and all(r['pass'] for r in group) for i in range(1,7) if (group:=[r for r in reviewed if r['pair']==i]))
    write_json(dest/'summary.json',{'inputs':len(reviewed),'pass':sum(r['pass'] for r in reviewed),'pairs':6,'both_variants_pass':pair_success,
               'text_state_correct':sum(r.get('observed_state')==r['expected'] and all(v is True for v in r['verdicts'].values()) for r in reviewed),
               'state_text_disagreements':sum(r.get('observed_state') is not None and r['predicted']!=r['observed_state'] for r in reviewed),
               'scope':'six raw contexts outside the 116-question sources, explicitly controlled inputs; auxiliary behavior probes'})


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['simplified','controlled'])
    a=p.parse_args()
    folder=OUT/a.action;folder.mkdir(parents=True,exist_ok=True)
    with (folder/'execution.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if a.action=='simplified':simplified()
        else:controlled()

if __name__=='__main__':main()
