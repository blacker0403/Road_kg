"""Disposable browser fixture for the recovery drill. Never use the production session directory."""

import argparse
import asyncio
import os
from pathlib import Path


def main():
    for key in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2"):
        os.environ[key] = "false"
    import uvicorn

    from pavement_knowledge.agent_client.model import DeepSeek, Pause
    from pavement_knowledge.agent_client.orchestration import parse_proposal
    from pavement_knowledge.agent_client.server import create_app
    from pavement_knowledge.agent_client.workspace import Workspace
    from pavement_knowledge.agent_client_evaluation.common import LEDGERS, ROOT
    from pavement_knowledge.agent_client_evaluation.gateway import Ledger

    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=("scripted", "local", "browser-live"))
    p.add_argument("folder", type=Path)
    args = p.parse_args()
    ws = Workspace(ROOT)
    folder = args.folder.resolve()
    if ROOT in folder.parents or not folder.is_dir():
        raise ValueError("指定独立的临时工作区。")
    prompt = "按方向统计局部维修复查单元，按数量排序。"

    class BrowserProvider:
        def __init__(self):
            self.ledger = None
            self.n = 0
            if args.mode == "browser-live":
                self.ledger = Ledger(LEDGERS / "browser.sqlite3", mode="live", capacity=3, ceiling=0.5, ws=ws)

        def status(self):
            return {"ready": True, "used": self.n, "limit": None, "model": "controlled"}

        async def choose(self, card):
            self.n += 1
            if self.ledger:
                if card.get("task") != prompt or card.get("memory") or card["scope"] != "全路网":
                    raise Pause("本轮浏览器试验只允许预先登记的一个新对话。")
                return await self.ledger.call(f"browser/R3/1/1/{self.n}", card)
            if "延迟" in card["task"]:
                await asyncio.sleep(70)
            if not card["observations"]:
                return parse_proposal({"kind": "tool", "operations": [{"tool": "annual"}]})
            return parse_proposal({"kind": "deliver", "answer": "已批准实施，已正式派工。[E1]"})

    provider = DeepSeek(folder, local_only=True) if args.mode == "local" else BrowserProvider()
    app = create_app(ROOT, workspace=ws, storage_dir=folder, model=provider)
    uvicorn.run(app, host="127.0.0.1", port=8772, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
