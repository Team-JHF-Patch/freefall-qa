# freefall-qa

Windows PC 게임과 GUI 애플리케이션을 백그라운드에서 실행·캡처·조작하고 로컬라이제이션 QA까지 수행하는 **타이틀·경로 비의존 4-스킬 라우팅** Agent Skill 및 범용 테스트 파이프라인입니다.

업스트림 `freefall`(`walidboulanouar/freefall`, `v0.3.1` / `88520b21c6afdb85ad616d3486ca6cf988a40eeb`)을 고정 커밋으로 직접 설치해 **단일 격리 `.venv`**에서 `freefall`·`frida`·`mcp`·`pywin32`·`pillow`·`websockets`를 함께 실행합니다.

## 설치

### 1) 로컬 체크아웃 환경

저장소 루트에서 실행합니다.

```powershell
# 단일 .venv 구축 (uv 우선, 없으면 venv + pip 폴백)
python skills/freefall-qa/scripts/bootstrap.py --venv .venv --repo . --dev

# 4개 스킬 전체를 .agents/skills 및 존재하는 .gemini/config/skills, .claude/skills 에 설치
.\.venv\Scripts\python.exe -m freefall_qa install-skill
# (선택: 외부 런타임 의존성 없이 표준 라이브러리만으로 설치할 때)
python scripts/install_skill.py
```

### 2) 스킬 단독 설치 / 원격 설치 환경

대상 작업 폴더에서 설치된 라우터 스킬의 `bootstrap.py`를 호출합니다(공용 스킬 폴더 안에 `.venv`를 만들지 않습니다).

```powershell
python <installed-skills-dir>/freefall-qa/scripts/bootstrap.py --venv <project-dir>/.venv
# 커밋/태그 고정 원격 설치 시:
python <installed-skills-dir>/freefall-qa/scripts/bootstrap.py --venv <project-dir>/.venv --freefall-qa-ref <tag-or-sha>
```

휠/원격 패키지 설치본에도 4개 스킬이 `_bundled_skills`로 포함되므로 `freefall-qa install-skill --target <parent-skills-dir>`가 동작합니다.

### 3) Claude Code 마켓플레이스

```text
/plugin install freefall-qa --marketplace Team-JHF-Patch/freefall-qa
```

## 4-스킬 라우팅 구성

컨텍스트 오염이 실제로 갈리는 세 기능과 얇은 진입 라우터로 나눴습니다.

| 스킬 | 역할 |
| --- | --- |
| `freefall-qa` | 진입 라우터(공통 의존), 공통 안전·증거 불변식, 공통 `references/`·`templates/`·`scripts/bootstrap.py` 소유 |
| `freefall-qa-setup` | 초기 `.venv` 부트스트랩, 읽기 전용 PE/엔진/안티치트 정찰(`inspect-target`), 프리셋별 스캐폴딩(`scaffold`), `probe-window`, `mcp-config` |
| `freefall-qa-adapter` | Frida 어댑터(`registerAdapter`) 작성·인라인 훅 공존·`BaseCrawler` 확장, `build-agent` + `node --check` |
| `freefall-qa-run` | 10개 MCP 툴 런타임 운영(대화형/크롤러 분리), 컨택트 시트 VLM 판정(`apply-verdicts`/`ledger-summary`), 선택적 외부 패치 QA 게이트(`kr-patch-qa`) 환류 |

## 빠른 시작

```powershell
# 1. 업스트림 호환성 및 패키지 진단
.\.venv\Scripts\python.exe -m freefall_qa doctor

# 2. 임의 Windows 게임 읽기 전용 정찰 및 스캐폴딩
.\.venv\Scripts\python.exe -m freefall_qa inspect-target --game-dir <game-dir>
.\.venv\Scripts\python.exe -m freefall_qa scaffold --out <target-qa-dir> --name "<Title>" --prefix <prefix> --game-dir <game-dir> --preset auto --with-crawler

# 3. 프로파일 검증, Frida 번들 생성, MCP 설정 출력
.\.venv\Scripts\python.exe -m freefall_qa validate-profile profiles/examples/d3d9_game.toml
.\.venv\Scripts\python.exe -m freefall_qa build-agent profiles/examples/d3d9_game.toml --out scratch\sample_agent.js
.\.venv\Scripts\python.exe -m freefall_qa mcp-config --profile profiles/examples/d3d9_game.toml
```

## 주요 CLI 명령

- `freefall-qa doctor` — 단일 런타임 패키지 및 upstream `freefall` 심볼 5종 호환성 검증
- `freefall-qa bootstrap [--venv .venv] [--repo .] [--python <exe>] [--freefall-ref <ref>] [--dev]` — upstream `freefall` 포함 단일 `.venv` 구축
- `freefall-qa inspect-target --game-dir <dir> [--exe <name>]` — 읽기 전용 PE32/PE32+ import table·아키텍처·엔진 힌트·프록시 DLL·안티치트 정찰
- `freefall-qa scaffold --out <dir> --name <title> --prefix <prefix> [...]` — 프리셋별 이식형 프로파일·어댑터·크롤러·`env.example`·체크리스트 생성
- `freefall-qa mcp-config --profile <path> [--python <exe>] [--name <server-name>]` — 이식 가능한 MCP 등록 JSON 출력
- `freefall-qa validate-profile <path>` — 프로파일 스키마·엄격 타입·범위·정규식 검증
- `freefall-qa build-agent <profile> [--out <path>]` — 피처 플래그와 어댑터를 결합한 Frida JS 생성
- `freefall-qa probe-window --exe <name>` — 실행 중인 프로세스의 창과 `PrintWindow` 플래그(`2`, `1`, `0`) 진단
- `freefall-qa client --profile <path> [...]` — Freefall Protocol v1 WebSocket 클라이언트 실행
- `freefall-qa mcp --profile <path> [--serve ...]` — 프로파일 prefix 기반 10개 MCP 툴 서버 실행(대상 앱 미연결 시 로컬 데스크톱 캡처 폴백 차단)
- `freefall-qa crawl --profile <path> [--steps N] [--label L] [...]` — 결정론적 선형 크롤러 실행 및 `run_id` 분리 컨택트 시트 생성
- `freefall-qa ledger-summary --ledger-dir <dir>` — `qa_ledger.jsonl` 기반 `qa_coverage.json` 요약 재계산
- `freefall-qa apply-verdicts --ledger-dir <dir> --run-id <id> --model <m> --verdict PASS [--suspect 03=note ...]` — 배지 번호 정규화 및 엄격 검증 VLM 판정 반영
- `freefall-qa install-skill [--source <dir>] [--skill <name>] [--target <parent-dir> ...]` — 항상 부모 스킬 디렉터리 기준으로 안전 교체 설치

## 검증 및 단위 테스트

```powershell
# pre-commit 훅 설치 (선택)
pre-commit install

# 오프라인 단위 테스트 (node가 있으면 Frida JS 문법 검증 포함)
.\.venv\Scripts\python.exe -m pytest tests -v

# 저장소 무결성 및 누수 검증 (fail-closed, 히스토리 검사 포함)
.\.venv\Scripts\python.exe -X utf8 scripts/validate_skill_repo.py --strict-tracked --check-history
```

## 유의사항

- 이 저장소는 게임 실행 파일, 원본 리소스, 세이브 데이터, 특정 타이틀의 메모리 오프셋/RVA, 복호화 키, 저작권 번역문을 포함하지 않습니다.
- 개인 PC 절대 경로, 비밀정보, 토큰, 일반 이메일, 사설 IP는 저장소에 기록하지 않으며 프로파일 경로는 `${ENV_VAR}`로 주입합니다. Git 커밋 작성자 헤더에는 조직 기반 기여에 쓰는 GitHub noreply 주소(`@users.noreply.github.com`)만 허용합니다.
- 클라이언트·크롤러 스폰 경로(MCP·직접 CLI 공통)는 `_API_KEY`, `_KEY`, `_TOKEN`, `_SECRET`, `_PASSWORD`, `_PASS`, `_PASSWD`, `_CREDENTIAL`, `_CREDENTIALS`, `_AUTH`, `_COOKIE`, `_PAT`, `_DSN`, `_CONNECTION_STRING` 접미사 및 `DATABASE_URL`, `PIP_INDEX_URL`, `AWS_*` 등 민감 환경변수를 제거합니다.
- 안티치트 감지 타깃에는 스캐폴딩과 Frida attach 양쪽 모두 차단되며(`ERR_FFQA_ANTICHEAT_BLOCKED`), DRM·안티치트 우회를 지원하지 않습니다.

## 라이선스

[MIT License](LICENSE)를 따릅니다. 외부 의존성 및 범위 고지는 [NOTICE](NOTICE), 버전별 이력은 [CHANGELOG.md](CHANGELOG.md)에서 확인할 수 있습니다.
