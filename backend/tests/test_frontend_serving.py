"""게이트웨이가 프론트를 직접 줄 때(Mac 네이티브 — nginx 가 없다, feature/mac-host.md §4-7).

잠그는 것:
1. 게이트웨이 경로는 라우터가 받고, 못 찾은 `/api/...` 에 index.html 을 주지 않는다
2. 나머지는 dist 의 파일이거나 index.html (SPA 라우팅) — dist 밖 파일은 안 준다
3. 로그인을 켜도 정적 파일은 열리고 API 는 막힌다 — 로그인 화면이 이 SPA 다
4. Linux(설정 없음)에서는 아무것도 안 바뀐다
"""
import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def dist(tmp_path):
    d = tmp_path / "dist"
    (d / "assets").mkdir(parents=True)
    (d / "index.html").write_text("<html>SPA</html>")
    (d / "assets" / "app-abc123.js").write_text("console.log(1)")
    (d / "favicon.svg").write_text("<svg/>")
    (tmp_path / "secret.txt").write_text("밖")
    return d


@pytest.fixture
def served(dist, monkeypatch):
    from app.core import frontend

    monkeypatch.setattr(frontend, "SERVING", False)
    app = FastAPI()
    r = APIRouter()
    r.add_api_route("/api/ping", lambda: {"ok": True})
    app.include_router(r)
    assert frontend.mount(app, dist)
    return app


def test_spa_routes_files_and_backend_paths(served):
    c = TestClient(served)
    assert c.get("/api/ping").json() == {"ok": True}
    r = c.get("/api/없는것")
    assert r.status_code == 404 and "SPA" not in r.text, "못 찾은 API 에 index.html 을 줬다"
    for path in ("/", "/recording", "/settings/security"):
        r = c.get(path)
        assert r.status_code == 200 and r.text == "<html>SPA</html>" and r.headers["cache-control"] == "no-cache", path
    r = c.get("/assets/app-abc123.js")
    assert r.text == "console.log(1)" and "immutable" in r.headers["cache-control"]
    assert c.get("/favicon.svg").text == "<svg/>"
    assert c.get("/..%2Fsecret.txt").text == "<html>SPA</html>", "dist 밖 파일을 줬다"
    for path in ("/ws", "/docs", "/plugins/x/ui", "/openapi.json", "/health"):
        assert "SPA" not in c.get(path).text, f"{path} 가 정적으로 떨어졌다"


def test_missing_dist_does_not_serve(tmp_path, monkeypatch):
    from app.core import frontend

    monkeypatch.setattr(frontend, "SERVING", False)
    assert not frontend.mount(FastAPI(), tmp_path / "없음")
    assert frontend.SERVING is False


def test_login_gate_opens_the_spa_but_not_the_api(served, monkeypatch):
    from app.core.authgate import AuthGate
    from app.services import auth

    monkeypatch.setattr(auth, "enabled", lambda: True)
    monkeypatch.setattr(auth, "check", lambda cookie: False)
    c = TestClient(AuthGate(served))
    assert c.get("/").status_code == 200, "로그인 화면(SPA)을 막았다 — 아무도 못 들어온다"
    assert c.get("/assets/app-abc123.js").status_code == 200
    assert c.get("/api/ping").status_code == 401


def test_linux_without_the_setting_keeps_the_gate_as_it_was(monkeypatch):
    from app.core import authgate, frontend

    monkeypatch.setattr(frontend, "SERVING", False)
    assert not authgate._open({"type": "http", "method": "GET", "path": "/"})
    assert not authgate._open({"type": "http", "method": "GET", "path": "/api/datasets"})
    assert authgate._open({"type": "http", "method": "GET", "path": "/api/estop/heartbeat"})
