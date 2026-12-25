from __future__ import annotations

from pathlib import Path

import pytest

from freefall_qa.ledger import (
    append_finding,
    append_ledger_record,
    apply_vlm_verdicts,
    load_passed_hashes,
    load_seen_hashes,
    read_findings_summary,
    scene_text_hash,
    update_ledger_sheet_paths,
    write_coverage_summary,
)


def test_findings_append_and_summary(tmp_path: Path):
    fpath = tmp_path / "qa_findings.jsonl"
    r1 = append_finding(fpath, scene="title", category="ok", severity="info", text_seen="타이틀")
    r2 = append_finding(fpath, scene="shop", category="unknown_cat", severity="weird", text_seen="??")
    assert r1["seq"] == 1
    assert r2["record"]["category"] == "other"
    assert r2["record"]["severity"] == "info"

    count, tail = read_findings_summary(fpath, tail=1)
    assert count == 2
    assert tail[0]["scene"] == "shop"


def test_ledger_lifecycle_and_badge_normalized_verdicts(tmp_path: Path):
    ledger_dir = tmp_path / "ledger"
    h1 = scene_text_hash(["안녕", "세계"])
    h2 = scene_text_hash(["두 번째 대사"])
    assert h1 and h1 != h2
    assert scene_text_hash(["  ", ""]) == ""

    append_ledger_record(
        ledger_dir,
        {"run_id": "runA", "label": "l1", "scene_idx": 1, "scene_hash": h1, "vlm_verdict": "PENDING"},
    )
    append_ledger_record(
        ledger_dir,
        {"run_id": "runA", "label": "l1", "scene_idx": 2, "scene_hash": h2, "vlm_verdict": "PENDING"},
    )

    assert load_seen_hashes(ledger_dir) == {h1, h2}
    assert load_passed_hashes(ledger_dir) == set()

    update_ledger_sheet_paths(ledger_dir, "runA", {1: "sheet_01.png", 2: "sheet_01.png"})

    with pytest.raises(ValueError, match="ERR_FFQA_INVALID_VERDICT"):
        apply_vlm_verdicts(ledger_dir, "runA", "vlm-test", "PASSS")
    with pytest.raises(ValueError, match="ERR_FFQA_VERDICT_TARGET_MISMATCH"):
        apply_vlm_verdicts(ledger_dir, "missingRun", "vlm-test", "PASS")
    with pytest.raises(ValueError, match="ERR_FFQA_VERDICT_TARGET_MISMATCH"):
        apply_vlm_verdicts(ledger_dir, "runA", "vlm-test", "PASS", suspects_by_idx={"09": "nope"})

    res = apply_vlm_verdicts(
        ledger_dir,
        "runA",
        model="vlm-test",
        verdict="PASS",
        suspects_by_idx={"[#02]": "clipped right edge"},
    )
    assert res["updated"] == 2
    assert load_passed_hashes(ledger_dir) == {h1}

    cov = write_coverage_summary(ledger_dir)
    assert cov["total_records"] == 2
    assert cov["unique_scene_hashes"] == 2
    assert cov["verdict_counts"] == {"PASS": 1, "ISSUE": 1}

    with pytest.raises(FileNotFoundError, match="ERR_FFQA_LEDGER_MISSING"):
        apply_vlm_verdicts(tmp_path / "empty_ledger", "r", "m", "PASS")
