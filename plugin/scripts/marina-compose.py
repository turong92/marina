#!/usr/bin/env python3
"""marina-compose.py — compose-kind 실행 헬퍼 (런타임 경로는 stdlib only).

YAML 도 stdlib only(README "의존성 0"): 읽기는 `docker compose config --format json`(load_compose — 앵커·머지키·
!override 도 compose 가 푼다), 쓰기는 dump_yaml(블록 매핑/시퀀스 + JSON 인용 스칼라 = 유효 YAML). PyYAML 은 안 쓴다.
런타임 읽기(xmarina_for_stored)는 docker 없거나 파싱 실패해도 {} 로 best-effort — 실행 흐름을 절대 깨지 않는다.
쓰기 경로(import/wizard)에서만 파싱 실패가 명시 에러로 드러난다. 붙여넣기 blob 검증도 docker CLI 를 쓴다(데몬 불필요).

워크트리별 격리 docker compose. 포트는 marina 가 정하지도 기록하지도 않는다:
정적 overlay 로 published 를 ephemeral(127.0.0.1::<target>)로 덮어 → Docker 가 빈 호스트포트 자동할당,
marina 는 `docker compose ps` 로 실제 포트를 *그때그때* 읽는다(기록 파일 없음 = stale·secret 잔류 없음).
inter-service 는 컨테이너 DNS(주입 0), marina 는 compose 불투명 실행.
"""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time

from pathlib import Path

try:   # profile 후보 변수 판정(런타임 env 미러링용). importlib 로드(테스트)에서도 sibling 해석되게.
    from marina_dockerfile import is_profile_var
    from marina_build_inputs import (
        attach_image_identities,
        build_decision,
        build_input_snapshot,
        load_build_input_key,
        merge_build_baseline,
        read_build_baseline,
        read_build_input_snapshot,
        remove_build_baseline_services,
        write_build_input_snapshot,
    )
    from marina_logtext import redact_text
    import marina_prebuild
    import marina_remote_owner
    from marina_runtime_target import LocalTarget, Mount, load_target as load_runtime_target
    import marina_runtime_target as _rt
    import marina_remote_owner
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from marina_dockerfile import is_profile_var
    from marina_build_inputs import (
        attach_image_identities,
        build_decision,
        build_input_snapshot,
        load_build_input_key,
        merge_build_baseline,
        read_build_baseline,
        read_build_input_snapshot,
        remove_build_baseline_services,
        write_build_input_snapshot,
    )
    from marina_logtext import redact_text
    import marina_prebuild
    from marina_runtime_target import LocalTarget, Mount, load_target as load_runtime_target
    import marina_runtime_target as _rt
    import marina_remote_owner


def compose_project_name(project_id: str, session: str) -> str:
    """docker compose -p 값. 소문자 + [a-z0-9_-] 만, 양끝 -/_ 정리. 빈 값이면 'marina'."""
    name = re.sub(r"[^a-z0-9_-]+", "-", f"{project_id}-{session}".lower()).strip("-_")
    return name or "marina"


# ── compose YAML 읽기/쓰기 — 표준 라이브러리만 ────────────────────────────────
# 프로젝트 marina 설정(prebuild·links·forward·gateway)은 compose YAML 의 top-level `x-marina` 키에 담는다.
# docker 는 `x-*` 를 무시 → 유효 compose, marina 만 읽는다. 공유 단위 = compose+x-marina 한 블록(팀원 복붙).
# 읽기는 docker compose config 에 맡긴다(README 요구사항 Docker 안에서 해결, PyYAML 없음). 데몬은 안 떠 있어도 된다.

_COMPOSE_CONFIG_FLAGS = ["config", "--format", "json", "--no-interpolate", "--no-normalize", "--no-path-resolution"]
_INCLUDE_LINE_RE = re.compile(r"^include\s*:")
_XM_NUM_KEY_RE = re.compile(r"^(\s+(?:- )?)(\d+)(\s*):(?=\s|$)")             # `  6379:` · `  - 6379:`
_BLOCK_SCALAR_RE = re.compile(r":\s*[|>][-+0-9]*\s*(#.*)?$")                   # `note: |` `cmd: >-` — 본문은 건드리면 안 된다
_COMPOSE_FILE_CACHE: dict = {}          # path → (mtime_ns, size, dict)   폴링 경로(세션 상태·캐시)가 매번 docker 를 부르지 않게
_XM_FILE_CACHE: dict = {}               # path → (mtime_ns, size, x-marina dict)


def _yaml_docker() -> str:
    """YAML 읽기에 쓸 docker 바이너리. MARINA_YAML_DOCKER 가 있으면 그것 — 테스트가 가짜 docker 를 PATH 에 올린 채로도
    YAML 은 진짜 docker 로 읽게(harness 가 지정). 운영에선 비어 있어 PATH 의 docker."""
    return os.environ.get("MARINA_YAML_DOCKER") or "docker"


def _is_top_level_key_line(line: str) -> bool:
    line = line.lstrip("\ufeff")                        # BOM 은 키의 일부가 아니다(코드리뷰)
    return bool(line.strip()) and not line[:1].isspace() and not line.lstrip().startswith("#") and not line.startswith("---")


def _top_level_sections(text: str) -> list:
    """[(key_or_None, start, end)] — 줄 단위 top-level 구간. key=None 은 첫 키 앞 머리말(주석·---)."""
    lines = text.splitlines(keepends=True)
    out, cur_key, cur_start = [], None, 0
    for i, line in enumerate(lines):
        if _is_top_level_key_line(line):
            if i > cur_start or cur_key is not None or i == 0:
                out.append((cur_key, cur_start, i))
            cur_key, cur_start = line.lstrip("\ufeff").split(":", 1)[0].strip().strip('"\''), i
    out.append((cur_key, cur_start, len(lines)))
    return [(k, a, b) for k, a, b in out if b > a]


def _prepare_for_compose(text: str) -> str:
    """compose config 에 넣기 전 손질: ① top-level include 제거(PyYAML 시절처럼 '이 파일만' 읽는다 — 미attach 외부 레포
    include 가 파싱을 막지 않게) ② x-marina 블록의 맨 숫자 키(6379:)에 따옴표(compose 는 x-* 의 비-string 키를 거부하지만
    PyYAML 시절엔 받아서 저장 때 문자열로 고쳤다 — 붙여넣기 호환 유지)."""
    lines = text.splitlines(keepends=True)
    out = []
    for key, a, b in _top_level_sections(text):
        if key == "include":
            continue
        chunk = lines[a:b]
        if key == "x-marina":
            fixed, body_indent = [chunk[0]], None            # body_indent: 블록 스칼라 본문이 시작된 키의 들여쓰기
            for l in chunk[1:]:
                cur = len(l) - len(l.lstrip(" "))
                if body_indent is not None and (not l.strip() or cur > body_indent):
                    fixed.append(l); continue                # 블록 스칼라 본문 — 그대로
                body_indent = None
                fixed.append(_XM_NUM_KEY_RE.sub(r'\1"\2"\3:', l))
                if _BLOCK_SCALAR_RE.search(l.split("#", 1)[0] if not l.lstrip().startswith("#") else ""):
                    body_indent = cur
            chunk = fixed
        out.extend(chunk)
    return "".join(out)


def load_compose(text: str, project_dir=None) -> dict:   # 3.9 호환: PEP 604(X | None) 금지 — 데몬은 CLT python3.9 로 돈다
    """compose YAML 텍스트 → dict (`docker compose config --format json`). 빈 텍스트 → {}.
    보간 안 함(${VAR} 원문 유지), 정규화 안 함, 경로 해석 안 함. 단 ports/volumes/depends_on 같은 축약형은
    compose 가 항상 긴 형식으로 편다(판정용으론 그게 더 편하다). compose 가 붙이는 `name` 은 원문에 없으면 뗀다.
    실패는 RuntimeError(compose 의 마지막 stderr 줄) — docker CLI 없음도 여기."""
    if not (text or "").strip():
        return {}
    argv = [_yaml_docker(), "compose", "-f", "-"]
    if project_dir:
        argv += ["--project-directory", str(project_dir)]
    argv += _COMPOSE_CONFIG_FLAGS
    try:
        r = subprocess.run(argv, input=_prepare_for_compose(text), capture_output=True, text=True, timeout=60,
                           cwd=str(project_dir) if project_dir and os.path.isdir(str(project_dir)) else None)
    except FileNotFoundError:
        raise RuntimeError("compose YAML 을 읽으려면 docker CLI 가 필요하다(README 요구사항: Docker)")
    except subprocess.TimeoutExpired:
        raise RuntimeError("docker compose config 응답 없음(60s)")
    if r.returncode != 0:
        errs = [l for l in (r.stderr or r.stdout or "").splitlines() if l.strip() and "level=warning" not in l]
        raise RuntimeError(f"compose 파싱 실패: {errs[-1].strip() if errs else 'docker compose config 실패'}")
    try:
        data = json.loads(r.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"compose config 출력 해석 실패: {exc}")
    if not isinstance(data, dict):
        return {}
    if "name" in data and not re.search(r"""^(?:"name"|'name'|name)\s*:""", text, re.M):
        data.pop("name", None)
    return data


def load_compose_file(path) -> dict:
    """파일 경로 → load_compose. (mtime, size) 캐시 — 폴링 경로에서 재호출 비용 0. 반환은 사본(호출자가 고쳐도 캐시 무변)."""
    p = str(path)
    st = os.stat(p)
    key = (st.st_mtime_ns, st.st_size, st.st_ctime_ns)
    hit = _COMPOSE_FILE_CACHE.get(p)
    if hit and hit[0] == key:
        return json.loads(hit[1])
    with open(p, encoding="utf-8") as f:
        text = f.read()
    data = load_compose(text, project_dir=os.path.dirname(p) or None)
    _COMPOSE_FILE_CACHE[p] = (key, json.dumps(data))
    return json.loads(_COMPOSE_FILE_CACHE[p][1])


_PLAIN_SCALAR_RE = re.compile(r"^[A-Za-z_.][A-Za-z0-9_./-]*(?::[A-Za-z0-9_./-]+)*$")   # 내부 콜론(gateway:be·URL)은 plain 으로 유효
_YAML_SPECIAL_RE = re.compile(r"^(\.[0-9]|\.(inf|Inf|INF|nan|NaN|NAN)$)")            # YAML 1.1 float 리터럴 — plain 이면 숫자로 변질(코드리뷰)
_YAML_RESERVED = {"", "~", "true", "false", "null", "yes", "no", "on", "off", "y", "n"}


def _yaml_scalar(v) -> str:
    """스칼라 하나. 애매하면 JSON 인용(YAML 은 JSON 상위집합) — 'yes'·'123'·'a: b'·'#'·유니코드 전부 안전."""
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v) if v == v and v not in (float("inf"), float("-inf")) else json.dumps(str(v))
    sv = str(v)
    if _PLAIN_SCALAR_RE.match(sv) and sv.lower() not in _YAML_RESERVED and not _YAML_SPECIAL_RE.match(sv):
        return sv
    return json.dumps(sv, ensure_ascii=False)


def _yaml_mapping(d: dict, ind: int, out: list) -> None:
    pad = " " * ind
    for k, v in d.items():
        key = _yaml_scalar(str(k))
        if isinstance(v, dict):
            if v:
                out.append(f"{pad}{key}:"); _yaml_mapping(v, ind + 2, out)
            else:
                out.append(f"{pad}{key}: {{}}")
        elif isinstance(v, (list, tuple)):
            if v:
                out.append(f"{pad}{key}:"); _yaml_sequence(list(v), ind, out)   # 대시 줄은 key 와 같은 들여쓰기(PyYAML 관례 — 기존 파일·폼 파서와 동일)
            else:
                out.append(f"{pad}{key}: []")
        else:
            out.append(f"{pad}{key}: {_yaml_scalar(v)}")


def _yaml_sequence(items: list, ind: int, out: list) -> None:
    pad = " " * ind
    for item in items:
        if isinstance(item, dict) and item:
            sub: list = []; _yaml_mapping(item, ind + 2, sub)
            out.append(f"{pad}- {sub[0][ind + 2:]}"); out.extend(sub[1:])
        elif isinstance(item, (list, tuple)) and item:
            sub = []; _yaml_sequence(list(item), ind + 2, sub)
            out.append(f"{pad}- {sub[0][ind + 2:]}"); out.extend(sub[1:])
        elif isinstance(item, dict):
            out.append(f"{pad}- {{}}")
        elif isinstance(item, (list, tuple)):
            out.append(f"{pad}- []")
        else:
            out.append(f"{pad}- {_yaml_scalar(item)}")


def dump_yaml(doc) -> str:
    """dict/list/스칼라 → 블록 스타일 YAML(키 순서 보존, 주석 없음). PyYAML safe_dump(sort_keys=False, default_flow_style=False) 와
    같은 모양(리스트 대시 줄 = 부모 key 들여쓰기) — 기존 보관 compose 와 diff 가 안 나고, 대시보드 폼 파서가 그 모양을 기대한다.
    왕복 불변: load_compose(dump_yaml(d)) 의 x-marina == d['x-marina'](키가 문자열일 때)."""
    out: list = []
    if isinstance(doc, dict):
        if not doc:
            return "{}\n"
        _yaml_mapping(doc, 0, out)
    elif isinstance(doc, (list, tuple)):
        if not doc:
            return "[]\n"
        _yaml_sequence(list(doc), 0, out)
    else:
        return _yaml_scalar(doc) + "\n"
    return "\n".join(out) + "\n"


def split_xmarina_block(text: str):
    """(head, block, tail) — top-level `x-marina:` 구간을 줄 단위로 떼어낸다. 없으면 block=''. 나머지 텍스트(주석·앵커
    포함)는 글자 그대로 보존 — ruamel 없이 사용자 주석을 살리는 방법."""
    lines = text.splitlines(keepends=True)
    for key, a, b in _top_level_sections(text):
        if key == "x-marina":
            return "".join(lines[:a]), "".join(lines[a:b]), "".join(lines[b:])
    return text, "", ""


_KEY_LINE_RE = re.compile(r"""^(?:"([^"]*)"|'([^']*)'|([^\s:#][^:]*?))\s*:""")


def _reorder_like(obj, lines: list, start: int, end: int, indent: int):
    """obj(dict) 의 키 순서를 lines[start:end](같은 블록의 옛 텍스트, 자식 들여쓰기 indent) 에 나온 순서대로 — 재귀.
    옛 텍스트에 없는 키는 뒤에 원래 순서대로. compose config 가 정렬해 돌려준 dict 를 사용자가 쓴 순서로 되돌린다."""
    if not isinstance(obj, dict) or not obj:
        return obj
    def ind(l: str) -> int:
        return len(l) - len(l.lstrip(" "))
    def code(l: str) -> bool:
        return bool(l.strip()) and not l.lstrip().startswith("#")
    order, spans, i = [], {}, start
    while i < end:
        l = lines[i]
        if code(l) and ind(l) == indent and not l.lstrip().startswith("- "):
            m = _KEY_LINE_RE.match(l.lstrip())
            if m:
                k = m.group(1) if m.group(1) is not None else (m.group(2) if m.group(2) is not None else m.group(3))
                j = i + 1
                while j < end and (not code(lines[j]) or ind(lines[j]) > indent or (ind(lines[j]) == indent and lines[j].lstrip().startswith("- "))):
                    j += 1
                order.append(k); spans[k] = (i + 1, j); i = j; continue
        i += 1
    out = {}
    for k in order:
        if k in obj and k not in out:
            a, b = spans[k]
            child = next((ind(lines[x]) for x in range(a, b) if code(lines[x]) and not lines[x].lstrip().startswith("- ")), indent + 2)
            out[k] = _reorder_like(obj[k], lines, a, b, child)
    for k, v in obj.items():
        if k not in out:
            out[k] = v
    return out


def replace_xmarina_block(text: str, xmarina: dict) -> str:
    """텍스트의 x-marina 블록만 새 dict 로 바꿔 끼운다(위치 보존, 없으면 끝에 추가, 빈 dict 면 제거). 키는 전부 문자열."""
    head, block, tail = split_xmarina_block(text or "")
    xm = _stringify_keys(xmarina) if xmarina else {}
    if block and xm:
        bl = block.splitlines()
        child = next((len(l) - len(l.lstrip(" ")) for l in bl[1:] if l.strip() and not l.lstrip().startswith("#")), 2)
        xm = _reorder_like(xm, bl, 1, len(bl), child)         # 사용자가 쓴 키 순서 유지(첫 편집 때 블록이 통째로 뒤집히지 않게)
    new_block = dump_yaml({"x-marina": xm}) if xm else ""
    if "\r\n" in (text or ""):
        new_block = new_block.replace("\n", "\r\n")
    if not block and (text or "").lstrip().startswith("{"):    # JSON/flow 문서 — 블록을 이어 붙일 수 없으니 전체를 다시 쓴다
        data = load_compose(text)
        data.pop("x-marina", None)
        if xmarina:
            data["x-marina"] = _stringify_keys(xmarina)
        return dump_yaml(data)
    if not block and not new_block:
        return text or ""                          # 건드릴 게 없으면 원문 그대로(끝 개행까지)
    if head and not head.endswith("\n"):
        head += "\r\n" if "\r\n" in head else "\n"
    return head + new_block + tail


def inject_build_args_text(text: str, build_args: dict) -> str:
    """services.<svc>.build.args 에 {K:V} 를 텍스트로 끼운다(원문·주석 보존). 위저드 스텝1 build-args·레거시 build-args.json 통합용.
    다루는 모양: `build: <ctx>`(문자열 → 블록으로 승격) · `build:` 블록(args 있으면 병합, 없으면 추가) · build 없음(args 만 추가).
    flow 스타일(`build: {…}`·`args: {…}`)은 텍스트로 안전하게 못 고치므로 ValueError — 사용자에게 블록 형식을 요청한다."""
    if not build_args:
        return text
    lines = (text or "").splitlines(keepends=True)
    secs = {k: (a, b) for k, a, b in _top_level_sections(text or "")}
    if "services" not in secs:
        raise ValueError("services 섹션이 없어 build args 를 넣을 수 없다")
    sa, sb = secs["services"]

    def indent(l: str) -> int:
        return len(l) - len(l.lstrip(" "))

    def is_code(l: str) -> bool:
        return bool(l.strip()) and not l.lstrip().startswith("#")

    def block_end(start: int, limit: int, base: int) -> int:
        """start 줄(들여쓰기 base) 의 자식 블록 끝 — base 이하 들여쓰기의 첫 코드 줄."""
        for i in range(start + 1, limit):
            if is_code(lines[i]) and indent(lines[i]) <= base:
                return i
        return limit

    def child_indent(start: int, limit: int, base: int) -> int:
        for i in range(start + 1, limit):
            if is_code(lines[i]) and indent(lines[i]) > base:
                return indent(lines[i])
        return base + 2

    svc_indent = child_indent(sa, sb, 0)
    for svc, args in build_args.items():
        if not isinstance(args, dict) or not args:
            continue
        kv = {str(k): str(v) for k, v in args.items()}
        q = re.escape(str(svc))
        si = next((i for i in range(sa + 1, sb) if is_code(lines[i]) and indent(lines[i]) == svc_indent
                   and re.match(rf"""^\s*(?:"{q}"|'{q}'|{q})\s*:\s*(#.*)?$""", lines[i])), None)   # 따옴표 키도 같은 서비스(코드리뷰)
        if si is None:
            continue                                   # 없는 서비스는 기존 동작대로 무시
        se = block_end(si, sb, svc_indent)
        ci = child_indent(si, se, svc_indent)
        bi = next((i for i in range(si + 1, se) if is_code(lines[i]) and indent(lines[i]) == ci
                   and re.match(r"^\s*build\s*:", lines[i])), None)
        nl = "\r\n" if "\r\n" in (text or "") else "\n"
        if bi is None:                                 # build 없음 → build: / args:  (기존 dict 경로와 동일: context 없이 args 만)
            ins = [f"{' ' * ci}build:{nl}", f"{' ' * (ci + 2)}args:{nl}"] + [f"{' ' * (ci + 4)}{_yaml_scalar(k)}: {_yaml_scalar(v)}{nl}" for k, v in kv.items()]
            lines[si + 1:si + 1] = ins; sb += len(ins); continue
        rest = lines[bi].split(":", 1)[1].split("#", 1)[0].strip()
        if rest.startswith("{"):
            raise ValueError(f"services.{svc}.build 가 flow 스타일({{…}})이라 build args 를 텍스트로 못 넣는다 — 블록 형식으로 써주세요")
        be = block_end(bi, se, ci)
        if rest:                                       # build: <ctx> → 블록 승격
            ctx = rest
            ins = [f"{' ' * ci}build:{nl}", f"{' ' * (ci + 2)}context: {ctx}{nl}", f"{' ' * (ci + 2)}args:{nl}"] + \
                  [f"{' ' * (ci + 4)}{_yaml_scalar(k)}: {_yaml_scalar(v)}{nl}" for k, v in kv.items()]
            lines[bi:bi + 1] = ins; sb += len(ins) - 1; continue
        bci = child_indent(bi, be, ci)
        ai = next((i for i in range(bi + 1, be) if is_code(lines[i]) and indent(lines[i]) == bci
                   and re.match(r"^\s*args\s*:", lines[i])), None)
        if ai is None:                                 # args 없음 → build: 바로 아래 추가
            ins = [f"{' ' * bci}args:{nl}"] + [f"{' ' * (bci + 2)}{_yaml_scalar(k)}: {_yaml_scalar(v)}{nl}" for k, v in kv.items()]
            lines[bi + 1:bi + 1] = ins; sb += len(ins); continue
        arest = lines[ai].split(":", 1)[1].split("#", 1)[0].strip()
        if arest:
            raise ValueError(f"services.{svc}.build.args 가 flow/리스트 스타일이라 텍스트로 못 합친다 — 블록 매핑으로 써주세요")
        ae = block_end(ai, be, bci)
        aci = child_indent(ai, ae, bci)
        existing = {}
        for i in range(ai + 1, ae):
            if is_code(lines[i]) and indent(lines[i]) == aci:
                m = re.match(r"^\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s:#][^:#]*?))\s*:", lines[i])
                if m:
                    existing[m.group(1) or m.group(2) or m.group(3)] = i
        for k, v in kv.items():
            if k in existing:
                lines[existing[k]] = f"{' ' * aci}{_yaml_scalar(k)}: {_yaml_scalar(v)}{nl}"
        add = [f"{' ' * aci}{_yaml_scalar(k)}: {_yaml_scalar(v)}{nl}" for k, v in kv.items() if k not in existing]
        if add:
            lines[ae:ae] = add; sb += len(add)
    return "".join(lines)


def parse_xmarina(compose_text: str) -> dict:
    """compose YAML 텍스트의 top-level `x-marina` 블록 → dict. 없으면 {} (docker 호출도 없음 — 빠른 경로).
    블록만 떼어 읽는다(services 쪽 오류·미attach include 와 무관, 50ms 한 번). 블록이 앵커 등으로 홀로 못 읽히면 전체로 재시도."""
    text = compose_text or ""
    if "x-marina" not in text:
        return {}
    head, block, tail = split_xmarina_block(text)
    if block:
        try:
            data = load_compose(block)
        except RuntimeError:
            data = load_compose(text)
    else:                                          # JSON/flow 형 문서(compose config 출력을 그대로 보관한 경우) — 전체로 읽는다
        data = load_compose(text)
    xm = data.get("x-marina") if isinstance(data, dict) else None
    return xm if isinstance(xm, dict) else {}


def parse_expose_token(val: str):
    """expose 값 파싱. 'gateway:svc'→('gateway',svc), 'origin:svc'→('origin',svc). 그 외/토큰아님→None.
    주: `$` 접두 토큰(${...})은 `docker compose config` 가 보간을 시도해 거부한다(x-marina 값도 보간 대상) → `$` 없는 순수 토큰."""
    m = re.fullmatch(r"(gateway|origin):(.+)", (val or "").strip())
    return (m.group(1), m.group(2).strip()) if m else None


def resolve_expose_env(expose: dict, wt: str, proj: str, gwport: int, services: list, gw_mod, primary: str = "") -> dict:
    """expose 선언 → {consumer:{ENV:value}}. gateway 모드=be 게이트웨이 URL, origin 모드=''(상대).
    services 는 대표 판정용([{service,port,running}]). gw_mod=marina-gateway 모듈(service_domain/_is_primary 재사용).
    primary(명시 x-marina.gateway.primary)가 있으면 그걸 우선, 없으면 gw 자동판정."""
    out = {}
    for consumer, envmap in (expose or {}).items():
        for var, val in (envmap or {}).items():
            tok = parse_expose_token(str(val))
            if not tok:
                continue
            mode, target = tok
            if mode == "origin":
                out.setdefault(consumer, {})[var] = ""
            else:
                is_prim = (target == primary) if primary else gw_mod._is_primary(services, target)
                out.setdefault(consumer, {})[var] = gw_mod.service_domain(wt, proj, target, is_prim, gwport)
    return out


def _gw_module():
    """marina-gateway.py 를 모듈로 로드(service_domain/_is_primary 재사용). 파일명 하이픈이라 import 불가 → importlib."""
    import importlib.util
    p = os.path.join(os.path.dirname(__file__), "marina-gateway.py")
    s = importlib.util.spec_from_file_location("marina_gateway", p)
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m


def _gateway_port_for_up() -> int:
    """게이트웨이 포트(expose URL 주입용): MARINA_GATEWAY_PORT env → $MARINA_HOME/gateway/port → 빈 포트 선점.
    up 이 gateway-ensure 보다 먼저 돌므로, 파일이 없으면 여기서 빈 포트를 골라 **선기록**한다 —
    직후 ensure_gateway 가 같은 파일을 재사용해 주입 URL 과 실제 기동 포트가 일치(코덱스 P2).
    미기동 + 파일 포트가 이미 점유(타 프로세스)면 그 값도 못 쓰므로 새로 골라 갱신."""
    v = os.environ.get("MARINA_GATEWAY_PORT")
    if v and v.isdigit():
        return int(v)
    home = os.environ.get("MARINA_HOME") or os.path.expanduser("~/.marina")
    gw_dir = os.path.join(home, "gateway")
    pf = os.path.join(gw_dir, "port")
    import socket

    def _free(p):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", p))
                return True
            except OSError:
                return False

    gw_alive = False                                       # 게이트웨이(caddy)가 살아있으면 파일 포트가 곧 실포트(점유돼 보여도 신뢰)
    try:
        pid = int(open(os.path.join(gw_dir, "caddy.pid"), encoding="utf-8").read().strip())
        os.kill(pid, 0)
        gw_alive = True
    except Exception:
        pass
    try:
        with open(pf, encoding="utf-8") as f:
            p = int(f.read().strip())
        # 미기동이면 기본 포트(3902)가 비었을 때 기본으로 복귀(marina_lifecycle.ensure_gateway 와 같은 규칙) — 아래 선기록으로 이어진다
        if 0 < p < 65536 and (gw_alive or (_free(p) and (p == 3902 or not _free(3902)))):
            return p
    except Exception:
        pass
    port = next((p for p in range(3902, 3952) if _free(p)), 3902)
    try:
        os.makedirs(gw_dir, exist_ok=True)
        with open(pf, "w", encoding="utf-8") as f:
            f.write(str(port))
    except OSError:
        pass
    return port


def _stringify_keys(obj):
    """x-marina 안 모든 dict 키를 문자열로 — docker compose config 는 x-* 확장의 맵 키가
    string 이 아니면 거부한다('non-string key in x-marina.forward: 6379'). forward 의 포트 키(6379)
    같은 int 키를 string 으로 강제해 stored compose 가 docker-valid 하게 유지."""
    if isinstance(obj, dict):
        return {str(k): _stringify_keys(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_stringify_keys(v) for v in obj]
    return obj


def serialize_xmarina(services: dict, xmarina: dict) -> str:
    """(services, x-marina) → compose YAML 문자열. x-marina 비면 키 생략. x-marina 키는 전부
    문자열로(_stringify_keys) — docker compose config 가 확장 맵의 비-string 키를 거부하기 때문.
    왕복 불변: parse_xmarina(serialize_xmarina(s, x)) == _stringify_keys(x)."""
    doc = {"services": services or {}}
    if xmarina:
        doc["x-marina"] = _stringify_keys(xmarina)
    return dump_yaml(doc)


def _edit_xmarina_block(stored: str, mutate) -> bool:
    """보관 compose 의 x-marina 블록만 파싱 → mutate(xm) 제자리 수정 → 재직렬화. 위쪽 services/volumes
    텍스트(=사용자 주석·앵커)는 원본 보존(ruamel 없이 주석 살림). 대시보드의 x-marina 편집(links·gateway) 공용."""
    with open(stored, encoding="utf-8") as f:
        text = f.read()
    xm = parse_xmarina(text)
    mutate(xm)
    with open(stored, "w", encoding="utf-8") as f:
        f.write(replace_xmarina_block(text, xm))
    return True

def set_xmarina_link(stored: str, subrepo: str, glob: str, mode: str = "symlink", remove: bool = False) -> bool:
    """x-marina.links 편집(SoT). 리스트에 글롭 있으면 적용·없으면 안 함(켜짐/꺼짐 별도 상태 없음).
      remove=True → 글롭 빼기(✕; symlink/copy 양쪽서 제거)  ·  그 외 → 글롭 추가(mode 리스트에)"""
    glob = (glob or "").strip()
    if not glob:
        return False
    key = "copy" if mode == "copy" else "symlink"
    sub = subrepo or "."
    def _m(xm):
        links = xm.setdefault("links", {})
        is_global = isinstance(links, dict) and ("symlink" in links or "copy" in links)
        node = links if is_global else links.setdefault(sub, {})
        if remove:
            for kk in ("symlink", "copy"):
                if isinstance(node.get(kk), list):
                    node[kk] = [g for g in node[kk] if g != glob]
                    if not node[kk]:
                        node.pop(kk, None)
            if not is_global and not node:
                links.pop(sub, None)
            if not links:
                xm.pop("links", None)
        else:
            lst = node.setdefault(key, [])
            if glob not in lst:
                lst.append(glob)
    return _edit_xmarina_block(stored, _m)


def set_xmarina_forward(stored: str, port: str, target: str = "host", remove: bool = False) -> bool:
    """x-marina.forward 편집(SoT) — 대시보드 연결 탭에서 호스트 인프라(localhost:<port> → host) 추가/삭제.
      remove=True → 그 포트 항목 제거  ·  그 외 → forward[port]=target(기본 'host'). 서비스↔서비스 포트는 자동(여기 안 건드림).
    forward 변경은 컨테이너 기동 때 세팅되므로 재시작해야 적용된다(호출측이 안내)."""
    port = str(port or "").strip()
    if not port.isdigit():
        return False
    tgt = (target or "host").strip() or "host"

    def _m(xm):
        fwd = xm.get("forward")
        if not isinstance(fwd, dict):
            fwd = xm["forward"] = {}
        if remove:
            fwd.pop(port, None)
            fwd.pop(int(port), None)   # 파서가 정수 키로 뒀을 수도
            if not fwd:
                xm.pop("forward", None)
        else:
            for k in list(fwd.keys()):   # 같은 포트 중복 키(str/int) 정리
                if str(k) == port:
                    fwd.pop(k, None)
            fwd[port] = tgt
    return _edit_xmarina_block(stored, _m)


_FWD_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")      # 서비스명·호스트명 — 사이드카 sh 스크립트에 들어가니 문자 제한(fullmatch: 개행 우회 차단)


def _port_key(p):
    """포트 키 정규화 — ASCII 숫자 1~65535 만, '09092'→'9092'. 아니면 None."""
    s = str(p)
    if not (s.isascii() and s.isdigit()) or not 0 < int(s) < 65536:
        return None
    return str(int(s))


def forward_target_error(target, services=None):
    """엮기 타겟 검증 — None 이면 OK, 아니면 이유. host · 서비스명 · 외부 주소(host:port).
    공백·개행이 섞이면 거부한다(값 그대로 사이드카 sh 에 들어가므로 정규화하지 않는다).
    services 가 주어지면 서비스명은 그 안에 있어야 한다(None 이면 문법만 본다 — 파일을 읽을 때)."""
    t = target if isinstance(target, str) else ""
    if t == "host":
        return None
    if ":" in t:
        h, _, p = t.rpartition(":")
        if not _FWD_NAME.fullmatch(h) or _port_key(p) is None or p != _port_key(p):
            return f"외부 주소는 호스트:포트 형식이어야 합니다: {t!r}"
        if h == "host":
            return "host:포트 는 모호합니다 — 맥의 같은 포트면 host, 다른 기계면 그 IP:포트"
        return None
    if not _FWD_NAME.fullmatch(t):
        return f"타겟은 host · 서비스명 · 호스트:포트 중 하나: {t!r}"
    if services is not None and t not in services:
        return f"이 프로젝트에 없는 서비스: {t!r} (있는 것: {', '.join(sorted(services))})"
    return None


def session_forward(session_dir) -> dict:
    """워크트리별 엮기 덮어쓰기 <세션폴더>/forward.json → {port: target}. 없거나 깨졌으면 {} — 프로젝트 기본으로 뜬다."""
    try:
        d = json.loads((Path(session_dir) / "forward.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict):
        return {}
    return {_port_key(p): t for p, t in d.items()
            if _port_key(p) and isinstance(t, str) and forward_target_error(t) is None}


def set_session_forward(session_dir, port, target) -> None:
    """워크트리 덮어쓰기 한 포트 쓰기(target=None 이면 지움 → 프로젝트 기본). 다 지우면 파일도 지운다."""
    cur = session_forward(session_dir)
    if target is None:
        cur.pop(str(port), None)
    else:
        cur[str(port)] = target
    path = Path(session_dir) / "forward.json"
    if not cur:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def effective_forward(conn: dict, xm: dict, config: dict, session_dir=None) -> dict:
    """실제 적용할 엮기. legacy hostForward < 자동 서비스타겟 < 명시 forward(backing.json < x-marina) < 워크트리 덮어쓰기.
    _port_targets 포트범위 ValueError 가능 — 호출측 try 안에서(코덱스 리뷰 P3)."""
    return {**_legacy_host_forward(conn), **_legacy_host_forward(xm),
            **_auto_service_forward(config),
            **_normalize_forward(conn), **_normalize_forward(xm),
            **(session_forward(session_dir) if session_dir else {})}


def set_xmarina_expose(stored: str, consumer: str, var: str, target: str = "", mode: str = "gateway",
                       remove: bool = False) -> bool:
    """x-marina.gateway.expose 편집(SoT) — 연결 탭의 서비스↔서비스 배선.
      expose={consumer:{ENV:'gateway:target'|'origin:target'}} — 타겟 서비스 URL 을 consumer 컨테이너의 env 로 주입.
      remove=True → consumer.ENV 제거(비면 consumer/expose/gateway 도 정리)  ·  그 외 → consumer[ENV]='<mode>:<target>'.
    env 는 컨테이너 기동 때 주입되므로 재시작해야 적용된다(호출측이 안내). mode: gateway=타겟 게이트웨이 URL · origin=''(상대경로)."""
    consumer, var = (consumer or "").strip(), (var or "").strip()
    if not consumer or not var:
        return False
    if not remove:
        target = (target or "").strip()
        mode = "origin" if mode == "origin" else "gateway"
        if not target:
            return False

    def _m(xm):
        gw = xm.get("gateway")
        if not isinstance(gw, dict):
            gw = xm["gateway"] = {}
        exp = gw.get("expose")
        if not isinstance(exp, dict):
            exp = gw["expose"] = {}
        node = exp.get(consumer)
        if not isinstance(node, dict):
            node = exp[consumer] = {}
        if remove:
            node.pop(var, None)
            if not node:
                exp.pop(consumer, None)
            if not exp:
                gw.pop("expose", None)
            if not gw:
                xm.pop("gateway", None)
        else:
            node[var] = f"{mode}:{target}"
    return _edit_xmarina_block(stored, _m)


def xmarina_for_stored(stored: str) -> dict:
    """보관 compose 파일 경로 → x-marina dict. forward·prebuild·gateway 소비처가 이걸로 읽는다.
    best-effort — 어떤 실패든(파일 없음·docker 없음·YAML 파싱 에러) {} 로 떨어져 실행 흐름(marina start)을 절대 깨지 않는다. 그래서 의도적으로
    광범위 except: x-marina 미적용은 허용되는 degrade 지만 start 크래시는 안 된다."""
    try:
        st = os.stat(stored)
        key = (st.st_mtime_ns, st.st_size, st.st_ctime_ns)
        hit = _XM_FILE_CACHE.get(str(stored))
        if hit and hit[0] == key:
            return json.loads(hit[1])
        with open(stored, encoding="utf-8") as f:
            xm = parse_xmarina(f.read())
        _XM_FILE_CACHE[str(stored)] = (key, json.dumps(xm))
        return json.loads(_XM_FILE_CACHE[str(stored)][1])
    except Exception:
        return {}


def isolation_breakers(config: dict):
    """워크트리 격리를 깨는 설정 → (errors, warnings). errors 는 reject 대상."""
    errors, warnings = [], []
    services = (config or {}).get("services") or {}
    for n in sorted(services):
        s = services[n] or {}
        if s.get("container_name"):   # 막지 않음 — overlay 가 !reset 으로 제거(워크트리별 자동명명)
            warnings.append(f"service '{n}': container_name 무시 — 워크트리 격리 위해 marina 가 자동 명명.")
        nm = s.get("network_mode")
        if isinstance(nm, str) and nm.startswith("host"):
            errors.append(f"service '{n}': network_mode: host — 포트 forward·격리 무력화. 제거.")
    for kind in ("networks", "volumes"):
        for nm, spec in ((config or {}).get(kind) or {}).items():
            if isinstance(spec, dict) and spec.get("external"):
                warnings.append(f"{kind}.{nm}: external — 워크트리 간 상태 공유 가능(의도면 무시).")
    return errors, warnings


def build_dockerfile_paths(config: dict, skip_external: bool = True) -> dict:
    """build 서비스 → 기대 Dockerfile 절대경로 {svc: dfpath} (존재 여부는 안 봄 — 경로만, 파일 I/O 없음 → 캐시 친화적).
    `docker compose config` 가 build.context 를 절대경로로 해석해 둠.
    skip_external=True 면 .workspace/external(검증·대시보드 시점엔 아직 attach 안 됨) 제외 — 기동(cmd_up)은
    ensure_external_worktrees 후라 skip_external=False 로 외부 Dockerfile 도 확인(코덱스 리뷰 #1)."""
    out = {}
    services = (config or {}).get("services") or {}
    for n in sorted(services):
        b = (services[n] or {}).get("build")
        if not b:
            continue
        if isinstance(b, str):
            ctx, df = b, "Dockerfile"
        else:
            ctx, df = b.get("context", "."), b.get("dockerfile", "Dockerfile")
        if skip_external and ".workspace/external" in str(ctx).replace(os.sep, "/"):
            continue
        out[n] = df if os.path.isabs(df) else os.path.join(ctx, df)
    return out


def missing_dockerfile_services(config: dict, skip_external: bool = True) -> dict:
    """build 서비스 중 Dockerfile 이 실제로 없는 것 → {서비스명: 없는 Dockerfile 절대경로}.
    compose-kind 는 build 서비스에 Dockerfile 필수지만 하나가 없다고 전체를 막진 않는다 —
    검증은 경고로(부분 등록 허용), 기동은 그 서비스만 건너뛴다(나머지는 정상).
    검증(compose_validate)·기동(startable_services)·대시보드(_compose_config_maps)의 단일 출처."""
    return {n: p for n, p in build_dockerfile_paths(config, skip_external).items() if not os.path.exists(p)}


def _depends_on(svc: dict) -> list:
    """서비스 depends_on → 의존 서비스명 리스트 (list 형식과 {svc:{condition}} dict 형식 모두 지원)."""
    d = (svc or {}).get("depends_on")
    if isinstance(d, dict):
        return list(d.keys())
    if isinstance(d, list):
        return list(d)
    return []


def start_group_requested(xm: dict, requested, services) -> tuple:
    """전체 시작(requested 비어있음) + x-marina.startGroup 선언 → 시작 그룹만 기동 대상.
    개별 서비스 지정(requested 있음)은 그대로(자율). 반환 (targets, unknown[선언됐지만 미정의]).
    startGroup 전부 미정의면 ([], unknown) → 호출측이 전체 기동 폴백(경고와 함께)."""
    if requested:
        return list(requested), []
    raw = xm.get("startGroup")
    if not isinstance(raw, (list, tuple)):   # 스칼라(문자열) 선언은 문자 단위로 쪼개지는 함정 — 무시(방어)
        return [], []
    auto = [str(s) for s in raw if isinstance(s, (str, int))]
    if not auto:
        return [], []
    known = [s for s in auto if s in (services or {})]
    return known, [s for s in auto if s not in (services or {})]


def startable_services(config: dict, requested) -> tuple:
    """기동할 서비스 = (요청 또는 전체) − Dockerfile 없는 build 서비스 − 그걸 depends_on 으로 (간접) 의존하는 서비스.
    depends_on 으로 끌려온 degraded 가 `docker compose up` 을 통째로 실패시키지 않게 closure 까지 제외(코덱스 리뷰 #3).
    기동은 external attach 후라 skip_external=False. 반환 (startable[list 정렬], skipped{svc: 사유}). cmd_up·테스트 공유."""
    services = (config or {}).get("services") or {}
    blocked = {n: f"Dockerfile 없음 ({p})"
               for n, p in missing_dockerfile_services(config, skip_external=False).items()}
    changed = True
    while changed:                                          # depends_on closure — degraded 를 (간접) 의존하면 같이 제외
        changed = False
        for n, svc in services.items():
            if n in blocked:
                continue
            for d in _depends_on(svc):
                if d in blocked:
                    blocked[n] = f"의존 서비스 '{d}' 비활성"
                    changed = True
                    break
    req = list(requested) if requested else sorted(services.keys())
    startable = [s for s in req if s not in blocked]
    skipped = {s: blocked[s] for s in req if s in blocked}
    return startable, skipped


def service_dependency_closure(config: dict, requested: list[str]) -> list[str]:
    """Return requested services plus their transitive Compose dependencies."""
    services = (config or {}).get("services") or {}
    seeds = list(requested) if requested else sorted(services)
    seen: set[str] = set()
    closure: list[str] = []

    def visit(name: str) -> None:
        if name in seen:
            return
        seen.add(name)
        closure.append(name)
        service = services.get(name)
        if not isinstance(service, dict):
            return
        for dependency in _depends_on(service):
            if dependency in services:
                visit(dependency)

    for seed in seeds:
        visit(seed)
    return closure


def resolved_start_targets(config: dict, xm: dict, requested: list[str]) -> tuple:
    """Resolve explicit/startGroup services and implicit dependencies."""
    grouped, unknown = start_group_requested(
        xm, requested, config.get("services") or {}
    )
    expanded = service_dependency_closure(config, grouped)
    startable, skipped = startable_services(config, expanded)
    return startable, skipped, unknown


def _port_targets(svc: dict):
    """서비스의 모든 호스트-publish 포트 → [(target, protocol)].
    `docker compose config` 의 services[*].ports[] 엔트리는 전부 호스트로 publish 되는 포트다 —
    고정(3000:80, published 있음)이든 auto(8000, published 없음)든. 내부 전용은 `expose` 로 표현돼
    ports[] 에 없으니 여기서 안 잡힌다(컨테이너 DNS 로만 도달). 범위 target 은 거부(P6)."""
    out = []
    for p in (svc.get("ports") or []):
        if not isinstance(p, dict):
            continue
        tgt = p.get("target")
        if tgt is None:
            continue
        if "-" in str(tgt):
            raise ValueError(f"포트 범위 target={tgt} 는 compose-kind v1 미지원 (단일 포트만).")
        out.append((int(tgt), str(p.get("protocol") or "tcp")))
    return out


def _dockerfile_case_fix(build):
    """build.context 안에서 선언된(또는 기본 'Dockerfile')이 케이스만 달라 데몬이 못 찾을 때 실제 파일명(컨텍스트 상대).
    데몬(리눅스 VM)은 케이스 민감 → listdir 정확 매칭으로 판단(os.path.isfile 은 macOS 케이스무시라 오판).
    이미 정확히 있거나 변형도 없으면 None. 외부 레포 자체 compose(include)의 DockerFile 도 이걸로 자동 보정."""
    if not isinstance(build, dict):
        return None
    ctx = build.get("context")
    if not ctx or not os.path.isdir(ctx):
        return None
    rel = build.get("dockerfile") or "Dockerfile"
    full = os.path.normpath(os.path.join(ctx, rel))
    d, base = os.path.dirname(full), os.path.basename(full)
    try:
        names = os.listdir(d)
    except OSError:
        return None
    if base in names:          # 케이스 민감하게 정확히 존재 → 데몬도 찾음, 손 안 댐
        return None
    want = base.lower()
    for fn in names:
        if fn.lower() == want and os.path.isfile(os.path.join(d, fn)):
            sub = os.path.dirname(rel)
            return (sub + "/" + fn) if sub else fn   # 컨텍스트 상대 경로로 복원
    return None


def _served_ports(svc: dict) -> set:
    """서비스가 여는 TCP 포트(str) 집합 — 호스트 published ports[] + 내부 전용 expose[].
    UDP 는 엮기(socat 가 TCP 만)의 대상이 아니라 제외 — 안 그러면 53/udp 가 잘못된 TCP 사이드카가 됨(코덱스 리뷰 P2)."""
    out = set()
    for port, proto in _port_targets(svc or {}):
        if proto == "tcp":
            out.add(str(port))
    for e in ((svc or {}).get("expose") or []):
        s = str(e)
        if "/" in s and not s.lower().endswith("/tcp"):          # "53/udp" 등 비-TCP 접미사 → 제외 ("8080"·"8080/tcp" 는 TCP)
            continue
        m = re.match(r"^\s*(\d+)", s)
        if m:
            out.add(m.group(1))
    return out


def _forward_for_service(forward: dict, svc: str, own_ports=()):
    """그 서비스의 엮기 사이드카가 받을 [(port, target)]. **그 서비스가 자기 서빙하는 포트(own_ports)** 와 타겟이 자기자신인 포트는 제외 —
    이미 localhost:port 가 자기 컨테이너에 닿고, socat TCP-LISTEN 이 그 포트를 두면 자기 listener 와 충돌하기 때문
    (같은 포트를 다른 서비스가 타겟이어도 마찬가지 — 코덱스 리뷰 P2). 포트 오름차순."""
    own = {str(p) for p in own_ports}
    out = []
    for port in sorted((p for p in forward if str(p).isdigit()), key=int):
        if port in own:                  # 자기가 서빙 → 자기 컨테이너 localhost 가 이미 닿고 socat 충돌
            continue
        target = forward[port]
        if target == svc:
            continue
        out.append((port, target))
    return out


def _bind_script(pairs):
    """[(port, target)] → 엮기 사이드카의 `sh -c` 스크립트. target=host → host.docker.internal(없으면 리눅스
    default gateway 폴백 — network_mode:service 라 extra_hosts 무시), 그 외 → 같은 compose 서비스명(컨테이너 DNS).
    포트별 socat 1개를 백그라운드로 띄우고 wait. $$ = compose 가 리터럴 $ 로(변수확장 회피)."""
    bad = [(p, t) for p, t in pairs if forward_target_error(t) is not None]
    if bad:                              # x-marina·대시보드 경로는 검증 없이 들어올 수 있다 — sh 에 넣기 전 마지막 관문
        sys.stderr.write("warning: 엮기 타겟이 잘못돼 건너뜀 — " + ", ".join(f"{p}→{t!r}" for p, t in bad) + "\n")
        pairs = [x for x in pairs if x not in bad]
    lines = []
    if any(t == "host" for _, t in pairs):
        lines.append('H=host.docker.internal; nslookup "$$H" >/dev/null 2>&1 || '
                     "H=$$(ip route 2>/dev/null | awk '/default/{print $$3; exit}')")
    for port, target in pairs:
        if target == "host":
            to = f'"$$H":{port}'
        elif ":" in target:              # 외부 주소(host:port) — 듣는 포트와 붙는 포트가 다를 수 있다(9092 → dev 31092)
            to = target
        else:
            to = f"{target}:{port}"
        lines.append(f'socat TCP4-LISTEN:{port},fork,reuseaddr TCP:{to} &')
        # localhost 를 ::1 로 먼저 푸는 런타임(Node 등)도 닿아야 한다 — IPv4 만 듣던 시절엔
        # 앱이 localhost:<port> 로 붙으면 Connection refused 였다(Java 는 IPv4 우선이라 안 보였을 뿐).
        # ipv6only=1 로 소켓을 따로 열어, IPv6 가 꺼진 컨테이너에서도 v4 는 그대로 살게 한다(v6 는 best-effort).
        lines.append(f'socat TCP6-LISTEN:{port},fork,reuseaddr,ipv6only=1 TCP:{to} &')
    lines.append("wait")
    return "\n".join(lines)


def _bind_healthcheck(pairs):
    """[(port, target)] → 엮는 포트가 전부 LISTEN 인지 보는 healthcheck 셸.

    앱은 이게 통과해야 뜬다 — 컨테이너가 '시작됨'이어도 socat 이 아직 안 들으면 앱이 붙자마자
    Connection refused 로 부팅째 실패하기 때문(실측된 간헐 장애). netstat 은 alpine(busybox)에
    항상 있고 연결을 열지 않아 타겟(redis 등)에 부담을 주지 않는다.
    ':<port> ' 로 앞에 콜론·뒤에 공백을 붙여 :18081 같은 부분일치를 막는다. v4/v6 어느 쪽이든
    잡히면 통과다 — 막으려는 건 '아직 socat 이 안 떴다'이고, 그때는 둘 다 없다."""
    return " && ".join(f"netstat -ltn | grep -q ':{port} '" for port, _ in pairs)


def _auto_service_forward(config: dict) -> dict:
    """resolved compose config → {port(str): service}. 각 서비스가 여는 포트(호스트 published ports[] + 내부 전용 expose[])를
    그 서비스 DNS 타겟으로 자동 매핑(localhost:8081 → be). marina 스캐폴드/LLM 은 보통 expose 를 쓰므로 expose 도 본다.
    같은 포트 두 서비스면 경고 후 먼저(정렬) 것 사용(SPEC 동일포트 한계). 사람은 host 타겟만 선언."""
    out: dict = {}
    services = (config or {}).get("services") or {}
    for name in sorted(services):
        for p in sorted(_served_ports(services[name] or {}), key=int):
            if p in out and out[p] != name:
                sys.stderr.write(f"warning: 포트 {p} 를 여러 서비스({out[p]}·{name})가 서빙 — 엮기 자동타겟 모호, '{out[p]}' 사용. compose 에서 포트 분리 권장.\n")
                continue
            out[p] = name
    return out


def _volume_mount(v):
    """resolved config 의 volume 항목 → Mount. 다룰 수 없으면 None(원본을 그대로 통과시킨다).

    `docker compose config` 는 volumes 를 dict 로 정규화한다({type, source, target, read_only, ...}).
    **문자열로 합치지 않는다** — 경로에 콜론이 있으면 되쪼갤 때 엉뚱하게 갈린다(`/p/a: b` → `/p/a`)."""
    if isinstance(v, str):                            # 방어적: 단축 문법이 그대로 온 경우
        src, sep, rest = v.partition(":")
        if not sep:
            return None
        tgt, _, mode = rest.partition(":")
        return Mount(source=src, target=tgt, mode=mode)
    if not isinstance(v, dict):
        return None
    src, tgt = v.get("source"), v.get("target")
    if not src or not tgt:
        return None                                   # 익명 볼륨·tmpfs 등 — 건드리지 않는다
    return Mount(source=str(src), target=str(tgt), mode="ro" if v.get("read_only") else "")


def _service_mounts(svc: dict) -> list:
    return [m for m in (_volume_mount(v) for v in (svc or {}).get("volumes") or []) if m]


def _render_mount(m) -> str:
    return f"{m.source}:{m.target}" + (f":{m.mode}" if m.mode else "")


def injection_plan_for(config: dict, target, services=None) -> list:
    """기동 **전에** 컨테이너로 밀어 넣어야 하는 목록. 로컬 타깃이면 빈 목록.

    watch sync 로는 대체할 수 없다 — sync 는 돌고 있는 컨테이너에 넣는데 JVM 은 부팅 시점에 JAR 이
    필요해 그 전에 죽는다(실측: `no jar found in /app/libs`).

    services 는 **이번에 기동하는** 서비스로 범위를 좁힌다. 없는(안 뜬) 컨테이너에 `docker cp` 하면
    `No such container` 로 기동 전체가 멈춘다 — 일부 서비스만 start 할 때 실제로 터졌다. None=전체."""
    defined = (config or {}).get("services") or {}
    names = sorted(defined) if services is None else [n for n in services if n in defined]
    return target.injection_plan({n: _service_mounts(defined[n] or {}) for n in names})


_WATCH_KEYS = ("action", "path", "target", "initial_sync", "ignore")   # resolved config 의 exec 기본값 부산물은 버린다


# 자동 sync 가 덮지 않을 것 — 컨테이너가 스스로 만드는 빌드 산출물·의존성, 그리고 git·marina 작업 폴더
_AUTO_SYNC_IGNORE = (".git/", ".workspace/", "**/node_modules/", "**/build/", "**/.gradle/", "**/.next/")


def _watch_override_lines(svc: dict, injections: list) -> list:
    """원격 전용: 주입된 경로의 `action: restart` 를 `sync+restart` 로 바꾼 watch 목록을 낸다.

    왜. 로컬은 바인드 마운트라 새 JAR 이 바로 보이고 restart 로 끝난다. 원격은 named volume 에 기동
    시점 파일이 들어가 있어 restart 만으론 예전 JAR 을 다시 읽는다 — 개발 루프가 끊긴다. sync 는 돌고
    있는 컨테이너의 그 경로(=볼륨 마운트 지점)에 쓰므로 볼륨에 남고, 이어지는 restart 가 새 파일을 읽는다.

    restart→sync+restart 변환은 **경로가 정확히 일치하는 규칙**뿐이다. 그와 별개로, 프로젝트가 동기화하지 않는
    바인드 폴더에는 sync 규칙을 덧붙인다(아래 — 맥 바인드의 '고치면 바로 보임'을 원격에서도 지키려고).
    compose 의 리스트 병합 규칙에 기대지 않으려고 목록 전체를 !override 로 대체한다."""
    rules = ((svc or {}).get("develop") or {}).get("watch")
    if rules is None:
        rules = []
    if not isinstance(rules, list):
        return []
    by_source = {i.source: i.target for i in injections}
    changed, out = False, []
    for r in rules:
        if not isinstance(r, dict):
            return []                                   # 모르는 모양이면 손대지 않는다
        r = {k: r[k] for k in _WATCH_KEYS if k in r and r[k] is not None}
        if r.get("action") == "restart" and r.get("path") in by_source:
            r["action"] = "sync+restart"
            r["target"] = by_source[r["path"]]
            changed = True
        out.append(r)
    # 바인드 디렉터리를 프로젝트가 동기화하지 않으면 sync 를 붙인다(형 2026-11-11 "동적 반영") —
    # 맥은 바인드라 고치면 바로 보이는데, 원격은 기동 때 한 번 주입하고 끝나 개발 루프가 끊긴다.
    # 빼는 것은 기동 주입과 같은 기준(.gitignore·info/exclude)에 기본 산출물 목록을 더한 것.
    # initial_sync 는 안 건다: 기동 때 이미 통째로 넣었다(주입~watcher 기동 사이 변경은 다시 건드려야 간다).
    declared = [(str(r.get("path") or "").rstrip("/"), str(r.get("target") or "").rstrip("/")) for r in out
                if str(r.get("action") or "").startswith("sync") and r.get("path")]   # rebuild·restart 는 파일을 안 옮긴다
    for i in injections:
        src, tgt = i.source.rstrip("/"), i.target.rstrip("/")
        if not i.volume or not os.path.isabs(src) or not os.path.isdir(src):   # 실제 폴더만(파일·없는 경로는 추측 안 함)
            continue
        if any((p == src and t == tgt)
               or (src.startswith(p + "/") and tgt == t + src[len(p):])    # 상위 폴더 규칙이 이 마운트까지 덮는다
               or (p.startswith(src + "/") and t == tgt + p[len(src):])    # 프로젝트가 이 마운트의 하위를 골라 동기화한다
               for p, t in declared):
            continue
        ignore = list(_AUTO_SYNC_IGNORE) + sorted(_git_ignored(src))
        out.append({"action": "sync", "path": i.source, "target": i.target, "ignore": ignore})
        changed = True
    if not changed:
        return []
    lines = ["    develop:", "      watch: !override"]
    for r in out:
        first = True
        for k in _WATCH_KEYS:
            if k not in r:
                continue
            v = r[k]
            if k == "ignore" and isinstance(v, list):
                rendered = "[" + ", ".join(json.dumps(str(x)) for x in v) + "]"
            elif isinstance(v, bool):
                rendered = "true" if v else "false"
            else:
                # 경로는 반드시 인용한다 — `#` 는 주석으로 잘리고 `: ` 는 파싱을 깨뜨린다.
                # 이 파일의 기존 관례(`context:` 등)와 같다.
                rendered = json.dumps(str(v))
            lines.append(("        - " if first else "          ") + f"{k}: {rendered}")
            first = False
    return lines


def host_forward_warning(connectivity, target):
    """원격인데 `forward: <port>: host` 가 있으면 경고 문구, 아니면 None.

    `host` 는 "컨테이너 밖 그 기계"를 뜻한다. 로컬에선 개발자 맥(거기 redis/kafka 가 떠 있다)이지만
    원격에선 **박스**가 된다. 같은 선언인데 가리키는 기계가 바뀌므로, 조용히 다른 데 붙느니 알린다.
    서비스 타겟(`8081: user-api`)은 컨테이너 DNS 라 기계가 바뀌어도 뜻이 그대로다 — 경고 대상 아님."""
    if not getattr(target, "is_remote", False):
        return None
    forward = (connectivity or {}).get("forward") or {}
    ports = sorted((p for p, t in forward.items() if t == "host"), key=lambda x: int(x) if str(x).isdigit() else 0)
    if not ports:
        return None
    return ("warning: 원격 런타임인데 host 로 엮인 포트가 있습니다 — "
            + ", ".join(str(p) for p in ports)
            + f". 이 포트들은 개발자 맥이 아니라 박스({target.host})에서 찾습니다. "
              "해당 인프라를 박스에 띄우세요.")


E2E_LABEL = "marina.e2e"     # marina_docker_gc.E2E_LABEL 과 동일 — 테스트 하네스(MARINA_E2E=1)가 만든 산출물 표식


def e2e_extra_labels(env=None):
    """테스트 하네스가 띄운 compose 면 라벨 {marina.e2e: "1"} — 도커 GC 가 3일 뒤 회수할 근거. 평소엔 None(오버레이 불변)."""
    env = os.environ if env is None else env
    return {E2E_LABEL: "1"} if str(env.get("MARINA_E2E") or "") == "1" else None


def build_overlay(config: dict, bind_host: str = "127.0.0.1", build_args: dict = None,
                  connectivity: dict = None, expose_env: dict = None, target=None,
                  extra_labels: dict = None) -> str:
    """resolved config → overlay YAML. 워크트리 격리를 위해 *비침투적으로* 덮는다(앱·외부 레포 불변):
    ① published ports → 127.0.0.1::<target> (호스트포트 Docker 자동할당)
    ② container_name → 제거(!reset, 워크트리별 자동명명 — 다중 인스턴스 충돌 방지)
    ③ build dockerfile 케이스 보정(데몬 케이스민감 — DockerFile 등 실제 파일명 명시; include 서비스 포함)
    ④ build args 주입(build_args={svc:{K:V}}; BUILD_ENV 등 — include 서비스에도 머지, app compose 불변)
    ⑤ 엮기(connectivity={forward:{port:target}}): 앱(build) 서비스마다 socat 사이드카 1개로 그 컨테이너의
       localhost:<port> 를 타겟(host=host.docker.internal / 서비스명=컨테이너 DNS)으로 중계. 자기 서빙 포트 제외.
    ⑧ extra_labels: 모든 서비스(+사이드카)의 컨테이너 labels, build 서비스의 이미지 labels, external 아닌 네트워크 labels 에
       덧붙인다 — 테스트 하네스 표식(marina.e2e=1) 용. 없으면 아무 것도 안 바뀐다.
    덮을 게 하나도 없으면 빈 문자열. 포트값·비밀번호는 안 들어감."""
    services = (config or {}).get("services") or {}
    build_args, connectivity, expose_env = build_args or {}, connectivity or {}, expose_env or {}
    forward = connectivity.get("forward") or {}                  # ⑤ 엮기 — {port: target}. target=host(호스트 redis/db) 또는 같은 compose 서비스명(DNS).
    bind_pairs = {}                                              # 사이드카를 받을 서비스 → [(port, target)]
    for fname in sorted(services):                               # 앱(build) 서비스마다 사이드카 1개가 그 컨테이너의 모든 localhost 의존성 포트를 한 번에 받음
        if not (services[fname] or {}).get("build"):             # image-only(redis 자체 등)는 사이드카 불요 — DNS 로 바로 닿음
            continue
        pairs = _forward_for_service(forward, fname, _served_ports(services[fname] or {}))   # self(자기서빙 포트) 제외
        if pairs:
            bind_pairs[fname] = pairs
    out, any_ = ["services:"], False
    target = target or LocalTarget()                             # ⑦ 런타임 타깃 — 로컬이면 아래 전부 no-op
    new_volumes = {}                                             # 원격에서 새로 만든 named volume(top-level 선언용)
    for name in sorted(services):
        svc = services[name] or {}
        body = []
        specs = _port_targets(svc)
        if name in bind_pairs:
            # 네임스페이스 주인이 사이드카로 넘어간다(아래 ⑤ 참고) — compose 는 network_mode 와
            # ports/networks 동시 선언을 거부하므로 앱 쪽을 비우고, 그 둘은 사이드카가 물려받는다.
            body.append(f'    network_mode: "service:{name}-bind"')
            if specs:
                body.append("    ports: !reset null")
            body.append("    networks: !reset null")
            # 순서만으로는 부족하다 — 컨테이너 '시작됨'과 socat '듣는 중'은 다르다. 사이드카가 안 떠
            # 있으면 앱은 어차피 못 도니, 조용히 깨진 채 뜨느니 리스닝을 확인하고 나서 띄운다.
            body += ["    depends_on:", f"      {name}-bind:", "        condition: service_healthy"]
        elif specs:
            entries = ", ".join(
                f'"{bind_host}::{t}"' if proto == "tcp" else f'"{bind_host}::{t}/{proto}"'
                for t, proto in specs
            )
            body.append(f"    ports: !override [{entries}]")
        # ⑦ 원격이면 호스트 경로 바인드를 named volume 으로 치환한다. 원격 데몬은 개발자 맥의 경로를
        # 풀 수 없다(--project-driectory 가 클라이언트/데몬 이중 역할). 로컬 타깃은 원본을 그대로 돌려주므로
        # 이 블록이 아무것도 하지 않는다.
        ventries = (svc or {}).get("volumes") or []
        vslots = [_volume_mount(v) for v in ventries]        # 다룰 수 없는 항목은 None (익명 볼륨·tmpfs 등)
        vmounts = [m for m in vslots if m]
        if vmounts:
            rw = target.volume_rewrite(name, vmounts)
            if rw.volumes != vmounts:
                # !override 는 목록 전체를 대체한다 → 렌더 못 한 항목을 빼먹으면 그 서비스가 원격에서
                # 조용히 볼륨을 잃는다. 원래 순서를 지키며 원본 dict 를 인라인으로 통과시킨다
                # (YAML 은 JSON 상위집합이고, 이 dict 는 compose 자신이 정규화한 형태다).
                # 위치 대응(iter+next)으로 만들면 빠진 자리(파일 마운트)에서 어긋난다.
                # rw.mapping 은 입력과 같은 길이라 빠진 자리를 None 으로 정확히 알려준다.
                _mapped = iter(rw.mapping)
                rendered = []
                for i, slot in enumerate(vslots):
                    if not slot:                       # 렌더 못 한 항목(익명 볼륨·tmpfs) — 원본 그대로
                        rendered.append(json.dumps(ventries[i]))
                        continue
                    new_mount = next(_mapped)
                    if new_mount is not None:          # None = 파일 마운트라 제거됨(주입으로 대신한다)
                        rendered.append(json.dumps(_render_mount(new_mount)))
                body.append("    volumes: !override [" + ", ".join(rendered) + "]")
                new_volumes.update(rw.named_volumes)
                # 주입된 경로의 restart 규칙은 sync+restart 로 — 안 그러면 재빌드가 컨테이너에 안 닿는다.
                body += _watch_override_lines(svc, rw.injections)
        if svc.get("container_name"):
            body.append("    container_name: !reset null")
        build_block = []                                   # dockerfile 보정 + args 를 한 build: 블록으로
        bcfg = svc.get("build") if isinstance(svc.get("build"), dict) else {}
        df = _dockerfile_case_fix(svc.get("build"))
        margs = build_args.get(name) or {}
        blabels = extra_labels if (extra_labels and svc.get("build")) else {}   # ⑧ 이미지 라벨 — build 서비스만
        if (df or margs or blabels) and bcfg.get("context"):   # scalar `build: ./dir` 병합 시 context 유실 방지 — resolved context 명시
            build_block.append(f"      context: {json.dumps(str(bcfg['context']))}")
        if df:
            build_block.append(f"      dockerfile: {df}")
        if margs:
            build_block.append("      args:")
            for k in sorted(margs):
                build_block.append(f"        {k}: {json.dumps(str(margs[k]))}")
        if blabels:
            build_block.append("      labels:")
            for k in sorted(blabels):
                build_block.append(f"        {json.dumps(str(k))}: {json.dumps(str(blabels[k]))}")
        if build_block:
            body += ["    build:", *build_block]
        if extra_labels:                                        # ⑧ 컨테이너 라벨 — 모든 서비스
            body.append("    labels:")
            for k in sorted(extra_labels):
                body.append(f"      {json.dumps(str(k))}: {json.dumps(str(extra_labels[k]))}")
        # profile 후보 build arg 는 런타임 environment 로도 미러링 — stored 의 하드코딩 env 를
        # overlay 머지에서 덮어 profile 이 런타임에도 적용되게(ai-api 케이스). stored compose 불변.
        prof_env = {k: margs[k] for k in margs if is_profile_var(k)}
        env_pairs = dict(prof_env)                          # profile 후보 env
        for k, v in (expose_env.get(name) or {}).items():   # ⑥ expose 주입(브라우저 fe→be 배선) — profile 보다 우선
            env_pairs[k] = v
        if env_pairs:
            body.append("    environment:")
            for k in sorted(env_pairs):
                body.append(f"      {k}: {json.dumps(str(env_pairs[k]))}")
        if body:
            any_ = True
            out += [f"  {name}:", *body]
    for fname in sorted(bind_pairs):
        svc = services[fname] or {}
        # 앱 0수정·언어무관: 앱이 localhost:port 그대로 쓰고 socat 이 타겟으로 중계.
        # **사이드카가 네임스페이스 주인**이고 앱이 거기 합류한다(위 network_mode 참고).
        # 반대로(사이드카가 앱의 netns 를 빌리면) compose 가 앱을 먼저 띄울 수밖에 없어, socat 이
        # 듣기 전에 붙은 앱이 Connection refused 로 부팅째 실패했다 — 실측된 간헐 장애의 원인.
        out += [f"  {fname}-bind:",
                "    image: alpine/socat",
                '    entrypoint: ["sh", "-c"]',
                f"    command: [{json.dumps(_bind_script(bind_pairs[fname]))}]",
                "    restart: unless-stopped",
                # 엮는 포트 전부가 실제 LISTEN 인지 확인 — 앱은 이게 통과해야 뜬다(위 depends_on).
                # netstat 은 alpine(busybox) 에 항상 있고, 연결을 열지 않아 타겟에 부담이 없다.
                f"    healthcheck: {{test: [\"CMD-SHELL\", {json.dumps(_bind_healthcheck(bind_pairs[fname]))}],"
                " interval: 1s, timeout: 3s, retries: 60}"]
        specs = _port_targets(svc)
        if specs:                                                # 앱이 게시하던 포트를 그대로 물려받는다
            entries = ", ".join(
                f'"{bind_host}::{t}"' if proto == "tcp" else f'"{bind_host}::{t}/{proto}"'
                for t, proto in specs
            )
            out.append(f"    ports: !override [{entries}]")
        if extra_labels:                                          # ⑧ 사이드카도 e2e 표식
            out.append("    labels:")
            out += [f"      {json.dumps(str(k))}: {json.dumps(str(extra_labels[k]))}" for k in sorted(extra_labels)]
        if any(t == "host" for _, t in bind_pairs[fname]):
            # netns 를 빌리던 시절엔 extra_hosts 가 무시돼 런타임 탐색에 의존했다. 이제 평범한
            # 컨테이너라 명시할 수 있다(리눅스에서 host 타겟 신뢰성↑). 스크립트 폴백은 그대로 둔다.
            out.append('    extra_hosts: ["host.docker.internal:host-gateway"]')
        # DNS 이름도 주인을 따라간다 — 다른 서비스가 앱을 서비스명으로 찾으므로 별칭이 필수다.
        nets = svc.get("networks")
        nets = nets if isinstance(nets, dict) and nets else {"default": None}
        out.append("    networks:")
        for net in sorted(nets):
            aliases = []
            cfg = nets.get(net)
            if isinstance(cfg, dict):
                aliases = [str(a) for a in (cfg.get("aliases") or [])]
            if fname not in aliases:
                aliases.append(fname)
            out += [f"      {net}:", f"        aliases: [{', '.join(json.dumps(a) for a in aliases)}]"]
        any_ = True
    if new_volumes:                                               # stored 가 이미 선언한 것은 여기 안 들어온다(치환된 것만)
        out.append("volumes:")
        out += [f"  {v}:" for v in sorted(new_volumes)]
        any_ = True
    if extra_labels:                                              # ⑧ 네트워크 라벨 — external(남의 것)은 건드리지 않는다
        nets_cfg = (config or {}).get("networks") if isinstance((config or {}).get("networks"), dict) else {}
        names = [n for n, c in nets_cfg.items() if not (isinstance(c, dict) and c.get("external"))] or (["default"] if not nets_cfg else [])
        if names:
            out.append("networks:")
            for n in sorted(names):
                out += [f"  {n}:", "    labels:"]
                out += [f"      {json.dumps(str(k))}: {json.dumps(str(extra_labels[k]))}" for k in sorted(extra_labels)]
            any_ = True
    return ("\n".join(out) + "\n") if any_ else ""


def _parse_build_args(items):
    """'svc=KEY=VAL' 목록 → {svc: {KEY: VAL}}. 형식 안 맞으면 스킵(svc·KEY 필수)."""
    out = {}
    for it in (items or []):
        svc, sep, rest = it.partition("=")
        if not svc or not sep or "=" not in rest:
            continue
        k, _, v = rest.partition("=")
        if k:
            out.setdefault(svc, {})[k] = v
    return out


def _legacy_host_forward(conn: dict) -> dict:
    """legacy top-level hostForward(["6379"]) → {"6379":"host"}. README 가 안내해 온 포맷이라 계속 읽되
    (조용한 무시 금지), 자동 서비스타겟보다 **약하다** — redis 등을 나중에 compose 서비스로 옮긴 뒤 남은
    스테일 hostForward 가 auto 라우트를 덮어 엮기를 깨지 않게 (코덱스/셀프 리뷰)."""
    hf = conn.get("hostForward")
    out: dict = {}
    for port in (hf if isinstance(hf, (list, tuple)) else []):
        p = str(port).strip()
        if p.isdigit():
            out[p] = "host"
    return out


def _normalize_forward(conn: dict) -> dict:
    """backing.json/x-marina 의 **명시** forward 선언 → {port(str): target(str)}. target="host"(host.docker.internal)
    또는 같은 compose 서비스명(DNS). 소스: top-level forward({port:{target:svc|host}} 또는 {port:"svc"|"host"}).
    legacy hostForward 는 _legacy_host_forward 소관(우선순위가 다름 — auto 보다 약함)."""
    fwd: dict = {}
    for port, spec in (conn.get("forward") or {}).items():
        p = str(port).strip()
        if not p.isdigit():
            continue
        tgt = spec.get("target") if isinstance(spec, dict) else spec
        tgt = str(tgt or "").strip()
        if tgt:
            fwd[p] = tgt
    # 옛 services.<svc>.endpoints(삭제된 모달 저장분)·서비스별 hostForward 는 무시한다 — 서비스타겟은 _auto_service_forward 가,
    # host 타겟은 top-level 로 선언한다. 전역 승격은 서비스별 스코프가 깨져 auto 라우트를 잘못 덮는다(코덱스 리뷰 P1). 발견 시 경고는 cmd_up.
    return fwd


def _forward_summary(forward: dict) -> str:
    """{port:target} → '엮기: localhost:6379→host · localhost:8081→be' (빈 dict 는 ''). start 성공 출력용 — 적용 상태 가시화."""
    if not forward:
        return ""
    return "엮기: " + " · ".join(f"localhost:{p}→{forward[p]}" for p in sorted(forward, key=int))


def _applied_forward(services: dict, names, forward: dict) -> dict:
    """실제 사이드카가 받는 (port→target) 합집합 — names 중 build 서비스만, 자기서빙 포트 제외
    (_forward_for_service 와 동일 규칙). 선언만 있고 어느 컨테이너에도 안 붙는 포워드는 요약에 안 나온다
    — 요약이 '적용 상태'를 말하게 (셀프 리뷰: 선언 맵 출력은 image-only 구성에서 거짓 성공 표시)."""
    applied: dict = {}
    for n in names:
        svc = services.get(n) or {}
        if not svc.get("build"):
            continue
        for p, t in _forward_for_service(forward, n, _served_ports(svc)):
            applied[p] = t
    return applied


def parse_ps_ports(ps_text: str):
    """`docker compose ps --format json` (JSON 배열 or 줄별 JSON) → {service: [hostports]}.
    Publishers[].PublishedPort 중 0 아닌 것만, int 정규화·dedup·정렬."""
    s = (ps_text or "").strip()
    if not s:
        return {}
    rows = []
    try:
        v = json.loads(s)
        rows = v if isinstance(v, list) else [v]
    except json.JSONDecodeError:
        rows = [json.loads(ln) for ln in s.splitlines() if ln.strip()]
    out = {}
    for r in rows:
        svc = r.get("Service") or r.get("Name") or "?"
        for p in (r.get("Publishers") or []):
            if not isinstance(p, dict) or not p.get("PublishedPort"):
                continue
            try:
                hp = int(p["PublishedPort"])           # 버전에 따라 int/str → 정규화
            except (TypeError, ValueError):
                continue
            out.setdefault(svc, set()).add(hp)          # 컨테이너 여러 개여도 dedup
    # 엮기 사이드카가 netns 주인이라 게시 포트는 <svc>-bind 행에 잡힌다. 사용자에게 보이는 이름은
    # 앱이어야 한다 — `marina status` 가 user-api-bind=58130 을 찍으면 포트를 찾을 때 헷갈린다.
    # 앱이 스스로 게시했다면 그 값을 존중하고, 사이드카 항목은 구현 디테일이라 지운다.
    for svc in [s for s in out if s.endswith("-bind")]:
        app = svc[:-5]
        if not out.get(app):                            # 앱이 스스로 게시했으면 그 값을 존중
            out[app] = out[svc]
        del out[svc]
    return {svc: sorted(ports) for svc, ports in out.items() if ports}


def _json_rows(value: str) -> list[dict]:
    text = (value or "").strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
        rows = parsed if isinstance(parsed, list) else [parsed]
    except json.JSONDecodeError:
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    return [row for row in rows if isinstance(row, dict)]


def _compose_base(stored, overlay, project_dir, project_name):
    a = ["docker", "compose", "-f", stored]
    if overlay and os.path.exists(overlay) and os.path.getsize(overlay) > 0:   # 빈 overlay 는 -f 안 함(docker 실패 방지)
        a += ["-f", overlay]
    return a + ["--project-directory", project_dir, "-p", project_name]


def up_argv(stored, overlay, project_dir, project_name, services, build=False, no_start=False):
    """no_start=True 면 컨테이너를 **만들기만** 한다(원격 3단계 기동의 1단계).

    원격은 named volume 으로 치환한 파일(JAR 등)을 기동 전에 넣어야 해서 `up --no-start` → `docker cp`
    → `start` 로 쪼갠다. compose 는 `--no-start` 와 `-d` 동시 지정을 거부하므로 -d 를 빼야 한다."""
    a = _compose_base(stored, overlay, project_dir, project_name) + ["up"]
    a.append("--no-start" if no_start else "-d")
    if build:
        a.append("--build")
    a.append("--remove-orphans")
    return a + list(services)


def start_argv(stored, overlay, project_dir, project_name, services):
    """원격 3단계 기동의 3단계 — 주입이 끝난 컨테이너를 켠다."""
    return _compose_base(stored, overlay, project_dir, project_name) + ["start"] + list(services)


def injection_source_path(inj, project_dir):
    """주입 원본의 절대 경로. compose 의 상대 경로는 project_dir 기준이다.

    is_dir 판정과 실제 복사가 **같은 경로**를 보게 하려고 한 군데로 모았다 — 갈라지면 디렉터리를
    파일로 오판해 `docker cp` 가 /app/libs/libs 를 만들고 JVM 이 JAR 을 못 찾는다."""
    if os.path.isabs(inj.source):
        return inj.source
    return os.path.normpath(os.path.join(project_dir, inj.source))


class TarInject(list):
    """`docker cp - <컨테이너>:/` argv + 그 stdin 으로 흘릴 tar 를 만드는 방법.

    `docker cp <파일> c:/run/gcp/x` 는 이미지에 /run/gcp 가 없으면 실패한다(부모 폴더를 안 만든다 — 로컬은
    바인드 마운트가 만들어 줘서 안 드러났다). 그래서 대상의 상대 경로(run/gcp/x)와 중간 폴더 항목(0755)을 담은
    tar 를 컨테이너 루트(`/`)에 푼다. Docker API 로 흐르므로 원격에서도, 미시작(Created) 컨테이너에도 된다."""

    def __init__(self, argv, src, target, is_dir, service, container):
        super().__init__(argv)
        self.src, self.target, self.is_dir = src, target, is_dir
        self.service, self.container = service, container

    def describe(self):
        kind = "dir" if self.is_dir else "file"
        return f"tar({kind} {self.src} -> {self.target}) | " + " ".join(self)

    def tar_bytes(self, exists_fn):
        """exists_fn(컨테이너 절대경로) -> bool. 이미 있는 폴더는 항목으로 넣지 않는다 —
        넣으면 docker 가 그 폴더의 소유자·모드(setgid 등)를 tar 항목 값으로 덮어쓴다."""
        import io
        import tarfile
        rel = self.target.strip("/")
        parts = rel.split("/")
        top = len(parts) if self.is_dir else len(parts) - 1      # 폴더여야 하는 조상(+폴더 주입이면 대상 자신)
        have = 0                                                  # 가장 깊은 쪽부터 확인해 처음 있는 곳까지
        for i in range(top, 0, -1):
            if exists_fn("/" + "/".join(parts[:i])):
                have = i
                break
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            def _dir(name):
                ti = tarfile.TarInfo(name)
                ti.type, ti.mode = tarfile.DIRTYPE, 0o755
                tf.addfile(ti)
            for i in range(have + 1, top + 1):
                _dir("/".join(parts[:i]))
            if self.is_dir:
                skip = _git_ignored(self.src)
                for root, dirs, files in os.walk(self.src):
                    base = os.path.relpath(root, self.src)
                    pre = "" if base == "." else base + "/"
                    dirs[:] = sorted(d for d in dirs if pre + d not in skip)
                    sub = rel if base == "." else rel + "/" + base
                    if base != ".":
                        _dir(sub)
                    for fn in sorted(files):
                        if pre + fn not in skip:
                            _add(tf, os.path.join(root, fn), sub + "/" + fn)
            else:
                _add(tf, self.src, rel)
        return buf.getvalue()


def container_path_exists(container, path, env=None):
    """컨테이너(Created 여도, 원격이어도)에 path 가 있나. `docker cp c:path -` 의 첫 512바이트만 읽고 끝낸다.

    없으면 False, 확인 자체가 실패하면(연결 오류 등) OSError — 호출자가 주입 실패로 다룬다."""
    proc = subprocess.Popen(["docker", "cp", f"{container}:{path}", "-"], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        head = proc.stdout.read(512)
        if head:
            return True
        err = proc.stderr.read().decode("utf-8", "replace").strip()
        rc = proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.stdout.close()
        proc.stderr.close()
        proc.wait()
    if rc == 0:
        return True
    if "Could not find the file" in err:
        return False
    raise OSError(err or f"docker cp 종료 코드 {rc}")


def _git_ignored(src):
    """src 아래 .gitignore 로 무시되는 파일·폴더(src 기준 상대경로, 폴더는 끝 / 없이). 원격 주입에서 뺀다 —
    작업 트리 통째(node_modules·build·out)를 tar 로 만들다 41GB 에서 끊겼다(2026-11-05 ovation).
    src 자체가 무시 대상(build/libs 같은 산출물 폴더)이거나 git 밖이면 빈 집합 = 다 보낸다."""
    def git(*a):
        return subprocess.run(["git", "-C", src, *a], capture_output=True, text=True, timeout=60)
    try:
        if git("rev-parse", "--is-inside-work-tree").stdout.strip() != "true":
            return set()
        if git("check-ignore", "-q", ".").returncode == 0:
            return set()
        out = git("ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z", ".").stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    return {p.rstrip("/") for p in out.split("\0") if p}


def _add(tf, path, arcname):
    import tarfile
    ti = tf.gettarinfo(path, arcname)
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ""
    if ti.isreg():
        ti.mode = (ti.mode | 0o444) & 0o7777   # 바인드 마운트처럼 컨테이너 비root 사용자도 읽게
    if ti.isreg():
        with open(path, "rb") as fh:
            tf.addfile(ti, fh)
    else:
        tf.addfile(ti)


def inject_argv(inj, project_name, project_dir, is_dir):
    """원격 3단계 기동의 2단계 — tar 스트림을 `docker cp -` 로 컨테이너 루트에 푼다(Docker API 경유라 원격 안전).

    디렉터리는 내용만 대상 경로 아래에 들어간다(`<src>/.` 의미 그대로)."""
    src = injection_source_path(inj, project_dir)
    container = f"{project_name}-{inj.service}-1"
    return TarInject(["docker", "cp", "-", f"{container}:/"], src, inj.target, is_dir,
                     inj.service, container)


def cleanup_argv(stored, overlay, project_dir, project_name, services):
    """주입 실패 뒤 Created 로 남은 컨테이너를 치운다(멈춘 것만 — 실행 중인 건 안 건드린다)."""
    return _compose_base(stored, overlay, project_dir, project_name) + ["rm", "-f"] + list(services)


def execute_plan(plan, cleanup, env):
    """startup_plan 을 순서대로 돌린다. 주입이 실패하면 이유를 한 줄로 찍고 컨테이너를 치우고 멈춘다."""
    for kind, argv in plan:
        if isinstance(argv, TarInject):
            try:
                data = argv.tar_bytes(lambda p: container_path_exists(argv.container, p, env))
                proc = subprocess.run(list(argv), input=data, env=env,
                                      stderr=subprocess.PIPE)
                rc, why = proc.returncode, proc.stderr.decode("utf-8", "replace").strip()
            except OSError as exc:
                rc, why = 1, str(exc)
            if rc != 0:
                sys.stderr.write(f"inject 실패: {argv.src} -> {argv.container}:{argv.target}: "
                                 f"{(why.splitlines() or ['종료 코드 %d' % rc])[-1]}\n")
                print("compose: " + " ".join(cleanup))
                subprocess.call(cleanup, env=env)    # 비밀값이 든 .env 가 Created 컨테이너에 남지 않게
                return rc
            continue
        rc = subprocess.call(argv, env=env)
        if rc != 0:
            return rc
    return 0


def _tunnel_pid_file(session_dir):
    return Path(session_dir) / "remote-tunnel.pid"


def _stop_remote_tunnel(session_dir):
    """열려 있던 터널을 걷는다. 없으면 조용히 지나간다."""
    if not session_dir:
        return
    pid_file = _tunnel_pid_file(session_dir)
    try:
        pid = int(pid_file.read_text(encoding="utf-8").split()[0])
    except (FileNotFoundError, IndexError, ValueError):
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    pid_file.unlink(missing_ok=True)


def start_remote_tunnel(session_dir, target, project_name, env):
    """기동 뒤 게시된 포트를 개발자 맥으로 되돌린다(같은 번호). 로컬이면 아무것도 안 한다.

    포트는 Docker 가 매번 새로 할당하므로 기동할 때마다 다시 연다 — 먼저 옛 터널을 걷는다."""
    if not tunnel_needed(target):
        return None
    _stop_remote_tunnel(session_dir)
    try:
        ps = subprocess.check_output(label_argv(project_name, ["ps", "--format", "json"]),
                                     text=True, env=env, timeout=20)
    except Exception:
        return None
    argv = tunnel_argv(target.host, tunnel_ports(ps))
    if not argv:
        return None
    # stderr 를 버리면 실패 이유가 안 보인다 — "포트가 이미 쓰이는 중"인지 "박스에 못 붙는지"를
    # 구분 못 해 디버깅이 막힌다(실제로 겪었다). 세션 디렉터리에 남긴다(compose.watch.log 와 같은 자리).
    Path(session_dir).mkdir(parents=True, exist_ok=True)
    log_path = Path(session_dir) / "remote-tunnel.log"
    try:
        log = open(log_path, "a", encoding="utf-8")
        # 새 세션으로 떼어 낸다 — 에이전트의 셸 도구는 명령이 끝나면 프로세스 그룹째 정리해서 터널이 같이 죽었다(2026-11-09 story-chat 502)
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log, start_new_session=True)
    except OSError as exc:
        sys.stderr.write(f"warning: 포트 되돌리기 실패({exc}) — 박스에서만 열 수 있습니다\n")
        return None
    print(f"tunnel: 포트 {', '.join(str(p) for p in tunnel_ports(ps))} → 맥 localhost (로그: {log_path})")
    # 둘째 줄에 명령을 남긴다 — 박스는 살아 있는데 터널만 죽으면 remote-watch 가 같은 명령으로 다시 연다(2026-11-09)
    _tunnel_pid_file(session_dir).write_text(f"{proc.pid}\n{json.dumps(argv)}\n", encoding="utf-8")
    return proc


def tunnel_needed(target) -> bool:
    """포트를 개발자 맥으로 되돌려야 하나. ssh 원격일 때만 — 그때만 터널을 뚫을 수단이 있다."""
    return bool(getattr(target, "is_remote", False)) and str(getattr(target, "host", "")).startswith("ssh://")


def tunnel_ports(ps_text: str) -> list:
    """`compose ps --format json` → 되돌릴 호스트 포트 목록.

    게시 안 된 것(PublishedPort 0)은 제외한다 — 사이드카 netns 에 합류한 앱은 자기 행에 포트가 없고
    사이드카 행에 잡힌다."""
    try:
        parsed = parse_ps_ports(ps_text) or {}
    except Exception:
        return []                       # ps 출력이 깨졌으면 터널을 못 여는 것이지 기동을 깰 일은 아니다
    out = set()
    for ports in parsed.values():
        for port in ports:
            try:
                value = int(port)
            except (TypeError, ValueError):
                continue
            if value > 0:
                out.add(value)
    return sorted(out)


def tunnel_argv(docker_host: str, ports: list):
    """`ssh -L` 인자. 되돌릴 게 없거나 ssh 가 아니면 None.

    **같은 번호로 되돌린다** — 그래야 게이트웨이 Caddyfile 생성이 로컬과 글자 하나 안 달라진다.
    프로세스는 하나가 모든 포트를 진다(수명 관리가 pid 하나로 끝난다).
    -f 는 쓰지 않는다(마리나가 pid 로 관리하므로 포크하면 놓친다). -N 은 원격 명령 실행 안 함.
    ExitOnForwardFailure: 맥 쪽 포트를 못 잡으면 조용히 살아 있지 말고 죽어야 원인이 드러난다."""
    if not ports or not str(docker_host or "").startswith("ssh://"):
        return None
    rest = docker_host[len("ssh://"):].strip("/")
    if not rest:
        return None
    hostpart, sep, port = rest.rpartition(":")
    argv = ["ssh", "-N",
            "-o", "BatchMode=yes",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3"]
    if sep and port.isdigit():
        argv += ["-p", port]
        target_host = hostpart
    else:
        target_host = rest
    for p in ports:
        argv += ["-L", f"{p}:127.0.0.1:{p}"]
    return argv + [target_host]


def startup_plan(target, injections, stored, overlay, project_dir, project_name,
                 services, build=False, is_dir_fn=None):
    """기동을 몇 단계로 실행할지 결정한다. `[(kind, argv), ...]` 를 순서대로 돌리면 된다.

    로컬(그리고 주입할 게 없는 원격)은 지금 그대로 `up -d` 한 방이다. 주입이 필요한 원격만
    create → inject… → start 로 쪼갠다 — 부팅에 필요한 파일이 컨테이너가 뜨기 전에 들어가야 하므로.

    is_dir_fn 은 테스트에서 파일시스템 없이 갈아끼우기 위한 것(기본 os.path.isdir)."""
    is_dir_fn = is_dir_fn or os.path.isdir
    svc = list(services)
    if not (getattr(target, "is_remote", False) and injections):
        return [("up", up_argv(stored, overlay, project_dir, project_name, svc, build=build))]
    plan = [("create", up_argv(stored, overlay, project_dir, project_name, svc,
                               build=build, no_start=True))]
    for inj in injections:
        plan.append(("inject", inject_argv(inj, project_name, project_dir,
                                           is_dir=is_dir_fn(injection_source_path(inj, project_dir)))))
    plan.append(("start", start_argv(stored, overlay, project_dir, project_name, svc)))
    return plan


def build_argv(stored, overlay, project_dir, project_name, services, no_cache=False):
    a = ["docker", "compose", "-f", stored]
    if overlay and os.path.exists(overlay) and os.path.getsize(overlay) > 0:
        a += ["-f", overlay]
    a += ["--project-directory", project_dir, "-p", project_name, "build"]
    if no_cache:
        a.append("--no-cache")
    return a + list(services)


def watchable_services(config: dict, requested: list[str]) -> list[str]:
    """Compose develop.watch가 선언된 요청 서비스만 결정적으로 반환한다."""
    services = config.get("services") if isinstance(config.get("services"), dict) else {}
    names = requested or list(services)
    out = []
    for name in names:
        service = services.get(name)
        develop = service.get("develop") if isinstance(service, dict) else None
        watch = develop.get("watch") if isinstance(develop, dict) else None
        if isinstance(watch, list) and watch:
            out.append(name)
    return sorted(set(out))


WATCH_ACTION_MIN = {
    "sync": (2, 22, 0),
    "rebuild": (2, 22, 0),
    "sync+restart": (2, 23, 0),
    "restart": (2, 32, 0),
    "sync+exec": (2, 32, 0),
}


def compose_version_tuple(value: str) -> tuple[int, int, int]:
    numbers = [int(part) for part in re.findall(r"\d+", value or "")[:3]]
    return tuple((numbers + [0, 0, 0])[:3])


def watch_version_errors(config: dict, selected: list[str], version: str) -> list[str]:
    current = compose_version_tuple(version)
    services = config.get("services") if isinstance(config.get("services"), dict) else {}
    errors = []
    for name in selected:
        service = services.get(name)
        develop = service.get("develop") if isinstance(service, dict) else None
        rules = develop.get("watch") if isinstance(develop, dict) else None
        for rule in rules if isinstance(rules, list) else []:
            if not isinstance(rule, dict):
                continue
            action = str(rule.get("action") or "")
            required = WATCH_ACTION_MIN.get(action)
            if action == "sync+exec" and "exec" in rule:
                required = max(required or (0, 0, 0), (2, 32, 2))
            if required and current < required:
                minimum = ".".join(str(part) for part in required)
                errors.append(
                    f"service '{name}' Watch action '{action}' requires Compose "
                    f"{minimum}+; current {version}"
                )
    return errors


def watch_argv(stored, overlay, project_dir, project_name, services):
    """기존 up과 같은 Compose model로 여러 service를 단일 watcher로 감시한다."""
    argv = ["docker", "compose", "-f", stored]
    if overlay and os.path.exists(overlay) and os.path.getsize(overlay) > 0:
        argv += ["-f", overlay]
    return argv + ["--project-directory", project_dir, "-p", project_name,
                   "watch", "--no-up", *services]


def label_argv(project_name, verb_args):
    """파일 없이 -p 라벨로 동작하는 lifecycle 명령 (down/stop/restart/ps/logs)."""
    return ["docker", "compose", "-p", project_name] + list(verb_args)


def docker_config_json(stored, project_dir, project_name, env, overlay=None) -> dict:
    """stored compose 완전 해석(상대→절대, ${VAR} 보간). env 가 보간에 쓰임(P1). 출력은 저장 안 함."""
    argv = ["docker", "compose", "-f", stored]
    if overlay and os.path.exists(overlay) and os.path.getsize(overlay) > 0:
        argv += ["-f", overlay]
    argv += ["--project-directory", project_dir, "-p", project_name,
             "config", "--format", "json"]
    out = subprocess.check_output(argv, text=True, env=env)
    return json.loads(out)


def _overlay_path(session_dir):
    return os.path.join(session_dir, "marina-overlay.yml")


def _write_invocation_overlay(session_dir, overlay_text):
    session = Path(session_dir)
    session.mkdir(parents=True, exist_ok=True)
    canonical = Path(_overlay_path(session_dir))
    if not overlay_text.strip():
        try:
            canonical.unlink()
        except FileNotFoundError:
            pass
        return None, None

    fd, invocation = tempfile.mkstemp(prefix="marina-overlay.", suffix=".yml", dir=str(session))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(overlay_text)
        fd = None
        canonical_fd, canonical_tmp = tempfile.mkstemp(
            prefix=canonical.name + ".", dir=str(session)
        )
        try:
            os.fchmod(canonical_fd, 0o600)
            with os.fdopen(canonical_fd, "w", encoding="utf-8") as handle:
                handle.write(overlay_text)
            canonical_fd = None
            os.replace(canonical_tmp, canonical)
        finally:
            if canonical_fd is not None:
                os.close(canonical_fd)
            try:
                os.unlink(canonical_tmp)
            except FileNotFoundError:
                pass
        return str(canonical), invocation
    except Exception:
        if fd is not None:
            os.close(fd)
        try:
            os.unlink(invocation)
        except FileNotFoundError:
            pass
        raise


def _env_with(overrides, session_dir=None, project_id=None):
    """compose 호출이 받을 env. 모든 호출(up/build/watch/config)이 여기서 나온다 = 초크포인트 1곳.

    session_dir 을 주면 그 워크트리의 런타임 타깃을 반영한다(원격이면 DOCKER_HOST). 로컬 타깃은 빈
    델타를 주므로 기존 호출과 완전히 같다. 명시 override(--env)가 타깃보다 우선한다 — 디버깅 탈출구."""
    env = dict(os.environ)
    if session_dir:
        env.update(load_runtime_target(session_dir, project_id=project_id).docker_env())
    for kv in overrides:
        k, _, v = kv.partition("=")
        if k:
            env[k] = v
    return env


def _lifecycle_env(session_dir, project_id=None):
    """stop/down/restart/status/logs 가 쓸 env. 원격이면 그 박스를 향한다.

    없으면 로컬 데몬을 보며 "그런 컨테이너 없다"고 한다 — 원격에 띄운 스택을 **정지조차 못 한다**.
    로컬 타깃은 빈 델타라 기존 호출과 완전히 같다."""
    env = dict(os.environ)
    if session_dir:
        env.update(load_runtime_target(session_dir, project_id=project_id).docker_env())
    return env


def _remote_target(a):
    """이 호출의 런타임 타깃이 원격이면 그 타깃, 로컬(또는 session_dir 없음)이면 None."""
    session_dir = getattr(a, "session_dir", None)
    if not session_dir:
        return None
    target = load_runtime_target(session_dir, project_id=getattr(a, "project_id", None))
    return target if getattr(target, "is_remote", False) else None


def _owner_verdict(a, env, project_name):
    """원격 타깃이면 박스에서 그 이름의 스택 주인을 확인한 결과(Verdict), 로컬이면 None(= 가드 없음, 조회도 없음).

    내 폴더(`--project-directory` 로 compose 에 넘기는 값)를 모르면 판정할 수 없다 — 모르면 건드리지 않는다."""
    if _remote_target(a) is None:
        return None
    project_dir = getattr(a, "project_dir", None)
    if not project_dir:
        return marina_remote_owner.Verdict(False, "unreachable", detail="--project-dir 없음 — 내 폴더를 몰라 비교할 수 없다")
    return marina_remote_owner.check(project_name, project_dir, env)


def _owner_guard(a, env, project_name, creating=False):
    """원격에서 컨테이너·볼륨·네트워크를 만들거나 바꾸거나 지우기 **전에** 부른다. None=진행, 정수=거부(안내는 stderr).

    남의 것이면 3, 확인 못 하면 4 — 아무것도 실행하지 않는다. `--owner-ok`(셸 앞단이 이미 확인) 면 다시 묻지 않는다.
    `creating`(up) 이고 컨테이너 0개인데 이 워크트리가 띄운 기록이 없으면, 같은 이름 볼륨이 박스에 있을 때 경고만 한다."""
    if getattr(a, "owner_ok", False):
        return None
    verdict = _owner_verdict(a, env, project_name)
    if verdict is None:
        return None
    if verdict.ok:
        if creating and verdict.reason == "none":
            target = _remote_target(a)
            if not marina_remote_owner.read_owned(a.session_dir, target.host, project_name) \
                    and marina_remote_owner.volume_exists(project_name, env):
                sys.stderr.write(marina_remote_owner.VOLUME_WARNING % project_name + "\n")
        return None
    sys.stderr.write(marina_remote_owner.message(project_name, verdict, getattr(a, "project_dir", "") or "") + "\n")
    return marina_remote_owner.exit_code(verdict)


def cmd_owner_check(a):
    """셸 앞단용 — 원격 쓰기 명령(start/restart/rebuild/stop…)이 prebuild·watch 갱신 같은 부수 작업을 하기 **전에** 한 번 확인한다.
    0=진행(로컬 포함), 3=남의 스택, 4=확인 불가. 안내는 stderr."""
    name = compose_project_name(a.project_id, a.session)
    env = _lifecycle_env(getattr(a, "session_dir", None), project_id=getattr(a, "project_id", None))
    return _owner_guard(a, env, name, creating=a.creating) or 0


def _show_ports(project_name, env=None):
    try:
        out = subprocess.check_output(label_argv(project_name, ["ps", "--format", "json"]), text=True, env=env)
    except subprocess.CalledProcessError:
        return
    ports = parse_ps_ports(out)
    if ports:
        print("ports (docker 자동할당):")
        for svc in sorted(ports):
            print("  " + svc + "=" + ",".join(str(p) for p in ports[svc]))


BUILD_INPUT_CAPTURE_TIMEOUT_SEC = 0.5
UNKNOWN_BUILD_INPUTS = {"version": 1, "status": "unknown"}


def _publish_build_input_handoff(payload):
    handoff = os.environ.get("MARINA_BUILD_INPUT_SNAPSHOT", "").strip()
    if handoff:
        try:
            write_build_input_snapshot(Path(handoff), payload)
        except OSError:
            pass


def _write_build_input_handoff(path, project_dir, config, requested, build_args, ignored_paths=None):
    try:
        home = Path(os.environ.get("MARINA_HOME") or (Path.home() / ".marina"))
        payload = build_input_snapshot(
            Path(project_dir), config, requested, build_args, load_build_input_key(home),
            ignored_paths=ignored_paths,
        )
    except Exception:
        payload = {"version": 1, "status": "unknown"}
    try:
        write_build_input_snapshot(Path(path), payload)
    except OSError:
        pass


def _capture_build_inputs(a, config, requested, build_args, publish_handoff=True):
    session_dir = Path(a.session_dir)
    private_path = ""
    fd = None
    try:
        session_dir.mkdir(parents=True, exist_ok=True)
        fd, private_path = tempfile.mkstemp(prefix=".build-input-capture.", dir=str(session_dir))
        os.fchmod(fd, 0o600)
        os.close(fd)
        fd = None
        os.unlink(private_path)
    except OSError:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if private_path:
            try:
                os.unlink(private_path)
            except OSError:
                pass
        payload = dict(UNKNOWN_BUILD_INPUTS)
        if publish_handoff:
            _publish_build_input_handoff(payload)
        return payload

    payload = dict(UNKNOWN_BUILD_INPUTS)
    try:
        try:
            pid = os.fork()
        except (AttributeError, OSError):
            pid = None
        if pid == 0:
            try:
                _write_build_input_handoff(
                    private_path, a.project_dir, config, requested, build_args,
                    ignored_paths=[session_dir],
                )
            finally:
                os._exit(0)
        if pid is not None:
            deadline = time.monotonic() + BUILD_INPUT_CAPTURE_TIMEOUT_SEC
            reaped = False
            status = 1
            try:
                while time.monotonic() < deadline:
                    try:
                        waited, status = os.waitpid(pid, os.WNOHANG)
                    except ChildProcessError:
                        reaped = True
                        status = 0 if Path(private_path).is_file() else 1
                        break
                    if waited == pid:
                        reaped = True
                        break
                    time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))
            finally:
                if not reaped:
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass
                    try:
                        waited, status = os.waitpid(pid, os.WNOHANG)
                        reaped = waited == pid
                    except (ChildProcessError, OSError):
                        pass
            if reaped and status == 0:
                payload = read_build_input_snapshot(Path(private_path))

        if publish_handoff:
            _publish_build_input_handoff(payload)
        return payload
    finally:
        try:
            os.unlink(private_path)
        except FileNotFoundError:
            pass


def _build_reason_text(reason):
    service = " ".join(str(reason.get("service") or "").split())
    label = " ".join(str(reason.get("label") or "build 입력").split())
    change = " ".join(str(reason.get("change") or "changed").split())
    subject = " ".join(value for value in (service, label) if value)
    return redact_text(f"{subject} {change}".strip())


def _rebuild_hint_for_reason(reason, build_services):
    service = " ".join(str(reason.get("service") or "").split())
    candidates = [service] if service else list(build_services)
    candidates = [item for item in candidates if item]
    if not candidates:
        return "marina rebuild --all"
    return "marina rebuild " + " ".join(f"--{item}" for item in candidates)


def _inspect_baseline_images(baseline, services):
    baseline_services = baseline.get("services") if isinstance(baseline, dict) else {}
    if not isinstance(baseline_services, dict):
        return {}
    identities = {}
    for service in services:
        inputs = baseline_services.get(service)
        image = inputs.get("image") if isinstance(inputs, dict) else None
        ref = image.get("ref") if isinstance(image, dict) else ""
        if not isinstance(ref, str) or not ref:
            continue
        image_id = _inspect_image_ref(ref)
        identities[service] = {"ref": ref, "id": image_id or "missing"}
    return identities


def _inspect_image_ref(ref):
    try:
        return subprocess.check_output(
            ["docker", "image", "inspect", "--format={{.Id}}", ref],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip().splitlines()[0]
    except (FileNotFoundError, IndexError, subprocess.CalledProcessError):
        return "missing"


def _verified_image_identities(identities):
    return {
        service: identity
        for service, identity in identities.items()
        if _inspect_image_ref(identity.get("ref") or "") == identity.get("id")
    }


def _compose_image_identities(stored, overlay, project_dir, project_name, services, env):
    base = ["docker", "compose", "-f", stored]
    if overlay and os.path.exists(overlay) and os.path.getsize(overlay) > 0:
        base += ["-f", overlay]
    base += ["--project-directory", project_dir, "-p", project_name]
    identities = {}
    for service in services:
        try:
            output = subprocess.check_output(
                base + ["images", "--format", "json", service],
                text=True,
                stderr=subprocess.DEVNULL,
                env=env,
            ).strip()
            rows = _json_rows(output)
        except (FileNotFoundError, json.JSONDecodeError, subprocess.CalledProcessError):
            continue
        row = next((item for item in rows if isinstance(item, dict) and item.get("ID")), None)
        if not row:
            continue
        repository = str(row.get("Repository") or "")
        tag = str(row.get("Tag") or "")
        if not repository or repository == "<none>":
            continue
        ref = repository if not tag or tag == "<none>" else f"{repository}:{tag}"
        identities[service] = {"ref": ref, "id": str(row["ID"])}
    return identities


@contextmanager
def _build_service_locks(session_dir, services):
    lock_dir = Path(session_dir) / ".build-locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    handles = []
    try:
        for service in sorted(set(services)):
            key = hashlib.sha256(service.encode("utf-8")).hexdigest()[:20]
            path = lock_dir / f"{key}.lock"
            fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
            os.chmod(path, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            handles.append(fd)
        yield
    finally:
        for fd in reversed(handles):
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


class ComposeWatchLockError(RuntimeError):
    pass


def _process_stamp(pid):
    try:
        stamp = subprocess.check_output(
            ["ps", "-p", str(pid), "-o", "lstart="],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except (FileNotFoundError, subprocess.CalledProcessError):
        return ""
    return " ".join(stamp.split())


def _process_running(pid):
    try:
        status = subprocess.check_output(
            ["ps", "-p", str(pid), "-o", "stat="],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (FileNotFoundError, subprocess.CalledProcessError):
        return False
    return bool(status) and not status.startswith("Z")


def _process_command(pid):
    try:
        return subprocess.check_output(
            ["ps", "-p", str(pid), "-o", "command="],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (FileNotFoundError, subprocess.CalledProcessError):
        return ""


def _process_group(pid):
    try:
        return int(subprocess.check_output(
            ["ps", "-p", str(pid), "-o", "pgid="],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip())
    except (FileNotFoundError, ValueError, subprocess.CalledProcessError):
        return 0


def _watch_process_owned(pid, recorded_stamp, project_dir):
    if not recorded_stamp or _process_stamp(pid) != recorded_stamp:
        return False
    if _process_group(pid) != pid:
        return False
    command = _process_command(pid)
    return (
        ("--project-dir" in command or "--project-directory" in command)
        and str(project_dir) in command
        and (
            "marina-compose.py watch" in command
            or ("docker" in command and "watch --no-up" in command)
        )
    )


def _watch_lock_owner(lock):
    try:
        if lock.is_symlink():
            return int(os.readlink(lock))
        return int((lock / "owner").read_text(encoding="ascii").strip())
    except (FileNotFoundError, NotADirectoryError, OSError, ValueError):
        return 0


def _remove_watch_lock(lock):
    if lock.is_symlink() or lock.is_file():
        lock.unlink()
        return
    try:
        (lock / "owner").unlink()
    except FileNotFoundError:
        pass
    lock.rmdir()


@contextmanager
def _compose_watch_lock(session_dir):
    lock = Path(session_dir) / "compose.watch.lock"
    owner = os.getpid()
    deadline = time.monotonic() + 5.0
    while True:
        try:
            os.symlink(str(owner), lock)
            break
        except FileExistsError:
            current_owner = _watch_lock_owner(lock)
            if not current_owner or not _process_running(current_owner):
                try:
                    _remove_watch_lock(lock)
                except OSError:
                    pass
                continue
            if time.monotonic() >= deadline:
                raise ComposeWatchLockError(f"Compose Watch lock timeout: {lock}")
            time.sleep(0.05)
    try:
        yield
    finally:
        if _watch_lock_owner(lock) == owner:
            try:
                _remove_watch_lock(lock)
            except OSError:
                pass


def _stop_compose_watch_for_build(session_dir, project_dir):
    pid_file = Path(session_dir) / "compose.watch.pid"
    try:
        lines = pid_file.read_text(encoding="utf-8").splitlines()
        pid = int(lines[0])
        recorded_stamp = " ".join(lines[1].split()) if len(lines) > 1 else ""
    except (FileNotFoundError, IndexError, ValueError):
        pid = 0
        recorded_stamp = ""
    if pid and _watch_process_owned(pid, recorded_stamp, project_dir):
        try:
            os.killpg(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        stop_deadline = time.monotonic() + 3.0
        while _process_running(pid) and time.monotonic() < stop_deadline:
            time.sleep(0.1)
        if _process_running(pid):
            try:
                os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            kill_deadline = time.monotonic() + 1.0
            while _process_running(pid) and time.monotonic() < kill_deadline:
                time.sleep(0.05)
        if _process_running(pid):
            raise ComposeWatchLockError(
                f"Compose Watch process did not stop: {pid}"
            )
    try:
        pid_file.unlink()
    except FileNotFoundError:
        pass


@contextmanager
def _build_state_lock(session_dir):
    session = Path(session_dir)
    session.mkdir(parents=True, exist_ok=True)
    path = session / ".compose-build-state.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.chmod(path, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield session / ".compose-build-active"
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _active_build_tokens(active_dir):
    active_dir.mkdir(parents=True, exist_ok=True)
    active = []
    for token in active_dir.iterdir():
        if not token.is_file():
            continue
        try:
            lines = token.read_text(encoding="ascii").splitlines()
            pid = int(lines[0])
            stamp = " ".join(lines[1].split())
        except (IndexError, OSError, ValueError):
            pid = 0
            stamp = ""
        if pid and stamp and _process_stamp(pid) == stamp:
            active.append(token)
        else:
            try:
                token.unlink()
            except FileNotFoundError:
                pass
    return active


def _has_active_builds(session_dir):
    with _build_state_lock(session_dir) as active_dir:
        return bool(_active_build_tokens(active_dir))


@contextmanager
def _effective_build_slot(session_dir, enabled, project_dir):
    if not enabled:
        yield
        return

    token_path = None
    try:
        with _compose_watch_lock(session_dir):
            with _build_state_lock(session_dir) as active_dir:
                first = not _active_build_tokens(active_dir)
                fd, token_name = tempfile.mkstemp(prefix=f"{os.getpid()}.", dir=str(active_dir))
                token_path = Path(token_name)
                try:
                    os.fchmod(fd, 0o600)
                    stamp = _process_stamp(os.getpid())
                    if not stamp:
                        raise ComposeWatchLockError("active build process stamp unavailable")
                    os.write(fd, f"{os.getpid()}\n{stamp}\n".encode("ascii"))
                finally:
                    os.close(fd)
                if first:
                    _stop_compose_watch_for_build(session_dir, project_dir)
        yield
    finally:
        if token_path is not None:
            with _build_state_lock(session_dir) as active_dir:
                try:
                    token_path.unlink()
                except FileNotFoundError:
                    pass
                _active_build_tokens(active_dir)


def _stored_services(stored, project_dir):
    """보관 compose 의 서비스 이름들 — 못 읽으면 None(서비스명 검사를 건너뛴다)."""
    if not stored:
        return None
    argv = ["docker", "compose", "-f", stored] + (["--project-directory", project_dir] if project_dir else []) + ["config", "--services"]
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return set(out.stdout.split()) if out.returncode == 0 else None


def cmd_forward(a):
    """marina forward [<포트> <타겟>|<포트> --reset] — 이 워크트리만 엮기를 다르게. 다음 start 부터 적용."""
    if not a.port:
        own = session_forward(a.session_dir)
        if not own:
            print("이 워크트리는 프로젝트 기본 엮기를 따릅니다(덮어쓰기 없음).")
        for p, t in sorted(own.items(), key=lambda x: int(x[0])):
            print(f"localhost:{p} → {t}")
        return 0
    port = _port_key(a.port)
    if port is None:
        sys.stderr.write(f"error: 포트는 1~65535 숫자: {a.port!r}\n")
        return 2
    a.port = port
    if a.reset and a.target:
        sys.stderr.write("error: 타겟과 --reset 은 같이 못 씁니다\n")
        return 2
    if a.reset:
        set_session_forward(a.session_dir, a.port, None)
        print(f"forward: localhost:{a.port} → 프로젝트 기본으로 (다음 start 부터)")
        return 0
    if not a.target:
        sys.stderr.write("error: 타겟이 필요합니다 — host · 서비스명 · 호스트:포트, 또는 --reset\n")
        return 2
    err = forward_target_error(a.target, _stored_services(a.stored, a.project_dir))
    if err:
        sys.stderr.write(f"error: {err}\n")
        return 2
    set_session_forward(a.session_dir, a.port, a.target)
    print(f"forward: 이 워크트리 localhost:{a.port} → {a.target} (다음 start 부터 — 실행 중이면 marina restart)")
    return 0


def cmd_build_active(a):
    return 0 if _has_active_builds(a.session_dir) else 1


def _run_up_locked(a, env, name, config, xm, overlay_text, overlay_conn, build_args):
    grouped, _ = start_group_requested(
        xm, list(a.service or []), config.get("services") or {}
    )
    requested, skipped, unknown_auto = resolved_start_targets(
        config, xm, list(a.service or [])
    )
    if unknown_auto:
        sys.stderr.write(f"warning: x-marina.startGroup 의 미정의 서비스 무시: {', '.join(unknown_auto)}\n")
    if grouped and not a.service:
        print("startGroup: 시작 그룹만 기동 — " + ", ".join(requested) + " (그 외는 대시보드/CLI 에서 개별 시작)")
    for service, why in skipped.items():
        sys.stderr.write(f"skip: 서비스 '{service}' 건너뜀 — {why}. 나머지는 기동합니다.\n")
    if not requested:
        sys.stderr.write("error: 기동 가능한 서비스가 없습니다 — build 서비스의 Dockerfile 이 모두 없습니다.\n")
        return 2

    svc_cfg = config.get("services") or {}
    build_services = [
        service for service in requested
        if isinstance((svc_cfg.get(service) or {}).get("build"), dict)
    ]
    with _build_service_locks(a.session_dir, build_services):
        _canonical_overlay, overlay = _write_invocation_overlay(a.session_dir, overlay_text)
        try:
            forward = overlay_conn.get("forward") or {}
            sidecars = [
                f"{service}-bind"
                for service in requested
                if (svc_cfg.get(service) or {}).get("build")
                and _forward_for_service(
                    forward, service, _served_ports(svc_cfg.get(service) or {})
                )
            ]
            current_inputs = _capture_build_inputs(a, config, requested, build_args)
            baseline_path = Path(a.session_dir) / "build-baseline.json"
            baseline = read_build_baseline(baseline_path)
            decision_inputs = attach_image_identities(
                current_inputs,
                _inspect_baseline_images(baseline, current_inputs.get("services") or {}),
            )
            clean_build = bool(getattr(a, "clean_build", False))
            explicit_build = bool(a.build or clean_build)
            needs_rebuild, build_reasons = build_decision(
                decision_inputs,
                baseline,
                explicit=explicit_build,
            )
            effective_build = explicit_build
            if current_inputs.get("status") != "ok":
                if effective_build:
                    sys.stderr.write("warning: build 입력을 확인하지 못했습니다; Rebuild는 계속하지만 baseline은 갱신하지 않습니다.\n")
                else:
                    sys.stderr.write("warning: build 입력을 확인하지 못해 기존 이미지로 시작합니다; 문제가 있으면 Rebuild를 실행하세요.\n")
            elif needs_rebuild and not a.build:
                for reason in build_reasons:
                    print(
                        "stale image: "
                        + _build_reason_text(reason)
                        + "; run `"
                        + _rebuild_hint_for_reason(reason, build_services)
                        + "`"
                    )
            # ⑦ 원격이면 기동이 create → inject → start 로 쪼개진다(부팅 전에 파일이 들어가야 함).
            # 로컬은 plan 이 항상 단일 up 이라 기존 동작과 동일하다.
            _target = load_runtime_target(a.session_dir, project_id=getattr(a, "project_id", None))
            plan = startup_plan(
                _target, injection_plan_for(config, _target, services=requested + sidecars),
                a.stored, overlay, a.project_dir, name, requested + sidecars,
                build=effective_build,
            )
            for _kind, _argv in plan:
                print("inject: " + _argv.describe() if isinstance(_argv, TarInject)
                      else "compose: " + " ".join(_argv))
            try:
                with _effective_build_slot(
                    a.session_dir, effective_build, a.project_dir
                ):
                    if clean_build:
                        remove_build_baseline_services(baseline_path, build_services)
                    rc = 0
                    if clean_build and build_services:
                        clean_argv = build_argv(
                            a.stored, overlay, a.project_dir, name,
                            build_services, no_cache=True,
                        )
                        print("compose: " + " ".join(clean_argv))
                        rc = subprocess.call(clean_argv, env=env)
                    if rc == 0:
                        # 한 단계라도 실패하면 뒤를 돌리지 않는다(주입 실패면 Created 컨테이너도 치운다)
                        rc = execute_plan(plan, cleanup_argv(
                            a.stored, overlay, a.project_dir, name, requested + sidecars), env)
                        if rc == 0:
                            # 포트를 개발자 맥으로 되돌린다 — 없으면 박스에 떠도 브라우저로 못 연다.
                            start_remote_tunnel(a.session_dir, _target, name, env)
                    if rc == 0 and effective_build and current_inputs.get("status") == "ok":
                        try:
                            post_inputs = _capture_build_inputs(
                                a, config, requested, build_args,
                                publish_handoff=False,
                            )
                            identities = _compose_image_identities(
                                a.stored, overlay, a.project_dir, name,
                                current_inputs.get("services") or {}, env,
                            )
                            verified = _verified_image_identities(identities)
                            expected_services = set(current_inputs.get("services") or {})
                            if post_inputs == current_inputs and expected_services == set(verified):
                                merge_build_baseline(
                                    baseline_path,
                                    attach_image_identities(post_inputs, verified),
                                )
                            else:
                                sys.stderr.write(
                                    "warning: build 중 입력 또는 image ID가 바뀌어 baseline을 갱신하지 않습니다; "
                                    "다음 Start에서 다시 Rebuild 안내를 표시합니다.\n"
                                )
                        except OSError as exc:
                            sys.stderr.write(f"warning: build baseline 저장 실패; 다음 Start에서 다시 확인합니다: {exc}\n")
            except ComposeWatchLockError as exc:
                sys.stderr.write(f"error: {exc}; build를 시작하지 않습니다.\n")
                return 2
            if rc == 0:
                summary = _forward_summary(_applied_forward(svc_cfg, requested, forward))
                if summary:
                    print(summary)
                _show_ports(name, env=env)
            return rc
        finally:
            if overlay:
                try:
                    os.unlink(overlay)
                except FileNotFoundError:
                    pass


def cmd_up(a):
    env = _env_with(a.env, session_dir=a.session_dir, project_id=getattr(a, "project_id", None))               # P1: env first (+런타임 타깃)
    name = compose_project_name(a.project_id, a.session)
    _denied = _owner_guard(a, env, name, creating=True)            # 원격: 남의 스택 위에 만들지(재생성·파일 주입) 않는다
    if _denied is not None:
        return _denied
    try:
        config = docker_config_json(a.stored, a.project_dir, name, env)  # 비밀번호 in-memory only, 저장 안 함
    except FileNotFoundError:
        sys.stderr.write("error: docker 미설치 — compose-kind 는 Docker 필요.\n")
        return 2
    except subprocess.CalledProcessError:                          # 잘못된 YAML/include 미해석 → traceback 대신 깔끔한 에러(코덱스 감사 #3)
        sys.stderr.write("error: docker compose config 실패 — compose/include YAML 을 확인하세요 (위 docker 메시지 참고).\n")
        return 2
    except json.JSONDecodeError as e:
        sys.stderr.write(f"error: compose config 출력 파싱 실패: {e}\n")
        return 2
    errors, warnings = isolation_breakers(config)                   # P5
    for w in warnings:
        sys.stderr.write(f"warning: {w}\n")
    if errors:
        for e in errors:
            sys.stderr.write(f"error: {e}\n")
        return 2
    conn: dict = {}                                                 # 엮기 선언(backing.json): host 타겟 등 명시 forward
    conn_path = getattr(a, "connectivity", None)
    if conn_path and os.path.exists(conn_path):
        try:
            conn = json.load(open(conn_path, encoding="utf-8"))
        except (ValueError, OSError) as e:
            sys.stderr.write(f"warning: connectivity({conn_path}) 읽기 실패 — 엮기 선언 건너뜀: {e}\n")
            conn = {}
    if any((_sc or {}).get("endpoints") for _sc in (conn.get("services") or {}).values()):   # 옛 service-redirect 잔재 — 무시되니 안내(코덱스 리뷰: silent 회피)
        sys.stderr.write("warning: backing.json 의 옛 service-redirect endpoints 는 이제 무시됩니다(엮기로 일원화). "
                         "host 타겟(redis/db 등)은 x-marina.forward 로 선언하세요 — 서비스↔서비스는 자동.\n")
    if any((_sc or {}).get("hostForward") for _sc in (conn.get("services") or {}).values()):   # 서비스별 hostForward — 조용한 무시 금지
        sys.stderr.write("warning: services.*.hostForward 는 지원되지 않습니다 — top-level forward 또는 x-marina.forward 로 선언하세요.\n")
    xm = xmarina_for_stored(a.stored)                                # x-marina 가 forward/prebuild/gateway 의 새 SoT — backing.json(레거시) 위에 우선
    try:
        forward = effective_forward(conn, xm, config, a.session_dir)
        _own = session_forward(a.session_dir)
        if _own:                                                   # 이 워크트리만 다르게 엮였다 — 조용히 다른 데 붙지 않게 알린다
            sys.stderr.write("notice: 이 워크트리 엮기 덮어쓰기 — "
                             + ", ".join(f"{p}→{t}" for p, t in sorted(_own.items(), key=lambda x: int(x[0]))) + " (되돌리기: marina forward <포트> --reset)\n")
        _xm_all = {**_legacy_host_forward(xm), **_normalize_forward(xm)}
        _conn_all = {**_legacy_host_forward(conn), **_normalize_forward(conn)}
        if any(forward.get(p) == t and _xm_all.get(p) != t for p, t in _conn_all.items()):   # backing.json 이 실효 소스일 때만 — 이전 완료 사용자에게 영구 반복 안 함(셀프 리뷰)
            sys.stderr.write("notice: 엮기 선언을 backing.json 에서 읽었습니다 — x-marina.forward 로 compose 파일 하나에 모으는 걸 권장합니다.\n")
        overlay_conn = {"forward": forward}
        gw_gateway = xm.get("gateway") or {}                          # ⑥ expose(fe→be 브라우저 배선) → environment 주입
        exp_env = {}
        if gw_gateway.get("expose"):
            gw_mod = _gw_module()
            gwport = _gateway_port_for_up()
            # 대표 판정 후보 = published(ports 선언) 서비스만 — 게이트웨이 라우팅 대상과 동일 집합.
            # 전 서비스를 후보로 넣으면 미퍼블리시 서비스(db 등)가 대표로 뽑혀 주입 URL 이
            # 라우팅 없는 도메인을 가리킬 수 있다(코덱스 P2). 순서 무관: _effective_primary 폴백이 이름 정렬.
            snap_services = [{"service": k, "port": "1", "running": True}
                             for k, sv in (config.get("services") or {}).items() if (sv or {}).get("ports")]
            exp_env = resolve_expose_env(gw_gateway.get("expose") or {}, a.session, a.project_id, gwport,
                                         snap_services, gw_mod, primary=str(gw_gateway.get("primary") or ""))
        build_args = _parse_build_args(getattr(a, "build_arg", []))
        _up_target = load_runtime_target(a.session_dir, project_id=getattr(a, "project_id", None))
        overlay_text = build_overlay(config, build_args=build_args,
                                     connectivity=overlay_conn, expose_env=exp_env,
                                     target=_up_target,
                                     extra_labels=e2e_extra_labels())               # P2/P3/P4 + build args + 엮기 + expose + ⑦ 런타임 타깃 + ⑧ e2e 라벨
        _hw = host_forward_warning(overlay_conn, _up_target)   # host 엮기는 원격에서 가리키는 기계가 바뀐다
        if _hw:
            sys.stderr.write(_hw + "\n")
    except ValueError as e:
        sys.stderr.write(f"error: {e}\n")
        return 2
    # 박스가 꺼져 맥으로 띄우면 내릴 때까지 맥 고정 — 기동 전에 남긴다: 일부만 떠도 맥 컨테이너를 놓치지 않게(리뷰 I6)
    _rt.pin_local(a.session_dir, _up_target)
    rc = _run_up_locked(
        a, env, name, config, xm, overlay_text, overlay_conn, build_args,
    )
    if rc == 0 and _up_target.is_remote:               # 이 워크트리가 그 박스에 띄웠다는 기록 — 컨테이너 0개일 때 회수가 주인을 가린다
        try:
            marina_remote_owner.write_owned(a.session_dir, _up_target.host, name)
        except OSError as exc:
            sys.stderr.write(f"warning: 박스 소유 기록을 남기지 못했습니다({exc}) — 워크트리 삭제 때 이미지·볼륨 회수를 건너뛸 수 있습니다\n")
    return rc


def cmd_prebuild_run(a):
    env = _env_with(a.env)
    name = compose_project_name(a.project_id, a.session)
    try:
        config = docker_config_json(a.stored, a.project_dir, name, env)
    except FileNotFoundError:
        sys.stderr.write("error: docker 미설치 — prebuild 대상을 해석할 수 없습니다.\n")
        return 2
    except subprocess.CalledProcessError:
        sys.stderr.write("error: docker compose config 실패 — prebuild 대상을 해석할 수 없습니다.\n")
        return 2
    except json.JSONDecodeError as exc:
        sys.stderr.write(f"error: compose config 출력 파싱 실패: {exc}\n")
        return 2

    xm = xmarina_for_stored(a.stored)
    targets, _, unknown = resolved_start_targets(config, xm, list(a.service or []))
    if unknown:
        sys.stderr.write(
            "warning: x-marina.startGroup 의 미정의 서비스 무시: "
            + ", ".join(unknown)
            + "\n"
        )
    version_errors = watch_version_errors(config, targets, a.compose_version)
    if version_errors:
        for error in version_errors:
            sys.stderr.write(f"error: {error}\n")
        return 2
    raw = xm.get("prebuild")
    if not raw and a.legacy_prebuild and os.path.isfile(a.legacy_prebuild):
        try:
            with open(a.legacy_prebuild, encoding="utf-8") as handle:
                raw = json.load(handle)
        except (OSError, ValueError) as exc:
            sys.stderr.write(f"error: legacy prebuild 설정 읽기 실패: {exc}\n")
            return 2
    try:
        jobs = marina_prebuild.plan_prebuild_jobs(
            raw, config, targets, Path(a.project_dir)
        )
    except marina_prebuild.PrebuildConfigError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2
    return marina_prebuild.run_prebuild_jobs(jobs, Path(a.project_dir), env)


def cmd_watchable(a):
    env = _env_with(a.env, session_dir=getattr(a, 'session_dir', None), project_id=getattr(a, 'project_id', None))
    name = compose_project_name(a.project_id, a.session)
    try:
        session_dir = getattr(a, "session_dir", None)
        overlay = _overlay_path(session_dir) if session_dir else None
        config = docker_config_json(a.stored, a.project_dir, name, env, overlay)
    except (FileNotFoundError, subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"error: Compose Watch 서비스 판정 실패: {exc}\n")
        return 2
    services = watchable_services(config, list(a.service or []))
    if getattr(a, "with_signature", False):
        payload = json.dumps(
            {"config": config, "services": services},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        print("@signature:" + hashlib.sha256(payload.encode("utf-8")).hexdigest())
    for service in services:
        print(service)
    return 0


def cmd_watch(a):
    env = _env_with(a.env, session_dir=getattr(a, 'session_dir', None), project_id=getattr(a, 'project_id', None))
    name = compose_project_name(a.project_id, a.session)
    _denied = _owner_guard(a, env, name)      # 남의 스택에 내 watcher 를 붙이지 않는다(sync·rebuild 가 그쪽 컨테이너를 바꾼다)
    if _denied is not None:
        return _denied
    argv = watch_argv(a.stored, _overlay_path(a.session_dir), a.project_dir, name, a.service)
    print("compose watch: " + " ".join(argv), flush=True)
    import marina_watch_guard
    if marina_watch_guard.enabled(env):       # 원격: 멈춘 업로드가 컨테이너를 잠그면 다시 띄운다(2026-12-06 a2-1)
        try:
            return marina_watch_guard.run(argv, env, name, list(a.service or []))
        except FileNotFoundError:
            sys.stderr.write("error: docker 미설치 — Compose Watch를 시작할 수 없습니다.\n")
            return 2
    try:
        os.execvpe(argv[0], argv, env)
    except FileNotFoundError:
        sys.stderr.write("error: docker 미설치 — Compose Watch를 시작할 수 없습니다.\n")
        return 2


def cmd_down(a):  # 전체 teardown (stop --all). --volumes 요청 시 compose named volume 도 제거
    name = compose_project_name(a.project_id, a.session)
    env = _lifecycle_env(getattr(a, "session_dir", None), project_id=getattr(a, "project_id", None))
    _denied = _owner_guard(a, env, name)
    if _denied is not None:
        return _denied
    _sd = getattr(a, "session_dir", None)
    _t = load_runtime_target(_sd, project_id=getattr(a, "project_id", None)) if _sd else None
    if _t is not None and getattr(_t, "fallback_from", None) and _rt._pinned_from(_sd) != _t.fallback_from \
            and marina_remote_owner.read_owned(_sd, _t.fallback_from, name):
        # 스택은 박스에 있는데 박스가 안 닿는다 — 맥에서 down 하고 '내렸다'고 하면 안 된다(리뷰 I4)
        sys.stderr.write(f"error: 이 워크트리 스택은 {_t.fallback_from} 에 떠 있는데 지금 닿지 않는다 — 박스가 켜지면 다시 내려 줘\n")
        return 4
    _stop_remote_tunnel(_sd)     # 내려가면 터널도 같이 걷는다
    verb = ["down", "--remove-orphans"] + (["--volumes"] if getattr(a, "volumes", False) else [])
    rc = subprocess.call(label_argv(name, verb), env=env)  # P7/P8
    if rc == 0:
        _rt.unpin_local(getattr(a, "session_dir", None))   # 다 내렸으니 다음 기동은 다시 설정대로(원격)
    return rc


def cmd_stop(a):  # 선택 서비스만 정지 — 컨테이너 유지
    name = compose_project_name(a.project_id, a.session)
    env = _lifecycle_env(getattr(a, "session_dir", None), project_id=getattr(a, "project_id", None))
    _denied = _owner_guard(a, env, name)
    if _denied is not None:
        return _denied
    if not a.service:                                        # 전체 정지면 터널도 걷는다
        _stop_remote_tunnel(getattr(a, "session_dir", None))
    return subprocess.call(label_argv(name, ["stop", *a.service]), env=env)  # P7


def cmd_restart(a):  # 선택 서비스만 재시작 (quick bounce, config 재해석 안 함)
    name = compose_project_name(a.project_id, a.session)
    env = _lifecycle_env(getattr(a, "session_dir", None), project_id=getattr(a, "project_id", None))
    _denied = _owner_guard(a, env, name)
    if _denied is not None:
        return _denied
    return subprocess.call(label_argv(name, ["restart", *a.service]), env=env)   # P7


def cmd_status(a):
    name = compose_project_name(a.project_id, a.session)
    env = _lifecycle_env(getattr(a, "session_dir", None), project_id=getattr(a, "project_id", None))
    _verdict = _owner_verdict(a, env, name) if getattr(a, "project_dir", None) else None   # 조회 전용 — 막지 않고 알리기만(stderr: stdout 은 파싱된다)
    if _verdict is not None and _verdict.reason == "foreign":
        sys.stderr.write(marina_remote_owner.status_warning(name, _verdict) + "\n")
    try:
        out = subprocess.check_output(label_argv(name, ["ps", "--format", "json"]), text=True, env=env)
    except subprocess.CalledProcessError:
        print("(not running)")
        return 0
    for svc, ports in sorted(parse_ps_ports(out).items()):
        print(svc + "=" + ",".join(str(p) for p in ports))
    if a.ports_only:
        return 0
    return subprocess.call(label_argv(name, ["ps"]), env=env)      # 사람용 표


def cmd_logs(a):
    name = compose_project_name(a.project_id, a.session)
    # 터미널이 아니면(에이전트의 'marina logs web | rg …') 따라가지 않는다 — 안 끝나고 며칠씩 남아 원격 접속까지 붙들었다(2026-10-30)
    follow = not a.no_follow and sys.stdout.isatty()
    verb = ["logs"] + (["-f"] if follow else ([] if a.no_follow else ["--tail=500"])) + list(a.service)
    return subprocess.call(label_argv(name, verb),
                           env=_lifecycle_env(getattr(a, "session_dir", None), project_id=getattr(a, "project_id", None)))   # P7


# ---- test hooks (stdin) ----

def cmd_name(a):
    print(compose_project_name(a.project_id, a.session))
    return 0


def cmd_overlay(a):  # stdin = config json → overlay text
    try:
        print(build_overlay(json.load(sys.stdin)), end="")
    except ValueError as e:
        sys.stderr.write(f"error: {e}\n")
        return 2
    return 0


def cmd_psports(a):  # stdin = ps json → {service:[ports]}
    print(json.dumps(parse_ps_ports(sys.stdin.read())))
    return 0


def cmd_xmarina(a):  # 보관 compose 의 x-marina(또는 그 안 --key) 를 JSON 으로 — bash 소비처(prebuild 등)용
    xm = xmarina_for_stored(a.stored)
    out = xm.get(a.key) if a.key else xm
    print(json.dumps(out if out is not None else {}))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="marina-compose")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def name_args(p):
        p.add_argument("--project-id", required=True)
        p.add_argument("--session", required=True)

    p = sub.add_parser("name"); name_args(p); p.set_defaults(fn=cmd_name)
    p = sub.add_parser("overlay"); p.set_defaults(fn=cmd_overlay)
    p = sub.add_parser("psports"); p.set_defaults(fn=cmd_psports)
    p = sub.add_parser("xmarina"); p.add_argument("--stored", required=True); p.add_argument("--key"); p.set_defaults(fn=cmd_xmarina)
    p = sub.add_parser("up"); name_args(p); p.add_argument("--stored", required=True); p.add_argument("--project-dir", required=True); p.add_argument("--session-dir", required=True); p.add_argument("--service", action="append", default=[]); p.add_argument("--env", action="append", default=[]); p.add_argument("--build-arg", action="append", default=[], dest="build_arg"); p.add_argument("--connectivity"); p.add_argument("--build", action="store_true"); p.add_argument("--clean-build", action="store_true"); p.add_argument("--owner-ok", action="store_true"); p.set_defaults(fn=cmd_up)
    p = sub.add_parser("prebuild-run"); name_args(p); p.add_argument("--stored", required=True); p.add_argument("--project-dir", required=True); p.add_argument("--service", action="append", default=[]); p.add_argument("--env", action="append", default=[]); p.add_argument("--legacy-prebuild"); p.add_argument("--compose-version", required=True); p.set_defaults(fn=cmd_prebuild_run)
    p = sub.add_parser("watchable"); name_args(p); p.add_argument("--stored", required=True); p.add_argument("--project-dir", required=True); p.add_argument("--session-dir"); p.add_argument("--with-signature", action="store_true"); p.add_argument("--service", action="append", default=[]); p.add_argument("--env", action="append", default=[]); p.set_defaults(fn=cmd_watchable)
    p = sub.add_parser("watch"); name_args(p); p.add_argument("--stored", required=True); p.add_argument("--project-dir", required=True); p.add_argument("--session-dir", required=True); p.add_argument("--service", action="append", required=True); p.add_argument("--env", action="append", default=[]); p.set_defaults(fn=cmd_watch)
    p = sub.add_parser("forward"); p.add_argument("--session-dir", required=True); p.add_argument("--stored"); p.add_argument("--project-dir"); p.add_argument("port", nargs="?"); p.add_argument("target", nargs="?"); p.add_argument("--reset", action="store_true"); p.set_defaults(fn=cmd_forward)
    p = sub.add_parser("build-active"); p.add_argument("--session-dir", required=True); p.set_defaults(fn=cmd_build_active)
    p = sub.add_parser("down"); name_args(p); p.add_argument("--session-dir"); p.add_argument("--project-dir"); p.add_argument("--owner-ok", action="store_true"); p.add_argument("--volumes", action="store_true"); p.set_defaults(fn=cmd_down)
    p = sub.add_parser("stop"); name_args(p); p.add_argument("--session-dir"); p.add_argument("--project-dir"); p.add_argument("--owner-ok", action="store_true"); p.add_argument("--service", action="append", default=[]); p.set_defaults(fn=cmd_stop)
    p = sub.add_parser("restart"); name_args(p); p.add_argument("--session-dir"); p.add_argument("--project-dir"); p.add_argument("--owner-ok", action="store_true"); p.add_argument("--service", action="append", default=[]); p.set_defaults(fn=cmd_restart)
    p = sub.add_parser("owner-check"); name_args(p); p.add_argument("--session-dir", required=True); p.add_argument("--project-dir", required=True); p.add_argument("--creating", action="store_true"); p.set_defaults(fn=cmd_owner_check)
    p = sub.add_parser("status"); name_args(p); p.add_argument("--session-dir"); p.add_argument("--project-dir"); p.add_argument("--ports-only", action="store_true"); p.set_defaults(fn=cmd_status)
    p = sub.add_parser("logs"); name_args(p); p.add_argument("--session-dir"); p.add_argument("--service", action="append", default=[]); p.add_argument("--no-follow", action="store_true"); p.set_defaults(fn=cmd_logs)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
