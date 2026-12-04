#!/usr/bin/env bash
# marina session read — 마리나 봇 토큰으로 아무 채널 글을 읽기만 한다(관제용, 형 2026-12-04).
# 채널 플러그인 허용 목록(방마다 자기 채널 하나)과 별개 — 글을 받지도 쓰지도 않는다.
# ① 채널 ID → 최근 N개, 오래된 것부터 '시각 이름: 내용' ② 메시지 링크 → 그 글까지(그 글 포함 이전 N개)
# ③ 첨부 이름이 보인다 ④ 잘못된 링크는 안내와 함께 실패 ⑤ POST·PATCH 를 하나도 안 보낸다
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/session_fixture.sh"
start_fake_discord
fail() { echo "FAIL: $*"; exit 1; }

python3 - "$FD/messages.json" <<'PY'
import json, sys
ch = "900"
rows = [{"id": str(100 + i), "channel_id": ch, "timestamp": f"2026-12-04T05:5{i}:00.000000+00:00",
         "author": {"username": "kong", "global_name": "콩야베로스"}, "content": f"글{i}", "attachments": []}
        for i in range(6)]
rows[5]["attachments"] = [{"filename": "shot.png"}]
json.dump({ch: rows}, open(sys.argv[1], "w"), ensure_ascii=False)
PY
before_posts="$(cat "$FD/log.jsonl" 2>/dev/null | grep -c '"m": "\(POST\|PATCH\|PUT\|DELETE\)"'  || true)"

# ① 채널 ID, 최근 3개
out="$(msess read 900 -n 3 2>&1)" || fail "채널 읽기 실패: $out"
[ "$(echo "$out" | grep -c '콩야베로스: ')" = 3 ] || fail "3개가 아님: $out"
echo "$out" | head -1 | grep -q '글3' || fail "오래된 것부터가 아님: $out"
echo "$out" | grep -q '글5' || fail "최신 글 없음: $out"
echo "$out" | grep -q '14:55' || fail "시각(한국 시간) 없음: $out"
# ③ 첨부
echo "$out" | grep -q 'shot.png' || fail "첨부 이름 없음: $out"

# ② 메시지 링크 — 그 글까지
out="$(msess read "https://discord.com/channels/1/900/102" -n 2 2>&1)" || fail "링크 읽기 실패: $out"
echo "$out" | grep -q '글2' || fail "링크 글 없음: $out"
echo "$out" | grep -q '글1' || fail "링크 앞 글 없음: $out"
echo "$out" | grep -q '글3' && fail "링크 뒤 글이 섞임: $out"

# ④ 잘못된 대상
out="$(msess read "https://example.com/x" 2>&1)" && fail "잘못된 링크가 성공함: $out"
echo "$out" | grep -q '링크' || fail "잘못된 링크 안내: $out"

# ⑤ 읽기만
after_posts="$(cat "$FD/log.jsonl" 2>/dev/null | grep -c '"m": "\(POST\|PATCH\|PUT\|DELETE\)"'  || true)"
[ "$before_posts" = "$after_posts" ] || fail "읽기가 쓰기 요청을 보냄: $before_posts → $after_posts"
echo "PASS test-session-read"
