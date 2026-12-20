"""봇의 계정 안내·로그인 갱신·시스템 줄·숫자판·대시보드·'입력 중…' (marina_discord_bot 에서 뗌, 엔진 나누기 E6-8)"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import json
import marina_board
import marina_discord_boxes
import marina_discord_failover
import marina_engine
import marina_session as ms
import subprocess
import time


_TOPIC_ACCOUNT = ms.TOPIC_ACCOUNT     # 정규식은 marina_session 에 하나(📦 보관 접두와 순서를 같이 맞추려고)


def account_tick() -> None:
    """방이 실제로 다른 계정으로 뜨면(account-running 이 account-shown 과 다르면) 채널에 한 줄 알리고
    채널 주제 앞에 '🔑 B · ' 를 붙인다(A 는 표시 없음 — 기본이라 조용히). 실패하면 다음 tick 에 다시."""
    import marina_discord_bot as mb
    dc = None
    for rec in ms.load_sessions():
        kind = str(rec.get("kind") or "")
        eng = marina_engine.engine_of(rec)
        if kind in ms.CHAT_KINDS or not eng.HAS_ACCOUNTS or kind.endswith("lobby") or not rec.get("channelId"):
            continue
        sd = Path(str(rec.get("stateDir") or "/nonexistent"))
        if not sd.is_dir() or not ms.tmux_alive(str(rec.get("tmux") or "")):
            continue
        cur = ms.running_account(sd)
        try:
            prev = (sd / "account-shown").read_text(encoding="utf-8").strip() or ms.ACCOUNT_DEFAULT
        except OSError:
            prev = ms.ACCOUNT_DEFAULT
        label, shown = eng.account_label(rec, cur)     # 코덱스 계정 이름(b)을 클로드 b 계정과 헷갈리지 않게 늘 "코덱스"
        try:
            prev_label = (sd / "account-label-shown").read_text(encoding="utf-8").strip()
        except OSError:
            prev_label = ""      # 기록 전 방(2026-12-08 이전)은 주제에 옛 글자(B)가 있을 수 있다 — 한 번 다시 쓴다
        if cur == prev and (prev_label == label or not shown):
            continue             # 계정 글자만 바뀌었으면(labels.json) 주제만 다시 쓴다(형 2026-12-08 "방 제목에 B 아직 남아있는데")
        ch = str(rec["channelId"])
        try:
            dc = dc or mb._dc(ms.load_config())
            topic = str((dc._req("GET", f"/channels/{ch}") or {}).get("topic") or "")
            dc._req("PATCH", f"/channels/{ch}", {"topic": ms.compose_topic(topic, account=label if shown else "")})     # 📦 보관 접두는 그대로 두고 🔑 만 갈아 끼운다
            if cur != prev and not marina_discord_failover._recent_failover(sd):     # 한도로 바꾼 직후면 failover 알림이 이미 같은 말을 했다(형 2026-11-17 '상황에 안 맞는 메시지 남발')
                dc._req("POST", f"/channels/{ch}/messages", {"content": f"🔑 이 방은 이제 **{label} 계정**으로 떠 있어",
                                                              "allowed_mentions": {"parse": []}})
        except ms.SessionError as exc:
            mb._log(f"account_tick {ch}: {type(exc).__name__}")
            if getattr(exc, "code", 0) not in (403, 404):     # 지워졌거나 못 만지는 채널은 다시 시도해도 같다 — 기록하고 넘어간다
                continue
        (sd / "account-shown").write_text(cur + "\n", encoding="utf-8")
        (sd / "account-label-shown").write_text(label + "\n", encoding="utf-8")


LOGIN_RENEW_RETRY_S = 6 * 3600   # 자동 연장이 실패하면(Aside 꺼짐 등) 이만큼 뒤에 다시 — 🔑 경고는 #상태에 계속 남는다


_renew_state: dict[str, Any] = {"at": float("-inf"), "running": False}


def _run_login_renew() -> bool:
    """marina_login_renew.sh — claude auth login 을 tmux 에 띄우고 Aside(u0) 로 승인해 코드를 붙인다(2026-11-17 실측 성공)."""
    import marina_discord_bot as mb
    r = subprocess.run(["bash", str(Path(__file__).with_name("marina_login_renew.sh"))], capture_output=True, text=True, timeout=300)
    mb._log(f"login_renew: rc={r.returncode} {(r.stdout or '').strip()[-120:]}")
    return r.returncode == 0


def login_renew_tick(now: float, expiry=None, run=None, spawn=None) -> bool:
    """A 계정 로그인 만료가 사흘 안이면 묻지 않고 자동으로 연장한다(형 2026-11-17 "나한테 물어보지말고 너가 자동으로 연장").
    뒤 스레드에서 한 번에 하나, 실패하면 6시간 뒤 다시. 성공하면 만료 캐시를 비워 #상태 🔑 가 바로 사라지게."""
    import marina_discord_panel
    import marina_discord_bot as mb
    exp = float(((expiry or marina_board.login_expiry)() or {}).get(ms.ACCOUNT_DEFAULT) or 0)
    if not exp or exp - now > marina_board.LOGIN_WARN_S or _renew_state["running"] or now - _renew_state["at"] < LOGIN_RENEW_RETRY_S:
        return False
    _renew_state.update(at=now, running=True)
    def job() -> None:
        try:
            if (run or _run_login_renew)():
                marina_board._login_cache["at"] = 0.0
        except Exception as exc:
            mb._log(f"login_renew job failed: {type(exc).__name__}")
        finally:
            _renew_state["running"] = False
    (spawn or marina_discord_panel._spawn_bg)(job)
    return True


def _g(n: float) -> str:
    """바이트 → '21.3' / '36' (GB 단위, 소수 .0 은 뗀다)."""
    s = f"{n / (1 << 30):.1f}"
    return s[:-2] if s.endswith(".0") else s


def _gbar(pct: float) -> str:
    import marina_discord_bot as mb
    return "`" + mb._bar(max(0.0, min(100.0, pct))) + "`"


def cpu_line(cpu: "float | None", load: "float | None", ncpu: "int | None") -> str:
    """맥 전체 중 몇 % + 코어 몇 개 분량 + 코어보다 일이 많으면 '밀림 N배'(형 2026-10-06·11-06)."""
    if cpu is None or not ncpu:
        return ""
    pct = min(100, round(cpu))
    wait = (load or 0.0) / ncpu
    light = "🔴" if pct >= 90 or wait >= 2 else "🟡" if pct >= 70 or wait >= 1 else "🟢"
    return (f"CPU {light} {pct}% {_gbar(pct)} {ncpu}코어 중 {pct * ncpu / 100:.1f}개"
            + (f" · 밀림 {wait:.1f}배" if wait >= 1 else ""))


def mem_line(used: "float | None", level: "int | None", total: "float | None") -> str:
    """신호등은 macOS 가 스스로 매긴 압박 단계(모르면 사용률). 쓴 양 = 사용률 × 전체."""
    if used is None:
        return ""
    if level is None:
        light = "🔴" if used >= 90 else "🟡" if used >= 80 else "🟢"
    else:
        light = "🔴" if level >= 4 else "🟡" if level >= 2 else "🟢"
    amount = f"{_g(used / 100 * total)} / {_g(total)}GB ({round(used)}%)" if total else f"{round(used)}%"
    return f"메모리 {light} {amount} {_gbar(used)}"


def swap_line(used: "float | None", total: "float | None") -> str:
    """쓴/전체 비율 ≥50% 노랑 ≥80% 빨강, 1GB 미만이면 초록. 스왑이 없으면(전체 0) 줄을 뺀다."""
    if used is None or not total:
        return ""
    ratio = used / total * 100
    light = "🟢" if used < (1 << 30) else "🔴" if ratio >= 80 else "🟡" if ratio >= 50 else "🟢"
    return f"스왑 {light} {_g(used)} / {_g(total)}GB {_gbar(ratio)}"


def heavy_text(counts: "tuple[int, int] | None") -> str:
    if not counts or not (counts[0] or counts[1]):
        return ""
    return f"🧪 실행 {counts[0]}" + (f" · 대기 {counts[1]}" if counts[1] else "")


def box_text(b: dict[str, Any]) -> str:
    if not b.get("up"):
        return f"{b.get('name')} 꺼짐"
    cpu = min(100, int(float(b.get("cpu") or 0) + 0.5))
    mem = int(float(b.get("mem") or 0) + 0.5)
    c = "🔴" if cpu >= 90 else "🟡" if cpu >= 70 else "🟢"
    m = "🔴" if mem >= 90 else "🟡" if mem >= 80 else "🟢"
    return f"{b.get('name')} CPU {c} {cpu}% · 메모리 {m} {mem}%" + (f" · 🧪 {b['heavy']}" if b.get("heavy") else "")


def box_lines(b: dict[str, Any]) -> list[str]:
    """윈도우 본체 값이 있으면 맥 섹션과 같은 꼴(제목 + CPU·메모리·스왑 바), 아래 작은 글씨로 WSL 값(형 2026-11-09).
    없으면(리눅스 박스·꺼짐·윈도우 줄 못 읽음) 옛 한 줄."""
    w = b.get("win") if b.get("up") else None
    if not w:
        return ["-# " + box_text(b)]
    total = w["memTotal"]
    used = (total - w["memFree"]) / total * 100
    rows = [cpu_line(min(100.0, w["cpu"]), None, w["ncpu"]), mem_line(used, None, total),
            swap_line(w["swapUsed"], w["swapTotal"])]
    wsl = box_text(dict(b, name="WSL"))
    top = w.get("top")
    if top and w["cpu"] >= marina_discord_boxes.BUSY_ALERT_PCT and w.get("ncpu"):
        rows.append(f"-# 🔥 가장 바쁜 것: {top[0]} {round(top[1] / w['ncpu'])}%")   # 코어 단위 → 전체 대비
    return [f"### 🪟 {b.get('name')}"] + [x for x in rows if x] + ["-# " + wsl]


def footer(snap: dict[str, Any]) -> str:
    """'### 🖥 맥'(CPU·메모리·스왑 줄 + 디스크·실행·시각 작은 글씨) → 원격 박스 줄 → '### 🔥 많이 쓰는 곳' 표(형 2026-11-06 "제대로").
    원격 박스는 자기 줄로 — 맥·윈도우가 섞이면 어느 기계 값인지 헷갈린다(형 2026-11-05)."""
    parts = [f"디스크 {snap.get('diskFree', 0) // (1 << 30)}GB 남음", heavy_text(snap.get("heavy")),
             f"<t:{int(time.time())}:R> 갱신"]
    mac = [cpu_line(snap.get("cpu"), snap.get("load"), snap.get("ncpu")),
           mem_line(snap.get("memUsed"), snap.get("memLevel"), snap.get("memTotal")),
           swap_line(snap.get("swapUsed"), snap.get("swapTotal"))]
    return "\n".join([f"### 🖥 {snap.get('hostName') or '맥'}"] + [x for x in mac if x] + ["-# " + " · ".join(p for p in parts if p)]
                     + [x for b in snap.get("boxes") or [] for x in box_lines(b)]
                     + ([snap["resources"]] if snap.get("resources") else []))


def _owner_channel(dc: ms.Discord, cfg: dict[str, Any], name: str, kind: int, position: int = 0, parent: str = "") -> str:
    """@everyone 은 막고 형·봇만 연다(만들 때 덮어쓰기 — 봇에 역할 관리 권한이 없어도 된다)."""
    import marina_discord_bot as mb
    guild = str(cfg["guildId"])
    if kind == 4:   # 빈 카테고리 = 숫자판: 보이기만(눌러도 접히기만 — 음성 채널은 서버 주인이 들어가졌다)
        owner = {"allow": str(ms._VIEW), "deny": "0"}
    else:           # #상태: 읽기만
        owner = {"allow": str(ms._VIEW | mb._HISTORY), "deny": str(mb._SEND)}
    bot = ms._TALK | (mb._MANAGE if kind == 4 else 0)
    ow = [{"id": guild, "type": 0, "allow": "0", "deny": str(ms._VIEW)},
          {"id": dc.me(), "type": 1, "allow": str(bot), "deny": "0"}]
    ow += [dict(owner, id=u, type=1) for u in mb.owner_ids(cfg)]
    body = {"name": name, "type": kind, "position": position, "permission_overwrites": ow}
    if parent:
        body["parent_id"] = parent
    r = dc._req("POST", f"/guilds/{guild}/channels", body)
    return str(r["id"])


def board_snap(snap: dict[str, Any], codex: bool) -> dict[str, Any]:
    """판 하나가 그릴 스냅샷 — 방을 codex 여부로 거르고, 코덱스 판은 사용량을 그 계정의 rollout rate_limits 로 바꾼다(스펙 §7)."""
    rows = [r for r in snap["sessions"] if bool(r.get("codex")) == codex]
    out = dict(snap, sessions=rows, anyBusy=any(r["busy"] for r in rows))
    if codex:
        out.update(usage=marina_engine.engine_by_name("codex").usage_windows(),
                   accountUsage={}, loginExpiry={}, roleUsage=[], geminiUsage=[], agyClaudeUsage=[], geminiImages={})
    return out


def dashboard_tick(st: dict[str, Any], snap: dict[str, Any] | None = None, codex: bool = False) -> None:
    import marina_discord_bot as mb
    cfg = ms.load_config()
    key, parent = "dashboard", ""
    if codex:      # 코덱스 판 = chat-bot 카테고리 안의 #상태. 방을 한 번도 안 만들었으면(카테고리 id 없음) 할 일 없다
        import marina_codex
        parent = str(marina_codex.codex_cfg(cfg).get("categoryId") or "")
        if not parent:
            return
        key = "codexDashboard"
    dc = mb._dc(cfg)
    if not st:
        st.update(mb._load_state().get(key) or {})
    if not snap:
        snap = marina_board.snapshot()
        if not codex:
            marina_board.write_board(snap)       # board.json — 30초 렌더가 만든 이 snapshot 으로(새 수집을 따로 돌리지 않는다)
    snap = board_snap(snap, codex)
    comps = mb.render(snap)
    body = json.dumps(comps, ensure_ascii=False, sort_keys=True)
    if body == st.get("body") and st.get("messageId"):
        return
    msg = {"flags": mb.COMPONENTS_V2, "components": comps + [mb._text(footer(snap))], "allowed_mentions": {"parse": []}}
    if st.get("messageId") and st.get("v") != 2:
        # 예전 글자 형식 메시지는 새 형식으로 고칠 수 없다 — 지우고 새로 올린다
        try:
            dc._req("DELETE", f"/channels/{st['channelId']}/messages/{st['messageId']}")
        except ms.SessionError:
            pass
        st.pop("messageId", None)
    for _ in range(2):
        if not st.get("channelId"):
            st.clear()
            st["channelId"] = _owner_channel(dc, cfg, mb.DASHBOARD_NAME, 0, parent=parent)
            mb._save_section(key, dict(st))      # 다음 단계가 실패해도 채널을 또 만들지 않게(리뷰 M4)
        try:
            if st.get("messageId"):
                dc._req("PATCH", f"/channels/{st['channelId']}/messages/{st['messageId']}", msg)
            else:
                st["messageId"] = str(dc._req("POST", f"/channels/{st['channelId']}/messages", msg).get("id") or "")
            st.update(body=body, v=2)
            break
        except ms.DiscordError as exc:
            if exc.code != 404:
                raise
            # 메시지를 지웠으면 새로 올리고, 채널을 지웠으면 채널부터 다시 만든다
            if st.get("messageId"):
                st.pop("messageId", None)
                try:
                    dc._req("GET", f"/channels/{st['channelId']}")
                except ms.DiscordError as gone:
                    if gone.code != 404:      # 일시 오류로 채널을 새로 만들지 않는다(리뷰 M4)
                        raise
                    st.pop("channelId", None)
            else:
                st.pop("channelId", None)
    mb._save_section(key, dict(st))


def _meter_apply(dc: ms.Discord, cfg: dict[str, Any], meters: dict[str, dict[str, Any]], saved: dict[str, Any],
                 key: str, label: str, w: "dict[str, Any] | None", pos: int, name: "str | None" = None) -> None:
    """숫자판 하나(빈 카테고리 이름 `📊 라벨 N%`, name 을 주면 그 이름)를 맞춘다 — 클로드·코덱스 판이 같이 쓴다."""
    import marina_discord_bot as mb
    st = meters.setdefault(key, {})
    if not st:
        st.update(saved.get(key) or {})
    if st.get("channelId") and st.get("kind") != 4:
        # 예전 음성 숫자판(서버 주인은 눌러서 들어가졌다) — 지우고 카테고리로 다시 만든다
        try:
            dc._req("DELETE", f"/channels/{st['channelId']}")
        except ms.SessionError:
            pass
        st.clear()
    if w is None:
        return
    name = name or f"📊 {label} {round(float(w.get('usedPercent') or 0))}%"
    if st.get("channelId") and st.get("name") == name:
        return
    # 이름 변경은 10분 2회 제한 — 데몬을 연달아 재시작해도 넘지 않게 마지막 변경 시각을 저장해 둔다(리뷰 M5)
    if st.get("channelId") and time.time() - float(st.get("renamedAt") or 0) < mb.WEEKLY_EVERY:
        return
    if st.get("channelId"):
        try:
            dc._req("PATCH", f"/channels/{st['channelId']}", {"name": name})
        except ms.DiscordError as exc:
            if exc.code not in (403, 404):     # 지워졌거나 봇이 못 만지게 됐다 → 새로 만든다
                raise
            mb._log(f"{key} meter {st.get('channelId')} gone/forbidden ({exc.code}), recreating")
            st.clear()
    if not st.get("channelId"):
        st.update(channelId=_owner_channel(dc, cfg, name, 4, pos), kind=4)
        mb._save_section(key, dict(st, name=name, renamedAt=time.time()))   # 다음 단계가 실패해도 또 만들지 않게
    st.update(name=name, renamedAt=time.time())
    mb._save_section(key, dict(st))


def _meter_drop(dc: ms.Discord, meters: dict[str, dict[str, Any]], saved: dict[str, Any], key: str) -> None:
    """더 안 쓰는 숫자판(합치기 전 5시간 칸)을 지운다. 이미 없으면 아무것도 안 한다."""
    import marina_discord_bot as mb
    cid = (meters.pop(key, None) or saved.get(key) or {}).get("channelId")
    if not cid:
        return
    try:
        dc._req("DELETE", f"/channels/{cid}")
    except ms.DiscordError as exc:
        if exc.code not in (403, 404):
            raise
    mb._save_section(key, {})


def _meter_pair(dc: ms.Discord, cfg: dict[str, Any], meters: dict[str, dict[str, Any]], saved: dict[str, Any],
                prefix: str, label: str, ws: "list[dict[str, Any]]", pos: int) -> None:
    """한 계정(엔진)의 5시간·주간을 한 칸으로 — `📊 라벨 주간 N% (5시간 M% ↻HH:MM)`(형 2026-12-08 "한칸인데 5시간 리셋 시간도 같이").
    리셋은 고정 시각 — 칸 이름은 10분 2회만 바뀌어 '몇 시간 후'는 금방 틀린다. 주간 창이 없으면 5시간 칸 하나."""
    by = {x.get("key"): x for x in ws}
    lab = f"{label} " if label else ""
    def pct(k: str) -> int:
        return round(float(by[k].get("usedPercent") or 0))
    five = ""
    if "fiveHour" in by:
        at = by["fiveHour"].get("resetsAt")
        five = f"5시간 {pct('fiveHour')}%" + (f" ↻{time.strftime('%H:%M', time.localtime(at))}" if isinstance(at, (int, float)) and at > 0 else "")
    # 칸은 계정당 `<prefix>weekly` 하나 — 주간 창이 잠깐 빠져도(파싱 실패) 같은 칸을 5시간으로 고쳐 쓴다(리뷰 I1)
    if "weekly" in by:
        _meter_apply(dc, cfg, meters, saved, f"{prefix}weekly", label, by["weekly"], pos,
                     f"📊 {lab}주간 {pct('weekly')}%" + (f" ({five})" if five else ""))
    elif five:
        _meter_apply(dc, cfg, meters, saved, f"{prefix}weekly", label, by["fiveHour"], pos, f"📊 {lab}{five}")
    else:
        return
    # 합치기 전 칸(5시간·코덱스 w<분> 창)은 지운다(리뷰 I2). 기본 계정은 접두사가 없어 'fiveHour' 만 — 다른 상태 키를 건드리지 않게
    stale = {f"{prefix}fiveHour"} | ({k for k in list(meters) + list(saved) if k.startswith(prefix)} - {f"{prefix}weekly"} if prefix else set())
    for k in sorted(stale):
        _meter_drop(dc, meters, saved, k)


def meter_tick(meters: dict[str, dict[str, Any]]) -> None:
    """사용량 숫자판 — 형만 보이는 빈 카테고리 이름에 5시간·주간 %."""
    import marina_discord_bot as mb
    cfg = ms.load_config()
    dc = mb._dc(cfg)
    others = marina_board.account_usage()
    plan = [("", ms.account_label(ms.ACCOUNT_DEFAULT) if others else "", marina_board.claude_usage())]      # 계정이 둘 이상이면 계정 글자를 붙인다
    plan += [(f"{n}:", ms.account_label(n), ws) for n, ws in sorted(others.items())]
    saved = mb._load_state()
    for pos, (prefix, label, ws) in enumerate(plan):
        _meter_pair(dc, cfg, meters, saved, prefix, label, ws, pos)


def codex_meter_tick(meters: dict[str, dict[str, Any]]) -> None:
    """코덱스 사용량 숫자판 — rollout 의 rate_limits 창마다 `📊 코덱스 주간 N%`. rollout 이 없으면(창 없음) 만들지 않는다."""
    import marina_discord_bot as mb
    cfg = ms.load_config()
    windows = marina_engine.engine_by_name("codex").usage_windows()
    if not windows:
        return
    dc = mb._dc(cfg)
    saved = mb._load_state()
    _meter_pair(dc, cfg, meters, saved, "codex:", "코덱스", windows, 0)


def gemini_meter_tick(meters: dict[str, dict[str, Any]]) -> None:
    """제미나이 사용량 숫자판 — `📊 제미나이 주간 N%`. agy 가 없거나 창이 없으면 만들지 않는다."""
    import marina_discord_bot as mb
    windows = marina_engine.engine_by_name("gemini").usage_windows()
    if not windows:
        return
    cfg = ms.load_config()
    dc = mb._dc(cfg)
    saved = mb._load_state()
    _meter_pair(dc, cfg, meters, saved, "gemini:", "제미나이", windows, 0)


def typing_tick(snap: dict[str, Any], ty: dict[str, float], now: float, agents: "set[str] | None" = None) -> None:
    # 뒤에서 서브에이전트가 도는 채널(agents)에도 켠다 — 채널만 봐선 멈춘 건지 도는 건지 몰랐다(형 2026-10-06).
    # snap 의 bg 는 안 쓴다: 끝난 에이전트가 5분 남고, 오래 떠 있는 셸·쉬는 팀원 목록에도 켜진다(리뷰 I1)
    import marina_discord_bot as mb
    busy = sorted({r["channelId"] for r in snap["sessions"] if r["busy"]} | (agents or set()))
    if not busy:
        return
    dc = mb._dc(ms.load_config())
    for ch in busy:
        if now - ty.get(ch, 0.0) >= mb.TYPING_EVERY:
            ty[ch] = now
            try:
                dc._req("POST", f"/channels/{ch}/typing")
            except ms.SessionError:
                pass
