# 변경 이력

## 0.1.0 (2026-12-26)

- 저장소 이름을 `Team-JHF-Patch/jhf-freefall-qa`로 정리하고 전체 사용자 문서와 플러그인 메타데이터 URL을 통일했습니다. Python 패키지, CLI, 스킬 묶음 이름은 호환성을 위해 `freefall-qa`를 유지합니다.
- 업스트림 `walidboulanouar/freefall`(`v0.3.1` / `88520b21c6afdb85ad616d3486ca6cf988a40eeb`)을 고정 커밋으로 직접 참조해 `frida`, `mcp`, `pillow`, `websockets`, `pywin32`(Windows)를 단일 `.venv`에 통합했습니다.
- 범용 코어 엔진(`profile`, `keys`, `decoders`, `linter`, `ledger`, `win32`, `capture`, 조립식 `frida_core/*.js`, `frida_builder`, `client`, `mcp_server`, `crawler`, `upstream`, `scaffold`, `skill_installer`, `cli`)을 구축하고, 비-Windows CI 환경을 위해 `win32.py`의 플랫폼 의존 로더를 분리했습니다.
- 읽기 전용 타깃 정찰(`inspect-target`)과 4종 프리셋 스캐폴딩(`scaffold`) 엔진을 추가하고, 기능별 4-스킬 라우팅 구조(`freefall-qa`, `freefall-qa-setup`, `freefall-qa-adapter`, `freefall-qa-run`)로 분리했습니다.
- RVA 없는 D3D9 `Present` 자동 후킹(`d3d9AutoPresent`), 타임아웃 시 pending 요청 취소(`cancelFrameCapture`), 비활성 창 렌더 일시정지 대응 가상 활성화(`pulse_activate`), 폴백 화면의 네이티브 증거 오염 차단(`d3d9_capture_degraded`, `save_roi` fail-closed, `watchdog_check` `health="degraded"`)을 구현했습니다.
- `burst_capture` 비덮어쓰기 `burst_id`와 입력 세대 기준 프레임 신선도 추적(`fresh`, `stale_captures`, `native_frame_stale`), `LinearCrawler`의 `steps_requested` 및 `completion_status` 기록, `apply-verdicts`의 `--sheet`, `--scenes`, `--all-pending` 다중 시트 및 미할당 행 보호 검증을 추가했습니다.
- 표준 라이브러리 전용 부트스트랩 스크립트(`skills/freefall-qa/scripts/bootstrap.py`, 기본 원격 `Team-JHF-Patch/jhf-freefall-qa` 및 `--freefall-qa-ref`), `doctor`, `bootstrap`, `mcp-config`(`json`, `t3`, `claude`, `codex`), 멀티 스킬 `install-skill` CLI를 제공합니다.
- Claude Code(`.claude-plugin/`) 및 Codex(`.codex-plugin/`) 플러그인 메타데이터, `.gitignore`, `.gitattributes`, CI(`.github/workflows/validate.yml`), `.pre-commit-config.yaml`, `LICENSE`(MIT), `NOTICE`, fail-closed 무결성 검증기(`scripts/validate_skill_repo.py`, `--strict-tracked`, `--check-history`)를 포함합니다.
