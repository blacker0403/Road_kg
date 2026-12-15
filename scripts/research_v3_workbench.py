"""Start the isolated, offline Phase D workbench."""
import argparse
from pathlib import Path

import uvicorn

from pavement_knowledge.research_v3_ui.api import create_research_v3_app
from pavement_knowledge.research_v3_ui.repository import ResearchRepository


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--data-root", type=Path)
    args = parser.parse_args()
    repo = ResearchRepository(config_path=args.config, data_root=args.data_root)
    uvicorn.run(create_research_v3_app(repository=repo), host=args.host or repo.config["host"],
                port=args.port or repo.config["port"])


if __name__ == "__main__":
    main()
