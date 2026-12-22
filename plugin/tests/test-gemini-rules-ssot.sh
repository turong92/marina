#!/usr/bin/env bash
# 제미나이 방 Discord 규칙은 클로드 규칙 한 벌(channel_rules)에서 파생한다(형 2026-12-05 "상위 7개+훅" — 축소판 복사본 폐지).
# 클로드 규칙에 있는 절차(ask_terminal·형 지시 기록·버튼/슬래시·먼저 직접 돌리기)가 제미나이에도 있고,
# 클로드 전용 도구 이름(AskUserQuestion·Skill 도구·discord reply 도구)은 제미나이 쪽 말로 바뀌어야 한다.
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
PYTHONPATH="$DSCRIPTS:$DSCRIPTS/../../plugin/scripts" python3 - <<'PY'
import sys, marina_session as ms, marina_gemini as mg
fails = []
def check(c, m):
    if not c: fails.append(m)
check(ms.CHANNEL_RULES == ms.channel_rules("claude"), "클로드 규칙 = channel_rules('claude')")
g = ms.channel_rules("gemini")
check(mg.GEMINI_RULES == g, "제미나이 규칙 = channel_rules('gemini')")
for must in ("ask_terminal", "owner-decisions.md", "[Discord 슬래시]", "[Discord 추천 버튼]", "명령은 먼저 직접",
             "share_file", "progress", "room-send", "reply_to", "열어볼 주소를 보낸다"):
    check(must in g, f"제미나이 규칙에 '{must}'")
for claude_only in ("AskUserQuestion", "Skill 도구", "discord reply 도구"):
    check(claude_only not in g, f"제미나이 규칙에 클로드 전용 '{claude_only}' 없음")
check("marina MCP" in g and "<channel" in g, "제미나이: marina MCP reply·<channel> 태그 안내")
check("번호 목록" in g and "(추천)" in g, "제미나이: 선택지 질문은 번호 목록으로")
check("쉬는 중에 다시 보내" not in g and "마리나가 처리한다" in g, "제미나이: /compact 류는 마리나가 처리(다시 보내 달라고 안 함)")
for claude_must in ("AskUserQuestion", "Skill 도구", "discord reply 도구"):
    check(claude_must in ms.CHANNEL_RULES, f"클로드 규칙은 그대로 '{claude_must}'")
import marina_codex as mc
for name, rules in (("클로드", ms.CHANNEL_RULES), ("제미나이", g), ("코덱스", mc.CODEX_RULES)):
    check(rules.count("marina code story") == 1, f"{name} 방 규칙에 코드 설명 남기기 한 줄")
try:
    ms.channel_rules("nope"); fails.append("모르는 엔진은 오류")
except ValueError:
    pass
if fails:
    print("FAIL:\n  " + "\n  ".join(fails)); sys.exit(1)
PY
echo "PASS test-gemini-rules-ssot"
