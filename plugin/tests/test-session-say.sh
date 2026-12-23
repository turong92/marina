#!/usr/bin/env bash
# marina session say <프로젝트/이름> <글> — 그 채팅방에 사람이 말한 것처럼 글을 넣는다(예약 브리핑이 부른다).
# 꺼진 방은 wake 와 같은 경로(방 잠금 + start_with_launch_env)로 띄우며 첫 지시로, 떠 있는 방은 쉬는 순간 입력창에 친다.
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/session_fixture.sh"
start_fake_discord
fail() { echo "FAIL: $*"; exit 1; }
printf '{"projects":{"/elsewhere":{"hasTrustDialogAccepted":true}},"keep":1}\n' > "$MARINA_CLAUDE_JSON"
msess new chat shopping >/dev/null 2>&1 || fail "new chat"
msess new proj feat/a --no-start >/dev/null 2>&1 || fail "new dev"

# 없는 방·개발 방은 분명한 오류
out="$(msess say nope/none 안녕 2>&1)" && fail "없는 방이 성공함"
echo "$out" | grep -q "세션을 찾지 못했어" || fail "없는 방 안내: $out"
out="$(msess say proj/feat/a 안녕 2>&1)" && fail "개발 방이 성공함"
echo "$out" | grep -q "채팅방이 아니야" || fail "개발 방 안내: $out"

# 꺼진 방: 띄우면서 첫 지시로 준다
msess stop chat/shopping >/dev/null 2>&1 || fail "stop"
out="$(msess say chat/shopping '아침 브리핑: 일정 정리해줘' 2>&1)" || fail "꺼진 방 say 실패: $out"
[ "$(echo "$out" | wc -l | tr -d ' ')" = 1 ] || fail "출력은 한 줄: $out"
echo "$out" | grep -q "chat/shopping" || fail "어디에 넣었는지: $out"
has_first() { python3 - "$FAKE_OUT" "$@" <<'PY'
import glob, sys
need = sys.argv[2:]
for f in glob.glob(sys.argv[1] + "/*/argv"):
    args = [x.decode("utf-8", "replace") for x in open(f, "rb").read().split(b"\0")]
    if any(all(n in x for n in need) for x in args): sys.exit(0)
sys.exit(1)
PY
}
for _ in $(seq 100); do has_first "아침 브리핑: 일정 정리해줘" && break; sleep 0.1; done
has_first "아침 브리핑: 일정 정리해줘" || fail "첫 지시로 글이 안 들어감"
has_first "아침 브리핑" "chat_id=1003" || fail "답할 채널(chat_id)이 첫 지시에 없음"

# 떠 있는 방: 쉬는 순간 입력창에 친다(run_slash) — 못 치면 오류
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - <<'PY'
import sys
import marina_session as ms
import marina_discord_bot as mb
import marina_discord_slash
import marina_discord_input
import marina_engine_claude
import marina_discord_wake as mw
mw.SAY_CHECK_GAP = 0      # 확인 재시도 사이 대기 없이
fails = []
def check(c, m):
    if not c: fails.append(m)
check(ms.tmux_alive("chat-shopping"), "준비: 방이 떠 있어야 함")
calls = []
_orig_left = mw._left_in_input
mw._left_in_input = lambda tmux, text: False      # 진짜 판정은 아래에서 따로 — 여기선 가짜 claude 화면에 입력창이 없다
marina_discord_slash.run_slash = lambda tmux, cmd, ch, mid, **kw: (calls.append((tmux, cmd, ch, mid)), True)[1]
r = mw.say("chat/shopping", "오늘\n할 일 알려줘")
check(r == "delivered" and len(calls) == 1, f"떠 있으면 전달: {r} {calls}")
t, cmd, ch, mid = calls[0]
check(t == "chat-shopping" and ch == "1003" and "\n" not in cmd and "오늘 할 일 알려줘" in cmd, f"한 줄로 친다: {calls}")
# ① 제어문자(ESC·Ctrl-C 등)는 입력창에서 키 입력으로 해석된다 — 인쇄 가능한 글자만 남기고 길이 상한(/skill 인자와 같은 1500)
calls.clear()
mw.say("chat/shopping", "a\x1bb\x03c\x7fd\u200be\r\n\tf" + "가" * 5000)
cmd = calls[0][1]
check(all(c.isprintable() for c in cmd), f"제어문자가 입력창으로 샌다: {[c for c in cmd if not c.isprintable()]!r}")
check("abcde f" in cmd, f"글자는 남는다: {cmd[:120]!r}")
body = cmd.split("보내 줘: ", 1)[1]
check(len(body) == 1500, f"본문은 1500자까지만: {len(body)}")
check(len(cmd) < 1500 + 400, f"상한 없음: {len(cmd)}")
# ② 출처를 그대로 적는다 — 형이 직접 말한 것처럼 꾸미지 않는다. 비서가 '사람이 방에서 한 말이 아니다' 를 알아야 한다
calls.clear()
mw.say("chat/shopping", "메일 보내")
manual = calls[0][1]
check("형이 예약" not in manual and "형이 시킨" not in manual and "형이 말" not in manual, f"직접 부른 say 가 형 명의: {manual!r}")
check("사람이 방에서 직접 한 말이 아니" in manual and "marina session say" in manual, f"출처 문구(수동): {manual!r}")
calls.clear()
mw.say("chat/shopping", "아침 브리핑", source="brief")
sched = calls[0][1]
check("예약" in sched and "사람이 방에서 직접 한 말이 아니" in sched and "형이 예약" not in sched, f"출처 문구(예약): {sched!r}")
# ③ '쳤다' 와 '들어간 걸 확인했다' 를 구분한다 — 입력창에 글이 남아 있으면 typed
mw._left_in_input = lambda tmux, text: True
check(mw.say("chat/shopping", "남음") == "typed", "입력창에 남았는데 delivered")
mw._left_in_input = lambda tmux, text: False
check(mw.say("chat/shopping", "감") == "delivered", "남지 않았으면 delivered")
mw._left_in_input = _orig_left      # 진짜 판정: 마지막 ❯ 줄 이후(줄바꿈으로 이어진 칸 포함)에 글 머리·꼬리·붙여넣기 표시가 남았나
import types
_orig_tmux = ms._tmux
def pane(text):
    ms._tmux = lambda *a, **k: types.SimpleNamespace(stdout=text, returncode=0)
long = "[마리나] " + "가" * 200 + "끝맺음꼬리표시"
pane("❯ [마리나] 예전 글\n● 답했다\n❯ \n  ⏵⏵ bypass")
check(mw._left_in_input("t", long) is False, "보냈고 새 입력창이 비었는데 남았다고 판정")
pane("● 답\n❯ [마리나] " + "가" * 30 + "\n  " + "가" * 30 + "끝맺음꼬리표시\n  ⏵⏵ bypass")
check(mw._left_in_input("t", long) is True, "래핑돼 머리가 안 보여도 꼬리가 남았는데 못 잡음")
pane("● 답\n❯ [Pasted text #1 +3 lines]\n  ⏵⏵")
check(mw._left_in_input("t", long) is True, "붙여넣기 표시로 남은 걸 못 잡음")
pane("")
check(mw._left_in_input("t", long) is True, "화면을 못 읽으면 갔다고 단정하지 않는다(애매하면 미확인)")
# 실측 오탐(2026-10-16): 방금 보낸 글이 Claude Code 의 '다음 입력 추천'(흐린 글씨)으로 되비친다 — 내가 친 게 아니다
pane("\u25cf \ub2f5\n\x1b[39m\u276f \x1b[2m" + long[:40] + "\x1b[0m\n" + "\u2500" * 20 + "\n  \u23f5\u23f5")
check(mw._left_in_input("t", long) is False, "흐린 추천 글을 입력창에 남은 내 글로 봤다")
pane("\u25cf \ub2f5\n\x1b[39m\u276f " + long[:40] + "\n" + "\u2500" * 20 + "\n  \u23f5\u23f5")
check(mw._left_in_input("t", long) is True, "흐리지 않게 남은 진짜 글을 놓쳤다")
# 접힌 긴 글은 흐리게 그려져도 남은 것이다
pane("\u25cf \ub2f5\n\x1b[39m\u276f \x1b[2m[Pasted text #1 +3 lines]\x1b[0m\n" + "\u2500" * 20 + "\n  \u23f5\u23f5")
check(mw._left_in_input("t", long) is True, "흐린 붙여넣기 표시를 추천으로 보고 넘겼다")
# 입력창 아래 구분선 밑(상태줄·알림)에 글 조각이 있어도 입력창에 남은 게 아니다
pane("❯ \n" + "─" * 20 + "\n  [마리나] marina 알림\n  ⏵⏵")
check(mw._left_in_input("t", long) is False, "구분선 아래 줄을 입력창으로 읽었다")
# 실측 오탐: 방금 보낸 글이 ❯ 로 올라간 '기록'이 막 그려진 순간 — 곧 새 빈 입력창이 그려진다
echoed = "● 답\n❯ [마리나] marina session say 로 넣은 글이야 — " + "가" * 40 + " 보내\n  줘: 끝맺음꼬리표시\n  Called plugin:discord\n"
emptybox = echoed + "\n" + "─" * 20 + "\n❯ \n" + "─" * 20 + "\n  ⏵⏵"
frames = [echoed, echoed, emptybox]
import time as _t
def seq(fs):
    it = iter(fs); last = [fs[-1]]
    def f(*a, **k):
        try: last[0] = next(it)
        except StopIteration: pass
        return types.SimpleNamespace(stdout=last[0], returncode=0)
    return f
marina_discord_slash.run_slash = lambda *a, **k: True
ms._tmux = seq(frames)
check(mw.say("chat/shopping", "끝맺음꼬리표시") == "delivered", "Enter 직후엔 남아 보이다 곧 사라지는 화면을 한 번 보고 미확인으로 끝냈다")
ms._tmux = seq([echoed])           # 끝까지 남아 있으면 미확인 — 갔다고 지어내지 않는다
check(mw.say("chat/shopping", "끝맺음꼬리표시") == "typed", "계속 남아 있는데 delivered")
ms._tmux = seq([""])
check(mw.say("chat/shopping", "끝맺음꼬리표시") == "typed", "화면을 못 읽는데 delivered")
ms._tmux = _orig_tmux
ms._tmux = _orig_tmux
# 실측 실패: 글을 쳤는데 Enter 가 안 먹어 입력창에 남았다(긴 글은 붙여넣기 표시로 접혀 머리 글자가 안 보인다).
# 진짜 run_slash 가 남아 있는 동안 Enter 를 다시 눌러야 한다 — 그래도 안 되면 typed(안 갔는데 갔다고 하지 않는다)
import os as _os
class FakePane:
    def __init__(self, eats_after, folded=False): self.enters, self.eats_after, self.folded, self.typed, self.sent = 0, eats_after, folded, "", False
    def __call__(self, *a, **k):
        if a[0] == "send-keys" and "-l" in a: self.typed = a[-1]
        elif a[0] == "send-keys" and a[-1] == "Enter":
            self.enters += 1
            if self.enters >= self.eats_after: self.sent = True
        if a[0] == "capture-pane":
            if self.sent: out = "● 처리\n" + "─" * 20 + "\n❯ \n" + "─" * 20 + "\n  ⏵⏵"
            else:
                shown = "[Pasted text #1 +1 lines]" if self.folded else self.typed
                out = "● 답\n" + "─" * 20 + "\n❯ " + shown + "\n" + "─" * 20 + "\n  ⏵⏵"
            return types.SimpleNamespace(stdout=out, returncode=0)
        return types.SimpleNamespace(stdout="", returncode=0)
import importlib
importlib.reload(mb); importlib.reload(marina_discord_input)
real_run_slash = importlib.reload(marina_discord_slash).run_slash
mw.mb = mb
marina_engine_claude._pane_busy = lambda t: (True, False)
marina_discord_input._input_empty = lambda t: True
ms.tmux_leave_mode = lambda t: None
mb.time.sleep = lambda s: None
_os.environ["MARINA_ENTER_DELAY"] = "0"
for eats, folded, want_enters in ((1, False, 1), (2, False, 2), (2, True, 2), (3, True, 3), (99, True, 4)):
    fp = FakePane(eats, folded); ms._tmux = fp
    real_run_slash("t", "[마리나] 긴 글 " + "가" * 200 + " 끝", "1003", "", poll=0, settle=0, timeout=5)
    check(fp.enters == want_enters, f"Enter 횟수(eats={eats}, 접힘={folded}): {fp.enters} != {want_enters}")
ms._tmux = FakePane(99, True)
marina_discord_slash.run_slash = real_run_slash
mw._left_in_input = _orig_left
mw.SAY_CHECK_GAP = 0
check(mw.say("chat/shopping", "안 먹는 Enter") == "typed", "Enter 가 끝내 안 먹었는데 delivered")
ms._tmux = FakePane(2, True)
check(mw.say("chat/shopping", "두 번째 Enter 에 먹음") == "delivered", "Enter 재시도로 들어갔는데 typed")
ms._tmux = _orig_tmux
marina_discord_slash.run_slash = lambda *a, **k: False
try:
    mw.say("chat/shopping", "또")
    check(False, "못 쳤는데 성공으로 끝남")
except ms.SessionError as exc:
    check("못" in str(exc), f"못 친 안내: {exc}")
if fails:
    print("FAIL:\n  " + "\n  ".join(fails)); sys.exit(1)
PY

# ── 모도리 앱에서 마리나 방에 답하기(형 2026-12-21) — asks·answer·tell (시험 상한 때문에 여기 합침) ──
unset DISCORD_STATE_DIR           # 방 세션에서 돌려도 '방 안' 막기에 걸리지 않게(막기는 아래에서 따로 본다)

out="$(msess asks 2>&1)" || fail "asks 실패: $out"
echo "$out" | grep -q "질문이 없어" || fail "빈 목록 안내: $out"

PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - "$FD" <<'PY'
import json, os, sys, time
from pathlib import Path
import marina_session as ms
import marina_room_store as mst
import marina_discord_ask as ask
import marina_discord_roomsend as mrs
import marina_modori_reply as mr
fd = Path(sys.argv[1])
fails = []
def check(cond, msg):
    if not cond: fails.append(msg)
def log():
    return [json.loads(l) for l in (fd / "log.jsonl").read_text().splitlines()]
def raises(fn, word):
    try:
        fn()
    except mst.SessionError as exc:
        return word in str(exc)
    return False
rec = ms.find_session("proj/feat/a"); sd = Path(rec["stateDir"]); ch = rec["channelId"]
os.environ.pop("DISCORD_STATE_DIR", None)

Q1 = {"question": "방향?", "header": "방향", "multiSelect": False, "options": [{"label": "맨팔 (추천)"}, {"label": "옷마다"}, {"label": "빼기"}]}
Q2 = {"question": "범위?", "header": "범위", "multiSelect": True, "options": [{"label": "x"}, {"label": "y"}, {"label": "z"}]}
check(mr.pending_asks() == [], "처음엔 질문 없음")
ask.post_question(str(sd), ch, {"questions": [Q1, Q2]}, started=time.time())
rows = mr.pending_asks()
check(len(rows) == 1 and rows[0]["room"] == "proj/feat/a" and [q["n"] for q in rows[0]["questions"]] == [1, 2], f"목록: {rows}")
check(rows and rows[0]["questions"][0]["options"] == ["맨팔 (추천)", "옷마다", "빼기"] and rows[0]["questions"][1]["multi"], f"선택지: {rows}")

# 방 안에서는 못 쓴다
os.environ["DISCORD_STATE_DIR"] = str(sd)
check(raises(lambda: mr.answer("proj/feat/a", 1, "1"), "방 세션 안"), "방 안 answer 막음")
check(raises(lambda: mr.tell("proj/feat/a", "해"), "방 세션 안"), "방 안 tell 막음")
os.environ.pop("DISCORD_STATE_DIR")

driven = []
ask._spawn_drive = lambda tmux, channel: driven.append(channel)
check(raises(lambda: mr.answer("proj/feat/a", 1, "없는것"), "1. 맨팔 (추천)"), "못 맞추면 선택지를 보여 준다")
check(raises(lambda: mr.answer("proj/feat/a", 3, "1"), "1~2"), "없는 질문 번호")
check(raises(lambda: mr.answer("proj/feat/a", 1, "0"), "0번 선택지는 없어"), "범위 밖 숫자는 부분 일치로 넘어가지 않는다")
check(raises(lambda: mr.answer("proj/feat/a", 1, "1", text="글"), "하나만"), "고를 것과 글을 같이 주면 거절")
check(raises(lambda: mr.answer("proj/feat/a", 1, "1", msg="OLD"), "바뀌었어"), "카드가 바뀌었으면 옛 번호를 넣지 않는다")
check(json.loads((sd / "question.json").read_text())["answers"] == [None, None], "거절된 답은 안 들어감")
out = mr.answer("proj/feat/a", 1, "맨팔", msg=rows[0]["msg"])          # 라벨 일부로
check(out == "골랐어" and json.loads((sd / "question.json").read_text())["answers"] == [[0], None], f"라벨로 고름: {out}")
check(any(x["m"] == "PATCH" and x["p"] == f"/channels/{ch}/messages/m-sent" for x in log()), "Discord 카드에도 고른 답 표시")
check(mr.pending_asks()[0]["questions"][0]["answered"], "답한 질문 표시")
out = mr.answer("proj/feat/a", 2, "1,3")
check("다 골랐어" in out and json.loads((sd / "question.json").read_text())["answers"] == [[0], [0, 2]] and driven == [ch],
      f"번호 여럿(다중) → 다 모여 입력: {out} {driven}")
check(mr.pending_asks() == [], "다 답한 카드는 목록에서 빠짐")
check(raises(lambda: mr.answer("proj/feat/a", 1, "1"), "이미 다 답했어"), "ask.answer 의 거절 문구는 오류로 올린다")
ask.done(sd, ch)

ask.post_question(str(sd), ch, {"questions": [Q1]}, started=time.time())
out = mr.answer("proj/feat/a", 1, text="직접 쓴 답")
check(json.loads((sd / "question.json").read_text())["answers"] == [{"text": "직접 쓴 답"}], f"글 답: {out}")
ask.done(sd, ch)

# tell ① 잠든 방: Discord 한 줄 먼저, 그 글 id 를 <channel> 태그에 붙여 _deliver(깨움)로
import marina_room_threads as mth
import marina_discord_slash as mds
got = []
real_alive = ms.tmux_alive
ms.tmux_alive = lambda t: False          # 잠든 방
mrs._deliver =lambda rec, name, text, before=None, wake=True: (got.append((name, text, wake)), "started")[1]
check(raises(lambda: mr.tell("proj/feat/a", "  \n "), "비었"), "빈 글 거절")
check(raises(lambda: mr.tell("proj/feat/a", "가" * 1300), "너무 길어"), "긴 글은 자르지 않고 거절")
check(raises(lambda: mr.tell("chat/shopping", "해"), "개발 방이 아니야"), "채팅방은 안 받는다")
check(not got, "거절된 글은 안 넣음")
how = mr.tell("proj/feat/a", "맨팔로\n가자")
posts = [x for x in log() if x["m"] == "POST" and x["p"] == f"/channels/{ch}/messages"]
check(posts and posts[-1]["b"]["content"] == "📱 형(모도리): 맨팔로 가자", f"Discord 한 줄: {posts[-1:]}")
check(how == "started" and got and got[0][0] == "proj/feat/a" and got[0][2] is True, f"잠든 방은 깨워 넣음: {how} {got}")
t = got[0][1] if got else ""
m = mth._CHANNEL_TAG.search(t)
check(m and m.group(1) == ch and m.group(2) == "m-sent" and "\n" not in t and "맨팔로 가자" in t and "형 지시" in t,
      f"한 줄 <channel> 태그(훅이 Discord 턴으로 본다): {t}")
ev = [json.loads(l) for l in (Path(os.environ["MARINA_HOME"]) / "room-events.jsonl").read_text().splitlines()]
check(ev and ev[-1]["type"] == "modori-tell" and ev[-1]["to"] == "proj/feat/a", f"방 기록: {ev[-1:]}")

# tell ② 떠 있는 클로드 방: 떼어 둔 type(허용 머리말만 친다) 말고 직접 친다 — 바쁘면 40초 뒤 바빠도
ms.tmux_alive = lambda t: True
import marina_discord_wake as mw
mw.SAY_CHECK_GAP = 0
mw._left_in_input = lambda tmux, text: False
# 형 답을 기다리는 방(질문 카드)에는 넣지 않는다 — Discord 줄도 안 올린다
ask.post_question(str(sd), ch, {"questions": [Q1]}, started=time.time())
n0 = len(log())
check(raises(lambda: mr.tell("proj/feat/a", "다음 거 해"), "질문 카드가 떠 있어"), "질문 카드 대기 중엔 거절")
check(not any(x["m"] == "POST" for x in log()[n0:]), "거절하면 Discord 줄도 안 올림")
ask.done(sd, ch)
(sd / "question.json").unlink(missing_ok=True)
typed = []
mds.run_slash = lambda tmux, text, channel, mid, **kw: (typed.append((text, kw)), True)[1]
got.clear()
how = mr.tell("proj/feat/a", "다음 거 해")
check(how == "delivered" and typed and not got and typed[0][1].get("busy_after", 0) > 0, f"떠 있으면 직접 친다: {how} {typed}")
# ③ 못 넣으면 Discord 줄을 '전달 못 함'으로 고치고 오류
mds.run_slash = lambda tmux, text, channel, mid, **kw: False
n0 = len(log())
check(raises(lambda: mr.tell("proj/feat/a", "안 들어갈 글"), "못 넣었어"), "못 넣으면 오류")
check(any(x["m"] == "PATCH" and "전달 못 함" in json.dumps(x["b"], ensure_ascii=False) for x in log()[n0:]), "Discord 줄을 실패로 고침")
# ④ 쳤는데 입력창에 남으면 'delivered' 라고 하지 않는다
mds.run_slash = lambda tmux, text, channel, mid, **kw: True
mw._left_in_input = lambda tmux, text: True
check(mr.tell("proj/feat/a", "남는 글") == "typed", "입력창에 남으면 typed")
ms.tmux_alive = real_alive
# ⑤ 깨우기·새 세션 갈아타기가 다시 읽은 봇 글(📱 형(모도리))은 형 글로 되돌린다 — 다른 봇 글·사람 글은 그대로
tg = mw._tag({"id": "1500000000000000000", "channel_id": ch, "author": {"username": "marina-bot", "id": "9", "bot": True}, "content": mr.TELL_MARK + "가자"})
check('user="형(모도리)"' in tg and "\n가자\n" in tg, f"모도리 봇 글 → 형: {tg}")
tg = mw._tag({"id": "1500000000000000000", "channel_id": ch, "author": {"username": "someone", "id": "8"}, "content": mr.TELL_MARK + "가자"})
check('user="someone"' in tg and mr.TELL_MARK in tg, f"사람이 같은 머리로 써도 그대로: {tg}")
if fails:
    print("FAIL:\n  " + "\n  ".join(fails)); sys.exit(1)
PY

# CLI: 목록·고르기 출력
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 -c "
import time, marina_session as ms, marina_discord_ask as ask
r = ms.find_session('proj/feat/a')
q = {'question': '방향?', 'options': [{'label': 'A'}, {'label': 'B'}]}
ask.post_question(r['stateDir'], r['channelId'], {'questions': [q, dict(q, question='또?')]}, started=time.time())
" || fail "질문 준비"
out="$(msess asks 2>&1)" || fail "asks: $out"
echo "$out" | grep -q "proj/feat/a · 질문 1 \[카드 m-sent\]: 방향?" && echo "$out" | grep -q "2. B" || fail "asks 출력: $out"
out="$(msess answer proj/feat/a 1 B --msg m-sent 2>&1)" || fail "answer: $out"      # 질문 둘 중 하나만 — 입력 구동은 안 뜬다
echo "$out" | grep -q "골랐어" || fail "answer 출력: $out"
out="$(msess answer proj/feat/a 1 Z 2>&1)" && fail "못 고르면 실패 코드여야: $out"
echo "$out" | grep -q "선택지: 1. A" || fail "거절 안내: $out"
out="$(msess tell chat/shopping 해 2>&1)" && fail "채팅방 tell 이 성공함: $out"
echo "$out" | grep -q "개발 방이 아니야" || fail "채팅방 안내: $out"

# ── 모도리 대화 기록(journal)과 적는 자리 (시험 상한 때문에 여기 합침)
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 "$(dirname -- "${BASH_SOURCE[0]}")/lib/journal_checks.py" "$FD" || fail "journal"
# ── 모도리 다리(가짜 허브)
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 "$(dirname -- "${BASH_SOURCE[0]}")/lib/bridge_checks.py" "$FD" || fail "bridge"
# ── 모도리 방 조작(model·effort·account·compact·wake·sleep, code.sock 의 control·options)
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 "$(dirname -- "${BASH_SOURCE[0]}")/lib/control_checks.py" || fail "control"
# ── 새 할 일(task.new)·디코 없는 방
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 "$(dirname -- "${BASH_SOURCE[0]}")/lib/tasknew_checks.py" "$FD" || fail "tasknew"
# ── 모도리 홈(code.sock 의 home)·seen
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 "$(dirname -- "${BASH_SOURCE[0]}")/lib/home_checks.py" || fail "home"
# ── 모도리 한 칸(task.route·task.move)
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 "$(dirname -- "${BASH_SOURCE[0]}")/lib/route_checks.py" || fail "route"
# ── 방 전부 켜기(묶음)
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 "$(dirname -- "${BASH_SOURCE[0]}")/lib/rooms_checks.py" || fail "rooms"
# ── 디코가 죽었을 때(기록 먼저)
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 "$(dirname -- "${BASH_SOURCE[0]}")/lib/offline_checks.py" || fail "offline"
# ── 디코 내보내기 통, 형의 글·새 세션 기록 먼저
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 "$(dirname -- "${BASH_SOURCE[0]}")/lib/outbox_checks.py" "$FD" || fail "outbox"
# ── marina reply 도구와 훅
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 "$(dirname -- "${BASH_SOURCE[0]}")/lib/reply_checks.py" "$FD" || fail "reply"
# ── 디코 전송 리뷰 지적(S21)
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 "$(dirname -- "${BASH_SOURCE[0]}")/lib/send_fix_checks.py" "$FD" || fail "send fix"
echo "PASS test-session-say"
