"""Start the local road-maintenance conversation workspace."""

import argparse
import os
from pathlib import Path


def main():
    for key in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2", "LANGCHAIN_TRACING"):
        os.environ[key] = "false"
    import uvicorn

    from pavement_knowledge.agent_client.server import create_app

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8771)
    parser.add_argument("--series")
    parser.add_argument("--local-only", action="store_true", help="停用远程模型，仅保留本地业务工具")
    args = parser.parse_args()
    app = create_app(Path(__file__).resolve().parents[1], args.series, local_only=args.local_only)
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
