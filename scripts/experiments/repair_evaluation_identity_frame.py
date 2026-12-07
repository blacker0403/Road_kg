"""Restore known pseudonymous stake values without changing the generated engineering claims."""
import argparse
from pathlib import Path
import json
import re
import sys

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.evaluation_privacy import EvaluationPrivacy
from pavement_knowledge.evaluation.four_module import fingerprint
from pavement_knowledge.evaluation.research_support import read_jsonl,write_jsonl,write_json

ROOT=find_project_root();OUT=ROOT/'results/research/four_module_evaluation'


def decimal(value):
    return f'{value:.8f}'.rstrip('0').rstrip('.')


def restore_text(text,stakes):
    original={round(v,6) for v in stakes}
    shifted={round(v+1000000,6):v for v in original}
    def stake(match):
        value=int(match[1])*1000+float(match[2])
        if round(value,6) not in shifted:return match[0]
        old=shifted[round(value,6)];meters=decimal(old%1000)
        return f'K{int(old)//1000}+{meters.zfill(3)}'
    text=re.sub(r'K\s*(\d+)\s*\+\s*(\d{1,3}(?:\.\d+)?)',stake,text,flags=re.I)
    def number(match):
        value=float(match[0].replace(',',''))
        return decimal(shifted[round(value,6)]) if round(value,6) in shifted else match[0]
    return re.sub(r'(?<![\d.])\d+(?:,\d{3})*(?:\.\d+)?(?:[eE][+-]?\d+)?(?![\d.])',number,text)


def walk_text(value,operation):
    if isinstance(value,str):return operation(value)
    if isinstance(value,list):return [walk_text(v,operation) for v in value]
    if isinstance(value,dict):return {k:walk_text(v,operation) for k,v in value.items()}
    return value


def restore_reply(reply,payload):
    privacy=EvaluationPrivacy(payload)
    return walk_text(reply,lambda text:restore_text(text,privacy.stakes))


def position_notation(payload):
    """Use exact K notation for known metre ranges before the frozen encoder handles them."""
    privacy=EvaluationPrivacy(payload)
    def convert(text):
        def match_range(m):
            a,b=float(m[1]),float(m[2])
            if a>=10000 and b>=10000 and a in privacy.stakes and b in privacy.stakes:
                return f'K{int(a)//1000}+{decimal(a%1000).zfill(3)}–K{int(b)//1000}+{decimal(b%1000).zfill(3)}'
            return m[0]
        return re.sub(r'(?<![\d.])(\d+(?:\.\d+)?)\s*[–—-]\s*(\d+(?:\.\d+)?)(?![\d.])(?=\s*(?:m\b|米))',match_range,text)
    return walk_text(payload,convert)


def repair(split):
    folder=OUT/split
    if not (folder/'runs.jsonl').exists():return
    archive=folder/'identity_frame_v0';archive.mkdir(exist_ok=True)
    contexts={(c['id'],c['method']):c for c in read_jsonl(folder/'contexts.jsonl')}
    rows=read_jsonl(folder/'runs.jsonl');changed=set();audit=[]
    summary_path=folder/'identity_restore_summary.json'
    previous=json.loads(summary_path.read_text()) if summary_path.exists() else {}
    if previous.get('normalized_runs_sha')==fingerprint(rows):
        print(split,'identity frames already normalized',flush=True);return
    if not (archive/'runs.jsonl').exists():write_jsonl(archive/'runs.jsonl',rows)
    for row in rows:
        if row['status']!='ok':continue
        ctx=contexts[row['id'],row['method']]
        payload={'question':ctx['question'],'instructions':ctx['instructions'],'evidence':ctx['cards']}
        repaired=restore_reply({'answer':row['answer']},payload)['answer']
        if repaired!=row['answer']:
            audit.append({'id':row['id'],'method':row['method'],'before_sha':fingerprint(row['answer']),
                          'after_sha':fingerprint(repaired),'operation':'inverse of registered +1000000 metre identity shift'})
            row['answer_before_identity_restore_sha']=fingerprint(row['answer'])
            row['answer']=repaired;row['identity_restore_version']=1;changed.add(row['id'])
    if not audit and previous:
        previous['normalized_runs_sha']=fingerprint(rows);write_json(summary_path,previous)
        print(split,'identity frames already normalized',flush=True);return
    write_jsonl(folder/'runs.jsonl',rows)
    # All configurations of a question share the same grading representation.
    reviews_path=folder/'reviews.jsonl'
    if reviews_path.exists():
        reviews=read_jsonl(reviews_path)
        if not (archive/'reviews.jsonl').exists():write_jsonl(archive/'reviews.jsonl',reviews)
        # Reassess the shared rubric after removing the known frame distortion.
        write_jsonl(reviews_path,[r for r in reviews if r['id'] not in changed])
    write_jsonl(folder/'identity_restore_audit.jsonl',audit)
    write_json(folder/'identity_restore_summary.json',{'changed_answers':len(audit),'questions':len(changed),
                'source':'delivered input coordinates only; no reference answer used','predictor_requests_repeated':False,'normalized_runs_sha':fingerprint(rows)})
    # Keep method-specific answer exports aligned with the same transformed observations.
    for method in {r['method'] for r in rows}:
        write_jsonl(folder/method/'answers.jsonl',[{k:r[k] for k in ('id','answer','state','status')} for r in rows if r['method']==method])
    print(split,'restored answer frames',len(audit),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--split',choices=['development','formal','all'],default='all')
    args=parser.parse_args()
    for split in (('development','formal') if args.split=='all' else (args.split,)):repair(split)
