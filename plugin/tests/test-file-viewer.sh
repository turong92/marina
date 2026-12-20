#!/usr/bin/env bash
# 모바일 뷰어로 HTML·마크다운 보기 — 형: "모바일로 파일 만든거 보기 힘들잖아 … html 이랑 마크다운 먼저".
# 예전엔 이미지 외엔 전부 text/plain 원문이라 HTML 은 소스, 마크다운은 기호째로 보였다.
# 잠그는 계약:
#   ① HTML 은 view=html 일 때만 text/html, 그리고 반드시 CSP sandbox(출처 없는 문서) — 아니면 저장형 XSS.
#      그 밖(뷰 없음·다른 확장자)은 여전히 text/plain.
#   ② 모바일 뷰어: .md 는 대화창 렌더러로, .html 은 sandbox iframe 으로 view=html 을 연다.
#   ③ PDF 는 application/pdf 로 주고 뷰어는 "열기"(브라우저 내장 뷰어) 카드. CSV·TSV 는 표로.
#      엑셀·zip 같은 이진 파일은 깨진 글자를 쏟지 않고 "받기" 카드.
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"   # 실 환경 격리
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
SCR="$HERE/../scripts"

PYTHONPATH="$SCR" python3 - <<'PY'
import tempfile
from pathlib import Path
import marina_sessions as ms
with tempfile.TemporaryDirectory() as d:
    root = Path(d).resolve()
    (root / "r.pdf").write_bytes(b"%PDF-1.4 x")
    (root / "a.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    ms._TEMP_ROOTS = ()   # 픽스처가 임시 폴더라 제외 규칙을 끈다
    _, ct = ms.agent_session_file_bytes(root, str(root / "r.pdf"))
    assert ct == "application/pdf", ct
    _, ct = ms.agent_session_file_bytes(root, str(root / "a.csv"))
    assert ct.startswith("text/plain"), "CSV 는 여전히 원문으로 준다(표는 뷰어가 그린다)"
print("ok ③ PDF 는 application/pdf")
PY

echo "PASS test-file-viewer"
