import csv
import json

import pytest

from scripts.agent_v5.sample_v5_5_benchmark import draw, main


def roster(n=400):
    return [{"slot": str(i), "input_sha": f"{i:064x}", "level": "L1", "seq": -1}
            for i in range(n)]


def slots(rows):
    return {r["slot"] for r in rows}


def test_three_draws_after_legacy_batch():
    pool = roster()
    history = [pool[:100]]
    for seed in ("first", "second"):
        rows, audit = draw(pool, history, seed=seed)
        assert audit["mode"] == "unseen"
        assert audit["candidate_count"] == 400 - 100 * len(history)
        assert audit["latest_overlap"] == audit["history_overlap"] == 0
        assert len(slots(rows)) == 100
        assert [r["seq"] for r in rows] == list(range(1, 101))
        assert not slots(rows) & set().union(*map(slots, history))
        history.append(rows)
    rows, audit = draw(pool, history, seed="third")
    assert audit["mode"] == "reopen_excluding_latest"
    assert audit["seen_count"] == audit["candidate_count"] == 300
    assert audit["unseen_count"] == 100
    assert not slots(rows) & slots(history[-1])
    prior = set().union(*map(slots, history))
    assert 0 < audit["history_overlap"] == len(slots(rows) & prior) < 100
    assert slots(draw(pool, history, seed="alternate")[0]) != slots(rows)
    assert all(r["seq"] == -1 for r in pool)


def test_replay_and_order_independence():
    pool = roster()
    rows, audit = draw(pool, [pool[:100]])
    assert len(audit["seed"]) == 64
    assert (rows, audit) == draw(pool[::-1], [pool[:100][::-1]], seed=audit["seed"])
    assert draw(pool, [pool[:100]])[1]["seed"] != audit["seed"]
    assert draw(pool, [pool[1:101]], seed=audit["seed"])[1]["config_sha256"] != audit["config_sha256"]


def test_either_identity_excludes_and_prior_batches_may_overlap():
    pool = roster()
    batch = [{"slot": "1", "input_sha": pool[2]["input_sha"]}]
    _, audit = draw(pool, [batch, batch])
    assert audit["seen_count"] == 2
    assert audit["candidate_count"] == 398


@pytest.mark.parametrize("patch", [
    {"slot": "1"}, {"input_sha": f"{1:064x}"}, {"slot": " "}, {"input_sha": ""},
    {"input_sha": None}, {"score": 1}, {"answer": "x"}, {"grade": "A"},
])
def test_reject_invalid_or_non_design_metadata(patch):
    pool = roster()
    pool[0].update(patch)
    with pytest.raises(ValueError):
        draw(pool, [])
    with pytest.raises(ValueError):
        draw(roster(), [pool[:10]])


def test_too_small_and_short_remainder():
    with pytest.raises(ValueError):
        draw(roster(100), [])
    with pytest.raises(ValueError, match="latest"):
        draw(roster(199), [roster(100)])
    _, audit = draw(roster(250), [roster(100), roster(200)[100:]])
    assert audit["mode"] == "reopen_excluding_latest"
    assert audit["candidate_count"] == 150


def test_cli_no_overwrite(tmp_path):
    pool, history, out = tmp_path / "pool.csv", tmp_path / "history.csv", tmp_path / "out"
    for path, rows in [(pool, roster()), (history, roster(100))]:
        with path.open("w", newline="") as f:
            writer = csv.DictWriter(f, ["slot", "input_sha"], extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
    args = ["--pool", str(pool), "--history", str(history), "--out", str(out)]
    main(args)
    before = {p.name: p.read_bytes() for p in out.iterdir()}
    assert json.loads(before["audit.json"])["candidate_count"] == 300
    assert len(list(csv.DictReader(before["sample.csv"].decode().splitlines()))) == 100
    with pytest.raises(FileExistsError):
        main(args)
    assert before == {p.name: p.read_bytes() for p in out.iterdir()}


def test_reopened_pool_must_allow_more_than_one_combination():
    with pytest.raises(ValueError, match="latest"):
        draw(roster(200), [roster(100)])
