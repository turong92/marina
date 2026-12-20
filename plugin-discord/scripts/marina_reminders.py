"""방 알림 — 한 번만 울리는 알림 장부·때 읽기·등록·취소"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import contextlib
import datetime
import json
import re
import time
import uuid
import marina_room_store as mst


REMINDERS = "reminders.json"        # 한 번만 울리는 알림 예약 — 매일 같은 시각은 brief.json(아침 브리핑)이 맡는다


REMINDERS_MAX = 50                  # 방 하나가 들 수 있는 예약 수


REMIND_LATE_S = 2 * 3600.0          # 이만큼 늦으면 '늦었다'고 알려 주고 보낸다(맥이 꺼져 있었던 등)


REMIND_GIVEUP_S = 24 * 3600.0       # 이만큼 지난 건 보내지 않는다 — 지난 알림이 다음날 울리면 더 헷갈린다


REMIND_TRIES = 8                    # 보내다 실패하면 이만큼까지 다시(백오프와 함께 — 재시작 중 1~2분에 버리지 않게)


REMIND_BACKOFF_S = 60.0             # 실패 뒤 다시 해 볼 때까지 — tries 에 따라 배로, REMIND_BACKOFF_MAX_S 까지


REMIND_BACKOFF_MAX_S = 1800.0


REMIND_MAX_AHEAD_S = 366 * 86400.0  # 이보다 먼 미래는 받지 않는다(오타로 2099년을 넣는 것 방지)


REMIND_POLL_S = 30.0                # 데몬이 알림 때를 보는 주기 — at 이 분 단위라 이보다 늦지 않게


_WHEN_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})$")


def reminders_path() -> Path:
    import marina_session as ms
    return mst.marina_home() / REMINDERS


@contextlib.contextmanager
def reminders_lock() -> Any:
    """`reminders.json` 을 읽고 쓰는 **모든** 경로가 이 잠금 안에서 한다 — 보내는 쪽이 say 를 기다리는
    동안(최대 30분) 방이 예약을 더 하면, 끝에서 옛 스냅샷을 통째로 쓰며 그 예약이 사라졌다(리뷰 C1).
    보내기 자체는 잠금 밖에서 하고, 한 건의 결과만 이 잠금 안에서 반영한다.
    **기다리는 잠금이고 다시 들어갈 수 없다(flock)** — 이 안에서 또 이 잠금을 잡는 함수를
    (예: _update_one) 부르면 그 방은 영구히 멈춘다."""
    import marina_session as ms
    import fcntl
    mst.marina_home().mkdir(parents=True, exist_ok=True)
    f = open(mst.marina_home() / "reminders.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield f
    finally:
        f.close()


def load_reminders() -> list[dict[str, Any]]:
    """예약 목록(이른 것부터). 깨졌으면 빈 목록 — 알림 때문에 데몬이 멈추지 않게.
    **id 가 없는 줄은 들이지 않는다** — 보내는 쪽이 id 로 그 한 건만 고치므로, id 가 없으면
    보낸 뒤에도 목록에 남아 30초마다 영구히 다시 보낸다(리뷰 A)."""
    try:
        d = json.loads(reminders_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = [r for r in d if isinstance(r, dict) and r.get("id") and r.get("ref")
            and r.get("at") and r.get("text")] if isinstance(d, list) else []
    seen: set[str] = set()                      # 손으로 고쳐 id 가 겹치면 _update_one 이 둘 다 건드린다
    rows = [r for r in rows if not (str(r["id"]) in seen or seen.add(str(r["id"])))]
    rows.sort(key=lambda r: str(r.get("at")))
    return rows


def save_reminders(rows: list[dict[str, Any]]) -> None:
    import marina_session as ms
    mst._write_json(reminders_path(), rows)


def parse_when(when: str) -> "datetime.datetime":
    """'2026-10-27T09:30' 또는 '2026-10-27 09:30' 만 받는다 — 상대적인 말('내일')은 부르는 쪽이 날짜로 바꿔 넘긴다."""
    import marina_session as ms
    m = _WHEN_RE.match(str(when).strip())
    if not m:
        raise mst.SessionError("시각은 '2026-10-27 09:30' 처럼 날짜와 시:분으로 줘")
    y, mo, d, h, mi = (int(x) for x in m.groups())
    try:
        return datetime.datetime(y, mo, d, h, mi)
    except ValueError:
        raise mst.SessionError("없는 날짜·시각이야") from None


def _remind_at(rec: dict[str, Any], args: dict[str, Any]) -> str:
    """한 번만 울리는 알림을 예약한다. 그 시각에 마리나가 이 방에 글을 넣고, 세션이 상대에게 알린다."""
    import marina_session as ms
    ref = f"{rec.get('project')}/{rec.get('task')}"
    text = " ".join(str(args.get("text") or "").split())
    if not text:
        raise mst.SessionError("알릴 내용(text)이 필요해")
    if len(text) > 500:
        raise mst.SessionError("알릴 내용은 500자까지야")
    at = parse_when(str(args.get("when") or ""))
    now = datetime.datetime.now()
    if at <= now:
        raise mst.SessionError(f"지난 시각이야(지금 {now:%Y-%m-%d %H:%M}) — 앞으로의 시각을 줘")
    if (at - now).total_seconds() > REMIND_MAX_AHEAD_S:
        raise mst.SessionError("1년 뒤까지만 예약할 수 있어 — 연도를 잘못 쓴 게 아닌지 봐")
    rid = uuid.uuid4().hex[:6]
    with reminders_lock():
        rows = load_reminders()
        if len([r for r in rows if r.get("ref") == ref]) >= REMINDERS_MAX:
            raise mst.SessionError(f"이 방 예약이 {REMINDERS_MAX}개 꽉 찼어 — 필요 없는 걸 먼저 지워(remind_cancel)")
        rows.append({"id": rid, "ref": ref, "channelId": str(rec.get("channelId") or ""),
                     "at": at.strftime("%Y-%m-%dT%H:%M"), "text": text, "madeAt": time.time()})
        save_reminders(rows)
    return (f"예약했어: {at:%m월 %d일 %H:%M} — \"{text}\" (번호 {rid})\n"
            "그 시각에 마리나가 이 방에 넣어 줄 테니, 그때 상대에게 알려 주면 돼. 지우려면 remind_cancel 에 이 번호를.")


def _remind_list(rec: dict[str, Any], args: dict[str, Any]) -> str:
    ref = f"{rec.get('project')}/{rec.get('task')}"
    mine = [r for r in load_reminders() if r.get("ref") == ref]
    if not mine:
        return "예약해 둔 알림이 없어"
    return "\n".join(f"- {r['at'].replace('T', ' ')} · {r['text']} (번호 {r.get('id') or '?'})" for r in mine)


def _remind_cancel(rec: dict[str, Any], args: dict[str, Any]) -> str:
    import marina_session as ms
    ref, rid = f"{rec.get('project')}/{rec.get('task')}", str(args.get("id") or "").strip()
    if not rid:
        raise mst.SessionError("지울 예약 번호(id)가 필요해 — remind_list 로 확인해")
    with reminders_lock():
        rows = load_reminders()
        gone = [r for r in rows if r.get("ref") == ref and str(r.get("id")) == rid]
        if not gone:
            raise mst.SessionError(f"이 방에 번호 {rid} 예약이 없어")
        save_reminders([r for r in rows if not (r.get("ref") == ref and str(r.get("id")) == rid)])
    return f"지웠어: {gone[0]['at'].replace('T', ' ')} · {gone[0]['text']}"
