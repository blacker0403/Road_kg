"""启动 S02 沥青样例只读工作台。未指定模式时不连接任何模型。"""

from __future__ import annotations

from argparse import ArgumentParser
import os
from pathlib import Path

import uvicorn

from pavement_knowledge.agent_s02.server import STATE, build_agent, create_app


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8786)
    parser.add_argument("--mode", choices=("offline", "qwen"), default="offline")
    parser.add_argument("--state-dir", type=Path, default=STATE, help="仓库外的 S02 专用状态目录")
    args = parser.parse_args(argv)
    if not 1024 <= args.port <= 65535 or args.port in {8000, 8771, 8780, 8781, 8782, 8783, 8784, 8785}:
        parser.error("请使用未被其他工作台保留的本机端口。")
    os.umask(0o077)
    try:
        engine = build_agent(args.state_dir, args.mode)
    except Exception:
        parser.error("请检查资料版本及仓库外的 S02 专用目录，确认没有其他进程占用。")
    with engine:
        if args.mode == "qwen" and engine.model is None:
            print("无法核对内网配置或现有试用账本，已切换到离线只读模式。", flush=True)
        mode = "内网 Qwen" if engine.model else "离线"
        print(f"S02 · {mode} · http://127.0.0.1:{args.port}/agent_s02/", flush=True)
        uvicorn.run(
            create_app(engine),
            host="127.0.0.1",
            port=args.port,
            access_log=False,
            proxy_headers=False,
            server_header=False,
            ws="none",
            log_level="warning",
        )


if __name__ == "__main__":
    main()
