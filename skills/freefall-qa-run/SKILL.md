---
name: freefall-qa-run
description: "세팅이 완료된 Windows 타깃에서 freefall-qa MCP 10개 툴로 백그라운드 실행·워치독·버스트 캡처·크롤링을 운영하고, 컨택트 시트 VLM 판정(apply-verdicts)과 kr-patch-qa 게이트 환류를 수행할 때 사용합니다."
---

# freefall-qa-run

`freefall-qa-run`은 **실행 QA 운영**과 **VLM 판정·결과 환류**를 전담합니다. 아직 타깃 프로파일이나 `.venv`가 준비되지 않았다면 [freefall-qa-setup](../freefall-qa-setup/SKILL.md)으로, 훅/어댑터 수정이 필요하다면 [freefall-qa-adapter](../freefall-qa-adapter/SKILL.md)로 이동합니다.

## MCP 10개 툴 운영 흐름

대화형 클라이언트 세션과 독립 크롤러 세션은 상호 배타적입니다(`launch_client` 실행 중 `start_crawl` 호출 시 `client_already_running` 반환). 프로파일 `tool_prefix`가 `<p>`일 때 목적에 맞는 분기를 선택합니다.

### A. 대화형 클라이언트 운영
1. `<p>_launch_client(mode="background", game_dir="")` — 백그라운드 실행 및 Freefall v1 스트리밍 시작(`mode="dry-run"`으로 시작하면 수신 명령으로 입력 모드가 확대되지 않음)
2. `<p>_watchdog_check(stall_threshold_s=20.0)` — 상태 신선도(`status_age_s`), 프레임 정체 여부, Frida 훅 카운터 확인
3. `<p>_save_roi(x, y, w, h, label)` — 논리 좌표를 네이티브 픽셀로 매핑해 PNG 크롭 검증
4. `<p>_recent_textdraw(limit=32)` — 디코딩된 최근 텍스트 훅 문자열 조회
5. 빠른 연속 화면 검증: `<p>_burst_capture(...)` — 기본 비덮어쓰기(`burst_id`, `overwrite=false`), 타이핑 완료, 플래시 스킵, 입력 세대 기반 프레임 신선도(`fresh`, `stale_captures`), 텍스트 린트, 단일 컨택트 시트 생성. `fresh=false` 또는 `native_frame_stale`로 끝난 스텝은 `ok=true`여도 PASS 근거에서 제외하고 재캡처합니다.
6. 이상 발견 기록: `<p>_log_finding(scene, category, severity, text_seen, note, roi_path)`
7. 종료 정리: `<p>_stop_client()` (소유 추적된 클라이언트·타깃 PID 종료)

### B. 독립 선형 크롤러 운영
1. 대화형 클라이언트가 떠 있다면 먼저 `<p>_stop_client()`로 정상 종료합니다.
2. `<p>_start_crawl(steps, label, ...)` — `run_id`로 증거 이미지를 분리해 순회하고 컨택트 시트를 생성하며 `steps_requested`·`completion_status`를 기록합니다(예약 플래그 덮어쓰기 차단).
3. `<p>_crawl_status()` 폴링 후 완료 확인.

## 컨택트 시트 VLM 판정 및 ledger 반영

생성된 컨택트 시트 PNG를 VLM 또는 사람이 검토한 뒤 `qa_ledger.jsonl`과 `qa_coverage.json`을 갱신합니다. 다중 시트 실행이나 시트 미할당(`sheet_path` 비어 있음) `PENDING` 행이 섞인 경우에는 미검수 행이 함께 승격되지 않도록 `--sheet` 또는 `--scenes`로 검수 범위를 지정해야 합니다(미지정 시 `ERR_FFQA_VERDICT_SCOPE_REQUIRED`로 차단되며, 전 행 일괄 반영은 `--all-pending`을 명시한 경우에만 허용됩니다). 빈 `--scenes ""`나 공백 `--sheet " "`는 무범위로 폴백하지 않고 오류로 거부합니다.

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

`--sheet`는 번호(`01`/`1`), 접미명(`sheet_01`/`sheet_01.png`), 파일명, 정규화 전체 경로를 지원하며 경로 구분자를 포함하면 전체 경로가 일치하는 시트만 선택합니다. 범위를 장면 번호로 지정할 때는 `--scenes 1-8` 또는 `--scenes 1,3,5-7` 형식을 사용합니다.

## 증거 분리 및 선택적 외부 게이트(`kr-patch-qa`) 환류

- 정적 검증(`validate-profile`, `build-agent`, `pytest`), 런타임 실행(`launch_client`, `watchdog_check`), 동일 실행 가시 화면 증명(`save_roi`, `burst_capture`, VLM 판정)을 반드시 분리해 보고합니다.
- 실행하지 않은 경로와 이전 실행과 텍스트 해시만 같은 신규 장면은 `NOT RUN`/`PENDING`으로 남기고 자동으로 `PASS` 승격하지 않습니다.
- 선택적 외부 패치 QA 게이트(`kr-patch-qa`)를 사용하는 경우 정확한 프로파일/빌드 식별자, `run_id`, 발견된 이슈 요약, 미확인 범위를 함께 전달합니다.

## 장애 시 라우팅

- `ERR_FFQA_UPSTREAM_COMPAT` / `PrintWindow` 암전 / DirectInput 무시 / `stale` 과민 판정 / Windows JSONL 락: [../freefall-qa/references/troubleshooting.md](../freefall-qa/references/troubleshooting.md)
- 텍스트 훅 미수집 / 렌더 훅 수정 / 크롤러 전환 로직 보강: [../freefall-qa-adapter/SKILL.md](../freefall-qa-adapter/SKILL.md)
