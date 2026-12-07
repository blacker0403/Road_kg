"""Verify frozen inputs, de-identification, answer restoration and review provenance locally."""
from collections import Counter, defaultdict
import json
import sys

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.evaluation_privacy import EvaluationPrivacy
from pavement_knowledge.evaluation.four_module import METHODS, canonical, fingerprint
from pavement_knowledge.evaluation.research_support import read_jsonl, sha256_file, write_json

ROOT = find_project_root()
OUT = ROOT / 'results/research/four_module_evaluation'
sys.path.insert(0, str(ROOT))
from scripts.experiments.repair_evaluation_identity_frame import restore_reply
from scripts.experiments.review_four_module_evaluation import REVIEW_PROMPT, review_payload


def audit():
    frozen = json.loads((OUT / 'freeze.json').read_text())
    key = (OUT / '.privacy_key').read_bytes()
    questions = {q['id']: q for q in read_jsonl(ROOT / 'data/benchmark/four_modules_v2/reviewer/cases.jsonl')}
    failures = []
    warnings = []
    results = {}

    def check(condition, description):
        if not condition:
            failures.append(description)

    drift = [name for name, digest in frozen['files'].items()
             if not (ROOT / name).exists() or sha256_file(ROOT / name) != digest]
    check(not drift, 'Frozen source/data drift: ' + ', '.join(drift))
    for split, count in [('development', 20), ('formal', 96)]:
        folder = OUT / split
        contexts = read_jsonl(folder / 'contexts.jsonl')
        runs = read_jsonl(folder / 'runs.jsonl')
        pairs = {(q['id'], m) for q in questions.values() if q['split'] == split for m in METHODS}
        ctxmap = {(c['id'], c['method']): c for c in contexts}
        runmap = {(r['id'], r['method']): r for r in runs}
        check(len(pairs) == count * 7, split + ': expected question count')
        check(len(contexts) == len(ctxmap) and set(ctxmap) == pairs, split + ': context coverage/duplicates')
        check(len(runs) == len(runmap) and set(runmap) == pairs, split + ': answer coverage/duplicates')
        anonymized_questions = defaultdict(set)
        legacy_input_mismatches = 0
        split_freezes = {c['freeze'] for c in contexts}
        check(len(split_freezes) == 1, split + ': mixed context versions')
        if split == 'development' and split_freezes != {fingerprint(frozen)}:
            warnings.append('Development answers are legacy calibration observations; their freeze differs from formal. Do not pool their scores with formal.')
        for pair, ctx in ctxmap.items():
            prefix = split + '/' + '/'.join(pair)
            if split == 'formal':
                check(ctx['freeze'] == fingerprint(frozen), prefix + ': context freeze')
            check(ctx['question'] == questions[pair[0]]['question'], prefix + ': question provenance')
            check(ctx['allowed_modules'] == METHODS[pair[1]], prefix + ': allowed modules')
            check(all(c['module'] in METHODS[pair[1]] for c in ctx['cards']), prefix + ': evidence permission')
            check(ctx['evidence_chars'] == len(canonical(ctx['cards'])) <= 6000, prefix + ': evidence budget')
            payload = {'question': ctx['question'], 'instructions': ctx['instructions'], 'evidence': ctx['cards']}
            privacy = EvaluationPrivacy(payload, identity_key=key)
            sanitized = privacy.transform(payload)
            privacy.audit(sanitized)
            anonymized_questions[pair[0]].add(sanitized['question'])
            run = runmap[pair]
            check(run['context_sha'] == fingerprint(ctx), prefix + ': delivered context hash')
            check(run['freeze'] == ctx['freeze'], prefix + ': run/context freeze')
            if run['status'] == 'ok':
                matches = run['sanitized_input_sha'] == fingerprint(sanitized)
                if split == 'formal':
                    check(matches, prefix + ': delivered sanitized input')
                else:
                    legacy_input_mismatches += not matches
                check(restore_reply({'answer': run['answer']}, payload)['answer'] == run['answer'], prefix + ': restoration idempotence')
        check(all(len(values) == 1 for values in anonymized_questions.values()), split + ': unequal anonymous questions')
        original = {(r['id'], r['method']): r for r in read_jsonl(folder / 'identity_frame_v0/runs.jsonl')}
        changed = 0
        for pair, raw in original.items():
            ctx = ctxmap[pair]
            payload = {'question': ctx['question'], 'instructions': ctx['instructions'], 'evidence': ctx['cards']}
            expected = restore_reply({'answer': raw['answer']}, payload)['answer'] if raw['status'] == 'ok' else raw['answer']
            check(runmap[pair]['answer'] == expected, split + '/' + '/'.join(pair) + ': non-coordinate answer mutation')
            changed += expected != raw['answer']
        restoration = json.loads((folder / 'identity_restore_summary.json').read_text())
        check(changed == restoration['changed_answers'], split + ': restoration count')
        pool = {(r['id'], r['case_id']): r for r in read_jsonl(folder / 'pooled_cases.jsonl')}
        reviews = {(r['id'], r['method']): r for r in read_jsonl(folder / 'reviews.jsonl')}
        check(set(reviews) <= pairs, split + ': unexpected review keys')
        for pair, result in reviews.items():
            if result.get('review_error'):
                continue
            ctx = dict(ctxmap[pair])
            delivered = {c.get('case_id') for c in ctx['cards'] if c.get('case_id')}
            ctx['shared_case_labels'] = [{'case_id': cid, 'group': r['group'], 'grade': r['grade'], 'reason': r['reason']}
                                        for (qid, cid), r in pool.items() if qid == pair[0] and cid in delivered]
            ctx['pool_positive_groups'] = sorted({r['group'] for (qid, cid), r in pool.items()
                                                 if qid == pair[0] and r['grade'] in (2, 3)})
            q = questions[pair[0]]
            expected = fingerprint({'model': 'deepseek-v4-flash', 'review_prompt': REVIEW_PROMPT,
                                    'payload': review_payload(q, ctx, runmap[pair])})
            prefix = split + '/' + '/'.join(pair)
            check(result['judgment_sha'] == expected, prefix + ': stale review')
            check(result['verdicts'].keys() == q['criteria'].keys() and
                  all(type(v) is bool for v in result['verdicts'].values()), prefix + ': verdict schema')
            if runmap[pair]['status'] == 'ok':
                check(set(result.get('probe_checks', {})) == {p['name'] for p in q['cell_probes']} and
                      all(v in ('correct', 'wrong', 'omitted') for v in result.get('probe_checks', {}).values()), prefix + ': probe schema')
                check(set(result.get('missing_checks', {})) == set(q['required_missing']) and
                      all(type(v) is bool for v in result.get('missing_checks', {}).values()), prefix + ': missing schema')
        results[split] = {'questions': count, 'contexts': len(contexts), 'answers': len(runs),
                          'generation_status': dict(Counter(r['status'] for r in runs)),
                          'restored_answers': changed, 'reviews': len(reviews),
                          'pending_reviews': len(pairs - set(reviews)) + sum(bool(r.get('review_error')) for r in reviews.values()),
                          'current_encoder_replay_mismatches': legacy_input_mismatches,
                          'case_pool_pairs': len(pool), 'case_pool_errors': sum(bool(r.get('error')) for r in pool.values())}
    report = {'checks_passed': not failures, 'failures': failures, 'warnings': warnings, 'frozen_drift': drift, 'splits': results,
              'independent_human_review': False,
              'scope': 'Local mechanical/provenance audit; does not certify engineering judgment correctness.'}
    write_json(OUT / 'execution_audit.json', report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if failures:
        raise SystemExit(1)


if __name__ == '__main__':
    audit()
