"""조각 장부·CLI — `marina slice add|set|list`. runtime 모듈이다 — Discord 모듈을 import 하지 않는다.
방은 환경의 DISCORD_STATE_DIR 로 찾는다(sessions.json 의 stateDir 와 같은 줄). 장부=<상태 폴더>/slices.json, 메모=slices/<키>.md,
add·set 은 MARINA_HOME/room-events.jsonl 에 type=slice 한 줄을 덧붙인다(Plane 비추기는 marina_plane_sync 가 읽는다 — 여기선 Plane 호출 0).
설계: docs/handoff/2026-12-21-slice-cards-no-lead-spec.md 6.1"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import sys
import time
from pathlib import Path

# 확장 지점 — 조각 상태 = Plane 칸 1:1. 다른 칸이 필요하면 여기만 고친다. (상태 → 화면에 찍는 이름)
SLICE_STATES = {"todo": "할 일", "working": "진행 중", "review": "리뷰", "done": "끝", "cancelled": "취소"}
OPEN_STATES = ("todo", "working", "review")
NOTE_EVENT_MAX = 3000


class NotRoom(Exception):
    pass


def _home() -> Path:
    return Path(os.environ.get("MARINA_HOME") or str(Path.home() / ".marina"))


def room_from_env(home=None) -> dict:
    """DISCORD_STATE_DIR 로 방 기록을 찾는다. 못 찾으면 NotRoom."""
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    try:
        recs = json.loads((Path(home or _home()) / "sessions.json").read_text(encoding="utf-8"))["sessions"]
    except (OSError, ValueError, KeyError, TypeError):
        recs = []
    rec = next((r for r in recs if isinstance(r, dict) and sdir and r.get("stateDir") == sdir), None)
    if rec is None:
        raise NotRoom("방이 아님 — 마리나 방 안(DISCORD_STATE_DIR)에서만 쓴다")
    return rec


@contextlib.contextmanager
def _locked(sd: Path):
    sd.mkdir(parents=True, exist_ok=True)
    with open(sd / "slices.lock", "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        yield


def _load(sd: Path) -> dict:
    try:
        data = json.loads((sd / "slices.json").read_text(encoding="utf-8"))
        if isinstance(data.get("slices"), dict):
            data.setdefault("next", 1)
            return data
    except (OSError, ValueError, AttributeError):
        pass
    return {"next": 1, "slices": {}}


def _save(sd: Path, data: dict) -> None:
    tmp = sd / ("slices.json.tmp%d" % os.getpid())
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, sd / "slices.json")


def _event(home: Path, rec: dict, key: str, s: dict, note: str) -> None:
    ev = {"ts": time.time(), "type": "slice", "from": "%s/%s" % (rec.get("project"), rec.get("task")),
          "key": key, "title": s["title"], "state": s["state"], "sid": s["sid"], "note": note[:NOTE_EVENT_MAX]}
    with open(Path(home) / "room-events.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")


def note_path(rec: dict, key: str) -> Path:
    return Path(rec["stateDir"]) / "slices" / (key + ".md")


def add(title: str, home=None) -> tuple:
    """조각 하나를 todo 로 적는다 → (키, 메모 경로)."""
    home = Path(home or _home())
    rec = room_from_env(home)
    sd = Path(rec["stateDir"])
    with _locked(sd):
        data = _load(sd)
        key = "S%d" % data["next"]
        now = time.time()
        data["next"] += 1
        data["slices"][key] = s = {"title": title, "state": "todo", "sid": str(rec.get("sessionId") or ""),
                                   "createdAt": now, "updatedAt": now, "note": ""}
        _save(sd, data)
        _event(home, rec, key, s, "")
    return key, note_path(rec, key)


def set_state(key: str, state: str, note_file=None, home=None) -> None:
    """상태를 바꾼다. note_file 이 있으면 slices/<키>.md 로 복사하고 이벤트 note 에 본문(3,000자까지)을 싣는다."""
    if state not in SLICE_STATES:
        raise ValueError("모르는 상태: %s (%s)" % (state, "|".join(SLICE_STATES)))
    home = Path(home or _home())
    rec = room_from_env(home)
    sd = Path(rec["stateDir"])
    text = ""
    if note_file:
        text = Path(note_file).read_text(encoding="utf-8")
    with _locked(sd):
        data = _load(sd)
        s = data["slices"].get(key)
        if s is None:
            raise ValueError("모르는 조각: %s" % key)
        if note_file:
            dst = note_path(rec, key)
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not (dst.exists() and os.path.samefile(str(note_file), str(dst))):    # add 가 찍어 준 경로를 그대로 줘도 된다
                shutil.copyfile(str(note_file), str(dst))
            s["note"] = str(dst)
        s["state"], s["updatedAt"] = state, time.time()
        _save(sd, data)
        _event(home, rec, key, s, text)


def list_open(only_open: bool = True, home=None) -> list:
    """(키, 조각 dict, 메모 경로) 목록 — 키 번호순. only_open 이면 done·cancelled 는 뺀다."""
    rec = room_from_env(home)
    items = _load(Path(rec["stateDir"]))["slices"].items()
    items = sorted(items, key=lambda kv: (int(kv[0][1:]) if kv[0][1:].isdigit() else 0, kv[0]))
    return [(k, s, note_path(rec, k)) for k, s in items if not only_open or s["state"] in OPEN_STATES]


def main(argv) -> int:
    usage = "사용: marina slice add \"<제목>\" | set <키> <%s> [--note <파일>] | list [--open]" % "|".join(SLICE_STATES)
    try:
        cmd, args = (argv[0] if argv else ""), list(argv[1:])
        if cmd == "add" and len(args) == 1:
            key, path = add(args[0])
            print("%s %s" % (key, path))
        elif cmd == "set" and len(args) in (2, 4) and (len(args) == 2 or args[2] == "--note"):
            set_state(args[0], args[1], args[3] if len(args) == 4 else None)
        elif cmd == "list" and args in ([], ["--open"]):
            for k, s, path in list_open("--open" in args):
                print("%s %s %s (메모: %s)" % (k, SLICE_STATES.get(s["state"], s["state"]), s["title"], path))
        else:
            print(usage, file=sys.stderr)
            return 2
    except NotRoom as e:
        print(str(e), file=sys.stderr)
        return 2
    except (ValueError, OSError) as e:
        print("slice: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
