#!/usr/bin/env bash
# 보낸 즉시 **접수됐다**고 말하고, 답이 나올 자리에서 **생각 중**이 돈다.
#
# 형: "내 모든 답변에 대해서 바로바로 접수된거로 표현하고, 채팅창 위에 작업중 뭔가 와닿지
# 않으니까 채팅창 너 대답 부분에 작업중 돌리는 것 처럼 생각 중 같은거 넣자".
#
# 왜 안 와닿았나: ① claude 전달 방식은 언제나 "queue" 라, 놀고 있던 세션에 보내도 화면은
# "작업 끝나면 전달돼요 · 대기열" 이라 했다 ② 작업중 표시가 헤더에만 있어 대화와 떨어져 있었다.
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"   # 실 ~/.marina 격리
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
SCR="$HERE/../scripts"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# ① 서버: 한가한 세션에 넣고 도착까지 확인했으면 delivery 는 accepted(대기열이 아니다).
PYTHONPATH="$SCR" python3 - "$TMP" "$HERE" <<'PY'
import json
import sys
from pathlib import Path

import marina_mobile as mm

tmp, root = Path(sys.argv[1]), Path(sys.argv[2]).resolve()
mm.safe_root = lambda value: Path(str(value)).resolve()
mm.OUTBOX_DIR = tmp / "outbox"
mm._agent_input_pause = lambda: None
mm._live_agent_tid = lambda r, s, i: "tid-1"
mm._recover_pending_settings = lambda r, s, i, t: "none"

transcript = tmp / "session.jsonl"
transcript.write_text("{}\n", encoding="utf-8")
mm.agent_transcript_path = lambda r, s, i: transcript

def echoing(tid, text):
    if text in ("\r", "\t"):
        return
    with transcript.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "user", "message": {"content": text}}, ensure_ascii=False) + "\n")
mm.term_input = echoing

body = lambda sid: {"root": str(root), "text": "이거 확인해줘",
                    "target": {"type": "agent", "source": "claude", "sid": sid}}

mm._native_agent_active = lambda r, s, i: False        # 한가하다
out = mm.mobile_send(body("sid-idle"))
assert out["delivery"] == "accepted", out

mm._native_agent_active = lambda r, s, i: True         # 작업 중이다 → 줄을 선다
out = mm.mobile_send(body("sid-busy"))
assert out["delivery"] == "queue", out

print("ok 서버: 한가하면 접수됨, 작업 중이면 대기열")
PY
echo "PASS test-mobile-thinking"
