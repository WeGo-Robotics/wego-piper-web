"""플러그인이 데이터셋을 만지는 두 길 (feature/plugins.md §5-1, wego-piper-web#7).

- 2안 `datasets.write`: 편집 유닛(`DATASET_EDIT` 잠금)으로 **사본만** 만든다 — 원본을 고치는 편집·
  split·merge·`/delta` 의 force 는 플러그인이면 거절
- 사람(세션)은 지금과 같다 — 원본 편집도 되고, 새로 연 `new_repo_id` 로 사본도 뽑는다
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.routers import datasets as R
from app.services.plugins import Grant, registry


class FakeEditPM:
    def __init__(self) -> None:
        self.args = None

    async def start(self, args):
        self.args = args


@pytest.fixture
def edit(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "lerobot_dir", tmp_path / "lerobot")
    monkeypatch.setattr(settings, "datasets_dir", tmp_path / "hub")
    (tmp_path / "lerobot" / "user" / "apple" / "meta").mkdir(parents=True)
    (tmp_path / "lerobot" / "user" / "apple" / "meta" / "info.json").write_text("{}")
    pm = FakeEditPM()
    monkeypatch.setattr(R, "_edit_pm", pm)
    registry._grants.clear()
    yield pm
    registry._grants.clear()


@pytest.fixture
def c():
    return TestClient(app)


def _plugin(*scopes: str) -> dict:
    registry._grants["tok"] = Grant(name="ep", scopes=frozenset(scopes))
    return {"Authorization": "Bearer tok"}


def _body(**kw) -> dict:
    return {"operation": "delete_episodes", "params": {"episode_indices": [1, 3]}, **kw}


def test_plugin_makes_a_copy_in_the_gateway_lerobot_dir(c, edit):
    from app.core.config import settings

    r = c.post("/api/datasets/user/apple/edit", json=_body(new_repo_id="user/apple_clean"),
               headers=_plugin("datasets.write"))
    assert r.status_code == 200, r.text
    assert r.json()["output_id"] == "user/apple_clean"
    assert "--new_repo_id=user/apple_clean" in edit.args
    # 사본 자리는 편집 유닛의 HF_LEROBOT_HOME 이 아니라 게이트웨이가 찾는 폴더
    assert f"--new_root={settings.lerobot_dir / 'user' / 'apple_clean'}" in edit.args


def test_plugin_cannot_edit_the_original(c, edit):
    r = c.post("/api/datasets/user/apple/edit", json=_body(), headers=_plugin("datasets.write"))
    assert r.status_code == 403 and "new_repo_id" in r.json()["detail"]
    assert edit.args is None


@pytest.mark.parametrize("op", ["split", "merge"])
def test_plugin_cannot_split_or_merge(c, edit, op):
    r = c.post("/api/datasets/user/apple/edit", json={"operation": op, "params": {}, "new_repo_id": "user/x"},
               headers=_plugin("datasets.write"))
    assert r.status_code == 403
    assert edit.args is None


def test_copy_never_overwrites(c, edit):
    r = c.post("/api/datasets/user/apple/edit", json=_body(new_repo_id="user/apple"),
               headers=_plugin("datasets.write"))
    assert r.status_code == 409
    assert edit.args is None


@pytest.mark.parametrize("bad", ["../etc", "apple", "user/../../x", "user/a b", "/abs/x"])
def test_copy_name_cannot_leave_the_folder(c, edit, bad):
    r = c.post("/api/datasets/user/apple/edit", json=_body(new_repo_id=bad), headers=_plugin("datasets.write"))
    assert r.status_code == 400, bad
    assert edit.args is None


def test_without_the_scope_the_gate_refuses(c, edit):
    r = c.post("/api/datasets/user/apple/edit", json=_body(new_repo_id="user/apple_clean"),
               headers=_plugin("datasets.read"))
    assert r.status_code == 403 and "permissions" in r.json()["detail"]
    assert edit.args is None


def test_human_edit_is_unchanged(c, edit):
    """세션(사람)은 원본 편집이 그대로 된다 — 지금까지의 화면 동작."""
    r = c.post("/api/datasets/user/apple/edit", json=_body())
    assert r.status_code == 200
    assert not any(a.startswith("--new_repo_id") for a in edit.args)
    assert r.json()["output_id"] == "user/apple"


def test_plugin_cannot_force_a_delta(c, edit):
    r = c.post("/api/datasets/user/apple/delta", json={"force": True}, headers=_plugin("datasets.write"))
    assert r.status_code == 403 and "force" in r.json()["detail"]
    assert edit.args is None
