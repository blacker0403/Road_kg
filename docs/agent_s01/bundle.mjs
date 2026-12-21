// Package the reviewed sources for direct use offline. Never overwrite an existing file.
import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";

const output = process.argv[2];
if (!output || !output.endsWith(".html")) throw Error("请指定一个新的 .html 输出文件");
const read = name => readFileSync(new URL(name,import.meta.url),"utf8");
const inline = read("index.html")
  .replaceAll(/<link rel="stylesheet" href="([a-z]+\.css)">/g,
    (_,name)=>`<style>\n${read(name)}\n</style>`)
  .replaceAll(/<script src="([a-z]+\.js)"><\/script>/g,
    (_,name)=>`<script>\n${read(name)}\n</script>`);
if (/<(?:link|script)\b[^>]* (?:href|src)=/i.test(inline)) throw Error("存在未内联的引用");
writeFileSync(resolve(output),inline,{flag:"wx"});
