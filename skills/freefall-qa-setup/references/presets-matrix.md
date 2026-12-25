# 타깃 유형별 스캐폴딩 프리셋 매트릭스

`freefall-qa inspect-target`과 `freefall-qa scaffold`가 프리셋을 고를 때 쓰는 기준표입니다.

| 타깃 유형 / 엔진 힌트 | 권장 프리셋 | 검증 수준 | `capture.mode` | `frida.enabled` | 주요 Frida 가드 | 기본 `text.decoder` | 어댑터 권장 | 비고 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 구형 Direct3D 9 / D3D8 / DirectDraw + DirectInput | `legacy_d3d9_dinput` | D3D9+DirectInput8 실기 검증됨 / D3D8, DirectDraw 미검증 | `auto` | `true` | `cursor_guard`, `popup_guard`, `dinput_hook`, `win32_key_hook`, `d3d9_capture` | `cp949` (커스텀 맵은 `glyph_registry`) | 권장 (`with_adapter=true`) | D3D9와 DirectInput8 조합에서 백버퍼 캡처, 상대 리센터링 마우스, 키보드 주입을 실기 확인했습니다. D3D8과 DirectDraw는 프리셋 후보이며 타깃별 검증이 필요합니다. 루트 프록시 DLL이 있으면 프롤로그 `+6` 오프셋으로 공존합니다. |
| Unity / Unreal / Godot / DX11+ / OpenGL / Vulkan | `modern_dx11_unity` | Unity 캡처 부분 확인 / 입력과 타 엔진 확장 필요 | `printwindow` | `true` | `cursor_guard`, `win32_key_hook` | `utf8` | 선택 (`false`) | Unity 타깃에서 `PrintWindow(PW_RENDERFULLCONTENT)` 캡처는 확인됐으나 백그라운드 `PostMessageA` 입력이 반응하지 않은 사례가 있어 엔진과 UI별 입력 경로 검증과 어댑터 확장이 필요합니다. |
| RPG Maker (MV/MZ/RGSS) / Ren'Py / Electron | `modern_dx11_unity` | 초기 스캐폴딩 / 미검증 | `printwindow` | `true` | `cursor_guard`, `win32_key_hook` | `utf8` | 선택 (`false`) | `probe-window`로 창 크기와 DPI 배율을 먼저 확인합니다. |
| 일반 Win32 GUI 앱 / 도구 | `win32_gui_light` | 초기 스캐폴딩 / 미검증 | `printwindow` | `false` | 없음 (`PostMessageA` 폴백) | `utf8` | 불필요 (`false`) | Frida 주입 없이 가장 가볍게 동작합니다. |
| 안티치트 시그니처 감지 타깃 (`EasyAntiCheat`, `BattlEye`, `Vanguard`, `GameGuard` 등) | `frida_blocked_anticheat` | 지원 제한 | `printwindow` | `false` | 강제 비활성 | `utf8` | 금지 (`false`) | 안티치트와 DRM 우회는 지원하지 않습니다. 테스트 권한이 있는 격리, 비보호 빌드에서만 계측을 고려합니다. |

## 오버라이드 원칙

- `--preset <name>`으로 자동 추천을 명시적으로 바꿀 수 있습니다. 단, 안티치트가 감지된 타깃에서 Frida 활성 프리셋을 지정하면 `ERR_FFQA_ANTICHEAT_BLOCKED`로 거부됩니다.
- 안티치트 시그니처 감지는 파일명과 디렉터리 휴리스틱 기반이라 모든 상용 또는 커스텀 보호 솔루션을 탐지하지 못할 수 있습니다.
- `--decoder`로 `utf8`, `cp949`, `cp950`, `shift_jis`, `glyph_registry` 중 하나를 지정할 수 있습니다.
- `frida.extra_config`에 적는 타이틀 전용 RVA와 오프셋은 개인 로컬 작업본에만 두고 공유 저장소에는 `0`으로 유지합니다.
