"""Progressive disclosure. Reading the catalog never opens a reference or reads a body."""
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


class SkillLoader:
    def __init__(self, root=None):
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

    def catalog(self) -> list[dict]:
        return [{"skill_id": key, "description": desc} for key, desc in self._catalog.items()]

    def load(self, skill_id: str, reference: str | None = None) -> str:
        if skill_id not in self._catalog:
            raise ValueError("未知技能")
        folder = self.root / skill_id
        refs = {p.name: p for p in sorted((folder / "references").glob("*.md"))
                if p.resolve() == p and p.is_file()}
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
        return f"{body}\n\n用 load_skill 传入 skill_id={skill_id} 和 reference 文件名。可选 {'、'.join(refs)}。"
