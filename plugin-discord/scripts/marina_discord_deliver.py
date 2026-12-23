"""tmux 안 TUI 방(코덱스·제미나이)에 글을 넣는 흐름 — 엔진을 모르는 공통 모듈. 엔진 모듈은 입출력(화면 읽기·타자·기록 읽기)만 내놓고,
놓친 글을 넣는 판단·같은 글 두 번 넣기 금지·바쁨 판정·끊긴 답 판정은 여기 한 벌이다."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import marina_session as ms
import marina_room_store as mst
import marina_room_threads as mth


DELIVERED_KEEP = 200


def taken_sids(rec: dict[str, Any]) -> "set[str]":
    """다른 방이 이미 쓰는 sid — 새 기록(rollout 등)을 찾을 때 제외한다."""
    return {str(r.get("sessionId")) for r in ms.load_sessions() if r.get("sessionId") and r.get("stateDir") != rec.get("stateDir")}


def type_and_confirm(mod: Any, rec: dict[str, Any], name: str, text: str, marker: str, timeout: "float | None" = None) -> bool:
    """입력창에 text 를 넣고 접수를 확인한다 — marker 가 기록에 나오거나, 화면 대기열 글이 넣기 전보다 늘고 입력창이 비면 True(바쁠 때는 기록이 늦다).
    입력창에 글이 남아 있으면 Enter 를 다시(최대 3번). 호출자가 방 잠금을 쥐고 있어야 한다. 흐름은 한 벌이고 엔진은 입출력만 낸다 —
    mod 의 rollout_of·screen_of·queued_count·type_text·input_holds_text(읽기·타자), adopt_transcript(첫 입력 전 기록 찾기)·refresh_transcript(그 뒤 다시 찾기)·
    screen_accepted(화면만으로 접수로 볼 때)·confirm_timeout(기다릴 초)."""
    tr = mod.rollout_of(rec)
    offset = tr.stat().st_size if tr else 0
    t0 = time.time()
    queued_before = mod.queued_count(mod.screen_of(name))
    mod.type_text(name, text)
    if tr is None:
        tr = mod.adopt_transcript(rec, t0)
    wait = mod.confirm_timeout() if timeout is None else timeout
    start = time.time()
    deadline, resent, last_enter = start + wait, 0, start
    while True:
        if tr is None:
            tr = mod.refresh_transcript(rec)
        if tr is not None:
            try:
                with tr.open("rb") as fh:
                    fh.seek(offset)
                    if marker.encode() in fh.read():
                        return True
            except OSError:
                pass
        screen = mod.screen_of(name)
        if mod.screen_accepted(screen, marker, queued_before, tr is not None, time.time() - start):
            return True
        if resent < 3 and time.time() - last_enter >= 1.5 and mod.input_holds_text(screen):
            ms._tmux("send-keys", "-t", name, "Enter")
            resent, last_enter = resent + 1, time.time()
        if time.time() >= deadline:
            return False
        time.sleep(0.2)


def deliver_missed(rec: dict[str, Any], cfg: dict[str, Any], message: str = "", thread: str = "") -> str:
    """살아 있는 코덱스 방에 아직 안 넣은 글을 넣는다. nothing | delivered | failed:* | busy.
    같은 글 두 번 넣기 금지 = 방 잠금 + woke.json.delivered + rollout 의 seen_ids."""
    import marina_discord_bot as mb
    import marina_discord_wake as mw
    sd, name = Path(str(rec["stateDir"])), str(rec.get("tmux") or "")
    with ms.room_lock(sd, wait=30.0) as got:
        if not got:
            return "busy"
        if not ms.tmux_alive(name):
            return mw._wake_locked(rec, cfg, sd, str(message or ""), str(thread or ""), None)
        now = time.time()
        since = (mw.snowflake_ts(message) if str(message).isdigit() else now) - mw.WAKE_RECENT_S
        dc = mb._dc(cfg)
        try:
            msgs, _older = mw.missed(rec, dc, since, trigger=message, thread=thread)
        except mst.SessionError as exc:
            mb._log(f"codex deliver {rec.get('task')}: Discord 읽기 실패 {exc}")
            return "failed:discord"
        done = set(mw._woke(rec).get("delivered") or [])
        msgs = [m for m in msgs if str(m["id"]) not in done]
        if not msgs:
            return "nothing"
        last = msgs[-1]
        lch, lid = str(last.get("channel_id") or rec["channelId"]), str(last["id"])
        text = "\n".join(mw._tag(m, str(rec["channelId"])) for m in msgs)
        import marina_engine
        if not type_and_confirm(marina_engine.engine_of(rec), rec, name, text, lid):
            mb._log(f"codex deliver {rec.get('task')}: 전달 확인 실패 {lid}")
            try:
                dc.add_reaction(lch, lid, "\u26a0\ufe0f")
            except mst.SessionError:
                pass
            return "failed:unconfirmed"
        keep = (list(done) + [str(m["id"]) for m in msgs])[-DELIVERED_KEEP:]
        mw._save_woke(sd, at=now, ok=True, delivered=keep)
        return "delivered"


# ── 채널 플러그인이 없는 로컬 모델(젬마) 방 — 클로드 TUI 지만 디코 글을 마리나가 입력창에 친다 ──
LOCAL_NO_FILES = "[첨부가 있지만 이 방에는 안 들어왔어 — 파일은 앱에서 올려야 한다고 답해]"
LOCAL_NOTE = "[마리나] 위 Discord 메시지에 답해. 답은 reply 도구로 이 채널(chat_id={ch}, reply_to={mid})에."
LOCAL_OLDER = " 그 전에 못 읽은 글 {n}개는 안 넘겼어 — 필요하면 다시 보내 달라고 해."


def local_prompt(rec: dict[str, Any], msgs: list[dict[str, Any]], older: int = 0) -> str:
    """로컬 모델 방에 칠 한 줄(줄바꿈이 전송). 여러 줄·긴 글은 inbox 파일로 — 이 방엔 fetch_messages 가 없어 빼면 사라진다."""
    import shlex
    import marina_discord_wake as mw
    import marina_modori_reply as mmr
    sd, ch = Path(str(rec["stateDir"])), str(rec["channelId"])

    import marina_local_model as mlm
    into = mlm.drop_dir(rec)

    def tag(m: dict[str, Any], body: str) -> str:
        return mw._tag(dict(m, content=body), ch).replace("\n", " ")

    def head(m: dict[str, Any]) -> str:      # 긴 글의 앞부분 — 태그 본문은 앱 기록에 형 말로 남으므로 안내는 태그 밖에 둔다
        flat = mmr._flat(str(m.get("content") or ""))
        flat = f"{flat[:200]}…" if len(flat) > 200 else flat
        return re.sub(r"(?i)<(/?channel)", "<\u200b\\1", flat)

    tags, extra = [], ""
    for m in msgs:
        raw = str(m.get("content") or "")
        body = mmr.compose(sd, str(m["id"]), raw, into=into) if raw else ""
        if "\n" in raw.strip() or len(mmr._flat(raw)) > mmr.TELL_MAX:      # compose 가 파일로 돌린 글
            extra += f" [마리나] message_id={m['id']} 글은 전문이 파일에 있어. 먼저 읽고 그대로 처리해: {body.rsplit(': ', 1)[-1]}"
            body = head(m)
        tags.append(tag(m, body))
    last = msgs[-1]
    note = LOCAL_NOTE.format(ch=last.get("channel_id") or ch, mid=last["id"]) + (LOCAL_OLDER.format(n=older) if older else "")
    if any(m.get("attachments") for m in msgs):
        note += " " + LOCAL_NO_FILES
    text = " ".join(tags) + " " + note + extra
    if len(shlex.quote(text).encode("utf-8")) > mw.WAKE_PROMPT_MAX:
        f = into / f"discord-{last['id']}.txt"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.unlink(missing_ok=True)
        f.write_text("\n".join(tags) + "\n" + extra.strip(), encoding="utf-8")
        text = f"{tag(last, head(last))} {note} [마리나] 글 {len(msgs)}개가 길어서 파일에 뒀어. 먼저 읽고 순서대로 처리해: {f}"
    return text


def deliver_typed(rec: dict[str, Any], cfg: dict[str, Any], message: str = "", thread: str = "",
                  since: "float | None" = None) -> str:
    """켜진 로컬 모델 방에 아직 안 넣은 글을 친다. nothing | delivered | typed | failed:* | busy.
    delivered 는 방 잠금 안에서 먼저 적고(두 번 넣기 금지) 치기는 잠금 밖 — 쉬길 기다리는 동안 재시작·내리기를 막지 않게.
    봇 글(모도리 tell 이 올린 글)은 안 친다 — tell 이 직접 넣는다(봇은 봇 글로는 깨우지 않는다)."""
    import marina_discord_bot as mb
    import marina_discord_wake as mw
    import marina_modori_reply as mmr
    sd, name = Path(str(rec["stateDir"])), str(rec.get("tmux") or "")
    now, dc = time.time(), mb._dc(cfg)
    with ms.room_lock(sd, wait=10.0) as got:          # 봇의 실행 제한(120초) 안에 치기까지 끝나게 짧게
        if not got:
            try:                             # 재시작 중이면 끝난 뒤 다시 본다(wake 와 같은 표식)
                (sd / "wake-busy-at").write_text(f"{now}\n")
            except OSError:
                pass
            return "busy"
        if not ms.tmux_alive(name):
            return mw._wake_locked(rec, cfg, sd, str(message or ""), str(thread or ""), since)
        if since is None:
            since = (mw.snowflake_ts(message) if str(message).isdigit() else now) - mw.WAKE_RECENT_S
        try:
            msgs, older = mw.missed(rec, dc, since, trigger=message, thread=thread)
        except mst.SessionError as exc:
            mb._log(f"local deliver {rec.get('task')}: Discord 읽기 실패 {exc}")
            return "failed:discord"
        done = list(mw._woke(rec).get("delivered") or [])
        msgs = [m for m in msgs if str(m["id"]) not in done and not (m.get("author") or {}).get("bot")]
        if not msgs:
            return "nothing"
        ids = [str(m["id"]) for m in msgs]
        text = local_prompt(rec, msgs, older)
        mw._save_woke(sd, at=now, ok=True, delivered=(done + ids)[-DELIVERED_KEEP:])
    lch, lid = str(msgs[-1].get("channel_id") or rec["channelId"]), ids[-1]
    try:
        how, why = mmr._put(rec, f"{rec.get('project')}/{rec.get('task')}", text), ""
    except Exception as exc:
        how, why = "", str(exc)[:200]
    if how not in ("delivered", "started"):      # typed 는 입력창에 남은 것 — 다시 치면 겹치니 delivered 는 두고 표시만
        mb._log(f"local deliver {rec.get('task')}: {how or why} {lid}")
        try:
            dc.add_reaction(lch, lid, "\u26a0\ufe0f")
        except mst.SessionError:
            pass
    with ms.room_lock(sd, wait=10.0):
        if why:
            mw._save_woke(sd, delivered=[i for i in mw._woke(rec).get("delivered") or [] if i not in ids])
        else:                         # 다른 모델로 바꾼 뒤 깨울 때 이 글들이 다시 넘어가지 않게
            mw._raise_base(rec, ids)
    return "failed:" + why if why else how


def unanswered_from(rec: dict[str, Any], ids: "list[str]") -> str:
    """unanswered_mid 의 판정부 — 받은 지시 id 목록으로(제미나이도 같이 쓴다)."""
    if not ids:
        return ""
    last = ids[-1]
    try:
        replied = str(json.loads((Path(str(rec.get("stateDir") or "/nonexistent")) / "replied.json").read_text(encoding="utf-8")).get("mid") or "")
    except (OSError, ValueError, AttributeError):
        replied = ""
    if not replied:
        return last
    if replied in ids:
        return last if ids.index(replied) < len(ids) - 1 else ""
    if replied.isdigit() and last.isdigit():
        return last if int(last) > int(replied) else ""
    return last


def tui_busy(mod: Any, rec: dict[str, Any]) -> "tuple[bool, bool]":
    """(켜짐, 작업 중) — 코덱스·제미나이처럼 tmux 안 TUI 방은 화면 또는 기록의 열린 턴 중 하나라도 바쁨이면 바쁨.
    mod 는 그 엔진 모듈(rollout_of·pane_busy·turn_busy 를 같은 이름으로 둔다)."""
    import marina_discord_bot as mb
    import marina_session as ms
    name = str(rec.get("tmux") or "")
    if not ms.tmux_alive(name):
        return False, False
    try:      # 엔진 쪽 예외(rollout 이 archive 로 옮겨지는 경합 등)가 snapshot 으로 올라가 클로드 #상태까지 깨뜨리지 않게
        ro = mod.rollout_of(rec)
        # 이 tmux 가 뜬 뒤 시작한 턴만 친다 — 재시작으로 끊겨 열린 채 남은 옛 턴이 30분 바쁨으로 보이면 이어받기가 막힌다
        return True, mod.pane_busy(name) or bool(ro and mod.turn_busy(ro, after=mb._session_born(name)))
    except Exception as exc:
        mb._log(f"codex busy {rec.get('task')}: {type(exc).__name__}: {exc}")
        return True, False


def tui_put_text(mod: Any, rec: dict[str, Any], name: str, text: str) -> str:
    """코덱스·제미나이처럼 tmux 안 TUI 방에 글 한 줄을 입력창으로 넣는다 — 채널 플러그인이 없어서다. 바빠도 넣는다(steer).
    방 잠금 안에서 불린다. mod 는 그 엔진 모듈(selecting·input_empty·type_and_confirm 이 부르는 이름들·queued_count·screen_of 을 같은 이름으로 둔다)."""
    import re
    import marina_discord_bot as mb
    import marina_session as ms
    tmux = str(rec.get("tmux") or "")
    if mod.selecting(tmux):
        raise mst.SessionError(f"{name}: 선택·확인 창이 떠 있어 글을 못 넣었어")
    if not mod.input_empty(tmux):
        raise mst.SessionError(f"{name}: 입력창에 쓰던 글이 있어 덮어쓰지 않았어")
    busy = mb._room_busy(rec)[1]
    mark = re.split(r'["\\]', text, 1)[0][:90]      # 확인 표식 = 머리말+글 앞부분(따옴표·역슬래시 앞까지 — rollout JSON 에선 이스케이프된다). 보낸 방만으론 이전 대기 글과 구분이 안 된다
    if not type_and_confirm(mod, rec, tmux, text, mark):
        raise mst.SessionError(f"{name}: 입력창에 넣었지만 전달을 확인하지 못했어 — 방 화면을 직접 확인해")
    return "queued" if busy or mod.queued_count(mod.screen_of(tmux)) else "delivered"     # 넣기 전엔 한가해 보여도 화면 대기 목록에 있으면 대기열


def adopt_loop(state_dir: str, started: float) -> None:
    """띄운 뒤 sid 를 아직 모르는 방의 기록을 찾는다(훅이 놓쳤을 때의 보조). 후보가 정확히 하나일 때만 기록한다.
    엔진은 입출력만 낸다 — discover_sid(폴더, 시각, 남이 쓰는 sid)·adopt_timing()->(기다릴 초, 확인 간격 초). 다른 프로세스가 이 이름으로 부른다(adopt_after_start)."""
    import marina_engine
    rec = next((r for r in ms.load_sessions() if r.get("stateDir") == state_dir), None)
    if rec is None or rec.get("sessionId"):
        return
    mod = marina_engine.engine_of(rec)
    wait, poll = mod.adopt_timing()
    end = time.time() + wait
    while True:
        rec = next((r for r in ms.load_sessions() if r.get("stateDir") == state_dir), None)
        if rec is None or rec.get("sessionId"):
            return
        sid = mod.discover_sid(rec.get("root") or "", started, taken_sids(rec))
        if sid:
            ms._record_session_id(rec, sid)
            return
        if time.time() >= end:
            return
        time.sleep(poll)


def adopt_after_start(rec: dict[str, Any], started: float) -> None:
    """adopt_loop 를 떼어 낸 프로세스로(start 를 붙들지 않게)."""
    code = "import sys; import marina_discord_deliver as m; m.adopt_loop(sys.argv[1], float(sys.argv[2]))"
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
    subprocess.Popen([sys.executable, "-c", code, str(rec.get("stateDir") or ""), str(started)], env=env,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def fill_turn_error(raw: "tuple[dict[str, Any], list[str]] | None") -> "dict[str, Any] | None":
    """엔진이 읽은 (오류 정보, 그 턴의 사용자 글 최근순)에 채팅·mid·방 알림 대상을 채운다. 엔진은 읽기만, 채우기는 한 벌."""
    if raw is None:
        return None
    import marina_discord_wake as mw
    out = dict(raw[0], chat="", mid="", rooms=[], texts={})
    for text in raw[1]:
        m = mth._CHANNEL_TAG.search(text)
        if m and not out["mid"]:
            out["chat"], out["mid"] = m.group(1), m.group(2)
        r = mw.ROOM_FROM.match(text)                # 방이 room-send 로 보낸 글 — 튕기면 보낸 방에 알린다
        if r and r.group(1) != mw.NOTICE_SENDER and r.group(1) not in out["rooms"]:
            out["rooms"].insert(0, r.group(1))
            out["texts"][r.group(1)] = text[r.end():].strip()
    return out
