"""Scan named public files only. Input digests are distinct from text digests."""
from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path
import unicodedata

from .registry import CONFIG, ROAD, ROOT
from .schemas import BenchmarkTask


def csv_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def read_json(path):
    return json.loads(path.read_bytes())


def normalized_prompt_sha256(text):
    normalized = "".join(unicodedata.normalize("NFKC", text).casefold().split())
    return sha256(normalized.encode()).hexdigest()


def prompt_hashes(turns):
    return {normalized_prompt_sha256(s) for s in [*turns, "\n".join(turns)] if s.strip()}


def native_tasks(root=ROOT):
    return [item for path in sorted((root / "configs/agent_v6/eval").glob("*.json"))
            for item in read_json(path)]


def mechanism_tasks(root=ROOT):
    return read_json(root / "configs/agent_v6_4/eval/unified_4layer_tasks.json")["tasks"]


def history_dirs(road=ROAD):
    return {f"V6{i}": road / f"qwen4_v6{i}_random_20261224_v1/R01" for i in (3, 4, 5)}


def scan_exposure(root=ROOT):
    root = Path(root)
    road = root / ROAD.relative_to(ROOT)
    old = road / "qwen4_random_20261220_v1"
    folders = {f"R{i:02}": old / f"R{i:02}" for i in range(1, 22)}
    missing, counts, bank = [], {}, {}
    for name, folder in (folders | history_dirs(road)).items():
        current = {}
        for row in csv_rows(folder / "抽样清单.csv"):
            slot = row["slot"]
            item = bank.setdefault(slot, dict(task_id=slot, slot=slot, input_sha=row["input_sha"],
                track=row["track"], business_code=row["business"], level=row["level"],
                interaction=row["interaction"], cluster=row["cluster"], valid_count=0,
                v6_valid_count=0, visible_prompt_sha256=[]))
            if item["input_sha"] != row["input_sha"] or slot in current:
                raise ValueError(f"inconsistent historical identity {name}/{slot}")
            current[slot] = item
        path = folder / "逐题运行.csv"
        if not path.is_file():
            missing.append(str(path.relative_to(root)))
            continue
        rows = csv_rows(path)
        valid = 0
        for row in rows:
            item = current[row["slot"]]
            if int(row["valid" if name in folders else "valid_product_calls"]) > 0:
                item["valid_count" if name in folders else "v6_valid_count"] += 1
                valid += 1
            if name not in folders:
                visible = read_json(folder / "可见交付导出" / f"{int(row['seq']):03}.json")
                if visible["slot"] != item["slot"]:
                    raise ValueError("mismatched visible prompt")
                hashes = prompt_hashes([visible["question"]]) | prompt_hashes(visible["requests"])
                item["visible_prompt_sha256"] = sorted(set(item["visible_prompt_sha256"]) | hashes)
        counts[name] = {"n": len(rows), "valid_gt_zero": valid}
    formal = road / "formal_qwen4_20261218_v1"
    state = read_json(formal / "运行状态.json")
    # Formal public statistics contain aggregate attempts, not per-slot validity.
    formal_counts = {key: state[key] for key in ("count", "total", "left")}
    formal_counts["first_round_rows"] = len(csv_rows(formal / "统计表/02_首轮主表.csv"))
    native = native_tasks(root)
    v6 = {d["task_id"]: sorted(prompt_hashes([t["text"] for t in d["turns"]])) for d in native}
    v64 = {d["task_id"]: sorted(prompt_hashes([d["prompt"]])) for d in mechanism_tasks(root)}
    turns = [t for d in native for t in d["turns"]]
    prompts = set().union(*v6.values(), *v64.values(), *(v["visible_prompt_sha256"] for v in bank.values()))
    pilot = read_json(root / "configs/agent_benchmark/live_qwen_pilot_v1_prompts.json")
    live = {uid: sorted(prompt_hashes(dialogue)) for uid, dialogue in pilot["prompts"].items()}
    dialogues = {uid: normalized_prompt_sha256("\n".join(turns)) for uid, turns in pilot["prompts"].items()}
    exposed = [v for _, v in sorted(bank.items()) if v["valid_count"] or v["v6_valid_count"]]
    summary = dict(road_inputs=len(exposed), unique_input_sha=len({v["input_sha"] for v in exposed}),
                   old_valid_gt_zero=sum(v["valid_count"] for v in exposed),
                   old_exposed=sum(v["valid_count"] > 0 for v in exposed),
                   v6_valid_gt_zero=sum(v["v6_valid_count"] for v in exposed),
                   road_visible_prompts=sum(bool(v["visible_prompt_sha256"]) for v in exposed),
                   unverified_no_visible_prompt_count=sum(not v["visible_prompt_sha256"] for v in exposed),
                   v6_task_ids=len(v6), v6_4_task_ids=len(v64), normalized_prompt_hashes=len(prompts),
                   v6_turns=len(turns), required_tools_present=sum("required_tools" in t["expect"] for t in turns),
                   required_tools_nonempty=sum(bool(t["expect"].get("required_tools")) for t in turns))
    summary.update(live_v1_task_ids=len(live), live_v1_prompt_hashes=len(set().union(*live.values())))
    return dict(live_qwen_pilot_v1=dict(source_sha256=pilot["source_sha256"], tasks=live, dialogue_sha256=dialogues,
                exposure_status=pilot["exposure_status"], suite_version=pilot["suite_version"]),
                bank_status="dev_regression_only", summary=summary, missing_files=missing,
                hash_scope={"input_sha": "visible.json file bytes", "visible_prompt_sha256": "NFKC casefold no whitespace"},
                batches=counts, formal_aggregate=formal_counts, road_inputs=exposed,
                v6_tasks=v6, v6_4_tasks=v64, normalized_prompt_sha256=sorted(prompts))


def load_exposure():
    return read_json(CONFIG / "exposure_registry.json")


def verify_unexposed(tasks, registry, *, include_live_v1=True):
    """Reject identity and text reuse both across and within banks, including follow-ups."""
    old = registry["road_inputs"]
    ids = set(registry["v6_tasks"]) | set(registry["v6_4_tasks"]) | {r["task_id"] for r in old}
    slots = {r["slot"] for r in old}
    inputs = {r["input_sha"] for r in old}
    prompts = set(registry["normalized_prompt_sha256"])
    if include_live_v1:
        live = registry["live_qwen_pilot_v1"]["tasks"]
        ids.update(live)
        slots.update(live)
        prompts.update(set().union(*live.values()))
    overlaps = Counter(dict.fromkeys(("task_id", "slot", "input_sha", "normalized_prompt_sha256"), 0))
    for row in tasks:
        task = row.model_dump() if isinstance(row, BenchmarkTask) else row
        turns = [t if isinstance(t, str) else t["text"] for t in task["turns"]]
        if not turns:
            raise ValueError("no visible prompt")
        hashes = prompt_hashes(turns)
        # Only a supplied file digest is comparable to the historical visible.json digest.
        digest = task.get("input_sha")
        if task.get("visible_prompt_sha256"):
            hashes.add(task["visible_prompt_sha256"])
        uid, slot = task["task_id"], task.get("slot") or task["task_id"]
        overlaps["task_id"] += uid in ids
        overlaps["slot"] += slot in slots
        overlaps["input_sha"] += digest is not None and digest in inputs
        overlaps["normalized_prompt_sha256"] += bool(hashes & prompts)
        ids.add(uid)
        slots.add(slot)
        if digest is not None:
            inputs.add(digest)
        prompts.update(hashes)
    if any(overlaps.values()):
        raise ValueError(f"exposure overlap: {dict(overlaps)}")
    return dict(overlaps)


def verify_pilot_exposure(tasks, registry):
    """V2 reuses v1 IDs. Preserve the original independent check against earlier banks."""
    historical = verify_unexposed(tasks, registry, include_live_v1=False)
    live = registry["live_qwen_pilot_v1"]
    old = live["tasks"]
    prompts = set().union(*old.values())
    if live["exposure_status"] != "live_v1_pilot_exposed" or live["suite_version"] != "v1":
        raise ValueError("invalid live v1 exposure source")
    for task in tasks:
        if (task.suite_version != "v2" or task.exposure_status != "v1_regression"
                or task.task_id not in old or task.slot != task.task_id):
            raise ValueError("unregistered v1 regression task")
    return dict(suite_version="v2", exposure_status="v1_regression", historical_overlaps=historical,
                overlaps=dict(task_id=len(tasks), slot=len(tasks), input_sha=0,
                    normalized_prompt_sha256=sum(bool(prompt_hashes(t.turns) & prompts) for t in tasks)),
                reused_dialogues=sum(t.visible_prompt_sha256 == live["dialogue_sha256"][t.task_id] for t in tasks))
