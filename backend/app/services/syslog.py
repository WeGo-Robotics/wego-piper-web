"""데몬 저널을 웹으로 — "무슨 오류가 났나" 를 SSH 없이 본다.

컨테이너 게이트웨이는 호스트 저널을 못 읽는다 — unitd 가 읽어 준다. 소스로 도는
기계에서 unitd 가 없으면 여기서 직접 journalctl 을 부른다(같은 파서 — 표는 하나).

macOS 에는 저널이 없다 — launchd 가 데몬의 stdout·stderr 를 `~/.piper/log/piper-<유닛>.log` 로 받는다
(deploy/mac/launchd). 그 파일을 읽어 **같은 모양**의 항목으로 돌려준다(`_fetch_files`). 허용 목록·레벨 판정·반복
묶기는 unitd 것을 그대로 쓴다 — 표는 하나다.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import time
from pathlib import Path

logger = logging.getLogger(__name__)

#: macOS 데몬 로그 자리 — deploy/mac/launchd 의 @@LOG_DIR@@ 와 같다
DAEMON_LOG_DIR = Path(os.environ.get("PIPER_DAEMON_LOG_DIR", "~/.piper/log")).expanduser()
#: 파일 끝에서 읽는 양 — 거를수록 더 읽어야 하지만 끝없이 읽지는 않는다
_TAIL_BYTES = 4 * 1024 * 1024
_STAMP = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})[,.](\d{3})")


def _unitd():
    """`daemons/` 는 패키지로 설치되지 않는다 — 저장소 뿌리를 경로에 넣고 가져온다(게이트웨이는 backend/ 에서 뜬다)."""
    root = str(Path(__file__).resolve().parents[3])
    if root not in sys.path:
        sys.path.insert(0, root)
    from daemons import unitd

    return unitd


def fetch(unit: str, lines: int, level: str, since: str | None) -> dict:
    from app.services import units
    from piper_bus import contract as C

    if units.unitd_available():
        try:
            out = units._bus().rpc_call(C.UNITD, "logs", [unit, lines, level, since], timeout=30)
            return {**out, "via": "unitd"}
        except Exception as exc:
            raise RuntimeError(str(exc))
    if sys.platform == "darwin":
        return {**_fetch_files(unit, lines, level, since), "via": "local"}
    fetch_logs = _unitd().fetch_logs          # 같은 파서·같은 허용 목록
    try:
        return {**fetch_logs(unit, lines, level, since, docker_container=None), "via": "local"}
    except FileNotFoundError:
        raise RuntimeError("저널을 읽을 수 없습니다 — 서비스 관리 데몬(piper-unitd)이 없고 journalctl 도 없습니다")


def _since_epoch(since: str | None) -> float:
    """unitd 가 받는 `since` 모양(`_SINCE`) → 시각. 모르는 모양은 unitd 처럼 ValueError."""
    from datetime import datetime, timedelta

    if not since:
        return 0.0
    u = _unitd()
    if not u._SINCE.match(since):
        raise ValueError(f"시각 모양이 아닙니다: {since}")
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    if since == "today":
        return today.timestamp()
    if since == "yesterday":
        return (today - timedelta(days=1)).timestamp()
    m = re.match(r"^(\d+) ?(min|minutes?|hours?|days?) ago$", since)
    if m:
        n, what = int(m[1]), m[2]
        sec = 60 if what.startswith("min") else 3600 if what.startswith("hour") else 86400
        return time.time() - n * sec
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(since, fmt).timestamp()
        except ValueError:
            continue
    raise ValueError(f"시각 모양이 아닙니다: {since}")


def _tail_lines(path: Path) -> list[str]:
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - _TAIL_BYTES))
        data = f.read()
    text = data.decode("utf-8", "replace")
    rows = text.splitlines()
    return rows[1:] if size > _TAIL_BYTES else rows      # 잘린 첫 줄은 버린다


def _fetch_files(unit: str, lines: int, level: str, since: str | None) -> dict:
    """macOS — launchd 로그 파일을 읽는다. 시각이 없는 줄(트레이스백·uvicorn 접근 로그)은 앞줄의 시각을 물려받는다."""
    from datetime import datetime

    u = _unitd()
    if level not in u.LEVEL_RANK:
        raise ValueError(f"모르는 레벨입니다: {level}")
    names = [x.removeprefix("piper-").removesuffix(".service") for x in u.log_units(unit)]
    t_since = _since_epoch(since)
    lines = max(1, min(int(lines), u.LOG_LINE_CAP))
    entries: list[dict] = []
    for n in names:
        path = DAEMON_LOG_DIR / f"piper-{n}.log"
        if not path.is_file():
            continue
        # 첫 시각이 나오기 전의 줄은 시각을 **모른다**(0 — `as_text` 가 `--:--:--`). 파일 수정 시각을 주면 그 줄이
        # "지금" 으로 정렬돼 맨 뒤로 가고 `since` 도 통과한다 — 거짓 시각이다
        t = 0.0
        rows = _tail_lines(path)
        stamped = []
        for line in rows:
            m = _STAMP.match(line)
            if m:
                t = datetime.strptime(m[1], "%Y-%m-%d %H:%M:%S").timestamp() + int(m[2]) / 1000
            stamped.append({"t": t, "unit": n, "level": u.infer_level(line, 6), "msg": line})
        entries += stamped
    entries.sort(key=lambda e: e["t"])        # 안정 정렬 — 같은 시각의 줄은 파일 순서 그대로
    if t_since:
        entries = [e for e in entries if e["t"] >= t_since]
    need = u.LEVEL_RANK[level]
    kept = u.collapse_repeats([e for e in entries if u.LEVEL_RANK.get(e["level"], 1) >= need])
    return {"entries": kept[-lines:], "scanned": len(entries), "source": "files",
            "truncated": len(kept) > lines, "partial": False}


def as_text(entries: list[dict]) -> str:
    from datetime import datetime

    rows = []
    for e in entries:
        ts = datetime.fromtimestamp(e["t"]).strftime("%m-%d %H:%M:%S") if e.get("t") else "--:--:--"
        rows.append(f"{ts} {e.get('unit', ''):8s} {e.get('level', ''):7s} {e.get('msg', '')}")
    return "\n".join(rows) + ("\n" if rows else "")
