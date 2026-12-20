"""在本机启动独立的 V5.5 研究工作台，默认离线，需指定仓库外专用目录。"""
import argparse
from pathlib import Path

import uvicorn

from pavement_knowledge.agent_v5.orchestration_v5_5.server import build_agent, create_app


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True, help="仓库外独立状态目录")
    parser.add_argument("--port", type=int, default=8785)
    parser.add_argument("--mode", choices=["offline", "qwen"], default="offline")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535 or args.port in {8000, 8771, 8780, 8781, 8782, 8784}:
        parser.error("请使用有效且未预留的本机端口。")
    try:
        agent = build_agent(args.state_dir, args.mode)
    except Exception:
        parser.error("启动核验失败，请检查仓库外目录、冻结资产和所选模式的配置。")
    print(f"V5.5 · {args.mode} · http://127.0.0.1:{args.port}/", flush=True)
    uvicorn.run(create_app(agent), host="127.0.0.1", port=args.port, access_log=False,
                proxy_headers=False, server_header=False, ws="none", log_level="warning")


if __name__ == "__main__":
    main()
