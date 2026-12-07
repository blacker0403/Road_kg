from types import SimpleNamespace

import pytest

from pavement_knowledge.evaluation.four_module import EvidenceRunner, METHODS, bounded_cards, canonical, visible_request


@pytest.mark.parametrize('method', list(METHODS))
def test_disabled_modules_are_never_queried(method):
    runner=EvidenceRunner.__new__(EvidenceRunner)
    runner.engine=SimpleNamespace(routes=[], taxonomy=[], concepts={'performance_indicators':[], 'distress_types':[]})
    runner.edges=[]
    def get(module):
        assert module in METHODS[method]
        return {'module':module,'text':'证据'}
    runner.facts=lambda req: ([get(1)],[],{})
    runner.norms=lambda q, req: ([get(2)],[])
    runner.rules=lambda req, data: [get(3)]
    runner.cases=lambda q, req, data: ([get(4)],[],{})
    result=runner.retrieve({'id':'Q00001','question':'请查养护规范','instructions':'提供证据'},method)
    assert result['calls']==METHODS[method]
    assert {c['module'] for c in result['cards']}==set(METHODS[method])


def test_budget_counts_serialized_metadata_and_whole_cards():
    result=bounded_cards([{'module':1,'text':'内容'*100},{'module':2,'text':'短文'}],budget=100)
    assert len(canonical(result))<=100
    assert result==[{'module':2,'text':'短文','id':'E1'}]


def test_strict_date_and_visible_summary_are_parsed_without_private_keys():
    concepts={'performance_indicators':[], 'distress_types':[]}
    req=visible_request('截至2023年12月31日当时，请依据JTG 5421—2018查询。',[],[],concepts)
    assert req['strict'] and req['cutoff']=='2023-12-31'
    assert req['standard']=='JTG 5421-2018'
    assert not req['public_features']
    req=visible_request('业务方提供的前测摘要为沥青、路基、半刚性基层，PCI 94.2。请找案例。',[],[],concepts)
    assert req['public_features']['pre_pci_standard']==94.2
    assert req['public_features']['pre_base_category']=='semi_rigid_base'


def test_external_evaluation_scrubs_identifiers_and_restores_engineering_values():
    from pavement_knowledge.evaluation.evaluation_privacy import EvaluationPrivacy
    payload={'question':'新博 G0422上行A车道 K938+100–K938+200，核对RQI。',
             'evidence':[{'id':'E1','locator':'data/raw/新博/路面.xlsx#sheet=汇总!R10',
             'raw':{'管养单位':'某养护公司','桥隧名称':'样例桥','起点桩号':938100.0,'终点桩号':938200.0,'RQI':95.37}}]}
    p=EvaluationPrivacy(payload);safe=p.transform(payload)
    audit=p.audit(safe)
    assert not audit['road_names_present']
    assert '某养护公司' not in canonical(safe) and '样例桥' not in canonical(safe)
    assert safe['evidence'][0]['raw']['起点桩号']==1938100
    assert safe['evidence'][0]['raw']['RQI']==95.37
    assert p.transform(safe,restore=True)==payload


def test_numeric_stake_aliases_preserve_geometry_and_metric_units():
    from pavement_knowledge.evaluation.evaluation_privacy import EvaluationPrivacy
    payload={'question':'对照K262+340–K264+900，面积375㎡，长度100m，PSSI空白。',
             'raw':{'起点桩号':262340,'终点桩号':264900,'pssi':None,'depth_cm':5}}
    p=EvaluationPrivacy(payload);safe=p.transform(payload)
    assert safe['raw']['终点桩号']-safe['raw']['起点桩号']==2560
    assert safe['raw']['pssi'] is None and safe['raw']['depth_cm']==5
    assert '375㎡' in safe['question'] and '100m' in safe['question']
    assert p.transform(safe,restore=True)==payload


def test_two_explicit_years_do_not_gain_a_third_year():
    concepts={'performance_indicators':[], 'distress_types':[]}
    r=visible_request('请核对2021年和2022年两年的RQI。',[],[],concepts)
    assert r['years']==[2021,2022]
    r=visible_request('回顾2022年档案，核对连续两年RQI。',[],[],concepts)
    assert r['years']==[2021,2022]


def test_all_method_contexts_receive_identical_anonymized_question():
    from pavement_knowledge.evaluation.evaluation_privacy import EvaluationPrivacy
    question='新博 G0422上行A车道 K938+100–K938+200，请查PQI。'
    bare={'question':question,'evidence':[]}
    rich={'question':question,'evidence':[{'raw':{'管养单位':'某养护公司','路段名称':'新博_G0422','桥隧名称':'某桥'}}]}
    a=EvaluationPrivacy(bare,identity_key=b'test').transform(bare)
    d=EvaluationPrivacy(rich,identity_key=b'test').transform(rich)
    assert a['question']==d['question']


def test_private_stake_values_do_not_change_equal_metric_values():
    from pavement_knowledge.evaluation.evaluation_privacy import EvaluationPrivacy
    value={'question':'PCI为100，交通量为10498辆/日。',
           'raw':{'start_stake_m':100,'end_stake_m':10498,'raw_start_stake':'100.0','PCI':100,'交通量':10498}}
    p=EvaluationPrivacy(value,identity_key=b'test');masked=p.transform(value)
    assert masked['question']==value['question']
    assert masked['raw']['PCI']==100 and masked['raw']['交通量']==10498
    assert masked['raw']['raw_start_stake']=='1000100.0'
    assert p.transform(masked,restore=True)==value


def test_restored_meter_and_kilometre_notation_keep_model_formatting():
    from scripts.experiments.repair_evaluation_identity_frame import restore_text,position_notation
    values={334200,334300,291674,291962}
    text='起点1334200、终点1,334,300，K1291+674–K1291+962。PCI100，深度6cm。'
    expected='起点334200、终点334300，K291+674–K291+962。PCI100，深度6cm。'
    assert restore_text(text,values)==expected
    assert restore_text(expected,values)==expected
    # A model that writes a bare K plus metre count retains that formatting error.
    assert restore_text('K1334200',values)=='K334200'
    payload={'reference':'291674–291962 m','evidence':[{'start_stake_m':291674,'end_stake_m':291962}]}
    assert position_notation(payload)['reference']=='K291+674–K291+962 m'


def test_case_gain_uses_returned_card_grade_and_counts_group_once():
    from scripts.experiments.summarize_four_module_evaluation import discounted_case_gain
    grades={'weak':0,'strong':3}
    assert discounted_case_gain([('weak','same_group')],grades)==0
    assert discounted_case_gain([('strong','same_group')],grades)==7
    assert discounted_case_gain([('weak','same_group'),('strong','same_group')],grades)==0


def test_review_path_masking_keeps_adjacent_prose_and_does_not_edit_answer():
    from pavement_knowledge.evaluation.evaluation_privacy import EvaluationPrivacy
    from scripts.experiments.review_four_module_evaluation import review_payload
    locator='data/raw/example/data.xlsx#sheet=PQI!R448'
    q={'question':'查PSSI','reference':'PSSI为91.18','criteria':{'support':'来源支持'},
       'scope_state':None,'cell_probes':[],'required_missing':[]}
    ctx={'cards':[{'id':'E1','locator':locator,'raw':{'PSSI':91.18}}]}
    run={'answer':'来源（'+locator+'）记录PSSI=91.18[E1]。'}
    original=run['answer']
    payload=review_payload(q,ctx,run)
    assert run['answer']==original
    masked=EvaluationPrivacy(payload).transform(payload)
    assert '）记录PSSI=91.18[E1]' in masked['answer']
    assert 'data/raw/' not in masked['answer']
    run={'answer':'PSSI=91.18[E1]。'}
    assert review_payload(q,ctx,run)['answer']==run['answer']


def test_case_report_duplicate_group_does_not_promote_later_positive(tmp_path,monkeypatch):
    from scripts.experiments import report_four_module_evaluation as report
    from pavement_knowledge.evaluation.research_support import write_jsonl
    out=tmp_path/'results'
    (out/'formal').mkdir(parents=True)
    package=tmp_path/'data/benchmark/four_modules_v2/reviewer'
    package.mkdir(parents=True)
    write_jsonl(package/'cases.jsonl',[{'id':'Q1','group':'QUERY_GROUP'}])
    candidates=[{'case_id':'a','case_group_id':'GROUP_1'},
                {'case_id':'b','case_group_id':'GROUP_1'},
                {'case_id':'c','case_group_id':'GROUP_2'}]
    write_jsonl(out/'formal/case_ranker_runs.jsonl',[
        {'id':'Q1','method':method,'candidates':candidates} for method in ['E3-5','E3-6','E3-7']])
    write_jsonl(out/'formal/pooled_cases.jsonl',[
        {'id':'Q1','case_id':c['case_id'],'group':c['case_group_id'],'grade':grade}
        for c,grade in zip(candidates,[0,0,3])])
    monkeypatch.setattr(report,'ROOT',tmp_path)
    monkeypatch.setattr(report,'OUT',out)
    rows=report.case_summary()
    assert all(r['ndcg5']==0.5 and r['hit5']==1 for r in rows)
