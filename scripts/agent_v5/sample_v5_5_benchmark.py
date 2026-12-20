"""Draw one development batch from design metadata. Supply completed batches oldest first."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import random
import secrets


ALGORITHM = "v55-simple-random-without-replacement-v1"
DESIGN = {"slot", "track", "business", "kind", "interaction", "cluster", "level", "old_order",
          "digest", "input_sha", "script_sha", "time_limit_s", "user_turn_limit", "seq"}


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _key(row):
    return str(row["slot"]).strip(), row["input_sha"].strip().lower()


def _validate(rows):
    if not rows:
        raise ValueError("empty roster or history batch")
    seen_slots, seen_inputs = set(), set()
    for row in rows:
        if not isinstance(row, dict) or set(row) - DESIGN:
            raise ValueError("only design metadata is allowed")
        if (type(row.get("slot")) not in (str, int)
                or not isinstance(row.get("input_sha"), str)):
            raise ValueError("missing slot or input_sha")
        slot, sha = _key(row)
        if not slot or not sha or slot in seen_slots or sha in seen_inputs:
            raise ValueError("missing or duplicate slot/input_sha")
        seen_slots.add(slot)
        seen_inputs.add(sha)
    return seen_slots, seen_inputs


def draw(pool: list[dict], history: list[list[dict]], size=100, *, seed=None):
    """History contains answered development items only. Reuse audit['seed'] to replay."""
    if type(size) is not int or size < 1:
        raise ValueError("size must be a positive integer")
    _validate(pool)
    if len(pool) <= size:
        raise ValueError("pool must exceed size for a random combination")
    slots, inputs = set(), set()
    latest = set(), set()
    for batch in history:
        latest = _validate(batch)
        slots.update(latest[0])
        inputs.update(latest[1])

    def overlaps(row, occupied_slots, occupied_inputs):
        slot, sha = _key(row)
        return slot in occupied_slots or sha in occupied_inputs

    ordered = sorted(pool, key=_key)
    unseen = [r for r in ordered if not overlaps(r, slots, inputs)]
    if len(unseen) > size:
        mode, candidates = "unseen", unseen
    else:
        mode = "reopen_excluding_latest"
        candidates = [r for r in ordered if not overlaps(r, *latest)]
    if len(candidates) <= size:
        raise ValueError("insufficient candidates for distinct sets after excluding latest batch")
    if seed is None:
        seed = secrets.token_hex(32)
    if type(seed) not in (str, int) or seed == "":
        raise ValueError("seed must be a nonempty string or integer")
    picked = random.Random(seed).sample(candidates, size)
    selected = [dict(r, seq=i) for i, r in enumerate(picked, 1)]
    config = {
        "algorithm": ALGORITHM, "size": size,
        "pool": [{k: v for k, v in r.items() if k != "seq"} for r in ordered],
        "history": [sorted(map(_key, batch)) for batch in history],
    }
    return selected, {
        "algorithm": ALGORITHM, "mode": mode, "seed": seed, "size": size,
        "pool_count": len(pool), "candidate_count": len(candidates),
        "history_batches": len(history), "seen_count": len(pool) - len(unseen),
        "unseen_count": len(unseen),
        "latest_overlap": sum(overlaps(r, *latest) for r in picked),
        "history_overlap": sum(overlaps(r, slots, inputs) for r in picked),
        "config_sha256": _digest(config),
    }


def _read(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames or []
        if len(fields) != len(set(fields)):
            raise ValueError("duplicate CSV header")
        return list(reader)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pool", type=Path, required=True)
    parser.add_argument("--history", type=Path, action="append", default=[])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--size", type=int, default=100)
    parser.add_argument("--seed", help="replay only")
    args = parser.parse_args(argv)
    selected, audit = draw(_read(args.pool), [_read(p) for p in args.history],
                           args.size, seed=args.seed)
    args.out.mkdir(parents=True, exist_ok=False)
    with (args.out / "sample.csv").open("x", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, ["seq", *[k for k in selected[0] if k != "seq"]])
        writer.writeheader()
        writer.writerows(selected)
    with (args.out / "audit.json").open("x", encoding="utf-8") as f:
        json.dump(audit, f, indent=2, ensure_ascii=False)
        f.write("\n")


if __name__ == "__main__":
    main()
