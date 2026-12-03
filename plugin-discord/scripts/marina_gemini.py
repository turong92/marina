"""제미나이(agy, 형 구독) 사용량 창 — `agy usage` 를 읽어 #상태·숫자판이 쓰는 창 모양으로 바꾼다.
출력(실측 2026-12-03, 탭 구분): `Gemini Models\tWeekly Limit Remaining\t99%\t2026-12-10T04:54:57Z`.
'Claude and GPT models' 줄도 나오지만 리셋이 1970(= 안 씀)이라 뺀다.
"""
import json
import os
import shutil
import subprocess
import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

TTL = 600            # agy 를 매 틱 부르지 않게 10분 캐시(숫자판 이름 변경 주기와 같다)
_cache: Dict[str, Any] = {}
_KINDS = (("Five Hour", "fiveHour", "5시간"), ("Weekly", "weekly", "주간"))


def parse_usage(text: str) -> List[Dict[str, Any]]:
    found: Dict[str, Dict[str, Any]] = {}
    for line in (text or "").splitlines():
        cols = [c.strip() for c in line.split("\t")]
        if len(cols) < 4 or not cols[0].startswith("Gemini"):
            continue
        for head, key, label in _KINDS:
            if cols[1].startswith(head):
                try:
                    left = float(cols[2].rstrip("%"))
                except ValueError:
                    break
                w: Dict[str, Any] = {"key": key, "label": label, "usedPercent": round(100.0 - left, 1)}
                try:
                    w["resetsAt"] = datetime.fromisoformat(cols[3].replace("Z", "+00:00")).timestamp()
                except ValueError:
                    pass
                found[key] = w
                break
    return [found[k] for _, k, _ in _KINDS if k in found]


def _agy() -> Optional[str]:
    path = os.environ.get("PATH", "") + os.pathsep + "/opt/homebrew/bin" + os.pathsep + "/usr/local/bin"
    return shutil.which("agy", path=path)


def _run_usage() -> str:
    agy = _agy()
    if not agy:
        raise OSError("agy 없음")
    got = subprocess.run([agy, "usage"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    return got.stdout or ""


def _log(msg: str) -> None:
    try:
        import marina_discord_bot
        marina_discord_bot._log(msg)
    except Exception:
        pass


def _refresh(run: Callable[[], str]) -> None:
    """agy usage 를 한 번 읽는다(4~5초, 실측). 실패하면 마지막 성공값을 두고 시도 시각만 남긴다(줄이 깜빡이지 않게)."""
    try:
        out = run()
        val = parse_usage(out)
        if not val:
            _log(f"gemini usage: 창 없음 — {(out or '').strip().splitlines()[:1]}")
    except (OSError, subprocess.SubprocessError) as exc:
        val = []
        _log(f"gemini usage failed: {type(exc).__name__}: {exc}")
    now = time.time()
    if val:
        _cache.update(ok=now, val=val)
    _cache.update(tried=now, busy=False)


GCP_USD_PER_IMAGE = 0.067   # 금액 없는 기록 — Vertex gemini-3.1-flash-image 1K 그림(1,120 토큰 × $60/1M, 2026-12-03 가격표)
USD_KRW = 1450              # #상태 '약 N원' 어림용 고정 환율(정산값 아님)


def images_today() -> Dict[str, Any]:
    """오늘(한국 날짜) 그린 그림 장수 — shared/bin/gemini-image(-gcp) 가 한 장마다 남기는 기록.
    agy = 형 구독 한도 안, gcp = 한도가 끝나 오베이션 개인 GCP 로 넘긴 것(장당 과금)."""
    from datetime import timedelta, timezone
    day = datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d")
    home = os.environ.get("MARINA_HOME") or os.path.expanduser("~/.marina")
    got: Dict[str, Any] = {"agy": 0, "gcp": 0, "gcpUsd": 0.0}
    try:
        with open(os.path.join(home, "state", "gemini-image.jsonl"), encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and str(e.get("ts", "")).startswith(day) and e.get("via") in ("agy", "gcp"):
                    got[e["via"]] += 1
                    if e["via"] == "gcp":
                        try:
                            got["gcpUsd"] += float(e.get("usd", GCP_USD_PER_IMAGE))
                        except (TypeError, ValueError):
                            got["gcpUsd"] += GCP_USD_PER_IMAGE
    except OSError:
        pass
    return got


def rate_windows(run: Optional[Callable[[], str]] = None, wait: bool = False) -> List[Dict[str, Any]]:
    """Gemini 5시간·주간 창 — 마지막으로 읽은 값. 10분 지나면 뒤에서 다시 읽는다(데몬 틱을 막지 않게, wait=True 면 기다린다 — 시험용).
    TTL×3 넘게 못 읽었으면(agy 없음·로그인 풀림) 빈 목록 — 묵은 값을 지금 값처럼 보이지 않는다."""
    now = time.time()
    if now - float(_cache.get("tried") or 0) >= TTL and not _cache.get("busy"):
        _cache["busy"] = True
        if wait:
            _refresh(run or _run_usage)
        else:
            threading.Thread(target=_refresh, args=(run or _run_usage,), name="gemini-usage", daemon=True).start()
    if now - float(_cache.get("ok") or 0) <= TTL * 3:
        return list(_cache.get("val") or [])
    return []
