"""启动本机 S03 沥青检测资料工作台，默认离线。"""

from argparse import ArgumentParser
from contextlib import closing
import os
from pathlib import Path

import uvicorn

from pavement_knowledge.agent_s03.server import STATE, build_agent, create_app


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--mode", choices=("offline", "qwen"), default="offline")
    parser.add_argument("--state-dir", type=Path, default=STATE, help="仓库外独立的 S03 状态目录")
    args = parser.parse_args(argv)
    if not 1024 <= args.port <= 65535 or args.port in {8000, 8771, *range(8780, 8787)}:
        parser.error("请使用未被其他工作台保留的本机端口。")
    previous = os.umask(0o077)
    try:
        try:
            agent = build_agent(args.state_dir, args.mode)
        except Exception:
            parser.error("无法初始化，请检查仓库外的 S03 专用目录与权限。")
        with closing(agent):
            if args.mode == "qwen" and agent.model is None:
                print("无法核对内网配置或原试用账本，已切换为离线。", flush=True)
            mode = "内网 Qwen" if agent.model else "离线"
            print(f"S03 · {mode} · http://127.0.0.1:{args.port}/agent_s03/", flush=True)
            uvicorn.run(
                create_app(agent),
                host="127.0.0.1",
                port=args.port,
                access_log=False,
                proxy_headers=False,
                server_header=False,
                ws="none",
                log_level="warning",
            )
    finally:
        os.umask(previous)


if __name__ == "__main__":
    main()
