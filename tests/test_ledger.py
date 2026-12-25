from __future__ import annotations

from pathlib import Path

import pytest

from freefall_qa.ledger import (
    _sheet_matches,
    append_finding,
    append_ledger_record,
    apply_vlm_verdicts,
    load_passed_hashes,
    load_seen_hashes,
    parse_scene_selector,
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


def test_apply_vlm_verdicts_multi_sheet_guard_and_scope_filters(tmp_path: Path):
    ledger_dir = tmp_path / "ledger"
    for idx in range(1, 5):
        append_ledger_record(
            ledger_dir,
            {
                "run_id": "runM",
                "label": "m1",
                "scene_idx": idx,
                "scene_hash": scene_text_hash([f"line-{idx}"]),
                "vlm_verdict": "PENDING",
            },
        )
    update_ledger_sheet_paths(
        ledger_dir,
        "runM",
        {
            1: "demo_crawl_runM_sheet_01.png",
            2: "demo_crawl_runM_sheet_01.png",
            3: "demo_crawl_runM_sheet_02.png",
            4: "demo_crawl_runM_sheet_02.png",
        },
    )

    assert _sheet_matches("demo_crawl_runM_sheet_02.png", "2") is True
    assert _sheet_matches("demo_crawl_runM_sheet_12.png", "2") is False
    assert parse_scene_selector("[#01], 3-4") == {1, 3, 4}
    with pytest.raises(ValueError, match="ERR_FFQA_BAD_SCENE_RANGE"):
        parse_scene_selector("4-2")
    with pytest.raises(ValueError, match="ERR_FFQA_BAD_SCENE_RANGE"):
        parse_scene_selector(" , ")

    # Multi-sheet pending run refuses unscoped verdict application.
    with pytest.raises(ValueError, match="ERR_FFQA_VERDICT_SCOPE_REQUIRED"):
        apply_vlm_verdicts(ledger_dir, "runM", "vlm-test", "PASS")

    # Suspect outside the requested sheet scope is rejected.
    with pytest.raises(ValueError, match="ERR_FFQA_VERDICT_TARGET_MISMATCH"):
        apply_vlm_verdicts(
            ledger_dir,
            "runM",
            "vlm-test",
            "PASS",
            suspects_by_idx={"03": "wrong sheet"},
            sheet="01",
        )

    res1 = apply_vlm_verdicts(
        ledger_dir,
        "runM",
        "vlm-test",
        "PASS",
        suspects_by_idx={"02": "clip"},
        sheet="01",
    )
    assert res1["updated"] == 2
    assert res1["reviewed_indices"] == [1, 2]
    assert res1["remaining_pending"] == 2
    assert res1["sheet_filter"] == "01"

    res2 = apply_vlm_verdicts(
        ledger_dir,
        "runM",
        "vlm-test",
        "PASS",
        scene_indices=parse_scene_selector("3-4"),
    )
    assert res2["updated"] == 2
    assert res2["reviewed_indices"] == [3, 4]
    assert res2["remaining_pending"] == 0

    # Explicit allow_multi_sheet_all permits updating multiple pending sheets together.
    for idx in (1, 2):
        append_ledger_record(
            ledger_dir,
            {
                "run_id": "runAll",
                "label": "a1",
                "scene_idx": idx,
                "scene_hash": scene_text_hash([f"all-{idx}"]),
                "sheet_path": f"demo_crawl_runAll_sheet_0{idx}.png",
                "vlm_verdict": "PENDING",
            },
        )
    res_all = apply_vlm_verdicts(
        ledger_dir,
        "runAll",
        "vlm-test",
        "PASS",
        allow_multi_sheet_all=True,
    )
    assert res_all["updated"] == 2
    assert res_all["remaining_pending"] == 0


def test_apply_vlm_verdicts_strict_edge_cases_and_cli_empty_filters(tmp_path: Path):
    from freefall_qa import cli as cli_mod

    ledger_dir = tmp_path / "ledger_edge"
    ledger_path = ledger_dir / "qa_ledger.jsonl"

    # Unassigned sheet_path (alone or mixed) must block unscoped verdict and leave ledger untouched.
    append_ledger_record(
        ledger_dir,
        {"run_id": "runUnassigned", "scene_idx": 1, "scene_hash": scene_text_hash(["u1"]), "vlm_verdict": "PENDING"},
    )
    snap_u = ledger_path.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="ERR_FFQA_VERDICT_SCOPE_REQUIRED"):
        apply_vlm_verdicts(ledger_dir, "runUnassigned", "vlm-test", "PASS")
    assert ledger_path.read_text(encoding="utf-8") == snap_u

    append_ledger_record(
        ledger_dir,
        {
            "run_id": "runMixed",
            "scene_idx": 1,
            "scene_hash": scene_text_hash(["m1"]),
            "sheet_path": "demo_crawl_runMixed_sheet_01.png",
            "vlm_verdict": "PENDING",
        },
    )
    append_ledger_record(
        ledger_dir,
        {"run_id": "runMixed", "scene_idx": 2, "scene_hash": scene_text_hash(["m2"]), "vlm_verdict": "PENDING"},
    )
    snap_m = ledger_path.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="ERR_FFQA_VERDICT_SCOPE_REQUIRED"):
        apply_vlm_verdicts(ledger_dir, "runMixed", "vlm-test", "PASS")
    assert ledger_path.read_text(encoding="utf-8") == snap_m

    # Reviewing sheet 01 must NOT disable unscoped guard for the remaining sheet 02.
    for idx, sh in ((1, "demo_crawl_runSeq_sheet_01.png"), (2, "demo_crawl_runSeq_sheet_02.png")):
        append_ledger_record(
            ledger_dir,
            {
                "run_id": "runSeq",
                "scene_idx": idx,
                "scene_hash": scene_text_hash([f"seq-{idx}"]),
                "sheet_path": sh,
                "vlm_verdict": "PENDING",
            },
        )
    r_seq = apply_vlm_verdicts(ledger_dir, "runSeq", "vlm-test", "PASS", sheet="sheet_01")
    assert r_seq["updated"] == 1
    assert r_seq["remaining_pending"] == 1
    snap_seq = ledger_path.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="ERR_FFQA_VERDICT_SCOPE_REQUIRED"):
        apply_vlm_verdicts(ledger_dir, "runSeq", "vlm-test", "PASS")
    assert ledger_path.read_text(encoding="utf-8") == snap_seq

    # Same basename in different directories: explicit path selects only exact path; bare number is ambiguous even with allow_multi_sheet_all.
    for idx, sh in ((1, "a/sheet_01.png"), (2, "b/sheet_01.png")):
        append_ledger_record(
            ledger_dir,
            {
                "run_id": "runDir",
                "scene_idx": idx,
                "scene_hash": scene_text_hash([f"dir-{idx}"]),
                "sheet_path": sh,
                "vlm_verdict": "PENDING",
            },
        )
    snap_dir = ledger_path.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="ERR_FFQA_VERDICT_SCOPE_AMBIGUOUS"):
        apply_vlm_verdicts(ledger_dir, "runDir", "vlm-test", "PASS", sheet="01")
    with pytest.raises(ValueError, match="ERR_FFQA_VERDICT_SCOPE_AMBIGUOUS"):
        apply_vlm_verdicts(
            ledger_dir, "runDir", "vlm-test", "PASS", sheet="01", allow_multi_sheet_all=True
        )
    assert ledger_path.read_text(encoding="utf-8") == snap_dir
    r_dir = apply_vlm_verdicts(ledger_dir, "runDir", "vlm-test", "PASS", sheet="a/sheet_01.png")
    assert r_dir["reviewed_indices"] == [1]
    assert r_dir["remaining_pending"] == 1

    # Duplicate scene_idx in scope must fail closed.
    for _ in range(2):
        append_ledger_record(
            ledger_dir,
            {
                "run_id": "runDup",
                "scene_idx": 3,
                "scene_hash": scene_text_hash(["dup-3"]),
                "sheet_path": "demo_crawl_runDup_sheet_01.png",
                "vlm_verdict": "PENDING",
            },
        )
    with pytest.raises(ValueError, match="ERR_FFQA_VERDICT_DUPLICATE_SCENE"):
        apply_vlm_verdicts(ledger_dir, "runDup", "vlm-test", "PASS", scene_indices={3})

    # Missing scene in --scenes, overlapping vs exceeding range span, and --verdict PENDING count accuracy.
    append_ledger_record(
        ledger_dir,
        {
            "run_id": "runP",
            "scene_idx": 1,
            "scene_hash": scene_text_hash(["p1"]),
            "sheet_path": "demo_crawl_runP_sheet_01.png",
            "vlm_verdict": "PENDING",
        },
    )
    with pytest.raises(ValueError, match="ERR_FFQA_VERDICT_TARGET_MISMATCH"):
        apply_vlm_verdicts(ledger_dir, "runP", "vlm-test", "PASS", scene_indices=parse_scene_selector("1,999"))
    assert len(parse_scene_selector("1-10000,1")) == 10000
    with pytest.raises(ValueError, match="ERR_FFQA_BAD_SCENE_RANGE"):
        parse_scene_selector("1-10000,10001")
    with pytest.raises(ValueError, match="ERR_FFQA_BAD_SCENE_RANGE"):
        parse_scene_selector("1-50000")
    r_pend = apply_vlm_verdicts(ledger_dir, "runP", "vlm-test", "PENDING", sheet="sheet_01")
    assert r_pend["updated"] == 1
    assert r_pend["remaining_pending"] == 1

    # CLI must reject explicit empty --scenes / whitespace --sheet instead of widening to unscoped.
    with pytest.raises(ValueError, match="ERR_FFQA_BAD_SCENE_RANGE"):
        cli_mod.main(
            ["apply-verdicts", "--ledger-dir", str(ledger_dir), "--run-id", "runP", "--model", "m", "--verdict", "PASS", "--scenes", ""]
        )
    with pytest.raises(ValueError, match="ERR_FFQA_BAD_SHEET_FILTER"):
        cli_mod.main(
            ["apply-verdicts", "--ledger-dir", str(ledger_dir), "--run-id", "runP", "--model", "m", "--verdict", "PASS", "--sheet", " "]
        )
