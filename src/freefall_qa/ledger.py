"""Findings log, QA ledger, VLM verdict application, and atomic writes."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path

VALID_QA_CATEGORIES = (
    "ok",
    "broken_glyph",
    "untranslated_zh",
    "overflow_clip",
    "linewrap",
    "typo_tone",
    "ui_layout",
    "other",
)
VALID_QA_SEVERITIES = ("info", "low", "medium", "high", "critical")
VALID_VLM_VERDICTS = ("PASS", "ISSUE", "SKIP", "PENDING")

_BADGE_IDX_RE = re.compile(r"^\[?#?(\d+)\]?$")


def _normalize_scene_idx(raw: object) -> int:
    text = str(raw).strip()
    m = _BADGE_IDX_RE.match(text)
    if m is None:
        raise ValueError(f"ERR_FFQA_BAD_SUSPECT: invalid scene index {raw!r}")
    idx = int(m.group(1))
    if idx <= 0:
        raise ValueError(f"ERR_FFQA_BAD_SUSPECT: scene index must be positive, got {raw!r}")
    return idx


def atomic_write_text(path: Path, text: str, non_fatal: bool = False) -> bool:
    """Write text via a unique temp file and retry os.replace to survive Windows reader locks."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:6]}")
    last_exc: OSError | None = None
    try:
        tmp.write_text(text, encoding="utf-8")
        for attempt in range(8):
            try:
                os.replace(tmp, path)
                return True
            except PermissionError as exc:
                last_exc = exc
                time.sleep(0.04 * (attempt + 1))
            except OSError as exc:
                last_exc = exc
                if non_fatal:
                    return False
                raise
        if non_fatal:
            return False
        if last_exc is not None:
            raise last_exc
        raise OSError(f"ERR_FFQA_ATOMIC_WRITE_FAILED: {path}")
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def append_finding(
    findings_path: Path,
    *,
    scene: str,
    category: str = "ok",
    severity: str = "info",
    text_seen: str = "",
    note: str = "",
    roi_path: str = "",
    textdraw_top5: list[str] | None = None,
) -> dict:
    """Append one structured localization QA finding to a JSONL file."""
    cat = (category or "ok").strip().lower()
    if cat not in VALID_QA_CATEGORIES:
        cat = "other"
    sev = (severity or "info").strip().lower()
    if sev not in VALID_QA_SEVERITIES:
        sev = "info"

    findings_path.parent.mkdir(parents=True, exist_ok=True)
    existing_lines = 0
    if findings_path.is_file():
        try:
            existing_lines = sum(
                1
                for ln in findings_path.read_text(encoding="utf-8", errors="replace").splitlines()
                if ln.strip()
            )
        except OSError:
            existing_lines = 0

    seq = existing_lines + 1
    record = {
        "seq": seq,
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "scene": str(scene or ""),
        "category": cat,
        "severity": sev,
        "text_seen": str(text_seen or ""),
        "note": str(note or ""),
        "roi_path": str(roi_path or ""),
        "textdraw_top5": list(textdraw_top5 or []),
    }
    with findings_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        fh.flush()
    return {"ok": True, "seq": seq, "path": str(findings_path), "record": record}


def read_findings_summary(findings_path: Path, tail: int = 3) -> tuple[int, list[dict]]:
    """Return total finding count and compact summaries for the last `tail` entries."""
    if not findings_path.is_file():
        return 0, []
    try:
        lines = [
            ln
            for ln in findings_path.read_text(encoding="utf-8", errors="replace").splitlines()
            if ln.strip()
        ]
    except OSError:
        return 0, []
    recent: list[dict] = []
    for ln in lines[-max(0, int(tail)) :]:
        try:
            rec = json.loads(ln)
            recent.append(
                {
                    "seq": rec.get("seq"),
                    "scene": rec.get("scene"),
                    "category": rec.get("category"),
                    "severity": rec.get("severity"),
                }
            )
        except json.JSONDecodeError:
            continue
    return len(lines), recent


def scene_text_hash(texts: list[str]) -> str:
    """Compute a stable 16-hex-char SHA-256 digest of non-empty text lines."""
    joined = "\n".join(str(t or "").strip() for t in texts if str(t or "").strip())
    if not joined:
        return ""
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


def load_seen_hashes(ledger_dir: Path) -> set[str]:
    ledger_path = ledger_dir / "qa_ledger.jsonl"
    seen: set[str] = set()
    if not ledger_path.is_file():
        return seen
    for line in ledger_path.read_text(encoding="utf-8", errors="replace").splitlines():
        raw = line.strip()
        if not raw:
            continue
        try:
            rec = json.loads(raw)
            sh = str(rec.get("scene_hash") or "")
            if sh:
                seen.add(sh)
        except json.JSONDecodeError:
            continue
    return seen


def load_passed_hashes(ledger_dir: Path) -> set[str]:
    """Load scene_hash values that already passed VLM review in qa_ledger.jsonl."""
    ledger_path = ledger_dir / "qa_ledger.jsonl"
    passed: set[str] = set()
    if not ledger_path.is_file():
        return passed
    for line in ledger_path.read_text(encoding="utf-8", errors="replace").splitlines():
        raw = line.strip()
        if not raw:
            continue
        try:
            rec = json.loads(raw)
            if rec.get("vlm_verdict") == "PASS":
                sh = str(rec.get("scene_hash") or "")
                if sh:
                    passed.add(sh)
        except json.JSONDecodeError:
            continue
    return passed


def append_ledger_record(ledger_dir: Path, record: dict) -> Path:
    ledger_dir.mkdir(parents=True, exist_ok=True)
    ledger_path = ledger_dir / "qa_ledger.jsonl"
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        fh.flush()
    return ledger_path


def update_ledger_sheet_paths(ledger_dir: Path, run_id: str, sheet_by_idx: dict[int, str]) -> None:
    ledger_path = ledger_dir / "qa_ledger.jsonl"
    if not ledger_path.is_file() or not sheet_by_idx:
        return
    out_lines: list[str] = []
    for line in ledger_path.read_text(encoding="utf-8", errors="replace").splitlines():
        raw = line.strip()
        if not raw:
            continue
        try:
            rec = json.loads(raw)
            if rec.get("run_id") == run_id:
                idx = int(rec.get("scene_idx") or 0)
                if idx in sheet_by_idx:
                    rec["sheet_path"] = sheet_by_idx[idx]
            out_lines.append(json.dumps(rec, ensure_ascii=False))
        except json.JSONDecodeError:
            out_lines.append(raw)
    atomic_write_text(ledger_path, "\n".join(out_lines) + ("\n" if out_lines else ""))


def write_coverage_summary(ledger_dir: Path) -> dict:
    ledger_dir.mkdir(parents=True, exist_ok=True)
    ledger_path = ledger_dir / "qa_ledger.jsonl"
    records: list[dict] = []
    if ledger_path.is_file():
        for line in ledger_path.read_text(encoding="utf-8", errors="replace").splitlines():
            raw = line.strip()
            if not raw:
                continue
            try:
                records.append(json.loads(raw))
            except json.JSONDecodeError:
                continue

    unique_hashes: set[str] = set()
    verdict_counts: dict[str, int] = {}
    runs: dict[str, dict] = {}
    slots: dict[str, int] = {}
    for rec in records:
        sh = str(rec.get("scene_hash") or "")
        if sh:
            unique_hashes.add(sh)
        vd = str(rec.get("vlm_verdict") or "PENDING")
        verdict_counts[vd] = verdict_counts.get(vd, 0) + 1
        rid = str(rec.get("run_id") or "")
        if rid:
            entry = runs.setdefault(
                rid,
                {
                    "label": rec.get("label", ""),
                    "save_slot": rec.get("save_slot", ""),
                    "count": 0,
                    "verdicts": {},
                },
            )
            entry["count"] += 1
            entry["verdicts"][vd] = entry["verdicts"].get(vd, 0) + 1
        slot = str(rec.get("save_slot") or "")
        if slot:
            slots[slot] = slots.get(slot, 0) + 1

    summary = {
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "total_records": len(records),
        "unique_scene_hashes": len(unique_hashes),
        "verdict_counts": verdict_counts,
        "slots": slots,
        "runs": runs,
    }
    cov_path = ledger_dir / "qa_coverage.json"
    atomic_write_text(cov_path, json.dumps(summary, indent=2, ensure_ascii=False))
    return summary


def apply_vlm_verdicts(
    ledger_dir: Path,
    run_id: str,
    model: str,
    verdict: str,
    suspects_by_idx: dict[str, str] | None = None,
) -> dict:
    """Update PENDING VLM verdicts for one run_id strictly validating verdict, run_id, and indices."""
    ledger_path = ledger_dir / "qa_ledger.jsonl"
    if not ledger_path.is_file():
        raise FileNotFoundError(f"ERR_FFQA_LEDGER_MISSING: {ledger_path}")

    norm_verdict = str(verdict or "").strip().upper()
    if norm_verdict not in VALID_VLM_VERDICTS:
        raise ValueError(
            f"ERR_FFQA_INVALID_VERDICT: '{verdict}' must be one of {VALID_VLM_VERDICTS}"
        )

    suspects: dict[int, str] = {}
    for k, v in (suspects_by_idx or {}).items():
        suspects[_normalize_scene_idx(k)] = str(v)

    records: list[dict] = []
    for line in ledger_path.read_text(encoding="utf-8", errors="replace").splitlines():
        raw = line.strip()
        if not raw:
            continue
        records.append(json.loads(raw))

    pending_indices = {
        int(rec.get("scene_idx"))
        for rec in records
        if rec.get("run_id") == run_id and rec.get("vlm_verdict") == "PENDING" and rec.get("scene_idx") is not None
    }
    if not pending_indices:
        raise ValueError(f"ERR_FFQA_VERDICT_TARGET_MISMATCH: no PENDING rows found for run_id='{run_id}'")
    unmatched = sorted(set(suspects.keys()) - pending_indices)
    if unmatched:
        raise ValueError(
            f"ERR_FFQA_VERDICT_TARGET_MISMATCH: suspect index(es) not pending for run_id='{run_id}': {unmatched}"
        )

    updated = 0
    out_lines: list[str] = []
    for rec in records:
        if rec.get("run_id") == run_id and rec.get("vlm_verdict") == "PENDING":
            idx_num = int(rec.get("scene_idx"))
            if idx_num in suspects:
                rec["vlm_verdict"] = "ISSUE"
                rec["vlm_note"] = suspects[idx_num]
            else:
                rec["vlm_verdict"] = norm_verdict
            rec["vlm_model"] = model
            rec["vlm_updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            updated += 1
        out_lines.append(json.dumps(rec, ensure_ascii=False))

    atomic_write_text(ledger_path, "\n".join(out_lines) + ("\n" if out_lines else ""))
    coverage = write_coverage_summary(ledger_dir)
    return {"ok": True, "run_id": run_id, "updated": updated, "coverage": coverage}
