#!/usr/bin/env python3
"""원격 박스 수집(설정 statusBoxes) — ssh 로 CPU·메모리·heavy-remote 수를 뒤에서 1분마다 읽어 둔다.
그리기(box_text·box_lines)는 marina_discord_bot 에 남는다. 이 모듈은 bot 을 부르지 않는다."""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any


# ── 원격 박스(설정 statusBoxes: [{"name": "윈도우", "ssh": "win-wsl"}]) ── 형 2026-11-05
# 리눅스 박스의 CPU(1초 표본)·메모리·heavy-remote 컨테이너 수를 ssh 로 읽는다. #상태 갱신을 막지 않게 뒤에서 1분마다.
# 맥 박스(맥북, 형 2026-12-15)는 /proc/stat 이 없다 — ps 합계/코어 수 = CPU, vm_stat 의 active+wired+compressed = 메모리.
_MAC_BOX = ("n=$(sysctl -n hw.ncpu); c=$(ps -A -o %cpu= | awk '{s+=$1} END{print s+0}'); t=$(sysctl -n hw.memsize); "
            "u=$(vm_stat | awk '/page size of/{p=$8} /Pages active/{a=$3} /Pages wired/{w=$4} /occupied by compressor/{z=$5} END{print (a+w+z)*p}'); "
            "h=$(PATH=$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH docker ps -q --filter label=purpose=heavy-remote 2>/dev/null | wc -l); "
            "awk -v c=\"$c\" -v n=\"$n\" -v u=\"$u\" -v t=\"$t\" -v h=\"$h\" 'BEGIN{x=c/n; if(x>100)x=100; printf \"CPU=%.1f MEM=%.1f HEAVY=%d\\n\", x, u*100/t, h}'")
_BOX_SCRIPT = ("if [ ! -r /proc/stat ]; then " + _MAC_BOX + "; exit 0; fi; "
               "read -r _ a b c d e f g h _ < /proc/stat; sleep 1; read -r _ A B C D E F G H _ < /proc/stat; "
               "t=$(( (A+B+C+D+E+F+G+H) - (a+b+c+d+e+f+g+h) )); i=$(( (D+E) - (d+e) )); "
               "m=$(awk '/^MemTotal/{t=$2} /^MemAvailable/{a=$2} END{printf \"%.1f\", (t-a)*100/t}' /proc/meminfo); "
               "n=$(docker ps -q --filter label=purpose=heavy-remote 2>/dev/null | wc -l); "
               "awk -v t=$t -v i=$i -v m=$m -v n=$n 'BEGIN{printf \"CPU=%.1f MEM=%s HEAVY=%d\\n\", (t>0?(t-i)*100/t:0), m, n}'"
               # WSL 이면 윈도우 본체도 — 위 값은 WSL VM 몫(16GB·12코어)이라 게임 등 윈도우 쪽 부하가 안 보인다(형 2026-11-09).
               # CPU 는 작업 관리자와 같은 Processor Utility(부스트로 100 넘을 수 있음), 스왑 = 페이지 파일(MB)
               "; p=/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe; [ -x $p ] && $p -NoProfile -NonInteractive "
               "-Command '$o=Get-CimInstance Win32_OperatingSystem; $c=(Get-CimInstance Win32_PerfFormattedData_Counters_ProcessorInformation"
               " | Where-Object {$_.Name -eq \"_Total\"}).PercentProcessorUtility; $f=Get-CimInstance Win32_PageFileUsage"
               " | Measure-Object AllocatedBaseSize,CurrentUsage -Sum; $n=(Get-CimInstance Win32_ComputerSystem).NumberOfLogicalProcessors;"
               # 가장 바쁜 프로세스(코어 하나=100) — 바쁠 때 #상태에 이름을 띄운다(형 2026-11-09 '낭비 경보': 켜 둔 에뮬이 93%)
               " $t=Get-CimInstance Win32_PerfFormattedData_PerfProc_Process | Where-Object {$_.Name -notmatch \"^(_Total|Idle)$\"}"
               " | Sort-Object PercentProcessorTime -Descending | Select-Object -First 1;"
               " \"WIN CPU=$c N=$n MT=$($o.TotalVisibleMemorySize) MF=$($o.FreePhysicalMemory) PT=$($f[0].Sum) PU=$($f[1].Sum) TOP=$($t.Name):$($t.PercentProcessorTime)\"'"
               " | tr -d '\\r'; true")
_BOX_TTL = 60.0
_BOX_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_BOX_BUSY: set[str] = set()


def _box_probe(ssh: str) -> "str | None":
    try:
        # 접속 하나를 다시 쓴다(heavy-remote 와 같은 ControlPath) — 1분마다 새 ssh 를 열지 않게(형 2026-11-05)
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "ControlMaster=auto",
                            "-o", "ControlPath=/tmp/hr-%C", "-o", "ControlPersist=300", ssh, _BOX_SCRIPT],
                           capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def parse_box(out: "str | None") -> "dict[str, Any] | None":
    m = re.search(r"CPU=([\d.]+)\s+MEM=([\d.]+)\s+HEAVY=(\d+)", out or "")
    if not m:
        return None
    v: dict[str, Any] = {"cpu": float(m.group(1)), "mem": float(m.group(2)), "heavy": int(m.group(3))}
    w = re.search(r"WIN CPU=([\d.]+) N=(\d+) MT=(\d+) MF=(\d+) PT=(\d*) PU=(\d*)", out or "")
    if w and int(w.group(3)):
        v["win"] = {"cpu": float(w.group(1)), "ncpu": int(w.group(2)),
                    "memTotal": int(w.group(3)) * 1024.0, "memFree": int(w.group(4)) * 1024.0,      # KB
                    "swapTotal": int(w.group(5) or 0) * float(1 << 20), "swapUsed": int(w.group(6) or 0) * float(1 << 20)}  # MB
        t = re.search(r"TOP=(\S+):(\d+)", out or "")
        if t:
            v["win"]["top"] = (t.group(1), float(t.group(2)))
    return v


BUSY_ALERT_PCT = 50.0      # 윈도우 전체가 이만큼 바쁘면 가장 바쁜 프로세스 이름을 띄운다


def _note_box_up(ssh: str) -> None:
    """붙었다는 사실만 marina 런타임의 접속 기록(<MARINA_HOME>/remote-health)에 남긴다 — 1분마다 보는 값이라
    기동이 '방금까지 붙던 박스'를 알고 순간 끊김에 맥으로 넘어가지 않는다(형 2026-11-05). 꺼짐 판정은 런타임이 직접 한다."""
    host = "ssh://" + ssh
    d = Path(os.environ.get("MARINA_HOME") or Path.home() / ".marina") / "remote-health"
    try:
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / f".bot-{os.getpid()}.json"
        tmp.write_text(json.dumps({"ts": time.time(), "up": True}), encoding="utf-8")
        os.replace(tmp, d / (re.sub(r"[^A-Za-z0-9._-]+", "_", host) + ".json"))
    except OSError:
        pass


def _box_refresh(name: str, ssh: str) -> None:
    try:
        v = parse_box(_box_probe(ssh))
        _BOX_CACHE[ssh] = (time.time(), dict({"name": name, "up": True}, **v) if v else {"name": name, "up": False})
        if v:
            _note_box_up(ssh)
    finally:
        _BOX_BUSY.discard(ssh)


def box_stats(cfg: dict[str, Any], wait: bool = False) -> list[dict[str, Any]]:
    """설정된 박스마다 마지막으로 읽은 값. 1분 지난 것은 뒤에서 다시 읽는다(wait=True 면 기다린다 — 시험용)."""
    out = []
    for b in cfg.get("statusBoxes") or []:
        if not isinstance(b, dict) or not b.get("ssh"):
            continue
        name, ssh = str(b.get("name") or b["ssh"]), str(b["ssh"])
        got = _BOX_CACHE.get(ssh)
        if (not got or time.time() - got[0] > _BOX_TTL) and ssh not in _BOX_BUSY:
            _BOX_BUSY.add(ssh)
            if wait:
                _box_refresh(name, ssh)
            else:
                threading.Thread(target=_box_refresh, args=(name, ssh), name=f"box-{ssh}", daemon=True).start()
            got = _BOX_CACHE.get(ssh)
        if got and time.time() - got[0] <= _BOX_TTL * 3:     # 오래 쉬다 처음 그릴 때 묵은 값을 지금 값처럼 보이지 않는다(리뷰 I4)
            out.append(got[1])
    return out
