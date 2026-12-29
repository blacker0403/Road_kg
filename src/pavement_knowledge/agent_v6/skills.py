"""Progressive disclosure. Reading the catalog never opens a reference or reads a body."""
from hashlib import sha256
import json
from pathlib import Path

import yaml

CONFIG_DIR = Path(__file__).resolve().parents[3] / "configs" / "agent_v6"


def _header(stream):
    if stream.readline().strip() != "---":
        raise ValueError("技能缺少 YAML 文件头")
    lines = []
    for line in stream:
        if line.strip() == "---":
            return yaml.safe_load("".join(lines))
        lines.append(line)
    raise ValueError("技能文件头未结束")


def overlay_text(directory, relative, *, max_bytes):
    """Read only named leaves. Refuse symlinks even when they point back into the tree."""
    if directory is None:
        return ""
    base = Path(directory).absolute()
    path = base / relative
    if (path.resolve() != path or not path.is_relative_to(base) or ".." in path.parts
            or path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise PermissionError("evolution_target_forbidden")
    if not path.exists():
        return ""
    if path.stat().st_size > max_bytes:
        raise ValueError("evolution_overlay_too_large")
    text = path.read_text(encoding="utf-8").strip()
    from .experience_bank import check_evolution_ingress
    check_evolution_ingress(text)
    return text


class SkillLoader:
    def __init__(self, root=None, overlay_dir=None, *, enable_experience=True, enable_patches=True):
        if root is not None and Path(root).is_symlink():
            raise ValueError("技能目录不允许使用链接")
        self.root = Path(root or CONFIG_DIR / "skills").resolve()
        self._catalog = {}
        for path in sorted(self.root.glob("*/SKILL.md")):
            if path.resolve() != path:
                raise ValueError("技能目录不允许使用链接")
            with path.open(encoding="utf-8") as stream:
                header = _header(stream)
            skill_id = path.parent.name
            if (not isinstance(header, dict) or header.get("skill_id") != skill_id
                    or not isinstance(header.get("description"), str) or not header["description"].strip()):
                raise ValueError("技能标识或说明无效")
            self._catalog[skill_id] = header["description"].strip()

        # Cache the immutable delta at session construction. Base references stay lazy.
        self.patches = {key: patch for key in self._catalog if enable_patches and
                        (patch := overlay_text(overlay_dir, f"skills/{key}/SKILL.md", max_bytes=4096))}
        self.experience_reference = (overlay_text(overlay_dir, "experience_entries.md", max_bytes=131072)
                                     if enable_experience else "")

    def catalog(self) -> list[dict]:
        return [{"skill_id": key, "description": desc} for key, desc in self._catalog.items()]

    def load(self, skill_id: str, reference: str | None = None) -> str:
        if skill_id not in self._catalog:
            raise ValueError("未知技能")
        folder = self.root / skill_id
        refs = {p.name: p for p in sorted((folder / "references").glob("*.md"))
                if p.resolve() == p and p.is_file()}
        if self.experience_reference:
            if reference == "experience_entries.md":
                return self.experience_reference
            refs["experience_entries.md"] = None
        if reference is not None:
            if reference not in refs:
                raise ValueError("该技能没有这份参考资料")
            return refs[reference].read_text(encoding="utf-8").strip()
        path = folder / "SKILL.md"
        if path.resolve() != path:
            raise ValueError("禁止重定向技能文件")
        with path.open(encoding="utf-8") as stream:
            _header(stream)
            body = stream.read().strip()
        if skill_id == "multi_agent_review_and_delegation" and self.root == CONFIG_DIR / "skills":
            # Render only the bundled role directory as bullets. Untrusted patch text is never rewritten.
            heading = "| role | 适用任务 |\n| --- | --- |\n"
            intro, found, rest = body.partition(heading)
            if found:
                roles, separator, tail = rest.partition("\n\n")
                items = ["- " + line.strip("| ").replace(" | ", " · ") for line in roles.splitlines()]
                body = intro + "角色与适用任务\n" + "\n".join(items) + separator + tail
        if skill_id == "five_year_deterioration_forecast" and self.root == CONFIG_DIR / "skills":
            body += (
                "\n4. 若启用方案一通用自适应预测引擎（v3.4），默认省略 decay_model，不擅自填 decay_model=markov。"
                "地区配对充足时，1 年按协变量和 IPCW 预测无养护自然衰减。解释纠偏、回升候选与概率、往年习惯差及测量噪声，"
                "回升不能证明施工或净效应。2–5 年按大幅回升删失，采用 IPCW 纠偏的修正 S 或 Markov。"
                "决策图对照无养护路径与实施年跃升后从新基线再衰减的路径。内置冻结快照及冷启动以回执为准。"
            )
        if skill_id in self.patches:
            body += "\n\n" + self.patches[skill_id]
        return f"{body}\n\n用 load_skill 传入 skill_id={skill_id} 和 reference 文件名。可选 {'、'.join(refs)}。"


def visible_skills(messages, loader):
    """Match a skill result to the requesting call on this wire. Compaction may remove the whole preview."""
    from .schemas import ToolReceipt
    from .transport import qwen
    pending = {}
    for msg in messages:
        if msg["role"] == "assistant":
            pending = {c["id"]: c["function"] for c in msg.get("tool_calls") or []}
        elif msg["role"] == "tool":
            fn = pending.pop(msg["tool_call_id"], {})
            raw = msg["content"]
            if fn.get("name") != "load_skill" and "load_skill" not in raw:
                continue
            data, end = json.JSONDecoder(object_pairs_hook=qwen._unique).raw_decode(raw)
            if data.get("tool_name") != "load_skill" and fn.get("name") != "load_skill":
                continue
            if fn.get("name") != "load_skill" or data.get("tool_name") != "load_skill":
                raise ValueError("skill_call_id_mismatch")
            suffix = raw[end:]
            if suffix and (not suffix.startswith("\n<agent_status>RO ") or not suffix.endswith("</agent_status>")
                           or len(suffix.encode()) > 221 or suffix.count("<") != 2 or suffix.count("\n") != 1):
                raise ValueError("unapproved_skill_suffix")
            receipt = ToolReceipt.model_validate(data)
            if not receipt.ok:
                if not receipt.error or receipt.status != "error" or receipt.preview or receipt.metrics:
                    raise ValueError("unapproved_skill_error")
                continue
            args = json.loads(fn["arguments"], object_pairs_hook=qwen._unique)
            args = {k: v for k, v in args.items() if v is not None}
            expected = ToolReceipt(ok=True, tool_name="load_skill", summary=args["skill_id"],
                                   metrics=args, status="complete", preview=[{"text": loader.load(**args)}])
            if not data.get("preview"):
                expected.preview = []
            # Older saved calls may contain the exact bundled pre-Plan-B text. All
            # envelope fields, references and overlays still require an exact match.
            if (args == {"skill_id": "five_year_deterioration_forecast"} and len(receipt.preview) == 1
                    and loader.root == CONFIG_DIR / "skills" and args["skill_id"] not in loader.patches
                    and not loader.experience_reference
                    and set(receipt.preview[0]) == {"text"} and isinstance(receipt.preview[0]["text"], str)
                    and sha256(receipt.preview[0]["text"].encode()).hexdigest()
                    == "5c2c7dc71b4be15ed40afd93d4773fb41854cd8c645bf6df343136d62742e0a8"):
                expected.preview = receipt.preview
            if receipt != expected:
                raise ValueError("unapproved_skill_overlay")
            if expected.preview:
                yield args


def child_requests(root, thread, turn):
    """Only dispatched requests count. Executed but unseen final-step tools are excluded."""
    from .artifact_store import connect
    path = root / "v6_subagents.sqlite3"
    if not path.exists():
        return
    with connect(path, read_only=True) as db:
        ids = db.execute("""SELECT r.subagent_id FROM subagent_runs r JOIN subagent_groups g USING(group_id)
                            WHERE g.thread=? AND g.turn=?""", (thread, turn)).fetchall()
    for key, in ids:
        log = root / "subagents" / key / "messages.jsonl"
        if log.resolve() != log or not log.is_relative_to(root / "subagents"):
            raise ValueError("unsafe_subagent_log")
        for line in log.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            if record["kind"] == "request":
                yield record["body"]
