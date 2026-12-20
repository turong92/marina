#!/usr/bin/env bash
# 제미나이 대화형(agy TUI) 방 모듈 — 띄우기 인자·env·화면 판정·transcript 읽기.
# 화면 문자열·transcript 줄 모양은 스펙 4.9 실측(agy 1.5.22). 진짜 agy·tmux 는 쓰지 않는다(ms._tmux 를 가짜로 바꾼다).
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
SCRIPTS="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../scripts" && pwd -P)"
export MARINA_AGY_BRAIN="$MARINA_HOME/brain"       # 실 ~/.gemini 를 읽지 않는다
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - "$MARINA_HOME" <<'PY'
import json, os, subprocess, sys, time
from datetime import datetime, timezone
from pathlib import Path
import marina_discord_deliver as dd
import marina_gemini as mg
import marina_session as ms

home = Path(sys.argv[1])
fails = []
def check(cond, msg):
    if not cond: fails.append(msg)

SEP = "─" * 60
def screen(body="", bottom="? for shortcuts        auto · Gemini 4 Neon · high"):
    return f"{body}\n{SEP}\n> {{inp}}\n{SEP}\n{bottom}\n"
IDLE = screen(bottom="? for shortcuts        auto · Gemini 4 Neon · high").replace("{inp}", "")
BUSY = screen("⣯  Generating...", "esc to cancel        auto · Gemini 4 Neon · high").replace("{inp}", "")
TYPED = screen().replace("{inp}", "고쳐 줘")
OLD_ESC = "지난 답: esc to cancel 을 누르면\n" + SEP + "\n> \n" + SEP + "\n? for shortcuts\n"

# 화면 판정
check(mg.screen_idle(IDLE) and not mg.screen_busy(IDLE), "쉼: 바닥 ? for shortcuts")
check(mg.screen_busy(BUSY) and not mg.screen_idle(BUSY), "바쁨: 바닥 esc to cancel")
check(mg.screen_idle(OLD_ESC) and not mg.screen_busy(OLD_ESC), "본문에 남은 esc to cancel 은 바쁨이 아니다")
check(not mg.input_holds_text(IDLE), "빈 입력창")
check(mg.input_holds_text(TYPED), "입력창에 글")
check(not mg.input_holds_text("본문\n> 인용 줄\n" + SEP + "\n> \n" + SEP + "\n? for shortcuts\n"), "입력창 밖의 > 줄은 무시")
check(not mg.input_holds_text(""), "빈 화면")
# 실측(2026-12-04 e2e): 빈 입력창엔 흐린 안내문이 있다 — capture-pane -e 원문에서 흐린 글은 빈 칸으로
RAW_HINT = SEP + "\n\x1b[94m>\x1b[39m \x1b[90mAuto mode: edits & safe commands auto-approved (shift+tab to cycle)\x1b[39m\n" + SEP + "\n? for shortcuts\n"
RAW_TYPED = SEP + "\n\x1b[94m>\x1b[39m 고쳐 줘\n" + SEP + "\n? for shortcuts\n"
check(not mg.input_holds_text(mg.clean_screen(RAW_HINT)), "흐린 안내문은 빈 입력창")
check(mg.input_holds_text(mg.clean_screen(RAW_TYPED)), "진짜 글은 남는다")
check(mg.screen_idle(mg.clean_screen(RAW_HINT)), "ANSI 를 벗긴 뒤 판정")

# argv
rec = {"sessionId": "abc-123", "model": ""}
check(mg.gemini_argv(rec) == ["agy", "--dangerously-skip-permissions"], "새 대화·첫 글 없음")
check(mg.gemini_argv(rec, resume=True) == ["agy", "--dangerously-skip-permissions", "--conversation", "abc-123"], "이어가기")
check("--conversation" not in mg.gemini_argv({}, resume=True), "sid 없으면 이어가기 못 한다")
a = mg.gemini_argv(rec, first="시작해")
check(a[:2] == ["agy", "--dangerously-skip-permissions"] and a[-2] == "-i" and a[-1].endswith("시작해") and len(a[-1]) > len("시작해"),
      "첫 글은 -i 로, 방 규칙이 앞에 붙는다")
check(mg.GEMINI_RULES in a[-1], "방 규칙 본문")
b = mg.gemini_argv({"model": "gemini-4-neon"}, resume=False)
check(b[-2:] == ["--model", "gemini-4-neon"], "모델 지정")
check(mg.install_rules(rec) is None, "install_rules 는 아무것도 쓰지 않는다")

# env
env = mg.gemini_env(home / "state")
check(env["DISCORD_STATE_DIR"] == str(home / "state") and env["MARINA_HOME"] == str(ms.marina_home()), "env: 방 식별 키")
check(env["MARINA_ROOM_KIND"] == "gemini", "env: kind")
check(env.get("MARINA_AGY_BRAIN") == os.environ["MARINA_AGY_BRAIN"], "env: brain 경로 전달")
check(not any("CODEX" in k or "CLAUDE" in k for k in env), "env: 코덱스·클로드 변수 없음")

# brain_root / transcript_of
check(mg.brain_root() == Path(os.environ["MARINA_AGY_BRAIN"]), "brain_root: env 로 덮임")
SID = "11111111-2222-3333-4444-555555555555"
tp = mg.brain_root() / SID / ".system_generated" / "logs" / "transcript_full.jsonl"
check(mg.transcript_of({"sessionId": SID}) is None, "transcript_of: 파일 없음")
check(mg.transcript_of({}) is None, "transcript_of: sid 없음")
tp.parent.mkdir(parents=True)
tp.write_text("", encoding="utf-8")
check(mg.transcript_of({"sessionId": SID}) == tp, "transcript_of: 경로")

# transcript 줄 — 스펙 4.9 실측 모양(source·type·status·created_at·model·input_tokens·cache_read_tokens·output_tokens·content)
def ts(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
def L(i, typ, epoch, status="DONE", **kw):
    return json.dumps(dict(step_index=i, type=typ, status=status, created_at=ts(epoch), **kw), ensure_ascii=False)
def user(i, epoch, body="hi", chat="111", mid="m1", status="DONE"):
    tag = f'<channel source="plugin:discord:discord" chat_id="{chat}" message_id="{mid}">\n{body}\n</channel>'
    return L(i, "USER_INPUT", epoch, status, source="USER_EXPLICIT", content=f"<USER_REQUEST>\n{tag}\n</USER_REQUEST>")
def plan(i, epoch, inp=0, cache=0, status="DONE", content="답"):
    return L(i, "PLANNER_RESPONSE", epoch, status, source="MODEL", model="gemini-4-neon-high",
             input_tokens=inp, cache_read_tokens=cache, output_tokens=5, content=content)
def write(lines):
    tp.write_text("\n".join(lines) + "\n", encoding="utf-8")

now = time.time()
t0 = now - 20
write([user(0, t0), plan(1, t0 + 1, 100, 0)])
check(not mg.turn_busy(tp, now=now), "turn_busy: 마지막이 DONE 답이면 쉼")
write([user(0, t0)])
check(mg.turn_busy(tp, now=now), "turn_busy: 마지막이 USER_INPUT 이면 바쁨")
write([user(0, t0), plan(1, t0 + 1, status="RUNNING")])
check(mg.turn_busy(tp, now=now), "turn_busy: 마지막 status 가 DONE 이 아니면 바쁨")
write([user(0, now - 4000), plan(1, now - 3990, status="RUNNING")])
check(not mg.turn_busy(tp, now=now), "turn_busy: 30분 넘은 열린 턴은 바쁨이 아니다")
write([user(0, t0), plan(1, t0 + 1, status="RUNNING")])
check(not mg.turn_busy(tp, now=now, after=now - 5), "turn_busy: after 이전에 시작한 옛 턴은 바쁨이 아니다")
check(not mg.turn_busy(home / "none.jsonl", now=now), "turn_busy: 파일 없음")
write([])
check(not mg.turn_busy(tp, now=now), "turn_busy: 빈 기록")

# context_percent
write([user(0, t0), plan(1, t0 + 1, 100_000, 100_000), user(2, t0 + 2), plan(3, t0 + 3, 300_000, 200_000)])
check(mg.context_percent(tp) == 50, "context_percent: 마지막 PLANNER_RESPONSE 의 (input+cache)/window")
check(mg.context_percent(tp, window=5_000_000) == 10, "context_percent: window 인자")
write([user(0, t0)])
check(mg.context_percent(tp) is None, "context_percent: 답이 없으면 None")
check(mg.context_percent(home / "none.jsonl") is None, "context_percent: 파일 없음")

# inbound_ids
write([user(0, t0, chat="111", mid="m1"), plan(1, t0 + 1, content='<channel source="plugin:discord:discord" chat_id="111" message_id="mX">'),
       user(2, t0 + 2, chat="222", mid="m2"), user(3, t0 + 3, chat="111", mid="m1"), user(4, t0 + 4, chat="333", mid="m3")])
check(mg.inbound_ids(tp, "111") == ["m1"], "inbound_ids: 그 채널 USER_INPUT 만, 중복 없이, 모델 출력은 제외")
check(mg.inbound_ids(tp, ["111", "333"]) == ["m1", "m3"], "inbound_ids: 방+스레드 집합")
check(mg.inbound_ids(home / "none.jsonl", "111") == [], "inbound_ids: 파일 없음")

# boot_check / type_text — ms._tmux 를 가짜로
class Res:
    def __init__(self, out=""): self.stdout = out; self.returncode = 0
calls = []
frames = []
def fake_tmux(*args):
    calls.append(args)
    if args[0] == "capture-pane":
        return Res(frames[0] if len(frames) == 1 else frames.pop(0))
    return Res("")
ms._tmux = fake_tmux
ms.tmux_leave_mode = lambda name: None
TRUST = "Do you trust the contents of this project?\n> 1. Yes\n  2. No\n"
COLOR = "Choose your color scheme\n"
TOS = "Terms of Service\n"
def boot(*fr, timeout=2.0):
    calls.clear(); frames[:] = list(fr)
    return mg.boot_check("room", timeout=timeout)
r = boot(TRUST, IDLE)
check(r == "", "boot_check: 신뢰 화면은 Enter 로 넘기고 입력창이 뜨면 통과")
check(sum(1 for c in calls if c[0] == "send-keys" and "Enter" in c) == 1, "boot_check: Enter 정확히 한 번")
check(boot(COLOR) == mg.PANE_BLOCKING[1] and not any(c[0] == "send-keys" for c in calls), "boot_check: 색 고르기는 사람 몫(키 안 보냄)")
check(boot(TOS) == mg.PANE_BLOCKING[2], "boot_check: 약관은 사람 몫")
check(boot(IDLE) == "" and not any(c[0] == "send-keys" for c in calls), "boot_check: 평소 화면은 그대로")
check(boot("지난 대화: Do you trust the contents of this project?\n" + IDLE) == "", "boot_check: 입력창이 떠 있으면 문구는 지난 대화일 뿐")
check(boot(TRUST, TRUST, timeout=0.5) == mg.PANE_BLOCKING[0], "boot_check: 넘겼는데도 막혀 있으면 그 문구(Enter 는 한 번만)")
check(sum(1 for c in calls if c[0] == "send-keys") == 1, "boot_check: 막혀 있어도 Enter 반복 금지")

# 첫 지시는 -i 가 아니라 입력창이 뜬 뒤 친다 — -i 로 넣으면 첫 턴에 MCP(reply)가 아직 없다(실측 2026-12-04 e2e: unknown tool)
os.environ["MARINA_GEMINI_MCP_WAIT"] = "0"
a = mg.gemini_argv({"sessionId": "abc-123", "tmux": "room"}, resume=True, first="깨어나서 할 일")
check("-i" not in a, f"tmux 방은 -i 를 안 쓴다: {a}")
typed = []
_orig_type = mg.type_text
mg.type_text = lambda name, text: typed.append((name, text))
check(boot(IDLE) == "" and len(typed) == 1 and typed[0][0] == "room" and typed[0][1].endswith("깨어나서 할 일")
      and mg.GEMINI_RULES in typed[0][1], f"입력창이 뜨면 첫 지시를 친다: {typed}")
typed.clear()
check(boot(IDLE) == "" and not typed, "한 번만 친다(파일을 지운다)")
check(boot(COLOR) == mg.PANE_BLOCKING[1] and not typed, "막힌 화면이면 안 친다")
mg.type_text = _orig_type

os.environ["MARINA_ENTER_DELAY"] = "0"
sink = home / "buf.txt"
ms._tmux_base = lambda: ["sh", "-c", 'cat > "$0"', str(sink)]
calls.clear()
mg.type_text("room", "한 줄")
sk = [c for c in calls if c[0] == "send-keys"]
check(sk and "-l" in sk[0] and "한 줄" in sk[0] and "Enter" in sk[-1], "type_text: 한 줄은 send-keys -l 후 Enter")
check(not any(c[0] == "paste-buffer" for c in calls), "type_text: 한 줄은 붙여넣기 버퍼를 안 쓴다")
calls.clear()
mg.type_text("room", "첫 줄\n둘째 줄")
check(any(c[0] == "paste-buffer" for c in calls) and sink.read_text() == "첫 줄\n둘째 줄", "type_text: 여러 줄은 붙여넣기 버퍼")
check([c for c in calls if c[0] == "send-keys"][-1][-1] == "Enter", "type_text: 붙여넣기 뒤 Enter 따로")

# 대기열(스펙 4.9) — 바쁠 때 넣은 글(리뷰 I3)
def qscreen(n, bottom_extra=True):
    q = "".join(f"▸ 글 {i} (alt+m to send immediately)\n" for i in range(n))
    return f"본문\n{SEP}\n> \n{SEP}\nesc to cancel        auto\n{q}Press up to edit queued messages\n"
Q0, Q1, Q3 = qscreen(0), qscreen(1), qscreen(3)
check(mg.queued_count(Q3) == 3 and mg.queued_count(Q1) == 1 and mg.queued_count(IDLE) == 0, "queued_count: ▸ 줄 수")
check(mg.queued_count("▸ 본문에 나온 화살표\n" + IDLE) == 0, "queued_count: 대기열 문구 없으면 ▸ 는 세지 않는다")
check(mg.screen_busy(Q3) and not mg.screen_idle(Q3), "대기열 줄이 쌓여도 바쁨 판정이 바닥 3줄 밖으로 밀리지 않는다")

def run_tac(frames_, rec_, marker="M-1", timeout=1.6, type_hook=None):
    frames[:] = list(frames_)
    calls.clear()
    mg.type_text = type_hook or (lambda name, text: None)
    return dd.type_and_confirm(mg, rec_, "room", "텍스트 " + marker, marker, timeout=timeout)

SID2 = "99999999-2222-3333-4444-555555555555"
tp2 = mg.brain_root() / SID2 / ".system_generated" / "logs" / "transcript_full.jsonl"
tp2.parent.mkdir(parents=True, exist_ok=True)
tp2.write_text(json.dumps({"type": "USER_INPUT", "content": "옛 글"}) + "\n")
rec2 = {"sessionId": SID2, "stateDir": str(home / "st2")}
# 대기열로 들어갔다 = 넣기 전보다 ▸ 가 늘고 입력창이 비었다 → 접수 (esc to cancel 이 바닥 3줄 밖이어도)
check(run_tac([Q1, Q3], rec2), "대기열 글 수가 늘면 접수(거짓 실패→중복 방지)")
# 붙여넣기가 씹혀 입력창이 빈 채 그대로 → 접수 아님(거짓 성공→유실 방지)
check(not run_tac([IDLE, IDLE], rec2), "입력창이 비었다는 것만으로는 접수가 아니다")
check(not run_tac([BUSY, BUSY], rec2), "바쁜 채 대기열이 안 늘면 접수가 아니다")
# 새 방 첫 글: 호출 때 sessionId 가 없어도 SessionStart 훅이 나중에 적으면 transcript 표식을 본다
HOLD = screen("⣯  Generating...", "esc to cancel").replace("{inp}", "긴 글")
rec3 = {"stateDir": str(home / "st3")}
def late_sid(name, text):
    ms.load_sessions = lambda: [{"stateDir": str(home / "st3"), "sessionId": SID2}]
    with tp2.open("a") as fh:
        fh.write(json.dumps({"type": "USER_INPUT", "content": text}) + "\n")
check(run_tac([HOLD, HOLD], rec3, type_hook=late_sid), "루프 안에서 sessionId 를 다시 읽는다")

if fails:
    print("FAIL:\n  " + "\n  ".join(fails)); sys.exit(1)
PY
echo "PASS test-gemini-tui"
