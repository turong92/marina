# 멘션 봇(@클로드·@코덱스·@제미나이) 1단계 설계

형(2026-12-03): 각 LLM 을 Discord 봇으로 두고 멘션으로 부른다. 하나 부르면 골라 시키기, 여럿 부르면 병렬·교차 확인.

## 결정 (형 승인)
- 듣기: 마리나 봇 옆 프로세스 하나가 세 봇 토큰으로 로그인, **자기가 멘션된 글만** 받는다(봇 글도 멘션됐을 때만).
- 답하기: 멘션마다 그 LLM 을 한 번 돌려(claude -p · codex exec · agy -p) 그 봇 이름으로 **스레드에** 단다. 채널 글이면 그 글에서 스레드를 연다.
- 기억: 스레드 × LLM 마다 대화 하나를 이어 쓴다(resume). 스레드 지난 글(다른 봇 답 포함)을 프롬프트에 넣는다.
- 읽는 곳: 채널이 방이면 그 방 워크트리, 아니면 그 카테고리의 프로젝트 루트. 어디에도 안 걸리면 답하지 않는다.
- **1단계는 읽기 전용**: 조사·리뷰·의견만. 수정·커밋은 방이 한다.
  - claude: `--tools Read,Grep,Glob,WebSearch,WebFetch`
  - codex: `exec --sandbox read-only`
  - agy: `MARINA_AGY_READONLY=1` + `~/.gemini/config/hooks.json` 의 `shared/bin/agy-readonly-hook`(읽기 도구·읽기 명령만 허용, 실측)
- 핑퐁: **형(사람) 말 한 번에 봇→봇 멘션 10번**, 사람이 다시 말하면 리셋. 넘으면 멈추고 "계속할까?" 한 줄. 허브 없음(아무 봇이나 서로 부른다). 근거: OpenAI Agents SDK max_turns 10, OpenClaw bot-loop-protection, AutoGen MaxMessageTermination.
- 비서·채팅 방(`profile: chat`, 기본 chat)은 제외 — 메일·일정이 섞인 스레드가 다른 LLM 으로 넘어가지 않게.
- 개발 방 채널에서 **다른 봇만 멘션한 글은 방 세션이 받지 않는다**(UserPromptSubmit 훅이 막음) — 안 그러면 방 클로드와 멘션 봇이 같이 답한다.

## 조각
- `plugin-discord/scripts/marina_mention.py` — 판단 전부(대상 방·예산·기록·실행·게시·훅 gate).
- `plugin-discord/scripts/marina-discord-bot/mention.ts` — 세 봇 로그인, 멘션 글을 `marina_mention.py handle` 로 넘김. 마리나 봇 데몬이 같이 띄운다(토큰 파일이 있을 때만).
- 토큰: `~/.claude/channels/discord-token-{claude,codex,gemini}.env`. 봇 id 는 로그인 때 `~/.marina/mention-bots.json` 에 적는다(gate 가 읽음).
- 기록: `~/.marina/mention-state.json`(스레드별 hops·대화 id).

## 비목표(2단계)
- 한 봇에게 수정 작업 맡기기(🔒 잠금·워크트리), 코덱스 방 세션의 gate, 비서 방 참여.

## 검증
- 단위: 대상 방 판정·예산 리셋/상한·gate 판정·프롬프트 구성·게시(가짜 Discord).
- 실측: 개발 방에서 @제미나이 → 스레드 답, 셋 동시 멘션, 봇→봇 교차, 방 세션이 안 받는지.
