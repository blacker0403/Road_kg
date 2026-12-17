"""Run the standalone Agent V5 workbench."""
import argparse
import os
from pathlib import Path

if __name__ == "__main__":
    # Match the study's Accelerate setting before NumPy loads. Near ties can change section joins.
    os.environ.setdefault("VECLIB_MAXIMUM_THREADS", "1")

import uvicorn

from pavement_knowledge.agent_v5 import CONFIG
from pavement_knowledge.agent_v5.server_v5 import create_agent_v5_app


def main(argv=None):
    parser = argparse.ArgumentParser(description="公路养护决策助手 V5.3")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8782)
    parser.add_argument("--db-dir", type=Path)
    parser.add_argument("--mode", choices=("offline", "live"), default="live")
    parser.add_argument("--profile", choices=CONFIG["profiles"], default=CONFIG["interactive_profile"])
    parser.add_argument("--trace", action=argparse.BooleanOptionalAction, default=None,
                        help="按本机 LangSmith 设置记录脱敏运行指标")
    args = parser.parse_args(argv)
    if args.port in {8000, 8771, 8780} or not 0 <= args.port <= 65535:
        parser.error("请使用 8782 或其他非保留端口。")
    app = create_agent_v5_app(db_dir=args.db_dir, mode=args.mode, default_profile=args.profile,
                              enable_tracing=args.trace)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
