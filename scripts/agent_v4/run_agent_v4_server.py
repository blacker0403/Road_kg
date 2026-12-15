"""Run the isolated conversational and scientific workbench."""
import argparse

import uvicorn

from pavement_knowledge.agent_v4.server import create_agent_v4_app


def main():
    parser = argparse.ArgumentParser(description="公路养护通用决策智能体 V4（DeepSeek AI 模式）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8781)
    args = parser.parse_args()
    if args.port in {8000, 8771, 8780}:
        parser.error("该端口已保留给原服务，请使用 8781 或其他独立端口。")
    uvicorn.run(create_agent_v4_app(mode="live"), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
