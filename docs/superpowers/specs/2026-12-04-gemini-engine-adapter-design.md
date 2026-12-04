# 마리나 Claude·제미나이 겸용 — 엔진 어댑터 설계

- 날짜: 2026-12-04
- 형 지시: «제미나이가 에이전트 대신하고 채팅방 관제 할 수 있는 구조도 만들자» → «원래 클로드로만 있던 모든 마리나와 에이전트들을 겸용으로 사용 할 수 있게 해달라는거야» → 방식 «엔진 어댑터»
- 상태: 초안(형 검토 대기)

## 1. 목적

마리나의 모든 방(개발 방·채팅/비서 방·지휘 방 `터미널`·역할 방)과 역할 에이전트를 Claude 와 Gemini(agy CLI) 중 어느 엔진으로도 돌릴 수 있게 한다. 방마다 엔진을 고르고, 나중에 바꿀 수 있다. Claude 한도가 차거나 형이 원할 때 같은 방을 제미나이로 이어 간다.

성공 기준:
- `marina session new <p> <task> --engine gemini` 로 만든 방이 Claude 방과 같은 경험을 준다: Discord 글을 받고, 진행 줄·끝 reply·share_file·ask_terminal 을 쓰고, 일하는 중 끼어든 글을 받고, 쉬기·깨우기·재시작·압축이 된다.
- `marina session engine <방> gemini|claude` 로 있는 방의 엔진을 바꾼다(워크트리·채널·owner-decisions.md 는 그대로, 대화는 새로 시작하고 인계 요약을 첫 지시로 넣는다).
- 역할 에이전트(planner·designer·researcher·developer·qa·code-reviewer·lead)는 `shared/agents/engines.json` 한 곳에서 역할마다 엔진을 정한다(이미 code-reviewer·designer 선례).
- 엔진이 claude 인 방·역할은 지금과 동작이 같다(회귀 0).

## 2. 비목표

- 한 대화 안에서 Claude↔Gemini 를 오가며 기록을 옮기는 것(엔진 전환은 새 대화 + 인계 요약).
- 코덱스 방 정리(코덱스 분기는 건드리지 않되, 어댑터에 같이 얹을 수 있는 구조로만 만든다).
- 회사(crabs) 쪽 배포.

## 3. 현황(조사 결과)

Claude 에 묶인 곳은 8묶음이다(근거: researcher 조사, 2026-12-04).

| 묶음 | 지금 | 대표 위치 |
|---|---|---|
| ① 띄우는 명령 | `["claude", --channels, --mcp-config, --settings, --resume …]` 하드코딩, `is_codex` 분기만 있음 | `marina_session.py` `claude_argv`·`chat_argv`·`lobby_argv`·`session_launch`, `plugin/scripts/marina_roles.py` `role_cli`, `marina_chain_runtime.py:148` |
| ② 세션 기록 | `~/.claude/projects/<키>/<sid>.jsonl`, 컨텍스트 %, compact 경계, sid 동기화 | `transcript_path`·`find_transcript`, `marina_discord_bot._ctx_percent`, `marina_discord_usage.context_percent`, `sync_session_id` |
| ③ 화면 판정 | `❯`, `esc to interrupt`, `Compacting conversation`, `❯ 1. Yes`, `ps comm` 이 claude/codex | `plugin/scripts/marina_liveness.py`, `marina_agent_procs.py`, idle·wake |
| ④ Discord 입출력 | 채널 플러그인 `plugin:discord@claude-plugins-official`(`--channels`), wake 가 `<channel …>` 태그로 포장, reply 도구 이름 하드코딩 | `marina_session.py:34·109`, `marina_discord_wake.py:160`; 코덱스는 `marina_codex.DISCORD_TOOLS`·`deliver_missed` 로 우회(선례) |
| ⑤ 훅 | 방별 `settings.json` 에 Stop·SubagentStop·PreToolUse·PostToolUse·UserPromptSubmit·PermissionRequest, 플러그인 `hooks.json` | `write_settings`(`marina_session.py:2347~`), `plugin/hooks/hooks.json`; 코덱스는 `codex-hooks.json` |
| ⑥ 역할 | frontmatter `model: sonnet`·`effort`, `find_role` 이 `.claude/agents` 먼저, 역할 간 SendMessage | `shared/agents/*.md`, `role_cli`, `contract_prompt`; `engines.json`(역할별 엔진, 일부만) |
| ⑦ 압축·슬래시 | `/compact` 를 입력창에 친다, `/model`·`/effort` 안내 | `SLASH_ALLOWED`(`:1591`), `COMPACT_KEEP_TEXT`(`:1994`), `marina_discord_bot.py:4159` |
| ⑧ 부가 호출 | 방 이름 짓기 haiku, `claude auth status` | `suggest_slug`, `marina_discord_bot.py:185` |

agy 쪽(실측·내장 문서 `~/.gemini/antigravity-cli/builtin/skills/agy-customizations/docs`):
- 대화형 TUI(`agy`, `-i <첫 지시>`), `--conversation <id>` 이어가기, `--dangerously-skip-permissions`, `--model`·`--effort`, `--settings <json|파일>`(이번 세션만).
- 훅 `hooks.json`: SessionStart·PreToolUse·PostToolUse·PreInvocation(턴 시작, 글 주입 가능)·PostInvocation·Stop. command 훅만 있다(prompt 훅 없음). 작업공간 `.agents/hooks.json` 또는 전역 `~/.gemini/config/hooks.json`.
- MCP: `agy mcp add`, 전역 `~/.gemini/config/mcp_config.json`, 작업공간 설정.
- 플러그인(Agent Plugins 1.1.0: `hooks.json`+`mcp.json` 묶음), 역할(`agy agents`, `--agent`), 스킬, `AGENTS.md`/`GEMINI.md` 규칙 읽음.
- 대화 기록: `~/.gemini/antigravity-cli/conversations/<id>.db`(sqlite), `agy conversations compact`.

## 4. 설계

### 4.1 엔진 어댑터

`plugin-discord/scripts/marina_engine.py` 를 새로 만들고, 엔진마다 아래 한 벌을 구현한다. 방 기록(sessions.json)에 `engine: "claude" | "gemini"`(없으면 claude)를 둔다.

```
class Engine:
    name: str
    def argv(rec, *, first=None, resume=None) -> list[str]      # ① 띄우기(개발·채팅·로비·역할 방 공통, 방 종류 차이는 rec 로)
    def env(rec) -> dict
    def install(rec) -> None                                     # ④⑤ 방별 MCP·훅·규칙 파일을 워크트리/상태 폴더에 씀
    def conversation_id(rec) -> str | None                       # ② sid
    def context_percent(rec) -> int | None                       # ②
    def screen_state(pane_text) -> "idle"|"busy"|"prompt"|"compacting"|"unknown"   # ③
    def proc_names -> set[str]                                   # ③ liveness 의 ps comm
    def deliver(rec, text) -> None                               # ④ Discord 글을 방에 넣기
    def compact(rec) -> None                                     # ⑦
    def slash_supported -> set[str]                              # ⑦
```

- `ClaudeEngine` 은 지금 코드를 그대로 옮겨 담는다(동작 변화 없음 — 옮기기만 하는 커밋을 먼저 따로).
- `GeminiEngine` 은 아래 4.2~4.6.
- 호출하는 쪽(`session_launch`·idle·wake·liveness·status·bot)은 `engine_of(rec)` 로 받아 쓴다. 흩어진 `is_codex` 분기는 이번에 건드리지 않는다(코덱스는 나중에 `CodexEngine` 으로 옮길 수 있게 자리만).

### 4.2 띄우기(①)

`agy --dangerously-skip-permissions --model <방 모델> [-i <첫 지시> | --conversation <id>]` 를 tmux 안에서. 방 지침(CHANNEL_RULES 등)은 `--append-system-prompt` 대신 방 상태 폴더의 규칙 파일(`GEMINI.md`)로 넣고, 작업공간 규칙으로 읽히게 `--add-dir`/작업공간 `.agents/` 중 실측으로 되는 쪽을 쓴다(4.8 확인 항목). 지금 kind "gemini"(헤드리스) 방은 `engine: gemini` 대화형 방으로 바꾸고 handle_room 은 지운다.

### 4.3 Discord 입출력(④)

Claude 채널 플러그인은 agy 에 없다. 코덱스 선례를 따른다.
- 받기: 봇(bot.ts)이 그 방 채널 글을 받으면 wake 가 `deliver` 로 tmux 입력창에 넣는다(쉬는 중이면 띄우면서 첫 지시로). 일하는 중이면 끼어들기 입력(대화형 TUI 가 받는 방식은 실측, 안 되면 대기열 → Stop 훅에서 넘김).
- 보내기: marina MCP 서버에 `reply`·`fetch_messages`·`react` 를 이미 코덱스용(`DISCORD_TOOLS`)으로 있는 것을 쓰게 등록한다. 규칙 글의 도구 이름은 엔진별로 바꿔 끼운다(하드코딩 `mcp__plugin_discord_discord__reply` 제거).

### 4.4 훅(⑤)

| Claude 훅 | Gemini 대응 |
|---|---|
| PreToolUse(rm 가드·heavy·권한 기록 등) | PreToolUse(도구 이름 매핑: Bash→`run_command` 등 — 실측 표) |
| PostToolUse | PostToolUse |
| UserPromptSubmit(컨텍스트 % 안내 등) | PreInvocation(`injectSteps`) |
| Stop·SubagentStop(끝 보고 확인·대기열 넘김) | Stop |
| SessionStart(압축 뒤 복구 글) | SessionStart |
| PermissionRequest | 없음 — `--dangerously-skip-permissions` 라 안 뜬다 |
| prompt 훅 | 없음 — command 훅으로 바꾸거나 뺀다 |

훅 스크립트는 같은 파일을 쓰고 입력 JSON 차이만 얇은 번역기(`marina_hook_gemini.py`)가 맞춘다.

### 4.5 세션 기록·상태·압축(②③⑦)

- 대화 id: 띄운 직후 conversations 폴더의 새 `.db`(mtime + cwd)로 잡거나 SessionStart 훅 입력의 conversationId 를 기록한다(훅 쪽이 확실하면 그걸로).
- 컨텍스트 %: agy 가 내주면 그걸, 없으면 표시하지 않는다(`None` → 상태 줄에 안 씀). 자동 압축(keep_tick)은 % 가 없으면 끄고 agy 자체 압축에 맡긴다.
- 화면 판정: agy TUI 의 입력창·바쁨 표시를 실측해 정규식 표를 만든다.
- 압축: TUI 슬래시 명령이 있으면 그걸, 없으면 `agy conversations compact`.
- `/model`·`/effort` 안내는 엔진의 `slash_supported` 에 있을 때만.

### 4.6 역할 에이전트(⑥)

- `shared/agents/engines.json` 에 모든 역할 줄을 두고 기본값은 지금과 같게(code-reviewer·designer 만 gemini).
- 엔진이 gemini 인 역할은 지금처럼 `shared/bin/gemini-run` 으로 돌린다(Claude 방이 부를 때). 제미나이 방이 역할을 부를 때는 agy `--agent`(agy 역할 파일)로 — 정본 `shared/agents/*.md` 에서 agy 역할 파일을 만들어 내는 변환 한 개(`shared/bin/agents-sync`)를 둔다. 정본은 하나(SSOT).
- 역할 방(reviewer 자동 리뷰)은 `role_cli` 가 엔진을 받아 띄운다.

### 4.7 부가 호출(⑧)

- 방 이름 짓기: 엔진 무관하게 지금대로(haiku) 두되, 실패하면 `agy -p` 로 대체.
- 로그인 확인: 엔진별(`agy usage` 로 대체).

### 4.8 1단계에서 실측으로 정할 것

1. agy TUI 입력창·바쁨·완료 화면 문자열, 일하는 중 tmux 입력이 끼어드는지.
2. 방별 규칙·MCP·훅을 어디에 두면 읽히는지(작업공간 `.agents/` vs `--settings` vs 전역) — 전역 `~/.gemini/config` 는 다른 방과 섞이므로 마지막 수단.
3. 훅 입력의 conversationId·도구 이름.
4. 컨텍스트 사용량을 얻을 길.
5. MCP 도구가 대화형에서 바로 불리는지(승인 창 없이).

### 4.9 실측 결과(2026-12-04, agy 1.5.22, tmux 160x45)

| 항목 | 결과 |
|---|---|
| 첫 실행 | 색 고르기 → 약관(형 동의, 데이터 수집 끔) → **폴더마다 "Do you trust the contents of this project?"** — 방 워크트리마다 처음 한 번 뜬다. 막는 화면 목록에 넣고 Enter(기본 Yes) 로 넘긴다(코덱스 `PANE_BLOCKING` 처럼) |
| 쉼 | 바닥 줄 왼쪽 `? for shortcuts` |
| 바쁨 | 바닥 줄 왼쪽 `esc to cancel`, 본문 `⣯  Generating...`·`Running command...`·`Working...` |
| 입력창 | `────` 사이의 `> ` 줄 |
| 바쁠 때 입력 | 대기열에 들어간다(`▸ <글> (alt+m to send immediately)`, 바닥 `Press up to edit queued messages`) → 턴 끝나면 이어서 처리. Claude 와 같음 |
| 규칙 | 작업공간 `GEMINI.md` 를 읽는다(규칙 따름 확인) |
| 훅 | 작업공간 `.agents/hooks.json` 이 먹는다. SessionStart 는 첫 글 때. 입력 JSON 에 `conversationId`·`transcriptPath`(`~/.gemini/antigravity-cli/brain/<id>/.system_generated/logs/transcript_full.jsonl`)·`lastUserInput`. PreToolUse 는 `{"decision": …}` 필수(`{}` 는 거부로 처리됨). **tmux 환경 변수가 훅까지 내려간다**(방 식별 가능) |
| 기록 | transcript_full.jsonl 줄마다 `input_tokens`·`cache_read_tokens`·`output_tokens` → 컨텍스트 % 계산 가능 |
| 압축 | TUI `/compact` 있음. `/model` 등 슬래시 51개+ |
| 모드 | 바닥 오른쪽 `auto · Gemini 4 Neon · high`. `--dangerously-skip-permissions` 로도 표시는 auto |
| MCP | 작업공간 단위 MCP 파일은 없다(전역 `~/.gemini/config/mcp_config.json` 또는 플러그인). → **전역 플러그인 `marina` 하나**(mcp_config.json+hooks.json)를 깔고, 방 구분은 tmux 가 넘기는 환경 변수(DISCORD_STATE_DIR 등)로 한다. 방 밖 agy 실행(gemini-run·그림)에서는 환경 변수가 없으니 MCP·훅이 아무것도 안 한다 |

### 4.10 설계 조정(실측 뒤)

- 어댑터는 "Claude 코드를 옮기기"가 아니라 **코덱스 방이 이미 가진 비-Claude 경로를 일반화**한다: `marina_codex.py` 가 가진 함수 묶음(argv·env·boot_check·turn_busy·type_text·input_holds_text·discord_tool·inbound_ids 등)을 프로토콜로 보고 `marina_gemini.py` 가 같은 이름으로 구현한다. 흩어진 `is_codex(rec)` 분기(약 140곳) 중 "비-Claude TUI 방" 뜻인 곳은 `agent_mod(rec)`(codex/gemini 모듈 또는 None=Claude)로 바꾼다. Claude 경로는 그대로 둔다 — 회귀 위험이 제일 작다.
- Discord 도구는 코덱스의 `DISCORD_TOOLS`(marina MCP `mcp-chat`)를 그대로 쓴다.

## 5. 단계

1. **어댑터 뼈대 + ClaudeEngine 옮기기**(동작 변화 0, 전 테스트 통과).
2. **실측 스파이크**(4.8) — 결과를 이 문서에 표로 붙인다.
3. **GeminiEngine 개발 방** — 띄우기·Discord 받기/보내기·진행 줄·쉬기/깨우기·재시작. 가짜 agy 로 테스트 + 진짜 방 한 개 e2e.
4. **훅 번역·압축·상태** 붙이기.
5. **채팅/비서 방·지휘 방·역할 방** 에 engine 인자.
6. **엔진 전환 명령**(`marina session engine`) + 인계 요약.
7. **역할 engines.json 전 역할 + agents-sync**.
8. 통합 리뷰(code-reviewer) → 형 검토 → 배포(형 허락).

## 6. 검증

- 단위: 엔진별 argv·deliver·screen_state·훅 번역(가짜 agy, 격리 harness).
- 회귀: 기존 plugin/tests 전부(Claude 방 동작 동일). 지금의 test-gemini-room 은 대화형 방 테스트로 바꾼다.
- e2e: 진짜 제미나이 개발 방 하나에서 형 글 → 진행 줄 → 끝 reply → 쉬기 → 새 글로 깨우기 → 재시작 → 압축.

## 7. 위험

- agy TUI 화면 문자열이 업데이트로 바뀌면 판정이 깨진다 → 판정 실패는 "unknown" 으로 두고 진행 막지 않음, 깨지면 #상태에 표시.
- 제미나이 계정 제재 위험은 형이 감수(2026-12-04).
- 제미나이 한도는 모든 제미나이 방·그림(앱 아님 agy)이 나눠 쓴다 → `agy usage` 를 #상태에 같이 띄운다.
