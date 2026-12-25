"""Production files stay blank. Every filled form and every scored key here is synthetic."""
import csv
import json
import os
from pathlib import Path
import subprocess
import sys

from openpyxl import load_workbook
import pytest

from pavement_knowledge.knowledge_v4_2 import blind_review_v4_2 as blind
from pavement_knowledge.knowledge_v4_2.holistic_view import load_holistic_view


def _blank(path):
    with (path / blind.MIRROR).open(encoding="utf-8-sig", newline="") as stream:
        header, *csv_rows = csv.reader(stream)
    assert tuple(header) == blind.HEADER
    rows, scores = blind._read(path / blind.MASTER, blank=True)
    assert len(rows) == len(scores) == 72
    assert all(v == (None,) * 3 for v in scores.values())
    assert csv_rows == [[*row, "", "", ""] for row in rows]
    assert all("v4.1" not in col and "v4.2" not in col for row in rows for col in row)
    assert all(rows[i][2] == rows[i+1][2] and rows[i][3] != rows[i+1][3] for i in range(0, 72, 2))


def test_real_blank_pack_and_legacy_isolation(tmp_path, monkeypatch):
    # Trap reads and writes without opening any file in the frozen kit.
    orig = Path.open

    def checked(path, *args, **kwargs):
        assert not path.absolute().is_relative_to(blind.LEGACY)
        assert not path.absolute().is_relative_to(blind.PACK.parent)
        if path.name == blind.KEY:
            assert path.is_relative_to(tmp_path) and args == ("rb",)
        return orig(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", checked)
    with pytest.raises(ValueError, match="Legacy"):
        blind.generate_blind_pack([], blind.LEGACY)
    with pytest.raises(ValueError, match="Legacy"):
        blind.score_blind_review(blind.LEGACY / "master.xlsx", tmp_path / "return.xlsx", confirmed=True)
    units = load_holistic_view()
    pack = tmp_path / "pack"
    system_random = blind.secrets.SystemRandom
    draws = []

    class Orientation:
        def sample(self, population, count):
            draws.append(count)
            return [0, 1]

    monkeypatch.setattr(blind.secrets, "SystemRandom", Orientation)
    result = blind.generate_blind_pack(units, pack)
    assert draws == [2]*36
    assert result == json.loads((pack / blind.REGISTRATION).read_text())
    assert result["sample_seed"] == 42
    assert result["sealed_key_sha256"] == blind.file_sha256(pack / blind.KEY)
    assert "mapping" not in str(result) and "segment_id" not in str(result)
    monkeypatch.setattr(blind.secrets, "SystemRandom", system_random)
    assert result["strata"] == dict(bridge_tunnel=12, alligator=12, pssi_voi=12)
    assert result["subgroups"] == dict(bridge_dominant=4, bridge_partial=4, tunnel=4,
                                       alligator=12, history=6, no_history=6)
    assert result["seed"] == 42 and result["status"] == blind.SEALED
    assert len(result["sealed_key_sha256"]) == 64
    assert result["score_cells"] == result["blank_score_cells"] == 216
    assert (pack / blind.KEY).stat().st_mode & 0o777 == 0o600
    _blank(pack)
    # A different anonymous order leaves all sampled units and their two outputs unchanged.
    class Reverse:
        def sample(self, population, count):
            return [1, 0]
    other = tmp_path / "other"
    second = blind.generate_blind_pack(units, other, sample_seed=42, permutation_rng=Reverse())
    left, _ = blind._read(pack / blind.MASTER, blank=True)
    right, _ = blind._read(other / blind.MASTER, blank=True)
    assert all(r[:3] == s[:3] and r[3] == right[i ^ 1][3] for i, (r, s) in enumerate(zip(left, right)))
    assert second["sealed_key_sha256"] != result["sealed_key_sha256"]
    mtimes = {p.name: p.stat().st_mtime_ns for p in pack.iterdir()}
    monkeypatch.setattr(blind.secrets, "SystemRandom", lambda: pytest.fail("redrew a sealed key"))
    assert result == blind.generate_blind_pack([], pack)
    assert mtimes == {p.name: p.stat().st_mtime_ns for p in pack.iterdir()}
    with pytest.raises(ValueError, match="Sample seed"):
        blind.generate_blind_pack([], pack, sample_seed=13)
    with pytest.raises(ValueError, match="injection"):
        blind.generate_blind_pack([], blind.PACK, permutation_rng=Reverse())


@pytest.fixture
def synthetic(tmp_path):
    pack = tmp_path / "mock_master"
    rows, pairs = [], {}
    for n in range(36):
        qid = f"Q{n+1:02}"
        mapping = dict(zip(blind.LABELS, blind.SYSTEMS[::1 if n % 2 else -1]))
        pairs[qid] = dict(mapping=mapping, stratum="mock", subgroup="mock")
        rows.extend((qid, label, "模拟条件", f"模拟结果 {label}", "模拟依据") for label in blind.LABELS)
    blind._publish(pack, rows, pairs, 42)
    files = [tmp_path / f"synthetic_{i}.xlsx" for i in (1, 2)]
    for off, target in enumerate(files):
        book = load_workbook(pack / blind.MASTER)
        for row in list(book.active.rows)[1:]:
            i = blind.SYSTEMS.index(pairs[row[0].value]["mapping"][row[1].value])
            for cell in row[5:]:
                cell.value = 1 + off + 3*i
        book.save(target)
    return pack, *files


def test_synthetic_agreement_and_paired_wilcoxon(synthetic):
    pack, a, b = synthetic
    report = blind.score_blind_review(a, b, pack=pack, confirmed=True)
    for item in report["dimensions"].values():
        agreement, paired = item["agreement"], item["paired"]
        assert agreement["n"] == 72
        assert agreement["kappa_linear"] == pytest.approx(.5)
        assert agreement["kappa_quadratic"] == pytest.approx(9 / 11)
        assert paired["n_pairs"] == 36 and paired["w_plus"] == 666 and paired["w_minus"] == 0
        assert paired["wilcoxon_statistic"] == 0 and paired["wilcoxon_p_value"] == 2**-35
    command = [sys.executable, "-B", "scripts/knowledge_v4_2/score_blind_review_v4_2.py", a, b, "--pack", pack]
    assert subprocess.run(command, capture_output=True).returncode == 2
    assert json.loads(subprocess.check_output([*command, "--confirmed"])) == report
    _blank(pack)


def test_guards_precede_key_access(synthetic, monkeypatch):
    pack, a, b = synthetic
    orig = Path.open

    def checked(path, *args, **kwargs):
        assert path.name != blind.KEY
        return orig(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", checked)
    link, hard = a.with_name("alias.xlsx"), a.with_name("hard.xlsx")
    link.symlink_to(a)
    os.link(a, hard)
    for first, second, confirmed in [(a, b, False), (a, a, True), (a, link, True), (a, hard, True),
                                     (pack / blind.MASTER, b, True)]:
        with pytest.raises(ValueError):
            blind.score_blind_review(first, second, pack=pack, confirmed=confirmed)
    hard.unlink()
    for col, val in [("F2", None), ("H73", None), ("G73", 0), ("H5", 6), ("G6", 2.5), ("F7", True),
                     ("G9", "3"), ("F12", "=2+2"), ("D6", "内容改动"), ("A4", "Q01")]:
        book = load_workbook(b)
        book.active[col].value = val
        invalid = b.with_name("invalid.xlsx")
        book.save(invalid)
        with pytest.raises(ValueError):
            blind.score_blind_review(a, invalid, pack=pack, confirmed=True)
    book = load_workbook(b)
    book.active.delete_cols(7, 2)
    book.save(invalid)
    with pytest.raises(ValueError, match="columns"):
        blind.score_blind_review(a, invalid, pack=pack, confirmed=True)


def test_tampered_key_rejected_on_reuse_and_scoring(synthetic):
    pack, a, b = synthetic
    key = pack / blind.KEY
    with pytest.raises(ValueError, match="Coordinator SHA-256"):
        blind.score_blind_review(a, b, pack=pack, confirmed=True, sealed_key_sha256="0"*64)
    vault = json.loads(key.read_bytes())
    vault["pairs"]["Q01"]["mapping"] = dict(zip(blind.LABELS, blind.SYSTEMS))
    key.write_text(blind.encode(vault) + "\n")
    before = key.read_bytes()
    with pytest.raises(ValueError, match="SHA-256"):
        blind.generate_blind_pack([], pack)
    assert key.read_bytes() == before
    with pytest.raises(ValueError, match="SHA-256"):
        blind.score_blind_review(a, b, pack=pack, confirmed=True)
    key.write_bytes(b"invalid JSON")
    with pytest.raises(ValueError, match="SHA-256"):
        blind.score_blind_review(a, b, pack=pack, confirmed=True)


def test_registered_master_and_external_pin(synthetic, monkeypatch):
    pack, a, b = synthetic
    monkeypatch.setattr(blind, "PACK", pack)
    monkeypatch.setattr(blind, "REVISED_PACK", pack.with_name("revised"))
    assert blind.active_pack() == pack
    doc = pack / blind.REGISTRATION
    output_pins = {f"{pack.name}/{name}": blind.file_sha256(pack / name)
                   for name in (blind.REGISTRATION, blind.KEY)}
    (pack.parent / "manifest.json").write_text(json.dumps({"outputs_sha256": output_pins}))
    # A swapped key and rewritten local receipt still conflict with the independent manifest.
    (pack / blind.KEY).write_bytes(b"changed")
    info = json.loads(doc.read_text())
    info["sealed_key_sha256"] = blind.file_sha256(pack / blind.KEY)
    doc.write_text(json.dumps(info))
    with pytest.raises(ValueError, match="release manifest"):
        blind.score_blind_review(a, b, pack=pack, confirmed=True)
    doc.unlink()
    with pytest.raises(ValueError, match="No key regenerated"):
        blind.active_pack()
    # A pre-R1 release never had a registration. Preserve it and choose a separate output.
    (pack.parent / "manifest.json").write_text(json.dumps({"outputs_sha256": {}}))
    assert blind.active_pack() == blind.REVISED_PACK
    with pytest.raises(ValueError, match="Unregistered"):
        blind.generate_blind_pack([], pack)
    with pytest.raises(ValueError, match="Master paths"):
        blind.score_blind_review(pack / blind.MASTER, b, pack=blind.REVISED_PACK, confirmed=True)


def test_legacy_alias_and_public_tamper(synthetic, monkeypatch):
    pack, a, b = synthetic
    fake_legacy = pack.with_name("fake_legacy")
    fake_legacy.mkdir()
    monkeypatch.setattr(blind, "LEGACY", fake_legacy)
    alias = fake_legacy.with_name("alias")
    alias.symlink_to(fake_legacy, target_is_directory=True)
    with pytest.raises(ValueError, match="Legacy"):
        blind.score_blind_review(a, b, pack=alias, confirmed=True)
    with pytest.raises(ValueError, match="Legacy"):
        blind.score_blind_review(alias / "any.xlsx", b, pack=pack, confirmed=True)
    (pack / blind.MIRROR).write_bytes(b"changed")
    with pytest.raises(ValueError, match="public master"):
        blind.generate_blind_pack([], pack)
