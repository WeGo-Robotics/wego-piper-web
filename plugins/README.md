# 플러그인 — 폴더 하나로 로봇에 얹는 파이썬

사람도 코딩 에이전트(Claude Code 등)도 이 파일을 읽고 플러그인을 쓴다. 설계 전체는
[feature/plugins.md](../feature/plugins.md). 여기는 **계약 요약 · 하지 말 것 · 검증 순서**다.
처음 만드는 사람은 [docs/plugin-developer-guide.md](../docs/plugin-developer-guide.md)(설치부터 첫 플러그인까지)부터.

> 폴더 둘: **`plugins/`**(여기) = 번들 플러그인, 각각이 플러그인 하나다 · **[`plugin-sdk/`](../plugin-sdk/)** = 그걸 쓰는
> SDK 패키지 `piper_plugin`(클래스·`piper-plugin` 명령·`new` 의 템플릿). SDK 는 이미지에 실리고, 플러그인은 설치 때 데이터 루트로 복사된다.

## 계약 — 한 장

```
plugins/<name>/
  plugin.yaml      이름·설정 항목·카메라·팔 슬롯·권한·자원  (모양: plugin-sdk/piper_plugin/manifest.py)
  main.py          entry. SDK 를 써도, 환경변수만 읽어도 된다 (plugins/hello 가 후자)
  requirements.txt (선택) python: venv 일 때 깐다 — **SDK(`piper_plugin`·`wego-piper-*` 등)는 적지 않는다**(설치 400)
```

플러그인은 **게이트웨이에 깔린 SDK** 로 돈다 — `python: venv-isolated` 도 SDK 만은 게이트웨이 것을 링크로 받는다. 새 SDK 기능을 쓰면 매니페스트에 `requires: { piper: ">=0.5.30" }`
(따옴표 필수, PEP 440 범위)를 적는다 — 게이트웨이가 범위 밖이면 설치·시작이 거절되고 카드에 "호환 안 됨" 이 뜬다.
릴리스가 아닌 게이트웨이(소스 기계 `v0.5.27-20-g…`)는 판정하지 않는다(경고만).
`piper-plugin new` 는 깔린 SDK 가 릴리스 wheel 이면 이 줄을 채운다 ([plugin-external-repo.md](../feature/plugin-external-repo.md) §3-2).

게이트웨이가 프로세스를 띄우며 **환경변수**를 준다: `PIPER_PLUGIN_NAME` · `PIPER_PLUGIN_DIR` ·
`PIPER_PLUGIN_RUNTIME_DIR` · `PIPER_PLUGIN_CONFIG`(JSON) · `PIPER_PLUGIN_CAMERAS`(JSON) · `PIPER_PLUGIN_ARMS`(JSON) ·
`PIPER_API_BASE` · `PIPER_API_TOKEN`(이번 실행의 범위 토큰) · `PIPER_REDIS_URL`.

| 하고 싶은 것 | SDK | 뒤에서 |
|---|---|---|
| 카메라 프레임 | `self.camera("slot").read_new()` → `(frame BGR, seq, ns)` | `/dev/shm` 세그먼트 구독. 카메라를 열지 않는다 |
| 팔 상태 (읽기 전용) | `self.arm("slot").read()` → `.joints` `.gripper` `.age_s` / `.read_new()` | `/dev/shm` 상태 세그먼트 구독. 값은 정규화(관절 -100..100, 그리퍼 0..100) — `observation.state` 와 같은 눈금. 매니페스트 `arms: [{key, label}]` |
| 말단 자세 | `self.arm("slot").end_pose()` → `x y z`(mm) `rx ry rz`(도) `inside` | REST, 권한 `robot.read`. 회차 경계·저속에만 — 제어 루프 속도로 부르지 않는다 |
| 관절 부하(토크) | `self.api.get(f"/api/robots/load?iface={self.arms['slot']}")` → `status.joints.<joint>.now_nm` | REST, 권한 `robot.read`. robotd 가 20Hz 로 잰 값 — 10Hz 폴링까지. 실례 `grasp-guard/` |
| 검출 모델 | `self.detector(model)` → `.predict(frame, conf=…)[0]` | RT-DETR(Apache). ultralytics(.pt) 는 **거절** |
| 검출 결과 올리기 | `self.publish_detections(name, shape, result)` | 버스 `piper:vision:<name>` — 화면·다른 플러그인이 읽는다 |
| 그림 올리기 | `self.publish_preview(name, frame)` | `/api/vision/preview/<name>` |
| 상태 보이기 | `self.state(phase="…", fps=…)` | 버스 KV, 화면 카드 |
| 수집 화면에 카드 띄우기 | `self.state(page_card={"page": "recording", "headline": "…"})` | 버스 KV 의 `page_card`. 녹화가 도는 동안 수집 화면 왼쪽 칸이 그린다 — 아래 "화면 카드" |
| 다른 검출기 읽기 | `self.detections(name, fresh_s=1.0)` | `.objects` `.count(label)` `.text` |
| 다른 플러그인에 넘기기 | `self.publish("grades", data)` / 받기 `self.latest("슬롯")` → `.data` `.seq` `.publisher` | 버스 토픽. 매니페스트 `outputs.topics`·`inputs` 가 배선을 선언한다 (§7-3) |
| 입력 슬롯 풀기 | `self.input("슬롯")` / `self.input_detections("슬롯")` | 시작할 때 고른 검출 이름·토픽 — 코드는 소스 이름을 모른다 |
| 추론 시작·정지 | `self.robot.start_inference(ckpt, self.camera_mapping())` / `.stop_inference()` | REST, 권한 `inference.start`/`inference.stop` |
| 지시문(task) | `self.robot.set_task("…")` | 권한 `params.write`. 언어 정책만 읽는다 |
| 목표 위치 | `self.robot.set_params(target=[u, v])` · 지우기 `target=None` | 권한 `params.write`. 위 카메라 프레임의 폭·높이로 나눈 0~1. 목표 입력으로 학습한 체크포인트만 읽는다 — 학습 목표와 같은 검출·같은 정의로 ([target-conditioning.md](../feature/target-conditioning.md), 예: `apple-sort`) |
| 일시정지·재개·리셋 | `self.robot.pause()` `.resume()` `.reset()` | 권한 `params.write` |
| 정책 바꾸기·유지 | 시작 `start_inference(ckpt, cams, policy_name="pick", extra_policies=[{"name": "place_a", "checkpoint_path": …}])` → `self.robot.set_policy("place_a")` · `.hold()` / `.hold(False)` | 권한 `params.write`. 한 추론에 정책 여럿을 올려 두고 팔을 세우지 않은 채 바꾼다. 바뀐 것은 `self.robot.policy()["active"]` 로 본다. 유지는 일시정지와 달리 마지막 액션(쥔 그리퍼째)을 계속 보낸다 ([multi-policy.md](../feature/multi-policy.md)) |
| LLM 판단 | `self.judge(user_text, system=rules)` → 슬롯 dict | 권한 `vision.judge` |
| 평가 기록 | `self.robot.eval_log(success=…)` | 권한 `eval.write` |
| 녹화 상태 | `self.api.get("/api/recording/status")` → `state`·`phase`·`dataset`·`episode_index`·`reset_left_s` | REST, 권한 `recording.read`. `dataset` 은 이번(끝난 뒤에는 마지막) 녹화의 데이터셋으로 다음 녹화 전까지 남는다. `episode_index` 는 지금 찍는 에피소드의 **데이터셋** 번호(이어 찍으면 이미 있던 수부터). `reset_left_s` 는 리셋 중일 때만 남은 초, 그 밖에는 `null` — 게이트웨이가 재시작돼 녹화에 다시 붙었으면 모르므로 `null`. [다시 찍기]는 리셋 안에서만 먹는다 |
| 데이터셋 읽기 | `self.api.get(f"/api/datasets/{ds}")` → `episodes`(길이·영상 위치) | REST, 권한 `datasets.read`. 목록·상세·영상·편집 상태(`/api/datasets/edit-status`) |
| 데이터셋 사본 | `self.api.post(f"/api/datasets/{ds}/edit", json={"operation": "delete_episodes", "params": {"episode_indices": [3]}, "new_repo_id": "user/apple_clean"})` | REST, 권한 `datasets.write`. 편집 유닛으로 돌아 녹화·추론과 배타(409). 플러그인은 **사본만** — 원본 편집·split·merge·`/delta`·`/trim` 의 force 는 403 |
| 프레임 자르기 사본 | `self.api.post(f"/api/datasets/{ds}/trim", json={"ranges": {"0": [12, 340]}, "note": "앞 정지 > 3눈금"})` | REST, 권한 `datasets.write`. 에피소드마다 **남길** 범위(원본 `frame_index`, 양끝 포함), 영상은 다시 만들지 않는다. 기본 사본 `<id>_trim`. 앞 정지 범위는 `GET …/lead-in`(`datasets.read`)이 `ranges` 로 준다 ([idle-trim.md](../feature/idle-trim.md)) |
| 데이터셋 폴더 직접 | `self.env.lerobot_dir` | **선언** `datasets.files`(REST 아님). ⚠ 플랫폼은 경로만 보장 — 잠금·형식 호환·원본 보호·뒷정리는 플러그인 책임 ([plugins.md §5-1](../feature/plugins.md#5-1-데이터셋--두-길-2026-12-17-7)) |
| 긍급 정지·박동 | `self.robot.estop()` / `resources.heartbeat: true` | 열린 경로, 권한 불필요 |
| 기다리기 | `self.sleep(s)` | 정지 신호에 바로 깬다 — `time.sleep` 대신 |
| 끝내기 | `self.stop("사유")` | `teardown()` 이 불린다 |

`multi_instance: true` 면 같은 코드를 인스턴스(`<name>:<label>`)로 여럿 띄운다 — `self.name` 이 인스턴스 id 라 버스 키가 자동으로 갈린다.

세 층: `Plugin.loop()`(뭐든) · `MissionPlugin`(관찰→판단→실행→완료→기록→리셋, 훅만 채운다) ·
`self.robot.*`(원시 연산). 미션의 공통 설정 `max_episodes`·`episode_timeout_s`·`settle_s`·`dry_run` 은
자동으로 붙는다.

### 화면 카드 (`kv.page_card`)

플러그인이 상태 KV 에 `page_card` 를 올리면 그 `page` 의 화면이 카드 하나로 그린다. 지금 자리는 하나다 —
`recording`: **녹화가 도는 동안** 수집 화면 왼쪽 칸(미리보기를 켰으면 그 아래). 녹화 시작 전·끝난 뒤에는 보이지 않는다.
Studio 는 플러그인 이름을 모른다 — 돌고 있는 플러그인(인스턴스 포함) 중 `page_card` 를 올린 것을 모두 그리고, 없으면 화면은 그대로다.
지우려면 `page_card=None`.

```python
self.state(page_card={
    "page": "recording",            # 필수. 이 화면에만 뜬다
    "headline": "다시 찍기 권장",     # 필수. 큰 글자 한 줄
    "key": "ep3@1765432100",        # 어느 카드인지 — 버튼 실패 문구가 이 카드에 묶인다 (없으면 내용 전체)
    "level": "redo",                # good · note · check · redo · info (테두리 색, 기본 info)
    "title": "녹화 점검",            # 작은 글자 (기본: 플러그인 이름)
    "subtitle": "방금 찍은 에피소드",
    "lines": ["시작 후 3.4초 동안 움직이지 않았습니다"],
    "note": "리셋이 끝나면 버튼이 바뀝니다",
    "actions": [{"command": "mark", "label": "나중에 지울 목록에 넣기", "enabled": True}],
})
```

- 버튼은 `POST /api/plugins/<이름>/command` 로 `on_command(command, {})` 를 부른다. **매니페스트 `commands` 에 있는 것만** 간다(아니면 400).
  누른 뒤에는 카드 내용이 바뀔 때까지, 길어야 10초 동안 버튼을 잠근다 — 명령을 받으면 카드를 고쳐 올린다.
- `headline` 이 없거나 `page` 가 다르면 그리지 않는다. 나머지는 한도 안으로 자른다: `lines` 6줄, `actions` 3개,
  `title` 60자, 버튼 글자 40자, 그 밖의 글자 300자. 모르는 `level` 은 `info`. 지난 실행이 남긴 카드는 그리지 않는다.
- 글자는 글자로만 그린다(HTML 아님). 매니페스트 문구처럼 원문 한국어로 쓴다 — 화면이 사전에서 옮기고, 없으면 원문 그대로다.
- 화면은 `GET /api/plugins/cards?page=recording` 을 2초마다 읽는다 — 매 프레임 바꾸지 않는다. 연달아 세 번 못 읽으면 카드를 내린다.

권한 범위 이름의 정본은 `GET /api/plugins/scopes` (코드: `backend/app/core/plugin_scopes.py`).
범위 밖 호출은 **403** 이고 본문 `detail` 이 무엇을 더해야 하는지 말한다. `"*"` 도 `/api/auth/*` 는 못 간다.

## 하지 말 것

- **플랫폼 소스를 고치지 않는다.** 플러그인 작업은 `plugins/<name>/` 과 `backend/tests/test_<name>_plugin.py` 안에서 끝난다.
  필요한 호출·권한·화면 자리가 없으면 이슈로 요청하고, 플랫폼 API 가 먼저 나간 뒤에 만든다 — 순서는 플랫폼 API → 플러그인이다
  ([개발 안내서 §7](../docs/plugin-developer-guide.md#7-지켜야-할-것)). 찾은 플랫폼 버그는 따로 낸다.
- **데이터셋 폴더를 경로로 박지 않는다.** REST(`datasets.read`·`datasets.write`)를 먼저 쓴다. 파일을 꼭 직접 만져야 하면
  `datasets.files` 를 선언하고 `self.env.lerobot_dir` 를 받는다 — 그때 잠금·형식 호환·원본 보호·뒷정리는 **플러그인 책임**이고,
  그걸로 생긴 데이터셋 문제는 플랫폼 버그로 받지 않는다.
- **장치를 직접 열지 않는다.** `/dev/video*`·CAN·RealSense 는 호스트 데몬이 독점한다. 카메라는 세그먼트로만.
- **팔을 직접 움직이지 않는다.** shm 명령 세그먼트·CAN 에 쓰지 않는다. 추론(REST)을 통해서만. 상태는 `self.arm()` 으로 읽기만 한다.
- **`/api/auth/*` 를 부르지 않는다.** 토큰이 `*` 라도 403 이다.
- **블로킹 대기를 쓰지 않는다.** `time.sleep` 대신 `self.sleep` — SIGTERM 에 바로 멈춰야 E-stop 뒤처리가 깨끗하다.
- **특정 검출 모델의 브랜드 이름을 쓰지 않는다** (파일·식별자·문구 전부 — `backend/tests/test_no_model_branding.py` 가 트리 전체를 막는다). 대체어는 `detector`.
- **ultralytics 를 번들 플러그인에 넣지 않는다** (AGPL). 사용자 플러그인은 사용자 몫이다.
- 화면 문구(`title`·`label`·`description`·로그)는 **한국어 원문**으로 쓴다 — 화면이 번역한다.

## 검증 순서 — 전부 터미널

```bash
piper-plugin new  plugins/my-thing --template loop|mission|detector|dashboard   # 틀 (dashboard = 정적 자기 화면 + E-stop 버튼)
piper-plugin check plugins/my-thing [--api http://127.0.0.1:8000] [--json]  # 매니페스트·entry·권한 범위. --json 은 기계가 읽는 결과(ok·errors[])
piper-plugin run  plugins/my-thing --camera watch=<스트림> [--arm follower=can0] \
    --api http://127.0.0.1:8000 [--config '{"conf":0.4}'] [--dry-run] # 게이트웨이가 켤 때와 같은 진입점
curl -X POST localhost:8000/api/plugins/install -H 'content-type: application/json' \
    -d '{"path":"/abs/plugins/my-thing","replace":true}'               # 설치 · 고친 뒤 다시 깔기(업데이트)
curl -X POST localhost:8000/api/plugins/my-thing/start -H 'content-type: application/json' \
    -d '{"config":{},"cameras":{"watch":"<스트림>"},"arms":{"follower":"can0"}}'   # 게이트웨이에서
```

- 살아 있는 스트림 이름: `GET /api/vision/segments`. 검출 결과 확인: `GET /api/vision/detections`.
  상태를 내는 팔: `GET /api/plugins/topics` 의 `arms`.
- **업데이트**는 `replace: true`(zip 은 `?replace=true`) — 폴더만 바뀌고 저장 설정·실행 기록·인스턴스·venv 는 남는다.
  `requirements.txt` 나 `python:` 이 바뀌었으면 [의존 설치] 를 다시 한다(응답 `updated.deps_reset`). 도는 중이면 409.
- `run` 에 `--api` 가 없으면 `self.api`/`self.robot` 호출은 `ApiUnavailable` — 카메라·버스·모델만 시험하는 모드다.
- 미션은 `--dry-run` 으로 로봇 없이 루프만 돌려 저널(`.runtime/runs/*.jsonl`)을 본다.
- 테스트는 `backend/tests/test_plugin_sdk.py`·`test_plugins.py` 가 기준이다 — 예제 매니페스트는 전부 거기서 읽힌다.
- **웹 채팅의 개발 모드**(🤖 → 개발)도 같은 순서를 돈다 — 단 `run` 은 `--api` 없이 드라이런만 되고(가드), 설치는 사람이 플러그인 페이지에서 한다.
- **코딩 에이전트는 스킬로 간다** — Claude Code 에서 "플러그인 만들어/고쳐" 라고 하면 `.claude/skills/piper-plugin` 이 이 순서를 안다.
  `plugins/` 아래 파일을 저장하면 훅(`tools/hooks/plugin-check.sh`)이 `check --json` 을 자동으로 돌려 깨진 매니페스트를
  바로 되돌려 준다 ([feature/agent-cli.md](../feature/agent-cli.md) §4-2).

## 번들 예제

| 폴더 | 층 | 보여 주는 것 |
|---|---|---|
| `hello/` | 없음(SDK 미사용) | 환경변수·토큰·상태 KV 의 최소 배선 |
| `detect-and-start/` | 1층 | 검출기 안에 두고, 보이면 추론 시작·사라지면 정지 |
| `zone-guard/` | 1층 | ROI 침입 → 일시정지/E-stop, 비면 재개 |
| `grasp-guard/` | 1층 | 관절 토크로 "물체를 누른다" 를 잡아 드라이버가 끊기 전에 원위치 리셋, 못 돌아오거나 반복되면 일시정지. 카메라 없이 `robot.read` 부하 조회 + 팔 상태만 |
| `recycling/` | 2층 | 검출 → LLM 판단 → task → 저널. `MissionPlugin` 의 참고 구현. 외부 API 미션 타입 `recycling` |
| `detector/` | 1층 | 카메라 여러 대를 한 모델로 훑는 검출기. 검출 페이지의 뒷단. 둘 이상은 인스턴스(`detector:cam2`) |
| `ui-demo/` | 1층 | `ui: server` — 자기 FastAPI 서버(HTTP·WS)를 소켓에 띄워 게이트웨이 뒤로 프록시. 포트를 고르지 않는다 |
| `size-grader/` | 1층 | `detector` 의 검출을 **입력 슬롯**으로 받아 크기 등급을 토픽 `grades` 로 — 플러그인 배선의 실례 |
| `barcode/` | 1층 | 바코드·QR 을 읽어 검출 `barcode`(label = 읽은 글자)로. 디코더는 zxing-cpp — `python: venv` + `requirements.txt` 의 실례 |
