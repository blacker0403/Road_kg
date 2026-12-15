"""One guarded request per frozen slot. Replay never loads credentials or reserves calls."""

import asyncio
import re
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256

import httpx
from pydantic import ValidationError

from pavement_knowledge.agent_client.model import (
    MODEL,
    PROVIDER,
    Pause,
    decode_response,
    post_payload,
    request_payload,
    response_usage,
)
from pavement_knowledge.agent_client.task_state import encode
from pavement_knowledge.config import load_llm_settings

from .common import ROOT

PRICE_URL = "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/"
RATES = {"off_peak": [0.02, 1, 4], "peak": [0.04, 2, 8]}
FIELDS = ("prompt_cache_hit_tokens", "prompt_cache_miss_tokens", "completion_tokens")
CARD_KEYS = {
    "task",
    "scope",
    "cutoff",
    "year",
    "selection",
    "list",
    "recent",
    "limit_set",
    "budget_set",
    "memory",
    "observations",
    "instruction",
    "protocol",
    "original_task",
    "tools",
    "methods",
    "work",
    "unresolved",
    "report_style",
    "user_choice",
    "correction",
}
FORBIDDEN = re.compile(
    r"(?:[KＫk]\s*\d+\s*[+＋]\s*\d+|(?<![a-zA-Z])[GS]\d{1,5}(?!\d)|[¥￥]|[\d,.，]+\s*(?:万元|元|块钱)|"
    r"[\w.+-]+@[\w.-]+\.\w+|1[3-9]\d{9}|/Users/|https?://|(?:[A-Fa-f0-9]){24,}|"
    r"\"(?:route_id|segment_id|plan_id|owner|locator|sources|rows|project_id|unit_id|cost_yuan|"
    r"row_key|reference_text|artifact_id|label|expected|gold|verdict|case_id|arm)\"\s*:)"
)


def cost(usage, level):
    if not all(type(usage.get(k)) is int and usage[k] >= 0 for k in FIELDS):
        return None
    if usage.get("prompt_tokens") != sum(usage[k] for k in FIELDS[:2]):
        return None
    return round(sum(price * usage[k] for k, price in zip(FIELDS, RATES[level])) / 1e6, 10)


def validate_card(card, forbidden=()):
    """Reject identifiers, engineering rows and amounts even after local projection."""
    body = encode(card)
    if (
        set(card) - CARD_KEYS
        or not card.get("task")
        or len(body.encode()) > 32768
        or FORBIDDEN.search(body)
        or any(v and v in body for v in forbidden)
    ):
        raise ValueError("外发卡片未通过脱敏复核，未调用模型。")


def wire_hash(payload):
    return sha256(httpx.Request("POST", PROVIDER, json=payload).content).hexdigest()


def payload_for(card, challenge=False):
    payload = request_payload(card)
    if challenge:
        prompt = payload["messages"][0]["content"]
        payload["messages"][0]["content"] = prompt.replace("诊断和反证分开查，", "").replace(
            "核对可能反证", "核对待办"
        )
    return payload


class Ledger:
    def __init__(self, path, *, mode, capacity, ws, ceiling=20):
        self.path, self.mode, self.capacity, self.ceiling = path, mode, capacity, ceiling
        self.failures = 0
        self.stopped = None
        self.forbidden = {
            v for r in ws.routes.values() for v in (r["owner"], r["name"].split()[0], r["route_id"])
        }
        if mode == "replay":
            if not path.is_file():
                raise FileNotFoundError("缺少评价账本，禁止联网补齐。")
            return
        if mode != "live" or capacity <= 0:
            raise ValueError("必须显式指定已冻结的真实实验和容量。")
        cfg = load_llm_settings(ROOT)
        if (
            (cfg["base_url"] or "").rstrip("/") not in (PROVIDER, PROVIDER + "/v1")
            or not cfg["api_key"]
            or cfg["model"] != MODEL
        ):
            raise RuntimeError("需使用指定的 DeepSeek Flash 端点。")
        self.key = cfg["api_key"]
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(self.open()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS calls(
                slot TEXT PRIMARY KEY, started TEXT NOT NULL, sha TEXT NOT NULL, card TEXT NOT NULL,
                status TEXT NOT NULL, model TEXT, usage TEXT, content TEXT, elapsed_ms INTEGER, high REAL)""")
        path.chmod(0o600)

    def open(self):
        mode = "ro" if self.mode == "replay" else "rwc"
        db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=" + mode, uri=True)
        db.row_factory = sqlite3.Row
        return db

    def rows(self):
        with closing(self.open()) as db:
            return [dict(row) for row in db.execute("SELECT * FROM calls ORDER BY rowid")]

    def stop(self, reason):
        self.stopped = reason
        raise Pause(reason)

    def reserve(self, slot, sha, card):
        with closing(self.open()) as db, db:
            if self.mode == "live":
                db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM calls WHERE slot=?", (slot,)).fetchone()
            if row:
                if row["sha"] != sha:
                    self.stop("同一槽位报文已变化，拒绝复用或重新发送。")
                return dict(row)
            if self.mode == "replay":
                self.stop("无原始调用记录，禁止联网补齐。")
            n, high = db.execute("SELECT count(*),coalesce(sum(coalesce(high,0.09)),0) FROM calls").fetchone()
            if n >= self.capacity or high + 0.09 > self.ceiling or self.failures >= 5 or self.stopped:
                self.stop("已达到冻结规模、费用止损或连续异常暂停线。")
            db.execute(
                "INSERT INTO calls(slot,started,sha,card,status) VALUES(?,?,?,?,'pending')",
                (slot, datetime.now(UTC).isoformat(), sha, encode(card)),
            )
        return None

    async def call(self, slot, card, *, challenge=False):
        try:
            validate_card(card, self.forbidden)
        except ValueError:
            self.stop("外发卡片未通过脱敏复核。")
        payload = payload_for(card, challenge)
        sha = wire_hash(payload)
        previous = self.reserve(slot, sha, card)
        if previous:
            if previous["status"] == "ValidationError" and card.get("protocol") == "maintenance-v3":
                raise ValueError("invalid_proposal")
            if previous["status"] != "ok":
                raise Pause("该槽位无可用提案，保留原异常，未重试。")
            return decode_response({"choices": [{"message": {"content": previous["content"]}}]}, card)
        start = time.monotonic()
        status, actual, usage, content = "cancelled", None, {}, None
        try:
            data = await post_payload(payload, self.key)
            actual, usage = response_usage(data)
            content = data["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                content = None
                raise TypeError
            proposal = decode_response(data, card)
            status = "ok"
            self.failures = 0
            return proposal
        except asyncio.CancelledError:
            raise
        except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
            status = type(exc).__name__
            if isinstance(exc, httpx.HTTPStatusError):
                status += "_" + str(exc.response.status_code)
                if exc.response.status_code in (401, 402, 403, 429):
                    self.stopped = "服务拒绝请求，请先检查计费或限流状态。"
            if isinstance(exc, ValidationError) and card.get("protocol") == "maintenance-v3":
                raise ValueError("invalid_proposal") from None
            self.failures += 1
            raise Pause("该槽位无可用提案，保留原异常，未重试。") from None
        finally:
            with closing(self.open()) as db, db:
                db.execute(
                    "UPDATE calls SET status=?,model=?,usage=?,content=?,elapsed_ms=?,high=? WHERE slot=?",
                    (
                        status,
                        actual,
                        encode(usage),
                        content,
                        round(1000 * (time.monotonic() - start)),
                        cost(usage, "peak"),
                        slot,
                    ),
                )
