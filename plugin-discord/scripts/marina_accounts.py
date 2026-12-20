"""구독 계정(a=키체인 로그인, 그 밖=accounts/<이름>.token)·프로젝트별 계정·폴백(marina_session 에서 옮김, E5-4).
시험이 ms.X 로 갈아 끼우는 이름은 이 모듈 안에서도 ms.X 로 부른다(부를 때 찾는다)."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable
import json
import re
import marina_room_store as mst
import marina_room_launch as mla


ACCOUNT_TOKEN_ENV = "MARINA_ACCOUNT_TOKEN_FILE"


_ACCOUNT_NAME = re.compile(r"^[a-z0-9]{1,16}$")


def accounts_dir() -> Path:
    import marina_session as ms
    return mst.marina_home() / "accounts"


def accounts() -> list[str]:
    """쓸 수 있는 계정: a + 토큰 파일이 있는 이름들."""
    import marina_session as ms
    names = sorted(f.stem for f in accounts_dir().glob("*.token") if _ACCOUNT_NAME.match(f.stem) and f.stem != mla.ACCOUNT_DEFAULT)
    return [mla.ACCOUNT_DEFAULT] + names


def account_label(name: str) -> str:
    """#상태에 보일 계정 글자 — accounts/labels.json({"a": "R", …}, 이메일 첫 글자), 없거나 깨졌으면 이름 대문자.
    (형 2026-12-08 "A/B/C 대신 계정 앞 글자" — 토큰 계정은 권한이 좁아 이메일을 못 읽어 손으로 적는다)"""
    try:
        got = json.loads((accounts_dir() / "labels.json").read_text(encoding="utf-8")).get(name)
    except (OSError, ValueError, AttributeError):
        got = None
    return got.strip()[:1].upper() if isinstance(got, str) and got.strip() and got.strip()[:1] != "`" else str(name or "").upper()


def failover_order(cur: str) -> list[str]:
    """cur 가 바닥일 때 넘어갈 계정 순서 — accounts/order 에 적힌 순서가 먼저, 안 적힌 계정은 이름 순으로 그 뒤
    (형 2026-11-17 "A 토큰 다 쓰면 B 쓰지말고 C로"). 쓸 수 없는 계정(토큰 없음)은 뺀다."""
    import marina_session as ms
    have = [n for n in accounts() if n == mla.ACCOUNT_DEFAULT or ms.account_token_file(n) is not None]
    try:
        want = (accounts_dir() / "order").read_text(encoding="utf-8").split()
    except OSError:
        want = []
    off = {w[1:] for w in want if w.startswith("-")}   # '-c' = c 로는 넘어가지 않는다(형 2026-11-18 "C로 띄우지마 … B 기다렸다 하게해")
    first = [n for n in dict.fromkeys(want) if n in have]
    return [n for n in first + [n for n in have if n not in first] if n != cur and n not in off]


def account_token_file(name: str) -> "Path | None":
    """토큰 계정이면 그 파일, a·토큰이 없는 이름이면 None(→ 키체인 로그인 = a 로 뜬다)."""
    import marina_session as ms
    if name == mla.ACCOUNT_DEFAULT or not _ACCOUNT_NAME.match(name or ""):
        return None
    f = accounts_dir() / f"{name}.token"
    try:
        return f if f.is_file() and f.stat().st_size > 0 else None
    except OSError:
        return None


def _read_name(f: Path) -> str:
    try:
        v = f.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return v if _ACCOUNT_NAME.match(v) else ""


def default_account() -> str:
    import marina_session as ms
    return _read_name(accounts_dir() / "default") or mla.ACCOUNT_DEFAULT


def _project_accounts() -> dict[str, str]:
    try:
        d = json.loads((accounts_dir() / "projects.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in d.items() if _ACCOUNT_NAME.match(str(v))} if isinstance(d, dict) else {}


def project_account(project: str) -> str:
    return _project_accounts().get(project, "")


def set_project_account(project: str, name: str) -> None:
    import marina_session as ms
    d = _project_accounts()
    d[project] = _check_account(name)
    accounts_dir().mkdir(parents=True, exist_ok=True)
    mst._write_json(accounts_dir() / "projects.json", d)


def _project_of(sdir: Path) -> str:
    import marina_session as ms
    try:
        return next((str(r.get("project") or "") for r in ms.load_sessions() if str(r.get("stateDir") or "") == str(sdir)), "")
    except Exception:
        return ""


def account_of(sdir: "Path | None") -> str:
    """방 지정(<상태 폴더>/account) → 쓰던 계정(_last_account) → 프로젝트 기본(accounts/projects.json) → 전체 기본(accounts/default) → a."""
    if not sdir:
        return default_account()
    return (_read_name(Path(sdir) / "account") or _last_account(Path(sdir))
            or project_account(_project_of(Path(sdir))) or default_account())


ACCOUNT_LAST = "account-last"   # 고정 없는 방이 마지막으로 뜬 클로드 계정('-' = 설정을 따른다)


def _last_account(sdir: Path) -> str:
    """고정 없는 방은 내리기 전에 쓰던 계정으로 다시 뜬다(형 2026-11-16: 밤글 방이 A 로 돌다 쉬어 내린 뒤 프로젝트 기본 B 로 깼다).
    그 뒤에 프로젝트·기본 계정을 새로 정했으면 설정을 따른다. 기록이 아직 없는 방은 account-running 으로 대신한다."""
    f = Path(sdir) / ACCOUNT_LAST
    if not f.exists():
        if (Path(sdir) / "account-failover-at").exists():
            return ""           # 배포 전에 한도로 옮겼다 되돌린 방은 account-running 에 옮긴 계정이 남아 있다(리뷰 I1)
        f = Path(sdir) / "account-running"
    name = _read_name(f)
    if not name or name not in accounts():
        return ""
    try:
        at = f.stat().st_mtime
        changed = max((p.stat().st_mtime for p in (accounts_dir() / "projects.json", accounts_dir() / "default") if p.exists()),
                      default=0.0)
    except OSError:
        return ""
    return name if at > changed else ""


def _check_account(name: str) -> str:
    import marina_session as ms
    if name not in accounts():
        raise mst.SessionError(f"없는 계정이야: {name} (있는 것: {', '.join(accounts())})")
    return name


ACCOUNT_ORIGIN = "account-origin"   # 한도로 잠시 옮기기 전 방 고정('-' = 고정 없음) — 원래 계정이 풀리면 되돌린다


def set_account(sdir: Path, name: str) -> None:
    """사람이 정한 방 고정 — 한도로 잠시 옮긴 기억은 지운다(되돌리지 않는다)."""
    (Path(sdir) / "account").write_text(_check_account(name) + "\n", encoding="utf-8")
    (Path(sdir) / ACCOUNT_ORIGIN).unlink(missing_ok=True)
    (Path(sdir) / ACCOUNT_LAST).write_text("-\n", encoding="utf-8")


def clear_account(sdir: Path) -> None:
    """고정을 지운다 — 쓰던 계정도 잊고 프로젝트·기본 설정을 따른다(한도로 옮겼다 되돌릴 때 옮긴 계정에 남지 않게)."""
    (Path(sdir) / "account").unlink(missing_ok=True)
    (Path(sdir) / ACCOUNT_ORIGIN).unlink(missing_ok=True)
    (Path(sdir) / ACCOUNT_LAST).write_text("-\n", encoding="utf-8")


def fallback_account(sdir: Path, name: str) -> None:
    """한도로 잠시 옮긴다 — 옮기기 전 고정을 처음 한 번만 기억해 두고, 원래 계정이 풀리면 봇이 되돌린다
    (2026-11-15 형: 한도 때 옮긴 a 에 박혀 b 가 풀려도 a 만 닳았다)."""
    o = Path(sdir) / ACCOUNT_ORIGIN
    try:
        keep = o.read_text(encoding="utf-8").strip()
    except OSError:
        keep = ""
    keep = keep or _read_name(Path(sdir) / "account") or "-"
    set_account(sdir, name)
    o.write_text(keep + "\n", encoding="utf-8")


def account_origin(sdir: Path, chat: bool = False) -> str:
    """한도로 옮기기 전 쓰던 계정 = 되돌리면 실제로 뜰 계정. 고정이 없었으면(또는 그 계정이 사라졌으면) session_env 와
    같은 규칙 — 개발 방은 프로젝트 → 전체 기본, 채팅방·로비(chat)는 프로젝트 → a(전체 기본을 안 따른다). 잠시 옮긴 게 아니면 ''."""
    import marina_session as ms
    try:
        keep = (Path(sdir) / ACCOUNT_ORIGIN).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if keep in accounts():
        return keep
    return project_account(_project_of(Path(sdir))) or (mla.ACCOUNT_DEFAULT if chat else default_account())


def restore_account(sdir: Path) -> None:
    """잠시 옮긴 계정을 옮기기 전 고정으로 되돌린다(고정이 없었으면 고정을 지운다)."""
    try:
        keep = (Path(sdir) / ACCOUNT_ORIGIN).read_text(encoding="utf-8").strip()
    except OSError:
        return
    if keep in accounts():
        set_account(sdir, keep)
    else:
        clear_account(sdir)


def set_default_account(name: str) -> None:
    accounts_dir().mkdir(parents=True, exist_ok=True)
    (accounts_dir() / "default").write_text(_check_account(name) + "\n", encoding="utf-8")


def running_account(sdir: "Path | None") -> str:
    """지금 떠 있는 세션이 실제로 쓰는 계정(띄울 때 적은 것). 기록이 없으면 a."""
    import marina_session as ms
    return (_read_name(Path(sdir) / "account-running") if sdir else "") or mla.ACCOUNT_DEFAULT


# ── 구독 고르기(세션 라우팅, 형 2026-12-20) — 판단 한 벌. 계정 파일은 쓰지 않는다(고른 계정을 적는 건 호출하는 쪽) ──
ROUTE_BUSY_PCT = 90.0       # 5시간·주간이 이 % 이상이면 후보에서 뺀다
ROUTE_ASK_HOLD = 6 * 3600   # '코덱스로 할까?' 를 다시 묻기까지 — 풀리는 시각을 모르면 이만큼
ROUTE_ASK_FILE = "route-ask-until"
ROUTE_MIN_DAYS = 0.5        # 주간 리셋까지 남은 날의 하한 — 리셋 직전 계정이 점수를 부풀리지 않게


def _route_windows(state: "dict | None", now: float) -> "dict[str, dict[str, dict]] | None":
    """state.json 의 windows → {계정: {창 key: 창}}. 없거나 15분 넘게 낡았거나 깨졌으면 None."""
    try:
        if not isinstance(state, dict) or now - float(state.get("at") or 0) > mla.ACCOUNT_STATE_MAX_AGE:
            return None
        ws = state.get("windows")
        if not isinstance(ws, dict):
            return None
        return {str(n): {str(w.get("key")): w for w in lst if isinstance(w, dict)} for n, lst in ws.items() if isinstance(lst, list)}
    except (TypeError, ValueError, AttributeError):
        return None


def _route_score(w: "dict[str, dict]", now: float) -> "float | None":
    """주간 남은 % ÷ 리셋까지 남은 날(최소 0.5). 후보에서 빠져야 하면(90%↑)·주간을 모르면 None."""
    try:
        five, wk = w.get("fiveHour"), w.get("weekly")
        if wk is None or float(wk.get("usedPercent")) >= ROUTE_BUSY_PCT or float((five or {}).get("usedPercent") or 0) >= ROUTE_BUSY_PCT:
            return None
        days = (float(wk["resetsAt"]) - now) / 86400.0 if wk.get("resetsAt") else 7.0
        return (100.0 - float(wk["usedPercent"])) / max(ROUTE_MIN_DAYS, days)
    except (TypeError, ValueError, KeyError):
        return None


def _route_state() -> "dict | None":
    try:
        return json.loads((accounts_dir() / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def all_busy_until(now: float, state: "dict | None" = None) -> "float | None":
    """후보 클로드 계정이 '전부' 5시간이나 주간 ≥90% 로 막혔으면 그중 가장 먼저 풀리는 시각(resetsAt, 없으면 6시간 뒤), 아니면 None.
    데이터가 없어서 후보를 못 고르는 경우(windows 없음·낡음·후보에 창 없음·주간 창 없음)는 막힌 게 아니니 None — '코덱스로 할까?' 를 묻는 판정."""
    ws = _route_windows(_route_state() if state is None else state, now)
    cands = failover_order("")
    if ws is None or not cands:
        return None
    frees = []
    try:
        for n in cands:
            w = ws.get(n)
            if not w or w.get("weekly") is None:
                return None
            busy = [x for x in (w.get("fiveHour"), w["weekly"]) if x and float(x.get("usedPercent") or 0) >= ROUTE_BUSY_PCT]
            if not busy:
                return None
            frees.append(max(float(x["resetsAt"]) if x.get("resetsAt") else now + ROUTE_ASK_HOLD for x in busy))
    except (TypeError, ValueError):
        return None
    return min(frees)


def route_ask_until(sdir: Path, now: float) -> "float | None":
    """'코덱스로 할까?' 를 이 방에 지금 물을 차례면 다시 묻기 전까지의 시각, 아니면 None — 진짜 all-busy 이고, 방 고정·잠시 옮김이 아니고,
    아직 route-ask-until 전이 아닐 때. 파일은 안 쓴다(게시에 성공한 뒤 route_ask_mark 로 적는다)."""
    sdir = Path(sdir)
    if _read_name(sdir / "account") or (sdir / ACCOUNT_ORIGIN).exists():
        return None
    try:
        if now < float((sdir / ROUTE_ASK_FILE).read_text(encoding="utf-8").strip()):
            return None
    except (OSError, ValueError):
        pass
    until = all_busy_until(now)
    return None if until is None else max(until, now + 60)


def route_ask_mark(sdir: Path, until: float) -> None:
    (Path(sdir) / ROUTE_ASK_FILE).write_text(f"{until}\n", encoding="utf-8")


def pick_account(sdir: "Path | None", now: float, state: "dict | None" = None) -> tuple[str, str]:
    """이 방을 띄울 계정과 이유 — (이름, why). 파일을 쓰지 않는다(dry-run 가능). state 를 안 주면 accounts/state.json 을 읽는다.
    pinned: 방 고정 · no-usage: 사용량 모름 → 지금 규칙 · headroom: 점수 최대 · all-busy: 후보 없음 → 지금 규칙."""
    now_rule = lambda: mla.launch_choice(account_of(sdir))
    if sdir and _read_name(Path(sdir) / "account") and not (Path(sdir) / ACCOUNT_ORIGIN).exists():
        return _read_name(Path(sdir) / "account"), "pinned"
    ws = _route_windows(_route_state() if state is None else state, now)
    if ws is None:
        return now_rule(), "no-usage"
    best, best_score = "", -1.0
    for n in failover_order(""):          # -x·토큰 없는 계정은 빠진 목록, 순서는 accounts/order — 동점이면 앞선 쪽이 남는다
        s = _route_score(ws[n], now) if n in ws else None
        if s is not None and s > best_score:
            best, best_score = n, s
    return (best, "headroom") if best else (now_rule(), "all-busy")


def route_launch(sdir: Path, now: "float | None" = None) -> "tuple[str, str, Callable[[], None]]":
    """새 세션·새 방 첫 기동 직전에 부른다 — (계정, why, undo). headroom 이면 고른 계정을 account-last·account-running 에만 적어
    session_env 가 그 계정으로 띄우게 한다(account·account-origin 은 안 건드린다 — account_return_tick 과 다투지 않게).
    undo() 는 그 두 파일을 원래대로 돌린다(고른 계정으로 못 떴을 때 지금 규칙으로 다시 띄우는 용).
    잠시 옮긴 방(account-origin 있음)은 되돌림이 맡으니 고르지 않는다(why=moved). 그 밖의 why 는 지금 규칙 그대로 — 파일을 안 쓴다."""
    import time
    sdir = Path(sdir)
    now = time.time() if now is None else now
    if (sdir / ACCOUNT_ORIGIN).exists():
        return mla.launch_choice(account_of(sdir)), "moved", lambda: None
    name, why = pick_account(sdir, now)
    if why != "headroom":
        return name, why, lambda: None
    files = [sdir / "account-running", sdir / ACCOUNT_LAST]
    prev = {}
    for f in files:
        try:
            prev[f] = f.read_text(encoding="utf-8")
        except OSError:
            prev[f] = None
        f.write_text(name + "\n", encoding="utf-8")
    def undo() -> None:
        for f, txt in prev.items():
            if txt is None:
                f.unlink(missing_ok=True)
            else:
                f.write_text(txt, encoding="utf-8")
    return name, why, undo


def cli_route(a: Any) -> int:
    """`marina session route <방>` — dry-run. 이 방이 지금 새로 뜨면 어느 계정인지(계정 · 라벨 · why)만 한 줄로. 아무것도 안 쓴다."""
    import time
    import marina_session as ms
    rec = ms.find_session(a.ref)
    if rec.get("kind") in ms.CHAT_KINDS or not _is_claude_rec(rec):
        print("- - 클로드 개발 방이 아니라 고르지 않는다")
        return 0
    name, why = pick_account(Path(str(rec.get("stateDir") or "")), time.time())
    print(f"{name} {account_label(name)} {why}")
    return 0


def _is_claude_rec(rec: "dict") -> bool:
    import marina_engine
    return marina_engine.engine_name(rec) == "claude"


def routable(rec: "dict") -> bool:
    """새 세션·새 방 첫 기동에서 계정을 고를 방인가 — 클로드 개발 방(채팅방·로비·코덱스·제미나이 제외)."""
    import marina_session as ms
    return rec.get("kind") not in ms.CHAT_KINDS and _is_claude_rec(rec)
