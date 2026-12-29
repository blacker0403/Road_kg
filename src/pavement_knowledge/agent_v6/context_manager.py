"""Bound incoming receipts once. Compaction builds a new view, never rewriting sent bytes."""
from functools import partial
from hashlib import sha256
from html import unescape
import json

from .schemas import (ARTIFACT_REF, FieldSlice, PaginationInfo, ToolReceipt, canonical, escape_untrusted, real_request,
                      split_handoff, split_host_cards)
from .feature_flags import FeatureFlags, render_prompt_snapshot
from .guardrails import KNOWLEDGE_TIERS
from .skills import SkillLoader
from .status_bar import public_scope, render_status
from .transport import (STATUS_RECEIPT_BYTES, TOOL_CONTENT_BYTES, decision_v4_cursor, sanitize_receipt_for_egress,
                        tool_content, wire_bytes)

_PRE_PLAN_B_FORECAST_TOOL = "ecf68113a32ed6157436f706bc119d7688b0e838b038d0d303922c5946b7834a"


class ContextBudgetError(ValueError):
    """Even the frozen prefix and indispensable active messages cannot fit."""


def _normative_preview(row):
    """Keep citations and usable jumps ahead of prose. The complete L2 row remains in ArtifactStore."""
    keys = ("artifact_row_index", "standard_code", "clause_id", "clause_number", "clause_title", "review_status",
            "effective_year", "anchor_verified", "verbatim_verified", "retrieval_tier", "subgraph_role", "via_edge",
            "retrieval_channels", "table_headers", "parent_clause_id",
            "prev_clause_id", "next_clause_id", "excerpt", "table_footnotes")
    view = {k: row[k] for k in keys if row.get(k) not in (None, [], "")}
    if row.get("related_edges"):
        view["related_edges"] = [{k: e[k] for k in ("relation_type", "to_id")} for e in row["related_edges"]]
    if row.get("matched_rules"):
        view["matched_rules"] = []
        for rule in row["matched_rules"]:
            compact = {k: rule[k] for k in ("rule_id", "treatment_id", "deontic_level", "rule_modality")}
            ast = rule["conditions_ast"]
            compact["conditions_ast"] = dict(logic=ast["logic"], conditions=[
                {k: v for k, v in leaf.items() if k not in {"unit", "resolved_by", "l2_core_required"}
                 and not (k == "deontic_level" and v == rule["deontic_level"])}
                for leaf in ast["conditions"]])
            view["matched_rules"].append(compact)
    return view


def _trim_forecast_metrics(receipt, byte_limit):
    """Keep a whole row, the complete cohort and all four diagnostic groups when possible."""
    metrics = receipt.metrics
    for key in ("model_cache_sha256", "selection_rationale", "availability", "model_coverage_counts",
                "year1_coupling_gap", "normative_basis", "model", "active_feature_count", "training_years"):
        if key in metrics:
            del metrics[key]
            return
    if "cohort_summary" not in metrics:
        del metrics["jump_diagnostics"]
        return
    if "jump_diagnostics" in metrics:
        # Long survey histories can still fit if we omit secondary model and count
        # fields. Keep exact nested values for evidence verification and all warnings.
        compact = metrics.copy()
        for key in ("decay_model", "total_segments", "quality_blocked_excluded", "calibration_mode",
                    "feature_tier", "data_status", "missing_baseline_segments", "non_asphalt_excluded",
                    "data_maturity_tier"):
            if key not in compact or key == "data_status" and compact[key] != "local_pairs":
                continue
            del compact[key]
            view = receipt.model_copy(update={"metrics": compact})
            if len(view.model_dump_json().encode()) <= byte_limit:
                receipt.metrics = compact
                return
    # Do not sacrifice other fields if even the compact cohort would not fit.
    del metrics["cohort_summary"]


def bounded_receipt(receipt: ToolReceipt, *, total, offset=0, limit=15, options=None, row_char_offset=None,
                    field_offset=None):
    """L1. Move the cursor by rows actually shown, not by the requested page size."""
    if receipt.artifact_kind == "plan" and receipt.metrics.get("decision_version") == "v4_1":
        if field_offset is not None or row_char_offset is not None:
            raise ValueError("融合决策明细按单元分页。")
        page = PaginationInfo(offset=offset, limit=limit, total_rows=total, truncated=False,
                              next_args=dict(artifact_id=receipt.artifact_id, offset=offset, limit=limit,
                                             **(options or {})))
        # Leave room for the newline and even the longest status bar before
        # discarding the filter/sort options of what looks like a final page.
        return sanitize_receipt_for_egress(receipt.model_copy(update={"pagination": page}),
                                           byte_limit=STATUS_RECEIPT_BYTES)
    byte_limit = TOOL_CONTENT_BYTES
    if receipt.artifact_kind == "plan" and receipt.metrics.get("decision_version") == "v4":
        # Validate even on the last page, where no continuation is emitted.
        decision_v4_cursor(dict(artifact_id=receipt.artifact_id, offset=offset, limit=limit, **(options or {})),
                           receipt.artifact_id)
        if (receipt.tool_name == "inspect_artifact" and limit > 1
                and field_offset is None and row_char_offset is None):
            # Options repeat the section's review fields for each alternative. Keep the
            # full section review here and expose the alternatives via field_offset.
            receipt = sanitize_receipt_for_egress(receipt)
            for row in receipt.preview:
                row.pop("options", None)
            byte_limit = STATUS_RECEIPT_BYTES
    data = receipt.model_copy(deep=True)
    data.preview = data.preview[:15]
    if data.artifact_kind == "forecast" and data.metrics.get("forecast_release_version") in ("v3_4", "v3_5", "v3_6"):
        # Full charts live in the local artifact. Size the approved numeric view, not source locators.
        data = sanitize_receipt_for_egress(data)
        data.preview = [{k: v for k, v in row.items() if k in ("yearly", "reason", "artifact_row_index")}
                        for row in data.preview]
        byte_limit = STATUS_RECEIPT_BYTES
    if data.artifact_kind == "project_documents" and len(data.preview) > 1 and row_char_offset is None:
        # Repeating a whole chunk in its parent excerpt can push the next hit's
        # availability qualification off the page. Keep distinct context intact.
        for row in data.preview:
            if row.get("text") and row.get("parent_excerpt") == row["text"]:
                row.pop("parent_excerpt")
    if (data.artifact_kind == "inventory" and data.metrics.get("supplemental_tables")
            and len(data.model_dump_json()) > 2300):
        # A regional sheet's wrapped headers can exceed the whole page. Preserve the sealed
        # coverage and parameter summaries, with the full source rows in the local artifact.
        for row in data.preview:
            if "role" in row:
                for field_name in ("headers", "file", "sheet"):
                    row.pop(field_name, None)
    normative = data.artifact_kind == "normative_refs" and row_char_offset is None
    rule_offset = 0
    if normative:
        data.preview = [_normative_preview(row) for row in data.preview]
        if field_offset is not None:
            if not data.preview or field_offset >= len(data.preview[0].get("matched_rules", [])):
                raise ValueError("规则分页位置越界")
            rule_offset, field_offset = field_offset, None
            data.preview = data.preview[:1]
            data.preview[0]["matched_rules"] = data.preview[0]["matched_rules"][rule_offset:]
        if len(data.preview) > 1 and len(data.model_dump_json().encode()) > 2320:
            for row in data.preview:
                if not row.get("matched_rules") and not row.get("related_edges"):
                    for key in ("parent_clause_id", "prev_clause_id", "next_clause_id"):
                        row.pop(key, None)
            if len(data.model_dump_json().encode()) > 2320:
                # Prefer complete citations to repeated L2 prose. Sealed metrics stay intact.
                for row in data.preview:
                    row.pop("excerpt", None)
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
    if data.artifact_kind == "plan" and data.metrics.get("years") and len(data.model_dump_json()) > 2500:
        # A metric is an indivisible sealed value. Keep every annual row on generation,
        # then favour unit details on inspection. Large group tables remain in the artifact.
        keep = {"as_of_year", "non_asphalt_excluded", "quality_blocked_excluded", "monitored_count",
                "plan_level", "metric", "strategy", "decay_model", "horizon_years", "library_years",
                "budget_yuan", "effective_budget_yuan", "requested_budget_yuan", "spend_yuan",
                "scheduled_sections", "demand_count", "selected_available", "forecast_backed", "issue",
                "counts", "support", "origin", "pv_yuan", "carbon_t", "improvement", "net_benefit_yuan"}
        if data.tool_name == "generate_maintenance_plan":
            keep.update(("years", "comparison_summary"))
        data.metrics = {k: v for k, v in data.metrics.items() if k in keep}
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
            page.next_args["field_offset" if field or normative else "row_char_offset"] = fragment
        if data.artifact_kind == "inventory" and (
                "data_conflicts_summary" in data.metrics or "forecast_readiness" in data.metrics):
            return sanitize_receipt_for_egress(data, byte_limit=STATUS_RECEIPT_BYTES)
        payload = data.model_dump_json()
        if len(payload.encode("utf-8")) <= byte_limit:
            return data
        clipped = True
        if len(data.preview) > 1:
            data.preview.pop()
        elif data.artifact_kind == "forecast" and {"cohort_summary", "jump_diagnostics"} & data.metrics.keys():
            _trim_forecast_metrics(data, byte_limit)
        elif data.artifact_kind == "plan" and "years" in data.metrics and data.preview:
            row = data.preview[0]
            if "_omitted_fields" not in row:
                keep = {k: v for k, v in row.items() if k in (
                    "artifact_row_index", "priority_rank", "demand_year", "year", "status", "allocated_yuan")}
                data.preview = [keep | {"_omitted_fields": len(row) - len(keep)}]
                fragment = 0 if field else None
            elif "comparison_summary" in data.metrics:
                del data.metrics["comparison_summary"]
            else:
                # Very large amounts may cost more digits. Preserve the decision and its issues.
                optional = ("net_benefit_yuan", "improvement", "carbon_t", "pv_yuan", "support", "counts",
                            "requested_budget_yuan", "library_years", "budget_yuan")
                key = next((k for k in optional if k in data.metrics), None)
                if not key:
                    raise ValueError("规划摘要超过回执上限")
                del data.metrics[key]
        elif normative and data.preview and data.preview[0].get("matched_rules"):
            # Keep every condition and its qualifiers together. The next field offset
            # always points at a complete rule, never into a private JSON substring.
            row = data.preview[0]
            rules = row["matched_rules"]
            if len(rules) > 1:
                rules.pop()
                fragment = rule_offset + len(rules)
            else:
                for key in ("excerpt", "table_footnotes", "prev_clause_id", "next_clause_id", "parent_clause_id",
                            "table_headers", "clause_title"):
                    if key in row:
                        del row[key]
                        break
                else:
                    raise ValueError("单条规则超过回执预算，请按工法检索")
        elif data.preview and field_offset is None and row_char_offset is None and "_omitted_fields" not in data.preview[0]:
            row = data.preview[0]
            # L2 prose is available locally from the sealed artifact. A character
            # cursor into that prose cannot cross the wire or reach the next hit.
            knowledge = data.artifact_kind in KNOWLEDGE_TIERS
            fields = sanitize_receipt_for_egress(data).preview if knowledge else data.preview
            reduced = {"artifact_row_index": row["artifact_row_index"]} if "artifact_row_index" in row else {}
            for k, v in (fields[0] if fields else {}).items():
                candidate = canonical(reduced | {k: v})
                if k != field and len(candidate.encode("utf-8")) <= 900:
                    reduced[k] = v
            data.preview = [reduced | {"_omitted_fields": len(row) - len(reduced)}]
            fragment = None if knowledge else 0
        elif len(canonical(data.metrics)) > 650:
            if data.artifact_kind == "inventory":
                optional = ("versions", "sections", "lanes", "directions", "routes", "years", "state_counts")
                key = next((k for k in optional if k in data.metrics), None)
                if key:
                    del data.metrics[key]
                    continue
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
            tag = next((name for name in ("delivery_check", "review_feedback")
                        if feedback.startswith(f"<{name}>")), None)
            if following.get("role") == "user" and tag:
                reason = feedback.removeprefix(f"<{tag}>").partition(f"</{tag}>")[0]
                failures.append({"code": tag, "message": unescape(reason)})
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
    if (data.get("metrics") or {}).get("decision_version") == "v4_1":
        # Removing the preview also removes its row-relative continuation.
        data["pagination"] = None
    if "provenance" in data:
        data["provenance"] = []
    return dict(message, content=canonical(data) + content[end:])


class ContextManager:
    def __init__(self, tools=None, *, token_budget=65536, skills=None, token_counter=None, flags=None, overlay_dir=None,
                 saved_system_prompt=None, saved_tools=None):
        self.flags = flags or FeatureFlags()
        legacy_forecast_schema = False
        if tools is None:
            from .tools import export_openai_tools
            tools = export_openai_tools(self.flags)
            if (saved_tools is not None and self.flags.default_forecast_version == "v3_4"):
                # Existing v3_4 sessions froze the legacy Forecast tool schema before ForecastV34 existed.
                legacy = export_openai_tools(self.flags.model_copy(update={"default_forecast_version": "v3_1"}))
                if saved_tools == legacy:
                    tools = legacy
                    # The saved tool catalog also determines which forecast guidance
                    # belongs in the prefix. Keep the execution engine and flags bound.
                    legacy_forecast_schema = True
                elif isinstance(saved_tools, list) and len(saved_tools) == len(tools):
                    # Restore only the pinned v3.4 definition. Never adopt arbitrary
                    # saved tool descriptions, ordering or parameter schemas.
                    for i, tool in enumerate(tools):
                        if (tool["function"]["name"] == "run_performance_forecast"
                                and sha256(wire_bytes(saved_tools[i])).hexdigest() == _PRE_PLAN_B_FORECAST_TOOL
                                and saved_tools[:i] == tools[:i] and saved_tools[i+1:] == tools[i+1:]):
                            tools[i] = saved_tools[i]
                            break
        self.prompt_snapshot = snapshot = render_prompt_snapshot(
            self.flags, skills or SkillLoader(), tools, overlay_dir, saved_system_prompt=saved_system_prompt,
            legacy_forecast_schema=legacy_forecast_schema)
        self.system = {"role": "system", "content": snapshot.system_prompt}
        self.tools = snapshot.tools
        self.prefix_bytes = snapshot.prefix_bytes
        self.prefix_sha256 = snapshot.prefix_sha256
        template = self.flags.default_decision_version == "v4_1"
        self.render_status = partial(render_status, template=template)
        self.user = partial(self.user, status=self.flags.enable_status_bar, template=template)
        self.observations = partial(self.observations, status=self.flags.enable_status_bar, template=template)
        self.handoff = partial(self.handoff, template=template)
        self.token_budget = token_budget
        # Local, deterministic estimate when a backend tokenizer is unavailable.
        self.count = token_counter or (lambda raw: (len(raw) + 1) // 2)

    @staticmethod
    def user(text, state, *, status=True, memory_card="", experience_card="", event_batch=None, template=False):
        suffix = "\n" + render_status(state, template=template) if status else ""
        prefix = "".join(card + "\n" for card in (experience_card, memory_card) if state.turn == 1 and card)
        events = event_batch.render() if event_batch else ""
        body = escape_untrusted(text)
        return {"role": "user", "content": prefix + f"<user_request>{body}</user_request>"
                + ("\n" + events if events else "") + suffix}

    @staticmethod
    def observations(pairs, state, *, private=False, status=True, template=False):
        messages = []
        pairs = list(pairs)
        suffix = "\n" + render_status(state, template=template) if status else ""
        for i, (cid, receipt) in enumerate(pairs):
            tail = suffix if i == len(pairs) - 1 else ""
            limit = TOOL_CONTENT_BYTES - len(tail.encode("utf-8"))
            if private or receipt.metrics.get("decision_version") == "v4_1":
                receipt = sanitize_receipt_for_egress(receipt, byte_limit=limit)
            content = tool_content(receipt, limit)
            messages.append(dict(role="tool", tool_call_id=cid, content=content + tail))
        return messages

    @staticmethod
    def handoff(messages, state, *, template=False):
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
                      active_scope=public_scope(state.active_scope, template=template), loaded_skills=state.loaded_skills,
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
            _, hints, memory, request = split_host_cards(tail[0]["content"], include_experience=True)
            prefix = "<handoff>" + canonical(card) + "</handoff>\n" if card else ""
            if hints:
                prefix += "<experience_hints>" + canonical(hints) + "</experience_hints>\n"
            if memory:
                prefix += "<project_memory>" + canonical(memory) + "</project_memory>\n"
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
