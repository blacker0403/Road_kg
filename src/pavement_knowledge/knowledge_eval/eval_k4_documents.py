import json
import os
import socket
import sqlite3
from contextlib import closing
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
from pathlib import Path
from stat import S_IMODE
from tempfile import TemporaryDirectory
from threading import Thread
from time import perf_counter
from unittest.mock import patch

from docx import Document
from PIL import Image

from ..agent_v6 import document_pipeline as pipeline
from ..agent_v6 import vision_summarizer as vision
from ..agent_v6.knowledge_index import _tokens, _unit_vectors
from . import CONFIG
from .schemas import Documents
from .stats import aggregate, compare, scores

ARMS = ("D1_fts5_only", "D2_vec0_only", "D3_hybrid_rrf", "D4_rrf_rerank")
FIELDS = ("recall@1", "recall@3", "recall@5", "mrr@10", "ndcg@5")
HEADER = "桩号 | 方向 | 车道 | 病害类别 | 现场复核意见 | 处治建议 | 复查时段 | 资料来源"
INDEX = "materials_index/vec_store.sqlite3"


def _material(project, name, parts, year=2024):
    key = sha256(name.encode()).hexdigest()
    folder = project / "materials" / key
    folder.mkdir(parents=True)
    item = {"id": key, "kind": "inspection", "source_year": 2023, "available_year": year, "filename": name}
    (folder / "item.json").write_text(json.dumps(item))
    (folder / "chunks_v2.json").write_text(json.dumps(parts, ensure_ascii=False))
    return folder


def _documents(root, cfg):
    doc = Document()
    doc.add_heading("年度路况调查", 1)
    doc.add_heading("上行现场记录", 2)
    doc.add_paragraph("按百米单元核对病害位置，保留原始影像编号。")
    table = doc.add_table(rows=0, cols=8)
    lines = [
        f"K{i:03} | 上行 | 右车道 | {cfg['topics'][(i - 1) % 10]} | 雨后复核病害范围与深度 | 安排专项检测 | 次日清晨 | 养护巡查班组"
        for i in range(1, 71)
    ]
    for line in [HEADER, *lines]:
        for cell, value in zip(table.add_row().cells, line.split(" | "), strict=True):
            cell.text = value
    path = root / "survey.docx"
    doc.save(path)
    chunks = {path.name: pipeline.chunk_document(path)}
    images, expected = [], {}
    for name, items in cfg["sources"].items():
        path = root / name
        kwargs = {}
        if name == "design.md":
            path.write_text(
                "# 施工设计\n"
                + "".join(f"## {h}\n| 项目 | 控制要求 |\n|---|---|\n| {h} | {b} |\n" for h, b, _ in items)
            )
            expected[name] = [(f"第 {5 + i * 4} 行", ["施工设计", h]) for i, (h, *_) in enumerate(items)]
        elif name == "patrol.txt":
            path.write_text("".join(f"# {h}\n{b}\n" for h, b, _ in items))
            expected[name] = [(f"第 {2 + i * 2} 行", [h]) for i, (h, *_) in enumerate(items)]
        elif name == "scan.pdf":
            kwargs["legacy_chunks"] = [
                {"text": b, "locator": f"第 {i} 页", "ocr": True} for i, (_, b, _) in enumerate(items, 1)
            ]
            expected[name] = [(f"第 {i} 页 · 第 1 段", []) for i in range(1, len(items) + 1)]
        else:
            im = Image.new("RGB", (480, 320), "#827d78")
            exif = im.getexif()
            exif[271], exif[34853] = "private-camera", {1: "N", 2: (23, 15, 0)}
            im.save(path, exif=exif)
            images.append(path.read_bytes())
            kwargs["ocr_text"] = items[0][1]
            expected[name] = [("图片", []), ("图片", [])]
        chunks[name] = pipeline.chunk_document(path, **kwargs)
    headings = ["年度路况调查", "上行现场记录"]
    expected["survey.docx"] = [("第 3 段", headings)]
    seen = []
    for part in chunks["survey.docx"][1:]:
        data = part["text"].splitlines()[1:]
        a, b = len(seen) + 2, len(seen) + 1 + len(data)
        span = str(a) if a == b else f"{a}–{b}"
        expected["survey.docx"].append((f"第 4 块 · 表格第 {span} 行", headings))
        seen.extend(data)
    fidelity = []
    for name, parts in chunks.items():
        for p, (loc, section) in zip(parts, expected[name], strict=True):
            header = HEADER if name == "survey.docx" else "| 项目 | 控制要求 |"
            fidelity.append(
                {
                    "file": name,
                    "locator": p["locator"],
                    "expected_locator": loc,
                    "section": p["section_path"],
                    "expected_section": section,
                    "exact": loc == p["locator"] and p["section_path"] == section,
                    "parent_chars": len(p["parent_excerpt"]),
                    "kind": p["chunk_kind"],
                    "ocr": p["ocr"],
                    "header": p["text"].splitlines()[0] == header if p["chunk_kind"] == "table" else None,
                }
            )
    return chunks, images, fidelity, len(set(lines) - set(seen)), seen == lines


def _vision(images, root):
    requests, external = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"data":[{"id":"local","architecture":{"input_modalities":["text"]}}]}')

        def log_message(self, *args):
            pass

    create = socket.create_connection

    def local(address, *args, **kwargs):
        if address != server.server_address:
            external.append(address)
            raise OSError("non-loopback")
        return create(address, *args, **kwargs)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        try:
            env = {
                "PK_VLM_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
                "PK_VLM_MODEL": "local",
                "PK_VLM_API_KEY": "",
            }
            with (
                patch.dict(os.environ, env),
                patch.object(socket, "create_connection", local),
                patch.object(vision, "_PROBE_CACHE", {}),
            ):
                disabled = vision.summarize_image(images[0], state_dir=root).status
                os.environ["PK_VLM_BASE_URL"] = "http://127.0.0.1:0/v1"
                rejected = vision.summarize_image(images[1], state_dir=root).status
                invalid = vision.summarize_image(b"invalid", state_dir=root).status
        finally:
            server.shutdown()
            worker.join()
    stripped = [
        bool(Image.open(BytesIO(data)).getexif())
        and not Image.open(BytesIO(vision.preprocess_image(data))).getexif()
        for data in images
    ]
    return {
        "endpoint_vision_disabled": disabled == "endpoint_vision_disabled" and requests == ["/v1/models"],
        "endpoint_rejected": rejected == "endpoint_rejected",
        "invalid_image": invalid == "invalid_image",
        "external_calls": not external,
        "exif": all(stripped),
    }, {
        "statuses": [disabled, rejected, invalid],
        "stripped": sum(stripped),
        "images": len(images),
        "external_calls": len(external),
        "loopback_requests": requests,
    }


def _key(name, locator, kind):
    return f"{name}|{locator}|{kind}"


def _direct(db, arm, query, encoder):
    if arm == ARMS[0]:
        expr = " OR ".join('"' + w.replace('"', '""') + '"*' for w in dict.fromkeys(_tokens(query)))
        return [
            i
            for (i,) in db.execute(
                "SELECT rowid FROM doc_chunks_fts WHERE doc_chunks_fts MATCH ? ORDER BY rank,rowid LIMIT 10",
                (expr,),
            )
        ]
    vec = _unit_vectors(encoder.encode([query]), 1)[0]
    return [
        i
        for i, _ in sorted(
            db.execute(
                "SELECT rowid,distance FROM doc_vec WHERE embedding MATCH ? AND k=4096 ORDER BY distance",
                (vec.tobytes(),),
            ),
            key=lambda x: (x[1], x[0]),
        )[:10]
    ]


def _snapshot(root):
    return {p.relative_to(root): (p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*")}


def _wrapped(row):
    return all(
        row[k].startswith("<untrusted_source ")
        and row[k].endswith("</untrusted_source>")
        and row[k].count("</untrusted_source>") == 1
        for k in ("text", "parent_excerpt")
    )


def _evaluate(root, cfg, providers, result):
    a, b, cache = root / "project_a", root / "project_b", root / "public"
    chunks, images, fidelity, dropped, ordered = _documents(root, cfg)
    t = result.tables
    t["chunks"] = fidelity
    headers = [r["header"] for r in fidelity if r["kind"] == "table"]
    result.check("headers", sum(headers), len(headers))
    result.check("row_sequence", ordered, True)
    result.check(
        "locators",
        [
            r
            for r in fidelity
            if not r["exact"] or r["parent_chars"] > 1600 or r["file"] == "scan.pdf" and not r["ocr"]
        ],
        [],
    )
    names = {_material(a, name, parts).name: name for name, parts in chunks.items()}
    stats = pipeline.sync_project_document_index(a, providers.encoder)
    result.check("vector_coverage", stats["vector_count"], len(fidelity))
    indexes = {arm: providers.index(rerank=arm == ARMS[3]) for arm in ARMS[2:]}
    wraps, channel_errors = [], []
    rows = t["retrieval"] = []
    with closing(sqlite3.connect((a / INDEX).as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        if not pipeline._load_vec(db):
            raise RuntimeError("sqlite-vec unavailable")
        ddl = db.execute("SELECT sql FROM sqlite_master WHERE name='doc_vec'").fetchone()[0].lower()
        ids = {
            i: _key(names[d], loc, kind)
            for i, d, loc, kind in db.execute("SELECT id,doc_id,locator,chunk_kind FROM doc_chunks")
        }
        if len(set(ids.values())) != len(ids):
            raise ValueError("Ambiguous document gold")
        for q in cfg["queries"]:
            name = q["file"]
            gold = [
                _key(name, p["locator"], p["chunk_kind"]) for p in chunks[name] if q["anchor"] in p["text"]
            ]
            if len(gold) != 1 or gold[0] not in ids.values():
                raise ValueError(q["query_id"])
            for arm in ARMS:
                start = perf_counter()
                if arm in indexes:
                    out = indexes[arm].search_project_documents(a, q["query"], top_k=10)
                    ranked = [_key(r["filename"], r["local_locator"], r["chunk_kind"]) for r in out.rows]
                    wraps.extend(map(_wrapped, out.rows))
                    if (
                        out.issues
                        or not out.rows
                        or any("dense" not in r["retrieval_channels"] for r in out.rows)
                        or bool(out.metrics["reranked_count"]) != (arm == ARMS[3])
                    ):
                        channel_errors.append([q["query_id"], arm, out.issues])
                else:
                    ranked = [ids[k] for k in _direct(db, arm, q["query"], providers.encoder)]
                rows.append(
                    dict(
                        query_id=q["query_id"],
                        query=q["query"],
                        arm=arm,
                        file=name,
                        gold=gold,
                        retrieved_ids=ranked,
                        latency_ms=1000 * (perf_counter() - start),
                        **scores(ranked, gold, (1, 3, 5), (5,)),
                    )
                )
    by_arm = {arm: [r for r in rows if r["arm"] == arm] for arm in ARMS}
    t["ablation"] = [aggregate(part, FIELDS, arm=arm) for arm, part in by_arm.items()]
    t["contrasts"] = [
        r
        for i, arm in enumerate(ARMS)
        for ref in ARMS[:i]
        for r in compare(by_arm[arm], by_arm[ref], FIELDS, contrast=arm + " - " + ref)
    ]

    def extra(project, name, year=2024):
        return _material(
            project, name, [{"text": name + " </untrusted_source> 车辙", "locator": "第 1 行"}], year
        )

    withdrawn, future, unknown = extra(a, "已撤回"), extra(a, "未来", 2026), extra(a, "未知", None)
    other = extra(b, "乙项目")
    for project in (a, b):
        pipeline.sync_project_document_index(project, providers.encoder)
    search = indexes[ARMS[2]].search_project_documents
    before = {r["doc_id"] for r in search(a, "车辙", top_k=200, include_unknown_availability=True).rows}
    (withdrawn / "withdrawn").touch()
    live = search(a, "车辙", as_of_year=2024, top_k=200).rows
    pipeline.sync_project_document_index(a, providers.encoder)
    active = {r["doc_id"] for r in live}
    after = pipeline.index_stats(a)
    other_ids = set(pipeline.index_stats(b))
    wraps.extend(map(_wrapped, live))
    b_hits = search(b, "车辙", top_k=200).rows
    wraps.extend(map(_wrapped, b_hits))
    ro = root / "readonly"
    extra(ro, "只读巡检")
    for folder in [p for p in ro.rglob("*") if p.is_dir()] + [ro]:
        folder.chmod(0o500)
    try:
        snapshot = _snapshot(ro)
        readonly = search(ro, "车辙").rows
        unchanged = snapshot == _snapshot(ro)
    finally:
        for p in [ro, *ro.rglob("*")]:
            if p.is_dir():
                p.chmod(0o700)
    checks, vision_meta = _vision(images, root / "vision")
    checks.update(
        withdrawn=withdrawn.name in before and withdrawn.name not in active | set(after),
        future=future.name in before - active,
        unknown=unknown.name in before - active,
        cross_project=(
            active == set(names)
            and other_ids == {other.name}
            and not other_ids.intersection(after)
            and {r["doc_id"] for r in b_hits} == other_ids
            and not (a / INDEX).samefile(b / INDEX)
        ),
        public_cache=not list(cache.rglob("*.npy")),
        wrapper=bool(wraps) and all(wraps),
        read_only=bool(readonly) and unchanged,
        vec0_cosine="vec0" in ddl and "cosine" in ddl,
        permissions=all(
            S_IMODE(p.stat().st_mode) == mode
            for project in (a, b)
            for p, mode in ((project / INDEX, 0o600), ((project / INDEX).parent, 0o700))
        ),
        channels=not channel_errors,
    )
    if set(cfg["probes"]) != checks.keys():
        raise ValueError("Security inventory")
    t["security"] = [{"probe": k, "passed": checks[k]} for k in cfg["probes"]]
    for key, passed in checks.items():
        result.check(
            key,
            passed,
            True,
            channel_errors if key == "channels" else vision_meta if key in vision_meta["statuses"] else "",
        )
    result.kpis = {
        "queries": len(cfg["queries"]),
        "chunks": len(fidelity),
        "headers": sum(headers) / len(headers),
        "dropped": dropped,
        "locator_fidelity": sum(r["exact"] for r in fidelity) / len(fidelity),
        "max_parent_chars": max(r["parent_chars"] for r in fidelity),
        "wrapped": sum(wraps) / len(wraps),
        "vector_count": stats["vector_count"],
        "ablation": t["ablation"],
        "vision": vision_meta,
        "probes": checks,
        "public_cache_writes": len(list(cache.rglob("*.npy"))),
    }


def run(providers):
    result = Documents()
    cfg = json.loads((CONFIG / "doc_retrieval_suite.json").read_bytes())
    if len({q["query_id"] for q in cfg["queries"]}) < 30 or len(cfg["probes"]) < 10:
        raise ValueError("Document coverage")
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        with patch.dict(os.environ, PK_V6_EMBED_CACHE_DIR=str(root / "public")):
            _evaluate(root, cfg, providers, result)
    return result
