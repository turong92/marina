#!/usr/bin/env bash
# 진행 글 안의 진행 줄은 메시지 하나를 고쳐 쓴다.
#   형(2026-12-03): «중구난방 여기저기 글 써지고 계속 진행상황 찍는 것도 거슬리긴 하는데»
#  - 지시(mid)당 진행 메시지 하나 — 첫 줄은 POST(알림 없이·멘션 없이), 그 뒤는 그 메시지를 PATCH
#  - 내용: `⏳ 지금 줄` + 앞 줄 최대 3개를 `-# · 줄`(최근 것 위) + `-# 시작 HH:MM · N분째`, 1900자 안
#  - 상태: 방 상태 폴더 progress-live.json {mid: {msg, tid, lines, t0, project}}
#  - PATCH 404 → 새 글 / 닫힌 스레드(400) → 열고 다시 고침 / 그 밖의 오류 → 새 글 없이 기록만
#  - 지시가 끝나면 머리를 ✅ 로 — 닫기 전에, 그 방의 봇 토큰으로. 일시 오류면 done 이 아니다(다음 기회에 다시)
#  - 끝나는 길: complete_post · close_instruction · _archive_threads · 봇의 _rearchive
#  - 같은 방의 MCP·데몬·Stop 훅이 겹쳐도 첫 POST 는 하나(progress.lock)
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/session_fixture.sh"
start_fake_discord
fail() { echo "FAIL: $*"; exit 1; }
printf '{"projects":{}}\n' > "$MARINA_CLAUDE_JSON"
msess new proj feat/p --no-start >/dev/null 2>&1 || fail "new"

PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - "$FD" <<'PY'
import json, os, re, sys, threading
from pathlib import Path
import marina_session as ms
import marina_discord_bot as mb
import marina_discord_roles
fd = Path(sys.argv[1])
fails = []
def check(cond, msg):
    if not cond: fails.append(msg)
def log():
    return [json.loads(l) for l in (fd / "log.jsonl").read_text().splitlines()]
rec = ms.find_session("proj/feat/p")
sd = Path(rec["stateDir"])
os.environ["DISCORD_STATE_DIR"] = str(sd)
def tid_of(mid):
    return str(json.loads((sd / "threads.json").read_text())[mid])
def live():
    return json.loads((sd / "progress-live.json").read_text())
def posts(tid):
    return [x for x in log() if x["m"] == "POST" and x["p"] == f"/channels/{tid}/messages"]
def edits(tid):
    return [x for x in log() if x["m"] == "PATCH" and re.fullmatch(rf"/channels/{tid}/messages/\d+", x["p"])]
def idx(pred):
    return next((i for i, x in enumerate(log()) if pred(x)), None)
def dc():
    return ms.Discord(ms.read_token(ms.load_config()))

# ── 1. 첫 줄은 POST, 그 뒤는 같은 메시지를 PATCH ─────────────────────────────
ms._progress(rec, {"message_id": "9101", "text": "첫 줄 @everyone"})
tid = tid_of("9101")
p = posts(tid)
check(len(p) == 1 and p[0]["b"]["content"].startswith("⏳ 첫 줄"), f"첫 줄은 POST: {p}")
check(p and p[0]["b"].get("flags") == 4096 and p[0]["b"].get("allowed_mentions") == {"parse": []}, "알림 없이·멘션 없이")
ms._progress(rec, {"message_id": "9101", "text": "둘째 줄"})
p, e = posts(tid), edits(tid)
check(len(p) == 1, f"둘째 줄은 새 메시지가 아니다: {len(p)}")
check(len(e) == 1 and e[0]["p"].endswith("/" + live()["9101"]["msg"]), f"같은 메시지를 PATCH: {e}")
body = e[0]["b"]["content"] if e else ""
check(body.startswith("⏳ 둘째 줄") and "-# · 첫 줄" in body, f"머리는 지금 줄, 앞 줄은 작게: {body!r}")
check(re.search(r"-# 시작 \d\d:\d\d · \d+분째$", body), f"끝 줄: {body!r}")
check(e and e[0]["b"].get("allowed_mentions") == {"parse": []}, "고칠 때도 멘션 없이")
lv = live()["9101"]
check(set(lv) >= {"msg", "tid", "lines", "t0", "project"} and lv["tid"] == tid and lv["project"] == "proj", f"progress-live.json: {lv}")

# ── 2. 앞 줄은 최대 3개, 최근 것이 위 ────────────────────────────────────────
for t in ("셋째", "넷째", "다섯째"):
    ms._progress(rec, {"message_id": "9101", "text": t})
body = edits(tid)[-1]["b"]["content"]
check(body.startswith("⏳ 다섯째"), f"머리: {body!r}")
check(0 < body.find("-# · 넷째") < body.find("-# · 셋째") < body.find("-# · 둘째"), f"최근 것이 위: {body!r}")
check("첫 줄" not in body, f"앞 줄은 3개까지: {body!r}")
ms._progress(rec, {"message_id": "9101", "text": "가" * 5000})
check(len(edits(tid)[-1]["b"]["content"]) <= 1900, "1900자 안")

# ── 3. 지워진 메시지(404)면 새 글, 그 id 로 이어 간다 ─────────────────────────
old = live()["9101"]["msg"]
(fd / "gone").write_text(old)
n = len(posts(tid))
ms._progress(rec, {"message_id": "9101", "text": "지워진 뒤"})
check(len(posts(tid)) == n + 1, "404 면 새 메시지 하나")
new = live()["9101"]["msg"]
check(new != old and posts(tid)[-1]["b"]["content"].startswith("⏳ 지워진 뒤"), f"새 id 로 갈아탄다: {old} → {new}")
(fd / "gone").unlink()

# ── 4. 닫힌 스레드(400 50083)면 열고 다시 고친다 — 새 글 없음 ──────────────────
dc()._req("PATCH", f"/channels/{tid}", {"archived": True})
n, ne = len(posts(tid)), len(edits(tid))
ms._progress(rec, {"message_id": "9101", "text": "닫힌 뒤"})
check(len(posts(tid)) == n, "닫혔다고 새 메시지를 만들지 않는다")
opened = idx(lambda x: x["m"] == "PATCH" and x["p"] == f"/channels/{tid}" and x["b"] == {"archived": False})
tries = [i for i, x in enumerate(log()) if x["m"] == "PATCH" and re.fullmatch(rf"/channels/{tid}/messages/\d+", x["p"])][ne:]
check(opened is not None and len(tries) == 2 and tries[0] < opened < tries[1], f"고치기 거절 → 스레드 열기 → 다시 고치기: {opened} {tries}")

# ── 5. 일시 오류(500)면 새 글 없이 기록만 ─────────────────────────────────────
(fd / "patch_msg_fail").write_text("500")
n = len(posts(tid))
ms._progress(rec, {"message_id": "9101", "text": "오류 중 줄"})
check(len(posts(tid)) == n, "일시 오류에 새 메시지를 만들지 않는다")
check(live()["9101"]["lines"][-1] == "오류 중 줄", f"줄은 기록: {live()['9101']['lines']}")
(fd / "patch_msg_fail").unlink()
ms._progress(rec, {"message_id": "9101", "text": "회복"})
body = edits(tid)[-1]["b"]["content"]
check(body.startswith("⏳ 회복") and "-# · 오류 중 줄" in body, f"다음엔 밀린 줄까지 보인다: {body!r}")

# ── 6. 동시에 불러도 첫 POST 는 하나 ──────────────────────────────────────────
ms._progress(rec, {"message_id": "9102", "text": "스레드 먼저"})
tid2 = tid_of("9102")
(sd / "progress-live.json").write_text(json.dumps({k: v for k, v in live().items() if k != "9102"}))
n = len(posts(tid2))
ts = [threading.Thread(target=ms._progress, args=(rec, {"message_id": "9102", "text": f"동시 {i}"})) for i in range(4)]
[t.start() for t in ts]; [t.join() for t in ts]
check(len(posts(tid2)) == n + 1, f"동시 호출에도 새 메시지는 하나: {len(posts(tid2)) - n}")
check(len(live()["9102"]["lines"]) >= 4, f"줄은 하나도 안 잃는다: {live()['9102']['lines']}")

# ── 7. 끝나는 길마다 닫기 전에 ✅ ─────────────────────────────────────────────
def check_done_before_close(mid, label):
    t = tid_of(mid)
    done = idx(lambda x: x["m"] == "PATCH" and re.fullmatch(rf"/channels/{t}/messages/\d+", x["p"]) and x["b"]["content"].startswith("✅"))
    closed = idx(lambda x: x["m"] == "PATCH" and x["p"] == f"/channels/{t}" and x["b"].get("archived") is True)
    check(done is not None and closed is not None and done < closed, f"{label}: 닫기 전에 ✅ ({done} < {closed})")
    check(live()[mid].get("done"), f"{label}: done 기록")
# complete_post
ms._progress(rec, {"message_id": "9201", "text": "작업 시작"}); ms._progress(rec, {"message_id": "9201", "text": "거의 끝"})
ms.complete_post(dc(), sd, "9201", "다 했어")
check_done_before_close("9201", "complete_post")
check(edits(tid_of("9201"))[-1]["b"]["content"].startswith("✅ 거의 끝"), "머리만 ✅ 로, 줄은 그대로")
# close_instruction
ms._progress(rec, {"message_id": "9202", "text": "하는 중"})
ms.close_instruction(rec, sd, dc(), "9202")
check_done_before_close("9202", "close_instruction")
# _archive_threads(턴 끝)
ms._progress(rec, {"message_id": "9203", "text": "턴 끝 전"})
others = set(json.loads((sd / "threads.json").read_text())) - {"9203"}
ms._archive_threads(rec, dc(), keep=others)
check_done_before_close("9203", "_archive_threads")
# 봇의 _rearchive — 끝난 글에 늦게 온 줄이 ⏳ 를 되살린 뒤 다시 닫을 때
ms._progress(rec, {"message_id": "9204", "text": "본 줄"})
ms.complete_post(dc(), sd, "9204", "끝")
ms._progress(rec, {"message_id": "9204", "text": "늦은 줄"})
t4 = tid_of("9204")
check(edits(t4)[-1]["b"]["content"].startswith("⏳ 늦은 줄") and not live()["9204"].get("done"), "늦은 줄이 ⏳ 를 되살린다")
n = len(log())
marina_discord_roles._rearchive(rec, "9204", restore_tag="완료")
tail = log()[n:]
d_i = next((i for i, x in enumerate(tail) if x["m"] == "PATCH" and "/messages/" in x["p"] and x["b"]["content"].startswith("✅ 늦은 줄")), None)
c_i = next((i for i, x in enumerate(tail) if x["m"] == "PATCH" and x["p"] == f"/channels/{t4}" and x["b"].get("archived") is True), None)
check(d_i is not None and c_i is not None and d_i < c_i, f"_rearchive: 닫기 전에 ✅ ({d_i} < {c_i})")

# ── 8. ✅ 고치기가 일시 오류면 done 이 아니다 / 404·403 이면 done ──────────────
ms._progress(rec, {"message_id": "9301", "text": "끝낼 일"})
(fd / "patch_msg_fail").write_text("500")
ms.finish_progress(sd, "9301")
check(not live()["9301"].get("done"), "500: done 아님")
(fd / "patch_msg_fail").unlink()
n = len(edits(tid_of("9301")))
ms.finish_progress(sd, "9301")
check(live()["9301"].get("done") and len(edits(tid_of("9301"))) == n + 1, "다음 기회에 다시 해서 done")
ms.finish_progress(sd, "9301")
check(len(edits(tid_of("9301"))) == n + 1, "done 이면 다시 고치지 않는다")
for mid, mode in (("9302", "403"), ("9303", "gone")):
    ms._progress(rec, {"message_id": mid, "text": "x"})
    if mode == "gone":
        (fd / "gone").write_text(live()[mid]["msg"])
    else:
        (fd / "patch_msg_fail").write_text("403")
    ms.finish_progress(sd, mid)
    check(live()[mid].get("done"), f"{mode}: 더 할 수 없으니 done")
    for f in ("gone", "patch_msg_fail"):
        (fd / f).unlink(missing_ok=True)

# ── 9. 세션(방)의 봇 토큰으로 쓰고 ✅ 도 그 토큰으로 — 전역 토큰 dc 가 넘어와도 ─────
Path(os.environ["MARINA_HOME"], "proj-token.env").write_text("DISCORD_BOT_TOKEN=proj-bot-token\n")
(fd / "extra_tokens").write_text("proj-bot-token")
cfgp = Path(os.environ["MARINA_HOME"]) / "discord.json"
cfg = json.loads(cfgp.read_text()); cfg["projects"]["proj"]["tokenFile"] = str(Path(os.environ["MARINA_HOME"]) / "proj-token.env")
cfgp.write_text(json.dumps(cfg))
ms._progress(rec, {"message_id": "9401", "text": "방 봇으로"})
ms._progress(rec, {"message_id": "9401", "text": "두 번째"})
t9 = tid_of("9401")
check(posts(t9)[0]["a"] == "Bot proj-bot-token" and edits(t9)[0]["a"] == "Bot proj-bot-token", "쓰기·고치기는 방의 봇 토큰")
ms.complete_post(dc(), sd, "9401", "끝")      # dc() = 전역 토큰
done = [x for x in edits(t9) if x["b"]["content"].startswith("✅")]
check(done and done[-1]["a"] == "Bot proj-bot-token", f"✅ 도 방의 봇 토큰: {[x['a'] for x in done]}")

# ── 10. progress.lock 을 못 잡으면 잠금 없이 POST 하지 않는다(새 글 두 개 방지) — 이번 줄은 버린다 ──
import fcntl
check(ms.PROGRESS_LOCK_WAIT >= 20.0, "기본 대기는 20초 이상")
ms.PROGRESS_LOCK_WAIT = 0.3                 # 테스트만 짧게
held = open(sd / "progress.lock", "w"); fcntl.flock(held, fcntl.LOCK_EX)
n0 = len(log())
ms._progress(rec, {"message_id": "9501", "text": "잠금 때문에 못 쓴다"})
check(posts(tid_of("9501")) == [], "잠금을 못 잡으면 진행 메시지를 POST 하지 않는다")
check("9501" not in live(), "버린 줄은 기록도 안 한다")
fcntl.flock(held, fcntl.LOCK_UN); held.close()

if fails:
    print("FAIL:\n  " + "\n  ".join(fails)); sys.exit(1)
PY
echo "PASS test-progress-live"
