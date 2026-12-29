"""Create a new offline acceptance project. Never bind to the running 8788 workspace."""
from argparse import ArgumentParser
from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path
import os

from pavement_knowledge.agent_v6 import batch_import
from pavement_knowledge.agent_v6.unified_project import UnifiedProjectManager


def create(folder, workbook):
    folder.mkdir(mode=0o700,parents=True,exist_ok=False)
    m = UnifiedProjectManager(folder / "projects")
    raw = workbook.read_bytes()
    digest = sha256(raw).hexdigest()
    upload = batch_import.stage_batch(m,[(workbook.name,raw)])
    items = [row for row in upload["items"] if row["recommended"]]
    body = dict(batch_token=upload["batch_token"],display_name="七线达标口径隔离核查",purpose="portfolio",items=items)
    result = batch_import.commit_batch(m,body,publish_lock_ctx=nullcontext)
    if digest != sha256(workbook.read_bytes()).hexdigest():
        raise RuntimeError("Source workbook has changed")
    return dict(source_sha256=digest,sheets=len(items),years=result["years"])


if __name__=="__main__":
    os.umask(0o077)
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    parser.add_argument("--workbook",type=Path,default=Path("data/merged/广东七条高速公路检测数据合并与时空对齐.xlsx"))
    args=parser.parse_args()
    print(create(args.folder,args.workbook))

