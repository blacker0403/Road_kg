"""Project-private document chunks and incremental lexical/vector retrieval."""
from __future__ import annotations

from contextlib import closing, contextmanager
import fcntl
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory

from ..agent_v5 import regional_materials


def _span(first, last):
    return str(first) if first == last else f"{first}–{last}"


class _Chunks:
    """Pack consecutive children from one section, page or table into a bounded parent."""

    def __init__(self, child_chars, parent_chars):
        if not 0 < child_chars <= parent_chars:
            raise ValueError("子块和父块的字符预算无效。")
        self.limit, self.parent_limit = child_chars, parent_chars
        self.rows, self.pending, self.headings = [], [], []
        self.size = 0

    def flush(self):
        if self.pending:
            excerpt = "\n".join(row["text"] for row in self.pending)[:self.parent_limit]
            parent_id = f"p{len(self.rows) + 1}"
            for row in self.pending:
                self.rows.append(dict(row, parent_id=parent_id, parent_excerpt=excerpt))
            self.pending.clear()
            self.size = 0

    def heading(self, level, title):
        self.flush()
        while self.headings and self.headings[-1][0] >= level:
            self.headings.pop()
        self.headings.append((level, title))

    def add(self, text, locator, kind="paragraph", *, ocr=False):
        text = text.strip()
        # Tables have already been partitioned by row. A single very wide header
        # must travel with its data, even when it exceeds the target chunk size.
        step = max(len(text), self.limit) if kind == "table" else self.limit
        for pos in range(0, len(text), step):
            part = text[pos:pos + step]
            if self.size + len(part) > self.parent_limit:
                self.flush()
            self.pending.append(dict(text=part, locator=locator, chunk_kind=kind, ocr=ocr,
                                     section_path=[title for _, title in self.headings]))
            self.size += len(part) + 1

    def lines(self, lines, locate, *, header=""):
        """Keep whole rows where possible. The locator refers to the data, not the repeated header."""
        if header:
            self.flush()
        # A wide repeated header is overhead. Keep at least half the child budget
        # for data, even if that means exceeding the target size to retain column names.
        room = self.limit - len(header) - 1 if header and len(header) + 1 <= self.limit // 2 else self.limit
        group, size, first, last = [], 0, None, None

        def emit():
            if group:
                value = "\n".join(group)
                if header:
                    value = header + "\n" + value
                self.add(value, locate(first, last), "table" if header else "paragraph")

        for number, line in lines:
            # The child target is soft for a table: never detach a value from
            # the preceding columns or assign it to the wrong repeated heading.
            parts = (line,) if header else (line[pos:pos + room] for pos in range(0, len(line), room))
            for part in parts:
                if size + len(part) > room:
                    emit()
                    group, size = [], 0
                if not group:
                    first = number
                last = number
                group.append(part)
                size += len(part) + 1
        emit()
        if header:
            self.flush()


def _docx_chunks(out, data):
    from docx import Document
    from docx.table import Table

    for i, block in enumerate(Document(BytesIO(data)).iter_inner_content(), 1):
        if isinstance(block, Table):
            rows = (" | ".join(cell.text.strip() for cell in row.cells) for row in block.rows)
            header = next(rows, "")
            if len(block.rows) == 1:
                out.add(header, f"第 {i} 块 · 表格第 1 行", "table")
            else:
                out.lines(enumerate(rows, 2), lambda a, b: f"第 {i} 块 · 表格第 {_span(a, b)} 行", header=header)
        elif text := block.text.strip():
            level = re.fullmatch(r"(?:Heading|标题)\s*(\d+)", block.style.name, re.I)
            if level or block.style.name in ("Title", "标题"):
                out.heading(int(level[1]) if level else 0, text)
            else:
                out.add(text, f"第 {i} 段")


def _heading(line):
    if match := re.fullmatch(r"(#{1,6})\s+(.+?)(?:\s+#+)?", line):
        return len(match[1]), match[2]
    if match := re.match(r"第[一二三四五六七八九十百零〇\d]+([章节])", line):
        return (1 if match[1] == "章" else 2), line
    if match := re.match(r"(\d+(?:\.\d+)+)\s+\S", line):
        return match[1].count(".") + 1, line
    return None


def _text_chunks(out, data):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("gb18030")
    lines = [s.strip() for s in text.splitlines()]

    def location(a, b):
        return f"第 {_span(a, b)} 行"

    i = 0
    while i < len(lines):
        line = lines[i]
        following = lines[i + 1] if i + 1 < len(lines) else ""
        if not line:
            i += 1
        elif heading := _heading(line):
            out.heading(*heading)
            i += 1
        elif re.fullmatch(r"={3,}|-{3,}", following):
            out.heading(1 if following.startswith("=") else 2, line)
            i += 2
        elif (sep := next((s for s in ("|", "\t") if s in line and s in following), None)):
            start = i + 1
            if sep == "|" and all(re.fullmatch(r":?-+:?", c.strip()) for c in following.strip("|").split("|")):
                start += 1
            i = start
            while i < len(lines) and sep in lines[i]:
                i += 1
            if i == start:
                out.add(line, location(start - 1, start - 1), "table")
            else:
                out.lines(((j + 1, lines[j]) for j in range(start, i)), location, header=line)
        else:
            start = i
            i += 1
            while (i < len(lines) and lines[i] and not _heading(lines[i])
                   and not (i + 1 < len(lines) and re.fullmatch(r"={3,}|-{3,}", lines[i + 1]))
                   and not any(c in lines[i] for c in ("|", "\t"))):
                i += 1
            out.lines(((j + 1, lines[j]) for j in range(start, i)), location)


def _extracted_pages(data, suffix):
    """Use V5's local PDFKit/Vision or pdftotext adapter on a private copy of the pinned bytes."""
    try:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / ("source" + suffix)
            path.write_bytes(data)
            return regional_materials._pages(path)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return []


def _image_info(data, suffix):
    from PIL import Image

    try:
        with Image.open(BytesIO(data)) as image:
            return dict(format=image.format, width=image.width, height=image.height)
    except (OSError, ValueError, Image.DecompressionBombError):
        pass
    # Pillow installations without a HEIC codec can still use macOS ImageIO for dimensions.
    info = dict(format=suffix[1:].upper(), width=None, height=None)
    if suffix == ".heic" and sys.platform == "darwin":
        try:
            with TemporaryDirectory() as tmp:
                path = Path(tmp) / "source.heic"
                path.write_bytes(data)
                result = subprocess.run(["/usr/bin/sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
                                        capture_output=True, check=True, text=True, timeout=10)
                for name, value in re.findall(r"pixel(Width|Height):\s*(\d+)", result.stdout):
                    info[name.lower()] = int(value)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return info


def _source_bytes(path):
    if path.absolute() != path.resolve():
        raise ValueError("资料原件不得包含符号链接。")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("资料原件须为普通文件。")
        return stream.read()


def chunk_document(path: Path, *, description="", vision_summary=None, ocr_text="", legacy_chunks=None,
                   child_chars=500, parent_chars=1500, source_bytes=None) -> list[dict]:
    """Build deterministic, document-local parent IDs. Reuse even empty V5 OCR results."""
    path = Path(path)
    suffix = path.suffix.lower()
    out = _Chunks(child_chars, parent_chars)
    pages = legacy_chunks
    data = source_bytes
    if data is None and not (suffix == ".pdf" and pages is not None):
        data = _source_bytes(path)
    if pages is None and (suffix == ".pdf" or suffix in regional_materials.IMAGES and not ocr_text):
        pages = _extracted_pages(data, suffix)
    pages = pages or []
    description = description or next((r["text"] for r in pages if r.get("locator") == "用户说明"), "")
    pages = [r for r in pages if r.get("locator") != "用户说明"]
    out.add(description, "用户说明", "description")
    out.flush()
    if suffix == ".docx":
        _docx_chunks(out, data)
    elif suffix in (".md", ".txt"):
        _text_chunks(out, data)
    elif suffix == ".pdf":
        for i, page in enumerate(pages, 1):
            match = re.fullmatch(r"第\s*(\d+)\s*页", page.get("locator", ""))
            number = int(match[1]) if match else i
            paragraphs = (s.strip() for s in page["text"].splitlines() if s.strip())
            for j, text in enumerate(paragraphs, 1):
                out.add(text, f"第 {number} 页 · 第 {j} 段", ocr=bool(page.get("ocr")))
            out.flush()
    elif suffix in regional_materials.IMAGES:
        info = _image_info(data, suffix)
        if vision_summary:
            fields = ("summary_zh", "epistemic_note", "scene_type", "pavement_surface_cue",
                      "suspected_distresses", "severity_cue", "environment_and_context", "visible_markers")
            cues = [vision_summary[k] for k in fields if vision_summary.get(k)]
            out.add("\n".join("、".join(v) if isinstance(v, list) else v for v in cues), "视觉摘要", "vision")
        out.add(ocr_text or "\n".join(r["text"] for r in pages), "图片", "ocr", ocr=True)
        size = f" {info['width']}×{info['height']} 像素" if info["width"] and info["height"] else ""
        out.add(info["format"] + size, "图片", "image_metadata")
        out.flush()
        for row in out.rows:
            row.update(image_metadata=info, vision_status="ok" if vision_summary else "not_requested")
    else:
        raise ValueError("资料格式不支持分块。")
    out.flush()
    return out.rows


_INDEX_DIR = "materials_index"
_DB_NAME = "vec_store.sqlite3"


def _load_vec(db):
    try:
        import sqlite_vec
        db.enable_load_extension(True)
        try:
            sqlite_vec.load(db)
        finally:
            db.enable_load_extension(False)
        return True
    except (ImportError, AttributeError, OSError, sqlite3.Error):
        return False


@contextmanager
def _project_root(project_dir, *, write):
    from .knowledge_index import _directory

    project = Path(project_dir).absolute()
    if project != project.resolve():
        raise ValueError("项目资料索引路径不得包含符号链接。")
    with _directory(project) as root:
        # Serialize snapshot acquisition and publication per project, not across projects.
        fcntl.flock(root, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        yield project, root


@contextmanager
def _index_db(project, root, *, write):
    """Pin the directory and DB inode. SQLite opens its own handle, so check it again before use."""
    from .knowledge_index import _directory

    if write:
        try:
            os.mkdir(_INDEX_DIR, mode=0o700, dir_fd=root)
        except FileExistsError:
            pass
    path = project / _INDEX_DIR / _DB_NAME
    with _directory(_INDEX_DIR, root) as folder:
        if write:
            os.fchmod(folder, 0o700)
        for suffix in ("-journal", "-wal", "-shm"):
            try:
                info = os.stat(_DB_NAME + suffix, dir_fd=folder, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("项目资料索引日志异常。")
            if not write and info.st_size and suffix in ("-journal", "-wal"):
                # An immutable reader cannot replay an outstanding transaction.
                raise ValueError("项目资料索引存在未合并的日志。")
        flags = os.O_NOFOLLOW | os.O_NONBLOCK | (os.O_RDWR | os.O_CREAT if write else os.O_RDONLY)
        fd = os.open(_DB_NAME, flags, 0o600, dir_fd=folder)
        try:
            pinned = os.fstat(fd)
            if not stat.S_ISREG(pinned.st_mode) or pinned.st_nlink != 1:
                raise ValueError("项目资料索引须为独立普通文件。")
            if write:
                os.fchmod(fd, 0o600)
            # The shared project lock excludes publishers. immutable also prevents
            # SQLite from creating WAL sidecars when opening a read-only database.
            uri = path.as_uri() + ("?mode=rw" if write else "?mode=ro&immutable=1")
            with closing(sqlite3.connect(uri, uri=True)) as db, db:
                if path != path.resolve() or not os.path.samestat(pinned, path.lstat()):
                    raise ValueError("项目资料索引路径发生变化。")
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA temp_store=MEMORY")
                vec = _load_vec(db)
                if write:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("CREATE TABLE IF NOT EXISTS index_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
                meta = dict(db.execute("SELECT key,value FROM index_meta"))
                owner = os.fstat(root)
                identity = f"{owner.st_dev}:{owner.st_ino}"
                if not meta and write:
                    db.execute("INSERT INTO index_meta VALUES('project',?)", (identity,))
                    db.execute("""CREATE TABLE doc_chunks(
                        id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id TEXT NOT NULL, chunk_index INTEGER NOT NULL,
                        digest TEXT NOT NULL, text TEXT NOT NULL, locator TEXT, chunk_kind TEXT,
                        section_path TEXT, parent_excerpt TEXT, vision_status TEXT, UNIQUE(doc_id,chunk_index))""")
                    db.execute("CREATE VIRTUAL TABLE doc_chunks_fts USING fts5(terms)")
                elif meta.get("project") != identity:
                    raise ValueError("资料索引不属于该项目。")
                yield db, vec, meta
        finally:
            os.close(fd)


def _source_chunks(project):
    from .knowledge_index import _document_body, _materials

    for item, parts in _materials(project, False):
        for i, part in enumerate(parts):
            text = part.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            raw = json.dumps([item, part], ensure_ascii=False, sort_keys=True)
            digest = sha256(raw.encode()).hexdigest()
            body, headings = _document_body(part)
            yield (item["id"], i), (digest, body, part, headings)


def _sync_chunks(db, sources):
    from .knowledge_index import _tokens

    old = {(doc, i): (rowid, digest) for rowid, doc, i, digest in
           db.execute("SELECT id,doc_id,chunk_index,digest FROM doc_chunks")}
    updated = {key for key in sources.keys() & old.keys() if sources[key][0] != old[key][1]}
    retired = old.keys() - sources.keys() | updated
    for key in retired:
        db.execute("DELETE FROM doc_chunks_fts WHERE rowid=?", (old[key][0],))
        db.execute("DELETE FROM doc_chunks WHERE id=?", (old[key][0],))
    active = {}
    for key, (digest, body, part, headings) in sources.items():
        if key in old and key not in retired:
            active[key] = old[key][0]
            continue
        rowid = db.execute("""INSERT INTO doc_chunks(doc_id,chunk_index,digest,text,locator,chunk_kind,
                              section_path,parent_excerpt,vision_status) VALUES (?,?,?,?,?,?,?,?,?)""",
                           (*key, digest, part["text"], part.get("locator"), part.get("chunk_kind", "legacy"),
                            json.dumps(headings, ensure_ascii=False), part.get("parent_excerpt"),
                            part.get("vision_status"))).lastrowid
        db.execute("INSERT INTO doc_chunks_fts(rowid,terms) VALUES (?,?)", (rowid, " ".join(_tokens(body))))
        active[key] = rowid
    previous = {k[0] for k in old}
    current = {k[0] for k in sources}
    changed = {k[0] for k in (old.keys() ^ sources.keys()) | updated}
    return active, dict(added=len(current - previous), removed=len(previous - current),
                        changed=len(changed & previous & current), doc_count=len(current))


def _provider_id(provider):
    cls = type(provider)
    return json.dumps([getattr(provider, "fingerprint", None) or (cls.__module__ + "." + cls.__qualname__),
                       getattr(provider, "dim", None), getattr(provider, "dimension", None)], default=str)


def _embed(db, meta, provider, texts, present):
    """Encode only missing chunks, and replace the whole vector space if the model changes."""
    from .knowledge_index import _unit_vectors

    identity = _provider_id(provider)
    dimension = int(meta.get("dimension", 0))
    rebuild = not dimension or identity != meta.get("provider")
    missing = [i for i in texts if rebuild or i not in present]
    if not missing:
        return dimension
    vectors = _unit_vectors(provider.encode([texts[i] for i in missing]), len(missing))
    if not rebuild and vectors.shape[1] != dimension:
        rebuild = True
        missing = list(texts)
        vectors = _unit_vectors(provider.encode(list(texts.values())), len(missing))
    if rebuild:
        dimension = vectors.shape[1]
        db.execute("DROP TABLE IF EXISTS doc_vec")
        db.execute(f"CREATE VIRTUAL TABLE doc_vec USING vec0(embedding float[{dimension}] distance_metric=cosine)")
        db.executemany("INSERT OR REPLACE INTO index_meta VALUES(?,?)",
                       [("dimension", str(dimension)), ("provider", identity)])
    db.executemany("INSERT INTO doc_vec(rowid,embedding) VALUES (?,?)",
                   ((i, vector.tobytes()) for i, vector in zip(missing, vectors, strict=True)))
    return dimension


def _vector_ids(db, vec, meta):
    if vec and "dimension" in meta:
        return {i for i, in db.execute("SELECT rowid FROM doc_vec")}
    return set()


def _sync(db, vec, meta, sources, provider):
    active, stats = _sync_chunks(db, sources)
    texts = {rowid: sources[key][1] for key, rowid in active.items()}
    present = _vector_ids(db, vec, meta)
    # AUTOINCREMENT prevents orphan vectors from aliasing new rows after an FTS-only session.
    for rowid in present - texts.keys():
        db.execute("DELETE FROM doc_vec WHERE rowid=?", (rowid,))
    count = len(present & texts.keys())
    dimension = int(meta.get("dimension", 0))
    usable = False
    if provider is not None and vec and texts:
        db.execute("SAVEPOINT embeddings")
        try:
            dimension = _embed(db, meta, provider, texts, present)
            count, usable = len(texts), True
        except Exception:
            # A model or vec0 failure must not discard the new lexical snapshot.
            db.execute("ROLLBACK TO embeddings")
        finally:
            db.execute("RELEASE embeddings")
    stats.update(chunk_count=len(active), vector_count=count, dimension=dimension,
                 vector_indexed=bool(active) and count == len(active))
    return stats, active, usable


def sync_project_document_index(project_dir, dense_provider=None):
    """Update this project's active chunks only. The optional encoder never uses a shared cache."""
    with _project_root(project_dir, write=True) as (project, root):
        sources = dict(_source_chunks(project))
        if not sources and not (project / _INDEX_DIR / _DB_NAME).exists():
            return dict(added=0, removed=0, changed=0, doc_count=0, chunk_count=0, vector_count=0,
                        dimension=0, vector_indexed=False)
        with _index_db(project, root, write=True) as (db, vec, meta):
            return _sync(db, vec, meta, sources, dense_provider)[0]


def index_stats(project_dir):
    """A read-only projection for the local material list. Never create an index just to list it."""
    try:
        with _project_root(project_dir, write=False) as (project, root), \
                _index_db(project, root, write=False) as (db, vec, meta):
            indexed = _vector_ids(db, vec, meta)
            result = {}
            for i, key in db.execute("SELECT id,doc_id FROM doc_chunks"):
                row = result.setdefault(key, dict(chunk_count=0, vector_indexed=True))
                row["chunk_count"] += 1
                row["vector_indexed"] &= i in indexed
            return result
    except (OSError, ValueError, sqlite3.Error):
        return {}


def material_chunk_count(folder):
    """Count a legacy or unindexed material without triggering ingestion from a GET."""
    from .knowledge_index import _directory, _read_json
    if folder.absolute() != folder.resolve():
        return 0
    try:
        with _directory(folder) as fd:
            names = os.listdir(fd)
            if "withdrawn" in names:
                return 0
            chunks = _read_json(fd, "chunks_v2.json" if "chunks_v2.json" in names else "text.json")
            return sum(isinstance(c, dict) and bool(c.get("text")) for c in chunks)
    except (OSError, ValueError, TypeError):
        return 0


def search_index(project_dir, query, eligible, dense_provider=None):
    """Read a current snapshot for scoped (doc_id, i[, text, body]) entries, or request in-memory fallback."""
    from .knowledge_index import _tokens, _unit_vectors

    try:
        with _project_root(project_dir, write=False) as (project, root):
            with _index_db(project, root, write=False) as (db, vec, meta):
                active = {(doc, i): (rowid, digest) for rowid, doc, i, digest in
                          db.execute("SELECT id,doc_id,chunk_index,digest FROM doc_chunks")}
                sources = dict(_source_chunks(project))
                if active.keys() != sources.keys() or any(active[k][1] != sources[k][0] for k in active):
                    return None
                positions = {}
                for j, entry in enumerate(eligible):
                    key = tuple(entry[:2])
                    if (key not in active or len(entry) > 2 and entry[2] != sources[key][2]["text"]
                            or len(entry) > 3 and entry[3] != sources[key][1]):
                        return None
                    positions[active[key][0]] = j
                db.execute("CREATE TEMP TABLE eligible(id INTEGER PRIMARY KEY, pos INTEGER)")
                db.executemany("INSERT INTO eligible VALUES (?,?)", positions.items())
                channels = {"fts5": []}
                words = dict.fromkeys(_tokens(query))
                if words:
                    expr = " OR ".join('"' + w.replace('"', '""') + '"*' for w in words)
                    if len(positions) == len(active):
                        hits = db.execute("""SELECT e.pos FROM doc_chunks_fts f JOIN eligible e ON f.rowid=e.id
                                             WHERE doc_chunks_fts MATCH ? ORDER BY f.rank,e.pos""", (expr,))
                    else:
                        # Filtering MATCH results alone still lets excluded rows affect FTS5's IDF and avgdl.
                        db.execute("CREATE VIRTUAL TABLE temp.scoped_fts USING fts5(terms)")
                        db.execute("""INSERT INTO scoped_fts(rowid,terms)
                                      SELECT e.pos,f.terms FROM eligible e JOIN doc_chunks_fts f ON f.rowid=e.id""")
                        hits = db.execute("""SELECT rowid FROM scoped_fts WHERE scoped_fts MATCH ?
                                             ORDER BY rank,rowid""", (expr,))
                    channels["fts5"] = [i for i, in hits]
                if (positions and dense_provider is not None and meta.get("provider") == _provider_id(dense_provider)
                        and positions.keys() <= _vector_ids(db, vec, meta)):
                    try:
                        vector = _unit_vectors(dense_provider.encode([query]), 1)[0]
                        if len(vector) == int(meta["dimension"]):
                            # vec0 caps k at 4096; constrain rowids before applying its KNN limit.
                            hits = db.execute("""SELECT rowid,distance FROM doc_vec WHERE embedding MATCH ? AND k=?
                                                 AND rowid IN (SELECT id FROM eligible) ORDER BY distance""",
                                              (vector.tobytes(), min(len(positions), 4096)))
                            ordered = sorted(hits, key=lambda r: (r[1], positions[r[0]]))
                            channels["dense"] = [positions[i] for i, _ in ordered]
                    except Exception:
                        pass
                return channels
    except (OSError, ValueError, sqlite3.Error):
        return None


def register_material(manager, meta, filename, content, spec):
    """Use V5 validation and identity, including for a valid photo without a text layer."""
    try:
        return regional_materials.add_material(manager, meta, filename, content, spec)
    except ValueError as exc:
        suffix = Path(filename).suffix.lower()
        # Only the post-validation no-text outcomes are recoverable. Do not bypass
        # route/segment, year, file name or duplicate validation.
        if (suffix not in regional_materials.IMAGES or spec.note.strip()
                or not str(exc).startswith(("未识别到可读文字。", "无法读取正文，"))):
            raise
        info = _image_info(content, suffix)
        if not info.get("width") or not info.get("height"):
            raise
    root = regional_materials._folder(manager, meta)
    digest = sha256(content).hexdigest()
    key = sha256((digest + spec.model_dump_json()).encode()).hexdigest()
    item = dict(id=key, filename=filename, sha256=digest, blocks=0, ocr=False, **spec.model_dump(exclude={"note"}))
    with TemporaryDirectory(dir=root) as tmp:
        out = Path(tmp)
        (out / ("source" + suffix)).write_bytes(content)
        (out / "item.json").write_text(json.dumps(item, ensure_ascii=False), encoding="utf-8")
        (out / "text.json").write_text("[]", encoding="utf-8")
        try:
            out.rename(root / key)
        except OSError as exc:
            if (root / key).exists():
                raise ValueError("相同资料和适用范围已登记。") from exc
            raise
    return item


def prepare_chunks(source, content, vision=None):
    """Read the publisher's existing OCR exactly once. The original bytes remain immutable."""
    from .knowledge_index import _directory, _read_json

    if source.parent.absolute() != source.parent.resolve():
        raise ValueError("资料目录不允许使用链接。")
    with _directory(source.parent) as folder:
        legacy = _read_json(folder, "text.json")
    summary = vision.summary.model_dump() if vision and vision.summary else None
    chunks = chunk_document(source, source_bytes=content, legacy_chunks=legacy, vision_summary=summary)
    if vision is not None:
        for part in chunks:
            part["vision_status"] = vision.status
    return chunks or legacy


def sync_local_index(project):
    """The canonical material remains usable when a derived index cannot be built."""
    from .knowledge_index import _model
    try:
        provider = _model()
    except Exception:
        provider = None
    try:
        sync_project_document_index(project, provider)
    except (sqlite3.Error, ValueError, OSError):
        return {}
    return index_stats(project)
