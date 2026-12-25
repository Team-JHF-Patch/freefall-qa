# 변경 이력

## 0.1.0 (2026-12-26)

- 업스트림 `walidboulanouar/freefall`(`v0.3.1` / `88520b21c6afdb85ad616d3486ca6cf988a40eeb`)을 고정 커밋으로 직접 참조해 `frida`, `mcp`, `pillow`, `websockets`, `pywin32`(Windows)를 단일 `.venv`에 통합했습니다.
- 범용 코어 엔진(`profile`, `keys`, `decoders`, `linter`, `ledger`, `win32`, `capture`, 조립식 `frida_core/*.js`, `frida_builder`, `client`, `mcp_server`, `crawler`, `upstream`, `scaffold`, `cli`)을 구축했습니다.
- 읽기 전용 타깃 정찰(`inspect-target`)과 4종 프리셋 스캐폴딩(`scaffold`) 엔진을 추가하고, 기능별 4-스킬 라우팅 구조(`freefall-qa`, `freefall-qa-setup`, `freefall-qa-adapter`, `freefall-qa-run`)로 분리했습니다.
- 표준 라이브러리 전용 부트스트랩 스크립트(`skills/freefall-qa/scripts/bootstrap.py`, 기본 원격 `Team-JHF-Patch/freefall-qa` 폴백 + `--freefall-qa-ref`), `doctor`, `bootstrap`, `mcp-config`, 멀티 스킬 `install-skill` CLI를 제공합니다.
- Claude Code(`.claude-plugin/`) 및 Codex(`.codex-plugin/`) 플러그인 메타데이터, `.gitignore`, `.gitattributes`, CI(`.github/workflows/validate.yml`), `.pre-commit-config.yaml`, `LICENSE`(MIT), `NOTICE`, fail-closed 무결성 검증기(`scripts/validate_skill_repo.py`, `--strict-tracked`, `--check-history`)를 포함합니다.
