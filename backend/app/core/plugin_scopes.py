"""플러그인 실행 토큰의 권한 범위 → 허용되는 (메서드, 경로) (feature/plugins.md §5).

플러그인은 사용자 코드다. 세션 쿠키를 주면 `/api/*` 전체(비밀번호 변경·유닛 종료
포함)가 열리므로, 매니페스트가 **선언한 범위**만 통과시킨다. 표는 여기 한 곳이고
`test_plugin_scopes.py` 가 라우터 목록과 대조한다 — 경로가 바뀌면 여기가 깨진다.

경로 규칙: `/` 로 끝나면 **접두사**(그 아래 전부), 아니면 **정확히 그 경로**.
경로 가운데의 `*` 는 라우트의 `{id}` 자리다 — 한 글자 이상, `/` 도 받는다(데이터셋 id 가
`org/name` 이다). 접두사로 열면 너무 넓은 곳(`POST /api/datasets/` = 업로드·hf-cli 까지)을
라우트 하나씩 연다.
`"*"` 는 전부 — 단 `/api/auth/*` 는 예외다. 비밀번호를 바꾸거나 로그인을 끄는 것은
사람의 행위다.

**REST 가 아닌 선언**(`DECLARATIONS`)도 같은 `permissions` 에 쓴다. 경로를 열지 않고, 게이트웨이가
실행 환경에 무엇을 더 넘기는지와 화면이 무엇을 경고하는지를 정한다. `"*"` 에 들지 않는다 — 따로 적어야 한다.
"""

from __future__ import annotations

import re
from typing import Final

Rule = tuple[str, str]   # (METHOD, path 또는 path-prefix/)

SCOPES: Final[dict[str, tuple[Rule, ...]]] = {
    # 추론
    "inference.start": (("POST", "/api/models/inference/start"),
                        ("POST", "/api/models/inference/start-custom"),
                        ("POST", "/api/models/inference/preview")),
    "inference.stop": (("POST", "/api/models/inference/stop"),),
    "inference.read": (("GET", "/api/inference/"),
                       ("GET", "/api/models/inference/devices"),
                       ("GET", "/api/models/inference/policy")),
    "models.read": (("GET", "/api/models"), ("GET", "/api/models/")),
    # 실시간 파라미터 — `task` 변경이 여기다 (언어 정책에 판단을 전달하는 길)
    "params.write": (("POST", "/api/params"), ("POST", "/api/params/")),
    "params.read": (("GET", "/api/params/"),),
    # 녹화
    "recording.start": (("POST", "/api/recording/start"),),
    "recording.stop": (("POST", "/api/recording/stop"),),
    "recording.control": (("POST", "/api/recording/task"), ("POST", "/api/recording/skip"),
                          ("POST", "/api/recording/rerecord")),
    "recording.read": (("GET", "/api/recording/"),),
    # 검출·판단
    "vision.read": (("GET", "/api/vision/"),),
    "vision.judge": (("POST", "/api/vision/judge"),),
    "vision.control": (("POST", "/api/vision/start"), ("POST", "/api/vision/stop")),
    # 평가 기록
    "eval.write": (("POST", "/api/eval/log"),),
    "eval.read": (("GET", "/api/eval/stats"),),
    # 팔 — 말단 자세·관절 부하(토크). 관절은 플러그인이 shm 에서 직접 읽는다(feature/plugins.md §7-5).
    # 움직이는 길은 없다 — `/api/robots/load` 도 GET(읽기)만, 임계를 바꾸는 POST 는 안 연다
    "robot.read": (("GET", "/api/robots/end-pose/"), ("GET", "/api/robots/load")),
    # 상태 조회
    "activity.read": (("GET", "/api/activity"),),
    "plugins.read": (("GET", "/api/plugins"), ("GET", "/api/plugins/")),
    # 데이터셋 — 읽기 전부(목록·상세·에피소드 표·영상·편집 상태)
    "datasets.read": (("GET", "/api/datasets"), ("GET", "/api/datasets/")),
    # 데이터셋 사본 만들기 — 셋 다 편집 유닛으로 돌아 `DATASET_EDIT` 잠금을 건다(녹화·추론과 배타).
    # 플러그인이 부르면 **사본만** 된다 — 원본을 고치는 편집·덮어쓰기는 라우터가 거절한다(routers/datasets.py).
    # 업로드·삭제·task 고치기·hf-cli 는 열지 않는다
    "datasets.write": (("POST", "/api/datasets/*/edit"), ("POST", "/api/datasets/*/delta"),
                       ("POST", "/api/datasets/*/trim")),
}

#: REST 가 아닌 선언 — 이름 → 화면·`describe` 가 보이는 설명. 경로를 하나도 열지 않는다.
#:
#: `datasets.files` — 게이트웨이가 로컬 데이터셋을 찾는 폴더를 `PIPER_PLUGIN_LEROBOT_DIR` 로 받는다
#: (SDK `self.env.lerobot_dir`). **플랫폼이 보장하는 것은 그 경로가 맞다는 것 하나다.** 잠금(녹화·편집과
#: 겹치지 않기), 형식 호환(게이트웨이의 LeRobot 이 바뀌면 깨질 수 있다), 원본 보호, 반쯤 쓴 폴더·사이드카
#: 정리는 전부 플러그인의 책임이고, 이 선언으로 생긴 데이터셋 문제는 플랫폼 버그로 받지 않는다.
#: 막는 장치가 아니라 선언이다 — 플러그인은 게이트웨이와 같은 사용자로 돌아 파일을 막을 수 없다. 그래서
#: 사람이 보고 책임을 정하도록 권한 배지·`piper-plugin check`·게이트웨이 로그가 이 사실을 말한다.
#: 할 수 있으면 `datasets.read`·`datasets.write` 를 쓴다 (feature/plugins.md §5-1)
DECLARATIONS: Final[dict[str, str]] = {
    "datasets.files": "데이터셋 폴더를 직접 읽고 쓴다 — 잠금·형식 호환·원본 보호는 플러그인 책임 (플랫폼 보호 밖)",
}

ALL: Final = "*"
#: `*` 로도 못 가는 곳
#: 확장 추가는 이미지에 장치 권한(USB·시리얼)을 주는 일이라 사람의 행위다 (feature/pika.md §2)
NEVER_PREFIXES: Final = ("/api/auth/", "/api/system/extensions")


def known(scope: str) -> bool:
    return scope == ALL or scope in SCOPES or scope in DECLARATIONS


def _glob(p: str) -> re.Pattern:
    return re.compile("".join(".+" if part == "*" else re.escape(part) for part in re.split(r"(\*)", p)) + r"\Z")


def _rule_matches(rule: Rule, method: str, path: str) -> bool:
    m, p = rule
    if m != method:
        return False
    if "*" in p:
        return bool(_glob(p).match(path))
    if p.endswith("/"):
        return path == p[:-1] or path.startswith(p)
    return path == p


def allows(scopes: set[str] | frozenset[str], method: str, path: str) -> bool:
    """이 범위 묶음이 이 요청을 통과시키는가."""
    method = method.upper()
    if any(path.startswith(p) for p in NEVER_PREFIXES):
        return False
    if ALL in scopes:
        return True
    for s in scopes:
        for rule in SCOPES.get(s, ()):
            if _rule_matches(rule, method, path):
                return True
    return False


def describe(scopes: list[str]) -> list[dict]:
    """화면의 권한 배지 재료 — 범위마다 어떤 경로가 열리는지."""
    out = []
    for s in scopes:
        if s == ALL:
            out.append({"scope": s, "rules": [["*", "/api/* (auth 제외)"]]})
        elif s in DECLARATIONS:
            out.append({"scope": s, "rules": [], "note": DECLARATIONS[s]})
        else:
            out.append({"scope": s, "rules": [list(r) for r in SCOPES.get(s, ())]})
    return out
