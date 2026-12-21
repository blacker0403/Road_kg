"""Bound incoming receipts once. Compaction builds a new view, never rewriting sent bytes."""
from functools import partial
from html import escape, unescape
import json

from .schemas import ARTIFACT_REF, FieldSlice, PaginationInfo, ToolReceipt, canonical, real_request, split_handoff
from .feature_flags import FeatureFlags, render_prompt_snapshot
from .skills import SkillLoader
from .status_bar import render_status
from .transport import sanitize_receipt_for_egress, wire_bytes


class ContextBudgetError(ValueError):
    """Even the frozen prefix and indispensable active messages cannot fit."""


def bounded_receipt(receipt: ToolReceipt, *, total, offset=0, limit=15, options=None, row_char_offset=None,
                    field_offset=None):
    """L1. Move the cursor by rows actually shown, not by the requested page size."""
    data = receipt.model_copy(deep=True)
    data.preview = data.preview[:15]
    page = PaginationInfo(offset=offset, limit=limit, total_rows=total, truncated=False)
    clipped = False
    fragment = None
    field = {"screening": "treatments", "plan": "options", "forecast": "yearly"}.get(data.artifact_kind)
    if field and data.preview and data.preview[0].get(field):
        # Preserve the local baseline. Project before slicing or sending a private observation.
        if field_offset is not None:
            data = sanitize_receipt_for_egress(data)
        if row_char_offset is not None:
            raise ValueError("派生明细请使用 field_offset")
    else:
        field = None
    data.pagination = page
    if field_offset is not None:
        if not field or field_offset >= len(data.preview[0][field]):
            raise ValueError("明细分片越界")
        row = data.preview[0]
        values = row[field]
        items = []
        for item in values[field_offset:field_offset + 15]:
            if items and len(canonical([*items, item])) > 900:
                break
            items.append(item)
        part = FieldSlice(field=field, offset=field_offset, total=len(values), items=items)
        data.preview = [dict(artifact_row_index=row.get("artifact_row_index", offset), field_slice=part.model_dump())]
        if field_offset + len(items) < len(values):
            fragment = field_offset + len(items)
    if row_char_offset is not None:
        if not data.preview:
            raise ValueError("明细行越界")
        row = dict(data.preview[0])
        index = row.pop("artifact_row_index", offset)
        raw = canonical(row)
        if row_char_offset >= len(raw):
            raise ValueError("行内字符位置越界")
        chunk = raw[row_char_offset:row_char_offset + 450]
        data.preview = [dict(artifact_row_index=index, row_json=chunk, row_char_offset=row_char_offset)]
        if row_char_offset + len(chunk) < len(raw):
            fragment = row_char_offset + len(chunk)
    while True:
        cursor = offset + len(data.preview)
        page.truncated = clipped or cursor < total or fragment is not None
        page.next_args = (dict(artifact_id=data.artifact_id, offset=cursor, limit=limit, **(options or {}))
                          if cursor < total else None)
        if fragment is not None:
            page.next_args = dict(artifact_id=data.artifact_id, offset=offset, limit=1, **(options or {}))
            page.next_args["field_offset" if field else "row_char_offset"] = fragment
        if len(data.model_dump_json()) <= 2500:
            return data
        clipped = True
        if len(data.preview) > 1:
            data.preview.pop()
        elif data.preview and field_offset is None and row_char_offset is None and "_omitted_fields" not in data.preview[0]:
            row = data.preview[0]
            reduced = {"artifact_row_index": row["artifact_row_index"]} if "artifact_row_index" in row else {}
            for k, v in row.items():
                if k != field and len(canonical(reduced | {k: v})) <= 900:
                    reduced[k] = v
            data.preview = [reduced | {"_omitted_fields": len(row) - len(reduced)}]
            fragment = 0
        elif len(canonical(data.metrics)) > 650:
            data.metrics = {k: v for k, v in data.metrics.items() if len(canonical(v)) < 100}
            while len(canonical(data.metrics)) > 650:
                data.metrics.popitem()
        elif data.issues:
            data.issues.pop()
        elif data.provenance:
            data.provenance.pop()
        else:
            raise ValueError("分页条件超出回执上限")


def strip_noise(message):
    """L2. Strip only protocol noise at ingress, never edit already emitted messages."""
    keep = {"role", "content", "reasoning_content", "tool_calls", "tool_call_id", "name"}
    return {k: v for k, v in message.items() if k in keep and (k == "content" or v is not None)}


def _record(messages):
    constraints, decisions, failures = [], [], []
    for i, msg in enumerate(messages):
        content = msg.get("content") or ""
        if real_request(msg):
            _, content = split_handoff(content)
            constraints.append(content.split("</user_request>")[0].removeprefix("<user_request>"))
        elif msg["role"] == "assistant":
            following = messages[i + 1] if i + 1 < len(messages) else {}
            feedback = following.get("content") or ""
            if following.get("role") == "user" and feedback.startswith("<delivery_check>"):
                reason = feedback.removeprefix("<delivery_check>").partition("</delivery_check>")[0]
                failures.append({"code": "delivery_check", "message": unescape(reason)})
                continue
            for call in msg.get("tool_calls", []):
                constraints.append(call["function"])
            if content:
                decisions.append(content)
        elif msg["role"] == "tool":
            try:
                receipt, _ = json.JSONDecoder().raw_decode(content)
                if receipt.get("error") or receipt.get("issues"):
                    failures.append(receipt.get("error") or receipt["issues"])
            except (ValueError, AttributeError):
                failures.append(content.partition("<agent_status>")[0])
    return dict(constraints=constraints, decisions=decisions, failures=failures,
                artifact_ids=list(dict.fromkeys(ARTIFACT_REF.findall(canonical(messages)))))


def _tail(items, budget=1450):
    """Bound each category independently so a long decision cannot evict all constraints."""
    kept = []
    for item in reversed(items[-18:]):
        raw = wire_bytes(item)
        if len(raw) > 360:
            text = item if isinstance(item, str) else canonical(item)
            item = text.encode()[:260].decode("utf-8", errors="ignore") + "…"
        budget -= len(wire_bytes(item)) + 1
        if budget < 0:
            break
        kept.append(item)
    return kept[::-1]


def _shrink(card):
    """Yield successively smaller cards, keeping references ahead of prose."""
    for key in ("failures", "decisions", "constraints", "artifact_ids"):
        while card[key]:
            n = (len(card[key]) + 1) // 2
            card["archived"][key] += n
            card[key] = card[key][n:]
            yield card


def _trim_preview(message):
    content = message.get("content") or ""
    try:
        data, end = json.JSONDecoder().raw_decode(content)
    except ValueError:
        return message
    if not isinstance(data, dict) or not data.get("preview"):
        return message
    data["preview"] = []
    if "provenance" in data:
        data["provenance"] = []
    return dict(message, content=canonical(data) + content[end:])


class ContextManager:
    def __init__(self, tools=None, *, token_budget=65536, skills=None, token_counter=None, flags=None):
        if tools is None:
            from .tools import export_openai_tools
            tools = export_openai_tools()
        self.flags = flags or FeatureFlags()
        self.prompt_snapshot = snapshot = render_prompt_snapshot(self.flags, skills or SkillLoader(), tools)
        self.system = {"role": "system", "content": snapshot.system_prompt}
        self.tools = snapshot.tools
        self.prefix_bytes = snapshot.prefix_bytes
        self.prefix_sha256 = snapshot.prefix_sha256
        if not self.flags.enable_status_bar:
            self.user = partial(self.user, status=False)
            self.observations = partial(self.observations, status=False)
        self.token_budget = token_budget
        # Local, deterministic estimate when a backend tokenizer is unavailable.
        self.count = token_counter or (lambda raw: (len(raw) + 1) // 2)

    @staticmethod
    def user(text, state, *, status=True):
        suffix = "\n" + render_status(state) if status else ""
        return {"role": "user", "content": f"<user_request>{escape(text)}</user_request>" + suffix}

    @staticmethod
    def observations(pairs, state, *, private=False, status=True):
        messages = []
        for cid, receipt in pairs:
            if private:
                receipt = sanitize_receipt_for_egress(receipt)
            messages.append(dict(role="tool", tool_call_id=cid, content=receipt.model_dump_json()))
        if status:
            messages[-1]["content"] += "\n" + render_status(state)
        return messages

    @staticmethod
    def handoff(messages, state):
        """L4. Portable handoff keeps the decisions, not the private reasoning stream."""
        if messages and messages[0]["role"] == "system":
            messages = messages[1:]
        # Only the first real request may carry a host-owned card.
        card = {}
        if messages and real_request(messages[0]):
            card, _ = split_handoff(messages[0]["content"])
        recent = _record(messages)
        archived = dict(card.get("archived", {}))
        for key in ("constraints", "decisions", "failures"):
            items = card.get(key, []) + recent[key]
            recent[key] = _tail(items)
            archived[key] = archived.get(key, 0) + len(items) - len(recent[key])
        ids = list(dict.fromkeys([*card.get("artifact_ids", []), *recent["artifact_ids"],
                                  *(r.artifact_id for r in state.artifact_ledger)]))
        recent["artifact_ids"] = ids
        archived["artifact_ids"] = 0
        result = dict(binding=[state.project_id, state.data_version, state.parameter_version],
                      active_scope=state.active_scope.summary(), loaded_skills=state.loaded_skills,
                      archived=archived, **recent)
        # The ledger and original wire remain complete in local storage.
        if len(wire_bytes(result)) > 10_000:
            for smaller in _shrink(result):
                if len(wire_bytes(smaller)) <= 10_000:
                    break
        return result

    def compact(self, messages, state):
        """L3. Cut only at a real user boundary and measure every candidate before sending."""
        def size(view):
            return self.count(wire_bytes([self.tools, view]))

        def assemble(card, tail):
            _, request = split_handoff(tail[0]["content"])
            prefix = "<handoff>" + canonical(card) + "</handoff>\n" if card else ""
            return [self.system, dict(tail[0], content=prefix + request), *tail[1:]]

        initial = size(messages)
        if not self.flags.enable_compaction:
            if initial > self.token_budget:
                raise ContextBudgetError("关闭压缩时已超出上下文预算")
            return messages
        if initial <= self.token_budget * .75:
            return messages
        turns = [i for i, m in enumerate(messages) if real_request(m)]
        if len(turns) <= 2 and initial <= self.token_budget:
            return messages
        if not turns:
            raise ContextBudgetError("缺少可压缩的用户轮次")
        cut = turns[-2] if len(turns) >= 2 else turns[-1]
        card = self.handoff(messages[1:cut], state) if cut > 1 else split_handoff(messages[cut]["content"])[0]
        view = assemble(card, messages[cut:]) if card else list(messages)
        if size(view) <= self.token_budget:
            return view
        if cut < turns[-1]:
            start = len(view) - (len(messages) - turns[-1])
            for i, msg in enumerate(view[:start]):
                if msg["role"] == "tool":
                    view[i] = _trim_preview(msg)
                elif "reasoning_content" in msg:
                    view[i] = {k: v for k, v in msg.items() if k != "reasoning_content"}
            if size(view) <= self.token_budget:
                return view
            card = self.handoff(messages[1:turns[-1]], state)
            view = assemble(card, messages[turns[-1]:])
            if size(view) <= self.token_budget:
                return view
        for i, msg in enumerate(view):
            if msg["role"] == "tool":
                view[i] = _trim_preview(msg)
                if size(view) <= self.token_budget:
                    return view
        if card:
            active = view[1:]
            for smaller in _shrink(card):
                view = assemble(smaller, active)
                if size(view) <= self.token_budget:
                    return view
            view = assemble(None, active)
            if size(view) <= self.token_budget:
                return view
        raise ContextBudgetError("固定前缀与当前轮次超过上下文预算")
