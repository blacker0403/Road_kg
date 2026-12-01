"""Read the Demo's curated research catalogue and its file allowlist."""

from csv import DictReader
from urllib.parse import quote

import yaml


FIGURE_FORMATS = ("png", "svg", "pdf")
REPORT_FORMATS = {".md", ".csv", ".json", ".jsonl", ".pdf"}


def load_research_catalog(root):
    config = root / "configs/research_results.yaml"
    if not config.is_file():
        return [], {}
    topics = yaml.safe_load(config.read_text(encoding="utf-8"))["topics"]
    assets = {}

    def register(name):
        path = (root / name).resolve()
        if not any(path.is_relative_to(root / folder) for folder in ("results", "docs")):
            raise ValueError(f"Research file outside reports: {name}")
        if not path.is_file():
            return None
        assets[name] = path
        return "/research/artifacts/" + quote(name)

    for topic in topics:
        figures = []
        for file, title, scope, caption in topic.get("figures", []):
            formats = {ext: url for ext in FIGURE_FORMATS if (url := register(f"{file}.{ext}"))}
            if formats:
                figures.append({"id": file, "title": title, "scope": scope, "caption": caption, "formats": formats})
        topic["figures"] = figures

        links = []
        for name, label in topic.get("links", {}).items():
            if (root / name).suffix in REPORT_FORMATS and (url := register(name)):
                links.append({"label": label, "href": url})
        topic["links"] = links

        tables = []
        for definition in topic.get("tables", []):
            name = definition["path"]
            source = register(name)
            if not source:
                continue
            columns = definition["columns"]
            filters = definition.get("where", {})
            with assets[name].open(encoding="utf-8-sig", newline="") as stream:
                data = [{key: row[key] for key in columns} for row in DictReader(stream)
                        if all(row[key] in values for key, values in filters.items())]
            tables.append({"title": definition["title"], "columns": list(columns.items()),
                           "rows": data, "source": source})
        topic["tables"] = tables

    return topics, assets
