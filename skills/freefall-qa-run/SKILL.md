---
name: freefall-qa-run
description: "세팅이 완료된 Windows 타깃에서 freefall-qa MCP 10개 툴로 백그라운드 실행·워치독·버스트 캡처·크롤링을 운영하고, 컨택트 시트 VLM 판정(apply-verdicts)과 kr-patch-qa 게이트 환류를 수행할 때 사용합니다."
---

# freefall-qa-run

`freefall-qa-run`은 실행 QA 운영과 VLM 판정, 결과 환류를 담당합니다. 아직 타깃 프로파일이나 `.venv`가 준비되지 않았다면 [freefall-qa-setup](../freefall-qa-setup/SKILL.md)으로, 훅이나 어댑터 수정이 필요하다면 [freefall-qa-adapter](../freefall-qa-adapter/SKILL.md)로 이동합니다.

## MCP 10개 도구 운영 흐름

대화형 클라이언트 세션과 독립 크롤러 세션은 동시에 실행할 수 없습니다(`launch_client` 실행 중 `start_crawl`을 호출하면 `client_already_running`을 반환합니다). 프로파일의 `tool_prefix`가 `<p>`일 때 목적에 맞는 분기를 고릅니다.

### A. 대화형 클라이언트 운영

1. `<p>_launch_client(mode="background", game_dir="")`: 백그라운드 실행과 Freefall v1 스트리밍을 시작합니다. `mode="dry-run"`으로 시작하면 수신 명령으로 입력 모드가 확대되지 않습니다.
2. `<p>_watchdog_check(stall_threshold_s=20.0)`: 상태 신선도(`status_age_s`), `health`(`"ok"`, `"degraded"`, `"stalled"`, `"dead"`), `stall_reason`(`"d3d9_capture_degraded"` 등), `capture_req`, `d3d9_last_error`, 프레임 정체 여부, Frida 훅 카운터를 확인합니다.
3. `<p>_save_roi(x, y, w, h, label)`: 논리 좌표를 네이티브 픽셀로 매핑해 PNG 크롭을 저장합니다. D3D9 폴백 상태(`d3d9_capture_degraded`)에서는 fail-closed로 차단되며, 정상 D3D9 네이티브 캡처에서는 `native_seq`, `native_input_gen`, `native_cmd_seq`, `native_at` 마커를 함께 반환합니다.
4. `<p>_recent_textdraw(limit=32)`: 디코딩된 최근 텍스트 훅 문자열을 조회합니다.
5. `<p>_burst_capture(...)`: 빠른 연속 화면 검증에 사용합니다. 기본 비덮어쓰기(`burst_id`, `overwrite=false`), 타이핑 완료(`complete_typing`), 플래시 스킵(`skip_flash`), 입력 세대 기반 신선도(`fresh`, `stale_captures`), 텍스트 린트, 단일 컨택트 시트 생성을 지원합니다. `fresh=false` 또는 `native_frame_stale`로 끝난 스텝은 `ok=true`여도 PASS 근거에서 제외하고 재캡처합니다.
6. `<p>_log_finding(scene, category, severity, text_seen, note, roi_path)`: 발견한 이상 사항을 장부에 기록합니다.
7. `<p>_stop_client()`: 소유 추적된 클라이언트와 타깃 PID를 종료합니다.

### B. 독립 선형 크롤러 운영

1. 대화형 클라이언트가 떠 있다면 먼저 `<p>_stop_client()`로 정상 종료합니다.
2. `<p>_start_crawl(steps, label, ...)`: `run_id`로 증거 이미지를 분리해 순회하고 컨택트 시트를 생성하며 `steps_requested`와 `completion_status`를 기록합니다(예약 플래그 덮어쓰기 차단).
3. `<p>_crawl_status()`: 진행 상태와 완료 여부를 폴링합니다.

## 컨택트 시트 VLM 판정과 ledger 반영

생성된 컨택트 시트 PNG를 VLM 또는 사람이 검토한 뒤 `qa_ledger.jsonl`과 `qa_coverage.json`을 갱신합니다. 다중 시트 실행이나 시트 미할당(`sheet_path` 비어 있음) `PENDING` 행이 섞인 경우에는 미검수 행이 함께 승격되지 않도록 `--sheet` 또는 `--scenes`로 검수 범위를 지정해야 합니다. 범위를 지정하지 않으면 `ERR_FFQA_VERDICT_SCOPE_REQUIRED`로 차단되며, 전 행 일괄 반영은 `--all-pending`을 명시한 경우에만 허용됩니다. 빈 `--scenes ""`나 공백 `--sheet " "`는 무범위로 폴백하지 않고 오류로 거부합니다.

```powershell
.\.venv\Scripts\python.exe -m freefall_qa apply-verdicts `
  --ledger-dir <ledger-dir> `
  --run-id <run-id> `
  --model <model-name> `
  --verdict PASS `
  --sheet sheet_01 `
  --suspect 03="line wrap overflow"

.\.venv\Scripts\python.exe -m freefall_qa ledger-summary --ledger-dir <ledger-dir>
```

`--sheet`는 번호(`01`/`1`), 접미명(`sheet_01`/`sheet_01.png`), 파일명, 정규화 전체 경로를 지원하며, 경로 구분자를 포함하면 전체 경로가 일치하는 시트만 선택합니다. 범위를 장면 번호로 지정할 때는 `--scenes 1-8` 또는 `--scenes 1,3,5-7` 형식을 사용합니다.

## 증거 분리와 선택적 외부 게이트(`kr-patch-qa`) 환류

- 정적 검증(`validate-profile`, `build-agent`, `pytest`), 런타임 실행(`launch_client`, `watchdog_check`), 동일 실행 가시 화면 증명(`save_roi`, `burst_capture`, VLM 판정)을 구분해 보고합니다.
- 실행하지 않은 경로와 이전 실행과 텍스트 해시만 같은 신규 장면은 `NOT RUN` 또는 `PENDING`으로 남기고 자동으로 `PASS` 승격하지 않습니다.
- 선택적 외부 패치 QA 게이트(`kr-patch-qa`)를 사용하는 경우 정확한 프로파일/빌드 식별자, `run_id`, 발견된 이슈 요약, 미확인 범위를 함께 전달합니다.

## 장애 시 라우팅

- `ERR_FFQA_UPSTREAM_COMPAT`, `PrintWindow` 암전, D3D9 타임아웃, DirectInput 무시, `stale` 과민 판정, Windows JSONL 락: [troubleshooting.md](../freefall-qa/references/troubleshooting.md)
- 텍스트 훅 미수집, 렌더 훅 수정, 크롤러 전환 로직 보강: [freefall-qa-adapter](../freefall-qa-adapter/SKILL.md)
