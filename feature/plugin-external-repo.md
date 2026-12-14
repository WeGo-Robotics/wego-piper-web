# 외부 저장소 플러그인 — 우리 저장소 밖에서 만들어 로봇에 얹는다

> 상태: **◐ 1~3단계 ☑ (2026-12-06).** 1단계 `new` 의 바이트코드 버그, 2단계 `requires`·`requirements.txt` 의 SDK
> 거절·설치 기록, 3단계 `venv-isolated` 에 게이트웨이 SDK 잇기. 4단계부터 ☐. 결정 넷 확정(2026-12-04, §6) —
> PyPI · 배포 이름에 `wego-` 접두 · `push` 는 사람의 로그인 · 계약 정본은 SDK 의 `CONTRACT.md`. 열린 질문 없음.
> 바탕은 [plugins.md](plugins.md)(플러그인 계층 전체)다. 이 문서는 그 계층을 **이 저장소를 받지 않은
> 사람**이 쓰는 길만 다룬다.

## 0. 요지

플러그인은 폴더 하나고, 설치는 zip 한 장이다 — 별도 저장소에서 만든 코드도 **지금 이미 깔린다**(§1).
막히는 곳은 설치가 아니라 **그 앞뒤**다: SDK 를 받을 곳이 없고, 어느 게이트웨이에서 도는지 말할 자리가
없고, 로봇 없이는 한 바퀴도 못 돌려 보고, 외부 저장소의 코딩 에이전트는 계약을 모른다.

그래서 새로 생기는 것은 **SDK 쪽**이 거의 전부다. 게이트웨이는 매니페스트 필드 하나(`requires`)를 읽고,
isolated venv 에 SDK 를 이어 주는 것만 는다. 설치 출처(zip·폴더)는 그대로다.

| 외부 개발자가 하는 일 | 지금 | 이 설계 뒤 |
|---|---|---|
| SDK 받기 | git 하위 폴더 지정 세 줄(태그 고정 수동) | `pip install wego-piper-plugin==0.5.30` — 로봇의 [버전] 과 같은 숫자. import 는 `piper_plugin`, 명령은 `piper-plugin` 그대로 (§3-1·§3-8) |
| 틀 만들기 | `new` 가 wheel 설치에서 터진다 / 빈 폴더만 받는다 | `git clone` 한 저장소 안에서 `piper-plugin new .` (§3-4) |
| 에이전트에게 맡기기 | 계약 문서·스킬이 이 저장소에만 있다 | `new` 가 `AGENTS.md`·`CLAUDE.md` 를 떨구고, 정본은 `piper-plugin docs` (§3-4) |
| 로봇 없이 돌려 보기 | 안 된다(shm·Redis 필요) | `run . --camera watch=clip.mp4 --no-bus` (§3-6) |
| 로봇에 올리기 | 화면에서 zip 업로드 / curl + 쿠키 | `piper-plugin push . --api http://로봇` (§3-5) |
| 어느 버전에서 도는지 | 말할 자리가 없다 — 옛 게이트웨이에서 **실행 중에** 죽는다 | `requires: { piper: ">=0.5.30" }` — **설치 때** 거절 (§3-2) |

## 1. 지금 — 되는 것과 막히는 것 (실측 2026-12-04)

되는 것:

- **설치.** 플러그인 페이지의 zip 업로드(`POST /api/plugins/install/zip`)는 루트에 `plugin.yaml` 이 있거나
  **폴더 하나**가 그걸 품은 zip 을 받는다. GitHub 의 "Download ZIP"·릴리스 zip 이 그 모양(`<repo>-main/`)이다.
  이름은 매니페스트에서 읽고, `.git`·`.venv`·`.runtime`·`__pycache__` 는 빼고 깐다. 다시 올리면 409 →
  "업데이트할까?" → `replace`(설정·실행 기록·venv 유지).
- **SDK 따로 깔기.** 저장소가 공개라 `bus`·`shm`·`plugin-sdk`(v0.5.28 까지는 `plugin`) 세 하위 폴더를 깨끗한 venv 에 깔 수 있다 —
  게이트웨이·torch 없이 깔리고 `check` 가 돈다(로컬 경로로 확인).
- **라이선스.** 세 패키지 모두 Apache-2.0 — 외부 플러그인은 어떤 라이선스여도 된다(닫힌 코드 포함).

막히는 것:

| # | 무엇 | 실측 |
|---|---|---|
| a | `piper-plugin new` 가 **wheel 설치에서 터진다** | pip 가 템플릿 `main.py` 를 바이트컴파일해 `templates/*/__pycache__/*.pyc` 가 생기고, `new` 가 그걸 복사해 `read_text` 에서 `UnicodeDecodeError`. 폴더가 반쯤 남는다. 이 저장소는 editable 설치라 안 보였다 → **1단계에서 고침** |
| b | `new` 는 **빈 폴더만** 받는다 | `git clone` 한 저장소에는 `.git`(·README·LICENSE)이 있어 "비어 있지 않다" |
| c | **폴더 이름 = `name`** 이어야 `check`·`run` 이 돈다 | 저장소 `acme-sorter-repo` 에 `name: acme-sorter` → `check` 실패. zip 설치는 상관없다(이름을 매니페스트에서 읽는다) |
| d | SDK 배포처가 없다 | PyPI 에 없다. `wego-piper-bus`·`wego-piper-shm`·`wego-piper-plugin` 이름은 비어 있다(접두 없는 `piper-*` 도 비어 있었다). ⚠ `piper-sdk` 는 AgileX 의 팔 SDK 다(게이트웨이가 쓰는 그것) |
| e | 호환 선언이 없다 | 플러그인은 개발한 SDK 가 아니라 **설치된 게이트웨이의 SDK** 로 돈다(`system`·`venv` 상속). 새 메서드를 쓴 플러그인이 옛 게이트웨이에서 설치는 되고 `AttributeError` 로 죽는다 |
| f | `venv-isolated` 엔 SDK 가 없다 | 상속을 끊으니 `piper_plugin` 이 안 보이고, PyPI 에도 없다 |
| g | 로봇 없이 못 돈다 | `run` 은 같은 기계의 `/dev/shm` 세그먼트와 Redis 를 쓴다 |
| h | 에이전트가 계약을 모른다 | `plugins/README.md`·`.claude/skills/piper-plugin`·저장 훅이 전부 이 저장소에만 있다 |

## 2. 바꾸지 않는 것

- **설치 출처는 zip 과 폴더 경로뿐이다**([plugins.md](plugins.md) §3-2). git URL·카탈로그·자동 업데이트를
  두지 않는다. 이 설계의 `push` 도 **zip 을 올리는 클라이언트**일 뿐 새 출처가 아니다.
- **신뢰는 사람이 진다.** 권한 범위([plugins.md](plugins.md) §5)는 **REST 만** 건다 — 실수 방지이지 격리가 아니다.
  플러그인 프로세스는 버스(Redis)와 `/dev/shm` 에 직접 닿는다("하지 말 것" 은 규칙이지 막힌 문이 아니다).
  그래서 남의 zip 을 까는 것은 로봇 PC 에 앱을 까는 것과 같고, 그 판단은 zip 을 고른 사람의 몫이다.
  이 전제가 "출처를 넓히지 않는다" 의 근거다.
- **설치는 켜지 않는다.** `push` 도 설치·업데이트까지만이다. 켜는 것은 팔을 움직일 수 있으므로 사람이
  화면에서 한다.
- **submodule 없음.** 외부 저장소는 이 저장소를 품지 않는다 — 계약(SDK wheel)으로만 잇는다.

## 3. 설계

### 3-1. SDK 배포 — PyPI, 버전 = 게이트웨이 버전

- 세 패키지를 PyPI 에 `wego-piper-bus`·`wego-piper-shm`·`wego-piper-plugin` 으로 올린다(§3-8).
  **import 이름(`piper_bus`·`piper_shm`·`piper_plugin`)과 명령(`piper-plugin`·`piper-mcp`)은 그대로다** —
  바뀌는 것은 pip 가 아는 배포 이름뿐이라 플러그인 코드는 한 줄도 안 바뀐다.
- **버전은 그 SDK 를 품은 게이트웨이 태그다.** 이미 `stage-hostside.sh` 가 태그를 wheel 버전에 박는다
  (`v0.5.30` → `0.5.30`). 사용자의 규칙은 한 줄이 된다: **"로봇 [버전] 이 v0.5.30 이면 SDK 0.5.30"**.
- ⚠ `stage-hostside.sh` 는 **backend 이미지를 굽는 릴리스에서만** 돈다(그때는 wheel 여덟 개 전부에 도장).
  프론트만 바뀐 릴리스엔 wheel 이 안 나온다. PyPI 게시 단계는 그와 상관없이 **매 릴리스 세 개를 태그로
  구워** 올린다(순수 파이썬이라 싸다) — 빠진 버전이 있으면 위 한 줄 규칙이 깨진다. `plugin-sdk/*`·`bus/*`·`shm/*`
  가 바뀌면 backend 이미지도 다시 굽게 돼 있으므로(`release.sh` 의 `need_backend`) 올린 SDK 와 그 릴리스
  게이트웨이가 품은 SDK 는 내용이 같다.
- 게시는 `release.sh` 의 한 단계(`twine upload`, 토큰은 빌드 기계 환경)로 넣는다 — 손으로 올리지 않는다.
  릴리스와 같이 요청받을 때만 돈다.
- 0.x 동안 SDK 는 깨질 수 있다. 깨는 변경은 CHANGELOG 의 해당 줄에 **`SDK ⚠`** 를 붙인다 — `requires` 의
  아래 한계를 올릴 때 보는 자리다.

### 3-2. 호환 선언 — `requires`

```yaml
requires:
  piper: ">=0.5.30"        # PEP 440 범위. 게이트웨이 버전에 대한 것이다 (SDK 버전 = 게이트웨이 버전, §3-1)
```

| 어디서 | 동작 |
|---|---|
| 설치(`install`·`install/zip`·`replace`) | 게이트웨이 버전이 범위 밖이면 **400** "이 플러그인은 PIPER >=0.5.30 이 필요합니다 (지금 0.5.27)" |
| 버전이 릴리스가 아님(소스 기계 `v0.5.27-20-g…`, 도장 전 `0.1.0`, `unknown`) | **판정하지 않는다** — 경고만 하고 깐다. 태그 뒤 커밋에는 아직 이름 없는 새 기능이 있을 수 있어 "옛 버전" 이라 단정할 수 없고, 개발 기계를 막지 않는다. 판정은 `vX.Y.Z` 그대로일 때만 (구현: `piper_plugin.manifest.release_version`) |
| 목록·상세 | 게이트웨이를 내린 뒤 범위를 벗어난 플러그인은 카드에 "호환 안 됨", 시작 409 |
| `check` | `--api` 가 있으면 그 게이트웨이 버전과, 없으면 **깔린 SDK 버전**과 대조 |
| `new` | `requires.piper` 를 지금 깔린 SDK 버전의 `>=` 로 채운다 |

- 맵으로 두는 이유: 나중에 `platform`(Mac 호스트 — `mac-port` 브랜치) 같은 조건이 같은 자리에 붙는다.
  지금은 `piper` 하나만 읽고, 모르는 키는 **경고**한다.
- ⚠ 매니페스트 모델은 모르는 필드를 **조용히 버린다**(pydantic 기본). 그래서 이 필드를 아는 게이트웨이부터
  막는다 — 그 전 버전은 모른 채 깐다. 되돌릴 수 없는 사실이라 적어 둔다.
- 설치할 때 출처도 남긴다: `.runtime/<name>/install.json` 에 시각·버전·**설치된 내용의 해시**(`tree_hash` —
  설치에서 빠지는 것을 뺀 폴더 내용, zip 이든 폴더든 같은 코드면 같은 값)·출처(zip 이면 파일 이름과 zip 자체의
  sha256, 폴더면 경로). 상세에 버전 옆 짧은 해시 — "로봇에 어느 빌드가 깔렸나" 를 사람이 물을 때의 답이다.
  화면의 zip 업로드는 본문이 raw 라 파일 이름을 `?filename=` 으로 따로 보낸다.

### 3-3. 플러그인이 쓰는 SDK 는 언제나 게이트웨이의 것

`requires` 가 뜻을 가지려면 이 불변식이 서야 한다.

- **`requirements.txt` 에 SDK 세 패키지를 적으면 거절한다** — `check` 오류, 설치 400. 노트북에서 SDK 가
  필요해 무심코 적은 줄이 `venv` 의 자기 site-packages 에 깔리면 게이트웨이 것을 **가린다**(venv 쪽이
  `.pth` 상속보다 앞선다, `plugins.py` 의 `_inherit_gateway_step` 주석). 그러면 버스 계약이 게이트웨이와
  어긋난 채 돈다. 이름은 PEP 503 으로 정규화해서 보고, **옛 이름과 새 이름을 둘 다** 막는다
  (`piper_plugin`·`piper-bus`… 와 `wego-piper-*`, §3-8).
- **`venv-isolated` 에는 게이트웨이의 SDK 를 잇는다.** venv 안 `gateway-sdk/` 에 세 패키지 폴더를 심볼릭
  링크로 두고 `.pth`(`gateway_sdk.pth`) 한 줄로 붙인다. 게이트웨이 site-packages 를 통째로 잇지 않으니
  상속을 끊은 이유(torch·CUDA 충돌)와 부딪히지 않는다. 이름은 AgileX 의 `piper_sdk` 와 헷갈리지 않게
  `piper-sdk` 가 아니라 `gateway-sdk` 로 했다. 그 의존(`redis`·`numpy`·`pyyaml`·`pydantic>=2`…)만 venv 에
  pip 로 깐다 — 이름은 `importlib.metadata.requires` 에서 읽고 하드코딩하지 않는다(extra 전용과 SDK
  끼리의 의존은 뺀다). 배포 이름도 import 이름에서 찾으므로 옛 이름·`wego-` 둘 다 된다.
  - 이 일은 **게이트웨이 파이썬**(`grpc_python`)이 한다 — 플러그인이 `python: system` 으로 받는 SDK 가 그것이다.
    SDK 를 못 찾거나 배포 정보(dist-info)가 없으면 그 단계에서 선다 — 반쯤 이은 venv 에 `.deps-ok` 가 찍히지 않는다.
  - SDK 의존과 플러그인의 `requirements.txt` 를 **한 번의** `pip install -r … -r …` 로 푼다. 따로 깔면 뒤의
    것이 SDK 가 못 쓰는 판(예: `pydantic<2`)으로 조용히 바꾼다. 한 번이면 리졸버가 충돌을 설치 실패로 말한다(실측).
  - 링크라서 게이트웨이를 올리면 SDK 코드도 같이 바뀐다. 다만 **SDK 의 의존 목록**이 바뀐 릴리스로 올리면
    isolated venv 엔 새 의존이 없다 — 그 플러그인은 [의존 설치] 를 다시 눌러야 한다. 드문 일이라 시작 때
    대조하지는 않는다.

### 3-4. 저장소 틀 — `new .` 과 에이전트 문서

```bash
git clone git@github.com:acme/acme-sorter.git && cd acme-sorter
pip install wego-piper-plugin==0.5.30
piper-plugin new . --template loop          # 폴더 이름(acme-sorter)이 곧 name
```

- **`new` 는 겹치는 파일이 없으면 받는다.** `.git`·`README*`·`LICENSE*`·`.gitignore` 가 있어도 된다.
  만들 파일과 같은 이름이 있으면 그때만 거절한다(덮어쓰지 않는다). `.` 이면 폴더 이름이 곧 `name` 이라
  §1-c 가 처음부터 안 생긴다.
- `new` 가 더 만드는 것:

  | 파일 | 내용 |
  |---|---|
  | `.gitignore` | `.runtime/` `.venv/` `__pycache__/` `dist/` — 없을 때만, 있으면 빠진 줄만 더한다 |
  | `AGENTS.md` | 짧다: 하지 말 것 · 순서(`check --json` → `run` → `pack`/`push`) · 끝내는 기준 · "전체 계약은 `piper-plugin docs`" |
  | `CLAUDE.md` | `@AGENTS.md` 한 줄 (Claude Code 는 `CLAUDE.md` 를 읽고, 다른 에이전트는 `AGENTS.md` 를 읽는다) |
  | `.github/workflows/piper-plugin.yml` | `--ci github` 일 때만. `requires` 의 아래 한계 SDK 로 `check --json`, 태그면 `pack` 해서 릴리스에 zip 첨부 |

- **계약 문서의 정본을 SDK 패키지로 옮긴다** — `plugin-sdk/piper_plugin/CONTRACT.md`(package data),
  `piper-plugin docs` 가 그걸 출력한다. 깔린 SDK 버전의 계약이 나오므로 외부 저장소의 문서가 낡지 않는다.
  `plugins/README.md` 는 이 저장소에만 해당하는 것(번들 예제 표·저장 훅)만 남기고 정본을 가리킨다.
  계약 안의 링크는 GitHub 절대 주소로 쓴다(패키지 밖에서 상대 경로는 죽는다).
- 저장 훅(`tools/hooks/plugin-check.sh`)은 옮기지 않는다 — `AGENTS.md` 의 "저장할 때마다 `check --json`"
  한 줄로 갈음한다. 쓰는 사람이 늘면 그때 `new --hooks` 로 `.claude/settings.json` 을 떨군다.

### 3-5. 묶기·올리기 — `pack` · `push`

```bash
piper-plugin pack .                                  # → dist/acme-sorter-0.1.0.zip  (sha256 출력)
piper-plugin push . --api http://192.168.0.120       # check → (로그인) → 버전 대조 → install/zip?replace=true
```

- `pack`: 먼저 `check` — 깨졌으면 안 묶는다. zip 안은 `acme-sorter/` 폴더 하나, 빼는 목록은 **게이트웨이의
  `_INSTALL_IGNORE` 와 같은 것**에 `dist/`·`.github/` 를 더한다 — 묶은 것이 곧 깔리는 것이어야 한다.
  GitHub 릴리스에 붙일 파일도 이것이다.
- `push`: `pack` 한 zip 을 올린다(이미 있는 zip 을 줘도 된다). 기본이 `replace` — 처음이면 그냥 설치된다.

  | 단계 | 동작 |
  |---|---|
  | 로그인 | `GET /api/auth/status` 가 켜져 있다고 하면 비밀번호를 **`PIPER_PASSWORD` 환경변수나 프롬프트**로 받아 세션 쿠키. 명령줄 인자로는 받지 않는다(셸 이력·`ps` 에 남는다) |
  | 버전 | `GET /api/system/version` 과 `requires` 대조 — 어긋나면 올리기 전에 멈춘다(서버도 400 을 낸다, 이건 빠른 실패) |
  | 409 (도는 중) | 멈추지 않는다. "도는 중 — 화면에서 정지한 뒤 다시" 로 끝낸다. 정지는 팔이 걸린 결정이다 |
  | `deps_reset` | "의존이 바뀌었다 — 화면의 [의존 설치]" 를 알린다. `--deps` 면 `POST /{name}/deps` 까지 부른다(팔과 무관) |
  | 켜기 | **하지 않는다** (§2) |

- 자격은 사람의 로그인이다. 외부 API 토큰(`PIPER_API_TOKEN`)은 미션 수준이라 코드 설치에 쓰지 않고,
  배포 전용 토큰도 만들지 않는다(§6-3).
- 웹 채팅의 개발 모드(`PIPER_AGENT_CHAT=1`)에서는 `run --api` 처럼 막는다 — 설치는 사람이 한다
  ([agent-cli.md](agent-cli.md) §4-6).

### 3-6. 로봇 없이 돌리기 — 파일 카메라 · 메모리 버스

```bash
piper-plugin run . --camera watch=clip.mp4 --no-bus --dry-run
```

- **파일 카메라.** `--camera` 의 값이 **있는 파일·폴더**면 세그먼트 대신 그걸 읽는다 — mp4(cv2, 못 열면
  PyAV), 이미지 폴더(이름순). 원본 fps 로 흘리고 끝나면 처음부터. `read_new()` 의 모양 `(frame BGR, seq, ns)`
  은 그대로라 플러그인 코드는 모른다. `Camera` 옆에 `FileCamera` 하나.
  - ⚠ 장치 번호(`0`, `/dev/video0`)는 **받지 않는다.** 로봇 호스트에서 그러면 camerad 의 카메라를 빼앗는다 —
    "장치를 열지 않는다" 는 개발 도구에도 성립한다.
  - 데이터셋 에피소드 영상이 AV1 이면 cv2 가 못 여는 빌드가 있다 — 그래서 PyAV 폴백.
- **메모리 버스.** `--no-bus` 면 SDK 가 Redis 대신 프로세스 안 버스를 쓴다. `state()` 는 한 줄로 찍고,
  `publish_preview` 는 `.runtime/preview/<이름>.jpg` 로, `publish_detections`·`publish` 는
  `.runtime/offline/*.jsonl` 로 떨군다 — 눈으로 보고 파일로 대조한다. `latest()`·`detections()` 는 같은
  프로세스가 낸 것만 돌려준다. 테스트의 `FakeBus` 를 SDK 로 올린 것이다.
- 팔 상태(`--arm`)는 이번 범위가 아니다 — 에피소드 parquet 재생은 쓰는 사람이 생기면 같은 자리에 붙는다.
- 로봇 호스트에서의 `run`(진짜 세그먼트·Redis)은 지금도 된다 — 호스트 venv 에 SDK 만 깔면 된다. 단 호스트
  파이썬은 게이트웨이 컨테이너와 다르므로(torch 등), 최종 확인은 설치 후 화면에서다.

### 3-7. 폴더 이름 검사 — CLI 에선 경고

- `load_manifest(folder, strict_name=True)` 를 기본으로 두고, `check`·`run`·`pack` 만 `strict_name=False`
  로 부른다 — 다르면 경고("설치되면 acme-sorter 로 깔린다"), `check --json` 은 `warnings[]`.
- 게이트웨이는 그대로 엄격하다. 설치된 폴더는 언제나 `name` 으로 만들어지므로 거기선 깨질 일이 없다.

### 3-8. 배포 이름 — `wego-` 접두 (2026-12-04 결정)

PyPI 에 올리는 **세 개만** 바꾼다: `piper_bus` → `wego-piper-bus`, `piper-shm` → `wego-piper-shm`,
`piper_plugin` → `wego-piper-plugin`. 호스트 전용(`piper-robot`·`piper-cam`·`piper-rs`·`piper-so101`·
`piper-sim`)은 PyPI 에 안 가므로 그대로다. 게시 때만 이름을 바꿔 굽는 길은 두지 않는다 — 이미지 안은
`piper_bus`, PyPI 는 `wego-piper-bus` 로 한 물건이 이름 둘을 가지면 §3-3 의 검사도, 버전 보고도 갈린다.
**저장소의 이름 자체를 바꾼다.**

바뀌는 곳 — 이름을 **배포 이름으로** 읽는 자리 전부(import 이름으로 읽는 곳은 해당 없다):

| 자리 | 무엇 |
|---|---|
| `bus/`·`shm/`·`plugin-sdk/pyproject.toml` | `name`, plugin 의 `dependencies` |
| `robot/`·`cam/`·`rs/`·`so101/`·`sim/`·`vendor/lerobot_robot_pipershm/`·`vendor/lerobot_camera_pipershm/` 의 `pyproject.toml` | `dependencies` 의 `piper-shm`·`piper-bus` |
| `bus/piper_bus/client.py` `dist_versions` | 데몬 자기 보고가 `piper-{폴더}` 로 배포 이름을 짓는다 — bus·shm 은 표로 |
| `backend/app/services/version.py` | `OUR_WHEELS`·`CONTAINER_DISTS` 의 `piper-bus`·`piper-shm` |
| `frontend/src/components/VersionCard.tsx` | 데몬 줄에서 bus·shm 을 거르는 접두 비교, 옛 게이트웨이용 `wheelMismatch` 의 `piper-${p}` |
| `deploy/apply.sh` · `deploy/install.sh` | **옛 배포를 먼저 지운다** (아래 ⚠) |
| 테스트 | `test_version_info`·`test_update_flow`·`test_install`·`test_release` 가 옛 이름을 적고 있다 |

자동으로 따라오는 곳: `apply.sh` 의 `wheels_missing()`(wheel 파일 이름에서 배포 이름을 읽는다),
`install.sh --check`(pyproject 의 `name` 을 읽는다), `Dockerfile`(경로로 깐다).

⚠ **옛 배포를 먼저 지우고 새것을 깐다 — 순서가 거꾸로면 새것이 지워진다.** 옛 `piper_bus` 와 새
`wego-piper-bus` 는 같은 `piper_bus/` 폴더를 깐다. 새것만 깔면 옛 메타데이터가 남아 `metadata.version("piper-bus")`
가 옛 버전을 계속 말하고(버전 화면의 거짓 보고), 나중에 누가 옛것을 지우면 **새것의 파일까지** 지워진다.
그래서 `apply.sh` 는 wheel 설치 **전에** `pip uninstall -y piper_bus piper-shm piper_plugin`(깔린 것만)을
돌린다 — 호스트 데몬 venv(`~/.venvs/piper-daemons`). 소스 기계의 `install.sh` 도 같다(editable 설치).
이 이행은 지울 것이 없어질 때까지(모든 배포 기계가 개명 릴리스를 지나갈 때까지) 남긴다.
`mac-port` 브랜치의 네이티브 설치도 같은 일을 겪는다 — 합칠 때 같이 본다.

## 4. 외부 개발자가 보는 흐름

```
노트북                                               로봇 (piper-studio v0.5.30)
──────                                               ──────────────────────────
git clone …/acme-sorter && cd acme-sorter
pip install wego-piper-plugin==0.5.30   ← [버전] 화면의 숫자
piper-plugin new . --template loop --ci github
  (에이전트가 AGENTS.md 를 읽고 main.py 를 쓴다)
piper-plugin check . --json
piper-plugin run . --camera watch=clip.mp4 --no-bus  → .runtime/preview/*.jpg 확인
git push / git tag v0.1.0  → CI: check + 릴리스에 zip
piper-plugin push . --api http://로봇   ─────────────→  설치(업데이트) · 의존 설치 안내
                                                     사람이 플러그인 페이지에서 설정 → 시작
```

zip 을 화면에서 올리는 길은 그대로 남는다 — `push` 가 없어도 릴리스 zip 하나면 된다.

## 5. 단계

| # | 할 일 | 끝의 기준 |
|---|---|---|
| 1 ☑ | `new` 가 `__pycache__`·`*.pyc` 를 안 복사하고, 이름 치환은 텍스트에만 (§1-a) | wheel 로 깐 SDK 에서 `new` → `check` 통과(실측), 회귀 테스트 `test_new_survives_bytecode_in_templates` |
| 2 ☑ | `requires` — 매니페스트·설치 400·시작 409·카드 "호환 안 됨"·`check` 대조·`new` 가 채움, `requirements.txt` 의 SDK 거절(설치·의존 설치 400, `check` 오류), 설치 기록 (§3-2·§3-3) | 범위 밖 zip 이 400, 개발 기계 버전은 경고만, SDK 를 적은 requirements 가 400 — `test_plugins.py`·`test_plugin_sdk.py` 의 "외부 저장소" 절 |
| 3 ☑ | `venv-isolated` 에 게이트웨이 SDK 잇기 (§3-3) | isolated 플러그인에서 `import piper_plugin` 이 게이트웨이 것과 같은 경로 — 실제 의존 설치로 실측(torch 는 안 보임, `pydantic<2` 는 설치 실패), `test_isolated_venv_sees_the_gateway_sdk_and_nothing_else` |
| 4 | `new .`(겹침만 거절)·`.gitignore`·`AGENTS.md`·`CLAUDE.md`·`--ci github`, 폴더 이름 경고, 계약 정본을 `CONTRACT.md` + `piper-plugin docs` 로 (§3-4·§3-7) | 빈 GitHub 저장소를 clone 한 자리에서 `new .` → `check` 통과, `plugins/README.md` 가 정본을 가리킨다 |
| 5 | `pack`·`push` (§3-5) | 로그인 켜진 게이트웨이에 `push` → 설치, 도는 중이면 409 안내로 끝, 켜지 않는다 |
| 6 | 파일 카메라·`--no-bus` (§3-6) | Redis·shm 없는 노트북에서 `detect-and-start` 가 mp4 로 돌고 프리뷰 jpg 가 남는다 |
| 7 | 배포 이름 `wego-` 개명 + 옛 배포 이행 (§3-8) | 개명 전 릴리스가 깔린 호스트에 적용 → `pip list` 에 옛 이름이 없고, 버전 화면의 데몬 줄·낡음 판정이 새 이름으로 맞다. 소스 기계 `install.sh` 도 같은 결과 |
| 8 | PyPI 게시 — `release.sh` 단계, 매 릴리스 세 패키지 (§3-1) | 새 venv 에서 `pip install wego-piper-plugin==<태그>` → `new` → `check`. **릴리스와 같이, 요청받을 때만** |

2·3·7 은 게이트웨이 이미지가 바뀐다(7 은 호스트 설치 스크립트도). 4~6 은 SDK 만 — 다만 SDK 도 이미지에
실리므로 릴리스 단위는 같다. 7 은 배포 기계를 건드리는 이행이라 한 릴리스에 혼자 싣는다 — 다른 변경과 섞으면
문제가 났을 때 원인이 갈리지 않는다. 8 이 마지막인 이유: 게시한 이름·모양은 되돌리기 어렵다. 2~6 이 git 하위
폴더 설치로 먼저 검증되고, 7 로 이름이 자리 잡은 뒤에 올린다.

## 6. 결정 기록 (2026-12-04)

| # | 질문 | 결정 | 근거 |
|---|---|---|---|
| 1 | SDK 를 어디에 | **PyPI** (버린 안: GitHub 릴리스 첨부 + `--find-links`) | 외부 개발자에게 `pip install` 한 줄이 아니면 첫 단계에서 떨어진다. 릴리스 첨부는 매번 주소를 알려 줘야 한다 |
| 2 | PyPI 이름 | **`wego-` 접두** — `wego-piper-bus`·`wego-piper-shm`·`wego-piper-plugin` (권고는 접두 없음이었다) | 출처가 이름에 드러나고, 흔한 `piper` 계열 이름(AgileX `piper-sdk` 등)과 헷갈리지 않는다. 대가는 저장소 개명과 배포 기계 이행 — §3-8 |
| 3 | `push` 의 자격 | **사람의 로그인 비밀번호** (버린 안: 배포 전용 토큰) | 토큰이 늘면 [gateway-auth.md](gateway-auth.md) 의 표면이 는다. 로그인이 꺼진 로봇은 자격 없이 올라간다 — 그건 지금 화면 업로드도 같다 |
| 4 | 계약 문서 정본 위치 | **SDK 패키지(`CONTRACT.md`)** (버린 안: `plugins/README.md` 유지 + 빌드 때 복사) | 복사는 둘 중 하나가 낡는다. 정본을 깔린 SDK 와 같이 버전 붙여 나르는 쪽이 외부 저장소에서 맞다 |

## 7. 손대는 곳

| 파일 | 무엇 |
|---|---|
| `plugin-sdk/piper_plugin/__main__.py` | ☑ `new` 바이트코드. `new .`·`--ci`, `pack`·`push`·`docs`, `run --no-bus`, 폴더 이름 경고 |
| `plugin-sdk/piper_plugin/manifest.py` | `requires`, `load_manifest(strict_name=)`, requirements 의 SDK 이름 검사 |
| `plugin-sdk/piper_plugin/camera.py` | `FileCamera` |
| `plugin-sdk/piper_plugin/plugin.py` | `--no-bus` 의 메모리 버스 (테스트 `FakeBus` 승격) |
| `plugin-sdk/piper_plugin/CONTRACT.md` · `templates/_repo/` (신규) | 계약 정본, `AGENTS.md`·`CLAUDE.md`·`.gitignore`·워크플로 틀 |
| `plugin-sdk/pyproject.toml` | package-data 에 `CONTRACT.md`·`_repo` 틀, PyPI 메타(설명·주소) |
| `backend/app/services/plugins.py` | ☑ 설치 때 `requires` 대조·출처 기록, ☑ isolated venv 에 SDK 링크(`_link_gateway_sdk_step`) |
| `backend/app/services/version.py` · `backend/pyproject.toml` | 게이트웨이 버전 → `packaging.Version` (git describe 의 앞 태그). `packaging` 은 지금 pip 를 따라 들어와 있을 뿐이라 의존에 명시 |
| `frontend/src/pages/Plugins*.tsx` | "호환 안 됨" 카드, 상세의 출처 해시. 문장은 `t('…')` + `en` |
| `deploy/release.sh` | PyPI 게시 단계 (8단계) |
| 개명 (7단계) | §3-8 의 표 — pyproject 열 개, `client.py`·`version.py`·`VersionCard.tsx`, `apply.sh`·`install.sh` 의 옛 배포 지우기, 테스트 넷 |
| `plugins/README.md` · `.claude/skills/piper-plugin` | 정본을 가리키게, `pack`·`push` 를 순서에 |
| `backend/tests/test_plugin_sdk.py` · `test_plugins.py` | ☑ 바이트코드 회귀. 단계마다 |
