# 젬마 방 미디어 작업 도구 v1

현재 구현은 **기본 꺼짐**이다. 이 문서의 적용 절차는 호스트 담당자가 검토 후 실행한다. 이 변경을 작성하며 실제 금고·서버 호출, 생성·학습, 설치·캐시 수정·서버 재시작은 하지 않았다.

## 켜는 설정

`~/.marina/discord.json`의 다른 값을 보존하고 다음 호스트 설정만 합친다. 비밀값은 넣지 않는다.

```json
{
  "localMediaPipelineRooms": {
    "1585266665720119438": {
      "enabled": true,
      "rcName": "homeserver/gemma"
    }
  }
}
```

도구 노출·실행 허용·시스템 안내는 이 설정과 방 기록의 숫자 채널 ID, `rcName`, `project/task`, Gemma 모델을 함께 확인한다. 호출 시에는 모델이 넘긴 방 이름이 아니라 MCP 프로세스의 실제 `DISCORD_STATE_DIR`와 현재 저장된 방 기록으로 다시 검사한다. 설정이 없거나 틀리거나 지워졌거나 일반 Claude로 바뀌면 호출도 거절한다. 다른 방에는 도구가 추가되지 않는다.

## 적용과 실제 확인

1. 호스트에서 위 설정을 저장한다. 대상 방의 현재 `model`이 `gemma`, `rcName`이 `homeserver/gemma`, 채널이 `1585266665720119438`인지 확인한다. 다른 방 기록은 수정하지 않는다.
2. 이 작업 트리의 새 소스로 **그 방만** 다시 띄운다. 설치본 캐시, 공용 게이트웨이, 모델 서버는 바꾸지 않는다.

```sh
python3 /Users/sumin/IdeaProjects/sumin/marina/.claude/worktrees/gemma-pipeline-tools/plugin-discord/scripts/marina_session.py restart homeserver/gemma --wait 120
```

바쁜 상태로 멈추면 작업을 끝낸 뒤 같은 명령을 다시 실행한다. 강제 종료는 여기서 자동으로 하지 않는다. 도구 목록은 새 프로세스가 뜰 때 읽으므로 설정 파일만 바꾸는 것으로 노출되지 않는다.

3. 생성·학습을 시키지 않는 실제 지시를 그 방에 넣는다.

```sh
marina session room-send homeserver/gemma "media_pipeline 도구로 usage, status, characters, models를 실제로 읽어 줘. 각 응답에서 확인한 범위만 말하고, 시작/수정/학습/업로드는 하지 마. 답은 reply chat_id=1585266665720119438 숫자 채널로 보내. 도구를 부르지 못하면 연결됐다고 말하지 말고 실패 이유를 알려 줘."
```

4. 실제 Gemma 기록에 `media_pipeline` 호출·성공 응답이 있고, 같은 숫자 채널로 reply가 왔는지 확인한다. 모델이 연결됐다고 쓴 글만으로 성공 판정하지 않는다.
5. 쓸 만한 기존 recipe/character가 확인되면 `generation_preview`만 실제 호출해 보고, `generation_start`·학습 시작이 호출되지 않았는지 기록을 확인한다. preview의 요청도 고정 `request_key`를 사용한다.
6. 롤백은 해당 설정을 지우거나 `enabled:false`로 바꾸고 그 방만 다시 띄운다. 설정을 바꾸면 이미 떠 있는 MCP도 다음 실제 호출을 즉시 거절한다.

## 제공하는 고정 작업

모두 같은 `media_pipeline` 도구의 `action`으로 구분한다. URL·HTTP 메서드·헤더·토큰·명령은 도구 인자로 받지 않는다.

| 작업 | action | 입력 |
|---|---|---|
| 한도·서버·목록 | usage, status, characters, recipes, concepts, models, loras, poses, history, trainings | models/loras/poses만 audience=all(기본) 또는 adult |
| 개별 내용 | character, recipe, ref, run, batch, training_status | id |
| 생성 대기 | run_wait, batch_wait | id, 최대 25초 대기 |
| 참고 그림 올리기 | ref_upload | path, request_key |
| 캐릭터 생성·수정 | character_create, character_update | 수정은 id, payload={name,body}, request_key |
| 미리보기·생성 | generation_preview, generation_start | payload={recipe_id 또는 draft,picks,count,audience}, request_key |
| 파일 받기 | download | asset=응답의 /files/... 값, path=새 파일 경로 |
| 학습 초안 | training_create, training_update | 수정은 id, payload={base,trigger,family_id/new_family_name,family_kind,steps,lora_rank,lr}, request_key |
| 학습 사진 | training_photo_upload, training_photo_add | id, 업로드 path 또는 payload={item_id}, request_key |
| 캡션 | training_caption | id, number, payload={caption}, request_key |
| 내 초안 사진 제거 | training_photo_remove | id, number, request_key; 서버가 소유권·초안 여부 검사 |
| 학습 시작 | training_start, character_train | id, character_train만 payload={items:[]}, request_key |

캐릭터 수정은 먼저 `character`로 받은 이름과 `body`를 보존하여 필요한 칸만 고친다. 학습된 얼굴 로라 연결은 `body.loras`의 판 정보를 갱신한다. 라이브러리의 캐릭터 수정은 API의 공유 작업공간 정책을 따른다. 일반 삭제·취소·관리자 경로·검토 해제·다른 서비스 보내기는 없다.

## 경계와 재시도

- 방 작업 폴더는 `~/.marina/local-files/discord-homeserver-gemma`다. 업로드·다운로드는 그 안의 일반 파일만 가능하다. 각 경로 요소를 `O_NOFOLLOW`로 열어 심링크·상위 폴더 탈출·숨김 파일을 막고, 다운로드는 기존 파일을 덮지 않는다. 출력의 상위 폴더는 먼저 방 안에서 만들어야 한다.
- 파일 도구와 답장 첨부의 기존 가드는 그대로다. Bash·일반 인터넷·다른 폴더 접근은 추가하지 않는다.
- 고정 주소는 `https://lab.ppojji.chat` 하나다. 프록시와 HTTP 리다이렉트를 쓰지 않아 다른 주소로 인증을 넘기지 않는다. 고정 User-Agent를 붙인다.
- 호스트가 `vault-run --project crabs --item "lab.ppojji.chat 젬마 파이프라인 에이전트 키 (20261223)" --env MPIPE_TOKEN=password -- <격리된 고정 클라이언트>`를 호출한다. 자식은 Python `-I`로 사용자 모듈을 읽지 않는다. 실제 토큰은 그 자식의 메모리에서만 읽고 환경에서 즉시 지운다. 모델의 환경·인자·설정·로그에는 넣지 않는다. 서버 응답과 예외도 인증값을 제거한다.
- 업로드 최대 20MB, 다운로드 최대 50MB, JSON 응답 최대 1MB다. HTTP 호출 최대 40초, 금고 포함 자식 최대 150초다. 더 큰 결과는 이 도구에서 받을 수 없다.
- **모든 쓰기에 `request_key`가 필요하다.** 같은 작업을 재시도할 때 키·본문·파일을 유지한다. 도구가 자동으로 새 키를 만들거나 자동 재시도하지 않는다. 연결 결과가 불분명하면 같은 키로 상태를 재확인한다. API 오류의 `retryable`, `Retry-After`, `request_id`는 그대로 읽어 판단한다. HTTP 204는 성공이며 본문이 없는 것으로 처리한다.
- 생성 기본 audience는 `all`을 명시한다. `adult`는 요청이 명시하고 실제 키의 최대 권한이 허용할 때만 서버가 받는다. 키 발급·한도·권한은 이 코드가 바꾸지 않는다. 현재 전용 키의 범위·한도는 호스트에서 `usage`로 확인한다.
- `POLICY_REJECTED`는 표현을 고쳐 다시 보내지 않고 멈춘다. 생성·학습 시작은 사용자가 시킨 일에만 쓴다. 승인·검토가 필요한 결과를 도구가 풀어 주지 않는다.

## 검증

기존 `test-engine-contract.sh`에서 모의 미디어 경계 검사를 함께 실행한다. 실제 금고·HTTP 서버·생성·학습을 쓰지 않는다. 고정 경로/메서드, 방 설정과 실제 상태 폴더 게이트, 기존 파일 가드, 샌드박스 탈출·심링크·덮어쓰기, 입출력 상한, 고정 자격증명 자식, 토큰 제거, 동일 쓰기 키, HTTP 204와 오류·대기 안내를 확인한다.

```sh
bash plugin/tests/test-engine-contract.sh
bash plugin/tests/test-py39-compat.sh
python3 scripts/test-budget/check.py
git diff --check
```
