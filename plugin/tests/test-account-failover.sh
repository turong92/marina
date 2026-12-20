#!/usr/bin/env bash
# 계정 상호보완(형 2026-11-12 "토큰 모자라다 하면 다른 계정 써버리게"):
#  - 클로드 방이 사용량 한도 창에 멈추면, 여유 있는 다른 계정으로 방 계정을 바꾸고 같은 대화를 이어 띄운다
#  - 다른 계정도 바닥이면 바꾸지 않고 언제 풀리는지만 알린다
#  - 같은 방은 30분에 한 번만(서로 바닥인 두 계정 사이를 오가지 않게) · 코덱스 방은 건드리지 않는다
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/session_fixture.sh"
start_fake_discord
fail() { echo "FAIL: $*"; exit 1; }
msess new proj feat/a --no-start >/dev/null 2>&1 || fail "new"
mkdir -p "$MARINA_HOME/accounts"; printf 'sk-ant-oat-TEST-B\n' > "$MARINA_HOME/accounts/b.token"; chmod 600 "$MARINA_HOME/accounts/b.token"

PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - <<'PY'
import time
from pathlib import Path
import marina_session as ms
import marina_discord_bot as mb
import marina_discord_failover
fails = []
def check(cond, msg):
    if not cond: fails.append(msg)
rec = ms.find_session("proj/feat/a"); sd = Path(rec["stateDir"]); ch = str(rec["channelId"])
(sd / "account-running").write_text("a\n")
ok = [{"key": "fiveHour", "usedPercent": 10.0, "resetsAt": 2000}, {"key": "weekly", "usedPercent": 60.0, "resetsAt": 3000}]
gone = [{"key": "weekly", "usedPercent": 100.0, "resetsAt": 5000}, {"key": "fableWeekly", "usedPercent": 0.0, "resetsAt": 9000}]
spawned, said = [], []
def tick(now, limited=True, usage=None, busy=False, restarting=None):
    return marina_discord_failover.account_failover_tick(now, limited=lambda name: limited, usage=lambda: usage,
                                    spawn=spawned.extend, say=lambda c, t: said.append((c, t)),
                                    busy=lambda name: busy, restarting=lambda: restarting)

# 화면엔 한도 문구가 보여도 지금 계정(a)이 여유면 안 바꾼다(리뷰 C1·C2: 출력 속 같은 글자·다시 띄운 뒤 옛 문구)
check(tick(100000.0, usage={"a": ok, "b": ok}) == [] and not spawned and not said, "지금 계정 여유면 그대로")
# 일하는 중이면 안 바꾼다 · 다른 재시작이 돌고 있으면 다음 tick 에
check(tick(100000.0, usage={"a": gone, "b": ok}, busy=True) == [] and not spawned, "일하는 중이면 그대로")
check(tick(100000.0, usage={"a": gone, "b": ok}, restarting={"refs": ["x"]}) == [] and not spawned, "재시작 중이면 다음에")
check(not (sd / "account-failover-at").exists(), "안 바꾼 tick 은 쿨다운을 남기지 않는다")

# 한도 아님 → 아무것도 안 함
check(tick(100000.0, limited=False, usage={"a": gone, "b": ok}) == [] and not spawned and not said, "한도 아니면 그대로")

# a 한도 · b 여유 → 방 계정 b, 재시작, 알림
check(tick(100000.0, usage={"a": gone, "b": ok}) == ["proj/feat/a"], f"옮김: {spawned}")
check(ms.account_of(sd) == "b", f"방 계정 b: {ms.account_of(sd)}")
check(spawned == ["proj/feat/a"], f"계정 바꿈 재시작: {spawned}")
check(said and said[-1][0] == ch and "B" in said[-1][1], f"알림: {said}")

# 30분 안엔 다시 안 건드림(새로 뜬 b 방이 또 한도여도)
(sd / "account-running").write_text("b\n")
n = len(spawned)
check(tick(100000.0 + 600, usage={"a": gone, "b": gone}) == [] and len(spawned) == n, "30분 안엔 한 번만")

# 30분 뒤 b 도 한도인데 a 도 바닥 → 안 바꾸고 풀리는 시각만 알림
said.clear()
check(tick(100000.0 + 1900, usage={"a": gone, "b": gone}) == [] and len(spawned) == n, "둘 다 바닥이면 안 바꿈")
check(ms.account_of(sd) == "b", "둘 다 바닥이면 계정 그대로")
check(said and "바닥" in said[-1][1], f"둘 다 바닥 알림: {said}")
# 다시 쓸 수 있는 때 = 계정마다 바닥 창 중 가장 늦은 것, 그중 가장 이른 것(리뷰 I3)
check(marina_discord_failover._free_at([{"key": "fiveHour", "usedPercent": 100, "resetsAt": 10}, {"key": "weekly", "usedPercent": 100, "resetsAt": 99}]) == 99, "계정은 가장 늦게 풀리는 창에")
# 같은 시각이면 30분마다 또 알리지 않는다(리뷰 I2)
said.clear()
check(tick(100000.0 + 3800, usage={"a": gone, "b": gone}) == [] and not said, f"같은 시각이면 다시 안 알림: {said}")

# 모델 전용 창(fableWeekly)이 100% 여도 일반 창이 여유면 쓸 수 있다
said.clear()
fable_full = [{"key": "weekly", "usedPercent": 20.0}, {"key": "fableWeekly", "usedPercent": 100.0}]
check(tick(100000.0 + 5800, usage={"a": fable_full, "b": gone}) == ["proj/feat/a"], "a 로 되돌아감")
check(ms.account_of(sd) == "a", f"방 계정 a: {ms.account_of(sd)}")

# 사용량을 모르면(빈 목록) 여유로 본다 — 쿨다운이 왕복을 막는다
(sd / "account-running").write_text("a\n")
check(tick(100000.0 + 7800, usage={"a": gone}) == ["proj/feat/a"], "b 사용량 모름 → 시도")

# 코덱스 방은 건드리지 않는다
import marina_engine as _me
orig = _me.engine_name
_me.engine_name = lambda r: "codex"
try:
    n = len(spawned)
    check(tick(100000.0 + 9900, usage={"a": gone, "b": ok}) == [] and len(spawned) == n, "코덱스 방 제외")
finally:
    _me.engine_name = orig

# 화면 판정: 한도 문구가 마지막으로 보낸 입력 뒤에 있을 때만 — 다시 띄운 뒤 기록에 남은 옛 문구로 또 바꾸지 않게(2026-11-12 daeun 화면)
check(marina_discord_failover.limit_is_latest(["❯ 안녕", "  ⎿  You've hit your weekly limit · resets 12am", "❯ "]), "보낸 입력 뒤 한도 문구 → 한도")
check(not marina_discord_failover.limit_is_latest(["  ⎿  You've hit your weekly limit · resets 12am", "❯ [마리나] 이어서 답해 줘",
                              "⏺ Reading brand/README.md", "❯ "]), "한도 뒤에 새 입력이 있으면 한도 아님")
check(marina_discord_failover.limit_is_latest(["❯ 일 해", "Stop and wait for limit to reset"]), "한도 선택 창")

# 한도가 풀리면 멈췄던 방을 다시 깨운다 — 2026-11-12 형: ovation 방이 한도로 멈춘 채 하루를 놀다 형이 'ㄱㄱ' 해서야 이어 갔다
for f in ("limit-stalled", "account-failover-at", "account-failover-wait"):
    (sd / f).unlink(missing_ok=True)
(sd / "account-running").write_text("b\n"); ms.set_account(sd, "b")
said.clear()
tick(300000.0, usage={"a": gone, "b": gone})
check((sd / "limit-stalled").exists(), "둘 다 바닥이면 '한도로 멈춤' 표시를 남긴다")
sent, restarted, told = [], [], []
orig_alive0 = ms.tmux_alive; ms.tmux_alive = lambda n: False      # 잠든 방부터
def revive(now, fa, busy=False, limited=False):
    return marina_discord_failover.limit_revive_tick(now, free_at=lambda: fa, busy=lambda n: busy, send=lambda rec, t: sent.append((rec, t)),
                                limited=lambda n: limited, restart=restarted.extend, say=lambda c, t: told.append((c, t)))
check(revive(300100.0, {"a": 9e12, "b": 9e12}) == [] and not sent, "아직 바닥이면 안 깨운다")
# 잠든 방: 방 계정(b)이 바닥이어도 다른 계정(a)이 풀렸으면 깨운다 — 깨울 때 여유 계정으로 뜬다(리뷰 I2)
check(revive(9e12 + 10, {"a": 0.0, "b": 9e12 * 2}) == ["proj/feat/a"], f"다른 계정이 풀리면 잠든 방을 깨운다: {sent}")
check(sent and "이어서" in sent[-1][1] and "SendMessage" in sent[-1][1], f"이어서 하라는 글(서브에이전트 포함): {sent}")
check(told and told[-1][0] == ch and "깨워" in told[-1][1], f"형이 보게 방 채널에도 한 줄(2026-11-12 '도는지도 모르겠고'): {told}")
check((sd / "limit-stalled").exists(), "보낸 표시는 뒤 프로세스가 성공해야 지운다(리뷰 I1)")
check(revive(9e12 + 20, {"b": 0.0}) == [], "보내는 중엔 다시 안 보낸다")
check(revive(9e12 + 10 + marina_discord_failover.REVIVE_RETRY_S + 1, {"b": 0.0}) == ["proj/feat/a"], "전달이 실패해 표시가 남으면 잠시 뒤 다시")
(sd / "limit-stalled").unlink(); ms.tmux_alive = orig_alive0
# 떠 있는 방
orig_alive = ms.tmux_alive
ms.tmux_alive = lambda n: True
try:
    (sd / "account-running").write_text("b\n")
    (sd / "limit-stalled").write_text('{"freeAt": 0}')
    n = len(sent)
    check(revive(9e12 + 500, {"a": 0.0, "b": 9e12 * 2}) == [] and len(sent) == n, "떠 있는 방은 지금 계정이 풀려야(다른 계정은 failover 몫)")
    check(revive(9e12 + 600, {"b": 0.0}, limited=True) == [] and restarted == ["proj/feat/a"], f"한도 창이 남았으면 다시 띄운다(리뷰 I3): {restarted}")
    # 다시 뜬 화면엔 대화 기록의 옛 한도 문구가 그대로 남는다 — 또 띄우지 말고 글을 넣는다(2026-11-13 qwen 방 1분마다 세 번)
    check(revive(9e12 + 700, {"b": 0.0}, limited=True) == ["proj/feat/a"] and restarted == ["proj/feat/a"],
          f"다시 띄운 뒤엔 옛 한도 문구로 또 안 띄우고 글을 넣는다: {restarted}")
    (sd / "limit-stalled").write_text('{"freeAt": 0, "restarted": true}')
    nt = len(told)
    check(revive(9e12 + 750, {"b": 0.0}, limited=True) == ["proj/feat/a"] and restarted == ["proj/feat/a"],
          "계정 바꿔 띄운 방(failover)도 옛 한도 문구로 또 안 띄운다")
    check(len(told) == nt, f"계정 바꿔 띄운 방엔 '한도가 풀려서' 를 채널에 안 쓴다(failover 가 이미 알림, 2026-11-17): {told[nt:]}")
    # 2026-11-20 형: '한도 풀려서 이어서 하게 했대' 를 보고 B 로 넘어간 줄 알았다 — 어느 계정이 풀렸는지, 계정은 그대로인지 밝힌다
    (sd / "limit-stalled").write_text('{"freeAt": 0}')
    check(revive(9e12 + 780, {"b": 0.0}) == ["proj/feat/a"], "떠 있는 방: 지금 계정이 풀리면 글을 넣는다")
    check("B 계정" in told[-1][1] and "그대로" in told[-1][1], f"채널 글에 풀린 계정·계정 안 바뀜: {told[-1]}")
    check("B 계정" in sent[-1][1] and "그대로" in sent[-1][1], f"방 안 글에도: {sent[-1]}")
    (sd / "limit-stalled").write_text('{"freeAt": 0}')
    n = len(sent)
    check(revive(9e12 + 800, {"b": 0.0}, busy=True) == [] and len(sent) == n and not (sd / "limit-stalled").exists(), "일하는 중이면 안 깨우고 표시만 지움")
finally:
    ms.tmux_alive = orig_alive
# 뒤 프로세스: 성공하면 표시를 지우고, 실패하면 남긴다
import marina_discord_wake as mw
(sd / "limit-stalled").write_text('{"freeAt": 0}')
orig_rs = mw.room_send
try:
    def boom(*a, **k): raise ms.SessionError("잠금")
    mw.room_send = boom
    marina_discord_failover.revive_deliver(str(sd), "proj/feat/a", "", "x")
    check((sd / "limit-stalled").exists(), "전달 실패면 표시를 남긴다")
    mw.room_send = lambda *a, **k: "delivered"
    marina_discord_failover.revive_deliver(str(sd), "proj/feat/a", "", "x")
    check(not (sd / "limit-stalled").exists(), "전달 성공이면 표시를 지운다")
finally:
    mw.room_send = orig_rs
# 다른 계정으로 바꿔 다시 띄운 방도 표시를 남긴다(다시 뜬 뒤 '이어서 해' 를 넣으려고)
for f in ("limit-stalled", "account-failover-at", "account-failover-wait"):
    (sd / f).unlink(missing_ok=True)
tick(400000.0, usage={"a": ok, "b": gone})
check((sd / "limit-stalled").exists(), "계정 바꿔 띄운 방도 표시")
check(__import__("json").loads((sd / "limit-stalled").read_text()).get("restarted") is True, "계정 바꿔 띄운 방은 '이미 다시 띄움' 표시")

# 띄울 때도 고른다 — 바닥난 계정이면 여유 있는 계정으로 띄우고 방에 적는다(2026-11-12 image-admin-assets: a 한도로 멈췄다가
# 쉬어 내려간 방이 깨면 또 a 로 떠 같은 자리에 멈춘다). 상태는 봇이 tick 마다 accounts/state.json 에 적는다.
import json as _j
st = ms.marina_home() / "accounts" / "state.json"
ms.set_account(sd, "a")
check(ms.session_env(sd).get("MARINA_ACCOUNT_TOKEN_FILE") is None, "상태 기록 없으면 정한 대로 a")
gone_now = [{"key": "weekly", "usedPercent": 100.0, "resetsAt": time.time() + 86400}]
marina_discord_failover.write_account_state({"a": gone_now, "b": ok}, time.time())
check(ms.session_env(sd).get("MARINA_ACCOUNT_TOKEN_FILE"), "a 가 바닥이면 b 로 띄운다")
check(ms.account_of(sd) == "b", f"고른 계정을 방에 적는다: {ms.account_of(sd)}")
ms.clear_account(sd)
check(ms.chat_env(sd).get("MARINA_ACCOUNT_TOKEN_FILE"), "채팅방도 a 가 바닥이면 b 로")
ms.clear_account(sd)
marina_discord_failover.write_account_state({"a": gone_now, "b": gone_now}, time.time())
check(ms.session_env(sd).get("MARINA_ACCOUNT_TOKEN_FILE") is None, "둘 다 바닥이면 정한 대로")
marina_discord_failover.write_account_state({"a": gone_now, "b": ok}, time.time() - 3600)
check(ms.session_env(sd).get("MARINA_ACCOUNT_TOKEN_FILE") is None, "오래된 상태 기록은 안 믿는다")
st.unlink()

# 한도로 옮긴 계정은 잠시 — 원래 계정이 풀리고 방이 쉴 때 되돌린다(2026-11-15 형: b 가 풀렸는데 ovation·별 방이
# 한도 때 옮긴 a 에 박혀 a 만 닳았다 "b 아닌거같은데 5시간 안 오르는게")
for f in ("limit-stalled", "account-failover-at", "account-failover-wait", "account-origin"):
    (sd / f).unlink(missing_ok=True)
ms.clear_account(sd); (sd / "account-running").write_text("a\n")
spawned.clear(); said.clear()
check(tick(500000.0, usage={"a": gone, "b": ok}) == ["proj/feat/a"], "옮김(고정 없던 방)")
check(ms.account_of(sd) == "b" and ms.account_origin(sd) == "a", f"원래 계정을 기억: {ms.account_origin(sd)!r}")
(sd / "account-running").write_text("b\n"); (sd / "limit-stalled").unlink(missing_ok=True)
roomy = [{"key": "fiveHour", "usedPercent": 5.0}, {"key": "weekly", "usedPercent": 40.0}]
back_sp, back_said = [], []
orig_alive1 = ms.tmux_alive; ms.tmux_alive = lambda n: True
def back(now, usage, blockers=(), limited=False, restarting=None):
    return marina_discord_failover.account_return_tick(now, usage=lambda: usage, blockers=lambda rec: list(blockers), limited=lambda n: limited,
                                  spawn=back_sp.extend, say=lambda c, t: back_said.append((c, t)), restarting=lambda: restarting)
try:
    later = 500000.0 + 4000
    check(back(later, {"a": gone, "b": ok}) == [], "원래 계정이 아직 바닥이면 그대로")
    check(back(later, {"a": [{"key": "fiveHour", "usedPercent": 92.0}], "b": ok}) == [], "원래 계정이 막 풀려 거의 찼으면 그대로(오가지 않게)")
    check(back(later, {"b": ok}) == [], "원래 계정 사용량을 모르면 그대로")
    check(back(later, {"a": roomy, "b": ok}, blockers=["턴 진행 중"]) == [], "방이 일하는 중이면 그대로")
    check(back(later, {"a": roomy, "b": ok}, limited=True) == [], "한도 창이 떠 있으면 그대로(깨우기 몫)")
    check(back(later, {"a": roomy, "b": ok}, restarting={"refs": ["x"]}) == [], "다른 재시작 중이면 다음에")
    check(back(500000.0 + 600, {"a": roomy, "b": ok}) == [], "옮긴 지 30분 안엔 그대로")
    check(back(later, {"a": [{"key": "fiveHour", "usedPercent": 5.0}, {"key": "weekly", "usedPercent": 85.0}], "b": ok}) == [],
          "주간이 80% 넘은 계정으론 안 되돌린다(남은 몇 %로 갔다 또 한도 — 리뷰 I4)")
    (sd / "limit-stalled").write_text("{}")
    check(back(later, {"a": roomy, "b": ok}) == [], "한도 처리 중인 방이 있으면 되돌림은 미룬다(재시작 잠금 다툼 — 리뷰 I1)")
    (sd / "limit-stalled").unlink()
    check(not back_sp and ms.account_of(sd) == "b", "안 되돌린 tick 은 아무것도 안 바꾼다")
    check(back(later, {"a": roomy, "b": ok}) == ["proj/feat/a"], "원래 계정이 풀리고 방이 쉬면 되돌림")
    check(ms.account_of(sd) == "a" and not (sd / "account").exists(), "원래대로(고정 없음)")
    check(ms.account_origin(sd) == "", "기억은 지운다")
    check(back_sp == ["proj/feat/a"] and back_said and "A" in back_said[-1][1], f"다시 띄우고 알림: {back_sp} {back_said}")
    # 원래 방 고정이 있었으면 그 고정으로 돌아간다
    ms.set_account(sd, "a"); (sd / "account-running").write_text("a\n"); (sd / "account-failover-at").unlink()
    tick(600000.0, usage={"a": gone, "b": ok}); (sd / "limit-stalled").unlink()   # 깨우기가 끝난 뒤
    check(ms.account_of(sd) == "b" and ms.account_origin(sd) == "a", "고정 a 를 기억")
    check(back(600000.0 + 4000, {"a": roomy, "b": ok}) == ["proj/feat/a"] and (sd / "account").read_text().strip() == "a",
          "고정 a 로 되돌림")
    # 사람이 정한 고정은 되돌리지 않는다
    ms.set_account(sd, "b"); (sd / "account-failover-at").unlink(missing_ok=True)
    check(ms.account_origin(sd) == "" and back(700000.0, {"a": roomy, "b": ok}) == [], "사람이 정한 고정은 그대로")
    # 잠든 방은 다시 띄우지 않고 고정만 되돌린다(깰 때 원래 계정으로 뜬다)
    ms.clear_account(sd); (sd / "account-running").write_text("a\n")
    tick(800000.0, usage={"a": gone, "b": ok}); (sd / "limit-stalled").unlink()
    ms.tmux_alive = lambda n: False
    n = len(back_sp)
    check(back(800000.0 + 4000, {"a": roomy, "b": ok}) == [] and len(back_sp) == n, "잠든 방은 다시 안 띄움")
    check(ms.account_of(sd) == "a" and ms.account_origin(sd) == "", "잠든 방도 고정은 되돌림")
finally:
    ms.tmux_alive = orig_alive1
# 원래 계정 풀이 = 되돌리면 실제로 뜰 계정(리뷰 I3·M2): 전체 기본이 b 면 개발 방은 b, 채팅방은 a(전체 기본을 안 따른다)
ms.clear_account(sd); ms.set_default_account("b")
ms.fallback_account(sd, "a")
check(ms.account_origin(sd) == "b" and ms.account_origin(sd, chat=True) == "a", f"'-' 풀이: {ms.account_origin(sd)} {ms.account_origin(sd, chat=True)}")
(sd / "account-origin").write_text("zz\n")
check(ms.account_origin(sd) == "b", "사라진 계정이 기억돼 있으면 기본으로")
(ms.accounts_dir() / "default").unlink(); ms.clear_account(sd)
# 띄울 때 바닥이라 고른 계정도 잠시로 기억한다
ms.clear_account(sd)
marina_discord_failover.write_account_state({"a": gone_now, "b": ok}, time.time())
check(ms.session_env(sd).get("MARINA_ACCOUNT_TOKEN_FILE") and ms.account_origin(sd) == "a", "띄울 때 고른 계정도 기억")
st.unlink(); ms.clear_account(sd)

# 넘어갈 순서(형 2026-11-17 "A 토큰 다 쓰면 B 쓰지말고 C로"): accounts/order 에 적힌 순서가 먼저, 안 적힌 계정은 그 뒤
cf = ms.accounts_dir() / "c.token"; cf.write_text("sk-ant-oat-TEST-C\n"); cf.chmod(0o600)
order = ms.accounts_dir() / "order"
def fresh():
    for f in ("limit-stalled", "account-failover-at", "account-failover-wait", "account-origin"):
        (sd / f).unlink(missing_ok=True)
    ms.clear_account(sd); (sd / "account-running").write_text("a\n")
fresh()
check(tick(900000.0, usage={"a": gone, "b": ok, "c": ok}) == ["proj/feat/a"] and ms.account_of(sd) == "b", "순서 없으면 이름 순(b)")
order.write_text("c b\n")
check(ms.failover_order("a") == ["c", "b"], f"순서: {ms.failover_order('a')}")
check(ms.failover_order("c") == ["b", "a"], f"c 에서 넘어갈 때(적힌 순서 뒤에 안 적힌 a): {ms.failover_order('c')}")
fresh()
check(tick(910000.0, usage={"a": gone, "b": ok, "c": ok}) == ["proj/feat/a"] and ms.account_of(sd) == "c", f"a 바닥 → c: {ms.account_of(sd)}")
fresh()
check(tick(920000.0, usage={"a": gone, "b": ok, "c": gone}) == ["proj/feat/a"] and ms.account_of(sd) == "b", "c 도 바닥이면 b")
fresh()
marina_discord_failover.write_account_state({"a": gone_now, "b": ok, "c": ok}, time.time())
ms.session_env(sd)
check(ms.account_of(sd) == "c", f"띄울 때도 순서대로 c: {ms.account_of(sd)}")
order.write_text("zz c\n")
check(ms.failover_order("a") == ["c", "b"], f"없는 계정 이름은 건너뜀: {ms.failover_order('a')}")
# '-이름' = 그 계정으로는 넘어가지 않는다(형 2026-11-18 "C로 띄우지마 ㅠㅠ B 기다렸다 하게해")
order.write_text("b -c\n")
check(ms.failover_order("a") == ["b"], f"-c 는 뺀다: {ms.failover_order('a')}")
order.write_text("b -c -a\n")
check(ms.failover_order("b") == [], f"넘어갈 데가 없으면 빈 목록(한도 풀릴 때까지 기다림): {ms.failover_order('b')}")
st.unlink(); order.unlink(); cf.unlink(); ms.clear_account(sd)

# 구독 고르기(세션 라우팅 T1·T2a, 형 2026-12-20): state.json 에 창 값을 같이 적고, pick_account 가 순수하게 고른다
import marina_accounts as mac
cf = ms.accounts_dir() / "c.token"; cf.write_text("sk-ant-oat-TEST-C\n"); cf.chmod(0o600)
W = lambda five, wk, days, now=1000000.0: [{"key": "fiveHour", "usedPercent": five, "resetsAt": now + 3600},
                                            {"key": "weekly", "usedPercent": wk, "resetsAt": now + days * 86400}]
N = 1000000.0
def S(by, at=N): return {"at": at, "freeAt": {}, "windows": by}
ms.clear_account(sd); (sd / "account-origin").unlink(missing_ok=True); (sd / "account-last").unlink(missing_ok=True)
(sd / "account-running").unlink(missing_ok=True)
ms.set_default_account("b")
# T1 — write_account_state 가 freeAt 옆에 windows 를 적는다(세 칸만), freeAt 소비자는 그대로
marina_discord_failover.write_account_state({"a": W(10.0, 20.0, 3), "b": gone_now, "gemini": [{"key": "fiveHour", "usedPercent": 5, "resetsAt": 7, "label": "x"}]}, time.time())
sj = _j.loads(st.read_text())
check([set(w) for w in sj["windows"]["a"]] == [{"key", "usedPercent", "resetsAt"}] * 2 and sj["windows"]["a"][0]["usedPercent"] == 10.0
      and sj["windows"]["a"][1]["usedPercent"] == 20.0, f"windows 세 칸: {sj['windows']['a']}")
check(sj["windows"]["gemini"] == [{"key": "fiveHour", "usedPercent": 5, "resetsAt": 7}], f"다른 엔진 창도: {sj['windows'].get('gemini')}")
check(sj["freeAt"]["a"] == 0.0 and sj["freeAt"]["b"] > time.time(), f"freeAt 그대로: {sj['freeAt']}")
st.unlink()
# 규칙 1 — 방 고정(account 있고 origin 없음)은 점수와 상관없이 그대로
ms.set_account(sd, "a")
check(mac.pick_account(sd, N, S({"a": W(95, 10, 3), "b": W(1, 1, 3)})) == ("a", "pinned"), "고정 방")
# 한도로 잠시 옮긴 방(origin 있음)은 고정 아님
(sd / "account-origin").write_text("a\n")
check(mac.pick_account(sd, N, S({"a": W(95, 10, 3), "b": W(1, 1, 3)}))[1] != "pinned", "잠시 옮긴 방은 고정 아님")
ms.clear_account(sd)
# 규칙 2 — 상태 없음·낡음·windows 없음/깨짐 → 지금 규칙(기본 b)
check(mac.pick_account(sd, N, None) == ("b", "no-usage"), "state.json 없음")
check(mac.pick_account(sd, N, S({"a": W(1, 1, 3)}, at=N - 901)) == ("b", "no-usage"), "15분 넘게 낡음")
check(mac.pick_account(sd, N, {"at": N, "freeAt": {}}) == ("b", "no-usage"), "windows 없음")
check(mac.pick_account(sd, N, {"at": N, "windows": ["x"]}) == ("b", "no-usage"), "windows 깨짐")
st.write_text(_j.dumps(S({"a": W(1, 1, 3), "b": W(80, 80, 3)}, at=time.time())))
check(mac.pick_account(sd, time.time())[0] == "a", "state=None 이면 파일을 읽는다")
st.unlink()
# 지금 규칙 경로는 부작용이 없다 — b 가 바닥(freeAt)이면 launch_account 처럼 a 로 가되 계정 파일은 안 쓴다
fa = {"at": time.time(), "freeAt": {"b": time.time() + 999}}; st.write_text(_j.dumps(fa))
check(mac.pick_account(sd, time.time()) == ("a", "no-usage"), "지금 규칙도 freeAt 을 따른다"); st.unlink()
check(not (sd / "account").exists() and not (sd / "account-origin").exists(), "pick 은 계정 파일을 안 건드린다")
# 규칙 3~4 — 90% 이상 제외, 점수 최대
check(mac.pick_account(sd, N, S({"a": W(10, 20, 3), "b": W(10, 50, 3), "c": W(10, 90, 3)})) == ("a", "headroom"), "남은 % 가 큰 쪽")
check(mac.pick_account(sd, N, S({"a": W(90, 10, 3), "b": W(10, 50, 3), "c": W(10, 50, 3)}))[0] == "b", "5시간 90% 는 제외")
check(mac.pick_account(sd, N, S({"a": W(89.9, 10, 3), "b": W(10, 50, 3)}))[0] == "a", "5시간 89.9% 는 후보")
check(mac.pick_account(sd, N, S({"a": W(10, 90, 3), "b": W(10, 50, 3)}))[0] == "b", "주간 90% 는 제외")
# 리셋이 가까운 쪽이 이긴다: a 남은 50%/1일=50, b 남은 80%/4일=20
check(mac.pick_account(sd, N, S({"a": W(10, 50, 1), "b": W(10, 20, 4)}))[0] == "a", "리셋 가까운 계정이 이김")
# 0.5일 하한: a 남은 15%/0.1일 → 하한 0.5 로 30(하한 없으면 150), b 남은 40%/1일=40 → b
check(mac.pick_account(sd, N, S({"a": W(10, 85, 0.1), "b": W(10, 60, 1)}))[0] == "b", "0.5일 하한: 임박해도 점수가 부풀지 않는다")
# 하한 안쪽끼리는 동점(하한 없으면 b 가 이김) → order(a 먼저)
check(mac.pick_account(sd, N, S({"a": W(10, 70, 0.5), "b": W(10, 70, 0.25)}))[0] == "a", "하한 안쪽은 같은 점수")
# 동점은 order 순
order.write_text("c b a\n")
check(mac.pick_account(sd, N, S({"a": W(10, 50, 2), "b": W(10, 50, 2), "c": W(10, 50, 2)})) == ("c", "headroom"), "동점은 order 순")
# -c 는 점수가 좋아도 뺀다
order.write_text("b -c\n")
check(mac.pick_account(sd, N, S({"a": W(10, 50, 3), "b": W(10, 60, 3), "c": W(0, 0, 3)}))[0] == "a", "-c 제외")
# 토큰 없는 계정(z)은 후보가 아니다 · windows 에 없는 계정은 판단 못 해 뺀다
check(mac.pick_account(sd, N, S({"a": W(10, 60, 3), "b": W(10, 70, 3), "z": W(0, 0, 3)}))[0] == "a", "토큰 없는 계정 제외")
check(mac.pick_account(sd, N, S({"a": W(10, 60, 3)}))[0] == "a", "창을 모르는 b 는 뺀다")
# 규칙 5 — 후보 없음 → 지금 규칙(기본 b)
check(mac.pick_account(sd, N, S({"a": W(95, 10, 3), "b": W(10, 95, 3)})) == ("b", "all-busy"), "다 바쁘면 지금 규칙")
check(not (sd / "account").exists() and not (sd / "account-origin").exists(), "pick 은 끝까지 계정 파일을 안 건드린다")
st.unlink(missing_ok=True); order.unlink(); cf.unlink(); ms.clear_account(sd); (ms.accounts_dir() / "default").unlink()

if fails:
    print("FAIL:\n  " + "\n  ".join(fails)); raise SystemExit(1)
PY
echo "PASS test-account-failover"
