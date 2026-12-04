# T2 인계 메모 — 전역 agy 플러그인 marina (MCP·훅)

- 파일: `plugin-gemini/{plugin.json,mcp_config.json,hooks.json,bin/marina-agy}` (번들), `plugin-discord/scripts/marina_gemini_hook.py` (본체, DISCORD_MODULES 등록), `marina_session.py` (CLI `hook-gemini <event>` · `mcp-chat-gemini`), `plugin/tests/test-gemini-hooks.sh`.
- 진입점: agy 훅/MCP -> `bin/marina-agy`(sh) -> `~/.marina/bin/marina-session-hook` -> `marina_session.py` -> `marina_gemini_hook.main/mcp`. 입구는 DISCORD_STATE_DIR 이 없으면 파이썬을 안 띄우고 기본값(PreToolUse/Stop=`{"decision":"allow"}`, 나머지 `{}`)만 낸다.
- 테스트: `bash plugin/tests/test-gemini-hooks.sh` (+ test-gemini-tui · test-gemini-usage · test-py39-compat 통과).
- test-discord-boundary 는 실패하나 내 변경과 무관(기존): `marina_discord_bot.py:631 import marina_resources` (c0507cb 에서 들어옴). 새 모듈은 경계 위반 없음.
- mcp_config 는 `${PLUGIN_ROOT}` 로 번들 스크립트를 부른다($HOME 은 확장 안 돼 validate 경고). `agy plugin validate plugin-gemini` 통과(logo 노트만).
- 설치 코드 `marina_gemini_hook.install_plugin()` 은 작성만 — 부르는 곳이 없고 `MARINA_AGY_PLUGIN_INSTALL=1` 이 아니면 아무것도 안 한다. 배포 때 marina 설치·업데이트 경로(marina_update 계열)에서 부르도록 잇는 것은 형 허락 후. 이 맥에 `agy plugin install`·~/.gemini 변경·캐시 설치·데몬 재시작은 하지 않았다.
- 조심: PreToolUse 에 빈 출력은 거부로 처리되므로 어떤 실패에도 allow JSON 을 낸다. PreInvocation 규칙 주입은 대화 ID 를 상태 폴더 `gemini-rules-injected` 에 적어 대화당 1회. agy 의 `--dangerously-skip-permissions` 와 훅 deny 의 상호작용은 실기 미확인.
