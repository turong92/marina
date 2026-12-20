"""마리나 Discord 봇 1단계 — 🛑 정지 · #상태 대시보드 · 주간 숫자판 · 작업 중 '입력 중…'.

discord.json 이 있을 때만 마리나 데몬이 run_forever 를 돌린다(선택 기능). 판단·그리기는 전부 여기(파이썬)에 두고,
봇(marina-discord-bot/bot.ts, bun)은 반응 이벤트를 받아 `interrupt` 를 부르는 일만 한다 — 로직을 두 언어로 나누지 않는다.
설계: docs/superpowers/specs/2026-10-02-marina-discord-bot-design.md
"""
from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import marina_board_agents
import marina_board
import marina_discord_roles
import marina_discord_panes
import marina_discord_failover
import marina_discord_slash
import marina_discord_input
import marina_discord_meters
import marina_engine
import marina_session as ms

_MANAGE = 1 << 4
_SEND = 1 << 11
_HISTORY = 1 << 16
TYPING_EVERY = 8.0       # Discord '입력 중…' 은 10초면 꺼진다
BUSY_EVERY = 30.0        # 작업 중일 때만 대시보드를 이 간격으로 다시 그린다
RECONCILE_EVERY = 60.0
WEEKLY_EVERY = 600.0     # 채널 이름 변경은 10분 2회 제한
USAGE_TTL = 120.0
DASHBOARD_NAME = "상태"
BOT_DIR = Path(__file__).resolve().parent / "marina-discord-bot"

mark_dirty = ms.dashboard_signal


def __getattr__(name: str) -> Any:
    """marina_engine_claude(다른 줄이 맡는 파일)가 아직 `mb.X` 로 부르는 옮긴 이름을 새 모듈로 넘긴다. 그쪽이 `marina_discord_input·slash.X` 로 고치면 이 함수를 지운다."""
    if name in ("_input_empty", "input_holds"):
        return getattr(marina_discord_input, name)
    if name == "run_slash":
        return marina_discord_slash.run_slash
    raise AttributeError(name)


def dirty_mtime() -> float:
    try:
        return ms.dashboard_signal_path().stat().st_mtime
    except OSError:
        return 0.0


def should_render(now: float, last: float, dirty: float, busy: bool) -> bool:
    """신호(턴 시작·끝, 세션 켜짐·꺼짐)는 바로, 작업 중이면 30초마다. 쉬는 동안엔 안 그린다(늦게 바뀌는 표시 금지)."""
    return dirty > last or (busy and now - last >= BUSY_EVERY)


# ── 상태 저장(~/.marina/discord-bot.json) ───────────────────────────────────

def _state_path() -> Path:
    return ms.marina_home() / "discord-bot.json"


def _load_state() -> dict[str, Any]:
    try:
        d = json.loads(_state_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_section(key: str, val: dict[str, Any]) -> None:
    d = _load_state()
    d[key] = val
    ms._write_json(_state_path(), d)


# ── 수집 ────────────────────────────────────────────────────────────────────

def owner_ids(cfg: dict[str, Any]) -> list[str]:
    """형 = 개발 프로젝트(채팅 프로젝트 제외)의 allow 목록."""
    out: list[str] = []
    if ms.chat_project_items() is None:      # projects.json 을 못 읽으면 어느 쪽이 채팅인지 모른다 → 아무도 형으로 안 친다(닫는 쪽 실패)
        return out
    for name, pc in (cfg.get("projects") or {}).items():
        if ms.is_chat_project(name) or not isinstance(pc, dict):
            continue
        for u in pc.get("allow") or []:
            if str(u) not in out:
                out.append(str(u))
    return out


def _hook_asking(rec: dict[str, Any]) -> bool:
    """질문 훅이 살아서 Discord 답을 기다리는 중인가."""
    import marina_discord_ask as ask
    st = ask._load(Path(str(rec.get("stateDir") or "/nonexistent")))
    return bool(st) and ask.hook_alive(st)


def _room_busy(rec: dict[str, Any]) -> tuple[bool, bool]:
    """(켜짐, 작업 중) — 코덱스·제미나이 방은 화면 또는 기록의 열린 턴 중 하나라도 바쁨이면 바쁨. 클로드 방은 `_pane_busy`."""
    return marina_engine.engine_of(rec).busy(rec)


def _ctx_percent(rec: dict[str, Any]) -> float | None:
    return marina_engine.engine_of(rec).ctx_percent(rec)


def _session_born(name: str) -> float:
    if name and getattr(ms._TICK, "cache", None) is not None:      # 판 안에선 list-sessions 한 번에서(2026-11-09 점검)
        return ms.tick_sessions().get(name, 0.0)
    r = ms._tmux("display-message", "-p", "-t", name, "#{session_created}") if name else None
    try:
        return float((r.stdout or "").strip()) if r else 0.0
    except ValueError:
        return 0.0


def _gemini_krw() -> float:
    try:
        import marina_gemini
        return float(marina_gemini.USD_KRW)
    except Exception:
        return 1450.0


def _bar(pct: float, width: int = 10) -> str:
    full = max(0, min(width, round(pct / 100 * width)))
    return "█" * full + "░" * (width - full)


COMPONENTS_V2 = 1 << 15
STOP_PREFIX = "marina-stop:"


def _text(content: str) -> dict[str, Any]:
    return {"type": 10, "content": content}


def _row(r: dict[str, Any], proj_w: int) -> str:
    """앞 칸(ctx·프로젝트)은 같은 너비의 고정폭으로 채우고, 길이가 제각각인 채널 링크는 맨 끝 — 세로 줄이 맞는다(형 요청)."""
    c = r.get("ctx")
    ctx = f"{round(c)}%" if isinstance(c, (int, float)) else "-"
    proj = r["ref"].split("/", 1)[0]
    warn = " ⚠" if isinstance(c, (int, float)) and c >= 70 else ""
    # 계정이 둘 이상이면 모든 줄에 계정 칸(고정폭 안 — 세로 줄이 맞게)
    acct = f"{ms.account_label(str(r.get('account') or ms.ACCOUNT_DEFAULT))}  " if len(ms.accounts()) > 1 else ""
    return f"`{ctx:>4}  {acct}{proj:<{proj_w}}` <#{r['channelId']}>{warn}"


VIEW_PREFIX = "marina-view:"


TOTAL_MAX = 3950           # 본체 + 꼬리말 합의 상한(메시지 한도 4000)
TEXT_MAX = 3700            # 한 메시지 text display 합 4000자 — 꼬리말 몫을 남긴다(리뷰 I2)


def _chars(cs: list[dict[str, Any]]) -> int:
    return sum(len(str(c.get("content") or "")) + _chars(c.get("components") or []) for c in cs)


def _count(cs: list[dict[str, Any]]) -> int:
    return sum(1 + _count(c.get("components") or []) + (1 if c.get("accessory") else 0) for c in cs)


def _tasks_tag(r: dict[str, Any]) -> str:
    t = marina_board_agents._working(r.get("tasks") or [])
    sh, ag = sum(x["kind"] == "shell" for x in t), sum(x["kind"] == "agent" for x in t)
    tag = "  " + " ".join(([f"⏳{sh}"] if sh else []) + ([f"🤖{ag}"] if ag else [])) if t else ""
    # 본체는 쉬는데 에이전트가 멈춰 있으면 줄 끝에 ⏸ — 일하는 중으로 오해하지 않게
    return tag + ("  ⏸" if not r.get("busy") and not t and any(x.get("state") == "stall" for x in r.get("tasks") or []) else "")


def _ago(sec: float) -> str:
    return f"{int(sec // 86400)}d" if sec >= 86400 else f"{int(sec // 3600)}h" if sec >= 3600 else f"{int(sec // 60)}m"


def _agent_roles() -> dict[str, str]:
    """agent_id → '역할(모델)' — role-hook 시작 이벤트(끝 500KB). 역할 아닌 서브에이전트는 없음."""
    try:
        with open(marina_discord_roles._role_events_path(), "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 500_000))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return {}
    out: dict[str, str] = {}
    for raw in lines:
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("ev") == "start" and ev.get("agent") and ev.get("role") not in (None, "-"):
            out[str(ev["agent"])] = f"{ev['role']}({ev.get('model')})"
    return out


def _agent_efforts() -> dict[str, str]:
    """agent_id → effort — role-hook 시작 이벤트(끝 500KB). 에이전트 기록·meta 에는 effort 가 없다."""
    try:
        with open(marina_discord_roles._role_events_path(), "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 500_000))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return {}
    out: dict[str, str] = {}
    for raw in lines:
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("ev") == "start" and ev.get("agent") and ev.get("effort"):
            out[str(ev["agent"])] = str(ev["effort"])
    return out


def _tasks_desc(r: dict[str, Any]) -> str:
    """무슨 일인지 한 줄(설명만 — 명령 원문 아님). 역할 에이전트면 앞에 역할(모델)."""
    t = r.get("tasks") or []
    roles = _agent_roles() if any(x["kind"] == "agent" for x in t) else {}
    def one(x: dict[str, Any]) -> str:
        who = roles.get(x["id"], "") if x["kind"] == "agent" else ""
        nm = _clean(str(x.get("name") or x["id"]))[:30]
        if x.get("state") == "rest":
            return f"💤 {nm} 쉼"
        if x.get("state") == "stall":
            return f"⏸ {nm} · 멈춤 {_ago(x['age'])}"
        return f"{'⏳' if x['kind'] == 'shell' else '🤖'} " + (who + " " if who else "") + _clean(x["desc"] or x["id"])[:50]
    d = "\n-# ".join(one(x) for x in t[:4])      # 하위 일마다 한 줄(형 2026-11-06 "하위 애들 줄바꿈")
    return f"\n-# {d}" if d else ""


QUIET_WARN_S = 10 * 60      # 작업 중인데 도구를 이만큼 안 썼으면 ⚠ — 긴 빌드일 수도, 멈춘 것일 수도(형이 '계속 하냐'고 묻게 되던 것)


def _span(sec: float) -> str:
    m = int(sec // 60)
    return f"{m // 60}시간째" if m >= 120 else f"{m}분째"


def _turn_desc(r: dict[str, Any]) -> str:
    """작업 중 줄 밑에 '📝 지시 · N분째 · 지금 하는 일 · ⚠ M분째 조용' — 모르는 칸은 뺀다."""
    parts = []
    if r.get("ask"):
        parts.append(f"📝 {_clean(str(r['ask']))}")
    since = r.get("since")
    if isinstance(since, (int, float)) and since > 0:
        parts.append(_span(time.time() - since))
    if r.get("doing"):
        parts.append(_clean(str(r["doing"]))[:60])
    q = r.get("quiet")
    if isinstance(q, (int, float)) and q >= QUIET_WARN_S:
        parts.append(f"⚠ {int(q // 60)}분째 조용")
    return f"\n-# {' · '.join(parts)}" if parts else ""


def _view_button(r: dict[str, Any]) -> dict[str, Any]:
    return {"type": 2, "style": 2, "label": "보기", "custom_id": VIEW_PREFIX + r["channelId"]}


def render(snap: dict[str, Any]) -> list[dict[str, Any]]:
    """글자 수가 넘치면 작업 줄의 설명(지시·도는 일)을 빼고 다시 그린다 — 넘친 채 PATCH 하면 400 으로 #상태가 멈춘다."""
    # 꼬리말(footer)도 같은 메시지의 4000자 안이다 — 본체 + 꼬리말로 따진다. lean 으로도 넘치면 자원 줄부터 뺀다(snap 에서 지워 그리는 쪽과 맞춘다)
    out = _render(snap, lean=False)
    if _chars(out) + len(marina_discord_meters.footer(snap)) <= TOTAL_MAX:
        return out
    out = _render(snap, lean=True)
    if _chars(out) + len(marina_discord_meters.footer(snap)) > TOTAL_MAX and snap.get("resources"):
        snap["resources"] = ""
    return out


def _render(snap: dict[str, Any], lean: bool) -> list[dict[str, Any]]:
    """#상태 메시지(Components V2). 섹션: 작업 중(줄마다 정지 버튼) · 대기 · 잠듦(글을 쓰면 깨어남) · 꺼짐. 같으면 고쳐 쓰지 않는다.
    디스크·부하·시각은 꼬리말로 따로 — 매번 바뀌는 값이 비교를 흔들지 않게."""
    expiry, now = snap.get("loginExpiry") or {}, time.time()
    def line(ws: list[dict[str, Any]], tag: str = "", acct: str = ms.ACCOUNT_DEFAULT) -> str:
        # 한 줄 = 주간 막대 + 괄호 안 5시간(형 2026-12-08 "주간(시간) 이런 느낌" — 막대 둘이면 폰에서 두 줄로 꺾였다).
        # 리셋은 각자 숫자 옆에(형 2026-12-08 "5시간 초기화 언제인지 안 나오잖아"): "주간 … 60% ↻ 5일 후 (5시간 62% ↻ 2시간 후)".
        # Discord 시간 표시(<t:…:R>)라 저절로 줄어든다
        by = {w.get("key"): w for w in ws if w.get("key") in ("fiveHour", "weekly")}
        pct = {k: round(float(w.get("usedPercent") or 0)) for k, w in by.items()}
        def rs(k: str) -> str:
            at = by[k].get("resetsAt")
            return f" ↻ <t:{int(at)}:R>" if isinstance(at, (int, float)) and at > 0 else ""
        use = ""
        if "weekly" in by:
            use = f"{tag}주간 `{_bar(pct['weekly'])}` {pct['weekly']}%{rs('weekly')}" + (
                f" (5시간 {pct['fiveHour']}%{rs('fiveHour')})" if "fiveHour" in by else "")
        elif "fiveHour" in by:
            use = f"{tag}5시간 `{_bar(pct['fiveHour'])}` {pct['fiveHour']}%{rs('fiveHour')}"
        exp = float(expiry.get(acct) or 0)
        warn = ("" if not exp or exp - now > marina_board.LOGIN_WARN_S else
                "  ·  🔑 로그인 만료됨 — 갱신 필요" if exp <= now else f"  ·  🔑 로그인 만료 <t:{int(exp)}:R>")
        return (use or (tag + "알 수 없음")) + warn
    others = snap.get("accountUsage") or {}
    if others:      # 계정이 둘 이상이면 계정마다 한 줄(첫 줄 = 키체인 로그인 계정, 글자는 accounts/labels.json)
        body = "\n".join([line(snap["usage"], f"{ms.account_label(ms.ACCOUNT_DEFAULT)} ")]
                         + [line(ws, f"{ms.account_label(n)} ", n) for n, ws in sorted(others.items())])
    else:
        body = line(snap["usage"])
    if snap.get("geminiUsage"):     # 제미나이(agy) 구독 — 모든 방이 나눠 쓴다(형 2026-12-03)
        body += "\n" + line(snap["geminiUsage"], "제미나이 ", "")
    if snap.get("agyClaudeUsage"):  # agy 클로드 몫 — 조사자가 먼저 쓴다(형 2026-12-08 "사용량 상태에 찍어줄거지?")
        body += "\n" + line(snap["agyClaudeUsage"], "agy 클로드 ", "")
    imgs = snap.get("geminiImages") or {}
    if imgs.get("agy") or imgs.get("gcp"):     # 그림 한도는 글과 따로(5시간 13장쯤), 넘치면 GCP 장당 과금(형 2026-12-03)
        body += f"\n-# 제미나이 그림 오늘 {int(imgs.get('agy') or 0) + int(imgs.get('gcp') or 0)}장" + \
            (f" · GCP {int(imgs['gcp'])}장 ${float(imgs.get('gcpUsd') or 0):.2f}"
             f"(약 {round(float(imgs.get('gcpUsd') or 0) * _gemini_krw() / 10) * 10:,}원)" if imgs.get("gcp") else "")
    out: list[dict[str, Any]] = [_text("### 사용량\n" + body)]
    rows = sorted(snap["sessions"], key=lambda r: (r["ref"].split("/", 1)[0], r["ref"]))
    proj_w = max([len(r["ref"].split("/", 1)[0]) for r in rows] + [4])
    rows = [dict(r, busy=True, emoji="❓") if r.get("asking") and not r["busy"] else r for r in rows]   # 답 기다리는 질문
    rows = [dict(r, busy=True, emoji="🔐") if r.get("permission") and not r["busy"] else r for r in rows]   # 터미널 권한 창
    busy = [r for r in rows if r["busy"]]
    bg = [r for r in rows if r["alive"] and not r["busy"] and marina_board_agents._working(r.get("tasks") or [])]
    idle = [r for r in rows if r["alive"] and not r["busy"] and not marina_board_agents._working(r.get("tasks") or [])]
    asleep = [r for r in rows if not r["alive"] and r.get("wakeable")]
    off = [r for r in rows if not r["alive"] and not r.get("wakeable")]
    # 메시지당 구성요소 40개(중첩 포함) — 아래 백그라운드 머리·'외 N개'·대기·잠듦·꺼짐·꼬리말 몫(9)을 남기고 넘치면 '외 N개'(리뷰 I2)
    room = [40 - 9 - (2 if snap.get("roleUsage") else 0) - _count(out) - 4]
    def add(block: list[dict[str, Any]]) -> bool:
        if _count(block) > room[0]:
            return False
        out.extend(block); room[0] -= _count(block)
        return True
    out.append({"type": 14})
    out.append(_text(f"### 🔧 작업 중 {len(busy)}" + ("" if busy else "\n-# 없음")))
    left = [r for r in busy if not add(
        [{"type": 9, "components": [_text(f"{r['emoji'] or '🔧'} {_row(r, proj_w)}{_tasks_tag(r)}"
                                           + ("" if lean else _turn_desc(r) + _tasks_desc(r)))],
          "accessory": {"type": 2, "style": 4, "label": "정지", "custom_id": STOP_PREFIX + r["channelId"]}}]
        + ([{"type": 1, "components": [_view_button(r)]}] if r.get("tasks") else []))]
    if left:
        out.append(_text("-# 외 " + " ".join(f"<#{r['channelId']}>" for r in left)))
    if bg:
        out.append({"type": 14})
        out.append(_text(f"### ⏳ 백그라운드 {len(bg)}\n-# 턴은 끝났고 뒤에서 셸·에이전트가 도는 중 — 세션 재시작하면 같이 죽는다"))
        left = [r for r in bg if not add([{"type": 9, "components": [_text(f"{_row(r, proj_w)}{_tasks_tag(r)}{'' if lean else _tasks_desc(r)}")],
                                            "accessory": _view_button(r)}])]
        if left:
            out.append(_text("-# 외 " + " ".join(f"<#{r['channelId']}>" for r in left)))
    if snap.get("roleUsage"):
        out.append({"type": 14})
        out.append(_text(marina_discord_roles._role_block(snap["roleUsage"])))
    out.append({"type": 14})
    out.append(_text(f"### 💤 대기 {len(idle)}" + "".join("\n" + _row(r, proj_w) + _tasks_tag(r) + ("" if lean else _tasks_desc(r)) for r in idle)))
    if asleep:
        out.append({"type": 14})
        # 방마다 한 줄이면 스무 줄 넘게 화면을 덮는다(형 2026-10-29) — 링크만 한 줄로. 링크가 채널 이름을 보여 준다
        out.append(_text(f"### 🌙 잠듦 {len(asleep)}\n-# 글을 쓰면 깨어나\n" + " ".join(f"<#{r['channelId']}>" for r in asleep)))
    if off:
        out.append({"type": 14})
        out.append(_text(f"### ⚫ 꺼짐 {len(off)}" + "".join("\n" + _row(r, proj_w) for r in off)))
    return out


CRASH_GRACE_S = 20.0        # 꺼진 걸 본 뒤 이만큼 기다려 판단 — 스스로 끝난 방의 종료 알림(notify-exit)이 내림 표식을 남길 시간
CRASH_MAX_RESUME = 3        # 한 판에 다시 켜는 방 — 서버째 꺼졌을 때 열 방이 한꺼번에 claude 를 띄우지 않게(나머지는 다음 판)
CRASH_TEXT = ("[마리나] 이 방 세션이 일하던 중에 갑자기 꺼졌다가 방금 다시 켜졌어. 뒤에서 돌던 셸·에이전트도 같이 꺼졌어. "
              "하던 일이 어디까지 됐는지 확인하고 이어서 해 줘. 끝나면 Discord reply 로 보고해.")
CRASH_NOTICE = "⚠ 일하던 중에 이 방 세션이 갑자기 꺼졌어 — {how}"


def _spawn_bg(fn: Any) -> None:
    """다시 켜기(로그인 셸 환경·부팅 대기로 수 초~수십 초)는 데몬 루프 밖에서 — typing·#상태가 멈추지 않게(리뷰 I3)."""
    threading.Thread(target=fn, daemon=True).start()


def _crash_resume(rec: dict[str, Any], ref: str, ch: str, now: float) -> None:
    import marina_discord_wake as mw
    # 따로 도는 스레드라 판 캐시(스레드별)가 없다 — tmux 를 지금 새로 읽는다(리뷰 M2)
    if ms.tmux_alive(str(rec.get("tmux") or "")):
        return                              # 그사이 깨우기·재시작이 띄웠다
    try:
        ok = mw._resume_interrupted(rec, now, text=CRASH_TEXT)
    except Exception as exc:
        _log(f"crash {ref}: 다시 켜기 실패 {exc!r}")
        ok = False
    if not ok and ms.tmux_alive(str(rec.get("tmux") or "")):
        return                              # 잠금을 쥔 쪽이 띄웠다 — '못 켰어'라고 하지 않는다
    how = "다시 켜서 이어서 하라고 했어" if ok else "다시 켜지 못했어 — 여기에 글을 쓰면 다시 켜져"
    _log(f"crash {ref}: 일하던 중 꺼짐 · {how}")
    try:
        dc = _dc(ms.load_config())
        dc.send_message(ch, CRASH_NOTICE.format(how=how))
    except Exception as exc:
        _log(f"crash {ref}: 알림 실패 {exc!r}")
        dc = None
    try:                                    # 알림이 안 갔어도 지금 지시 글에는 끊김 태그를 단다(이어지면 progress 가 진행중으로)
        tid = ms.current_post(Path(str(rec.get("stateDir") or "/nonexistent")))
        if tid:
            ms.set_post_state(dc or _dc(ms.load_config()), tid, "끊김")
    except Exception as exc:
        _log(f"crash {ref}: 끊김 태그 실패 {exc!r}")


def crash_tick(rows: list[dict[str, Any]], mem: dict[str, dict[str, Any]], now: float) -> None:
    """(2026-10-29) tmux 서버째 꺼져 ovation 방이 세 시간 꺼져 있었는데 아무도 몰랐다 — 일하던(작업 중·백그라운드) 방이
    marina 가 내리지 않았는데 사라지면 그 방에 알리고 다시 켜서 잇게 한다. 쉬던 방은 조용히 둔다(글이 오면 깨어난다).
    marina 가 내린 방(멈춤·재시작·쉼·rm)과 claude 가 스스로 끝난 방(notify-exit 가 따로 알린다)은 내림 표식으로 거른다.
    사람이 tmux 를 직접 죽인 것도 끊김으로 본다."""
    for ch in [c for c in mem if c not in {str(r["channelId"]) for r in rows}]:
        mem.pop(ch, None)                   # 지워진 방(리뷰 M4)
    resumed = 0
    for r in rows:
        ch = str(r["channelId"])
        if r.get("alive"):
            mem[ch] = {"at": now, "working": bool(r.get("busy") or r.get("bg"))}
            continue
        seen = mem.get(ch)
        if not seen:
            continue
        if not seen["working"]:
            mem.pop(ch, None)
            continue
        dead = seen.setdefault("dead", now)  # 유예는 처음 꺼진 걸 본 때부터 — 루프가 멈췄다 돌아와도 종료 알림이 표식을 남길 틈(리뷰 M1)
        if now - dead < CRASH_GRACE_S:
            continue
        rec = next((x for x in ms.load_sessions() if str(x.get("channelId") or "") == ch), None)
        if not rec or ms.tmux_down_at(str(rec.get("tmux") or "")) >= seen["at"] - 5:
            mem.pop(ch, None)
            continue
        if resumed >= CRASH_MAX_RESUME:
            continue                        # 다음 판에
        mem.pop(ch, None)
        resumed += 1
        _spawn_bg(lambda rec=rec, ref=str(r.get("ref") or ""), ch=ch: _crash_resume(rec, ref, ch, now))


# ── Discord ─────────────────────────────────────────────────────────────────

def _dc(cfg: dict[str, Any]) -> ms.Discord:
    return ms.Discord(ms.read_token(cfg))


# ── 🛑 정지 ─────────────────────────────────────────────────────────────────

def _session_transcript(rec: dict[str, Any]) -> Path | None:
    """코덱스 방의 기록 = rollout, 제미나이 방 = transcript_full.jsonl, 클로드는 `_claude_transcript`."""
    return marina_engine.engine_of(rec).transcript_of(rec)


def _claude_transcript(rec: dict[str, Any]) -> Path | None:
    sid = str(rec.get("sessionId") or "")
    if sid:
        return ms.find_transcript(sid)
    d = ms.transcript_path(Path(str(rec.get("root") or "/nonexistent")), "x").parent
    hits = list(d.glob("*.jsonl")) if d.is_dir() else []
    return max(hits, key=lambda p: p.stat().st_mtime) if hits else None


def _allowed(rec: dict[str, Any], channel: str, user: str, dc: ms.Discord) -> bool:
    """허용 목록이 빈 채팅방은 역할로 보이는 사람이 곧 쓸 수 있는 사람이다. 봇 자신(미리 단 🛑)은 제외(리뷰 M8)."""
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    try:
        allow = json.loads((sd / "access.json").read_text(encoding="utf-8"))["groups"][str(channel)].get("allowFrom") or []
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False
    return not (allow and str(user) not in [str(a) for a in allow]) and str(user) != dc.me()


_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _clean(text: str) -> str:
    """Discord 로 내보내는 셸 출력: 제어문자 제거 + 흔한 비밀 모양 가리기(리뷰 I7)."""
    return ms.clean_output(text)
def _spawn_type(tmux: str, text: str, channel: str, mid: str, button: str = "") -> None:
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "type", tmux, text, channel, mid, button],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def _load_json_dict(path: Path) -> dict[str, Any]:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


# ── 봇 프로세스·데몬 루프 ────────────────────────────────────────────────────

def _bun() -> str:
    found = shutil.which("bun")
    if found:
        return found
    for cand in ("/opt/homebrew/bin/bun", str(Path.home() / ".bun/bin/bun"), "/usr/local/bin/bun"):
        if os.access(cand, os.X_OK):
            return cand
    return ""


def bot_command(cfg: dict[str, Any]) -> dict[str, Any] | None:
    bun = _bun()
    if not bun:
        return None
    env = {k: v for k, v in os.environ.items() if k.startswith("MARINA_") or k in ("HOME", "USER", "LOGNAME", "SHELL", "LANG", "TMPDIR", "SSH_AUTH_SOCK")}
    env.update(PATH=f"{Path(bun).parent}:/usr/bin:/bin", DISCORD_BOT_TOKEN=ms.read_token(cfg),
               MARINA_GUILD=str(cfg["guildId"]), MARINA_PY=sys.executable, MARINA_BOT_PY=str(Path(__file__).resolve()),
               MARINA_PARENT_PID=str(os.getpid()), **{ms.BOT_MARK: "1"})     # 자식(new-from-text 등)이 '데몬이 띄운다'를 알게
    try:        # 멘션 봇(@클로드·@코덱스·@제미나이) 토큰 — 있는 것만. bot.ts 가 자식에게는 안 물려준다
        import marina_mention
        tokens = marina_mention.available()
    except Exception:
        tokens = {}
    if tokens:
        env["MARINA_MENTION_TOKENS"] = "\n".join(f"{k}={v}" for k, v in sorted(tokens.items()))
    return {"argv": [bun, "bot.ts"], "cwd": str(BOT_DIR), "env": env, "bun": bun}


def _log(msg: str) -> None:
    p = ms.marina_home() / "discord-bot.log"
    try:
        if p.exists() and p.stat().st_size > 1 << 20:
            p.unlink()
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def _plain(text: str) -> str:
    """Discord 에 그대로 보일 글 — 백틱(코드 블록 깨기)·멘션을 무력화."""
    return text.replace("`", "ʼ").replace("@", "@\u200b")


def new_from_text(project: str, user: str, text: str, channel: str, name: str = "형") -> str:
    """[🛠 새 작업 열기] 모달 제출: 글 한 덩이로 워크트리·채널·세션을 연다. 결과는 누른 사람에게 보일 한 줄.
    channel = 버튼이 눌린 채널(그 프로젝트 로비여야 한다)."""
    text = (text or "").strip()
    if not 1 <= len(text) <= 500:
        return "글은 1~500자로 적어 줘"
    try:
        cx = ms.load_config().get("codex")
        panel = cx.get("newPanel") if isinstance(cx, dict) else None
        panel = panel if isinstance(panel, dict) else {}
        if isinstance(cx, dict) and str(channel) in (str(panel.get("channelId")), str(cx.get("newChannelId"))):
            return _codex_new_from_text(project, user, text, name, panel)       # 코덱스 #새-작업 패널 — 로비 세션 없음
        lobby = next((s for s in ms.load_sessions() if s.get("project") == project and s.get("kind") == "dev-lobby"), None)
        if not lobby:
            return "이 프로젝트엔 로비가 없어"
        if str(lobby.get("channelId")) != str(channel):
            return "이 채널의 새 작업 패널이 아니야"
        cfg = ms.load_config()
        dc = _dc(cfg)
        if not _allowed(lobby, str(lobby.get("channelId")), user, dc):
            return "새 작업을 열 권한이 없어"
        return _open_new_task(project, text, name, dc, codex=False)
    except ms.SessionError as exc:
        return str(exc)[:1500]
    except Exception as exc:        # 예상 밖 오류의 원문은 Discord 에 안 보인다 — 로그에만
        _log(f"new-from-text {project} 실패: {exc!r}")
        return "못 열었어 — 마리나 로그를 확인해 줘"


def _open_new_task(project: str, text: str, name: str, dc: ms.Discord, codex: bool) -> str:
    who = (name or "형").strip() or "형"

    def first(ch: str) -> str:
        """채널이 생긴 뒤·세션이 뜨기 전에 📝 를 올려 그 메시지 ID 를 첫 지시에 넣는다(세션이 자기 채널을 알게)."""
        mid = ""
        try:
            mid = dc.post_message(ch, f"📝 {_plain(who)[:40]}: " + _plain(text)[:1800])
        except ms.SessionError:
            pass
        return ms.new_task_first_prompt(text, who, ch, mid)

    slug = ms.unique_slug(project, ms.suggest_slug(text))
    with ms.launch_env_scope(None):        # 새 세션도 사람의 환경(로그인 셸)으로 — 봇의 짧은 PATH 로 뜨지 않게
        extra = {"codex": True} if codex else {}     # 클로드 경로는 예전 호출 그대로
        r = ms.cmd_new(project, slug, ms.extract_base(project, text), start=False, title=ms.task_title(text), first=first, **extra)
    return f"열었어: <#{r['channelId']}>"


def _codex_new_from_text(project: str, user: str, text: str, name: str, panel: dict[str, Any]) -> str:
    """코덱스 #새-작업 패널의 모달 제출. 권한 = 그 프로젝트 allow(로비 세션이 없어 access.json 이 없다)."""
    cfg = ms.load_config()
    if project not in (panel.get("projects") or []) or not isinstance(cfg["projects"].get(project), dict):
        return "이 패널의 프로젝트가 아니야"
    dc = _dc(cfg)
    allow = [str(a) for a in cfg["projects"][project].get("allow") or []]
    if str(user) not in allow or str(user) == dc.me():
        return "새 작업을 열 권한이 없어"
    return _open_new_task(project, text, name, dc, codex=True)


PANEL_EVERY = 600.0
FORUM_ARCHIVE_EVERY = 600.0


def forum_archive_tick(last: float, now: float) -> float:
    """하루 지난 완료 글을 '완료' 보관 포럼으로 옮긴다(10분마다). 실패해도 데몬은 계속 — 새로 확인한 시각을 돌려준다."""
    if now - last < FORUM_ARCHIVE_EVERY:
        return last
    try:
        ms.move_done_posts()
    except Exception as exc:
        _log(f"forum archive 실패: {exc!r}")
    return now


def panel_tick(last: float, now: float) -> float:
    """로비마다 새 작업 패널을 보장(10분마다 + 봇이 뜰 때). 새로 확인한 시각을 돌려준다."""
    if now - last < PANEL_EVERY:
        return last
    for s in ms.load_sessions():
        if s.get("kind") == "dev-lobby":
            try:
                ms.ensure_new_panel(str(s.get("project")))
            except Exception as exc:
                _log(f"new panel {s.get('project')} 실패: {exc!r}")
    try:
        ms.ensure_codex_hub()
    except Exception as exc:
        _log(f"codex hub 실패: {exc!r}")
    return now


_spawn = subprocess.Popen


class Loop:
    """마리나 데몬 스레드 한 바퀴(4초). discord.json 이 없으면 봇을 내리고 아무것도 안 한다(생기면 그때 시작)."""

    def __init__(self) -> None:
        self.dash: dict[str, Any] = {}
        self.codex_dash: dict[str, Any] = {}
        self.meters: dict[str, dict[str, Any]] = {}
        self.codex_meters: dict[str, dict[str, Any]] = {}
        self.gemini_meters: dict[str, dict[str, Any]] = {}
        self.ty: dict[str, float] = {}
        self.words: dict[str, tuple[str, float]] = {}
        self.crashed: dict[str, dict[str, Any]] = {}      # 방 → 마지막으로 떠 있던 시각·그때 일하던 중이었나(crash_tick)
        self.last_words = 0.0
        self.live: set[str] = set()
        self.last_render = -1.0          # 데몬이 막 떴으면 한 번은 그린다
        self.last_weekly = -WEEKLY_EVERY
        self.last_panel = -PANEL_EVERY
        self.last_forum_archive = -FORUM_ARCHIVE_EVERY
        self.last_reconcile = -RECONCILE_EVERY
        self.proc: subprocess.Popen | None = None
        self.next_start, self.backoff, self.started = 0.0, 5.0, 0.0
        self.lockf: Any = None
        self.last_err = ""
        self.vsrv: Any = None            # 결과물 보기 서버(marina_view.ViewServer) — discord.json 의 view 가 있을 때만
        self.last_vsweep = -3600.0       # 보기 기록 정리(원본이 7일 넘게 없는 것) — 한 시간마다
        self.vnext = 0.0                 # 포트를 못 열었으면 이 시각 전엔 다시 안 시도
        self.last_tsweep = -60.0         # 터미널 넘기기 정리(미개봉 10분·무활동 30분) — 1분마다
        self.last_twatch = -marina_discord_input.TERM_WATCH_EVERY   # 터미널 넘기기 끝 감지 — 5초마다
        self.idler: Any = None           # 쉰 방 내리기(marina_discord_idle.Idler) — 속도 제한(20초 표본·1분에 하나)은 Idler 안
        self.born = time.time()          # 이 데몬이 뜬 시각 — 쉰 방 내리기는 그 뒤 글 이벤트를 받은 표식이 있어야 동작

    def own(self) -> bool:
        """같은 마리나 홈에선 한 인스턴스만(프리뷰 데몬이 실 ~/.marina 를 공유해도 봇이 둘 뜨지 않게, 리뷰 I1)."""
        if self.lockf:
            return True
        import fcntl
        try:
            f = open(ms.marina_home() / "discord-bot.lock", "w")
        except OSError:
            return False
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        self.lockf = f
        return True

    def stop_bot(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def supervise(self, cfg: dict[str, Any], now: float) -> None:
        if self.proc is not None and self.proc.poll() is None:
            return
        if self.proc is not None:        # 죽었다 — 1분 안에 또 죽으면 간격을 늘린다
            self.backoff = min(self.backoff * 2, 300.0) if now - self.started < 60 else 5.0
            _log(f"bot exited {self.proc.returncode}, restart in {self.backoff:.0f}s")
            self.proc = None
            self.next_start = now + self.backoff
            return
        if now < self.next_start:
            return
        cmd = bot_command(cfg)
        if not cmd:
            return
        if not (BOT_DIR / "node_modules").is_dir():
            # 설치 스크립트엔 토큰을 넘기지 않고, 잠금 파일에 적힌 버전만 받는다(리뷰 M2)
            env = {k: v for k, v in cmd["env"].items() if k not in ("DISCORD_BOT_TOKEN", "MARINA_MENTION_TOKENS")}
            subprocess.run([cmd["bun"], "install", "--no-summary", "--frozen-lockfile"], cwd=cmd["cwd"], env=env,
                           capture_output=True, timeout=300)
        with open(ms.marina_home() / "discord-bot.log", "a") as logf:
            self.proc = _spawn(cmd["argv"], cwd=cmd["cwd"], env=cmd["env"], stdout=logf, stderr=logf,
                                         stdin=subprocess.DEVNULL)
        self.started = now

    def view_server(self, cfg: dict[str, Any], now: float) -> None:
        """결과물 보기 서버(스레드). 설정 view 가 있어야 띄우고(없거나 사라지면 내림), 포트가 바뀌면 다시 띄운다.
        포트 충돌은 데몬을 죽이지 않고 60초 뒤 다시 시도한다."""
        import marina_view as mv
        view = cfg.get("view")
        if not isinstance(view, dict):
            self.stop_view()
            return
        try:
            port = int(view.get("port") or mv.DEFAULT_PORT)
        except (TypeError, ValueError):
            port = mv.DEFAULT_PORT
        base = str(view.get("publicBase") or "").strip().rstrip("/")
        if self.vsrv is not None and self.vsrv.want == port and self.vsrv.public_base == base:
            return
        self.stop_view()
        if now < self.vnext:
            return
        srv = mv.ViewServer(port, base, on_share=marina_discord_input.share_term_screen)
        if srv.start():
            self.vsrv = srv
            _log(f"view server: 127.0.0.1:{srv.port}")
        else:
            self.vnext = now + 60.0
            _log(srv.error)

    def sweep_view(self, now: float) -> None:
        if now - self.last_vsweep < 3600.0:
            return
        self.last_vsweep = now
        import marina_view as mv
        mv.sweep()

    def sweep_term(self, now: float) -> None:
        if now - self.last_tsweep < 60.0:
            return
        self.last_tsweep = now
        import marina_termbridge as tb
        try:
            tb.sweep()
        except Exception as exc:         # 정리가 실패해도 데몬은 계속(토큰은 로그에 안 남는다)
            _log(f"term sweep failed: {exc!r}")

    def watch_term(self, now: float) -> None:
        """넘긴 명령이 끝났는지 5초마다 본다(페이지가 안 열려 있어도). 끝났으면 요청한 세션에 한 번 알린다."""
        if now - self.last_twatch < marina_discord_input.TERM_WATCH_EVERY:
            return
        self.last_twatch = now
        import marina_termbridge as tb
        for token, data in tb.watch(now):
            try:
                marina_discord_input.notify_term_done(token, data)
                tb.mark_notified(token)
            except Exception as exc:     # 한 터미널의 실패가 나머지를 막지 않는다 — 알렸다고 안 적었으니 다음 훑기에 다시
                _log(f"term done notify failed: {exc!r}")

    def stop_view(self) -> None:
        srv, self.vsrv = self.vsrv, None
        if srv is not None:
            srv.stop()

    def step(self, now: float) -> bool:
        """설정이 있으면 True."""
        try:
            cfg = ms.load_config()
        except ms.SessionError:
            self.stop_bot()
            self.stop_view()
            return False
        if not self.own():
            return False
        for name, fn in (("bot", lambda: self.supervise(cfg, now)), ("viewsrv", lambda: self.view_server(cfg, now)), ("viewsweep", lambda: self.sweep_view(now)), ("termsweep", lambda: self.sweep_term(now)), ("termwatch", lambda: self.watch_term(now)),
                         ("view", lambda: self.view(now))):
            try:
                fn()
            except Exception as exc:     # 데몬 스레드는 죽으면 안 된다 — 남기되 같은 오류는 한 번만(리뷰 M3)
                err = f"{name} failed: {exc!r}"
                if err != self.last_err:
                    _log(err)
                self.last_err = err
        return True

    def view(self, now: float) -> None:
        with ms.tmux_tick_cache():        # 이 판에서 같은 tmux 조회는 한 번만(데몬 CPU 상시 20~40%, 2026-10-23)
            self._view(now)

    def _view(self, now: float) -> None:
        # 사라진 워크트리 정리·세션 잠금은 그리기보다 먼저 — #상태가 계속 실패해도 돌아야 한다(리뷰 M6)
        if now - self.last_reconcile >= RECONCILE_EVERY:
            self.last_reconcile = now
            try:
                gone = ms.reconcile_gone(now)      # 밖에서 지워진 워크트리의 채널 정리(runtime 은 Discord 를 모른다)
                if gone:
                    _log(f"reconcile: 워크트리가 사라진 세션 정리 {gone}")
            except Exception as exc:
                _log(f"reconcile 실패: {exc!r}")
        try:                              # import 도 안에서 — 내리기 모듈이 깨져도 아래 #상태·typing·권한 창은 계속
            import marina_discord_idle as mi
            self.idler = self.idler or mi.Idler(started=self.born)
            self.idler.tick(now, bot_up=self.proc is not None and self.proc.poll() is None)
        except Exception as exc:          # 내리기가 실패해도 데몬은 계속(모르면 안 내린다)
            _log(f"idle 실패: {exc!r}")
        self.last_panel = panel_tick(self.last_panel, now)
        self.last_forum_archive = forum_archive_tick(self.last_forum_archive, now)
        light = marina_board.snapshot(full=False)
        marina_discord_meters.typing_tick(light, self.ty, now, self.live)
        try:
            crash_tick(light["sessions"], self.crashed, now)
        except Exception as exc:
            _log(f"crash_tick failed: {exc!r}")
        try:
            marina_discord_panes.pane_perm_tick()
        except Exception as exc:
            _log(f"pane_perm failed: {exc!r}")
        try:
            marina_discord_panes.pane_ask_tick(now=now)
        except Exception as exc:
            _log(f"pane_ask failed: {exc!r}")
        try:
            marina_discord_panes.codex_error_tick(now)
        except Exception as exc:
            _log(f"codex_error failed: {exc!r}")
        try:
            marina_discord_roles.role_events_tick()
        except Exception as exc:
            _log(f"role_events failed: {exc!r}")
        if now - self.last_words >= 30.0:
            self.last_words = now
            try:
                self.live = marina_discord_roles.agent_words_tick(self.words, now)
            except Exception as exc:
                _log(f"agent_words failed: {exc!r}")
            try:
                marina_discord_meters.account_tick()
            except Exception as exc:
                _log(f"account_tick failed: {type(exc).__name__}")
            try:
                marina_discord_failover.write_account_state(marina_discord_failover._all_account_usage(), now)    # 깨는 방이 바닥난 계정을 피하게(사용량은 캐시라 싸다)
            except Exception as exc:
                _log(f"account_state failed: {type(exc).__name__}")
            moved: "list[str] | None" = None
            try:
                moved = marina_discord_failover.account_failover_tick(now)
            except Exception as exc:
                _log(f"account_failover failed: {type(exc).__name__}: {exc}")
            try:
                if not moved:             # 같은 tick 에 바꿔 띄운 방이 있으면 다음에 — 재시작 잠금 다툼(리뷰 I1)
                    marina_discord_failover.account_return_tick(now)
            except Exception as exc:
                _log(f"account_return failed: {type(exc).__name__}: {exc}")
            try:
                marina_discord_failover.limit_revive_tick(now)
            except Exception as exc:
                _log(f"limit_revive failed: {type(exc).__name__}: {exc}")
            try:
                marina_discord_meters.login_renew_tick(now)
            except Exception as exc:
                _log(f"login_renew failed: {type(exc).__name__}: {exc}")
            try:
                marina_discord_failover.orphan_wait_tick(now)
            except Exception as exc:
                _log(f"orphan_wait failed: {type(exc).__name__}: {exc}")
            try:
                marina_discord_input.stuck_input_tick(now)
            except Exception as exc:
                _log(f"stuck_input failed: {type(exc).__name__}: {exc}")
        if should_render(now, self.last_render, dirty_mtime(), light["anyBusy"]):
            self.last_render = now
            marina_discord_meters.dashboard_tick(self.dash)
            try:
                marina_discord_meters.dashboard_tick(self.codex_dash, codex=True)      # 코덱스 판 — 실패해도 클로드 판은 이미 그렸다
            except Exception as exc:
                _log(f"codex dashboard failed: {type(exc).__name__}: {exc}")
        if now - self.last_weekly >= WEEKLY_EVERY:
            self.last_weekly = now
            marina_discord_meters.meter_tick(self.meters)
            try:
                marina_discord_meters.codex_meter_tick(self.codex_meters)
            except Exception as exc:
                _log(f"codex meter failed: {type(exc).__name__}: {exc}")
            try:
                marina_discord_meters.gemini_meter_tick(self.gemini_meters)
            except Exception as exc:
                _log(f"gemini meter failed: {type(exc).__name__}: {exc}")


def beat_path() -> Path:
    return ms.marina_home() / "discord-daemon.beat"


def _boot_time() -> float:
    """맥이 부팅한 시각(kern.boottime). 못 읽으면 0 — 모르면 '재부팅 아님'으로 본다(끊긴 방을 켜지 않는 쪽)."""
    try:
        out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True, timeout=5).stdout
        m = re.search(r"sec\s*=\s*(\d+)", out)
        return float(m.group(1)) if m else 0.0
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0.0


def _spawn_sweep(since: float, resume: bool = False) -> None:
    wake_py = Path(__file__).resolve().with_name("marina_discord_wake.py")
    subprocess.Popen([sys.executable, str(wake_py), "sweep", str(since), *(["--resume"] if resume else [])], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def _spawn_reminders() -> None:
    """때가 된 알림이 있으면 떼어 낸 프로세스로 보낸다. 여기서 직접 보내면 안 된다 —
    say 는 방이 쉬는 순간까지 기다리므로 데몬 루프가 그동안 멈춘다."""
    import marina_discord_brief as mbr
    rows = ms.load_reminders()
    if not rows or not mbr.due_reminders(rows, datetime.datetime.now()):
        return
    me = Path(ms.__file__).resolve()
    subprocess.Popen([sys.executable, str(me), "remind-run"], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def run_forever(stop: "Callable[[], bool] | None" = None, max_steps: "int | None" = None) -> None:
    """stop() 이 참이면 끝낸다 — discord 데몬은 플러그인이 업데이트되면 스스로 끝나고 다음 훅이 새 코드로 다시 띄운다(분리 B).
    max_steps 는 테스트용(기본 None = 끝없이)."""
    loop = Loop()
    try:
        prev = beat_path().stat().st_mtime     # 지난 데몬이 마지막으로 살아 있던 때 — 그 뒤 온 글은 이벤트로 못 받았다
    except OSError:
        prev = 0.0                             # 첫 배포: 훑지 않는다(옛 글로 방들이 한꺼번에 깨지 않게)
    swept, last_beat, steps = False, 0.0, 0
    last_check = last_remind = time.time()
    while True:
        ok = loop.step(time.time())
        if ok and not swept:
            swept = True
            if prev:
                try:
                    _spawn_sweep(prev, resume=_boot_time() > prev)     # 일하던 방 다시 켜기는 재부팅 뒤 첫 훑기만(업데이트·크래시 재시작은 아님)
                except OSError as exc:
                    _log(f"sweep 띄우기 실패: {exc!r}")
        if ok and time.time() - last_beat >= 60:
            last_beat = time.time()
            try:
                beat_path().touch()
            except OSError:
                pass
        if time.time() - last_remind >= ms.REMIND_POLL_S:   # 예약 알림 — 봇이 떠 있는지와 무관하게(say 는 tmux 경로)
            last_remind = time.time()
            try:
                _spawn_reminders()
            except Exception as exc:        # 알림 때문에 데몬이 끝나면 안 된다(Loop.step 과 같은 범위)
                _log(f"알림 띄우기 실패: {exc!r}")
        steps += 1
        if max_steps is not None and steps >= max_steps:
            return
        time.sleep(4 if ok else 30)
        if stop and time.time() - last_check >= 60:
            last_check = time.time()
            if stop():
                loop.stop_bot()      # bun 봇도 기다려 끝낸다 — 새 데몬의 봇과 겹치지 않게(리뷰 M2)
                loop.stop_view()     # 보기 서버 포트도 놓는다 — 새 데몬이 같은 포트를 잡게
                return


def main(argv: list[str]) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="marina_discord_bot")
    sub = p.add_subparsers(dest="cmd", required=True)
    it = sub.add_parser("interrupt")
    it.add_argument("--channel", required=True)
    it.add_argument("--user", required=True)
    it.add_argument("--message", required=True)
    pm = sub.add_parser("perm")
    pm.add_argument("--channel", required=True); pm.add_argument("--user", required=True)
    pm.add_argument("--token", required=True); pm.add_argument("--allow", action="store_true"); pm.add_argument("--pick", type=int, default=0)
    sc = sub.add_parser("slash-cmd")
    sc.add_argument("--channel", required=True); sc.add_argument("--user", required=True); sc.add_argument("--name", required=True)
    sc.add_argument("--value", default=""); sc.add_argument("--args", default=""); sc.add_argument("--message", default="")
    sk = sub.add_parser("skills")
    sk.add_argument("--channel", required=True); sk.add_argument("--query", default="")
    sub.add_parser("commands")
    sy = sub.add_parser("say")
    sy.add_argument("--channel", required=True); sy.add_argument("--user", required=True); sy.add_argument("--message", default="")
    sg = sub.add_parser("suggest")
    sg.add_argument("tmux"); sg.add_argument("channel"); sg.add_argument("msg"); sg.add_argument("started", type=float)
    ty = sub.add_parser("type")
    ty.add_argument("tmux"); ty.add_argument("text"); ty.add_argument("channel"); ty.add_argument("mid")
    ty.add_argument("button", nargs="?", default="")
    nt = sub.add_parser("new-from-text")
    nt.add_argument("--project", required=True); nt.add_argument("--user", required=True); nt.add_argument("--text", required=True)
    nt.add_argument("--channel", required=True); nt.add_argument("--name", default="형")
    vw = sub.add_parser("view")
    vw.add_argument("--channel", required=True)
    vw.add_argument("--user", required=True)
    sl = sub.add_parser("slash")
    sl.add_argument("tmux")
    sl.add_argument("command")
    sl.add_argument("channel")
    sl.add_argument("message")
    a = p.parse_args(argv)
    if a.cmd in ("interrupt", "perm", "slash-cmd", "skills", "say", "view"):
        a.channel = ms.room_channel(a.channel)        # 포럼 글 안에서 누른 것 — 봇은 글 id 를 넘기고 방은 장부가 안다
    if a.cmd == "perm":
        try:
            print(marina_discord_slash.perm(a.channel, a.user, a.token, a.allow, a.pick))
        except ms.SessionError as exc:
            print(str(exc))
        return 0
    if a.cmd == "slash-cmd":
        try:
            print(marina_discord_slash.slash(a.channel, a.user, a.name, a.value, a.args, a.message))
        except ms.SessionError as exc:
            print(str(exc))
        return 0
    if a.cmd == "skills":
        rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(a.channel)), None)
        print(json.dumps(marina_discord_slash.list_skills(rec, a.query) if rec and rec.get("kind") not in ms.CHAT_KINDS else [], ensure_ascii=False))
        return 0
    if a.cmd == "commands":
        print(json.dumps(marina_discord_slash.slash_commands(), ensure_ascii=False))
        return 0
    if a.cmd == "say":
        try:
            print(marina_discord_input.say(a.channel, a.user, a.message))
        except ms.SessionError as exc:
            print(str(exc))
        return 0
    if a.cmd == "suggest":
        marina_discord_input.run_suggest(a.tmux, a.channel, a.msg, started=a.started)
        return 0
    if a.cmd == "type":
        if marina_discord_input.typeable(a.text, a.channel):
            keep = ms.is_keep_prompt(a.text) or a.text == ms.CONTINUE_TEXT     # 이어서는 사람 글처럼 다루지만 입력은 같은 확인·기록 경로
            krec = next((x for x in ms.load_sessions() if str(x.get("channelId")) == str(a.channel)), None) if keep else None
            if keep:
                import marina_discord_idle as mi
            typed = marina_discord_slash.run_slash(a.tmux, a.text, a.channel, a.mid,
                              timeout=float(os.environ.get("MARINA_TYPE_TIMEOUT") or marina_discord_input.type_timeout(a.text)),
                              busy_after=marina_discord_input.room_send_busy_after(a.text),
                              return_after_type=keep,       # 캐시 손쓰기는 치기만 하고 끝을 기다리지 않는다(slash.lock 을 오래 쥐지 않게)
                              guard=(lambda: bool(krec) and mi.keep_guard(krec, a.text)) if keep else None)
            if keep and typed and krec:
                mi.keep_done(krec)                          # 친 것까지가 성공 — 그제야 기준 시각을 적는다
            import marina_discord_wake as mw
            if not typed and a.text.startswith(mw.ROOM_SEND_PREFIX):        # room-send 글이 끝내 안 들어갔다 — 조용히 사라지지 않게 대상 채널에 알린다
                marina_discord_input._room_send_lost(a.channel, a.text)
            if not typed and a.button:
                marina_discord_input._restore_suggest(a.channel, a.button, a.text[len(marina_discord_input.SUGGEST_MARK):] if a.text.startswith(marina_discord_input.SUGGEST_MARK) else a.text)
        return 0
    if a.cmd == "new-from-text":
        # 봇이 띄운 python 의 PATH 는 짧다(<bun>:/usr/bin:/bin) — claude·tmux·git 을 찾게 데몬과 같은 경로로 보강
        os.environ["PATH"] = ms.daemon_path() + ":" + os.environ.get("PATH", "")
        print(new_from_text(a.project, a.user, a.text, a.channel, a.name))
        return 0
    if a.cmd == "view":
        try:
            print(marina_discord_input.view(a.channel, a.user))
        except ms.SessionError as exc:
            print(str(exc))
        return 0
    if a.cmd == "slash":
        if ms.slash_allowed(a.command):
            marina_discord_slash.run_slash(a.tmux, a.command, a.channel, a.message)
        return 0
    try:
        print(marina_discord_input.interrupt(a.channel, a.user, a.message))
        return 0
    except ms.SessionError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
