# 플러그인 개발 시작하기 — 처음 만드는 사람을 위한 안내

PIPER 위에 자기 파이썬 코드를 얹으려는 개발자를 위한 문서다. 이 저장소를 받아 일하는 사람이든,
자기 저장소에서 따로 만드는 사람이든 같다. 파이썬은 알지만 PIPER 의 내부 구조는 모른다고 가정한다.

이 문서는 **길 안내**다. 정본은 따로 있다:

| 문서 | 무엇 |
|---|---|
| [plugins/README.md](../plugins/README.md) | **계약 정본** — SDK 표 한 장·하지 말 것·검증 순서. 이 문서와 다르면 그쪽이 맞다 |
| [feature/plugins.md](../feature/plugins.md) | 설계 전체와 그렇게 정한 이유 |
| [feature/plugin-external-repo.md](../feature/plugin-external-repo.md) | 이 저장소 밖에서 만드는 길 — 지금 되는 것과 앞으로 생길 것 |

> 기준: **v0.5.28**(2026-12-07 기준 최신 릴리스). 그다음 릴리스에서 바뀌는 곳은 본문에 따로 적었다(§10).

---

## 0. 요약

- 플러그인은 **폴더 하나**다 — `plugin.yaml`(이름·설정 항목·권한) + `main.py`.
- 게이트웨이(로봇 PC 의 웹 서버)가 플러그인을 **별도 프로세스**로 띄우고, 사람이 웹의 **플러그인** 페이지에서 켜고 끈다.
- 카메라는 **공유 메모리**로 읽고, 팔은 **추론을 켜고 끄는 REST 호출로만** 움직인다. 장치를 직접 열지 않는다.
- 개발 순서는 `new` → `check` → `run` → 설치(zip) → 화면에서 시작이다. 전부 터미널에서 돌릴 수 있다.

---

## 1. 플러그인이 도는 구조

![플러그인이 도는 구조 — 게이트웨이가 띄우고, 공유 메모리에서 읽고, REST 로 추론을 부탁하고, 버스로 화면에 낸다](images/plugin-architecture.svg)

그림의 파란 번호가 플러그인 한 번의 흐름이다:

1. **띄운다** — 사람이 화면에서 시작을 누르면 게이트웨이가 플러그인을 별도 프로세스로 띄우고, 설정·카메라
   슬롯·실행 토큰을 환경변수로 넘긴다.
2. **읽는다** — 플러그인은 카메라 프레임과 팔 상태를 `/dev/shm` 공유 메모리에서 읽는다. 카메라를 여는 것은
   camerad·rsd, 팔을 쥔 것은 robotd 이고, 플러그인은 그들이 올린 것을 읽기만 한다.
3. **부탁한다** — 할 일이 정해지면 게이트웨이 REST 를 부른다(토큰 범위 안에서만).
4. **움직인다** — 게이트웨이가 추론을 켜거나 끄고 지시문(task)을 바꾼다. 팔은 추론이 낸 액션으로만 움직인다.
5. **보인다** — 상태·프리뷰·검출을 Redis 버스에 올리면 화면의 출력 탭이 그린다.

브라우저는 0.5초마다 heartbeat 를 보내고, 게이트웨이가 그 시각을 버스에 적는다. estopd 는 그것이 2초 끊기거나
E-stop 이 눌리면 추론·녹화·플러그인을 한꺼번에 죽인다(빨간 표시).

이 구조에서 나오는 규칙 다섯 가지:

1. **장치를 열지 않는다.** `/dev/video*`·CAN·RealSense 는 호스트 데몬이 혼자 쥐고 있다. 플러그인이 열면
   수집·추론의 카메라를 빼앗는다. 카메라는 `self.camera()` 로 세그먼트만 읽는다.
2. **팔은 추론으로만 움직인다.** 플러그인이 하는 일은 "어느 체크포인트로 추론을 켤지, 어떤 지시문(task)을
   줄지, 언제 멈출지" 를 정하는 것이다. 관절 상태는 `self.arm()` 으로 **읽기만** 한다.
3. **REST 는 토큰 범위 안에서만 된다.** 게이트웨이가 실행마다 토큰을 만들어 주고, `plugin.yaml` 의
   `permissions` 에 적은 범위 밖의 경로는 **403** 이다.
4. **플러그인은 E-stop 대상이다.** E-stop 을 누르거나 브라우저의 heartbeat 가 끊기면(창을 닫는 것 포함)
   추론·녹화와 함께 플러그인도 죽는다.
5. **게이트웨이가 재시작되면 플러그인은 정지 상태가 된다.** 자동으로 다시 붙지 않는다 — 사람이 다시 시작한다.

---

## 2. 준비

### 2-1. 어디서 개발하나

| 자리 | 되는 것 | 안 되는 것 |
|---|---|---|
| **로봇 PC**(게이트웨이가 도는 기계, SSH 로 접속) | 전부 — 진짜 카메라 프레임, 버스, REST | — |
| 시뮬레이션이 도는 PC | 로봇 PC 와 같다. 시뮬 카메라(`sim_*`)·시뮬 팔이 실물과 같은 세그먼트를 낸다 | 실물 반응 |
| 노트북(게이트웨이 없음) | 코드 작성, `new`, `check` | `run` 이 카메라·버스를 못 읽는다(§10 에서 바뀐다) |

**지금은 로봇 PC(또는 시뮬 PC)에서 `run` 까지 해 보는 것이 기본이다.** 노트북에서 쓰고 로봇 PC 로
옮겨 돌려도 된다.

### 2-2. 로봇의 버전 확인

플러그인은 내가 깐 SDK 가 아니라 **로봇의 게이트웨이에 들어 있는 SDK** 로 돈다. 그래서 개발용 SDK 를
로봇과 같은 버전으로 맞춘다.

- 화면: **설정 → 서비스** 탭의 버전 카드
- API: `curl -s http://<로봇 주소>/api/system/version` → `gateway.version` (예: `v0.5.28`)

### 2-3. SDK 설치

PyPI 배포는 아직이다(§10). 지금은 공개 저장소의 **릴리스 태그**에서 SDK 세 패키지를 깐다.

```bash
TAG=v0.5.28                          # 2-2 에서 본 로봇 버전
git clone --depth 1 --branch $TAG https://github.com/WeGo-Robotics/wego-piper-web.git ~/piper-src

python3 -m venv ~/.venvs/piper-plugin-dev      # 파이썬 3.10 이상
source ~/.venvs/piper-plugin-dev/bin/activate
pip install --no-compile ~/piper-src/bus ~/piper-src/shm ~/piper-src/plugin   # 다음 릴리스부터 plugin-sdk
pip install opencv-python-headless             # 프리뷰 인코딩에 쓴다 — SDK 의존에 빠져 있다

piper-plugin --help                            # new · check · run 이 보이면 끝
```

- **SDK 폴더 이름은 v0.5.28 까지 `plugin/`, 그다음 릴리스부터 `plugin-sdk/` 다.** 번들 플러그인이 든
  `plugins/` 와 헷갈려 바꿨다. 깔리는 패키지(`piper_plugin`)와 명령(`piper-plugin`)은 그대로다.
- ⚠ **`--no-compile` 을 빼지 않는다** (v0.5.28 까지). 빼면 `piper-plugin new` 가 `UnicodeDecodeError`
  로 죽고 반쯤 만든 폴더가 남는다. 그다음 릴리스에서 고쳐졌다.
- `opencv-python-headless` 를 안 깔면 `publish_preview()` 를 부르는 순간 `No module named 'cv2'` 가 난다.
  게이트웨이에는 이미 깔려 있으므로 개발 기계에서만 필요하다.
- 검출 모델(`self.detector()`)을 쓰는 플러그인을 터미널에서 돌리려면 `torch`·`transformers` 도 필요하다.
  무거우면 터미널 실행은 건너뛰고 설치한 뒤 화면에서 확인한다.
- `python: system` 플러그인은 게이트웨이 컨테이너의 파이썬(**3.13**)과 패키지로 돈다. 무엇이 깔려 있는지는
  `GET /api/system/version` 의 `container` 에 나온다(torch·transformers·opencv·numpy 등).

---

## 3. 첫 플러그인 — 카메라를 읽어 화면에 띄우기

아래 순서는 로봇 PC 에서 그대로 따라 해서 확인한 것이다.

### 3-1. 틀 만들기

```bash
mkdir -p ~/work && cd ~/work
piper-plugin new my-first --template loop
```

| 템플릿 | 이럴 때 고른다 |
|---|---|
| `loop` | 반복 함수 하나로 무엇이든 한다. 처음엔 이것을 고른다 |
| `mission` | 한 번의 작업 사이클(관찰 → 판단 → 실행 → 완료 → 기록)을 정해진 횟수만큼 반복할 때 (§4) |
| `detector` | 카메라에서 물체를 검출해 버스에 올린다 |
| `dashboard` | 자기 화면(정적 HTML)을 가진다. E-stop 버튼이 기본으로 들어 있다 |

- `new` 는 **없는 폴더나 빈 폴더**에만 만든다.
- **폴더 이름이 곧 플러그인 이름(`name`)이다.** 둘이 다르면 `check`·`run` 이 거절한다.
  이름은 영문자·숫자·`_`·`-`, 40자까지다.

### 3-2. 무엇이 생겼나

`plugin.yaml` — 게이트웨이와 화면이 읽는 선언:

```yaml
name: my-first
version: 0.1.0
title: "my-first"                     # 카드 제목
description: "카메라를 읽어 무언가 하고 상태를 올린다"
entry: main.py
python: system                        # 게이트웨이와 같은 파이썬

cameras:                              # 카메라 슬롯 — 시작할 때 사람이 스트림을 고른다
  - { key: cam, label: "카메라", required: true }

config:                               # 설정 항목 — 화면이 폼으로 그린다
  - { key: interval_s, kind: number, default: 0.5, min: 0.05, max: 10, step: 0.05, label: "주기(초)" }

permissions:                          # 부를 수 있는 REST 범위 (§6)
  - activity.read

resources: { gpu: false, heartbeat: false }

outputs:                              # 화면에 무엇을 그릴지 알려 준다
  previews: ["det_my-first"]          # det_ 로 시작해야 출력 탭에 보인다 (§3-3)
  state:
    - { key: frames, label: "프레임" }
```

`main.py` — 실제로 도는 코드:

```python
from piper_plugin import Plugin

class Main(Plugin):
    def setup(self):                     # 시작할 때 한 번
        self.cam = self.camera("cam")    # plugin.yaml 의 cameras.key
        self.frames = 0

    def loop(self):                      # 끝나면 바로 다시 불린다
        got = self.cam.read_new(timeout_s=1.0)
        if got is None:
            self.state(phase="waiting_camera")
            return
        frame, seq, ts = got             # frame 은 BGR numpy 배열
        self.frames += 1
        self.publish_preview(f"det_{self.name}", frame)
        self.state(phase="running", frames=self.frames)
        self.sleep(float(self.config["interval_s"]))

    def teardown(self):                  # 정지·E-stop 때 한 번 — 켜 둔 추론을 끄는 자리
        pass

if __name__ == "__main__":
    raise SystemExit(Main.main())
```

SDK 가 대신 해 주는 것: 환경변수·설정 읽기(`self.config` 에 기본값이 채워져 있다), SIGTERM 을 받으면
`teardown()` 호출, `loop()` 에서 난 예외를 로그로 남기고 1초 뒤 재시도, 상태 값을 주기적으로 다시 올려
화면에서 사라지지 않게 하기, 카메라 데몬이 재시작해도 세그먼트를 다시 열기.

### 3-3. 프리뷰 이름 — `det_` 로 시작한다

⚠ **프리뷰 이름은 `det_` 로 시작해야 화면에 보인다.** 화면은 `/api/vision/preview/<이름>` 으로 버스의
`det_<이름>` 키를 읽는다. 번들 플러그인도 템플릿도 전부 `det_{self.name}` 으로 올린다.

**v0.5.28 SDK 의 `loop` 틀은 이 규칙을 안 지킨다** — `my-first_cam` 으로 올려 출력 탭에 아무것도 안 나온다
(다음 릴리스에서 고쳐졌다). 그 SDK 로 만들었다면 위 3-2 와 같아지도록 두 곳을 고친다:
`main.py` 의 `publish_preview(f"{self.name}_cam", …)` → `publish_preview(f"det_{self.name}", …)`,
`plugin.yaml` 의 `previews: ["my-first_cam"]` → `previews: ["det_my-first"]`.

### 3-4. 검사

```bash
piper-plugin check my-first
piper-plugin check my-first --api http://127.0.0.1:8000     # 로봇 PC 에서 — 권한 이름까지 게이트웨이에 물어본다
```

```
✓ my-first v0.1.0 — my-first
  entry: main.py  python: system  cameras: ['cam']  arms: []
  permissions: ['activity.read']  gpu: False  heartbeat: False
  권한 범위: 게이트웨이와 맞다
```

`--json` 을 붙이면 `{"ok": true, "errors": [...], ...}` 한 줄로 나온다. 스크립트나 코딩 에이전트가 읽는 형식이다.
YAML 문법 오류는 줄 번호와 함께 나온다.

### 3-5. 터미널에서 돌리기

먼저 살아 있는 카메라 스트림 이름을 찾는다.

```bash
curl -s http://127.0.0.1:8000/api/vision/segments
# {"segments": ["dev_video6", "rs_230322270908_color", "sim_top", ...]}
```

```bash
piper-plugin run my-first --camera cam=dev_video6 --api http://127.0.0.1:8000
```

- 게이트웨이가 화면에서 켤 때와 **같은 진입점**으로 돈다. 터미널에서 되면 화면에서도 된다.
- 다른 터미널에서 프리뷰를 확인한다: `curl -o p.jpg http://127.0.0.1:8000/api/vision/preview/my-first` → JPEG.
- `Ctrl+C` 로 멈추면 `teardown()` 을 거쳐 `종료 (signal 2)` 가 찍힌다.
- `--api` 를 빼면 REST 호출(`self.api`·`self.robot`)만 `ApiUnavailable` 로 실패하고, 카메라·버스는 그대로 돈다.
- 설정을 바꿔 보려면 `--config '{"interval_s": 0.2}'`, 팔 상태를 읽으려면 `--arm follower=can0` 을 붙인다.
- ⚠ 게이트웨이에 **로그인이 켜져 있으면** 터미널 실행의 REST 호출은 401 이다. 실행 토큰은 게이트웨이가
  화면에서 시작할 때만 발급한다. 그럴 때는 설치해서 화면에서 확인한다.

### 3-6. 로봇에 설치하기

**화면에서 (기본):** 왼쪽 메뉴 **통합 → 플러그인** → 위쪽의 **zip 업로드** 또는 **폴더로 설치**.

zip 은 이렇게 만든다. 루트에 `plugin.yaml` 이 있거나, 폴더 **하나**가 그것을 품은 모양이면 된다
(GitHub 의 "Download ZIP" 도 이 모양이다).

```bash
cd ~/work
zip -r my-first.zip my-first -x '*/__pycache__/*' '*/.runtime/*'
# git 저장소라면: git archive --prefix=my-first/ -o my-first.zip HEAD
```

- 이름은 폴더가 아니라 `plugin.yaml` 의 `name` 에서 읽는다. `.git`·`.venv`·`.runtime`·`__pycache__` 는 설치에서 빠진다.
- **폴더로 설치**는 게이트웨이 프로세스가 보는 경로여야 한다. 도커로 설치한 로봇에서는 호스트 경로가
  컨테이너 안에서 안 보이므로 zip 을 쓰는 것이 간단하다.

**터미널에서:**

```bash
ROBOT=http://<로봇 주소>      # 도커 설치 로봇은 포트 없이(80), 소스 설치 개발 기계는 :8000
curl -X POST "$ROBOT/api/plugins/install/zip?replace=true" --data-binary @my-first.zip
```

로그인이 켜진 로봇이면 먼저 세션 쿠키를 받는다. 비밀번호가 셸 이력에 남지 않게 한다:

```bash
read -rsp '비밀번호: ' PW; echo
printf '{"password":"%s"}' "$PW" | curl -s -c ~/.piper-cookie -H 'content-type: application/json' \
     --data @- "$ROBOT/api/auth/login"
curl -b ~/.piper-cookie -X POST "$ROBOT/api/plugins/install/zip?replace=true" --data-binary @my-first.zip
```

### 3-7. 화면에서 시작하기

플러그인 목록에 카드가 생긴다. **열기** → 상세 페이지:

| 탭 | 하는 일 |
|---|---|
| **설정** | 카메라 슬롯에 스트림을 고르고(`cam` → `dev_video6`), `config` 항목을 채운다. 값은 저장돼 다음 시작에 다시 쓰인다. 도는 동안에는 잠긴다 |
| **출력** | 프리뷰(`det_…`)·상태 값·검출 결과. 기본 탭 |
| **로그** | `print`·`self.log` 출력과 예외 |

제목 줄의 **시작**을 누른다. 출력 탭에 카메라 그림과 `프레임` 숫자가 올라가면 첫 플러그인이 완성된 것이다.

---

## 4. 무엇을 만들 수 있나 — 층 고르기

| 층 | 쓰는 것 | 맞는 일 | 참고 예제 |
|---|---|---|---|
| 1. `Plugin` | `setup()` · `loop()` · `teardown()` | "물체가 보이면 추론 시작", 영역 감시, 검출기, 측정 | `detect-and-start` · `zone-guard` · `grasp-guard` · `detector` |
| 2. `MissionPlugin` | 훅 `observe()` · `decide()` · `done()` · `record()` · `reset()` | 작업 사이클 반복 — 보고, 판단하고, 지시문을 주고, 끝났는지 보고, 기록 | `recycling` |
| 3. 원시 연산 | `self.robot.*` · `self.detections()` · `self.judge()` … | 위 두 층의 재료. 직접 써도 된다 | — |

SDK 를 아예 안 써도 된다. 게이트웨이가 넘기는 환경변수(`PIPER_PLUGIN_CONFIG`·`PIPER_API_BASE`·
`PIPER_API_TOKEN` 등)만 읽으면 `requests`·`urllib` 로 충분하다 — `plugins/hello` 가 그 예다.

### 자주 쓰는 SDK 호출

전체 표는 [plugins/README.md](../plugins/README.md#계약--한-장) 에 있다. 처음에 쓰는 것만 추렸다:

```python
frame, seq, ts = self.camera("cam").read_new(timeout_s=1.0) or (None, None, None)   # 새 프레임 (BGR)
st = self.arm("follower").read()          # 관절 -100..100, 그리퍼 0..100 (정규화 값, 읽기 전용)
self.state(phase="watching", seen=3)      # 화면의 상태 값 (바뀐 키만 줘도 된다)
self.publish_preview(f"det_{self.name}", frame)
det = self.detections("detector", fresh_s=1.0)   # 다른 검출기가 올린 최신 검출 (.objects .count(label))

r = self.robot.start_inference(self.config["checkpoint"], self.camera_mapping())  # 권한 inference.start
if r.status == 409:                       # 배타 — 학습 중이거나 이미 무언가 돈다
    self.log.warning("추론 시작 거부: %s", r.detail)
self.robot.set_task("put the apple in the left bin")   # 언어 정책에 지시문 — 권한 params.write
self.robot.stop_inference()               # 권한 inference.stop

self.sleep(0.5)                           # time.sleep 대신 — 정지 신호에 바로 깬다
self.stop("할 일 끝")                     # teardown() 을 거쳐 끝낸다
```

- REST 호출은 예외를 던지지 않고 `Response` 를 돌려준다. `r.ok`·`r.status`·`r.json()`·`r.detail` 로 분기한다.
- 추론을 켠 플러그인은 `teardown()` 에서 끈다. 정지·E-stop 때 반드시 불린다.

### `MissionPlugin` 을 쓸 때 알아 둘 것

- `decide(ctx)` 만 반드시 구현한다. `Decision.task("…")`(지시문) · `Decision.skill("이름")`(언어를 안 읽는
  정책이면 체크포인트를 바꾼다) · `Decision.skip("사유")` 중 하나를 돌려준다.
- 시작 전에 검사한다: **추론이 돌고 있어야 하고**, 정책이 지시문을 읽거나 `skills` 표가 있어야 한다.
  아니면 "추론이 돌고 있지 않다" 같은 사유로 바로 끝난다.
- 공통 설정 `max_episodes`·`episode_timeout_s`·`settle_s`·`dry_run` 은 매니페스트에 안 적어도 폼에 붙는다.
- **드라이런**: `piper-plugin run my-mission --dry-run --camera …` 는 로봇에 아무것도 보내지 않고 사이클만 돈다.
  회차 기록이 `my-mission/.runtime/runs/*.jsonl` 에 남는다.

---

## 5. `plugin.yaml` 항목

모양의 정본은 SDK 의 [manifest.py](../plugin-sdk/piper_plugin/manifest.py) 다. `check` 와 게이트웨이가 같은 모델을 쓴다.

| 항목 | 뜻 |
|---|---|
| `name` · `version` · `title` · `description` | 이름(= 폴더 이름)·버전·카드 제목·설명 |
| `entry` | 실행할 파일. 기본 `main.py` |
| `python` | `system`(게이트웨이 파이썬 그대로) · `venv`(게이트웨이 패키지를 물려받고 `requirements.txt` 를 더 깐다) · `venv-isolated`(물려받지 않는다 — torch 버전이 달라야 할 때) |
| `cameras` · `arms` | 카메라·팔 슬롯 `{key, label, required}`. 시작할 때 사람이 고르고, 코드는 `key` 로만 부른다 |
| `config` | 설정 폼. `kind`: `number`·`bool`·`text`·`select`(`options`)·`model`·`dataset`·`camera` — 뒤의 셋은 화면이 선택기로 채운다 |
| `permissions` | REST 범위 (§6) |
| `resources` | `gpu: true`(학습과 동시에 못 돈다, 다른 GPU 사용자와는 경고만) · `heartbeat` (§7) · `memory`·`cpu` 제한 |
| `outputs` | `previews`·`detections`·`topics`·`state` — 화면이 무엇을 그릴지 |
| `inputs` | 다른 플러그인의 검출·토픽을 받는 슬롯. 실례 `size-grader` |
| `ui` | 자기 화면: `ui/`(정적 폴더) 또는 `server`(SDK `serve_ui(app)`) — "UI 보기" 버튼이 새 창으로 연다. 실례 `ui-demo`, 템플릿 `dashboard` |
| `commands` | 상세 페이지에 버튼이 생기고 누르면 `on_command(name, args)` 가 불린다 |
| `mission` · `multi_instance` | 외부 API 미션 타입으로 쓸 플러그인 · 같은 코드를 카메라마다 여럿 띄우기 |
| `requires` | 필요한 게이트웨이 버전 `{ piper: ">=0.5.28" }` — 따옴표 필수. v0.5.28 다음 릴리스부터 검사한다(§10). 옛 게이트웨이는 이 항목을 무시하므로 미리 적어 둬도 된다 |

**의존 패키지가 필요하면** `python: venv` 와 `requirements.txt` 를 둔다. 설치한 뒤 상세의 설정 탭에서
**[의존 설치]** 를 한 번 눌러야 시작된다. ⚠ `requirements.txt` 에 SDK(`piper_bus`·`piper-shm`·`piper_plugin`)를
**적지 않는다** — 게이트웨이의 SDK 를 가려 버스 계약이 어긋난다(다음 릴리스부터 설치가 거절된다).

---

## 6. 권한 범위

`permissions` 에 적은 범위의 경로만 통과한다. 이름의 정본은 `GET /api/plugins/scopes` 다.

| 범위 | 열리는 것 |
|---|---|
| `inference.start` · `inference.stop` · `inference.read` | 추론 시작·정지, 상태·정책 종류 조회 |
| `params.write` · `params.read` | 지시문(task)·목표 위치·일시정지·재개·리셋·정책 전환 |
| `recording.start` · `recording.stop` · `recording.control` · `recording.read` | 녹화 |
| `vision.read` · `vision.judge` · `vision.control` | 검출 조회 · LLM 판단 · 검출기 시작·정지 |
| `eval.write` · `eval.read` | 평가 기록 |
| `robot.read` | 말단 자세·관절 부하(토크) — 읽기만 |
| `activity.read` · `models.read` · `plugins.read` | 지금 도는 활동 · 모델 목록 · 플러그인 목록 |
| `datasets.read` | 데이터셋 목록·상세(에피소드 표·영상 위치)·영상·편집 상태 |
| `datasets.write` | 데이터셋 **사본** 만들기 — `/edit`(`new_repo_id` 필수, `delete_episodes`·`remove_features`)·`/delta`·`/trim`(에피소드마다 남길 프레임 범위). 편집 유닛으로 돌아 녹화·추론과 배타(겹치면 409). 원본은 못 고친다 |
| `*` | 전부. 카드에 눈에 띄는 배지로 보인다. 그래도 `/api/auth/*`(로그인·비밀번호)와 장치 확장 추가는 못 간다 |

- 범위 밖 호출은 **403** 이고, 본문 `detail` 이 무엇을 더해야 하는지 말한다.
- **`datasets.files` 는 REST 범위가 아니라 선언이다.** 적으면 게이트웨이가 데이터셋 폴더를 `self.env.lerobot_dir` 로
  넘긴다. ⚠ **플랫폼은 그 경로가 맞다는 것만 보장한다** — 잠금(녹화·편집과 겹치지 않기)·형식 호환·원본 보호·
  반쯤 쓴 폴더 정리는 플러그인 책임이고, 이걸로 생긴 데이터셋 문제는 플랫폼 버그로 받지 않는다. 카드에 노란 배지로
  보인다. `datasets.read`·`datasets.write` 로 되면 그쪽을 쓴다 ([feature/plugins.md §5-1](../feature/plugins.md#5-1-데이터셋--두-길-2026-12-17-7)).
- E-stop(`self.robot.estop()`)과 heartbeat 는 범위 없이 언제나 열려 있다.
- 필요한 것만 적는다. 설치하는 사람이 카드에서 이 목록을 보고 판단한다.

---

## 7. 지켜야 할 것

| 하지 말 것 | 이유 |
|---|---|
| 플러그인을 위해 **플랫폼 소스를 고친다** — `plugins/<이름>/` 밖 전부(`frontend/`·`backend/`·`wrapper/`·`plugin-sdk/` …) | 플러그인은 깔고 빼는 단위인데 플랫폼에 넣은 코드는 플러그인을 빼도 남는다. 필요한 것이 없으면 먼저 요청한다 (아래 "SDK 에 없는 것이 필요하면") |
| 카메라·CAN·RealSense 장치를 직접 연다 | 데몬이 독점한다. 열면 수집·추론이 카메라를 잃는다 |
| shm 명령 세그먼트나 CAN 에 써서 팔을 움직인다 | 안전 필터·배타·E-stop 을 우회한다. 팔은 추론으로만 움직인다 |
| `time.sleep` 으로 오래 기다린다 | 정지 신호에 늦게 반응해 E-stop 뒤처리가 지저분해진다. `self.sleep` 을 쓴다 |
| 자기 화면에서 `alert`·`confirm`·`prompt` 를 쓴다 | 같은 출처 팝업은 메인 창과 스레드를 같이 써서 heartbeat 가 멈춘다 → 2초 넘으면 추론·녹화가 SIGKILL. 화면 안의 모달을 쓴다 |
| 자기 화면을 위해 포트를 연다 | 로그인 밖으로 새고 방화벽·주소가 얽힌다. `ui:` 로 게이트웨이 뒤에 붙인다 |
| `/api/auth/*` 를 부른다 | 토큰이 `*` 여도 403 이다. 로그인 설정은 사람이 한다 |
| 특정 검출 모델의 브랜드 이름을 파일·식별자·문구에 쓴다 | 이 저장소에서는 테스트가 막는다. 대체어는 `detector` |
| ultralytics 를 번들 플러그인에 넣는다 | AGPL. 직접 만든 플러그인에 무엇을 쓸지는 만든 사람이 판단한다 |

**화면 문구**(`title`·`label`·`description`·상태 이름)는 한국어 원문으로 쓴다. 화면이 사전에서 번역하고,
사전에 없으면 원문이 그대로 나온다. 플러그인이 자기 번역을 싣는 길은 아직 없다.

**heartbeat 와 무인 운용.** 기본은 "사람이 보고 있을 때만 돈다" 이다 — 브라우저를 닫으면 플러그인도 선다.
`resources.heartbeat: true` 면 SDK 가 직접 heartbeat 를 보내므로 **이 플러그인이 도는 동안은 브라우저가
없어도 추론·녹화가 계속 돈다.** 무인 운용이 목적일 때만 켜고, 사람이 누를 수 있는 E-stop 을 따로 갖춘다.

### SDK 에 없는 것이 필요하면 — 플랫폼 API 가 먼저다

**순서는 플랫폼 API → 플러그인이다.** 플러그인이 쓸 호출·권한·화면 자리가 플랫폼에 먼저 생기고, 플러그인은
그것만 써서 만든다. 없다고 해서 플러그인 작업 안에서 플랫폼 소스를 고치지 않는다.

플랫폼에 플러그인 하나를 위한 코드를 넣으면 이렇게 된다.

- 플러그인을 빼도 그 코드가 남는다. 플러그인은 zip 하나로 깔고 빼는 단위다.
- 플랫폼 화면이 **버전이 따로 도는** 플러그인의 응답 모양에 묶인다. 한쪽만 올리면 깨지고, `requires` 는
  그 방향을 검사하지 못한다.
- 다음 플러그인이 그것을 선례로 삼는다.

필요한 것이 없을 때 하는 일:

1. **플러그인 안에서 되는지 먼저 본다** — 자기 화면(`ui:`), `self.state`, 버스 토픽, 지금 있는 권한 범위(§6).
2. **안 되면 이 저장소의 이슈로 요청한다.** 적을 것은 셋이다 — 무엇을 하려는가, 무엇이 없어서 막히는가,
   쓰고 싶은 모양(호출·권한 범위·화면의 어느 자리). 구현을 같이 올리지 않는다.
3. **플랫폼 PR 이 따로, 먼저 나간다.** API 의 이름·모양은 플랫폼 쪽이 정한다 — 한 플러그인이 아니라 다음
   플러그인들도 쓸 꼴이어야 하기 때문이다.
4. **그 API 가 들어간 뒤에 플러그인을 만든다.** 매니페스트 `requires` 에 그 버전을 적는다.

만들다가 플랫폼 **버그**를 찾았으면 고치는 PR 은 환영이다. 다만 플러그인 PR 과 **따로** 낸다.

**공식 플러그인은 [wego-piper-web-plugin](https://github.com/WeGo-Robotics/wego-piper-web-plugin) 저장소에서 만든다**
(플러그인마다 `plugins/<이름>/` · 브랜치 `plugin/<이름>` · `release/` 에 zip — 그 저장소의 README). 이 저장소의
`plugins/` 에는 참고 예제와 플랫폼이 이름으로 부르는 플러그인(`detector`·`recycling`)만 남는다.

이 저장소의 번들 플러그인 PR 이 고치는 범위는 `plugins/<이름>/` 과 `backend/tests/test_<이름>_plugin.py` 다. 그 밖의 경로는
[CODEOWNERS](../.github/CODEOWNERS) 가 플랫폼 담당의 검토를 요청한다.

**지금 없는 것** — 직접 고쳐 넣지 말고 요청한다:

| 하고 싶은 것 | 지금 |
|---|---|
| 수집·추론 화면 안에 플러그인의 칸 넣기 | 수집 화면은 **카드 하나**(`page_card`, 녹화가 도는 동안 — [plugins/README.md](../plugins/README.md) "화면 카드"). 추론 화면·녹화 전 화면·입력 칸은 없다. 그 밖의 화면은 자기 화면("UI 보기" 새 창)과 상세 페이지의 출력 탭뿐이다 |
| 화면 위 알림(토스트·벨) 올리기 | 없다. `self.state` 로 내는 값은 플러그인 페이지의 카드와 출력 탭에만 보인다(`page_card` 만 수집 화면에도) |
| 지금 녹화 중인 데이터셋 이름 알기 | `GET /api/recording/status` 에 없다 |

---

## 8. 업데이트와 배포

- 고친 코드를 다시 설치할 때는 `replace`(화면은 409 → "업데이트할까?" 확인, curl 은 `?replace=true`)로 보낸다.
  **저장된 설정·실행 기록·인스턴스·venv 는 남고** 코드 폴더만 바뀐다.
- 도는 중이면 409 다. 화면에서 정지한 뒤 다시 보낸다.
- `requirements.txt` 나 `python:` 이 바뀌었으면 [의존 설치] 를 다시 해야 시작된다(화면이 알려 준다).
- `version` 을 올려 두면 업데이트 알림에 `v0.1.0 → v0.1.1` 로 보인다.
- 자기 저장소에서 만든다면 태그마다 zip 을 릴리스에 붙여 두면 받는 사람이 화면에서 그대로 올릴 수 있다.

---

## 9. 자주 막히는 곳

| 증상 | 원인 → 처방 |
|---|---|
| `piper-plugin new` 가 `UnicodeDecodeError` 로 죽는다 | v0.5.28 까지 SDK 를 `--no-compile` 없이 깔았다 → 반쯤 생긴 폴더를 지우고 SDK 를 `--no-compile` 로 다시 깐다 (§2-3) |
| `new` 가 "비어 있지 않다" | 빈 폴더에만 만든다 → 새 폴더 이름을 주거나, 다른 데서 만든 뒤 옮긴다 |
| `check` 가 "폴더 이름과 매니페스트 name 이 다르다" | 폴더 이름 = `name` 이어야 한다 → 하나를 맞춘다 |
| `No module named 'cv2'` | 개발 venv 에 OpenCV 가 없다 → `pip install opencv-python-headless` |
| 프리뷰가 출력 탭에 안 나온다 | 이름이 `det_` 로 시작하지 않는다 (§3-3) |
| `read_new()` 가 계속 `None` | 스트림 이름이 틀렸거나 카메라가 연결 안 됐다 → `GET /api/vision/segments`, 화면의 카메라 연결 확인 |
| `ApiUnavailable` | 터미널 `run` 에 `--api` 를 안 줬다 |
| REST 가 401 | 로그인이 켜진 게이트웨이에 터미널에서 붙었다 → 설치해서 화면에서 시작한다 (§3-5) |
| REST 가 403 | `permissions` 에 범위가 없다 → `r.detail` 이 말하는 범위를 더하고 다시 설치 |
| 시작이 409 | 고른 카메라·팔의 세그먼트가 없다 / [의존 설치] 를 안 했다 / GPU 플러그인인데 학습 중이다 → 사유가 메시지에 나온다 |
| 추론 시작이 409 | 이미 다른 것이 돌고 있다(학습·녹화·다른 추론) → 플러그인이 `r.detail` 을 로그로 남기고 다음에 다시 시도하게 짠다 |
| 브라우저를 닫았더니 플러그인이 죽었다 | 설계대로다 (§7). 무인으로 돌려야 하면 `heartbeat: true` |
| 게이트웨이를 재시작했더니 "정지됨" | 설계대로다. 다시 시작한다 |
| `MissionPlugin` 이 바로 끝난다 | 추론이 안 돌거나, 정책이 지시문을 안 읽는다 → 먼저 추론을 켜거나 `dry_run` 으로 시험 |
| 자기 화면을 연 뒤 추론이 SIGKILL 됐다 | 화면에서 `confirm`·`alert` 를 썼다 (§7) |

---

## 10. 앞으로 바뀌는 것

[feature/plugin-external-repo.md](../feature/plugin-external-repo.md) 의 계획이다. 바뀌면 이 문서도 고친다.

| 무엇 | 언제 | 바뀐 뒤 |
|---|---|---|
| SDK 폴더 이름 | v0.5.28 다음 릴리스 | `plugin/` → `plugin-sdk/` — git 하위 폴더 설치·`pip install -e` 경로가 바뀐다 |
| `new` 의 바이트코드 버그 | 같음 | `--no-compile` 없이 깔아도 된다 |
| `loop` 틀의 프리뷰 이름 | 같음 | 처음부터 `det_<이름>` — §3-3 의 손질이 필요 없다 |
| `requires` 검사 | 같음 | 범위 밖 게이트웨이는 **설치 때** 거절, 카드에 "호환 안 됨". 릴리스 SDK 로 `new` 하면 자동으로 채워진다 |
| `requirements.txt` 의 SDK 거절 | 같음 | `check` 오류, 설치 400 |
| `venv-isolated` 에서 SDK 쓰기 | 같음 | 게이트웨이의 SDK 를 링크로 받는다. **v0.5.28 의 `venv-isolated` 에서는 `import piper_plugin` 이 안 된다** — 환경변수만 쓰는 플러그인이어야 한다 |
| PyPI 배포 | 계획 | `pip install wego-piper-plugin==<로봇 버전>` 한 줄. import 이름·명령은 그대로 |
| 기존 저장소 안에서 `new .` · `AGENTS.md`·`CLAUDE.md` 생성 · `piper-plugin docs` | 계획 | `git clone` 한 자리에서 바로 시작, 코딩 에이전트가 계약을 읽는다 |
| `pack` · `push` | 계획 | zip 만들기와 로봇에 올리기가 명령 하나씩 |
| 파일 카메라 · `--no-bus` | 계획 | 로봇 없이 노트북에서 `run . --camera watch=clip.mp4 --no-bus` |

---

## 11. 코딩 에이전트와 같이 만들기

플러그인은 코딩 에이전트(Claude Code 등)가 쓰기 좋게 설계했다 — 선언이 작고, 예제가 완성형이고, 검증이
전부 터미널에서 돈다.

- **이 저장소 안에서:** "플러그인 만들어 줘" 라고 하면 `.claude/skills/piper-plugin` 스킬이 순서
  (`new` → `check --json` → `run --dry-run` → 설치)를 따른다. `plugins/` 아래 파일을 저장할 때마다 훅이
  `check --json` 을 돌려 깨진 매니페스트를 바로 알려 준다.
- **자기 저장소에서:** 에이전트에게 [plugins/README.md](https://github.com/WeGo-Robotics/wego-piper-web/blob/master/plugins/README.md)
  를 먼저 읽히고, 끝내는 기준을 준다 — `check --json` 이 `"ok": true`, `run` 이 예외 없이 `teardown` 까지,
  미션이면 저널에 회차가 하나 이상.
- 웹 채팅의 **개발 모드**(🤖 → 개발)에서도 같은 순서가 돈다. 다만 `run` 은 `--api` 없는 드라이런만 되고,
  설치와 실물 실행은 사람이 플러그인 페이지에서 한다.

---

## 12. 다음에 읽을 것

| 하고 싶은 것 | 볼 곳 |
|---|---|
| SDK 호출 전체 | [plugins/README.md](../plugins/README.md) |
| 물체가 보이면 추론 시작 | [plugins/detect-and-start/](../plugins/detect-and-start/) |
| 작업 사이클(검출 → LLM 판단 → 지시문 → 기록) | [plugins/recycling/](../plugins/recycling/) |
| 플러그인끼리 잇기(검출 → 등급 → 미션) | [plugins/size-grader/](../plugins/size-grader/), [feature/plugins.md](../feature/plugins.md) §7-3 |
| 관절 토크로 이상 감지 | [plugins/grasp-guard/](../plugins/grasp-guard/) |
| 자기 화면(서버) | [plugins/ui-demo/](../plugins/ui-demo/), 템플릿 `dashboard` |
| 외부 패키지가 필요한 플러그인 | [plugins/barcode/](../plugins/barcode/) (`python: venv` + `requirements.txt`) |
| SDK 없이 환경변수만 | [plugins/hello/](../plugins/hello/) |
| 목표 위치를 정책에 주기 | [feature/target-conditioning.md](../feature/target-conditioning.md) |
| 정책 여럿을 올려 두고 바꾸기 | [feature/multi-policy.md](../feature/multi-policy.md) |
| 외부 시스템에서 플러그인 켜기 | [feature/external-api.md](../feature/external-api.md) |
