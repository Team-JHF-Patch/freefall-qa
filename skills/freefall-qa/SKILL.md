---
name: freefall-qa
description: "Windows PC 게임·GUI 앱 백그라운드 테스트 및 로컬라이제이션 QA 진입 라우터입니다. 초기 세팅·타깃 스캐폴딩(freefall-qa-setup), Frida 어댑터·크롤러 작성(freefall-qa-adapter), MCP 실행·VLM 판정(freefall-qa-run)으로 작업을 안내합니다."
---

# freefall-qa (라우터)

`freefall-qa`는 Windows PC 게임(구형 Direct3D 9와 DirectInput, Unity/DX11, 일반 Win32 GUI 포함)을 백그라운드에서 실행, 캡처, 조작하고 로컬라이제이션 QA 증거를 수집하는 4-스킬 라우팅 허브입니다.

외부 패치 QA 정책과 릴리스 게이트(`kr-patch-qa`)나 레트로 에뮬레이터 런타임(`emucap`)을 함께 사용하는 경우에도, 이 스킬 묶음은 Windows PC 런타임 계층을 독립적으로 담당합니다.

## 기능별 라우팅

현재 작업 단계에 맞는 하위 스킬 하나만 열어 필요한 지침만 불러옵니다.

| 작업 단계 | 라우팅 대상 | 언제 사용합니까? |
| --- | --- | --- |
| 1. 초기 세팅과 새 게임 스캐폴딩 | [freefall-qa-setup](../freefall-qa-setup/SKILL.md) | `.venv`가 없거나 업스트림 `freefall`을 새로 부트스트랩할 때, 새 게임을 읽기 전용으로 정찰(`inspect-target`)하고 프로파일, 어댑터, 크롤러를 생성(`scaffold`)하고 하네스별 MCP를 등록, 검증, 해제할 때 |
| 2. 어댑터와 크롤러 개발 | [freefall-qa-adapter](../freefall-qa-adapter/SKILL.md) | D3D9 백버퍼 훅, 텍스트 훅, 프록시 DLL `+6` post-prologue 공존, 내부 마우스 좌표 동기화, `BaseCrawler` 확장 스크립트를 작성하거나 디버깅할 때 |
| 3. 런타임 QA 실행과 판정 | [freefall-qa-run](../freefall-qa-run/SKILL.md) | 세팅이 끝난 타깃에서 10개 MCP 도구로 버스트 캡처, 크롤링, 워치독을 돌리고 컨택트 시트 VLM 판정(`apply-verdicts`)을 수행할 때(선택적 외부 `kr-patch-qa` 게이트 환류 포함) |

## 공통 아키텍처와 레퍼런스

- 업스트림 `freefall` 고정 pin: `https://github.com/walidboulanouar/freefall.git` (`v0.3.1` / `88520b21c6afdb85ad616d3486ca6cf988a40eeb`)
- 기본 배포 저장소: `git+https://github.com/Team-JHF-Patch/jhf-freefall-qa.git`
- 동봉 부트스트랩: `scripts/bootstrap.py` (표준 라이브러리 전용, 단일 `.venv` 통합)
- 아키텍처와 어댑터 계약: [references/architecture.md](references/architecture.md)
- 새 게임 온보딩 워크북: [references/onboarding-game.md](references/onboarding-game.md)
- 장애 대응 체크리스트: [references/troubleshooting.md](references/troubleshooting.md)

## 필수 안전 및 증거 불변식

- 안티치트와 DRM 경계: 안티치트 시그니처(`EasyAntiCheat`, `BattlEye`, `Vanguard`, `GameGuard`, `mhyprot`, `HackShield` 등)가 감지된 타깃에는 스캐폴딩과 attach 양쪽에서 Frida를 차단합니다(`ERR_FFQA_ANTICHEAT_BLOCKED`). 이 감지는 파일명과 디렉터리 시그니처 휴리스틱 기반이라 미탐이 발생할 수 있으므로, 정당한 로컬 테스트 권한 환경에서만 사용합니다.
- 포커스 탈취 금지: `no_activate = true`, `send_to_bottom = true`, `cursor_guard = true`(`SetCursorPos`/`ClipCursor` 차단)를 기본으로 유지합니다. 전역 `GetForegroundWindow` 스푸핑은 사용하지 않습니다.
- 시크릿 환경변수와 화면 격리: 클라이언트와 크롤러 스폰 경로(MCP와 CLI 공통)는 민감 환경변수를 제거합니다. 대상 전용 MCP 서버는 앱 미연결 시 로컬 전체 디스플레이 캡처 폴백을 차단합니다(`ERR_FFQA_TARGET_SESSION_UNAVAILABLE`).
- 공통 의존 스킬: 하위 스킬 3종은 `freefall-qa`의 `scripts/bootstrap.py`와 `references/*.md`를 상대 경로로 참조하므로 4개 스킬을 같은 부모 디렉터리에 함께 설치합니다.
- 업스트림 심볼 계약 강제: `doctor`와 MCP 기동 시 `assert_upstream_compat()`가 필수 심볼 5종을 검증합니다.
- 증거 계층 분리: 파일 및 정적 검사, 런타임 실행, 동일 실행 가시 화면 확인을 구분해 보고하며, 미실행 런타임 항목은 `NOT RUN` 또는 `PENDING`으로 남깁니다.
