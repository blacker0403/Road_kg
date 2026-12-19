"""Launch the isolated offline workbench or issue one local CLI query. Never replaces 8782."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
from tempfile import mkdtemp

if __name__ == "__main__":
    os.environ.setdefault("VECLIB_MAXIMUM_THREADS","1")

import uvicorn

from pavement_knowledge.agent_v5.orchestration_v5_4 import AgentV5_4, create_v5_4_app
from pavement_knowledge.agent_v5.orchestration_v5_4.preflight import isolated, preflight


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host",choices=("127.0.0.1","::1","localhost"),default="127.0.0.1")
    parser.add_argument("--port",type=int,default=8784)
    parser.add_argument("--mode",choices=["offline"],default="offline")
    parser.add_argument("--db-dir",type=Path,help="独立状态目录，默认在系统临时目录新建")
    parser.add_argument("--projects-root",type=Path)
    parser.add_argument("--check",action="store_true",help="只执行预检")
    parser.add_argument("--message",help="执行单条离线查询并退出")
    parser.add_argument("--session-id")
    parser.add_argument("--project-id")
    parser.add_argument("--expected-version")
    args = parser.parse_args(argv)
    if args.port in (8000,8771,8780,8781,8782) or not 0 < args.port < 65536:
        parser.error("请选择未被现有服务保留的端口")
    if args.check:
        print(json.dumps(preflight(),ensure_ascii=False))
        return
    root = isolated(args.db_dir or mkdtemp(prefix="roadkg-v54-workbench-"))
    opts = dict(db_dir=root,projects_root=args.projects_root,mode=args.mode)
    if args.message:
        with closing(AgentV5_4(**opts)) as agent:
            result = agent.chat(args.message,session_id=args.session_id,project_id=args.project_id,
                                expected_version=args.expected_version)
            print(result.model_dump_json(indent=2))
        return
    print(f"V5.4 独立状态目录 {root}",flush=True)
    uvicorn.run(create_v5_4_app(**opts),host=args.host,port=args.port)


if __name__ == "__main__":
    main()

