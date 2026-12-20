#!/usr/bin/env bash
# (실사용 2026-11-23 story-chat qwen) 방 화면 오른쪽에 diff 패널이 열려 있으면 줄마다 '│<패널 글자>' 가 붙는다.
#  '❯ 1. Yes      │Run git add …' 라 평범한 Yes/No 창으로 못 알아봐 버튼 없이 카드만 올라갔다 — 형은 누를 게 없었다.
#  - 패널 칸은 떼고 본다: 버튼이 달리고, 제목에 패널 글자가 안 나온다 · 왼쪽에 한글(두 칸 글자)이 있어도 같은 칸으로 잘린다
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/session_fixture.sh"
start_fake_discord
fail() { echo "FAIL: $*"; exit 1; }
msess new proj feat/a --no-start >/dev/null 2>&1 || fail "new"

PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - "$FD" "$MARINA_HOME" <<'PY'
import json, subprocess, sys, time, unicodedata
from pathlib import Path
import marina_session as ms
import marina_discord_bot as mb
import marina_discord_panes
fd, mh = Path(sys.argv[1]), Path(sys.argv[2])
rec = ms.find_session("proj/feat/a"); ch = rec["channelId"]
base = ms._tmux_base()
W = 60
def cell(s):
    w = sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)
    return s + " " * max(0, W - w)
rows = [
    ("<- discord · 형: 야 한글 줄", "PANEL-A new file"),
    ("─" * W, "────"),
    (" Bash command · from the developer agent", "PANEL-B staged"),
    (" Run shell command", "PANEL-C"),
    ("╌" * W, ""),
    (" │ cd /x && printf notes >> FU-notes.md", "────"),
    ("╌" * W, "PANEL-D"),
    (" │ Claude Code cannot be sure it read this command, so it cannot rule out a dangerous", ""),
    (" │ removal. Read the command.", "────"),
    ("", "PANEL-E"),
    (" Do you want to proceed?", "PANEL-F Run git add"),
    (" ❯ 1. Yes", "PANEL-G line counts"),
    ("   2. No", "PANEL-H"),
    ("", ""),
    (" Esc to cancel · Tab to amend", "────"),
]
screen = "\\n".join(cell(l) + "│" + r for l, r in rows) + "\\n"
subprocess.run(base + ["kill-session", "-t", rec["tmux"]], capture_output=True)
subprocess.run(base + ["new-session", "-d", "-x", "200", "-s", rec["tmux"], "sh", "-c", f"printf '{screen}'; exec cat"], check=True)
time.sleep(0.5)
def posts():
    log = fd / "log.jsonl"
    rs = [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []
    return [x for x in rs if x["m"] == "POST" and x["p"] == f"/channels/{ch}/messages"]
marina_discord_panes.pane_perm_tick()
ps = posts()
assert len(ps) == 1, f"카드 한 장: {len(ps)}"
body = ps[0]["b"]
assert body.get("components"), f"옆 패널이 있어도 평범한 Yes/No 창이라 버튼이 달려야 한다: {body}"
assert "PANEL" not in body["content"], f"패널 글자가 카드에 나오면 안 된다: {body['content']!r}"
assert "dangerous" in body["content"], f"설명이 보여야 한다: {body['content']!r}"
assert "cd /x" in body["content"], f"명령 첫 줄이 보여야 한다: {body['content']!r}"
print("PASS")
PY
