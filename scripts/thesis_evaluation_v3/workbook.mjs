// Public rows only. The authoring process never receives a seed or a permutation key.
import { readFile, writeFile } from "node:fs/promises"
import { Workbook, SpreadsheetFile } from "@oai/artifact-tool"

const job = JSON.parse(await readFile(process.argv[2], "utf8"))
const letter = i => String.fromCharCode(65 + i)
const displayWidth = value => [...String(value ?? "")].reduce((n, c) => n + (c.codePointAt(0) > 255 ? 2 : 1), 0)
const widths = {
  配对编号: 12, 匿名方案: 17, 评审任务: 17, 资料模式: 17, 结构假设: 13,
  已知资料: 38, 假设补充条件: 39, 筛查结果: 42, 补测建议: 31, 备注: 30, 综合首选: 18, 错误归因: 18,
  工法: 20, 待核实: 39, 推荐缺项: 39, 依据: 37, 排除触发项: 20, 推荐偏离: 17, 预处治: 23,
  路线: 20, 全网预算万元: 16, 本路线试算元: 17, 费用口径: 24, 工法与长度: 35, 桩号索引: 21,
  起讫桩号: 30, 方向车道: 15, 试算元: 15, 年费用元: 15, 构造物: 16,
  段内最低值: 36, 病害正值条目: 23, 收费区间方向交通量: 28, 走廊与工法下限米: 21, 价格注记: 24,
}
const book = Workbook.create()
for (const { name, header, rows, ratings, validation } of job.sheets) {
  const sheet = book.worksheets.add(name)
  sheet.showGridLines = false
  const last = letter(header.length - 1), end = rows.length + 1
  const range = sheet.getRange(`A1:${last}${end}`)
  range.values = [header, ...rows]
  range.format.font = { name: "Helvetica Neue", size: 10, color: "#1B3446" }
  range.format.verticalAlignment = "center"
  range.format.wrapText = true
  const head = sheet.getRange(`A1:${last}1`)
  head.format.fill = "#F2F2F2"
  head.format.horizontalAlignment = "center"
  head.format.font = { name: "Helvetica Neue", color: "#18364B", size: 10, bold: true }
  head.format.rowHeight = 18
  const sizes = header.map(k => widths[k] ?? Math.max(14, displayWidth(k) + 5))
  for (const [j, key] of header.entries()) {
    const col = letter(j)
    const body = sheet.getRange(`${col}2:${col}${end}`)
    body.format.columnWidth = sizes[j]
    if (j < 2 || ["全网预算万元", "本路线试算元", "作业条目", "安全信号入选", "桥隧入选数", "长度米",
        "试算元", "安全复核数", "过渡数", "参考寿命年", "走廊与工法下限米"].includes(key)) {
      body.format.horizontalAlignment = "center"
    }
    if (ratings.includes(key) || validation[key]) {
      body.format.fill = "#FFF1C9"
      body.format.font = { name: "Helvetica Neue", size: 10, color: "#133E81" }
      body.format.horizontalAlignment = "center"
      body.dataValidation = { rule: ratings.includes(key)
        ? {type: "whole", operator: "between", formula1: 1, formula2: 5}
        : {type: "list", values: validation[key]} }
    }
    if (key === "备注") body.format.fill = "#FFF1C9"
    if (["试算元", "本路线试算元", "年费用元"].includes(key)) body.setNumberFormat("#,##0.00")
  }
  const dataEnd = letter((ratings.length ? header.indexOf(ratings[0]) : header.length) - 1)
  let group = 0, prior = null
  for (const [idx, row] of rows.entries()) {
    const number = idx + 2
    if (row[0] !== prior) group += 1
    prior = row[0]
    const cells = sheet.getRange(`A${number}:${dataEnd}${number}`)
    if (group % 2 === 0) cells.format.fill = "#EFF5F7"
    const lines = Math.max(1, ...row.map((v, j) => String(v ?? "").split("\n")
      .reduce((s, part) => s + Math.max(1, Math.ceil(displayWidth(part) / (sizes[j] - 4))), 0)))
    cells.format.rowHeight = lines > 1 ? lines * 15 + 3 : 14
  }
  sheet.freezePanes.freezeRows(1)
}
book.recalculate()
if (job.preview) {
  for (const [index, {name, header}] of job.sheets.entries()) {
    const blob = await book.render({sheetName:name, range:`A1:${letter(header.length-1)}5`, scale:1.15, format:"png"})
    await writeFile(job.preview + index + ".png", new Uint8Array(await blob.arrayBuffer()))
  }
}
const file = await SpreadsheetFile.exportXlsx(book)
await file.save(job.path)
