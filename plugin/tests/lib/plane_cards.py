"""Plane 지시 카드 시험 — test-plane.sh 의 cards 섹션이 부른다(파일 800줄 상한 때문에 본문만 여기 둔다).
room-events 의 new-session 줄 하나 = 지시 카드 하나(parent=방 카드), current 카드가 방 상태·턴 끝/📤 댓글을 받는다."""
from plane_env import *


def ext(task, project="marina"):
    return "%s/%s@%d" % (project, task, T0 - 100)

def ns(e, frm, new, text, mid="m1", ch="c1", ts=1.0):
    e.event(None, None, None, raw=json.dumps({"ts": ts, "type": "new-session", "from": frm, "old": "o", "new": new,
                                             "mid": mid, "ch": ch, "text": text, "why": "새 지시"}, ensure_ascii=False))

def cards(e):
    return [i for i in e.fp.issues().values() if "#" in (i["external_id"] or "")]

def room_issue(e, task):
    return e.fp.issues()[e.state()["links"][ext(task)]["issueId"]]

def setup_env(**kw):
    e = Env(**kw)
    e.room("a", **{"turn-at": str(T0 + 1)})          # 일하는 중
    e.room("b")
    e.sync(T0 + 60)
    return e

def card_comments(e, c):
    return [x["comment_html"] for x in e.fp.comments() if x["issue"] == c["id"]]

# 1) new-session → 카드 1개 — 제목=첫 줄(빈 줄 건너뜀), parent=방 카드, 진행 중, 본문 이스케이프, external_id=<방>#<sid>, 대상 아닌 방·줄 없는 방은 그대로
e = setup_env()
try:
    ns(e, "marina/a", "s1", "\n\n로그인 고쳐줘\n<b>둘째</b> 줄")
    ns(e, "other/zzz", "sx", "대상 밖 방")
    r = e.sync(T0 + 120)
    cs = cards(e)
    ra = room_issue(e, "a")
    check(len(cs) == 1 and r["created"] == 1, f"카드 1개: {len(cs)} {r}")
    c = cs[0]
    check(c["name"] == "로그인 고쳐줘" and c.get("parent") == ra["id"] and c["external_id"] == ext("a") + "#s1", f"제목·parent·ext: {c}")
    check(issue_state_name(e, c["id"]) == "진행 중" and "&lt;b&gt;둘째&lt;/b&gt;" in c["description_html"] and "<b>" not in c["description_html"], f"상태·이스케이프: {c['description_html']}")
    lk = e.state()["links"][ext("a")]
    check(lk["current"] == "s1" and lk["cards"]["s1"]["issueId"] == c["id"], f"link current·cards: {lk}")
    check("cards" not in e.state()["links"][ext("b")] and e.state()["eventsOffset"] == (e.home / "room-events.jsonl").stat().st_size,
          "줄 없는 방은 그대로, 대상 밖 방 줄은 건너뛰고 오프셋 끝")
    # 2) 같은 판 재실행은 쓰기 0, state.json 을 지우고 오프셋을 되돌려도 카드가 안 늘어난다(409)
    e.fp.clear_log(); e.sync(T0 + 180)
    check(not e.writes(), f"재실행 쓰기 0: {e.writes()}")
    (e.home / "plane" / "state.json").unlink(); e.sync(T0 + 240)
    st = e.state(); st["eventsOffset"] = 0; (e.home / "plane" / "state.json").write_text(json.dumps(st)); e.sync(T0 + 300)
    check(len(cards(e)) == 1 and e.state()["links"][ext("a")].get("current") == "s1", f"state 지워도 카드 1개: {len(cards(e))}")

    # 3) 턴 끝 댓글·📤 은 current 카드에만, 상태는 current 카드도 방을 따름(리뷰)
    (e.home.parent / "sd" / "marina-a" / "stopped-at").write_text(str(T0 + 400))
    e.event("marina/a", "marina/b", "빌드 확인")
    e.sync(T0 + 500)
    c = cards(e)[0]
    cc = card_comments(e, c)
    check(len(cc) == 2 and any("턴 끝" in x for x in cc) and any("📤" in x for x in cc) and not e.comments_of(ext("a")), f"댓글이 카드에만: {cc} 방={e.comments_of(ext('a'))}")
    check(issue_state_name(e, c["id"]) == "리뷰" and issue_state_name(e, room_issue(e, "a")["id"]) == "리뷰", "current 카드도 방 상태(리뷰)")

    # 4) 새 지시 s2 → 카드 2개, 옛 s1 로 돌아가는 줄은 새 카드 없이 current 만 바뀜(호출 0)
    sd = e.home.parent / "sd" / "marina-a"
    s1 = cards(e)[0]
    (sd / "turn-at").write_text(str(T0 + 540))        # 새 지시로 방이 다시 일하는 중 — 같은 판에 new-session 줄도 보인다
    ns(e, "marina/a", "s2", "둘째 지시", mid="m2")
    e.sync(T0 + 560)
    s2 = next(i for i in cards(e) if i["external_id"].endswith("#s2"))
    check(len(cards(e)) == 2 and e.state()["links"][ext("a")]["current"] == "s2", "s2 카드, current=s2")
    check(issue_state_name(e, s1["id"]) == "리뷰" and issue_state_name(e, s2["id"]) == "진행 중", "옛 카드는 리뷰로 남고 새 카드가 진행 중")
    (sd / "stopped-at").write_text(str(T0 + 580)); e.sync(T0 + 590)       # 짧은 턴 — 턴 끝 댓글은 s2 에만
    check(len(card_comments(e, s1)) == 2 and len(card_comments(e, s2)) == 1 and not e.comments_of(ext("a")), "턴 끝 댓글은 새 current 카드에만")
    ns(e, "marina/a", "s1", "다시 옛 글", mid="m3")
    e.fp.clear_log(); e.sync(T0 + 620)
    check(len(cards(e)) == 2 and e.state()["links"][ext("a")]["current"] == "s1" and not e.writes(), f"옛 sid 로 복귀: 카드 {len(cards(e))} 쓰기 {e.writes()}")

    # 5) 방이 사라지면 방 카드·current 카드 둘 다 취소(옛 s2 카드는 그대로)
    e.recs.remove(next(r for r in e.recs if r["task"] == "a")); e.save()
    e.sync(T0 + 680)
    s1 = next(i for i in cards(e) if i["external_id"].endswith("#s1"))
    check(issue_state_name(e, s1["id"]) == "취소" and issue_state_name(e, room_issue(e, "a")["id"]) == "취소", "방 카드·current 카드 취소")
finally:
    e.stop()

# 6) 빈 text 는 '지시 <시각>' 폴백, 긴 첫 줄은 255자, discordGuildId 가 있으면 Discord 링크
e = setup_env()
try:
    e.cfg(discordGuildId="G1")
    ns(e, "marina/a", "s1", "", mid="m9", ch="c9")
    ns(e, "marina/a", "s2", "가" * 300)
    e.sync(T0 + 120)
    by = {i["external_id"].rpartition("#")[2]: i for i in cards(e)}
    check(by["s1"]["name"].startswith("지시 ") and "https://discord.com/channels/G1/c9/m9" in by["s1"]["description_html"], f"빈 text 폴백·링크: {by['s1']}")
    check(len(by["s2"]["name"]) == 255, "제목 255자")
finally:
    e.stop()

# 7) 방 카드가 아직 없으면 줄을 미룬다(오프셋 그대로) — 등록되면 같은 판에서 카드가 생긴다
e = Env(run_setup=False)
try:
    e.cfg(projects={"marina": "NOPE"})
    e.room("a")
    e.sync(T0 + 30)
    ns(e, "marina/a", "s1", "미뤄진 지시", ts=T0 + 40)
    e.sync(T0 + 60)
    check(not cards(e) and e.state()["eventsOffset"] == 0, f"방 카드 없으면 미룸: {len(cards(e))} {e.state()['eventsOffset']}")
    e.cfg(projects={"marina": "MAR"}); ps.setup(e.home, e.client)
    e.sync(T0 + 120)
    check(len(cards(e)) == 1 and e.state()["eventsOffset"] > 0, "방 카드가 생긴 뒤 카드 생성·오프셋 이동")
finally:
    e.stop()

# 7b) 등록이 계속 실패하는 방의 줄은 10분 뒤 버린다 — 그 뒤 다른 방의 📤 가 막히지 않는다
e = Env(run_setup=False)
try:
    e.cfg(projects={"marina": "NOPE", "ovation": "OVA"}); ps.setup(e.home, e.client)
    e.room("a"); e.room("c", project="ovation")
    e.sync(T0 + 30)
    ns(e, "marina/a", "s1", "영영 못 만드는 방", ts=T0 + 40)
    e.event("ovation/c", "marina/a", "뒤 줄")
    e.sync(T0 + 60)
    check(not e.comments_of(ext("c", "ovation")) and e.state()["eventsOffset"] == 0, "기한 안에는 뒤 줄도 대기")
    e.sync(T0 + 40 + ps.DEFER_MAX + 1)
    check(len(e.comments_of(ext("c", "ovation"))) == 1 and not cards(e) and e.state()["eventsOffset"] > 0, "기한 뒤 버리고 뒤 줄 처리")
finally:
    e.stop()

# 8) 카드 생성 중 PlaneDown — 오프셋 그대로, 되살아나면 그 줄부터 한 장
e = setup_env()
try:
    ns(e, "marina/a", "s1", "내려간 사이")
    e.fp.mode("503")
    r = e.sync(T0 + 120)
    check(r["down"] and e.state()["eventsOffset"] == 0 and not cards(e), f"PlaneDown: 오프셋 그대로 {r}")
    e.fp.mode("off"); e.sync(T0 + 180)
    check(len(cards(e)) == 1, "되살아나면 한 장")
finally:
    e.stop()

print("")
print("FAILED: %d" % len(fails) if fails else "PASS test-plane cards")
sys.exit(1 if fails else 0)
