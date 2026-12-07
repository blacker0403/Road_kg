"""Resume the complete local four-module experiment, from preflight through reports."""
import argparse
import fcntl
import json
from pathlib import Path
import subprocess
import sys

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.research_support import read_jsonl, write_json, sha256_file

ROOT=find_project_root()
OUT=ROOT/'results/research/four_module_evaluation'


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--split',choices=['development','formal','all'],default='all')
    args=p.parse_args()
    OUT.mkdir(parents=True,exist_ok=True)
    with (OUT/'execution.lock').open('w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        def call(script,*parameters):
            if script in ('review_four_module_evaluation.py','check_four_module_supplements.py'):
                subprocess.run([sys.executable,str(ROOT/'scripts/experiments/check_evaluation_provider.py')],cwd=ROOT,check=True)
            print('stage',script,*parameters,flush=True)
            subprocess.run([sys.executable,str(ROOT/'scripts/experiments'/script),*parameters],cwd=ROOT,check=True)
        call('review_four_module_cases.py','verify','--out',str(OUT/'source_verification.json'))
        splits=['development','formal'] if args.split=='all' else [args.split]
        for split in splits:
            finished=OUT/split/'summary.json'
            reviewed=OUT/split/'reviews.jsonl'
            latest={(r['id'],r['method']):r for r in read_jsonl(reviewed)} if reviewed.exists() else {}
            if split=='development' and finished.exists() and not json.loads(finished.read_text()).get('pending') and len(latest)==140 and not any(r.get('review_error') for r in latest.values()):
                print('stage development already complete',flush=True);continue
            generated=OUT/split/'runs.jsonl'
            complete_development=split=='development' and generated.exists() and len({(r['id'],r['method']) for r in read_jsonl(generated)})==140
            if complete_development:
                print('stage reuse frozen development observations',flush=True)
            else:
                call('run_four_module_evaluation.py','prepare','--split',split)
                call('run_four_module_evaluation.py','run','--split',split)
            call('repair_evaluation_identity_frame.py','--split',split)
            if split=='formal':
                call('check_four_module_alignment.py')
                call('check_four_module_case_rankers.py')
            call('review_four_module_evaluation.py','pool','--split',split)
            for attempt in range(3):
                call('review_four_module_evaluation.py','review','--split',split,'--workers','12')
                records={(r['id'],r['method']):r for r in read_jsonl(OUT/split/'reviews.jsonl')}
                if not any(r.get('review_error') for r in records.values()):break
            call('summarize_four_module_evaluation.py','--split',split)
        if args.split in ('all','formal'):
            call('check_four_module_supplements.py','simplified')
            call('check_four_module_supplements.py','controlled')
        call('audit_four_module_evaluation.py')
        call('report_four_module_evaluation.py')
        scripts=list((ROOT/'scripts/experiments').glob('*four_module*.py'))
        scripts += [ROOT/'scripts/experiments/repair_evaluation_identity_frame.py',ROOT/'scripts/experiments/check_evaluation_provider.py']
        write_json(OUT/'assessment_code_manifest.json',{str(p.relative_to(ROOT)):sha256_file(p) for p in sorted(scripts)})
        write_json(OUT/'execution_status.json',{'status':'complete','split':args.split,
                   'scope':'Automated evaluation and local audit complete; independent engineering expert review remains unavailable.'})

if __name__=='__main__':main()
