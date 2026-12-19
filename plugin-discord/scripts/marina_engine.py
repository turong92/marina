"""엔진 어댑터 고르기 — 방이 어느 엔진(클로드·코덱스·제미나이)으로 도는지 정하고 그 엔진 모듈을 돌려준다.
엔진 하나 = 모듈 하나(설계: docs/handoff/2026-12-18-engine-split-spec.md 6절). 새 엔진 = 모듈 하나 + ENGINES 한 줄.
지금은 띄우기 묶음(REQUIRED)만 있다 — 상태·말 넣기·기록·하위 에이전트는 이어지는 단계에서 더한다. 파이썬 3.9 문법."""
from __future__ import annotations

import importlib
from typing import Any, Optional

ENGINES = {"claude": "marina_engine_claude", "codex": "marina_codex", "gemini": "marina_gemini"}

# 엔진 모듈이 반드시 가져야 하는 이름 — 계약 시험(plugin/tests/test-engine-contract.sh)이 세 모듈을 이걸로 검사한다
REQUIRED = ("NAME", "PROGRAM", "PROC_NAMES", "argv", "launch", "env", "install", "boot_check")


def engine_name(rec: Optional[dict[str, Any]]) -> str:
    """방 기록의 `engine`, 없거나 모르는 값이면 `kind`(codex·gemini), 그 밖은 "claude"."""
    rec = rec or {}
    for key in ("engine", "kind"):
        if rec.get(key) in ENGINES:
            return str(rec[key])
    return "claude"


def engine_of(rec: Optional[dict[str, Any]]) -> Any:
    """방의 엔진 모듈 — None 을 돌려주지 않는다(클로드도 모듈이다)."""
    return importlib.import_module(ENGINES[engine_name(rec)])
