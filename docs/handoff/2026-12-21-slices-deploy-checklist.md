# 리드 폐지·조각 카드 배포 순서 (2026-12-21, 형 허락 뒤)
커밋: marina aef78a9..cb7a0bb(claude/codex-rooms) · shared main 60d7a71·fa14867·a5bede2 + 브랜치 slice-cards e575ad0(워크트리 ~/IdeaProjects/sumin/.shared-slice-cards)
묶음 리뷰 1회 + 확인 리뷰 1회 — Critical·Important 남은 것 0.

1. marina 플러그인 갱신 + runtimed 재시작(옛 runtimed 는 slice 줄을 버린다). `marina slice` 가 방 안에서 되는지 확인.
2. `~/.claude/settings.json` (백업 .bak-20261221c 먼저):
   - 기존 PreToolUse 배열에 항목 추가: matcher `Agent|SendMessage` → `role-hook limit || true`
   - 기존 PostToolUse 배열에 항목 추가: T3 메모의 calls case 줄(끝 `; true`)
   - `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS` → "0" — 바꾸기 전에 0 인 세션에서 SendMessage 도구가 남는지 확인(없으면 형에게 보고하고 1 유지)
3. shared main: `git checkout -- bin/role-hook skills/team/SKILL.md` (두 파일만 — heavy·cloud 등 남의 미커밋 변경은 건드리지 않음) → `git merge slice-cards` → 워크트리 지움.
4. git 밖: `~/.claude/agents/lead.md` 링크 지움 · `~/.claude/CLAUDE.md` 역할표 lead 행 지움 · `agents-sync` · 메모리 lead-role-and-role-report.md "리드 폐지 12-21".
5. 시험: `cd shared/bin && python3 -m unittest test_role_hook test_role_agents test_role_report`.
6. 켜진 방에만 room-send 한 줄: "리드 폐지 — team 스킬 7절(조각 카드)을 다시 읽고 따라라." env·훅은 방이 다시 떠야 먹는다.
7. T7 실제 확인(qa, 시험 방 하나): 스펙 9절 ①~⑦ + 메모를 워크트리에 Write 할 때 권한 창이 안 뜨는지.

남은 Minor(다음으로): pending 파일 밀림 · 예산 시험 경계 3·4 · code-reviewer 90분 창 · entrypoint usage 의 slice 줄.
