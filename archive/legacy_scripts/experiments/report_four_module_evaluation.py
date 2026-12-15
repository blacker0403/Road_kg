"""Render source-backed local evaluation tables, audit notes and paper figures."""
from collections import Counter, defaultdict
import json
import sys
from pathlib import Path
from math import log2

from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.four_module import METHODS, fingerprint
from pavement_knowledge.evaluation.research_support import read_jsonl, write_json, write_csv

ROOT=find_project_root();OUT=ROOT/'results/research/four_module_evaluation'
sys.path.insert(0,str(ROOT))
from scripts.experiments.summarize_four_module_evaluation import discounted_case_gain,interval


def percent(value):
    return '不可评价' if value is None else f'{100*value:.1f}%'


def case_summary():
    path=OUT/'formal/case_ranker_runs.jsonl'
    if not path.exists():return []
    labels={(r['id'],r['case_id']):r for r in read_jsonl(OUT/'formal/pooled_cases.jsonl')}
    results=[]
    for row in read_jsonl(path):
        groups={}
        for (qid,cid),r in labels.items():
            if qid==row['id'] and type(r['grade']) is int:
                groups[r['group']]=max(groups.get(r['group'],0),r['grade'])
        has_positive=any(g>=2 for g in groups.values())
        pool_unknown=any(r['grade']=='U' for (qid,cid),r in labels.items() if qid==row['id'])
        ranked=row['candidates'][:10]
        unknown=sum(labels.get((row['id'],c['case_id']),{}).get('grade','U')=='U' for c in ranked)
        result={'id':row['id'],'method':row['method'],'has_positive':has_positive,'unknown':unknown}
        for k in (5,10):
            ideal=sorted(groups.values(),reverse=True)[:k]
            denom=sum((2**g-1)/log2(i+2) for i,g in enumerate(ideal))
            actual={cid:r['grade'] for (qid,cid),r in labels.items() if qid==row['id'] and type(r['grade']) is int}
            dcg=discounted_case_gain([(c['case_id'],c['case_group_id']) for c in ranked],actual,k)
            result[f'ndcg{k}']=dcg/denom if denom and has_positive and not unknown and not pool_unknown else None
            result[f'hit{k}']=int(any(actual.get(c['case_id'],0)>=2 for c in ranked[:k])) if has_positive else None
        results.append(result)
    write_csv(OUT/'case_ranker_per_query.csv',results)
    summary=[]
    for method in ('E3-5','E3-6','E3-7'):
        rows=[r for r in results if r['method']==method]
        entry={'method':method,'queries':len(rows),'positive_queries':sum(r['has_positive'] for r in rows)}
        for metric in ('ndcg5','ndcg10','hit5','hit10'):
            values=[r[metric] for r in rows if r[metric] is not None]
            entry[metric]=sum(values)/len(values) if values else None
            entry[metric+'_n']=len(values)
        summary.append(entry)
    write_json(OUT/'case_ranker_summary.json',summary)
    qgroups={q['id']:q['group'] for q in read_jsonl(ROOT/'data/benchmark/four_modules_v2/reviewer/cases.jsonl')}
    comparisons=[]
    for alternative in ('E3-6','E3-7'):
        for metric in ('ndcg5','ndcg10','hit5'):
            pairs=[]
            for qid in sorted({r['id'] for r in results}):
                left=next(r[metric] for r in results if r['id']==qid and r['method']==alternative)
                right=next(r[metric] for r in results if r['id']==qid and r['method']=='E3-5')
                if left is not None and right is not None:pairs.append({'group':qgroups[qid],'delta':left-right})
            comparisons.append({'left':alternative,'right':'E3-5','metric':metric,**interval(pairs,'delta')})
    write_json(OUT/'case_ranker_comparisons.json',comparisons)
    return summary


def main():
    formal=OUT/'formal/summary.json'
    if not formal.exists():
        raise SystemExit('正式测评尚未完成，报告留待正式汇总后生成。')
    summary=json.loads(formal.read_text());rankers=case_summary()
    all_rows={r['method']:r for r in summary['methods'] if r['task']=='ALL'}
    t6={r['method']:r for r in summary['methods'] if r['task']=='T6'}
    contexts=read_jsonl(OUT/'formal/contexts.jsonl')
    runs={(r['id'],r['method']):r for r in read_jsonl(OUT/'formal/runs.jsonl')}
    equivalent=defaultdict(list)
    for c in contexts:
        equivalent[c['id'],fingerprint({'question':c['question'],'instructions':c['instructions'],'evidence':c['cards']})].append(c['method'])
    same=[v for v in equivalent.values() if len(v)>1]
    variability=[]
    for (qid,key),methods in equivalent.items():
        if len(methods)>1:
            outputs={runs[qid,m]['answer'] for m in methods}
            variability.append({'id':qid,'methods':methods,'distinct_outputs':len(outputs)})
    write_json(OUT/'identical_input_audit.json',variability)
    if summary['pending']:
        raise SystemExit('存在待裁决答卷，最终通过率报告等待评分完成。')
    for split in ('simplified','controlled'):
        if not (OUT/split/'summary.json').exists():
            raise SystemExit(split+'补充测评未完成，不生成完整交付报告。')
    plot(summary,t6)
    md=['# 四类养护知识贡献实验测评报告','','2026-12-06。本轮采用DeepSeek V4 Flash 统一答题及辅助评审，Codex 核查实验权限、来源、评分流程与典型答卷。道路、单位、来源路径和桩号经过本地去标识处理，授权后的必要片段通过 DeepSeek API 处理，引用在本地恢复。结果属于单模型辅助评价，独立工程师一致性尚无数据。','','## 运行与参考范围','',
        '- 开发集 20 题、七组 140 个运行单元；正式集 96 题、七组 672 个运行单元。一次正式运行，温度 0、种子 42。',
        '- 正式题按 49 个连通组登记，综合题为 32 题、21 组。每题跨组配对，置信区间按连通组重采样 2,000 次。',
        '- 请求模型为 deepseek-v4-flash，服务端记录标识为 deepseek-flash。私有参考答案用于评审；作答器只接收公开题面和有权限的检索证据。',
        f"- 正式运行技术失败 {summary['errors']} 项，待完成评审 {summary['pending']} 项。越权证据 {summary['permission_violations']} 项，证据预算越界 {summary['budget_violations']} 项，答复中的无效证据编号 {summary['invalid_citations']} 个。",
        '- 全部规范跨条款候选边仍按冻结时审核状态运行。启用边为 0，因此本轮无法估计沿已审核跨条款边扩展的增量。规则引擎只调用已启用规则。',
        f"- 出现 {len(variability)} 组同题同输入的重复条件，其中 {sum(v['distinct_outputs']>1 for v in variability)} 组产生不同文本。相关差异须与模块新增证据结合解释。",'',
        '## 主比较与各组结果','','完整通过要求逐项判据全部通过、所问四态与参考一致。漏答、空答和技术失败保留在分母，未裁决评分保留待审。','','| 配置 | 全部题通过 | 综合题通过 | 综合题通过率的组重采样 95% 区间 |','|---|---:|---:|---|']
    for method in METHODS:
        a=all_rows[method];r=t6[method];ci=r['complete_pass']['ci95']
        ci_text='待审' if ci is None else f'{percent(ci[0])}–{percent(ci[1])}'
        md.append(f"| {method} | {a['passed']}/{a['questions']} | {r['passed']}/{r['questions']} | {ci_text} |")
    md+=['','①工程事实；②规范原文；③图谱与规则；④历史案例。A=②，B=②③，C=①②③，D=①②③④，E=①②④，F=②③④，G=①③④。']
    primary=next(r for r in summary['comparisons'] if r['left']=='D' and r['right']=='A' and r['task']=='T6')
    md+=['',f"D−A的综合题通过率差为 {100*primary['mean']:.1f} 个百分点，95%区间为 {100*primary['ci95'][0]:.1f}–{100*primary['ci95'][1]:.1f} 个百分点。逐题胜、平、负为 {primary['wins']}、{primary['ties']}、{primary['losses']}。该差异仅描述本次模型、材料与AI辅助判据下的结果。",'',
         '主比较衡量扩大知识访问后的业务可答性。A组无法读取综合题所需的原表事实，D−A的差异不能单独归因于时空关联、图谱或融合算法创新。','','## 规范、事实与初判','','| 配置 | 登记条款组定位覆盖 | 原表来源覆盖 | 闭合事实槽 F1 | 必要缺项 F1 | 四态 Macro F1 | 错误放行 |','|---|---:|---:|---:|---:|---:|---|']
    for method,a in all_rows.items():
        w=a['wrong_release'];n=w['n'];wrong=round(w['mean']*n) if n else 0
        md.append(f"| {method} | {percent(a['clause_coverage']['mean'])} | {percent(a['fact_source_recall']['mean'])} | {percent(a['closed_fact_f1'])} | {percent(a['missing_f1'])} | {percent(a['state_macro_f1'])} | {wrong}/{n} |")
    md+=['','规范定位覆盖按题本登记的同版本来源组统计；原表覆盖按登记源记录统计。闭合事实槽与缺项的语义匹配由同一辅助评审模型判断，完整逐条记录保留在 reviews.jsonl。闭合槽仅覆盖预先登记的字段；全部断言的精度仍受模型评审误差影响。错误放行的正式风险题分母为15，但仅来自4个连通组；零观察不能解释为零风险。3个适用正例只确认局部病害与方法类别。','','## 案例供给与排序','',f"补池标签分布为 {summary['case_pool_grades']}。U 保留未知；种子之外的候选按匿名养护前工况辅助评审。排序主结果仅纳入已判完且有正例的查询，需同时查看分母。",'',
         '| 排序配置 | 查询数 | 有正例查询数 | 可评 nDCG@5 查询数 | nDCG@5 | 前五命中相关工程组 |','|---|---:|---:|---:|---:|---:|']
    for r in rankers:
        score='不可评价' if r['ndcg5'] is None else f"{r['ndcg5']:.4f}"
        md.append(f"| {r['method']} | {r['queries']} | {r['positive_queries']} | {r['ndcg5_n']} | {score} | {percent(r['hit5'])} |")
    md+=['','E3-5为固定权重与工程组去重，E3-6采用任务权重与工程组去重，E3-7采用任务权重与MMR。nDCG可评查询仅5题、2个连通组，本轮没有建立任务赋权或MMR优于固定权重的结论。案例排序的同题配对差异及组重采样区间见case_ranker_comparisons.json。正式逐项表同时保留U置0与U置3的nDCG敏感性结果，主结果保留U原值。']
    alignment=json.loads((OUT/'alignment_source_summary.json').read_text())
    md+=['','## 时空关联专项','',f"简单桩号与年份查询找回 {alignment['stake_year_only']['hits']}/{alignment['stake_year_only']['reference_sources']} 条登记来源，语义检索交付 {alignment['semantic_delivered']['hits']}/{alignment['semantic_delivered']['reference_sources']} 条。逐题记录见 alignment_source_checks.jsonl。其他返回行尚未全部逐项标为负例，来源覆盖指标不能推导关联 Precision。",'',
         '## 证据边界与复现','',
         '- 生成答卷的坐标还原曾出现遗漏，已按实际输入映射作确定性恢复，并对受影响评分重新评审。原始答卷和修复清单保存在 identity_frame_v0 和 identity_restore_audit.jsonl，主实验生成请求没有重跑。',
         '- 余额不足造成的中断记录已保留，恢复后续跑未取得有效响应的补充输入，中断不计作模型性能。',
         '- 题本包含 8 道开发模板接触史已登记的题。独立性敏感性分析需查看剔除这 8 题后的结果。',
         '- 2 道严格历史题的目标及候选可用时间缺证。历史正例检索准确率保持不可评价。',
         '- 启用规则的来源此前进入过评价材料，已审核跨条款边为 0。规则与图谱方法贡献需按实际覆盖范围解释。',
         '- 工程点位来自新博与河惠莞；当前地区和工况覆盖限制了外推范围。',
         '- 作答与辅助评审使用同一模型，参考由参与编题的 Codex 审读。辅助评审结果需要结合逐条记录和抽查使用，不能填报独立人类评审一致性。',
         '- 耗时属于预构建上下文后的API 答题调用，包含当次服务排队情况。检索存在共用候选缓存，冷启动和部署级时延另需专门测量。','',
         '在仓库根目录执行 `.venv/bin/python scripts/experiments/evaluate_four_modules.py` 可续跑全部阶段。冻结代码或数据变化时使用新的运行版本，保留本轮记录。','','逐条产物位于 development 和 formal 子目录，包含 contexts、runs、reviews、pooled_cases、per_item_metrics、summary。方法开关见 freeze.json，原件核验见 source_verification.json，配对差异见 formal/comparison.csv。论文图位于 figures 子目录。']
    md+=supplement_sections()
    md+=efficiency_sections(contexts,runs)
    md+=audit_sections()
    md+=contribution_sections(summary)
    review_book()
    quality_figure(summary)
    (OUT/'测评报告.md').write_text('\n'.join(md)+'\n')
    print('测评报告和图表已生成',flush=True)


def plot(summary,t6):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    configure_report_fonts()
    directory=OUT/'figures';directory.mkdir(exist_ok=True)
    names=list(METHODS);values=[100*t6[m]['complete_pass']['mean'] for m in names]
    errors=[[values[i]-100*t6[m]['complete_pass']['ci95'][0] for i,m in enumerate(names)],
            [100*t6[m]['complete_pass']['ci95'][1]-values[i] for i,m in enumerate(names)]]
    fig,ax=plt.subplots(figsize=(7,4.5))
    ax.bar(names,values,color=['#46749A' if m!='D' else '#238777' for m in names],yerr=errors,capsize=4)
    ax.set_ylim(0,100);ax.set_ylabel('综合题完整通过率（%）');ax.set_xlabel('知识模块配置')
    ax.spines[['top','right']].set_visible(False)
    fig.tight_layout()
    for ext in ('png','pdf'):fig.savefig(directory/f't6_complete_pass.{ext}',dpi=200)
    plt.close(fig)

def supplement_sections():
    lines=['','## 精简调用与受控测试','']
    path=OUT/'simplified/summary.json'
    if path.exists():
        lines+=['精简策略仅按可见题面关键词选择①或①②，未使用题型、答案或评分选模块。对应54道原正式题各生成一份补充答卷。',
                '','| 配置 | 配对题数 | 连通组数 | 相对D的通过率差 | 95%区间 | 新增错误放行 | 3个百分点非劣条件 |',
                '|---|---:|---:|---:|---|---:|---|']
        for row in json.loads(path.read_text()):
            ci=row.get('ci95')
            bounds='不可评价' if ci is None else percent(ci[0])+'–'+percent(ci[1])
            lines.append(f"| {row['method']} | {row['n']} | {row['groups']} | {percent(row['mean'])} | {bounds} | {row['new_wrong_releases']} | {'满足' if row['noninferiority_supported'] else '未获支持'} |")
        lines+=['','H1仅取工程事实，H12取工程事实和规范原文。零损失小样本另用独立组的单侧95%二项上限核查，结果保存在simplified/summary.json。']
    path=OUT/'controlled/summary.json'
    if path.exists():
        control=json.loads(path.read_text())
        lines+=['',f"受控行为测试共 {control['inputs']} 个输入，单题通过 {control['pass']} 个，六组配对中两版均通过 {control['both_variants_pass']} 组。",
                '输入从116题之外的6个原始点位取背景，字段和元数据按受控方案设定，分别考查空白与零、同年冲突、方向错配、可用日期、厚度冲突及5℃严格边界。构造标签及原始来源另存，不计入96题主指标。']
        if 'text_state_correct' in control:
            lines += [f"正文判据和所表达四态符合预设的有 {control['text_state_correct']} 份，正文与state字段相互不一致 {control['state_text_disagreements']} 份。另有答卷将“受控输入不能充当真实实测”扩大到限定核查本身，须结合controlled/受控测试复核.md解释；严格通过率不能单独作为规范理解能力的估计。"]
    path=OUT/'formal/summary.json'
    if path.exists():
        data=json.loads(path.read_text())
        lines+=['','## 留出路段与接触史敏感性','',
                '| 路段 | T6配对题数 | 连通组 | D−A通过率差 | 95%区间 |','|---|---:|---:|---:|---|']
        for r in data['comparisons']:
            if r.get('route'):
                ci=r['ci95'];lines.append(f"| {r['route']} | {r['n']} | {r['groups']} | {percent(r['mean'])} | {percent(ci[0])}–{percent(ci[1])} |")
        lines+=['','| 配置 | 剔除接触史关联组后的T3题数 | 通过数 |','|---|---:|---:|']
        for r in data['methods']:
            if r['task']=='T3_unexposed':lines.append(f"| {r['method']} | {r['questions']} | {r['passed']} |")
    lines+=['','逐题评分见[正式集逐题评审结果](正式集逐题评审结果.md)。']
    return lines


def audit_sections():
    lines=['','## 本地复核与评分订正','']
    path=OUT/'source_transport_fix.json'
    if path.exists():
        repair=json.loads(path.read_text())
        lines += [f"评审传输中为已知来源路径补充分隔，防止把其后的工程描述一起匿名化；正式集 {len(repair['splits']['formal']['affected_pairs'])} 个评分输入重新核验或评审。修复仅作用于评分侧表示，原始答卷不变。修复前评审保存在reviews_before_source_transport_fix.jsonl。",'']
    path=OUT/'execution_audit.json'
    if path.exists():
        audit=json.loads(path.read_text())
        formal=audit['splits']['formal']
        lines += [f"正式集机械核验{'通过' if audit['checks_passed'] else '未通过'}：冻结文件漂移 {len(audit['frozen_drift'])} 项；正式输入重建不一致 {formal['current_encoder_replay_mismatches']} 项。核验涵盖模块权限、序列化预算、实际输入指纹、同题匿名题面一致性、答卷确定性坐标还原与评审输入指纹。作答并发保持4；辅助评审续跑并发12，模型及评分提示未变。",
                  '', '开发集保留前期校准版本，不能与正式集汇总为同一冻结运行；其脱敏版本与正式版本不同，旧输入指纹不应由当前编码器强行重写。详见execution_audit.json。']
    path=OUT/'codex_adjudications.jsonl'
    if path.exists():
        rows=[r for r in read_jsonl(path) if r['split']=='formal']
        applied=sum(r.get('apply_to_current',True) for r in rows)
        lines += ['',f"Codex登记 {len(rows)} 条来源复核订正意见，本次汇总实际应用 {applied} 条。路径分隔修复后的模型重新评分已纠正同项，旧意见作为审计历史保留。记录含答卷哈希、判据及理由，见codex_adjudications.jsonl；未改写答卷或参考答案。这属于参与编题的AI复核。"]
    path=OUT/'codex_audit_findings.jsonl'
    if path.exists():
        rows=read_jsonl(path)
        lines += ['','按种子20261206从T1—T6各抽两题、每题查看A和D，共24份答卷。抽查不能代替独立工程师审核，以下为来源核对与需保留的问题：','',
                  '| 题号 | 来源核对与答卷问题 |','|---|---|']
        for r in rows:
            lines.append('| '+r['id']+' | '+r['finding'].replace('|','｜').replace('\n',' ')+' |')
    return lines


def efficiency_sections(contexts,runs):
    import numpy as np
    lines=['','## 调用与作答耗时','',
           '| 配置 | 每题模块调用数 | 平均证据字符数 | API耗时中位数（秒） | P95（秒） | 有效计时数 |',
           '|---|---:|---:|---:|---:|---:|']
    for method in METHODS:
        rows=[c for c in contexts if c['method']==method]
        times=[r['duration_ms']/1000 for (qid,m),r in runs.items() if m==method and r.get('duration_ms') is not None]
        lines.append(f"| {method} | {sum(len(c['calls']) for c in rows)/len(rows):.1f} | {sum(c['evidence_chars'] for c in rows)/len(rows):.0f} | {float(np.median(times)):.2f} | {float(np.quantile(times,.95)):.2f} | {len(times)} |")
    lines+=['','计时含正式调用中的失败与当次服务排队，不含预先生成上下文的检索耗时。辅助评审耗时不计入作答效率。API请求名与响应名已留档，但服务端没有提供可冻结的权重版本；跨日期复现以保存的逐题观察为准。']
    return lines


def contribution_sections(summary):
    selected=[('B','A','T2'),('C','B','T3'),('D','C','T5'),('D','E','T6'),('D','G','T2')]
    lines=['','## 论文章节可采用的结论范围','',
           '| 比较 | 题类 | 题数/连通组 | 通过率差（百分点） | 组重采样95%区间（百分点） |',
           '|---|---|---:|---:|---|']
    for left,right,task in selected:
        r=next(c for c in summary['comparisons'] if c['left']==left and c['right']==right and c['task']==task and not c.get('route'))
        lo,hi=r['ci95']
        lines.append(f"| {left}−{right} | {task} | {r['n']}/{r['groups']} | {100*r['mean']:.1f} | {100*lo:.1f}–{100*hi:.1f} |")
    lines+=['',
            '这些是预先列出的解释性比较。规范原文与目标事实的访问价值有实测证据；案例加入后的差异需结合可比正例、未知标签及少量连通组解释。B−A在T2未观察到通过差异，D−E在T6的区间含0，不能据此认定图谱规则有独立增益。',
            '', '相同资料下的时空关联专项仍为简单匹配找回19/22、语义交付18/22，没有支持语义方法优于该基线。已审核跨条款边为0，图关系扩展增益不可评价。当前实验支持将知识层写成有方法、对照和错例的一章，但不足以把四个模块各自宣称为已验证创新。独立工程师复核、可用时间凭据与新增留出验证仍是论文证据缺口。']
    return lines


def review_book():
    questions={q['id']:q for q in read_jsonl(ROOT/'data/benchmark/four_modules_v2/reviewer/cases.jsonl')}
    metrics={(r['id'],r['method']):r for r in read_jsonl(OUT/'formal/per_item_metrics.jsonl')}
    lines=['# 正式集逐题评审结果','','AI辅助判据与逐条理由。原始答复见formal/runs.jsonl，实际交付证据见formal/contexts.jsonl；按同一题号和配置对应。']
    for item in read_jsonl(ROOT/'data/benchmark/four_modules_v2/answerer/formal.jsonl'):
        q=questions[item['id']]
        lines+=['','## '+item['id'],'',item['question'],'','| 配置 | 完整通过 | 参考状态 | 答卷状态 | 主要判据记录 |','|---|---|---|---|---|']
        for method in METHODS:
            r=metrics[item['id'],method]
            state='通过' if r['complete_pass']==1 else ('未通过' if r['complete_pass']==0 else '待审')
            reason=(r.get('review_basis') or '技术失败或待审').replace('|','｜').replace('\n',' ')
            lines.append(f"| {method} | {state} | {r['state_reference'] or '按题面'} | {r['state_answer'] or '未确认'} | {reason} |")
    (OUT/'正式集逐题评审结果.md').write_text('\n'.join(lines)+'\n')


def quality_figure(summary):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    configure_report_fonts()
    rows={r['method']:r for r in summary['methods'] if r['task']=='ALL'}
    names=list(METHODS)
    panels=[('条款来源组定位覆盖',lambda r:r['clause_coverage']['mean'],100),
            ('原表源行覆盖',lambda r:r['fact_source_recall']['mean'],100),
            ('四态 Macro F1',lambda r:r['state_macro_f1'],100),
            ('错误放行数（风险题共15道）',lambda r:None if not r['wrong_release']['n'] else r['wrong_release']['mean']*r['wrong_release']['n'],1)]
    fig,axes=plt.subplots(2,2,figsize=(9,6.5))
    for ax,(title,getter,scale) in zip(axes.flat,panels):
        values=[getter(rows[m]) for m in names]
        ax.bar(names,[0 if v is None else v*scale for v in values],color='#46749A' if scale==100 else '#AD5248')
        ax.set_title(title)
        ax.set_ylim(0,100 if scale==100 else 15)
        ax.spines[['top','right']].set_visible(False)
        if scale==100:ax.set_ylabel('%')
        for i,v in enumerate(values):
            if v is None:ax.text(i,0,'N/A',ha='center',va='bottom',fontsize=8)
    fig.tight_layout()
    for ext in ('png','pdf'):fig.savefig(OUT/'figures'/f'knowledge_evidence_quality.{ext}',dpi=200)
    plt.close(fig)


def configure_report_fonts():
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    from pavement_knowledge.evaluation.research_support import configure_matplotlib_chinese
    fallback=configure_matplotlib_chinese()
    available={f.name for f in font_manager.fontManager.ttflist}
    family=next((name for name in ['Microsoft YaHei','Noto Sans CJK SC','SimHei','PingFang SC','Heiti SC','Songti SC','Arial Unicode MS'] if name in available),fallback)
    plt.rcParams['font.family']=[family,'DejaVu Sans']
    return family


if __name__=='__main__':main()
