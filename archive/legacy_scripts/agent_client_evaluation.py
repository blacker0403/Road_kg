"""Reproducible client study. Only 'live --confirm-live' can submit model requests."""

import argparse
import os
import sys


def main():
    for key in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2"):
        os.environ[key] = "false"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("freeze", "offline", "live", "replay", "report", "audit"))
    parser.add_argument("--confirm-live", action="store_true", help="仅用于冻结的 C6 正式实验")
    args = parser.parse_args()
    if args.confirm_live != (args.command == "live"):
        parser.error("仅真实运行时须明确指定 --confirm-live。")
    if args.command != "live":

        def deny_network(event, args):
            if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
                raise RuntimeError("离线核验禁止网络访问。")

        sys.addaudithook(deny_network)
    from pavement_knowledge.agent_client.workspace import Workspace
    from pavement_knowledge.agent_client_evaluation.common import ROOT
    from pavement_knowledge.agent_client_evaluation.study import freeze, study

    ws = Workspace(ROOT)
    if args.command == "freeze":
        freeze(ws)
    elif args.command == "report":
        from pavement_knowledge.agent_client_evaluation.report import publish

        publish(ws)
    elif args.command == "audit":
        from pavement_knowledge.agent_client_evaluation.audit import audit

        audit(ws)
    else:
        study(ws, args.command)


if __name__ == "__main__":
    main()
