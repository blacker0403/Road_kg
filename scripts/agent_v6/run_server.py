"""Launch the standalone Agent V6 workbench on port 8788."""
import argparse
import os
from pathlib import Path

RESERVED_PORTS = {8000, 8771, 8780, 8782, 8785, 8786, 8787}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", choices=("127.0.0.1", "localhost", "::1"), default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--mode", choices=("qwen", "offline"), default="qwen")
    parser.add_argument("--surge", action="store_true")
    parser.add_argument("--max-calls", type=int, default=0,
                        help="内网调用次数上限；0 表示本地模型不限次数（默认 0），1 至 500 为固定上限")
    parser.add_argument("--evolution-db", type=Path)
    parser.add_argument("--policy-version")
    parser.add_argument("--projects-root", type=Path)
    args = parser.parse_args(argv)
    if args.port in RESERVED_PORTS:
        parser.error(f"端口 {args.port} 已由其他工作台保留。")
    if not 1 <= args.port <= 65535:
        parser.error("端口范围必须为 1 至 65535。")
    if not 0 <= args.max_calls <= 500:
        parser.error("内网调用额度应为 0（不限次数）或 1 至 500。")
    os.environ["VECLIB_MAXIMUM_THREADS"] = "1"
    import uvicorn
    from pavement_knowledge.agent_v6.server_v6 import create_agent_v6_app
    max_calls = None if args.max_calls == 0 else args.max_calls
    app = create_agent_v6_app(args.state_dir, default_mode=args.mode, surge=args.surge,
                              max_calls=max_calls, evolution_db=args.evolution_db,
                              policy_version=args.policy_version, projects_root=args.projects_root)
    uvicorn.run(app, host=args.host, port=args.port, proxy_headers=False)


if __name__ == "__main__":
    main()
