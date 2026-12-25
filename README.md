<div align="center">
  <h1>JHF Freefall QA</h1>
  <p>Windows PC 게임과 GUI 앱의 백그라운드 테스트와 로컬라이제이션 QA를 위한 Claude Code 및 Codex 호환 Skill</p>
</div>

<div align="center">

[![릴리스][release-shield]][release-url]
[![호환][compat-shield]][repo-url]
[![Python][python-shield]][repo-url]
[![MIT 라이선스][license-shield]][license-url]

</div>

<div align="center">
  <a href="#설치">설치</a> &middot;
  <a href="#빠른-시작">빠른 시작</a> &middot;
  <a href="#스킬-구성">스킬 구성</a> &middot;
  <a href="#주요-명령">주요 명령</a> &middot;
  <a href="#레퍼런스">레퍼런스</a> &middot;
  <a href="#유의사항">유의사항</a> &middot;
  <a href="#개발과-검증">개발과 검증</a> &middot;
  <a href="#문의-및-라이선스">문의 및 라이선스</a>
</div>

---

화면 포커스를 뺏지 않고 Windows PC 게임과 GUI 애플리케이션을 백그라운드에서 실행, 캡처, 조작하고 로컬라이제이션 QA 증거를 수집하는 Agent Skill과 테스트 파이프라인입니다. 업스트림 `walidboulanouar/freefall`(`v0.3.1` / `88520b21c6afdb85ad616d3486ca6cf988a40eeb`)을 고정 커밋으로 직접 설치해 단일 `.venv`에서 `frida`, `mcp`, `pywin32`, `pillow`, `websockets`와 함께 실행합니다. 저장소 이름은 `jhf-freefall-qa`이고, 설치되는 Python 패키지, CLI, 스킬 묶음 이름은 기존 호환성을 위해 `freefall-qa`를 사용합니다.

읽기 전용 타깃 정찰과 4종 프리셋 스캐폴딩, RVA 없이 동작하는 D3D9 백버퍼 자동 캡처, 상대 리센터링 마우스와 키보드 주입, 하네스별 MCP 등록 페이로드 생성, 크롤러, 린터, 장부, VLM 판정 도구를 제공합니다. 현재 실기 검증을 마친 범위는 레거시 D3D9와 DirectInput8 조합입니다. D3D8, DirectDraw, 현대 DX11, Unity, Unreal, 일반 GUI 타깃은 타깃별 검증과 어댑터 확장이 필요하며, 특정 타이틀 전용 텍스트 훅 RVA나 씬 어댑터는 각 게임 프로젝트 저장소에서 관리합니다.

## 설치

### Claude Code

아래 명령으로 마켓플레이스에서 바로 설치합니다.

```text
/plugin install freefall-qa --marketplace Team-JHF-Patch/jhf-freefall-qa
```

1단계 설치를 지원하지 않는 구버전에서는 `/plugin marketplace add Team-JHF-Patch/jhf-freefall-qa`를 실행한 뒤 `/plugin install freefall-qa@freefall-qa`로 설치합니다.

### 로컬 저장소에서 설치

저장소를 클론한 뒤 루트 폴더에서 실행합니다.

```powershell
git clone https://github.com/Team-JHF-Patch/jhf-freefall-qa.git
cd jhf-freefall-qa

# 단일 .venv 구축 (uv 우선, 없으면 venv + pip 폴백)
python skills/freefall-qa/scripts/bootstrap.py --venv .venv --repo . --dev

# 4개 스킬 전체를 .agents/skills 및 존재하는 .gemini/config/skills, .claude/skills에 설치
.\.venv\Scripts\python.exe -m freefall_qa install-skill

# 외부 런타임 의존성 없이 표준 라이브러리만으로 스킬만 설치할 때
python scripts/install_skill.py
```

### 스킬 단독 설치 및 원격 부트스트랩

공용 스킬 폴더 안에는 `.venv`를 만들지 않습니다. 실제 QA를 수행할 대상 프로젝트 폴더에서 설치된 라우터 스킬의 `bootstrap.py`를 호출합니다.

```powershell
python <installed-skills-dir>/freefall-qa/scripts/bootstrap.py --venv <project-dir>/.venv

# 커밋 또는 태그를 고정해 원격 설치할 때
python <installed-skills-dir>/freefall-qa/scripts/bootstrap.py --venv <project-dir>/.venv --freefall-qa-ref <tag-or-sha>
```

휠이나 원격 패키지 설치본에도 4개 스킬이 `_bundled_skills`로 포함되므로 `freefall-qa install-skill --target <parent-skills-dir>` 명령을 그대로 사용할 수 있습니다.

## 빠른 시작

1. `doctor`로 업스트림 `freefall` 호환성과 단일 런타임 의존성을 확인합니다.
2. `inspect-target`으로 대상 폴더를 읽기 전용으로 정찰한 뒤, `scaffold`로 이식형 프로파일, 어댑터, 크롤러 스켈레톤을 생성합니다.
3. `validate-profile`, `build-agent`, `probe-window`로 프로파일과 Frida JS 구문, 창 캡처 방식을 점검합니다.
4. `mcp-config --format <json|t3|claude|codex> --env ...`로 하네스별 등록 페이로드를 만들어 공식 경로에 MCP 서버를 등록합니다. 에이전트 셸이 격리 데스크톱에서 실행돼 구형 D3D9 장치 생성이 `D3DERR_NOTAVAILABLE (0x8876086a)`로 실패하는 경우에도 호스트 클라이언트에 등록한 MCP 서버는 일반 데스크톱 세션에서 기동됩니다.
5. 노출된 10개 MCP 도구로 실행, 캡처, 조작, 크롤링과 VLM 판정을 진행하고, 임시 검증용 서버는 `stop_client` 호출 뒤 등록을 해제합니다.

```powershell
# 1. 업스트림 호환성 및 패키지 진단
.\.venv\Scripts\python.exe -m freefall_qa doctor

# 2. 대상 Windows 게임 읽기 전용 정찰 및 스캐폴딩
.\.venv\Scripts\python.exe -m freefall_qa inspect-target --game-dir <game-dir>
.\.venv\Scripts\python.exe -m freefall_qa scaffold --out <target-qa-dir> --name "<Title>" --prefix <prefix> --game-dir <game-dir> --preset auto --with-crawler

# 3. 프로파일 검증, Frida 번들 생성, 하네스별 MCP 설정 출력
.\.venv\Scripts\python.exe -m freefall_qa validate-profile profiles/examples/d3d9_game.toml
.\.venv\Scripts\python.exe -m freefall_qa build-agent profiles/examples/d3d9_game.toml --out scratch\sample_agent.js
.\.venv\Scripts\python.exe -m freefall_qa mcp-config --profile profiles/examples/d3d9_game.toml --format t3 --env SAMPLE_GAME_DIR=<game-dir> --env SAMPLE_CLIENT_PYTHON=
```

## 스킬 구성

작업 단계마다 필요한 지침만 불러오도록 진입 라우터와 세 기능 스킬로 나눴습니다. 4개 스킬은 상대 경로로 공통 파일을 참조하므로 같은 부모 디렉터리에 함께 설치합니다.

| 스킬 | 역할 |
| --- | --- |
| `freefall-qa` | 진입 라우터입니다. 공통 의존 파일, 안전 및 증거 불변식, `references/`, `templates/`, `scripts/bootstrap.py`를 소유합니다. |
| `freefall-qa-setup` | 초기 `.venv` 부트스트랩, 읽기 전용 PE/엔진/안티치트 정찰(`inspect-target`), 프리셋별 스캐폴딩(`scaffold`), `probe-window`, 하네스별 MCP 등록과 해제를 안내합니다. |
| `freefall-qa-adapter` | Frida 어댑터(`registerAdapter`) 작성, 프록시 DLL 인라인 훅 공존, `BaseCrawler` 확장, `build-agent`와 `node --check` 검증을 다룹니다. |
| `freefall-qa-run` | 10개 MCP 도구 운영(대화형과 크롤러 분리), 컨택트 시트 VLM 판정(`apply-verdicts`, `ledger-summary`), 선택적 외부 패치 QA 게이트(`kr-patch-qa`) 환류를 수행합니다. |

## 주요 명령

| 명령 | 역할 |
| --- | --- |
| `freefall-qa doctor` | 단일 런타임 패키지와 업스트림 `freefall` 필수 심볼 5종의 호환성을 검증합니다. |
| `freefall-qa bootstrap [--venv .venv] [--repo .] [--python <exe>] [--freefall-ref <ref>] [--dev]` | 업스트림 `freefall`을 포함한 단일 `.venv`를 구축합니다. |
| `freefall-qa inspect-target --game-dir <dir> [--exe <name>]` | 읽기 전용으로 PE32/PE32+ import table, 아키텍처, 엔진 힌트, 프록시 DLL, 안티치트 신호를 정찰합니다. |
| `freefall-qa scaffold --out <dir> --name <title> --prefix <prefix> [...]` | 프리셋별 이식형 프로파일, 어댑터, 크롤러, `env.example`, 체크리스트를 생성합니다. |
| `freefall-qa mcp-config --profile <path> [--python <exe>] [--name <server-name>] [--format json\|t3\|claude\|codex] [--env KEY=VALUE ...] [--project-id <id>]` | 하네스별 MCP 등록과 해제 페이로드를 출력하며 평문 시크릿 리터럴을 거부합니다. |
| `freefall-qa validate-profile <path>` | 프로파일 스키마, 엄격 타입, 범위, 정규식을 검증합니다. |
| `freefall-qa build-agent <profile> [--out <path>]` | 피처 플래그와 어댑터를 결합한 Frida JS 번들을 생성합니다. |
| `freefall-qa probe-window --exe <name>` | 실행 중인 프로세스의 창과 `PrintWindow` 플래그(`2`, `1`, `0`) 결과를 진단합니다. |
| `freefall-qa client --profile <path> [...]` | Freefall Protocol v1 WebSocket 클라이언트를 실행합니다. |
| `freefall-qa mcp --profile <path> [--serve ...]` | 프로파일 prefix 기반 10개 MCP 도구 서버를 실행합니다. D3D9 타임아웃 복구와 비활성 창 가상 활성화, 폴백 오염 차단, 비덮어쓰기 `burst_id`와 입력 세대 기반 신선도 추적, 대상 앱 미연결 시 로컬 데스크톱 캡처 폴백 차단을 제공합니다. |
| `freefall-qa crawl --profile <path> [--steps N] [--label L] [...]` | 결정론적 선형 크롤러를 실행하고 `run_id`별로 분리된 컨택트 시트와 `steps_requested`, `completion_status` 상태를 기록합니다. |
| `freefall-qa ledger-summary --ledger-dir <dir>` | `qa_ledger.jsonl`을 기준으로 `qa_coverage.json` 요약을 재계산합니다. |
| `freefall-qa apply-verdicts --ledger-dir <dir> --run-id <id> --model <m> --verdict PASS [--scenes <range>] [--sheet <name\|num>] [--all-pending] [--suspect 03=note ...]` | 배지 번호와 검수 범위를 검증한 뒤 VLM 판정을 반영합니다. 다중 시트나 시트 미할당 행이 있으면 `--sheet`, `--scenes`, `--all-pending` 중 하나를 요구합니다. |
| `freefall-qa install-skill [--source <dir>] [--skill <name>] [--target <parent-dir> ...]` | 부모 스킬 디렉터리 기준으로 4개 스킬을 안전하게 교체 설치합니다. |

## 레퍼런스

| 언제 읽을까요? | 문서 |
| --- | --- |
| 코어 모듈 구조, 업스트림 심볼 5종 계약, `registerAdapter` 슬롯을 확인할 때 | [`architecture.md`](skills/freefall-qa/references/architecture.md) |
| 새 게임을 처음 붙일 때 부트스트랩부터 스모크 검증까지 단계별로 따라갈 때 | [`onboarding-game.md`](skills/freefall-qa/references/onboarding-game.md) |
| 타깃 엔진과 그래픽 API에 맞는 프리셋과 검증 수준을 고를 때 | [`presets-matrix.md`](skills/freefall-qa-setup/references/presets-matrix.md) |
| T3 Code, Claude Code, Codex CLI, 범용 JSON 클라이언트에 MCP 서버를 등록하거나 해제할 때 | [`mcp-registration.md`](skills/freefall-qa-setup/references/mcp-registration.md) |
| 캡처 암전, D3D9 타임아웃, 입력 무시, `stale` 오판, Windows JSONL 락 오류를 해결할 때 | [`troubleshooting.md`](skills/freefall-qa/references/troubleshooting.md) |

## 유의사항

- 이 저장소는 게임 실행 파일, 원본 리소스, 세이브 데이터, 특정 타이틀의 메모리 오프셋이나 RVA, 복호화 키, 저작권 번역문을 포함하지 않습니다.
- 개인 PC 절대 경로, 비밀정보, 토큰, 일반 이메일, 사설 IP는 저장소에 기록하지 않으며 프로파일 경로는 `${ENV_VAR}`로 주입합니다. Git 커밋 작성자 헤더에는 조직 기반 기여에 쓰는 GitHub noreply 주소(`@users.noreply.github.com`)만 허용합니다.
- `mcp-config`는 비밀 변수 이름에 평문 값이 들어오면 `ERR_FFQA_MCP_SECRET_LITERAL` 오류로 거부하며 `${ENV_VAR}` 참조만 허용합니다.
- 클라이언트와 크롤러 스폰 경로는 MCP와 직접 CLI 공통으로 `_API_KEY`, `_KEY`, `_TOKEN`, `_SECRET`, `_PASSWORD`, `_PASS`, `_PASSWD`, `_CREDENTIAL`, `_CREDENTIALS`, `_AUTH`, `_COOKIE`, `_PAT`, `_DSN`, `_CONNECTION_STRING` 접미사와 `DATABASE_URL`, `PIP_INDEX_URL`, `AWS_*` 등 민감 환경변수를 제거합니다.
- 안티치트가 감지된 타깃에서는 스캐폴딩과 Frida attach 양쪽을 모두 차단하며(`ERR_FFQA_ANTICHEAT_BLOCKED`), DRM, 안티치트, 격리 데스크톱 경계 우회를 지원하지 않습니다. 다만 안티치트 감지는 파일명과 디렉터리 시그니처 휴리스틱 기반이라 미탐이 발생할 수 있으며, 환경변수 정제와 소유 PID 추적을 포함한 가드는 정당한 로컬 테스트 권한 환경에서 오작동을 줄이기 위한 방어 장치입니다.

## 개발과 검증

커밋 전 로컬 검증과 오프라인 단위 테스트는 아래 명령으로 실행합니다.

```powershell
pre-commit install
.\.venv\Scripts\python.exe -m pytest tests -v
.\.venv\Scripts\python.exe -X utf8 scripts/validate_skill_repo.py --strict-tracked --check-history
```

`node`가 설치된 환경에서는 단위 테스트에 조립된 Frida JS 문법 검사도 함께 포함됩니다. 오프라인 CI에서 업스트림 `freefall`이 설치되지 않으면 관련 호환성 테스트 일부가 스킵되므로, 실기 연동 전 `freefall-qa doctor`로 호환성을 확인합니다. Claude Code 호환 메타데이터는 `.claude-plugin/`을, Codex 플러그인 메타데이터는 `.codex-plugin/plugin.json`을 사용하며, 버전별 변경 내역은 [변경 이력](CHANGELOG.md)에 기록합니다.

## 문의 및 라이선스

버그 제보와 개선 제안은 [GitHub Issues](https://github.com/Team-JHF-Patch/jhf-freefall-qa/issues)로 받습니다.

이 저장소는 [MIT 라이선스](LICENSE)를 따릅니다. 외부 의존성 라이선스, 상표, 저작물과 DRM 경계 고지는 [NOTICE](NOTICE)에서 확인할 수 있습니다.

[release-shield]: https://img.shields.io/github/v/release/Team-JHF-Patch/jhf-freefall-qa?style=flat-square&color=5B5BD6
[release-url]: https://github.com/Team-JHF-Patch/jhf-freefall-qa/releases
[compat-shield]: https://img.shields.io/badge/Claude_Code_%C2%B7_Codex-Agent_Skill-1F2937?style=flat-square
[python-shield]: https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square
[license-shield]: https://img.shields.io/badge/license-MIT-blue?style=flat-square
[license-url]: LICENSE
[repo-url]: https://github.com/Team-JHF-Patch/jhf-freefall-qa
