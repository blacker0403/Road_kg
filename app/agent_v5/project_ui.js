// Display names never become URL paths, session bindings, or data identifiers.
export const projectName = p => p.project_id === "road_kg_default" ? "默认路网" :
  p.project_id === "empty" ? "空项目" : p.display_name || p.project_id;
const key = text => text.trim().normalize("NFKC").toLowerCase();

export function suggestName(base, projects, exclude) {
  const taken = new Set(["默认路网","空项目","road_kg_default","empty","_staging"]);
  for (const p of projects) if (p.project_id !== exclude) taken.add(key(projectName(p)));
  const stem = base.trim() || "地区项目";
  const clip = size => stem.slice(0,size).replace(/[\uD800-\uDBFF]$/, "").trimEnd();
  let candidate = clip(96);
  for (let i = 2; taken.has(key(candidate)); ++i) {
    const suffix = "（"+i+"）";
    candidate = clip(96-suffix.length)+suffix;
  }
  return candidate;
}

export function projectUI({$, el, button, note, number, api, query, drawer, projects, current, sync}) {
  function nameField(base, {exclude, draft, onEdit} = {}) {
    const initial = suggestName(base,projects(),exclude);
    const input = Object.assign(el("input"), {type:"text", name:"project", autocomplete:"off", required:true,
      maxLength:96, value:draft ?? initial, placeholder:"例如：内蒙古 2021—2025 年路况"});
    const help = el("div","name-hint");
    help.setAttribute("role","status");
    const label = el("label","name-label","项目名称", input);
    const box = el("div","name-field",label,help);
    function validate() {
      const value = input.value.trim(), next = suggestName(value,projects(),exclude);
      const error = !value ? "请填写项目名称。" : /[\p{Cc}\p{Cf}\p{Cs}]/u.test(value) ?
        "请移除名称中的不可见字符。" : value !== next ? "此名称已占用。" : "";
      input.setCustomValidity(error);
      input.setAttribute("aria-invalid", String(Boolean(error)));
      help.classList.toggle("invalid",Boolean(error));
      help.replaceChildren(error || (value === initial && initial !== base ?
        "已有同名项目，已建议新名称，原项目保留。" : ""));
      if (value && value !== next) help.append(button("使用「"+next+"」",()=>{
        input.value=next;
        input.oninput();
        input.focus();
      },"link"));
      return !error;
    }
    input.oninput = () => { validate(); onEdit?.(input.value); };
    validate();
    return {box,input,validate};
  }

  async function manage(feedback="") {
    const {projects:active,trash} = await api(query("/projects"));
    await sync(active);
    const local = active.filter(p=>p.data_source==="project_parquet")
      .sort((a,b)=>Number(b.project_id===current())-Number(a.project_id===current()) ||
        projectName(a).localeCompare(projectName(b),"zh-CN",{numeric:true}));
    const content = el("div","project-list");
    const message = note(feedback,"project-status");
    message.setAttribute("role","status");
    content.append(message);

    function row(p) {
      const item = el("div","managed-project");
      const title = el("strong","",projectName(p));
      const years = [...new Set([p.years[0],p.years.at(-1)])].join("–");
      const description = el("div","project-description",
        el("div","",title, p.project_id===current() && el("span","tag mode","当前")),
        el("div","fine",years+" 年 · "+number(p.unit_count)+" 个单元"),
        p.source_file && el("div","fine",p.source_file),
        p.deleted_at && el("div","fine","删除于 "+new Date(p.deleted_at).toLocaleString("zh-CN")));
      function actions() {
        item.replaceChildren(description,el("div","project-actions",p.deleted_at ?
          button("恢复",()=>edit("restore")) :
          [button("重命名",()=>edit("rename")),button("删除",()=>edit("delete"),"danger-link")]));
      }
      function edit(operation) {
        const removing = operation==="delete";
        const field = removing ? null : nameField(projectName(p),{exclude:p.project_id});
        const submit = el("button",removing ? "danger" : "primary",
          removing ? "移至回收站" : operation==="rename" ? "保存名称" : "恢复项目");
        const error = note("","project-error");
        error.setAttribute("role","alert");
        const cancel = button("取消",()=>{actions();item.querySelector("button").focus();});
        const form = el("form","project-edit",field?.box || note(
          "确认删除此项目？项目和关联会话将从工作台移除，可从回收站一起恢复。原始文件不受影响。","fine"),
          error,el("div","project-actions",cancel,submit));
        form.onsubmit=async event=>{
          event.preventDefault();
          const payload={expected_version:p.management_version};
          if (field) payload.display_name=field.input.value.trim();
          content.inert=true;
          try {
            const saved = await api(query("/projects/"+encodeURIComponent(p.project_id)+"/"+operation),payload);
            await manage(removing ? "「"+saved.display_name+"」已移至回收站" :
              (operation==="restore" ? "已恢复项目" : "已重命名为")+"「"+saved.display_name+"」");
          } catch (e) {
            error.textContent=e.message;
            if(e.status===409) {
              const data=await api(query("/projects"));
              await sync(data.projects);
              field?.validate();
            }
          } finally { content.inert=false; }
        };
        item.replaceChildren(description,form);
        if (field) {field.input.focus();field.input.select();}
        else cancel.focus();
      }
      actions();
      return item;
    }
    content.append(el("h3","","已导入项目（"+local.length+"）"),...local.map(row));
    if (!local.length) content.append(note("还没有已导入的地区项目。","fine"));
    content.append(el("h3","","回收站（"+trash.length+"）"),
      note("删除后名称可以重新使用。恢复时如遇重名，可为旧项目另取名称。","fine"),
      ...trash.sort((a,b)=>b.deleted_at.localeCompare(a.deleted_at)).map(row));
    drawer("管理项目",content);
  }
  return {nameField,manage};
}
