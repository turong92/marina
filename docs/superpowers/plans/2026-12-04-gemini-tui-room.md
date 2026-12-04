# 제미나이 대화형 방(1차) 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:subagent-driven-development 또는 executing-plans. 체크박스(`- [ ]`)로 진행 표시.

**Goal:** `marina session new <p> <task> --gemini` 로 만든 방이 tmux 안 agy 대화형으로 돌아 Claude·코덱스 방처럼 Discord 글을 받고 답하고, 쉬기·깨우기·재시작·압축이 된다.

**Architecture:** 코덱스 방의 비-Claude 경로(`plugin-discord/scripts/marina_codex.py`)를 프로토콜로 삼아 `marina_gemini.py` 가 같은 함수 이름으로 구현하고, `is_codex(rec)` 분기 중 "비-Claude TUI 방" 뜻인 곳을 `agent_mod(rec)` 로 바꾼다. Discord 입출력은 marina MCP `mcp-chat`(코덱스 `DISCORD_TOOLS`)를 agy 전역 플러그인으로 붙인다.

**Tech Stack:** Python 3.9 호환(데몬이 3.9 — PEP 604 `X | None` 를 런타임 평가 위치에 쓰지 말 것), bash 테스트(`plugin/tests/*.sh`, `lib/harness.sh` 필수), tmux, agy 1.5.22.

**Spec:** `docs/superpowers/specs/2026-12-04-gemini-engine-adapter-design.md` (특히 4.9 실측 표·4.10 조정)

## Global Constraints

- Claude 방 동작은 바뀌지 않는다(기존 plugin/tests 전부 통과).
- 코덱스 방 동작도 바뀌지 않는다.
- 테스트는 실제 `~/.marina`·`~/.claude`·`~/.gemini` 를 건드리지 않는다(harness 격리 + `GEMINI_CLI_HOME` 같은 대체 경로는 모듈 상수로 빼서 env 로 덮는다).
- 데몬 python3.9 호환(`test-py39-compat`).
- 커밋은 작업 단위로 하되 push·배포 금지(형 허락).
- 파일은 Write·Edit 로, rm 은 `"${VAR:?}"`.

## Review Focus

1. 기존 kind "gemini" 헤드리스 방(pixel-game/gemini, 채널 1578346727964938350)이 새 코드에서 tmux 방으로 자연스럽게 넘어가는가(기록에 tmux·stateDir 없음 → 처음 깨울 때 만들어 줌).
2. 폴더 신뢰 화면("Do you trust the contents of this project?")에서 방이 멈추지 않는가.
3. 방 밖 agy 실행(gemini-run·gemini-image·멘션 봇 `agy -p`)이 전역 marina 플러그인 때문에 바뀌지 않는가(환경 변수 없으면 MCP·훅 무동작).
4. `start --all`·`restart --all`·리퍼·idle 이 제미나이 방을 Claude 로 착각하지 않는가(앞선 리뷰 치명 — sessions 를 도는 루프 전부).
5. 바쁠 때 넣은 글이 대기열로 들어가 사라지지 않는가.

---

### Task 1: `marina_gemini.py` — 띄우기·화면·기록

**Files:**
- Create: `plugin-discord/scripts/marina_gemini.py`
- Test: `plugin/tests/test-gemini-tui.sh` (python 블록으로 단위 확인)

**Interfaces (Produces — 코덱스와 같은 이름·시그니처):**
- `KIND = "gemini"`
- `gemini_argv(rec, resume=False, first="") -> list[str]`: `["agy", "--dangerously-skip-permissions", *(["--conversation", sid] if resume and sid else []), *([ "-i", first ] if first else [])]` (모델은 `rec.get("model")` 있으면 `--model`)
- `gemini_env(sdir) -> dict`: 코덱스 `_mcp_env(sdir)` 와 같은 키(DISCORD_STATE_DIR 등) — 전역 플러그인의 MCP·훅이 이걸로 방을 안다
- `install_rules(rec) -> None`: 워크트리에 `GEMINI.md` 를 쓰지 않는다(레포 오염). 대신 방 규칙을 첫 지시(`-i`) 앞에 붙이고, 이어가기(resume)에서는 SessionStart 훅이 PreInvocation `injectSteps` 로 넣는다(Task 3).
- `PANE_BLOCKING = ("Do you trust the contents of this project?", "Choose your color scheme", "Terms of Service")`
- `boot_check(tmux, timeout=None) -> str`: 신뢰 화면이면 Enter 한 번 보내고 다시 본다. 색·약관 화면이면 그 문구 반환(사람 몫).
- `screen_idle(screen) -> bool`: 바닥 줄에 `? for shortcuts`
- `screen_busy(screen) -> bool`: 바닥 줄에 `esc to cancel`
- `input_holds_text(screen) -> bool`: 마지막 `────` 사이 `> ` 줄에 글이 있으면 참
- `type_text(tmux, text)`: `send-keys -l` + Enter (코덱스와 같은 방식, 여러 줄은 붙여넣기 버퍼)
- `brain_root() -> Path` (env `MARINA_AGY_BRAIN` 로 덮기, 기본 `~/.gemini/antigravity-cli/brain`)
- `transcript_of(rec) -> Path|None`: `brain_root()/<sessionId>/.system_generated/logs/transcript_full.jsonl`
- `turn_busy(transcript, now=None, after=0.0) -> bool`: 마지막 줄 status 가 DONE 이 아니거나 마지막이 USER_INPUT 이면 바쁨(오래된 것은 BUSY_STALE_S 로 끊기)
- `context_percent(transcript, window=1_000_000) -> int|None`: 마지막 PLANNER_RESPONSE 의 `input_tokens + cache_read_tokens` / window
- `inbound_ids(transcript, channel) -> list[str]`: USER_INPUT 내용에서 `message_id="…"` 추출(코덱스와 같은 포장 규칙 재사용)

- [ ] Step 1: 실측 화면 조각(spec 4.9)으로 픽스처를 만들고 `screen_idle/busy/input_holds_text`·`gemini_argv`·`context_percent`·`turn_busy` 테스트를 쓴다 → 실패 확인
- [ ] Step 2: 구현 → 통과
- [ ] Step 3: 커밋 `feat(gemini): 대화형 agy 방 모듈 — 띄우기·화면 판정·기록 읽기`

### Task 2: 전역 agy 플러그인 `marina`(MCP·훅)

**Files:**
- Create: `plugin-gemini/` (플러그인 루트: `plugin.json`(Agent Plugins 1.1.0 manifest — `agy plugin validate` 로 형식 확인), `mcp_config.json`, `hooks.json`)
- Create: `plugin-discord/scripts/marina_gemini_hook.py`
- Modify: 설치 경로 — `marina` 설치·업데이트 때 `agy plugin install <경로>`(이미 있으면 건너뜀). 실제 설치는 배포 때(형 허락).

**Interfaces:**
- MCP: 코덱스와 같은 `mcp-chat` 진입점(`ms._hook_entry(fast=True)` + `mcp-chat`). env 에 DISCORD_STATE_DIR 이 없으면 도구 목록을 비워 돌려준다(방 밖 무동작).
- 훅(모두 env 없으면 `{"decision":"allow"}`/빈 출력으로 즉시 끝):
  - SessionStart → 방 기록의 `sessionId` 를 `conversationId` 로 맞춘다(코덱스 `hook_start` 대응)
  - PreInvocation → 첫 호출(invocationNum 0)이고 resume 이면 방 규칙을 `injectSteps` 로
  - Stop → 턴 끝 처리(코덱스의 턴 끝과 같은 일: 대기열 넘김·idle 표시)
  - PreToolUse → `{"decision":"allow"}` 기본, rm 가드는 Claude 쪽 규칙과 같게(맨 변수 rm 은 deny + 이유)

- [ ] Step 1: 훅 입력 픽스처(spec 4.9 의 실제 JSON 모양)로 테스트 → 실패
- [ ] Step 2: 구현 → 통과, `agy plugin validate plugin-gemini` 통과
- [ ] Step 3: 커밋

### Task 3: 분기 일반화 — `agent_mod(rec)`

**Files:** `marina_session.py`, `marina_discord_wake.py`, `marina_discord_idle.py`, `marina_discord_bot.py`, `marina_mention.py`, `plugin/scripts/marina_agent_events.py`, `plugin/scripts/marina_liveness.py`(ps comm 에 `agy` 추가)

**Interfaces:**
- `marina_session.agent_mod(rec) -> module|None`: codex → `marina_codex`, gemini → `marina_gemini`, 그 밖 None(Claude).
- `is_codex(rec)` 분기를 하나씩 보고 (a) 비-Claude TUI 공통이면 `agent_mod(rec)` 로 바꿔 모듈 함수를 부르고 (b) 코덱스 고유(계정 b·CODEX_HOME·rate limit 등)면 그대로 둔다. 바꾼 곳 목록을 진행 문서에 남긴다.
- `is_gemini(rec)` 의 "tmux 없음" 뜻을 없앤다: `_cmd_new_gemini` 는 코덱스 `_cmd_new_codex` 와 같은 흐름(상태 폴더·tmux·첫 안내)으로 바꾸고, cmd_start·restart·attach·stop·_hook_target 이 제미나이 방을 tmux 방으로 다룬다.
- 기존 헤드리스 기록(tmux·stateDir 없음)은 처음 start/wake 때 상태 폴더를 만들어 채운다.
- `marina_mention.handle_room`(헤드리스) 경로는 지운다. 그 채널 글은 일반 wake 경로로 들어온다(봇 명의: 답은 제미나이 봇 토큰 — 방 기록 `botToken` 키로 `discord_tool` 이 고른다).

- [ ] Step 1: `plugin/tests/test-gemini-room.sh` 를 TUI 방 기준으로 다시 쓴다(가짜 `agy` 스크립트가 화면 흉내: 쉼/바쁨 줄 출력) — 만들기·start·wake 전달·start --all 이 claude 를 안 띄움·stop → 실패 확인
- [ ] Step 2: 분기 교체 → 통과
- [ ] Step 3: 전체 plugin/tests 한 번(끝에) — Claude·코덱스 회귀 0
- [ ] Step 4: 커밋

### Task 4: 실제 e2e (qa)

- [ ] 형 맥에서 시험 방 하나(`marina session new marina gemini-tui-e2e --gemini`)를 만들어: 글 → 진행 줄 → 끝 reply → 쉬기 → 새 글로 깨우기 → 바쁠 때 글(대기열) → `/compact` → 재시작. 증거(채널 글 ID·화면 캡처) 남기고 방 정리.
- 이 단계는 전역 플러그인 설치(Task 2)가 필요 → 형 허락 받은 뒤.

---

## 2차 계획(따로): 채팅/비서 방·로비·지휘 방 engine 인자, 역할 방 `role_cli` 엔진, `marina session engine <방> gemini|claude`(인계 요약), `engines.json` 전 역할 + `shared/bin/agents-sync`(정본 → agy `--agent` 역할 파일).
