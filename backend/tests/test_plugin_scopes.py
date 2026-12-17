"""권한 범위 표가 **실제 라우트**를 가리키는가 (feature/plugins.md §5).

경로가 바뀌면 표가 조용히 빈 범위가 된다 — 플러그인이 403 을 받는데 이유를 모른다.
"""

from __future__ import annotations

import re

import pytest

from app.core import plugin_scopes as S
from app.main import app


def _routes() -> set[tuple[str, str]]:
    out = set()
    for r in app.routes:
        methods = getattr(r, "methods", None) or set()
        path = getattr(r, "path", "")
        for m in methods:
            out.add((m, path))
    return out


@pytest.mark.parametrize("scope", sorted(S.SCOPES))
def test_every_rule_points_at_a_real_route(scope):
    routes = _routes()
    for method, path in S.SCOPES[scope]:
        if "*" in path:
            # `*` 는 라우트의 `{id}` 자리 — 그 자리를 `*` 로 바꾼 라우트가 있어야 한다
            ok = any(m == method and re.sub(r"\{[^}]+\}", "*", p) == path for m, p in routes)
        elif path.endswith("/"):
            ok = any(m == method and (p == path[:-1] or p.startswith(path)) for m, p in routes)
        else:
            ok = (method, path) in routes
        assert ok, f"{scope}: {method} {path} 라우트가 없다"


def test_star_allows_everything_but_auth():
    assert S.allows({"*"}, "POST", "/api/models/inference/start")
    assert S.allows({"*"}, "DELETE", "/api/plugins/x")
    assert not S.allows({"*"}, "PUT", "/api/auth/password")
    assert not S.allows({"*"}, "POST", "/api/auth/logout")


def test_prefix_and_exact_matching():
    s = {"vision.read", "inference.stop"}
    assert S.allows(s, "GET", "/api/vision/detections")
    assert S.allows(s, "GET", "/api/vision")             # 접두사는 자기 자신도 포함
    assert not S.allows(s, "POST", "/api/vision/start")   # 메서드가 다르다
    assert S.allows(s, "POST", "/api/models/inference/stop")
    assert not S.allows(s, "POST", "/api/models/inference/stop-all")   # 정확히만
    assert not S.allows(set(), "GET", "/api/activity")


def test_task_change_is_a_declared_scope():
    """오케스트레이터 이관(§12)의 필수 범위 — 판단을 언어 정책에 전달하는 길."""
    assert S.allows({"params.write"}, "POST", "/api/params")
    assert S.allows({"vision.judge"}, "POST", "/api/vision/judge")
    assert S.allows({"eval.write"}, "POST", "/api/eval/log")


def test_robot_read_reaches_the_end_pose_but_never_moves_the_arm():
    """팔은 추론으로만 움직인다(feature/plugins.md §7-5) — 읽기 범위가 조그로 새면 안 된다."""
    s = {"robot.read"}
    assert S.allows(s, "GET", "/api/robots/end-pose/can0")
    assert not S.allows(s, "POST", "/api/robots/end-pose/jog")
    assert not S.allows(s, "POST", "/api/robots/jog/goal")
    assert not S.allows(s, "GET", "/api/robots/current")
    # 관절 부하는 읽기만 — 임계를 바꾸는 POST 는 사람의 몫이다 (plugins/grasp-guard 가 읽는다)
    assert S.allows(s, "GET", "/api/robots/load")
    assert not S.allows(s, "POST", "/api/robots/load")


def test_datasets_read_is_get_only():
    s = {"datasets.read"}
    assert S.allows(s, "GET", "/api/datasets")
    assert S.allows(s, "GET", "/api/datasets/user/apple")
    assert S.allows(s, "GET", "/api/datasets/user/apple/videos/observation.images.top/0/0")
    assert S.allows(s, "GET", "/api/datasets/edit-status")
    assert not S.allows(s, "POST", "/api/datasets/user/apple/edit")
    assert not S.allows(s, "DELETE", "/api/datasets/user/apple")


def test_datasets_write_opens_only_the_copy_routes():
    """`POST /api/datasets/` 접두사로 열면 업로드(허브로 내보냄)·hf-cli(.env 쓰기)까지 열린다 — 라우트 하나씩."""
    s = {"datasets.write"}
    assert S.allows(s, "POST", "/api/datasets/user/apple/edit")       # id 에 `/` 가 든다
    assert S.allows(s, "POST", "/api/datasets/apple/delta")
    for path in ("/api/datasets/user/apple/upload", "/api/datasets/hf-cli", "/api/datasets/user/apple/update-task",
                 "/api/datasets/user/apple/repair-index", "/api/datasets/user/apple/decode-cache/delete",
                 "/api/datasets//edit", "/api/datasets/user/apple/edit/x"):
        assert not S.allows(s, "POST", path), path
    assert not S.allows(s, "DELETE", "/api/datasets/user/apple")
    assert not S.allows(s, "GET", "/api/datasets/user/apple")            # 읽기는 datasets.read 로 따로


def test_declarations_are_known_but_open_no_route():
    """`datasets.files` 는 경로를 열지 않는 선언이다. `*` 에도 들지 않는다 — 따로 적어야 받는다."""
    assert S.known("datasets.files")
    assert not S.allows({"datasets.files"}, "GET", "/api/datasets")
    assert not set(S.DECLARATIONS) & set(S.SCOPES)
    d = S.describe(["datasets.files"])[0]
    assert d["rules"] == [] and "책임" in d["note"]
