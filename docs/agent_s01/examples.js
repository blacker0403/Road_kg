// Synthetic fixtures for the three read-only forecast records. No sampling or model calls.
const scenarios = {
  import: ["多表导入复核", "Files"],
  forecast: ["五年衰减预测", "ChartLine"],
  budget: ["年度预算比选", "Coins"],
};
const records = {
  assessed: { label: "只做过评估", short: "未生成", version: "V3", run: "E1", glyph: "ClipboardList" },
  partial: { label: "部分算完", short: "10 / 12", version: "V3", run: "R1", glyph: "ChartNoAxesCombined" },
  complete: { label: "全部算完", short: "12 / 12", version: "V4", run: "R2", glyph: "CircleCheck" },
};
const questions = [
  "盘点一下现有资料，还缺什么？",
  "用现有数据，预测未来五年各路段的 PCI。",
  "给我看看刚才的预测结果。",
  "所有路段",
  "你不是算了吗，给我看。",
];
const oldReplies = [
  "把投入和工法也列了出来，资料缺口淹没在附表中。",
  "只做了规划适用性评估，却把计算委托标为已交付。",
  "没找到预测表，转而要求再次提供路段和年份。",
  "丢失了上一轮的预测任务，转回原始数据整理建议。",
  "重复上一轮的建议，没有更正计算状态。",
];
// Each direction has six contiguous 1 km units. V3 lacks two comparable baselines.
// The last five values in each row are illustrative trajectories, not model output.
const years = [2023, 2024, 2025, 2026, 2027, 2028, 2029, 2030];
const examples = [
  [96.2, 95.3, 94.1, 92.8, 91.9, 90.7, 89.1, 87.4],
  [95.5, 94.2, 92.8, 91.7, 90.3, 88.7, 86.8, 84.9],
  [96.7, 95.8, 94.7, 93.1, 91.6, 89.5, 87.7, 85.8],
  [96.8, 95.4, 94.3, 93.3, 91.8, 89.8, 88.6, 87.2],
  [94.6, 93.8, 92.4, 91.1, 89.6, 87.6, 85.6, 83.4],
  [95.8, 94.7, 93.6, 92.5, 90.9, 89.8, 88.4, 86.6],
  [94.5, 92.9, 90.5, 88.4, 86.6, 84.3, 81.2, 78.5],
  [94.9, 93.3, 91.7, 89.9, 87.8, 86.5, 84.3, 82.2],
  [95.8, 94.5, 92.7, 91.3, 89.8, 87.5, 85.4, 83.2],
  [93.6, 91.2, 89.1, 86.9, 84.8, 82.1, 79.8, 76.5],
  [94.7, 93.1, 91.3, 89.8, 88.2, 85.8, 84.1, 82.3],
  [95.1, 93.8, 92.4, 90.5, 88.8, 86.8, 84.4, 82.1],
];
const baselineIssues = {
  2: "2025 年 PCI 原格为空，需补该段当年检测值。",
  10: "2025 年只有整幅汇总，需补对应方向的同口径值。",
};
function units(record) {
  return examples.map((points, id) => {
    const start = 12 + id % 6;
    const issue = record === "complete" ? "" : baselineIssues[id];
    const available = record !== "assessed" && !issue;
    const trend = points.map((p, i) => (i === 2 && issue) || (i > 2 && !available) ? null : p);
    return {id, direction: id < 6 ? "上行" : "下行", station: `K${start}–K${start + 1}`,
      issue, available, trend, row: 4 + (id % 6)};
  });
}
const average = (rows, yearIndex) => rows.reduce((sum, r) => sum + r.trend[yearIndex], 0) / rows.length;
const decimal = x => x == null ? "—" : x.toFixed(1);
const state = {
  scene: "forecast", record: "partial", turn: 1, history: false, followup: "",
  tab: "steps", view: "trend", direction: "全部", sort: "station", right: true,
  inspectYear: null, draft: "", promptError: "", drawer: "", scroll: {},
};
const results = [
  ["资料质量单", "S03", "来源、可用范围、冲突和待补资料"],
  ["路段需求与调查表", "S05–S06", "现状、依据、分流和补查次序"],
  ["预测与比选表", "S04、S07–S08", "逐年结果、缺项、候选措施与费用"],
  ["滚动项目库", "S09–S10", "实施年、工程量、估算及进退原因"],
  ["年度建议及缺口", "S09–S10", "年度安排、待查项、资金和现场约束"],
  ["实施后回看", "S10", "设计、实施、后测和应复核的偏差"],
];
