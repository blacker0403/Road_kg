import { unwrapUntrusted } from "./artifact_views.js";

// Only the renderer chooses element names and attributes. Even decoded excerpts
// and code samples enter the document as text, never as executable markup.
function node(tag, className, text) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text != null) item.textContent = text;
  return item;
}

function literal(parent, text) {
  if (text) parent.append(document.createTextNode(text));
}

function link(label, address) {
  if (!/^https?:\/\//i.test(address) || /[\u0000-\u0020\u007f\\]/.test(address)) return null;
  try {
    const url = new URL(address);
    if (url.protocol !== "https:" && url.protocol !== "http:") return null;
    const anchor = node("a", "", label);
    anchor.setAttribute("href", url.href);
    anchor.setAttribute("target", "_blank");
    anchor.setAttribute("rel", "noopener noreferrer");
    return anchor;
  } catch {
    return null;
  }
}

// Match escapes, literal code, links (including a parenthesized URL component),
// strong and emphasis. Unmatched punctuation stays in the surrounding text.
const tokens = /\\[\\`*_[\]|]|`[^`\n]+`|(?<!!)\[([^[\]\n]+)\]\(((?:[^()\s]|\([^()\s]*\))+)\)|(\*\*|__)(?=\S).+?(?<!\s)\3|\*(?![\s*])[^*\n]+?(?<!\s)\*/g;

function inline(parent, text, depth = 0) {
  if (depth >= 8) return literal(parent, text);
  let start = 0;
  for (const match of text.matchAll(tokens)) {
    const [raw, label, address, strong] = match;
    const end = match.index + raw.length;
    literal(parent, text.slice(start, match.index));
    if (raw.startsWith("\\")) {
      literal(parent, raw.slice(1));
    } else if (raw.startsWith("`")) {
      parent.append(node("code", "md-inline-code", raw.slice(1, -1)));
    } else if (label) {
      const anchor = link(label, address);
      if (anchor) parent.append(anchor);
      else literal(parent, label);
    } else if (!strong && /\d/.test(text[match.index - 1]) && /\d/.test(text[end])) {
      literal(parent, raw); // e.g. a dimension written as 4*2*3
    } else {
      const item = node(strong ? "strong" : "em");
      const width = strong ? 2 : 1;
      inline(item, raw.slice(width, -width), depth + 1);
      parent.append(item);
    }
    start = end;
  }
  literal(parent, text.slice(start));
}

const chinese = "一二三四五六七八九十";
const circled = "①②③④⑤⑥⑦⑧⑨⑩";
const section = /(?:^|[：。；！？])[ \t　]*(([一二三四五六七八九十])、|([①-⑩])|（([1-9]|10)）)/gu;

// Slice the original reply at confirmed boundaries. No punctuation replacement,
// trimming, inserted Markdown delimiters or numeric reformatting is involved.
function denseParagraphs(parent, text) {
  if (text.length <= 90 || text.includes("\n")) return false;
  const markers = [];
  const previous = new Map();
  for (const match of text.matchAll(section)) {
    const [prefix, marker, han, circle, digit] = match;
    const family = han ? chinese : circle ? circled : "decimal";
    const order = digit ? Number(digit) : family.indexOf(han || circle) + 1;
    const item = { start: match.index + prefix.length - marker.length, marker, order };
    const last = previous.get(family);
    if (last && order === last.order + 1) last.paired = item.paired = true;
    markers.push(item);
    previous.set(family, item);
  }
  const breaks = markers.filter((item) => item.paired);
  if (!breaks.length) return false;
  if (breaks[0].start) breaks.unshift({ start: 0, marker: "" });
  breaks.forEach(({ start, marker }, index) => {
    const part = text.slice(start, breaks[index + 1]?.start);
    const paragraph = node("p", "md-section");
    const label = part.match(/^[^：。；！？\n]{1,26}：/)?.[0] || marker;
    if (label) paragraph.append(node("strong", "md-lead", label));
    literal(paragraph, part.slice(label.length));
    parent.append(paragraph);
  });
  return true;
}

const heading = /^ {0,3}(#{1,4})[ \t]+(.+)$/;
const fence = /^ {0,3}(`{3,})[^`]*$/;
const quote = /^ {0,3}>[ \t]?/;
const rule = /^ {0,3}(?:-{3,}|\*{3,}|_{3,})[ \t]*$/;
const listItem = /^([ \t]*)([-*•]|(\d{1,9})[.)])[ \t]+(.*)$/;

function list(parent, lines, start) {
  const stack = [];
  let i = start;
  for (; i < lines.length; i++) {
    const match = lines[i].match(listItem);
    if (!match) {
      const level = stack.at(-1);
      if (!lines[i].trim() || !level || lines[i].search(/\S/) <= level.indent) break;
      level.item.append(node("br"));
      inline(level.item, lines[i].trimStart());
      continue;
    }
    const [, space, , number, body] = match;
    const indent = space.replaceAll("\t", "    ").length;
    const tag = number ? "ol" : "ul";
    while (stack.length && stack.at(-1).indent > indent) stack.pop();
    if (stack.at(-1)?.indent === indent && stack.at(-1).tag !== tag) stack.pop();
    if (stack.at(-1)?.indent !== indent) {
      const container = node(tag, "md-list");
      if (number && number !== "1") container.setAttribute("start", number);
      (stack.at(-1)?.item || parent).append(container);
      stack.push({ indent, tag, container });
    }
    const level = stack.at(-1);
    level.item = node("li");
    inline(level.item, body);
    level.container.append(level.item);
  }
  return i;
}

function cells(line) {
  // Only real separators split a row. Escaped pipes and code stay in their cell.
  const row = line.trim();
  const values = [];
  let start = 0;
  for (const match of row.matchAll(/\\\||`[^`]*`|\|/g)) {
    if (match[0] !== "|") continue;
    if (match.index !== 0) values.push(row.slice(start, match.index).trim());
    start = match.index + 1;
  }
  if (!start) return [];
  if (start < row.length) values.push(row.slice(start).trim());
  return values;
}

function table(parent, lines, start) {
  if (!lines[start].includes("|") || !lines[start + 1]?.includes("|")) return start;
  const header = cells(lines[start]);
  const delimiter = cells(lines[start + 1]);
  if (!header.length || header.length !== delimiter.length || !delimiter.every((s) => /^:?-+:?$/.test(s))) {
    return start;
  }
  const wrap = node("div", "table-wrap md-table-wrap");
  const grid = node("table", "data-table md-table");
  const head = node("thead");
  const body = node("tbody");
  function row(group, values, tag) {
    const tr = node("tr");
    values.forEach((value, index) => {
      const align = delimiter[index] || "";
      const cell = node(tag);
      if (tag === "th") cell.setAttribute("scope", "col");
      if (align.endsWith(":")) cell.className = align.startsWith(":") ? "md-center" : "md-right";
      inline(cell, value);
      tr.append(cell);
    });
    group.append(tr);
  }
  row(head, header, "th");
  let i = start + 2;
  for (; i < lines.length; i++) {
    const values = cells(lines[i]);
    if (!values.length) break;
    row(body, values, "td");
  }
  grid.append(head, body);
  wrap.append(grid);
  parent.append(wrap);
  return i;
}

function blocks(parent, lines, depth = 0) {
  let paragraph;
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const opening = line.match(fence);
    const title = line.match(heading);
    if (!line.trim()) {
      i++;
    } else if (opening) {
      const start = ++i;
      while (i < lines.length && !(/^`+$/.test(lines[i].trim()) && lines[i].trim().length >= opening[1].length)) i++;
      const pre = node("pre", "md-code");
      pre.append(node("code", "", lines.slice(start, i).join("\n")));
      parent.append(pre);
      i++;
    } else if (title) {
      const h = node(title[1].length === 4 ? "h4" : "h3", "md-h");
      inline(h, title[2]);
      parent.append(h);
      i++;
    } else if (quote.test(line) && depth < 8) {
      const quoted = [];
      while (i < lines.length && quote.test(lines[i])) quoted.push(lines[i++].replace(quote, ""));
      const box = node("blockquote", "md-quote");
      blocks(box, quoted, depth + 1);
      parent.append(box);
    } else if (rule.test(line)) {
      parent.append(node("hr", "md-hr"));
      i++;
    } else if (listItem.test(line)) {
      i = list(parent, lines, i);
    } else {
      const next = table(parent, lines, i);
      if (next === i) {
        if (!depth && lines.length === 1 && denseParagraphs(parent, line)) return;
        if (paragraph) paragraph.append(node("br"));
        else {
          paragraph = node("p");
          parent.append(paragraph);
        }
        inline(paragraph, line);
        i++;
        continue;
      }
      i = next;
    }
    paragraph = null;
  }
}

/** Render a local answer without fetching resources or modifying its stored source. */
export function renderMarkdown(text) {
  const fragment = document.createDocumentFragment();
  const source = String(text ?? "").replace(/<untrusted_source\b[^>]*>[\s\S]*?<\/untrusted_source>/gi, unwrapUntrusted);
  blocks(fragment, source.split(/\r\n?|\n/));
  return fragment;
}
