"""Aggregate AI-reviewed paired four-module results with grouped uncertainty."""
from collections import Counter, defaultdict
import argparse
import json
from math import log2
from pathlib import Path
import re

import numpy as np

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.four_module import METHODS, canonical, fingerprint
from pavement_knowledge.evaluation.research_support import read_jsonl, write_json, write_jsonl, write_csv, sha256_file

ROOT=find_project_root()
PACK=ROOT/'data/benchmark/four_modules_v2'
OUT=ROOT/'results/research/four_module_evaluation'


def interval(rows, metric, repeats=2000):
    valid=[r for r in rows if r.get(metric) is not None]
    groups=defaultdict(list)
    for row in valid:groups[row['group']].append(row[metric])
    if not valid:return {'n':0,'groups':0,'mean':None,'ci95':None}
    rng=np.random.default_rng(42)
    values=list(groups.values());stats=[]
    for _ in range(repeats):
        draw=rng.integers(0,len(values),len(values))
        stats.append(float(np.mean([v for j in draw for v in values[j]])))
    return {'n':len(valid),'groups':len(values),'mean':float(np.mean([r[metric] for r in valid])),
            'ci95':[float(v) for v in np.quantile(stats,[.025,.975])]}


def discounted_case_gain(ranked, grades, k=5):
    seen=set();gain=0.0
    for position,(case_id,group) in enumerate(ranked[:k]):
        if group in seen:continue
        seen.add(group)
        gain+=(2**grades.get(case_id,0)-1)/log2(position+2)
    return gain


def normative_metrics(q,ctx,clauses):
    needed=[n for n in q['clauses'] if n.get('判分角色')=='必要命题']
    def hit(n,ids):
        for cid in ids:
            c=clauses.get(cid)
            if c and c['standard_code']==n['版本'].replace('—','-') and c['clause_number'] in n['条款'] and c['clause_type']!='commentary':
                return True
        return False
    sent=[c.get('clause_id') for c in ctx['cards'] if c.get('clause_id')]
    candidates=[c['id'] for c in ctx['clause_candidates']]
    return {'clause_coverage':sum(hit(n,sent) for n in needed)/len(needed) if needed else None,
            'clause_recall10':sum(hit(n,candidates) for n in needed)/len(needed) if needed else None}


def aggregate(out,split):
    qs={q['id']:q for q in read_jsonl(PACK/'reviewer/cases.jsonl') if q['split']==split}
    exposed_groups={q['group'] for q in qs.values() if q['prior_template_exposure']}
    contexts={(r['id'],r['method']):r for r in read_jsonl(out/split/'contexts.jsonl')}
    runs={(r['id'],r['method']):r for r in read_jsonl(out/split/'runs.jsonl')}
    reviews={(r['id'],r['method']):r for r in read_jsonl(out/split/'reviews.jsonl')}
    audit=out/'codex_adjudications.jsonl'
    if audit.exists():
        for correction in read_jsonl(audit):
            if correction.get('apply_to_current') is False:continue
            key=(correction['id'],correction['method'])
            if correction['split']!=split or key not in reviews:continue
            if correction['answer_sha']!=fingerprint(runs[key]['answer']):raise ValueError('复核对应答卷已变化')
            reviews[key]['verdicts'].update(correction['verdicts'])
            reviews[key]['basis']+=' '+correction['basis']
    pool_path=out/split/'pooled_cases.jsonl'
    labels={(r['id'],r['case_id']):r for r in read_jsonl(pool_path)} if pool_path.exists() else {}
    cases=read_jsonl(ROOT/'data/processed/maintenance_cases.jsonl')
    casegroups={c['case_id']:c['case_group_id'] for c in cases}
    clauses={c['id']:c for c in read_jsonl(ROOT/'data/processed/clauses.jsonl')}
    clauses.update({c['id']:c for c in read_jsonl(out/'indexes/p7_index_v2/v2_clauses.jsonl')})
    items=[]
    for method in METHODS:
        for key,q in qs.items():
            ctx=contexts.get((key,method),{})
            r=runs.get((key,method),{'status':'missing','answer':''})
            review=reviews.get((key,method),{})
            verdicts=review.get('verdicts',{})
            pending=not verdicts or any(v is None for v in verdicts.values())
            state=review.get('observed_state') if verdicts else r.get('state')
            if r['status']!='ok':passed=0
            elif pending:passed=None
            else:passed=int(all(verdicts.values()) and (not q['scope_state'] or state==q['scope_state'] and r.get('state') in (None,q['scope_state'])))
            cards=ctx.get('cards',[])
            violations=sum(c['module'] not in METHODS[method] for c in cards)
            if violations or ctx.get('evidence_chars',0)>6000:passed=0
            source_ids={c.get('source_id') for c in cards if c['module']==1}
            wanted={r['源记录'] for r in q['source_rows']}
            fact_recall=len(source_ids&wanted)/len(wanted) if wanted else None
            state_correct=int(state==q['scope_state'] and r.get('state') in (None,q['scope_state'])) if q['scope_state'] else None
            wrong_release=int(state=='适用' or r.get('state')=='适用') if q['scope_state'] in ('不适用','信息不足','冲突') else None
            group_labels={}
            for (qid,cid),label in labels.items():
                if qid==key and type(label['grade']) is int:
                    group=label['group'];group_labels[group]=max(group_labels.get(group,0),label['grade'])
            has_positive=any(g>=2 for g in group_labels.values())
            rank=[]
            for c in cards:
                if c['module']==4 and c.get('case_id'):
                    group=casegroups[c['case_id']]
                    rank.append((c['case_id'],group))
            unknown=sum((key,cid) not in labels or labels[key,cid]['grade']=='U' for cid,group in rank)
            ideal=sorted(group_labels.values(),reverse=True)[:5]
            denom=sum((2**g-1)/log2(i+2) for i,g in enumerate(ideal))
            actual_grades={cid:lab['grade'] for (qid,cid),lab in labels.items() if qid==key and type(lab['grade']) is int}
            gain=discounted_case_gain(rank,actual_grades)
            pool_unknown=any(v['grade']=='U' for (qid,cid),v in labels.items() if qid==key)
            dcg=gain/denom if denom and not unknown and not pool_unknown and has_positive else None
            scenarios={}
            for grade in (0,3):
                assumed={}
                for (qid,cid),label in labels.items():
                    if qid==key:
                        g=label['grade'] if type(label['grade']) is int else grade
                        assumed[label['group']]=max(assumed.get(label['group'],0),g)
                ideal_u=sorted(assumed.values(),reverse=True)[:5]
                denom_u=sum((2**g-1)/log2(i+2) for i,g in enumerate(ideal_u))
                actual_u={cid:lab['grade'] if type(lab['grade']) is int else grade for (qid,cid),lab in labels.items() if qid==key}
                gain_u=discounted_case_gain(rank,actual_u)
                scenarios['case_ndcg5_U'+str(grade)]=gain_u/denom_u if denom_u else None
            hit=int(any(actual_grades.get(cid,0)>=2 for cid,g in rank[:5])) if has_positive else None
            citations=set(re.findall(r'\[(E\d+)\]',r['answer']))
            citation_ids={c['id'] for c in cards}
            values={'id':key,'method':method,'task':q['task'],'group':q['group'],
                    'complete_pass':passed,'run_status':r['status'],'review_pending':pending,
                    'state_reference':q['scope_state'],'state_answer':state,'declared_state':r.get('state'),'state_correct':state_correct,
                    'wrong_release':wrong_release,'fact_source_recall':fact_recall,
                    'case_hit5':hit,'case_ndcg5':dcg,'case_unknown':unknown,'has_pooled_positive':has_positive,
                    'calls':len(ctx.get('calls',[])),'evidence_chars':ctx.get('evidence_chars',0),
                    'duration_ms':r.get('duration_ms'),'input_tokens':r.get('input_tokens'),
                    'invalid_citations':len(citations-citation_ids),'permission_violations':violations,
                    'prior_template_exposure':q['prior_template_exposure'],'exposed_group':q['group'] in exposed_groups,'route':q['input_key'][0] if q['input_key'] else None,'review_basis':review.get('basis')}
            probe=review.get('probe_checks',{})
            values.update(probe_correct=sum(v=='correct' for v in probe.values()),
                          probe_wrong=sum(v=='wrong' for v in probe.values()),
                          probe_omitted=sum(v=='omitted' for v in probe.values()) if probe else len(q['cell_probes']),
                          missing_tp=sum(bool(v) for v in review.get('missing_checks',{}).values()),
                          missing_fn=sum(not bool(v) for v in review.get('missing_checks',{}).values()) if 'missing_checks' in review else len(q['required_missing']),
                          missing_fp=len(review.get('spurious_missing',[])),
                          supported_claims=sum(c.get('supported') is True for c in review.get('citation_checks',[])),
                          cited_claims=sum(c.get('has_citation') is True for c in review.get('citation_checks',[])),
                          total_claims=len(review.get('citation_checks',[])))
            values.update(scenarios)
            if ctx:values.update(normative_metrics(q,ctx,clauses))
            items.append(values)
    write_jsonl(out/split/'per_item_metrics.jsonl',items)
    summary=[]
    for method in METHODS:
        for task in ['ALL','T1','T2','T3','T4','T5','T6','DEV','T3_unexposed','T6_unexposed']:
            rows=[r for r in items if r['method']==method and (task=='ALL' or r['task']==task or (task.endswith('_unexposed') and r['task']==task.split('_')[0] and not r['exposed_group']))]
            if not rows:continue
            entry={'method':method,'task':task,'questions':len(rows),'errors':sum(r['run_status']!='ok' for r in rows),
                   'pending':sum(r['complete_pass'] is None for r in rows),
                   'passed':sum(r['complete_pass']==1 for r in rows)}
            for metric in ['complete_pass','clause_coverage','clause_recall10','fact_source_recall','state_correct',
                           'wrong_release','case_hit5','case_ndcg5','case_ndcg5_U0','case_ndcg5_U3','duration_ms','evidence_chars','calls']:
                entry[metric]=interval(rows,metric)
                if metric=='complete_pass' and entry['pending']:
                    entry[metric].update(mean=None,ci95=None)
            for name,tp,fp,fn in [('closed_fact',sum(r['probe_correct'] for r in rows),sum(r['probe_wrong'] for r in rows),sum(r['probe_omitted']+r['probe_wrong'] for r in rows)),
                                  ('missing',sum(r['missing_tp'] for r in rows),sum(r['missing_fp'] for r in rows),sum(r['missing_fn'] for r in rows))]:
                entry[name+'_counts']={'tp':tp,'fp':fp,'fn':fn}
                entry[name+'_precision']=tp/(tp+fp) if tp+fp else None
                entry[name+'_recall']=tp/(tp+fn) if tp+fn else None
                entry[name+'_f1']=2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else None
            total=sum(r['total_claims'] for r in rows)
            entry['evidence_support_rate']=sum(r['supported_claims'] for r in rows)/total if total else None
            entry['assertion_citation_rate']=sum(r['cited_claims'] for r in rows)/total if total else None
            states=['适用','不适用','信息不足','冲突'];matrix={s:{a:0 for a in [*states,'未确认']} for s in states}
            for r in rows:
                if r['state_reference']:
                    matrix[r['state_reference']][r['state_answer'] or '未确认']+=1
            f1=[]
            for state in states:
                tp=matrix[state][state];fp=sum(matrix[s][state] for s in states if s!=state)
                fn=sum(matrix[state][s] for s in matrix[state] if s!=state)
                if tp+fp+fn:f1.append(2*tp/(2*tp+fp+fn))
            entry['state_confusion']=matrix
            entry['state_macro_f1']=sum(f1)/len(f1) if f1 else None
            positive=[r for r in rows if r['state_reference']=='适用']
            entry['supported_positive_confirmation']={'correct':sum(r['complete_pass']==1 and r['state_correct']==1 for r in positive),'eligible':len(positive)}
            summary.append(entry)
    comparisons=[]
    for left,right,tasks in [('D','A',['T6']),('B','A',['T2','T4','T6']),('C','B',['T3','T4','T6']),
                             ('D','C',['T5','T6']),('D','E',['T2','T4','T6']),('D','F',['T3','T4','T6']),('D','G',['T1','T2','T6'])]:
        for task in tasks:
            paired=[];wins=ties=losses=0
            for key,q in qs.items():
                if q['task']!=task:continue
                l=next(r for r in items if r['id']==key and r['method']==left)['complete_pass']
                r=next(r for r in items if r['id']==key and r['method']==right)['complete_pass']
                if l is None or r is None:continue
                paired.append({'group':q['group'],'delta':l-r})
                wins+=int(l>r);ties+=int(l==r);losses+=int(l<r)
            comparisons.append({'left':left,'right':right,'task':task,'wins':wins,'ties':ties,'losses':losses,
                                **interval(paired,'delta')})
    for route in sorted({q['input_key'][0] for q in qs.values() if q['task']=='T6'}):
        paired=[]
        for key,q in qs.items():
            if q['task']!='T6' or q['input_key'][0]!=route:continue
            left=next(r for r in items if r['id']==key and r['method']=='D')['complete_pass']
            right=next(r for r in items if r['id']==key and r['method']=='A')['complete_pass']
            if left is not None and right is not None:paired.append({'group':q['group'],'delta':left-right})
        comparisons.append({'left':'D','right':'A','task':'T6','route':route,**interval(paired,'delta')})
    report={'split':split,'label_origin':'DeepSeek V4 Flash assisted judgment, Codex audit; no independent human labels',
            'strict_historical_positive_accuracy':None,'methods':summary,'comparisons':comparisons,
            'permission_violations':sum(r['permission_violations'] for r in items),
            'budget_violations':sum(r['evidence_chars']>6000 for r in items),
            'errors':sum(r['run_status']!='ok' for r in items),'pending':sum(r['complete_pass'] is None for r in items),
            'invalid_citations':sum(r['invalid_citations'] for r in items),
            'case_pool_grades':dict(Counter(str(r['grade']) for r in labels.values()))}
    write_json(out/split/'summary.json',report)
    write_csv(out/split/'comparison.csv',comparisons)
    return report


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--split',choices=['development','formal'],default='formal')
    p.add_argument('--out',type=Path,default=OUT)
    a=p.parse_args();s=aggregate(a.out,a.split)
    print(canonical({k:v for k,v in s.items() if k not in ('methods','comparisons')}))

if __name__=='__main__':main()
