"""Command-line interface for freefall-qa."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .skill_installer import (
    default_skill_parent_dirs,
    default_skill_sources,
    default_skills_root,
    install_skill,
)


def main(argv: list[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] == "client":
        from .client import run_client_cli

        return run_client_cli(args_list[1:])
    if args_list and args_list[0] == "crawl":
        from .crawler import run_crawl_cli

        return run_crawl_cli(args_list[1:])
    if args_list and args_list[0] == "mcp":
        from .mcp_server import serve_mcp_for_profile
        from .profile import load_profile

        mp = argparse.ArgumentParser(prog="freefall-qa mcp")
        mp.add_argument("--profile", required=True)
        known, rest = mp.parse_known_args(args_list[1:])
        profile = load_profile(known.profile)
        return serve_mcp_for_profile(profile, rest)

    p = argparse.ArgumentParser(prog="freefall-qa")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_val = sub.add_parser("validate-profile", help="Validate a TOML/JSON target profile")
    p_val.add_argument("profile")

    p_build = sub.add_parser("build-agent", help="Assemble the Frida JS agent for a profile")
    p_build.add_argument("profile")
    p_build.add_argument("--out", default="")

    p_probe = sub.add_parser("probe-window", help="Probe window capture modes for a running exe")
    p_probe.add_argument("--exe", required=True)

    p_ls = sub.add_parser("ledger-summary", help="Rebuild and print qa_coverage.json")
    p_ls.add_argument("--ledger-dir", required=True)

    p_av = sub.add_parser("apply-verdicts", help="Apply VLM verdicts to a ledger run_id")
    p_av.add_argument("--ledger-dir", required=True)
    p_av.add_argument("--run-id", required=True)
    p_av.add_argument("--model", required=True)
    p_av.add_argument("--verdict", required=True)
    p_av.add_argument("--scenes", default=None, help="Scene index selector (e.g. 1-8 or 1,3,5-7)")
    p_av.add_argument("--sheet", default=None, help="Filter pending rows by contact sheet name or number")
    p_av.add_argument(
        "--all-pending",
        action="store_true",
        default=False,
        help="Explicitly allow updating all pending rows across multiple sheets",
    )
    p_av.add_argument("--suspect", action="append", default=[], help="idx=note")

    p_inst = sub.add_parser("install-skill", help="Install bundled skills to agent skill dirs")
    p_inst.add_argument("--source", default="")
    p_inst.add_argument("--target", action="append", default=[])
    p_inst.add_argument("--skill", action="append", default=[])

    p_insp = sub.add_parser(
        "inspect-target",
        help="Read-only PE/API/engine/anti-cheat reconnaissance for a Windows target directory",
    )
    p_insp.add_argument("--game-dir", required=True)
    p_insp.add_argument("--exe", default="")

    p_scaf = sub.add_parser(
        "scaffold",
        help="Scaffold a portable profile, optional adapter/crawler, env.example, and checklist",
    )
    p_scaf.add_argument("--out", required=True)
    p_scaf.add_argument("--name", required=True)
    p_scaf.add_argument("--prefix", required=True)
    p_scaf.add_argument("--exe", default="")
    p_scaf.add_argument("--game-dir", default="")
    from .scaffold import PRESET_SPECS

    p_scaf.add_argument("--preset", default="auto", choices=["auto", *PRESET_SPECS.keys()])
    p_scaf.add_argument("--decoder", default="")
    p_scaf.add_argument("--width", type=int, default=800)
    p_scaf.add_argument("--height", type=int, default=600)
    p_scaf.add_argument("--port", type=int, default=8768)
    adapter_grp = p_scaf.add_mutually_exclusive_group()
    adapter_grp.add_argument("--adapter", dest="with_adapter", action="store_true", default=None)
    adapter_grp.add_argument("--no-adapter", dest="with_adapter", action="store_false")
    p_scaf.add_argument("--with-crawler", action="store_true", default=False)
    p_scaf.add_argument("--overwrite", action="store_true", default=False)

    sub.add_parser("doctor", help="Check upstream Freefall compatibility and unified runtime deps")

    p_boot = sub.add_parser(
        "bootstrap",
        help="Create a unified venv with freefall-qa, pinned upstream freefall, and runtime deps",
    )
    p_boot.add_argument("--venv", default=".venv")
    p_boot.add_argument("--repo", default=".")
    p_boot.add_argument("--python", default="")
    p_boot.add_argument("--freefall-ref", default=None)
    p_boot.add_argument("--dev", action="store_true", default=False)

    p_mcfg = sub.add_parser("mcp-config", help="Generate portable MCP server config JSON for a profile")
    p_mcfg.add_argument("--profile", required=True)
    p_mcfg.add_argument("--python", default="")
    p_mcfg.add_argument("--name", default="")
    p_mcfg.add_argument("--format", choices=["json", "t3", "claude", "codex"], default="json")
    p_mcfg.add_argument(
        "--env",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Bind non-secret env var(s) into the generated MCP config (repeatable)",
    )
    p_mcfg.add_argument("--project-id", default="", help="Optional T3 Code projectId for --format t3")

    args = p.parse_args(args_list)

    if args.cmd == "validate-profile":
        from .profile import load_profile, validate_profile

        profile = load_profile(args.profile)
        warnings = validate_profile(profile)
        print(
            json.dumps(
                {
                    "ok": True,
                    "name": profile.target.name,
                    "tool_prefix": profile.target.tool_prefix,
                    "port": profile.freefall.port,
                    "capture_mode": profile.capture.mode,
                    "decoder": profile.text.decoder,
                    "warnings": warnings,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    if args.cmd == "build-agent":
        from .frida_builder import build_frida_agent, write_frida_agent
        from .profile import load_profile

        profile = load_profile(args.profile)
        if args.out:
            out_path = write_frida_agent(profile, Path(args.out))
            print(json.dumps({"ok": True, "path": str(out_path), "bytes": out_path.stat().st_size}))
        else:
            sys.stdout.write(build_frida_agent(profile))
        return 0

    if args.cmd == "probe-window":
        from .capture import probe_capture_modes
        from .win32 import find_target_window, list_pids_by_name

        pids = list_pids_by_name(args.exe)
        if not pids:
            print(json.dumps({"ok": False, "error": f"process_not_found:{args.exe}"}))
            return 1
        win = find_target_window(set(pids))
        if not win:
            print(json.dumps({"ok": False, "error": "window_not_found", "pids": pids}))
            return 1
        modes = probe_capture_modes(int(win["hwnd"]))
        print(json.dumps({"ok": True, "pids": pids, "window": win, "modes": modes}, indent=2))
        return 0

    if args.cmd == "ledger-summary":
        from .ledger import write_coverage_summary

        summary = write_coverage_summary(Path(args.ledger_dir))
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "apply-verdicts":
        from .ledger import apply_vlm_verdicts, parse_scene_selector

        suspects: dict[str, str] = {}
        for item in args.suspect:
            if "=" not in item:
                raise ValueError(f"ERR_FFQA_BAD_SUSPECT: expected idx=note, got {item!r}")
            k, v = item.split("=", 1)
            suspects[k.strip()] = v.strip()
        scene_indices = parse_scene_selector(args.scenes) if args.scenes is not None else None
        res = apply_vlm_verdicts(
            Path(args.ledger_dir),
            args.run_id,
            args.model,
            args.verdict,
            suspects_by_idx=suspects,
            scene_indices=scene_indices,
            sheet=args.sheet,
            allow_multi_sheet_all=bool(args.all_pending),
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "install-skill":
        src = Path(args.source) if args.source else None
        targets = [Path(t) for t in args.target] if args.target else None
        skills = list(args.skill) if args.skill else None
        res = install_skill(src, targets, skills=skills)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "inspect-target":
        from .scaffold import inspect_target

        report = inspect_target(Path(args.game_dir), exe_name=args.exe)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "scaffold":
        from .scaffold import inspect_target, scaffold_target

        insp = inspect_target(Path(args.game_dir), exe_name=args.exe) if args.game_dir else None
        res = scaffold_target(
            Path(args.out),
            name=args.name,
            tool_prefix=args.prefix,
            exe_name=args.exe,
            preset=args.preset,
            logical_width=args.width,
            logical_height=args.height,
            port=args.port,
            decoder=args.decoder,
            with_adapter=args.with_adapter,
            with_crawler=args.with_crawler,
            inspect_report=insp,
            overwrite=args.overwrite,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "doctor":
        from .upstream import run_doctor

        report = run_doctor()
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if report["ok"] else 1

    if args.cmd == "bootstrap":
        from .upstream import bootstrap_venv

        res = bootstrap_venv(
            Path(args.venv),
            repo_source=args.repo,
            python_exe=args.python or None,
            freefall_ref=args.freefall_ref,
            with_dev=args.dev,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res["ok"] else 1

    if args.cmd == "mcp-config":
        from .upstream import format_mcp_registration, generate_mcp_config

        env_map: dict[str, str] = {}
        for item in args.env:
            if "=" not in item:
                raise ValueError(f"ERR_FFQA_MCP_INVALID_ENV: expected KEY=VALUE, got {item!r}")
            k, v = item.split("=", 1)
            env_map[k.strip()] = v

        cfg = generate_mcp_config(
            Path(args.profile),
            python_exe=args.python or None,
            server_name=args.name or None,
            env_values=env_map or None,
        )
        out = format_mcp_registration(
            cfg,
            fmt=args.format,
            project_id=args.project_id or None,
        )
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    return 1


__all__ = [
    "default_skill_parent_dirs",
    "default_skill_sources",
    "default_skills_root",
    "install_skill",
    "main",
]

if __name__ == "__main__":
    raise SystemExit(main())
