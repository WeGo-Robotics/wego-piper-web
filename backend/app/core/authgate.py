"""로그인 관문 — 세션 쿠키가 없으면 통과시키지 않는다.

## ⚠ `BaseHTTPMiddleware` 를 쓰지 않는다

두 가지가 안 된다:

1. **WebSocket 을 아예 못 본다.** `/ws` 는 학습 로그와 프로세스 상태를 흘리는데, 그게
   인증 밖에 남으면 막은 의미가 반쯤 사라진다.
2. **끝나지 않는 스트림과 안 맞는다.** MJPEG 프리뷰(`/api/cameras/*/preview`)는 응답이
   끝나지 않는다 — 응답을 한 번 감싸는 미들웨어는 이런 것에서 탈이 난다.

그래서 순수 ASGI 로 짠다. `scope` 만 보고 결정하고, 통과시킬 때는 **아무것도 감싸지
않는다** — 통과가 공짜여야 프리뷰가 느려지지 않는다.

## ⚠ 열어 두는 것들

| 경로 | 왜 |
|---|---|
| `/api/estop/*` | **멈추는 것을 막을 이유가 없다.** 그리고 heartbeat 가 401 이면 estopd 가 "브라우저가 죽었다" 로 읽어 추론을 SIGKILL 한다 — 인증을 붙이려다 추론을 끊는 셈이다 |
| `/api/auth/*` | 로그인 자체 |
| `/health` | 헬스체크는 컴포즈·감시가 본다 |
| `/api/ext/v1/*` | 자기 Bearer 토큰이 이미 있다(`external.py`) |
| `OPTIONS` | CORS 프리플라이트는 본 요청이 아니다 |
| 프론트 정적 파일 | 게이트웨이가 dist 를 줄 때만(Mac). Linux 는 nginx 가 관문 앞에서 준다 — 같은 범위다 |
"""

from __future__ import annotations

import json

from app.services.auth import COOKIE

#: ⚠ 접두사 비교라 **끝의 `/` 가 중요하다.** `/api/estop` 으로 두면 `/api/estopX` 같은
#: 것이 같이 열린다. 지금 그런 라우터는 없지만, 여는 규칙은 좁을수록 좋다.
OPEN_PREFIXES = (
    "/health",
    "/api/estop/",
    "/api/ext/v1/",
    "/api/auth/",
)

DENY = {"detail": "로그인이 필요합니다"}


def _open(scope) -> bool:
    if scope.get("method") == "OPTIONS":
        return True
    path = scope.get("path", "")
    if any(path.startswith(p) for p in OPEN_PREFIXES):
        return True
    # 게이트웨이가 프론트까지 줄 때(Mac 네이티브) 그 정적 파일은 연다 — Linux 에서 nginx 가 관문 앞에서 주던 것과 같다.
    # 로그인 화면이 이 SPA 다. 막으면 아무도 못 들어온다 (app/core/frontend.py)
    from app.core import frontend

    return frontend.SERVING and frontend.is_frontend_path(path)


def _bearer(scope) -> str | None:
    """`Authorization: Bearer <토큰>`. 플러그인 실행 토큰만 여기로 온다 — 외부 API 는 열린
    접두사라 이 함수에 닿기 전에 통과한다."""
    for k, v in scope.get("headers", []):
        if k == b"authorization":
            kind, _, token = v.decode("latin-1").strip().partition(" ")
            if kind.lower() == "bearer" and token:
                return token.strip()
    return None


def _cookie(scope) -> str | None:
    """세션 쿠키. 헤더를 직접 뒤진다 — `Request` 를 만들면 본문 수신까지 얽힌다."""
    for k, v in scope.get("headers", []):
        if k != b"cookie":
            continue
        for part in v.decode("latin-1").split(";"):
            name, _, val = part.strip().partition("=")
            if name == COOKIE:
                return val
    return None


async def _deny(scope, send) -> None:
    if scope["type"] == "websocket":
        # ⚠ accept 하지 않고 닫는다. 1008 = policy violation.
        await send({"type": "websocket.close", "code": 1008})
        return
    body = json.dumps(DENY).encode()
    await send({"type": "http.response.start", "status": 401,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


async def _forbid(scope, send, detail: str) -> None:
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    body = json.dumps({"detail": detail}).encode()
    await send({"type": "http.response.start", "status": 403,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


class AuthGate:
    """세션이 없으면 401(HTTP) · 1008(WS). 비밀번호가 없으면 **아무것도 안 한다.**"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        # 플러그인 실행 토큰 (feature/plugins.md §5). 로그인이 꺼져 있어도 **범위는 건다** —
        # 매니페스트가 선언한 권한이 곧 플러그인이 할 수 있는 일의 전부여야 하고, 그게
        # 로그인 설정에 따라 달라지면 권한 화면이 거짓말이 된다.
        token = _bearer(scope)
        if token is not None:
            from app.core import plugin_scopes
            from app.services.plugins import registry

            path = scope.get("path", "")
            # `/api/auth/*` 는 열린 접두사지만 **토큰을 든 플러그인에게는 닫혀 있다** —
            # 비밀번호를 바꾸거나 로그인을 끄는 것은 사람의 행위다 (`*` 라도).
            if any(path.startswith(p) for p in plugin_scopes.NEVER_PREFIXES):
                await _forbid(scope, send, "플러그인은 로그인 설정을 만질 수 없습니다" if path.startswith("/api/auth/")
                              else "플러그인은 장치 확장을 더하거나 지울 수 없습니다")
                return
            if _open(scope):
                await self.app(scope, receive, send)
                return
            grant = registry.grant_for(token)
            if grant is None:
                await _deny(scope, send)
                return
            if not plugin_scopes.allows(grant.scopes, scope.get("method", "GET"), scope.get("path", "")):
                await _forbid(scope, send,
                              f"플러그인 '{grant.name}' 의 권한 밖입니다 — plugin.yaml 의 permissions 에 범위를 더하세요")
                return
            scope["piper_plugin"] = grant.name
            await self.app(scope, receive, send)
            return

        if _open(scope):
            await self.app(scope, receive, send)
            return
        from app.services import auth

        if not auth.enabled() or auth.check(_cookie(scope)):
            await self.app(scope, receive, send)
            return
        await _deny(scope, send)
