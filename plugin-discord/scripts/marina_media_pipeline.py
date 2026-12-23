"""로컬 모델 방의 고정 미디어 작업. 금고 토큰은 격리한 자식 클라이언트만 받는다."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import urllib.parse
import uuid

BASE = "https://lab.ppojji.chat"
VAULT_ITEM = "lab.ppojji.chat 젬마 파이프라인 에이전트 키 (20261223)"
VAULT_RUN = Path.home() / "IdeaProjects/sumin/shared/bin/vault-run"
MAX_JSON = 1024 * 1024
MAX_UPLOAD = 20 * 1024 * 1024
MAX_DOWNLOAD = 50 * 1024 * 1024
MAX_LORA_UPLOAD = 4 * 1024 ** 3

# 경로·메서드·본문 칸은 호스트 코드만 정한다. 소유권과 정책은 서버가 검사한다.
READS = {"usage": "/api/usage", "status": "/api/status", "api": "/api", "schema": "/openapi.json", "tags": "/api/tags",
         "characters": "/api/characters", "concepts": "/api/concepts", "recipes": "/api/recipes",
         "models": "/api/base-models", "loras": "/api/loras", "poses": "/api/poses",
         "history": "/api/history", "history_compare": "/api/history/compare", "queue": "/api/queue",
         "runs": "/api/runs", "run": "/api/runs/{id}", "run_draft": "/api/runs/{id}/draft",
         "run_attempts": "/api/runs/{id}/attempts", "batch": "/api/batches/{id}",
         "run_wait": "/api/runs/{id}/wait?timeout=25", "batch_wait": "/api/batches/{id}/wait?timeout=25",
         "ref": "/api/refs/{id}", "item_actions": "/api/run-items/{id}/actions",
         "character_sheet_options": "/api/characters/{id}/sheet-options",
         "recipe_pace": "/api/recipes/{id}/pace", "model_pace": "/api/base-models/{id}/pace",
         "events": "/api/events", "trainings": "/api/trainings", "training_status": "/api/trainings/{id}"}
TRAIN_FIELDS = {"base", "trigger", "family_id", "new_family_name", "family_kind", "steps", "lora_rank", "lr"}
PRODUCTION_FIELDS = {"recipe_id", "trial", "picks", "count", "concept", "draft", "audience"}
RECIPE_FIELDS = {"name", "base_model", "steps", "memo", "slots", "from_card", "pinned"}
LORA_META = {"base_model", "kind", "default_weight", "trigger", "civitai_url", "note", "step_count"}
WRITES = {
    "ref_upload": ("POST", "/api/refs", set()),
    "ref_from_item": ("POST", "/api/refs", {"item_id"}),
    "character_face": ("POST", "/api/characters/{id}/face", {"version_id", "restore"}),
    "character_sheet": ("POST", "/api/characters/{id}/sheet", {"items"}),
    "recipe_pin": ("PATCH", "/api/recipes/{id}", {"pinned"}),
    "model_note": ("PATCH", "/api/base-models/{id}", {"note"}),
    "model_example_upload": ("POST", "/api/base-models/{id}/example", set()),
    "model_example_item": ("POST", "/api/base-models/{id}/example", {"item_id"}),
    "lora_family_create": ("POST", "/api/loras/families", {"name", "kind"}),
    "lora_family_update": ("PATCH", "/api/loras/families/{id}", {"name", "kind", "cover_version_id", "hidden"}),
    "lora_family_hide": ("DELETE", "/api/loras/families/{id}", set()),
    "lora_register": ("POST", "/api/loras/versions", {"family_id", "label", "file_name", "meta"}),
    "lora_upload": ("POST", "/api/loras/versions", {"family_id", "label", "meta"}),
    "lora_file_upload": ("POST", "/api/loras/versions/{id}/file", set()),
    "lora_update": ("PATCH", "/api/loras/versions/{id}", LORA_META),
    "lora_import": ("POST", "/api/loras/civitai", {"url"}),
    "lora_backfill_examples": ("POST", "/api/loras/backfill-examples", set()),
    "lora_example_upload": ("POST", "/api/loras/versions/{id}/examples", set()),
    "lora_example_item": ("POST", "/api/loras/versions/{id}/examples", {"item_id"}),
    "pose_create": ("POST", "/api/poses", {"name", "category"}),
    "pose_update": ("PATCH", "/api/poses/{id}", {"name", "category"}),
    "pose_delete": ("DELETE", "/api/poses/{id}", set()),
    "generation_preview": ("POST", "/api/productions/preview", PRODUCTION_FIELDS),
    "generation_start": ("POST", "/api/productions", PRODUCTION_FIELDS | {"dry"}),
    "production_parse": ("POST", "/api/productions/parse", {"text", "context", "audience"}),
    "prompt_write": ("POST", "/api/prompt/write", {"text", "base_model", "field", "audience"}),
    "prompt_translate": ("POST", "/api/prompt/translate", {"prompt", "audience"}),
    "run_start": ("POST", "/api/runs", {"recipe_id", "count", "overrides", "item_id", "audience"}),
    "run_continue": ("POST", "/api/runs", {"recipe_id", "item_id"}),
    "run_branch": ("POST", "/api/runs/branch", {"items", "step"}),
    "run_more_like": ("POST", "/api/runs/more-like", {"item_id", "count", "frame"}),
    "run_selection": ("POST", "/api/runs/{id}/selection", {"selected"}),
    "run_resume": ("POST", "/api/runs/{id}/resume", {"selected", "patches"}),
    "run_reroll": ("POST", "/api/runs/{id}/reroll", {"patches"}),
    "run_cancel": ("POST", "/api/runs/{id}/cancel", set()),
    "run_hide": ("DELETE", "/api/runs/{id}", set()),
    "run_unhide": ("PATCH", "/api/runs/{id}", {"hidden"}),
    "item_memo": ("PATCH", "/api/run-items/{id}", {"memo"}),
    "history_again": ("POST", "/api/history/{id}/again", {"count", "same_seed", "dry"}),
    "training_create": ("POST", "/api/trainings", TRAIN_FIELDS),
    "training_update": ("PATCH", "/api/trainings/{id}", TRAIN_FIELDS),
    "training_photo_upload": ("POST", "/api/trainings/{id}/photos", set()),
    "training_photo_add": ("POST", "/api/trainings/{id}/photos", {"item_id"}),
    "training_caption": ("PATCH", "/api/trainings/{id}/photos/{number}", {"caption"}),
    "training_start": ("POST", "/api/trainings/{id}/start", set()),
    "training_cancel": ("POST", "/api/trainings/{id}/cancel", set()),
    "training_photo_remove": ("DELETE", "/api/trainings/{id}/photos/{number}", set()),
    "character_train": ("POST", "/api/characters/{id}/train", {"items"}),
}
for _kind, _collection in (("character", "characters"), ("concept", "concepts"), ("recipe", "recipes")):
    _path = "/api/" + _collection
    READS.update({_kind: _path + "/{id}", _kind + "_revisions": _path + "/{id}/revisions",
                  _kind + "_revision": _path + "/{id}/revisions/{number}"})
    _fields = RECIPE_FIELDS if _kind == "recipe" else {"name", "body"}
    WRITES.update({_kind + "_create": ("POST", _path, _fields),
                   _kind + "_update": ("PUT", _path + "/{id}", _fields),
                   _kind + "_revision_label": ("PATCH", _path + "/{id}/revisions/{number}", {"label"}),
                   _kind + "_revision_restore": ("POST", _path + "/{id}/revisions/{number}/restore", set())})
    if _kind != "recipe":
        WRITES.update({_kind + "_hide": ("POST", _path + "/{id}/hide", set()),
                       _kind + "_unhide": ("POST", _path + "/{id}/unhide", set())})

UPLOADS = {action: MAX_UPLOAD for action in ("ref_upload", "training_photo_upload", "model_example_upload",
                                           "lora_example_upload", "pose_create")}
UPLOADS.update(lora_upload=MAX_LORA_UPLOAD, lora_file_upload=MAX_LORA_UPLOAD)
# 서버가 Idempotency-Key를 처리하지 않는 기존 쓰기만 호스트에 결과를 남긴다.
LEGACY_WRITES = {a for a in WRITES if a.startswith(("model_", "lora_", "pose_"))} | {"item_memo"}
QUERY_FIELDS = {"characters": {"hidden"}, "concepts": {"hidden"}, "recipes": {"pinned"}, "runs": {"hidden"},
                "history": {"recipe_id", "character_id", "pictures", "mine", "paused", "hidden", "owner_type", "pinned", "cursor", "limit"},
                "history_compare": {"a", "b"}, "recipe_pace": {"refs"}, "model_pace": {"refs"},
                "events": {"actor_key_id", "workflow_id", "request_id", "resource_id", "after", "limit"}}
AUDIENCE_WRITES = {"generation_preview", "generation_start", "run_start", "production_parse", "prompt_write", "prompt_translate"}
EXAMPLES = {
    "character_create": {"payload": {"name": "캐릭터", "body": {"tags": "black hair", "memo": "외모와 용도"}}},
    "character_face": {"payload": {"version_id": "TRAINED_VERSION_ID"}},
    "character_sheet": {"payload": {"items": [{"ref_id": "REF_ID", "label": "앞"}]}},
    "concept_create": {"payload": {"name": "점집", "body": {"values": {"상황": [{"name": "점집", "value": "fortune teller shop"}]}, "memo": "장면 컨셉"}}},
    "recipe_create": {"payload": {"name": "초상", "base_model": "MODEL_ID", "steps": [{"kind": "generate", "prompt": "portrait", "count": 1}], "slots": []}},
    "pose_create": {"path": "pose.png", "payload": {"name": "서 있는 자세", "category": "기타"}},
    "lora_family_create": {"payload": {"name": "화풍", "kind": "style"}},
    "lora_update": {"payload": {"note": "언제 쓰는지 한 줄", "default_weight": 0.8}},
    "run_more_like": {"payload": {"item_id": "ITEM_ID", "count": 1, "frame": "upper"}},
    "run_selection": {"payload": {"selected": ["ITEM_ID"]}},
    "generation_preview": {"payload": {"recipe_id": "RECIPE_ID", "picks": {}, "count": 1, "audience": "all"}},
    "run_branch": {"payload": {"items": ["ITEM_ID"], "step": {"kind": "edit", "prompt": "재킷 색만 남색으로 바꿔 줘"}}},
    "run_continue": {"payload": {"recipe_id": "RECIPE_ID", "item_id": "ITEM_ID"}},
    "lora_register": {"payload": {"family_id": "FAMILY_ID", "label": "v1", "file_name": "FROM_UNREGISTERED.safetensors", "meta": {"note": "언제 쓰는지 한 줄"}}},
    "lora_upload": {"path": "model.safetensors", "payload": {"family_id": "FAMILY_ID", "label": "v1", "meta": {"note": "언제 쓰는지 한 줄"}}},
    "training_create": {"payload": {"base": "zimage", "trigger": "portrait", "new_family_name": "인물"}},
}
TOOL = {"name": "media_pipeline", "description": (
    "미디어 파이프라인 고정 작업. 모르는 작업은 action=help,operation=작업이름으로 본문 칸·예시를 먼저 읽는다. "
    "그림 편집/영상/화풍 변경은 run_branch payload={items:[ITEM_ID],step:{kind:edit/video/restyle,...}}. "
    "등록/편집은 character/concept/recipe/pose/lora_* 작업, 실행·학습 취소/재개는 자기 소유만 서버가 허용한다. "
    "공유 자료 숨김·삭제·취소는 명시 지시가 있을 때만 한다. 처음 usage/status와 재료 목록을 읽는다. generation_preview 후 generation_start. "
    "쓰기에는 request_key(8~128자)를 먼저 정하고 재시도할 때 같은 키·본문·파일을 쓴다. "
    "POLICY_REJECTED면 바꿔 쓰지 말고 멈춘다. 대기는 run_wait/batch_wait, 학습은 poll_after_seconds를 따른다. "
    "upload의 path와 download의 path는 이 방 폴더 안 파일. download asset은 응답의 /files/... 값. "
    "character_create/update payload={name,body:{ref_id,tags,memo,sheet,loras}}. "
    "character_update는 character로 읽은 name/body의 기존 칸을 보존해서 보낸다. "
    "training_photo_remove는 내 학습 초안의 사진만 제거한다. models/loras/poses는 audience=all(기본)/adult. "
    "generation payload={recipe_id 또는 draft,picks,count,audience(all 기본/adult)}. "
    '미리보기 예: {"action":"generation_preview","request_key":"preview-job-001",'
    '"payload":{"recipe_id":"recipes에서 고른 id","picks":{},"count":1,"audience":"all"}}. '
    "request_key는 payload 밖이다. "
    "training_create/update payload={base,trigger,family_id/new_family_name,family_kind,steps,lora_rank,lr}. "
    "training_caption은 id,number,payload={caption}; training_photo_add payload={item_id}. "
    "훈련 시작·생성 시작은 사용자가 시킨 일에만 쓴다."),
    "inputSchema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": list(READS) + list(WRITES) + ["download", "help"]},
        "operation": {"type": "string", "description": "help로 자세히 볼 작업 이름"},
        "filters": {"type": "object", "description": "목록/이력에 허용된 조회 조건. help로 확인"},
        "id": {"type": "string"}, "number": {"type": "integer", "minimum": 0},
        "payload": {"type": "object"}, "request_key": {"type": "string"},
        "audience": {"type": "string", "enum": ["all", "adult"]},
        "path": {"type": "string"}, "asset": {"type": "string"}},
        "required": ["action"], "additionalProperties": False}}


class PipelineError(Exception):
    pass


def enabled(rec: dict | None) -> bool:
    import marina_local_model as mlm
    import marina_room_store as mst
    if not rec or not mlm.is_local(rec):
        return False
    try:
        rooms = mst.load_config().get("localMediaPipelineRooms", {})
        conf = rooms.get(str(rec.get("channelId") or "")) if isinstance(rooms, dict) else None
        return (isinstance(conf, dict) and conf.get("enabled") is True
                and bool(conf.get("rcName")) and conf["rcName"] == rec.get("rcName")
                and rec.get("rcName") == mst.rc_name(str(rec.get("project") or ""), str(rec.get("task") or "")))
    except (mst.SessionError, OSError):
        return False


def help_for(operation=None) -> dict:
    if operation is None:
        return {"ok": True, "read_actions": sorted(READS), "write_actions": sorted(WRITES),
                "local_actions": ["help", "download"], "usage": "action=help,operation=작업 이름으로 본문 칸과 예시를 읽어 줘",
                "excluded": ["사람/키/초대 관리", "관리자 승인/reload", "사람 검토/가림 확인", "외부 뽀찌 발행"],
                "policy": "읽은 객체를 수정할 때 기존 칸을 보존한다. 쓰기 키는 payload 밖. POLICY_REJECTED면 멈춘다."}
    if not isinstance(operation, str) or operation not in {*READS, *WRITES, "download"}:
        raise PipelineError("없는 작업이야 — action=help로 목록부터 읽어 줘")
    if operation == "download":
        return {"ok": True, "action": operation, "asset": "응답의 /files/...", "path": "방 안의 새 파일", "limit": MAX_DOWNLOAD}
    method, path, fields = ("GET", READS[operation], set()) if operation in READS else WRITES[operation]
    example = {"action": operation, **EXAMPLES.get(operation, {})}
    if method != "GET":
        example["request_key"] = "job-unique-001"
    if "{id}" in path:
        example["id"] = "RESOURCE_ID"
    if "{number}" in path:
        example["number"] = 1
    value = {"ok": True, "action": operation, "method": method, "endpoint": path,
             "payload_fields": sorted(fields), "filters": sorted(QUERY_FIELDS.get(operation, set())),
             "upload_limit": UPLOADS.get(operation), "example": example,
             "retry": "호스트 기록: 성공은 재사용, 결과 불명은 재전송하지 않고 조회/사람 확인" if operation in LEGACY_WRITES else
                      "같은 request_key와 같은 본문·파일로 재시도. 조회/미리보기/프롬프트는 자원을 만들지 않음"}
    if operation == "run_branch":
        value["step_examples"] = [{"kind": "edit", "prompt": "재킷 색만 남색으로"},
                                  {"kind": "video", "prompt": "Gentle camera movement", "length": 81, "size": 816},
                                  {"kind": "restyle", "base_model": "MODEL_ID", "prompt": "portrait", "denoise": 0.35},
                                  {"kind": "face_redraw"}, {"kind": "censor"}]
    if operation.startswith(("recipe_", "character_", "concept_")):
        value["edit"] = "먼저 개별 조회로 읽은 이름·본문을 보존하여 바꿀 칸만 수정한다. recipe steps/slots 구조는 기존 틀에서 확인한다."
    if operation.startswith("lora_"):
        value["metadata_fields"] = sorted(LORA_META)
        value["note"] = "판 등록/수정에는 note가 필요. file_name은 loras의 unregistered 목록에서만 선택한다."
    return value


def _query(action: str, filters) -> str:
    if not isinstance(filters, dict) or set(filters) - QUERY_FIELDS.get(action, set()):
        raise PipelineError("이 작업의 filters 칸은 help로 확인해 줘")
    for key, value in filters.items():
        if key in ("hidden", "pinned", "pictures", "mine", "paused"):
            if type(value) not in (bool, int) or value not in (0, 1):
                raise PipelineError("조회 토글은 0 또는 1만 써 줘")
            filters = dict(filters, **{key: int(value)})
        elif key in ("limit", "after"):
            maximum = (500 if action == "events" else 100) if key == "limit" else 2 ** 63 - 1
            if type(value) is not int or not (1 if key == "limit" else 0) <= value <= maximum:
                raise PipelineError("조회 개수·시작 번호가 허용 범위를 벗어났어")
        elif key == "owner_type":
            if value not in ("human", "service"):
                raise PipelineError("owner_type은 human 또는 service야")
        elif key == "refs":
            if not isinstance(value, str) or (value and not set(value.split(",")) <= {"character", "face", "pose", "skeleton"}):
                raise PipelineError("refs는 character,face,pose,skeleton 중 골라 줘")
        elif not isinstance(value, str) or len(value) > 512 or any(ord(c) < 32 for c in value):
            raise PipelineError("조회 조건은 512자 이내 글자여야 해")
    return urllib.parse.urlencode(filters)


def route(args: dict) -> tuple[str, str, dict]:
    if not isinstance(args, dict) or set(args) - set(TOOL["inputSchema"]["properties"]):
        raise PipelineError("정해진 작업 인자만 써 줘")
    action = args.get("action")
    if not isinstance(action, str) or action not in {*READS, *WRITES, "download", "help"}:
        raise PipelineError("없는 파이프라인 작업이야")
    if action == "help":
        help_for(args.get("operation"))
        return "HELP", "", {}
    if action == "download":
        asset = args.get("asset")
        if not isinstance(asset, str) or not re.fullmatch(r"/files/(runs|refs|examples|trainings|poses)/[A-Za-z0-9_./-]+", asset):
            raise PipelineError("결과 응답의 /files/... 주소만 받을 수 있어")
        if any(p in ("", ".", "..") for p in asset.split("/")[2:]):
            raise PipelineError("잘못된 결과 파일 주소야")
        return "GET", asset, {}
    method, path, fields = ("GET", READS[action], set()) if action in READS else WRITES[action]
    if action in ("models", "loras", "poses"):
        audience = args.get("audience", "all")
        if audience not in ("all", "adult"):
            raise PipelineError("audience는 all 또는 adult만 쓸 수 있어")
        path += "?audience=" + audience
    query = _query(action, args.get("filters", {}))
    if query:
        path += ("&" if "?" in path else "?") + query
    if "{id}" in path:
        ident = args.get("id")
        if not isinstance(ident, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", ident):
            raise PipelineError("목록에서 받은 id가 필요해")
        path = path.replace("{id}", ident)
    if "{number}" in path:
        n = args.get("number")
        if type(n) is not int or not 0 <= n <= 10000:
            raise PipelineError("사진/판 번호가 필요해")
        path = path.replace("{number}", str(n))
    payload = args.get("payload", {})
    if not isinstance(payload, dict):
        raise PipelineError("payload는 JSON 객체여야 해")
    unknown = set(payload) - fields
    if unknown:
        names = ", ".join(str(k)[:80] for k in sorted(unknown)[:12])
        allowed = ", ".join(sorted(fields)) or "없음"
        raise PipelineError(f"이 작업에 없는 본문 칸: {names}. 허용 칸: {allowed}. request_key는 payload 밖에 넣어 줘")
    if method != "GET":
        key = args.get("request_key")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", key):
            raise PipelineError("쓰기에는 request_key가 필요해 — 재시도에도 같은 키를 써 줘")
    if action in AUDIENCE_WRITES:
        audience = payload.get("audience", "all")
        if audience not in ("all", "adult"):
            raise PipelineError("payload.audience는 all 또는 adult만 쓸 수 있어")
        payload = dict(payload, audience=audience)
    if action == "lora_import":
        url = payload.get("url")
        if not isinstance(url, str) or len(url) > 1024:
            raise PipelineError("Civitai 모델 주소가 필요해")
        parsed = urllib.parse.urlsplit(url)
        if (parsed.scheme != "https" or parsed.netloc not in ("civitai.com", "www.civitai.com") or parsed.fragment
                or not re.fullmatch(r"/(models/\d+(?:/[^/?#]+)?|api/download/models/\d+)/?", parsed.path)
                or (parsed.query and not re.fullmatch(r"modelVersionId=\d+", parsed.query))):
            raise PipelineError("HTTPS Civitai 모델/판 주소만 가져올 수 있어")
    if action == "lora_register":
        name = payload.get("file_name")
        if not isinstance(name, str) or not name.endswith(".safetensors") or name.startswith(".") or any(c in name for c in ("/", "\\", "\x00")):
            raise PipelineError("loras의 unregistered에서 받은 safetensors 파일명 하나만 써 줘")
    form_text = {"pose_create": ("name", "category"), "lora_upload": ("family_id", "label")}
    for field in form_text.get(action, ()):
        if not isinstance(payload.get(field), str) or not payload[field].strip():
            raise PipelineError(f"payload.{field}는 비어 있지 않은 글자여야 해 — null/숫자는 안 돼")
    if action in ("lora_register", "lora_upload") and (not isinstance(payload.get("meta"), dict) or set(payload["meta"]) - LORA_META):
        raise PipelineError("meta는 help에 나온 로라 메타 칸만 담은 객체여야 해")
    if len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()) > MAX_JSON:
        raise PipelineError("요청 본문이 너무 커")
    return method, path, payload


@contextmanager
def _file(root: Path, path: str, write: bool = False):
    """각 디렉터리와 끝 파일을 nofollow로 연다. 검사 뒤 심링크로 갈아끼워도 밖으로 못 나간다."""
    if not isinstance(path, str) or not path or "\x00" in path:
        raise PipelineError("방 안의 파일 경로가 필요해")
    target = Path(path)
    if target.is_absolute():
        try:
            target = target.relative_to(root)
        except ValueError:
            raise PipelineError("이 방 폴더 밖 파일은 쓸 수 없어")
    if not target.parts or any(p in (".", "..") or p.startswith(".") for p in target.parts):
        raise PipelineError("숨김 파일·상위 폴더 경로는 쓸 수 없어")
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in root.absolute().parts[1:] + target.parts[:-1]:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL if write else os.O_RDONLY | os.O_NONBLOCK
        out = os.open(target.name, flags | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        if not stat.S_ISREG(os.fstat(out).st_mode):
            os.close(out)
            raise PipelineError("일반 파일만 쓸 수 있어")
        original = os.fstat(out)
        stream = os.fdopen(out, "wb" if write else "rb")
        try:
            yield stream
            stream.close()
        except BaseException:
            try:
                stream.close()
            except OSError:
                pass
            if write:
                try:
                    current = os.stat(target.name, dir_fd=fd, follow_symlinks=False)
                    if (current.st_dev, current.st_ino) == (original.st_dev, original.st_ino):
                        os.unlink(target.name, dir_fd=fd)
                except OSError:
                    pass
            raise
    except OSError:
        raise PipelineError("파일을 읽거나 저장하지 못했어 — 권한·여유 공간·심링크·경로·기존 파일을 확인해 줘")
    finally:
        os.close(fd)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _connection_failed(args: dict) -> dict:
    return {"ok": False, "code": "CONNECTION_FAILED", "retryable": True,
            "request_key": args.get("request_key"), "error": "연결 결과를 확인하지 못했어. 쓰기는 같은 키·본문·파일로 재시도해 줘"}


class _Multipart:
    """파일을 메모리에 통째로 읽지 않고 정해진 바이트 수만 전송한다."""
    def __init__(self, source, prefix: bytes, suffix: bytes, size: int):
        self.source, self.prefix, self.suffix, self.remaining = source, prefix, suffix, size
        self.length = len(prefix) + size + len(suffix)

    def read(self, size=65536):
        if size is None or size < 0:
            size = 65536
        size = min(size, 65536)
        if self.prefix:
            data, self.prefix = self.prefix[:size], self.prefix[size:]
            return data
        if self.remaining:
            data = self.source.read(min(size, self.remaining))
            if not data:
                raise PipelineError("올리는 파일 크기가 전송 중 바뀌었어 — 결과를 조회하고 같은 작업을 확인해 줘")
            self.remaining -= len(data)
            return data
        data, self.suffix = self.suffix[:size], self.suffix[size:]
        return data


@contextmanager
def _request_body(args, root, payload, upload_fd=None):
    action = args["action"]
    if action not in UPLOADS:
        yield json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(), "application/json", None
        return
    if upload_fd is not None and (type(upload_fd) is not int or upload_fd < 3 or not stat.S_ISREG(os.fstat(upload_fd).st_mode)):
        raise PipelineError("호스트 업로드 사본을 열지 못했어")
    source_context = _file(root, args.get("path")) if upload_fd is None else os.fdopen(os.dup(upload_fd), "rb")
    with source_context as source:
        source.seek(0)
        size = os.fstat(source.fileno()).st_size
        if size > UPLOADS[action]:
            raise PipelineError("업로드 크기 상한을 넘었어 — help의 upload_limit를 확인해 줘")
        boundary = "marina-" + uuid.uuid4().hex
        fields = []
        for key, value in payload.items():
            text = json.dumps(value, ensure_ascii=False, separators=(",", ":")) if isinstance(value, (dict, list)) else str(value)
            fields.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{text}\r\n'.encode())
        filename = "model.safetensors" if action in ("lora_upload", "lora_file_upload") else "image"
        prefix = b"".join(fields) + (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                                     'Content-Type: application/octet-stream\r\n\r\n').encode()
        body = _Multipart(source, prefix, f"\r\n--{boundary}--\r\n".encode(), size)
        yield body, "multipart/form-data; boundary=" + boundary, body.length


def request(args: dict, root: Path, token: str, upload_fd=None) -> dict:
    method, path, payload = route(args)
    if method == "HELP":
        return help_for(args.get("operation"))
    if not token or "\r" in token or "\n" in token:
        raise PipelineError("파이프라인 인증을 확인해 줘")
    if args["action"] == "lora_register":
        catalog = request({"action": "loras"}, root, token)
        if not catalog.get("ok"):
            return dict(catalog, write_not_sent=True, request_key=args["request_key"])
        if payload["file_name"] not in (catalog.get("data") or {}).get("unregistered", []):
            return {"ok": False, "code": "NOT_REGISTERABLE", "retryable": False, "write_not_sent": True,
                    "request_key": args["request_key"], "error": "현재 unregistered 목록에 없는 서버 파일이야 — loras를 다시 읽어 줘"}
    headers = {"Authorization": "Bearer " + token, "User-Agent": "Marina-Gemma-Media/1.0"}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        if method == "GET":
            response = opener.open(urllib.request.Request(BASE + path, headers=headers, method=method), timeout=40)
        else:
            headers["Idempotency-Key"] = args["request_key"]
            with _request_body(args, root, payload, upload_fd) as (data, content_type, length):
                headers["Content-Type"] = content_type
                if length is not None:
                    headers["Content-Length"] = str(length)
                try:
                    response = opener.open(urllib.request.Request(BASE + path, data=data, headers=headers, method=method), timeout=40)
                except urllib.error.HTTPError as exc:
                    response = exc
                except (OSError, ValueError, http.client.HTTPException):
                    return _connection_failed(args)
    except urllib.error.HTTPError as exc:
        response = exc
    except (OSError, ValueError, http.client.HTTPException):
        return _connection_failed(args)
    with response:
        status = response.code
        binary = args["action"] == "download" and 200 <= status < 300
        limit = MAX_DOWNLOAD if binary else MAX_JSON
        length = response.headers.get("Content-Length")
        if length is not None and (not length.isdigit() or int(length) > limit):
            raise PipelineError("응답 길이가 잘못됐거나 허용 크기를 넘었어")
        try:
            content = response.read(limit + 1)
        except (OSError, http.client.HTTPException):
            return _connection_failed(args)
        if length is not None and len(content) != int(length):
            return _connection_failed(args)
        if len(content) > limit:
            raise PipelineError("응답이 너무 커 — 결과 파일 50MB·목록 1MB까지야")
        if binary:
            if token.encode() in content:
                raise PipelineError("인증 정보가 포함된 응답은 저장하지 않아")
            with _file(root, args.get("path"), write=True) as f:
                f.write(content)
            return {"ok": True, "path": str(root / args["path"]), "bytes": len(content)}
        valid_json = bool(content) or status == 204
        try:
            body = json.loads(content.decode()) if content else None
        except (ValueError, UnicodeError):
            valid_json = False
            body = {"code": "INVALID_RESPONSE", "error": "JSON 응답을 읽지 못했어"}
        if not valid_json and body is None:
            body = {"code": "INVALID_RESPONSE", "error": "JSON 응답이 비어 있어"}
        # 서버 오류가 인증값을 인용하더라도 모델·로그로 나오지 않게 마지막 경계에서 지운다.
        body = json.loads(json.dumps(body, ensure_ascii=False, separators=(",", ":")).replace(token, "[redacted]"))
        retry = response.headers.get("Retry-After", "")
        return {"ok": 200 <= status < 300 and valid_json, "http_status": status, "data": body,
                "retry_after_seconds": int(retry) if retry.isdigit() else None,
                "request_key": args.get("request_key")}


@contextmanager
def _prepared(args: dict, root: Path, folder: Path):
    """기록한 해시와 실제 업로드가 같도록 전송 전 사본을 열린 fd로 유지한다."""
    digest = hashlib.sha256(json.dumps(args, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode())
    if args["action"] not in UPLOADS:
        yield digest.hexdigest(), None
        return
    with tempfile.TemporaryFile(dir=str(folder)) as snapshot:
        left = UPLOADS[args["action"]] + 1
        with _file(root, args.get("path")) as source:
            while left:
                part = source.read(min(left, 1024 * 1024))
                if not part:
                    break
                digest.update(part)
                snapshot.write(part)
                left -= len(part)
        if not left:
            raise PipelineError("업로드 크기 상한을 넘었어")
        snapshot.flush()
        snapshot.seek(0)
        yield digest.hexdigest(), snapshot.fileno()


def _save_entry(entry: Path, value: dict) -> None:
    """기록 갱신 실패에도 이전 pending/done을 온전하게 남긴다."""
    name = ""
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=str(entry.parent), prefix=".entry-", delete=False) as target:
            name = target.name
            os.fchmod(target.fileno(), 0o600)
            target.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
            target.flush()
            os.fsync(target.fileno())
        os.replace(name, entry)
        folderfd = os.open(str(entry.parent), os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folderfd)
        finally:
            os.close(folderfd)
    finally:
        if name:
            Path(name).unlink(missing_ok=True)


def _once(rec: dict, args: dict, root: Path, invoke) -> dict:
    """멱등성 없는 서버 라우트는 호스트가 한 번만 보낸다. 불명 결과는 자동 재전송하지 않는다."""
    folder = Path(rec["stateDir"]) / "media-pipeline-requests"
    folder.mkdir(mode=0o700, exist_ok=True)
    lockfd = os.open(str(folder / "lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(lockfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return {"ok": False, "code": "CLIENT_BUSY", "retryable": True, "request_key": args["request_key"]}
        with _prepared(args, root, folder) as (fingerprint, upload_fd):
            entry = folder / (hashlib.sha256(args["request_key"].encode()).hexdigest() + ".json")
            if entry.exists():
                with entry.open(encoding="utf-8") as source:
                    raw = source.read(MAX_JSON + 8192)
                if len(raw.encode()) > MAX_JSON + 4096:
                    raise PipelineError("호스트 작업 기록이 너무 커 — 사람이 확인해 줘")
                saved = json.loads(raw)
                if saved.get("fingerprint") != fingerprint:
                    return {"ok": False, "code": "IDEMPOTENCY_CONFLICT", "retryable": False,
                            "error": "같은 키에 다른 본문·파일을 보낼 수 없어", "request_key": args["request_key"]}
                if saved.get("state") == "done":
                    return saved["result"]
                return {"ok": False, "code": "OUTCOME_UNKNOWN", "retryable": False, "request_key": args["request_key"],
                        "error": "이미 전송한 작업의 결과가 불명확해. 새 키로 다시 보내지 말고 목록/이력으로 확인한 뒤 사람에게 알려 줘"}
            _save_entry(entry, {"fingerprint": fingerprint, "state": "pending"})
            value = invoke(upload_fd)
            if value.get("write_not_sent") is True:
                entry.unlink()
                return value
            if value.get("ok") or (400 <= value.get("http_status", 0) < 500):
                # 응답은 자식에서 토큰을 제거했다. 조밀한 JSON으로 서버 응답 상한을 유지한다.
                _save_entry(entry, {"fingerprint": fingerprint, "state": "done", "result": value})
            else:
                value = dict(value, retryable=False, code="OUTCOME_UNKNOWN",
                             error="전송 결과가 불명확해. 새 키로 다시 보내지 말고 목록/이력을 확인한 뒤 사람에게 알려 줘")
            return value
    finally:
        os.close(lockfd)


def _invoke(args: dict, root: Path, upload_fd=None) -> dict:
    # 모델이 넘긴 실행 파일·주소·환경은 받지 않는다. 토큰은 이 자식 프로세스에만 주입한다.
    env = {k: v for k, v in os.environ.items() if k not in ("MPIPE_TOKEN", "PYTHONPATH", "PYTHONHOME")}
    result = subprocess.run([str(VAULT_RUN), "--project", "crabs", "--item", VAULT_ITEM,
                             "--env", "MPIPE_TOKEN=password", "--", sys.executable, "-I",
                             str(Path(__file__).resolve()), "--client"],
                            input=json.dumps({"root": str(root), "args": args, "upload_fd": upload_fd}, ensure_ascii=False, separators=(",", ":")), text=True,
                            pass_fds=() if upload_fd is None else (upload_fd,),
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, timeout=150)
    if result.returncode or len(result.stdout.encode()) > MAX_JSON + 4096:
        raise PipelineError("금고 또는 파이프라인 클라이언트를 실행하지 못했어 — 같은 키를 보관하고 호스트에 확인해 줘")
    return json.loads(result.stdout)


def call(rec: dict | None, args: dict) -> str:
    import marina_local_model as mlm
    import marina_room_store as mst
    if not enabled(rec):
        raise mst.SessionError("이 방에는 파이프라인 도구가 켜져 있지 않아")
    try:
        method, _, _ = route(args)
        if method == "HELP":
            value = help_for(args.get("operation"))
        else:
            root = mlm.files_dir(rec)
            value = _once(rec, args, root, lambda fd: _invoke(args, root, fd)) if args["action"] in LEGACY_WRITES else _invoke(args, root)
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (PipelineError, OSError, ValueError, subprocess.SubprocessError) as exc:
        why = str(exc) if isinstance(exc, PipelineError) else "파이프라인 클라이언트 응답을 확인하지 못했어 — 재시도 정책은 help로 확인해 줘"
        raise mst.SessionError(why)


def _client() -> None:
    token = os.environ.pop("MPIPE_TOKEN", "")
    try:
        raw = sys.stdin.read(MAX_JSON + 4096)
        if len(raw.encode()) > MAX_JSON + 2048:
            raise PipelineError("요청이 너무 커")
        message = json.loads(raw)
        value = request(message["args"], Path(message["root"]), token, message.get("upload_fd"))
    except PipelineError as exc:
        value = {"ok": False, "error": str(exc)}
    except Exception:
        value = {"ok": False, "error": "파이프라인 요청을 처리하지 못했어 — 재시도는 같은 키로 해 줘"}
    out = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    print(out.replace(token, "[redacted]") if token else out)


if __name__ == "__main__" and sys.argv[1:] == ["--client"]:
    _client()
