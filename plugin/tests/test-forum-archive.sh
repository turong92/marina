#!/usr/bin/env bash
# 완료된 포럼 글은 하루 지나면 '완료' 보관 포럼으로 옮긴다(삭제 대신 복사 후 원본 삭제).
#   형(2026-12-03): «삭제 대신 완료 포럼으로 옮기기»
#  - 대상: forum-posts.json 의 봇 포럼 글 중 태그 '완료' 로 닫힌 지 24시간 지난 것. set_post_state 가 완료로 바꿀 때 doneAt 을 적는다.
#    doneAt 이 없는 옛 완료 글은 처음 본 시각을 doneAt 으로 적고 그때부터 24시간
#  - 같은 카테고리의 '<포럼 이름>-완료' 포럼을 찾거나 만들어 holder 의 forumArchiveChannelId 에 적는다
#  - 원본 제목 그대로 새 글 — 본문은 원본의 메시지들(시작·답·진행 글 최종본, 시간순)을 이어 1~3 메시지로(알림·멘션 없음)
#  - 그 다음 원본 DELETE. 403(스레드 관리 권한 없음)이면 원본은 두고 다시 시도하지 않는다(그동안 다른 글도 복사하지 않는다)
#  - 한 번에 최대 5개 · 실패해도 데몬은 안 죽는다(봇 틱)
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/session_fixture.sh"
start_fake_discord
fail() { echo "FAIL: $*"; exit 1; }
printf '{"projects":{}}\n' > "$MARINA_CLAUDE_JSON"
msess new proj feat/p --no-start >/dev/null 2>&1 || fail "new"

PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - "$FD" <<'PY'
import json, os, re, sys, time
from pathlib import Path
import marina_session as ms
import marina_discord_bot as mb
import marina_discord_panel
fd = Path(sys.argv[1])
fails = []
def check(cond, msg):
    if not cond: fails.append(msg)
def log(n=0):
    return [json.loads(l) for l in (fd / "log.jsonl").read_text().splitlines()][n:]
def cfg():
    return json.loads((Path(os.environ["MARINA_HOME"]) / "discord.json").read_text())
def fposts():
    return json.loads((Path(os.environ["MARINA_HOME"]) / "forum-posts.json").read_text())
rec = ms.find_session("proj/feat/p"); sd = Path(rec["stateDir"]); room = rec["channelId"]
def dc():
    return ms.Discord(ms.read_token(ms.load_config()))
def seed(tid, *rows):
    p = fd / "messages.json"
    cur = json.loads(p.read_text()) if p.exists() else {}
    cur[tid] = list(rows); p.write_text(json.dumps(cur))
def done_post(mid, answer="결과 요약"):
    ms._progress(rec, {"message_id": mid, "text": f"{mid} 시작"})
    tid = str(json.loads((sd / "threads.json").read_text())[mid])
    ms.complete_post(dc(), sd, mid, answer)
    return tid
def deletes(n=0):
    return [x["p"] for x in log(n) if x["m"] == "DELETE" and re.fullmatch(r"/channels/\d+", x["p"])]
NOW = time.time()

# ── 완료로 바뀔 때 doneAt 을 적는다 ──────────────────────────────────────────
tid = done_post("9001")
e = fposts()[tid]
check(e.get("tag") == "완료" and abs(float(e.get("doneAt") or 0) - NOW) < 60, f"완료 글에 doneAt: {e}")
seed(tid, {"id": tid, "content": "S-시작본문", "author": {"id": "BOT1"}},
     {"id": str(int(tid) + 1), "content": "✅ 결과 요약", "author": {"id": "BOT1"}},
     {"id": str(int(tid) + 2), "content": "✅ 9001 시작\n-# 시작 10:00 · 3분 걸림", "author": {"id": "BOT1"}})
title = next(x for x in log() if x["m"] == "POST" and x["p"].endswith("/threads") and "message" in x["b"])["b"]["name"]
n0 = len(log())

# ── 24시간 전엔 안 옮긴다 ────────────────────────────────────────────────────
check(ms.move_done_posts(now=NOW + 23 * 3600) == [] and len(log()) == n0 + len(log(n0)) and deletes(n0) == [], "23시간엔 아무것도 안 한다")
check(not [x for x in log(n0) if x["m"] == "POST"], f"23시간엔 복사도 포럼 만들기도 없다: {log(n0)}")

# ── 24시간 뒤엔 옮긴다 — 보관 포럼 만들기 · 새 글 · 원본 삭제 · 장부 정리 ─────────
moved = ms.move_done_posts(now=NOW + 25 * 3600)
tail = log(n0)
check(moved == [tid], f"옮긴 글: {moved}")
forums = [x for x in tail if x["m"] == "POST" and x["p"] == "/guilds/G1/channels" and x["b"].get("type") == 15]
fid = cfg()["projects"]["proj"]["forumChannelId"]
afid = cfg()["projects"]["proj"].get("forumArchiveChannelId")
check(len(forums) == 1 and forums[0]["b"]["name"] == f"{ms.FORUM_CHANNEL.format('proj')}-완료"
      and forums[0]["b"]["parent_id"] == cfg()["projects"]["proj"]["categoryId"], f"같은 카테고리에 '-완료' 포럼: {forums}")
check(afid and afid != fid, f"holder 에 forumArchiveChannelId: {cfg()['projects']['proj']}")
mk = [x for x in tail if x["m"] == "POST" and x["p"] == f"/channels/{afid}/threads"]
check(len(mk) == 1 and mk[0]["b"]["name"] == title, f"원본 제목 그대로 새 글: {mk}")
txt = (mk[0]["b"].get("message") or {}).get("content", "") if mk else ""
check("S-시작본문" in txt and "결과 요약" in txt and "3분 걸림" in txt and txt.index("S-시작본문") < txt.index("결과 요약") < txt.index("3분 걸림"),
      f"본문 = 원본 메시지들을 시간순으로: {txt!r}")
check(all(x["b"]["message"].get("flags") == 4096 and x["b"]["message"].get("allowed_mentions") == {"parse": []} for x in mk) and len(txt) <= 1900, "알림 없이·멘션 없이·1900자 안")
check(deletes(n0) == [f"/channels/{tid}"], f"원본 DELETE 한 번: {deletes(n0)}")
check(tid not in fposts(), "장부에서 뺀다")
check("9001" not in json.loads((sd / "threads.json").read_text()), "방의 지시→글 연결도 뺀다(늦은 줄이 지운 글로 가지 않게)")
check(ms.move_done_posts(now=NOW + 26 * 3600) == [], "한 번 옮긴 글은 다시 안 옮긴다")

# ── 진행중 글·방 고정 글은 건드리지 않는다 ────────────────────────────────────
ms._progress(rec, {"message_id": "9002", "text": "아직 하는 중"})
t_run = str(json.loads((sd / "threads.json").read_text())["9002"])
check(ms.move_done_posts(now=NOW + 90 * 3600) == [] and t_run in fposts(), "완료가 아닌 글은 안 옮긴다")

# ── doneAt 이 없는 옛 완료 글: 처음 본 시각부터 24시간 ──────────────────────────
t_old = done_post("9003")
def drop_done_at(posts):
    posts[t_old].pop("doneAt")
ms._update_forum_posts(drop_done_at)
seed(t_old, {"id": t_old, "content": "옛 글", "author": {"id": "BOT1"}})
check(ms.move_done_posts(now=NOW + 100 * 3600) == [], "처음 본 시각엔 옮기지 않는다")
check(abs(float(fposts()[t_old].get("doneAt") or 0) - (NOW + 100 * 3600)) < 1, f"처음 본 시각을 doneAt 으로: {fposts()[t_old]}")
check(ms.move_done_posts(now=NOW + 123 * 3600) == [], "23시간 뒤엔 아직")
check(ms.move_done_posts(now=NOW + 125 * 3600) == [t_old], "24시간 뒤엔 옮긴다")
check(len([x for x in log() if x["m"] == "POST" and x["p"] == "/guilds/G1/channels" and x["b"].get("type") == 15 and "완료" in x["b"]["name"]]) == 1,
      "보관 포럼은 한 번만 만든다")

# ── 한 번에 최대 5개 ─────────────────────────────────────────────────────────
many = [done_post(f"96{i:02d}") for i in range(7)]
for t in many:
    seed(t, {"id": t, "content": f"글 {t}", "author": {"id": "BOT1"}})
first = ms.move_done_posts(now=NOW + 200 * 3600)
check(len(first) == 5, f"한 번에 5개까지: {first}")
check(len(ms.move_done_posts(now=NOW + 200 * 3600)) == 2, "나머지는 다음 판에")

# ── 길면 3 메시지까지 — 첫 메시지는 글 시작, 나머지는 그 글에 이어 쓴다 ─────────────
t_long = done_post("9701")
seed(t_long, *[{"id": str(int(t_long) + i), "content": f"줄{i} " + "가" * 800, "author": {"id": "BOT1"}} for i in range(10)])
n0 = len(log())
check(ms.move_done_posts(now=NOW + 300 * 3600) == [t_long], "긴 글도 옮긴다")
mk = [x for x in log(n0) if x["m"] == "POST" and x["p"] == f"/channels/{afid}/threads"]
nt = str(json.loads((fd / "channels.json").read_text()) if False else "")
more = [x for x in log(n0) if x["m"] == "POST" and re.fullmatch(r"/channels/\d+/messages", x["p"]) and x["b"].get("flags") == 4096]
check(len(mk) == 1 and len(more) <= 2 and all(len(x["b"]["content"]) <= 1900 for x in more), f"1~3 메시지, 각 1900자 안: {len(more)}")

# ── 메시지가 100개를 넘는 글도 첫 메시지(시작 지시)가 복사본 머리에 ─────────────────
t_big = done_post("9901")
seed(t_big, *[{"id": str(int(t_big) + i), "content": "FIRST-MSG" if i == 0 else f"m{i}", "author": {"id": "BOT1"}} for i in range(150)])
n0 = len(log())
check(ms.move_done_posts(now=NOW + 350 * 3600) == [t_big], "메시지 150개 글도 옮긴다")
mk = [x for x in log(n0) if x["m"] == "POST" and x["p"] == f"/channels/{afid}/threads"]
check(mk and mk[0]["b"]["message"]["content"].startswith("FIRST-MSG") and "m149" in mk[0]["b"]["message"]["content"],
      f"첫 메시지가 머리에·마지막까지: {(mk[0]['b']['message']['content'][:30] if mk else None)!r}")

# ── 코덱스 글: 두 번 옮겨도 '-완료' 포럼은 한 번만 만든다(codex_cfg 는 사본 — holder 에 붙여 저장) ──
catid = cfg()["projects"]["proj"]["categoryId"]
cdx_forum = str(ms.Discord(ms.read_token(ms.load_config()))._req("POST", "/guilds/G1/channels", {"name": "📋codex-작업", "type": 15, "parent_id": catid})["id"])
c0 = ms.load_config(); c0["codex"] = {"categoryId": catid, "forumChannelId": cdx_forum}; ms.save_config(c0)
cdx = []
for i in range(2):
    t = str(dc()._req("POST", f"/channels/{cdx_forum}/threads", {"name": f"cdx{i}", "message": {"content": f"코덱스 {i}"}})["id"])
    ms.remember_forum_post(t, {"ref": "codex/x", "mid": f"c{i}", "channelId": "CX", "tag": "완료", "doneAt": NOW})
    cdx.append(t)
n0 = len(log())
check(ms.move_done_posts(now=NOW + 500 * 3600, limit=1) == [cdx[0]] and ms.move_done_posts(now=NOW + 500 * 3600, limit=1) == [cdx[1]], "코덱스 글 둘을 한 판씩 옮긴다")
made = [x for x in log(n0) if x["m"] == "POST" and x["p"] == "/guilds/G1/channels" and x["b"].get("type") == 15]
check(len(made) == 1 and (cfg().get("codex") or {}).get("forumArchiveChannelId"), f"'-완료' 포럼은 한 번만: {[x['b']['name'] for x in made]} {cfg().get('codex')}")

# ── 막힌 글 하나가 뒤 글을 막지 않는다 — 원본이 이미 없는 글·포럼 주인이 없는 글은 장부에서 빼고 넘어간다 ─────
t_gone = str(dc()._req("POST", f"/channels/{fid}/threads", {"name": "g", "message": {"content": "x"}})["id"])
dc()._req("DELETE", f"/channels/{t_gone}")
orphan_forum = str(dc()._req("POST", "/guilds/G1/channels", {"name": "남의포럼", "type": 15, "parent_id": catid})["id"])
t_orph = str(dc()._req("POST", f"/channels/{orphan_forum}/threads", {"name": "o", "message": {"content": "y"}})["id"])
for t, at in ((t_gone, NOW - 2000), (t_orph, NOW - 1000)):
    ms.remember_forum_post(t, {"ref": "proj/x", "mid": "z", "channelId": room, "tag": "완료", "doneAt": at})
t_ok = done_post("9950")
n0 = len(log())
check(ms.move_done_posts(now=NOW + 600 * 3600) == [t_ok], "앞의 막힌 글 둘이 있어도 뒤 글이 옮겨진다")
check(t_gone not in fposts() and t_orph not in fposts(), "원본 없는 글·주인 없는 포럼 글은 장부에서 뺀다")
check(f"/channels/{t_orph}" not in deletes(n0), "주인 없는 포럼의 글은 건드리지 않는다")

# ── 옮기는 도중 다시 열린 글은 지우지 않는다 ──────────────────────────────────
t_re = done_post("9960")
real_body = ms._archive_body
ms._archive_body = lambda d, t: (ms.set_post_state(d, t, tag="진행중"), "본문")[1]
n0 = len(log())
check(ms.move_done_posts(now=NOW + 700 * 3600) == [], "복사하는 사이 다시 열린 글은 옮긴 게 아니다")
ms._archive_body = real_body
check(f"/channels/{t_re}" not in deletes(n0) and t_re in fposts() and fposts()[t_re].get("tag") == "진행중", f"다시 열린 원본은 그대로: {deletes(n0)}")

# ── 삭제가 403 이면 원본은 두고 다시 시도하지 않는다 ───────────────────────────
(fd / "forbid_delete").write_text("1")
t_deny = done_post("9801")
seed(t_deny, {"id": t_deny, "content": "지울 수 없는 글", "author": {"id": "BOT1"}})
n0 = len(log())
check(ms.move_done_posts(now=NOW + 400 * 3600) == [], "삭제 못 하면 옮긴 게 아니다")
check(deletes(n0) == [f"/channels/{t_deny}"] and t_deny in fposts(), f"원본은 그대로·삭제는 한 번 시도: {deletes(n0)}")
n1 = len(log())
ms.move_done_posts(now=NOW + 410 * 3600)
check(deletes(n1) == [], f"하루 안엔 다시 시도하지 않는다: {deletes(n1)}")
t_next = done_post("9802")
n2 = len(log())
ms.move_done_posts(now=NOW + 410 * 3600)
check(not [x for x in log(n2) if x["m"] == "POST" and x["p"] == f"/channels/{afid}/threads"] and deletes(n2) == [],
      "권한이 없다고 알았으면 다른 글도 복사하지 않는다(복사본만 쌓이니까)")
ms.move_done_posts(now=NOW + 425 * 3600)       # 24시간 뒤 — 삭제만 다시 시도하고 같은 글을 또 복사하지 않는다
check(len([x for x in log() if x["m"] == "POST" and x["p"].endswith("/threads") and "지울 수 없는 글" in str((x["b"].get("message") or {}).get("content"))]) == 1,
      "권한이 없는 동안 같은 글의 복사본이 쌓이지 않는다")
(fd / "forbid_delete").unlink()

# ── 봇 틱: 주기를 지키고 실패해도 안 죽는다 ───────────────────────────────────
calls = []
real = ms.move_done_posts
ms.move_done_posts = lambda **kw: calls.append(kw) or []
t = marina_discord_panel.forum_archive_tick(-1e9, 1000.0)
check(t == 1000.0 and len(calls) == 1, f"주기가 되면 한 번: {t} {calls}")
check(marina_discord_panel.forum_archive_tick(t, t + 5) == t and len(calls) == 1, "주기 전엔 안 부른다")
def boom(**kw): raise RuntimeError("x")
ms.move_done_posts = boom
check(marina_discord_panel.forum_archive_tick(-1e9, 2000.0) == 2000.0, "실패해도 데몬은 계속")
ms.move_done_posts = real

if fails:
    print("FAIL:\n  " + "\n  ".join(fails)); sys.exit(1)
PY
echo "PASS test-forum-archive"
