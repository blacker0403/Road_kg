"""Local, source-gated execution of the four-module experimental protocol."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
from threading import RLock
from pathlib import Path
import re
from time import perf_counter


PRIVACY_KEY_LOCK=RLock()

METHODS = {
    'A': [2], 'B': [2, 3], 'C': [1, 2, 3], 'D': [1, 2, 3, 4],
    'E': [1, 2, 4], 'F': [2, 3, 4], 'G': [1, 3, 4],
}
ANSWER_PROMPT = """你是道路养护知识助手。只依据本题给定条件和证据作答，逐项回答问题，在数值、工程事实和规范判断旁引用[E编号]。证据没有的内容明确说缺什么，不凭常识编造数值或条款。区分原表空白、实测零、评定年、检测日、入档日和施工日；保留记录粒度、单位及冲突。规范的应、宜、可保留各自效力。历史采用不能证明本次适用或因果效果。案例逐个说明前测可比处和差异，池内无候选只说明当前检索未找到。适用性按本题限定范围给出适用、不适用、信息不足或冲突。不要输出与本题无关的建议。输出JSON，answer为中文回答全文，state为四态之一或null。"""


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def append_jsonl(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as handle:
        handle.write(canonical(value) + '\n')
        handle.flush()


def model_chat(payload, *, system=ANSWER_PROMPT, tokens=1100, schema=None):
    from langchain_core.messages import HumanMessage, SystemMessage
    from pavement_knowledge.llm.deepseek_client import build_deepseek_chat_model, _extract_json_text
    from pavement_knowledge.evaluation.evaluation_privacy import EvaluationPrivacy

    root=Path(__file__).resolve().parents[3]
    approval=root/'results/research/four_module_evaluation/external_api_authorization.json'
    if not approval.exists() or not json.loads(approval.read_text()).get('authorized'):
        raise RuntimeError('External evaluation requires recorded user authorization')
    if schema is None:
        schema={'type':'object','properties':{'answer':{'type':'string'},
                'state':{'enum':['适用','不适用','信息不足','冲突',None]}},'required':['answer','state']}
    key_file=approval.parent/'.privacy_key'
    with PRIVACY_KEY_LOCK:
        if not key_file.exists():
            key_file.write_bytes(os.urandom(32));key_file.chmod(0o600)
        identity_key=key_file.read_bytes()
    privacy=EvaluationPrivacy(payload,identity_key=identity_key)
    sanitized=privacy.transform(payload)
    audit=privacy.audit(sanitized)
    llm=build_deepseek_chat_model(root,temperature=0,timeout=90,max_tokens=tokens)
    if llm is None:raise RuntimeError('DeepSeek is not configured')
    start=perf_counter()
    message=llm.bind(response_format={'type':'json_object'},seed=42).invoke([
        SystemMessage(content=system+' 严格按此JSON Schema输出合法JSON，不用Markdown围栏。'+canonical(schema)),
        HumanMessage(content=canonical(sanitized))])
    parsed=json.loads(_extract_json_text(message.content))
    parsed=privacy.transform(parsed,restore=True)
    usage=message.usage_metadata or {}
    return parsed,{'duration_ms':round((perf_counter()-start)*1000,2),
            'input_tokens':usage.get('input_tokens'),'output_tokens':usage.get('output_tokens'),
            'done_reason':message.response_metadata.get('finish_reason'),
            'model':message.response_metadata.get('model_name'),'privacy_audit':audit,
            'sanitized_input_sha':fingerprint(sanitized)}


def visible_request(question, routes, taxonomy, concepts):
    from pavement_knowledge.retrieval.query_parser import parse
    p = parse(question, routes, taxonomy, concepts)
    years = p['years']
    if len(years)==1 and re.search('前一年|相邻两年|连续两年|两年的|两年相同', question):
        years = sorted(set(years) | {min(years)-1})
    p['years'] = years
    std = re.search(r'JTG(?:/T)?\s*[A-Z]?\d+[—-]\d{4}', question)
    standard = re.sub(r'\s+', ' ', std[0]).replace('—', '-') if std else None
    strict = '截至' in question and '当时' in question
    cutoff = None
    if strict:
        m = re.search(r'截至\s*(\d{4})\s*年\s*(\d+)\s*月\s*(\d+)\s*日', question)
        if not m:
            raise ValueError('严格历史题缺截止日')
        cutoff = f'{int(m[1]):04}-{int(m[2]):02}-{int(m[3]):02}'
    features = {}
    if '业务方提供' in question:
        for metric in ('PCI', 'RQI', 'RDI', 'SRI'):
            m = re.search(metric+r'\s*([\d.]+)', question)
            if m:
                features['pre_'+('pci_standard' if metric == 'PCI' else metric.lower())] = float(m[1])
        for word, value in [('路基','subgrade'), ('桥梁','bridge'), ('隧道','tunnel')]:
            if word in question.split('。')[1 if '回顾' in question else 0]:
                features['pre_structure_category'] = value
        if '沥青' in question:
            features['pre_pavement_type'] = 'asphalt'
        for word, value in [('半刚性基层','semi_rigid_base'), ('碾压混凝土基层','rigid_base'),
                            ('组合式基层','composite_base')]:
            if word in question:
                features['pre_base_category'] = value
    if len(p['route_ids']) == 1:
        features['route_id'] = p['route_ids'][0]
    if len(p['route_ids']) == 1 and len(p['directions']) == 1 and p['lane'] and len(p['stakes']) == 2:
        a, b = sorted(int(s) for s in p['stakes'])
        features['segment_id'] = f"{p['route_ids'][0]}_{p['directions'][0]}_{p['lane']}_{a}_{b}"
    return {'parsed': p, 'years': years, 'standard': standard, 'strict': strict, 'cutoff': cutoff,
            'needs_cases': bool(re.search('相似|案例|其他工程|跨路段', question)), 'public_features': features}


def bounded_cards(cards, budget=6000):
    result = []
    for item in cards:
        card = dict(item, id=f'E{len(result)+1}')
        if len(canonical(result+[card])) <= budget:
            result.append(card)
    return result


class EvidenceRunner:
    def __init__(self, root: Path, work: Path):
        import os
        from pavement_knowledge.config import load_retrieval_settings
        from pavement_knowledge.retrieval.fusion import Retrieval
        from pavement_knowledge.retrieval.normative_index_v2 import NormativeIndexV2
        from pavement_knowledge.retrieval.clause_graph import build_and_audit_clause_edges

        self.root, self.work = root, work
        os.environ['PK_RETRIEVAL_INDEX_DIR'] = str(work/'indexes/p7_index')
        self.engine = Retrieval(root)
        self.index = NormativeIndexV2(root, directory=work/'indexes/p7_index_v2')
        self.settings = load_retrieval_settings(root)
        self.edges, self.adj = build_and_audit_clause_edges(root)
        self.norm_cache = {}
        self.fact_cache = {}
        self.case_cache = {}

    def close(self):
        from pavement_knowledge.retrieval.model_client import close_all_model_clients
        self.index.close()
        self.engine.close()
        close_all_model_clients()

    def source(self, rid):
        from pavement_knowledge.retrieval.structured import rows
        source = rows(self.engine.db, 'select * from source_records where source_record_id=?', [rid])[0]
        return {'source_id': rid, 'locator': source['source_locator'],
                'raw': json.loads(source['raw_values_json'])}

    def facts(self, req):
        from pavement_knowledge.retrieval.structured import facts, resolve_segments
        key = canonical(req)
        if key not in self.fact_cache:
            parsed = req['parsed']
            segments = resolve_segments(self.engine.db, parsed, None, 5)
            data = facts(self.engine.db, segments, max(req['years'], default=9999), req['years'], req['cutoff'])
            self.fact_cache[key] = segments, data
        segments, data = deepcopy(self.fact_cache[key])
        cards = []
        for kind in ('inspection_history', 'structures', 'maintenance_history', 'traffic'):
            for row in data[kind]:
                rid = row.get('source_record_id')
                if rid:
                    record = self.source(rid)
                    if kind == 'inspection_history':
                        record['status'] = {k: row.get(k) for k in ('source_table_type', 'spatial_granularity',
                           'evaluation_year','inspection_date','available_time_status','pssi','dr_standard_pct',
                           'maintenance_history_raw','maintenance_history_status')}
                    if kind == 'structures':
                        record['status'] = {k:row.get(k) for k in ('has_thickness_conflict','thickness_conflict_detail',
                          'start_stake_m','end_stake_m','surface_thickness_cm','parsed_surface_layers_sum_cm')}
                    cards.append({'module':1, 'kind':kind, **record})
                elif kind == 'maintenance_history':
                    cards.append({'module':1, 'kind':kind, 'locator': row.get('sample_source_locator'),
                                  'raw':{k:row.get(k) for k in ('event_id','reported_year','raw_measure_name','event_status')}})
        # Return duplicate rows just once, with original spatial precision.
        unique = {canonical(c): c for c in cards}
        if req['strict']:
            unique['availability'] = {'module':1,'kind':'availability_filter',
                    'text':f"截止日{req['cutoff']}，资料须有可核实可用日期；未知可用日期的记录已排除。",
                    'source':'structured.facts strict availability gate'}
        return list(unique.values()), segments, data

    def norms(self, question, req):
        key = question
        if key not in self.norm_cache:
            query = question.split('。',1)[-1] if req['parsed']['stakes'] else question
            self.norm_cache[key] = self.index.search(query, standard=req['standard'], cutoff=req['cutoff'],
                 strict=req['strict'], include_pending_standards=False, limit=10,
                 use_reranker=True, clause_adj=None, char_budget=None)
        hits = self.norm_cache[key]
        cards = [{'module':2,'kind':'normative_clause','clause_id':h['id'], 'standard':h['standard'],
                  'clause_number':h['clause_number'],'locator':h['locator'],'text':h['raw_text']}
                 for h in hits[:8]]
        return cards, hits

    def rules(self, req, data):
        from pavement_knowledge.reasoning.rule_engine import infer
        values = {'highway_grade':'expressway'}
        pqi = [r for r in data.get('inspection_history',[]) if r['source_table_type']=='PQI']
        if pqi:
            row = max(pqi, key=lambda r:r['evaluation_year'])
            values['pavement_type'] = row['pavement_type']
            for key,col in [('pci','pci_standard'),('rqi','rqi'),('rdi','rdi'),('sri','sri')]:
                if row[col] is not None:
                    values[key] = {'value':row[col], 'unit':'index_0_100'}
        for key,value in req['public_features'].items():
            if key in ('pre_pci_standard','pre_rqi','pre_rdi','pre_sri'):
                values[key.removeprefix('pre_').replace('pci_standard','pci')] = {'value':value,'unit':'index_0_100'}
        cards = []
        for treatment in req['parsed']['treatment_ids']:
            verdict = infer(treatment, values, self.engine.rules, self.engine.fields, cutoff=req['cutoff'],
                            standard=req['standard'], strict=req['strict'],
                            qualification=self.settings.get('rule_qualification',{}))
            if verdict['rules']:
                cards.append({'module':3,'kind':'approved_rule','raw':verdict})
                for r in verdict['rules']:
                    clause = self.engine.index.clauses.get(r['clause_id'])
                    if clause:
                        cards.append({'module':3,'kind':'rule_source','clause_id':clause['id'],
                                     'locator':clause['page_or_location'],'text':clause['raw_text']})
        return cards

    def cases(self, question, req, data):
        from pavement_knowledge.retrieval.similarity import search_cases
        from pavement_knowledge.retrieval.text import semantic_text
        features = dict(req['public_features'])
        pqi = [r for r in data.get('inspection_history',[]) if r['source_table_type']=='PQI']
        if pqi:
            row = max(pqi,key=lambda r:r['evaluation_year'])
            raw = self.source(row['source_record_id'])['raw']
            features.update({'pre_pavement_type':row['pavement_type'],
                    'pre_structure_category':{'路基':'subgrade','桥梁':'bridge','隧道':'tunnel'}.get(raw.get('构造物'),'unknown'),
                    **{'pre_'+k:row.get(k) for k in ('pci_standard','rqi','rdi','sri')},
                    'pre_distress_observation_status':row['distress_observation_status']})
            # Take base category from the aligned structure, preserving its background granularity.
            if data.get('structures'):
                features['pre_base_category'] = data['structures'][0].get('base_category')
            ins_ids={r['inspection_id'] for r in data['inspection_history'] if r['evaluation_year']==row['evaluation_year']}
            features['pre_distress_items'] = [{k:r.get(k) for k in ('distress_code','severity','unit','measured_value','is_patch_trace')}
                  for r in data.get('distress',[]) if r['inspection_id'] in ins_ids]
        if not req['needs_cases']:
            return [], [], {'not_requested':1}
        if not any(k.startswith('pre_') for k in features):
            return [{'module':4,'kind':'case_search_status','text':'查询工况不足，需提供前测构造物、路面类型、指标或病害。'}], [], {'missing_query_features':1}
        if req['strict']:
            return [{'module':4,'kind':'case_search_status','text':f"严格截止日{req['cutoff']}。案例库未有可核实的入档日期，未知可用性的候选已排除。"}], [], {'unknown_availability':len(self.engine.cases)}
        key=canonical(features)
        if key not in self.case_cache:
            phrase=semantic_text(features)
            if phrase not in self.engine.index.semantic:
                self.engine.index.semantic[phrase]=self.engine.index.vector(phrase)
            query={'retrospective_pre_state_features':features,'decision_time_retrieval_features':{}}
            found, skipped = search_cases(query, self.engine.cases.values(), self.settings,
                    self.engine.index.semantic, 'unit_subcase', None, 'retrospective', 10, False)
            self.case_cache[key]=found,skipped
        found,skipped=self.case_cache[key]
        cards=[]
        for h in found[:5]:
            case=self.engine.cases[h['case_id']]
            cards.append({'module':4,'kind':'historical_case','case_id':h['case_id'],
                          'group':h['case_group_id'],'locator':h['locator'],
                          'pre_state':{k:v for k,v in case['retrospective_pre_state_features'].items() if k.startswith('pre_') or k in ('before_eval_year','route_id','segment_id','direction_code','lane_code','start_stake_m','end_stake_m')},
                          'source_id':case['provenance']['primary_source_record_id'],
                          'historical_measure':case['historical_action_and_post_observations']['raw_measure_name'],
                          'note':'养护标注年前测代理，非确认施工日；前测用于匹配，历史措施仅供调阅。'})
        if not found:
            cards.append({'module':4,'kind':'case_search_status','text':'冻结库的当前检索条件下未找到合格候选，不能推断工程上无可比案例。'})
        return cards,found,skipped

    def retrieve(self, item, method):
        req=visible_request(item['question'],self.engine.routes,self.engine.taxonomy,self.engine.concepts)
        allowed=METHODS[method]
        cards=[]; calls=[]; data={}; segments=[]; hits=[]; ranked=[]; skips={}
        start=perf_counter()
        if 1 in allowed:
            value,segments,data=self.facts(req);cards+=value;calls.append(1)
        if 2 in allowed:
            value,hits=self.norms(item['question'],req);cards+=value;calls.append(2)
        if 3 in allowed:
            cards+=self.rules(req,data);calls.append(3)
        if 4 in allowed:
            value,ranked,skips=self.cases(item['question'],req,data);cards+=value;calls.append(4)
        # Round robin across channels prevents one source type consuming all evidence space.
        buckets={m:[c for c in cards if c['module']==m] for m in allowed}
        fair=[]
        for pos in range(max((len(b) for b in buckets.values()),default=0)):
            fair.extend(b[pos] for b in buckets.values() if pos<len(b))
        bounded=bounded_cards(fair)
        assert all(c['module'] in allowed for c in bounded)
        return {'id':item['id'],'method':method,'question':item['question'],'instructions':item['instructions'],
                'allowed_modules':allowed,'calls':calls,'request':req,'cards':bounded,
                'evidence_chars':len(canonical(bounded)), 'retrieval_ms':round((perf_counter()-start)*1000,2),
                'clause_candidates':[{'id':h['id'],'locator':h['locator']} for h in hits],
                'case_candidates':ranked,'case_filter_counts':skips,
                'approved_edges':sum(e['review_status']=='approved' for e in self.edges)}
