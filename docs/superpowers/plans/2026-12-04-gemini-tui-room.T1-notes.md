# Task 1 인계 메모 (marina_gemini 대화형 방 모듈)

- 파일: `plugin-discord/scripts/marina_gemini.py` — **새 모듈이 아니라 기존 사용량 모듈(rate_windows·images_today, bot 이 import)에 "대화형 방" 절을 덧붙였다**(이름 충돌 — 같은 이름이 SSOT). 위쪽에 `import marina_session as ms` 추가. 테스트 `plugin/tests/test-gemini-tui.sh`(새 파일). DISCORD_MODULES 에는 이미 등록돼 있어 손대지 않음.
- 진입점: `gemini_argv/gemini_env/install_rules`, `boot_check`, `screen_idle/busy`, `input_holds_text`, `type_text`, `brain_root/transcript_of`, `turn_busy/context_percent/inbound_ids`, 상수 `KIND·PANE_BLOCKING·GEMINI_RULES`.
- 가정한 transcript 필드(실측 파일 tail 로 확인): 줄마다 `type`(USER_INPUT·PLANNER_RESPONSE), `status`(DONE …), `created_at`(ISO Z, 초 단위), PLANNER_RESPONSE 에 `input_tokens`·`cache_read_tokens`·`output_tokens`, USER_INPUT `content` 는 `<USER_REQUEST>…` 문자열. 채널 태그가 USER_INPUT content 안에 코덱스와 같은 `<channel source="plugin:discord:discord" chat_id message_id>` 꼴로 들어온다는 건 **가정**(미실측 — 훅/MCP 가 붙으면 e2e 에서 확인).
- 가정한 화면: 입력창은 `────` 두 줄 사이 `> ` 줄, 비었을 때 placeholder 가 있으면 글로 오판할 수 있음(미실측). 바닥 판정은 비지 않은 마지막 3줄에서만 본다(본문 속 지난 문구 오탐 방지).
- `gemini_argv`: 모델은 `--model`, 이어가기 `--conversation`, 첫 글은 `-i "<GEMINI_RULES>\n<first>"`. 이어가기(first 없음)의 규칙 주입은 Task 2·3 의 PreInvocation 훅 몫. `GEMINI_RULES` 의 도구 이름은 일반명(reply·progress·share_file) — agy 가 MCP 도구를 어떤 이름으로 부르는지 실측 뒤 맞출 것.
- `boot_check`: 신뢰 화면에 Enter 정확히 한 번, 끝까지 막혀 있으면 그 문구 반환(코덱스는 ""). 입력창(idle/busy 줄)이 보이면 즉시 "". env `MARINA_GEMINI_BOOT_WAIT`(기본 8초).
- `type_text`: 한 줄 send-keys -l, 여러 줄 paste-buffer(-p) 후 Enter 따로(`MARINA_ENTER_DELAY`). agy 의 붙여넣기 뒤 Enter 삼킴 여부는 미실측.
- 테스트: `bash plugin/tests/test-gemini-tui.sh`, `bash plugin/tests/test-py39-compat.sh` (둘 다 통과). 안 돌린 것: test-gemini-usage·test-discord-boundary·전체 스위트 — marina_gemini 가 marina_session 을 import 하게 됐으니 지휘 쪽에서 한 번 돌릴 것.
