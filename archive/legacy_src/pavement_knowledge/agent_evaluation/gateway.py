"""The only network boundary. Reserve before sending, never retry a slot automatically."""

from contextlib import closing
from datetime import datetime, timezone
import json
import os
import sqlite3
from time import perf_counter

import httpx

from pavement_knowledge.agent.tools import digest
from pavement_knowledge.config import load_llm_settings

from . import OUT, ROOT

LIMIT = 500
LEDGER = ROOT / "databases/agent_evaluation/20261212/calls.sqlite3"
ENDPOINT = "https://api.deepseek.com/v1/chat/completions"
SETTINGS = dict(model="deepseek-v4-flash", temperature=0, thinking={"type": "disabled"},
                max_tokens=256, response_format={"type": "json_object"}, stream=False)


def disable_tracing():
    for key in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2", "LANGCHAIN_TRACING"):
        os.environ[key] = "false"


def _open():
    LEDGER.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(LEDGER, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS calls (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, slot TEXT NOT NULL UNIQUE, started TEXT NOT NULL,
        sha TEXT NOT NULL, request TEXT NOT NULL, outcome TEXT NOT NULL, result TEXT)""")
    return db


def history():
    with closing(_open()) as db:
        return [dict(seq=r["seq"], slot=r["slot"], started=r["started"], sha=r["sha"],
                     request=json.loads(r["request"]), **json.loads(r["result"] or '{"outcome":"reserved"}'))
                for r in db.execute("SELECT * FROM calls ORDER BY seq")]


def _reserve(slot, payload, live):
    with closing(_open()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT * FROM calls WHERE slot = ?", (slot,)).fetchone()
        if old:
            if old["sha"] != digest(payload) or old["request"] != json.dumps(payload, ensure_ascii=False):
                raise ValueError("different_payload_for_reserved_slot")
            return json.loads(old["result"] or '{"outcome":"reserved"}')
        if not live:
            raise ValueError("no_saved_response")
        if db.execute("SELECT count(*) FROM calls").fetchone()[0] >= LIMIT:
            raise ValueError("authorization_exhausted")
        db.execute("INSERT INTO calls(slot, started, sha, request, outcome) VALUES (?, ?, ?, ?, 'reserved')",
                   (slot, datetime.now(timezone.utc).isoformat(), digest(payload), json.dumps(payload, ensure_ascii=False)))
        return None


def _request(payload, token):
    # Only the final message and metering fields enter the ledger. No provider error text.
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(60, connect=12),
                      transport=httpx.HTTPTransport(retries=0, trust_env=False)) as client:
        res = client.post(ENDPOINT, headers={"Authorization": "Bearer " + token}, json=payload)
    if res.status_code != 200:
        return dict(outcome="http_" + str(res.status_code))
    data = res.json()
    choice = data["choices"][0]
    usage = data.get("usage") or {}
    return dict(outcome="ok", answer=choice["message"].get("content"), finish=choice["finish_reason"],
                model=data.get("model"), fingerprint=data.get("system_fingerprint"),
                usage={k: usage.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens",
                                                  "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")})


def invoke(slot, turn=None, *, live=False):
    disable_tracing()
    if turn is None:
        if not slot.startswith("probe-"):
            raise ValueError("invalid_probe")
        messages = [dict(role="user", content='合成接口测试。只返回 JSON 对象 {"ready":true}。')]
    elif type(turn) is int:
        from .transfer import messages as transfer_messages
        messages = transfer_messages(turn)
    else:
        from .packets import render
        messages = render(turn)
    payload = dict(**SETTINGS, messages=messages)
    if live:
        if turn is not None:
            from pavement_knowledge.audits.manifest_guard import sha256
            path = OUT / "wire_hashes.json"
            lock = json.loads((OUT / "protocol.json").read_text())
            if (sha256(path) != lock["inputs"][str(path.relative_to(ROOT))]
                    or SETTINGS != lock["model"] or digest(messages) not in json.loads(path.read_text())):
                raise ValueError("outbound_request_not_frozen")
        cfg = load_llm_settings(ROOT)
        if ((cfg["base_url"] or "").rstrip("/") not in ("https://api.deepseek.com", "https://api.deepseek.com/v1")
                or not cfg["api_key"] or cfg["model"] != SETTINGS["model"]):
            raise ValueError("unexpected_provider_configuration")
    prior = _reserve(slot, payload, live)
    if prior is not None:
        return prior
    start = perf_counter()
    try:
        result = _request(payload, cfg["api_key"])
    except (httpx.HTTPError, KeyError, ValueError, TypeError, IndexError) as exc:
        result = dict(outcome=type(exc).__name__)
    result["elapsed_ms"] = round((perf_counter() - start) * 1000)
    with closing(_open()) as db, db:
        db.execute("UPDATE calls SET outcome=?, result=? WHERE slot=? AND outcome='reserved'",
                   (result["outcome"], json.dumps(result, ensure_ascii=False), slot))
    return result
