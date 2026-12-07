"""프론트 정적 서빙 — nginx 컨테이너가 없는 곳(Mac 네이티브)에서 게이트웨이가 `frontend/dist` 를 준다
(feature/mac-host.md §4-7).

Linux 배포는 nginx 가 `/` 를 주고 게이트웨이 경로만 넘긴다(`frontend/nginx.conf`). 여기는 같은 규칙을 게이트웨이
안에서 건다: 게이트웨이 경로(`BACKEND_PREFIXES`)는 라우터가, 나머지는 dist 의 파일이거나 `index.html`(SPA 라우팅 —
nginx 의 `try_files $uri $uri/ /index.html`).

⚠ **정적 파일은 로그인 없이 열린다** — Linux 에서 nginx 가 주는 것과 같다. 로그인 화면이 이 SPA 라서 막으면 아무도
  못 들어온다(`authgate._open`). 게이트웨이 경로는 지금처럼 관문을 지난다.
⚠ 라우터를 **다 붙인 뒤에** 건다 — 모든 경로를 받는 GET 이라 앞에 있으면 `/api/...` 를 가로챈다.
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

#: 게이트웨이가 답하는 경로 — nginx.conf 가 백엔드로 넘기던 것과 같다. 여기 걸리면 정적으로 떨어지지 않는다
#: (못 찾은 `/api/...` 에 index.html 을 주면 화면이 JSON 대신 HTML 을 받아 엉뚱한 데서 깨진다).
BACKEND_PREFIXES = ("/api/", "/ws", "/plugins/", "/docs", "/redoc", "/openapi.json", "/health")
_BACKEND_EXACT = ("/api",)

#: 이 프로세스가 프론트를 주고 있나 — 인증 관문이 본다. Linux(nginx)에서는 늘 거짓이다.
SERVING = False


def is_frontend_path(path: str) -> bool:
    return path not in _BACKEND_EXACT and not any(path.startswith(p) for p in BACKEND_PREFIXES)


def mount(app, dist: str | Path) -> bool:
    """`dist` 를 `/` 에 건다. index.html 이 없으면 안 걸고 False — 게이트웨이는 API 로만 뜬다."""
    global SERVING
    from fastapi import HTTPException
    from fastapi.responses import FileResponse

    root = Path(dist).expanduser().resolve()
    index = root / "index.html"
    if not index.is_file():
        logger.warning("프론트를 안 준다 — %s 에 index.html 이 없다 (PIPER_FRONTEND_DIST)", root)
        return False

    @app.get("/{path:path}", include_in_schema=False)
    async def _frontend(path: str):
        if not is_frontend_path("/" + path):
            raise HTTPException(status_code=404)
        f = (root / path).resolve()
        if path and f.is_file() and root in f.parents:
            # 빌드가 해시를 붙인 것(assets/)은 오래 둔다 — 내용이 바뀌면 이름이 바뀐다
            cache = "public, max-age=31536000, immutable" if path.startswith("assets/") else "no-cache"
            return FileResponse(f, headers={"Cache-Control": cache})
        # index.html 은 매번 묻게 한다 — 업데이트 뒤 옛 화면(옛 해시를 가리키는)이 남지 않게
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    SERVING = True
    logger.info("프론트를 준다 — %s", root)
    return True
