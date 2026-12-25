# 타깃 유형별 스캐폴딩 프리셋 매트릭스

`freefall-qa inspect-target`과 `freefall-qa scaffold`가 사용하는 프리셋 선택 기준입니다.

| 타깃 유형 / 엔진 힌트 | 권장 프리셋 | `capture.mode` | `frida.enabled` | 주요 Frida 가드 | 기본 `text.decoder` | 어댑터 필요 여부 | 주의사항 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 구형 Direct3D 9 / D3D8 / DirectDraw + DirectInput | `legacy_d3d9_dinput` | `auto` | `true` | `cursor_guard`, `popup_guard`, `dinput_hook`, `win32_key_hook`, `d3d9_capture` | `cp949` (커스텀 맵은 `glyph_registry`) | 권장 (`with_adapter=true`) | `PrintWindow` 암전 시 렌더 루프에서 `triggerPendingFrameCapture` 연결 필요. 루트 프록시 DLL이 있으면 프롤로그 `+6` 오프셋으로 공존합니다. |
| Unity / Unreal / Godot / DX11+ / OpenGL / Vulkan | `modern_dx11_unity` | `printwindow` | `true` | `cursor_guard`, `win32_key_hook` | `utf8` | 선택 (`false`) | 대부분 `PrintWindow(PW_RENDERFULLCONTENT)`로 캡처됩니다. 엔진별 UI 프레임워크에 따라 입력 경로를 확인합니다. |
| RPG Maker (MV/MZ/RGSS) / Ren'Py / Electron | `modern_dx11_unity` | `printwindow` | `true` | `cursor_guard`, `win32_key_hook` | `utf8` | 선택 (`false`) | 창 크기와 DPI 배율이 맞는지 `probe-window`로 확인합니다. |
| 일반 Win32 GUI 앱 / 도구 | `win32_gui_light` | `printwindow` | `false` | 없음 (`PostMessageA` 폴백) | `utf8` | 불필요 (`false`) | Frida 주입 없이 가장 가볍게 동작합니다. |
| 안티치트 시그니처 감지 타깃 (`EasyAntiCheat`, `BattlEye`, `Vanguard`, `GameGuard` 등) | `frida_blocked_anticheat` | `printwindow` | `false` | **강제 비활성** | `utf8` | 금지 (`false`) | 안티치트·DRM 우회는 지원하지 않습니다. 테스트 권한이 있는 격리·비보호 빌드에서만 계측을 고려합니다. |

## 오버라이드 원칙

- `--preset <name>`으로 자동 추천을 명시적으로 바꿀 수 있습니다. 단, 안티치트가 감지된 타깃에서 Frida 활성 프리셋을 지정하면 `ERR_FFQA_ANTICHEAT_BLOCKED`로 거부됩니다.
- `--decoder`로 `utf8`, `cp949`, `cp950`, `shift_jis`, `glyph_registry` 중 하나를 지정할 수 있습니다.
- `frida.extra_config`에 적는 타이틀 전용 RVA/오프셋은 개인 로컬 작업본에만 두고 공유 저장소에는 `0`으로 유지합니다.
