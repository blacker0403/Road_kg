"""Recipient-specific projection of locally indexed project-document excerpts."""
from html import escape, unescape
import json
from unicodedata import category, normalize

from .schemas import canonical
from .transport import InferenceError, IntranetQwenTransport, qwen, wire_bytes


def permits_excerpts(transport):
    return isinstance(transport, IntranetQwenTransport) and transport.allow_intranet_document_excerpts is True


def _documents(messages):
    """Parse only the tool envelope. Retain the host-owned suffix byte for byte."""
    decoder = json.JSONDecoder(object_pairs_hook=qwen._unique)
    for index, message in enumerate(messages):
        if message.get("role") != "tool":
            continue
        content = message.get("content") or ""
        try:
            receipt, end = decoder.raw_decode(content)
        except (ValueError, RecursionError):
            raise InferenceError("privacy") from None
        if (isinstance(receipt, dict) and receipt.get("artifact_kind") == "project_documents"
                and isinstance(receipt.get("preview"), list)):
            yield index, receipt, content[end:]


def _normalized(text):
    """Map a normalized quotation back to its span in the original string."""
    letters, offsets = [], []
    for i, char in enumerate(text):
        for c in normalize("NFKC", char).casefold():
            if not c.isspace() and category(c)[0] not in "PC":
                letters.append(c)
                offsets.append(i)
    return "".join(letters), offsets


class _Quotes:
    """Match only text derived from a recorded disclosure, never a prose authority heuristic."""
    def __init__(self, snippets):
        self.spans = set()
        for text in snippets:
            full, _ = _normalized(text)
            if full:
                self.spans.add(full)
            clauses = text.translate(str.maketrans({c: "\n" for c in "。！？；，,;!?\n"}))
            for clause in clauses.splitlines():
                part, _ = _normalized(clause)
                if len(part) >= 4:
                    self.spans.add(part)

    def text(self, text):
        if not isinstance(text, str) or not text or not self.spans:
            return text
        # Handoff decisions and function arguments are themselves JSON strings.
        if text.lstrip().startswith(("{", "[")):
            try:
                data = json.loads(text, object_pairs_hook=qwen._unique)
                projected = self.fields(data)
                return text if data == projected else canonical(projected)
            except (ValueError, RecursionError):
                pass  # A compacted decision can end mid-string.
        norm, offsets = _normalized(text)
        hits = []
        for span in self.spans:
            # A bounded prefix also covers a clause cut short by context compaction.
            prefix = span[:min(8, max(4, len(span) - 2))]
            start = norm.find(prefix)
            while start != -1:
                n = len(prefix)
                while n < len(span) and start + n < len(norm) and norm[start + n] == span[n]:
                    n += 1
                hits.append((offsets[start], offsets[start+n-1] + 1))
                start = norm.find(prefix, start + 1)
        if not hits:
            return text
        parts, end = [], 0
        for lo, hi in sorted(hits):
            if lo >= end:
                parts.extend((text[end:lo], "〔资料摘录已隐藏〕"))
            end = max(end, hi)
        return "".join([*parts, text[end:]])

    def fields(self, value):
        if isinstance(value, dict):
            return {k: self.fields(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.fields(v) for v in value]
        return self.text(value)

    def message(self, message):
        content = message.get("content") or ""
        if message["role"] == "assistant":
            view = message | {k: self.text(message[k]) for k in ("content", "reasoning_content") if k in message}
            if message.get("tool_calls"):
                view["tool_calls"] = []
                for call in message["tool_calls"]:
                    fn = call["function"]
                    args = self.text(fn["arguments"])
                    view["tool_calls"].append(call | {"function": fn | {"arguments": args}})
            return view
        if message["role"] == "user" and content.startswith("<handoff>"):
            card, end = json.JSONDecoder().raw_decode(content, len("<handoff>"))
            for key in ("decisions", "constraints", "failures"):
                if key in card:
                    card[key] = self.fields(card[key])
            return message | {"content": "<handoff>" + canonical(card) + content[end:]}
        if message["role"] == "user" and content.startswith("<review_feedback>"):
            raw, sep, suffix = content.partition("</review_feedback>")
            value = self.text(unescape(raw.removeprefix("<review_feedback>")))
            return message | {"content": "<review_feedback>" + escape(value) + sep + suffix}
        return message


class DocumentExcerpts:
    """The only durable bindings are local to the session that actually emitted the excerpts."""
    def __init__(self, registry, sessions):
        self.registry = registry
        self.sessions = sessions
        self.issued = {}

    def restore(self, *, legacy=False):
        self.issued.update(self.sessions.document_excerpts())
        if legacy and not self.issued:
            # Sessions written before this index existed can already contain a
            # handoff without its original tool observations.
            for _, _, kind, body in self.sessions.wire():
                if kind == "request" and b'safe_snippet\\' in body:
                    self.issued.update(self.new_bindings(json.loads(body)))

    def new_bindings(self, messages):
        result = {}
        for _, receipt, _ in _documents(messages):
            candidates = {(r["doc_id"], r["safe_snippet"]) for r in receipt["preview"]
                          if isinstance(r, dict) and "doc_id" in r and "safe_snippet" in r}
            candidates -= self.issued.keys()
            if not candidates:
                continue
            try:
                rows = self.registry.store.read(self.sessions.sid, receipt["artifact_id"])
            except (KeyError, ValueError, OSError):
                rows = []
            for row in rows:
                key = (row.get("doc_id"), row.get("safe_snippet"))
                if key in candidates:
                    result[key] = {k: row.get(k) for k in ("route_id", "region", "segment_id", "source_year", "available_year")}
            for key in candidates:
                result.setdefault(key, None)  # An unresolvable historical citation has no replay permission.
        return result

    def live_ids(self, scope):
        from .knowledge_index import material_scope_match
        spatial = self.registry.adapter.material_scope(scope.summary())
        cutoff = scope.as_of_year or scope.year
        live = self.registry.live_document_ids(spatial, cutoff=cutoff)
        for (doc, _), meta in self.issued.items():
            if (meta is None or material_scope_match(meta, **spatial) is None
                    or cutoff and any((meta.get(k) or 0) > cutoff for k in ("source_year", "available_year"))):
                live.discard(doc)
        return live

    def project(self, messages, scope, transport):
        documents = list(_documents(messages))
        if not documents and not self.issued:
            return messages
        live = self.live_ids(scope) if permits_excerpts(transport) else set()
        hidden = {text for doc, text in self.issued if doc not in live}
        view = list(messages)
        for index, receipt, suffix in documents:
            changed = False
            for row in receipt["preview"]:
                if not isinstance(row, dict) or "safe_snippet" not in row:
                    continue
                if not isinstance(row.get("doc_id"), str) or row["doc_id"] not in live:
                    text = row.pop("safe_snippet")
                    if isinstance(text, str):
                        hidden.add(text)
                    changed = True
            if changed:
                view[index] = view[index] | {"content": wire_bytes(receipt).decode() + suffix}
        if hidden:
            quotes = _Quotes(hidden)
            view = [quotes.message(m) for m in view]
        return view

    def handoff(self, spec, transport):
        live = self.live_ids(spec.execution_scope or spec.scope) if permits_excerpts(transport) else set()
        hidden = {text for doc, text in self.issued if doc not in live}
        if not hidden:
            return spec
        quotes = _Quotes(hidden)
        values = spec.model_dump()
        values["goal"] = quotes.text(values["goal"])
        values["constraints"] = quotes.fields(values["constraints"])
        if candidate := values["candidate_delivery"]:
            candidate["answer"] = quotes.text(candidate["answer"])
        return type(spec).model_validate(values)

