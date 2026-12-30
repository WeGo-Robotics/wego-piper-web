"""piper-mcp — 외부 제어 API(`/api/ext/v1`) 위의 MCP 어댑터, stdio (feature/agent-cli.md §4-3).

로컬 코딩 에이전트(Claude Code 등)가 로봇을 **미션 수준**으로 조종하는 창구다. 도구는 ext v1 과
1:1 이고 — 상태·미션·플러그인·검출·detectord·E-stop — 장치 수준(추론 시작·조그·캘리브레이션)은
없다. 외부 API 의 원칙 그대로다: 준비는 사람 몫이고 전제가 안 되면 409 가 온다.

**예외가 하나 있다.** `--motion` 으로 띄우면 팔을 말단 목표로 직접 움직이는 도구 다섯이 더 생긴다
(feature/llm-direct-control.md §6). 게이트웨이 쪽 문(`PIPER_EXT_MOTION`)도 열려 있어야 움직인다.

## 왜 stdio 인가 — 데드맨

이 서버는 에이전트(CLI)의 **자식 프로세스**다. 에이전트가 죽으면(창을 닫든 크래시든) stdin 이
닫혀 서버가 끝나고 heartbeat 가 끊기며 estopd 가 2.5초 안에 팔을 세운다. 데드맨이 프로세스
수명에 묶인다 — "외부 시스템이 죽으면 로봇이 선다"(external-api.md §1)가 추가 코드 없이 성립한다.

## heartbeat 는 도구가 아니다 — 서버가 펌프한다, 자기 미션에만

LLM 의 턴은 500ms 주기를 못 지킨다. 그래서 `piper_mission_start` 가 성공하면 이 프로세스가
박동 스레드를 켜고, 그 미션이 끝남·취소·사라짐을 보이면 끈다. **자기가 시작하지 않은 미션에는
펌프하지 않는다** — 브라우저가 시작한 추론을 여기서 살려 두면 브라우저가 죽어도 로봇이 안 서는,
거짓 데드맨이 된다(agent-cli.md §3 원칙 2).

## 의존

`mcp` SDK 는 선택 의존이다(`pip install 'piper_plugin[mcp]'`). 핵심(`PiperMcp`·`HeartbeatPump`)은
SDK 없이 import 되고 테스트된다 — SDK 는 `build_server()`·`main()` 에서만 쓴다. v1(FastMCP)·
v2(MCPServer) 둘 다 받는다. REST 는 `piper_plugin.api.Api`(표준 라이브러리) 그대로다.

⚠ stdout 은 프로토콜 채널이다. 로그는 전부 stderr 로.
⚠ 이 파일의 한국어(도구 설명·오류)는 화면 문구가 아니라 에이전트가 읽는 글이다 —
   `tools/i18n.py` 의 `PY_SKIP_FILES` 가 이 파일을 뺀다.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from piper_plugin.api import Api, Response

logger = logging.getLogger("piper-mcp")

EXT = "/api/ext/v1"
HEARTBEAT_S = 0.5      # external-api.md §1: 500ms~1s 권장
POLL_S = 2.0           # 미션이 끝났나 보는 주기
ESTOP_TIMEOUT_S = 2.5  # 실측값 — 설명에만 쓴다. 판정은 estopd 가 한다

#: 도구 이름의 정본 — `build_server()` 가 정확히 이것들을 등록한다 (테스트가 대조).
#: ext v1 의 제어 표면 12개 + 진단 꾸러미 `piper_context` 하나(읽기 전용 — 리소스로도 내지만, 클라이언트가
#: 도구를 훨씬 잘 찾으므로 "왜 죽었나" 의 첫 손잡이는 도구로도 둔다. agent-cli.md §4-4)
TOOL_NAMES = (
    "piper_status", "piper_context", "piper_episode_bundle",
    "piper_missions", "piper_mission_get", "piper_mission_start", "piper_mission_cancel",
    "piper_plugins", "piper_plugin_start", "piper_plugin_stop",
    "piper_detections", "piper_vision_start", "piper_vision_stop",
    "piper_estop",
)

#: `--motion` 일 때만 더 등록하는 것 — 없으면 모델은 이런 도구가 있는 줄도 모른다
MOTION_TOOL_NAMES = ("piper_motion_start", "piper_look", "piper_locate", "piper_move", "piper_motion_stop")
#: 자세 넷 × (이동 + 그리퍼)를 기다린다
MOVE_TIMEOUT_S = 120.0

#: 읽기 전용 리소스 — ext v1 §4-4 의 GET 들. 도구 없이 "읽기" 로 붙는다
RESOURCE_URIS = ("piper://context", "piper://status", "piper://missions", "piper://plugins",
                 "piper://datasets", "piper://eval/stats", "piper://training")
#: 에피소드 요약 템플릿 — `{+dataset_id}` 는 `user/name` 처럼 `/` 가 든 id 를 받는다 (RFC 6570 reserved expansion)
EPISODE_TEMPLATE = "piper://datasets/{+dataset_id}/episodes/{episode}"

INSTRUCTIONS = """PIPER 로봇 게이트웨이를 미션 수준으로 조종한다 (feature/agent-cli.md §4-3, feature/external-api.md).
- 먼저 piper_status 로 무엇이 돌고 있는지 본다. 미션은 동시에 하나다.
- piper_mission_start 는 dry_run 이 기본이다. 실물로 팔을 움직이는 것은 사람이 명시적으로 허락한 뒤에만 dry_run=false 로.
- 장치 준비(정책 배포·카메라·캘리브레이션)는 사람 몫이다. 전제가 안 되면 409 가 온다 — 장치를 손대려 하지 말고 사람에게 말한다.
- heartbeat 는 이 서버가 자기가 시작한 미션에만 자동으로 보낸다. 이 서버의 부모(당신)가 죽으면 로봇은 2.5초 안에 선다 — 그게 설계다.
- 위험하면 piper_estop. 즉시 멈춘다. 묻지 말고 누른다.
"""

#: `--motion` 일 때만 위에 덧붙인다. 숫자는 도구 설명에 있다 (llm-direct-control.md §6-1)
MOTION_INSTRUCTIONS = """
팔 직접 조종 (--motion):
- 순서: piper_motion_start → piper_look → piper_move 를 되풀이 → piper_motion_stop. 닫으면 세션 요약이 온다.
- 시키는 것은 집게 중심이 갈 자리다. 관절이 아니다. 좌표계와 단위는 piper_move 의 설명에 있다.
- 범위 밖 목표는 잘라서 가지 않고 거절한다. code 와 reason 을 읽고 고쳐 부른다. 같은 목표를 다시 내지 않는다.
- 쥐었는지는 화면이 아니라 gripper.holding 으로 확인한다.
- 세션에는 예산(동작 수·시간)이 있고 오래 부르지 않으면 닫힌다. 남은 것은 결과에 있다. 사람이 닫은 세션은 다시 열지 말고 묻는다.
- 문이 닫혀 있으면 403 이 온다. 설정이나 장치를 손대려 하지 말고 사람에게 말한다.
- 실물 팔은 state 가 waiting 으로 열린다. 사람이 화면에서 허락할 때까지 move 와 look 은 waiting 을 준다 — 사람에게 허락을 청하고
  기다린다. 스스로 허락하려 하지 않는다. 한 걸음의 한도는 시작할 때 온 limits 를 따른다(도구 설명의 숫자보다 작고,
  orient 로 도는 것도 그 각도 안이다).
- code 가 contact 면 무언가에 닿아서 섰고 조금 물러난 것이다. 화면을 보고 왜 닿았는지 알기 전에는 같은 쪽으로 가지 않는다.
- 이 서버가 죽으면 팔은 2.5초 안에 선다. 위험하면 piper_estop — 묻지 말고 누른다.
"""


class GatewayError(RuntimeError):
    """게이트웨이가 2xx 가 아니었다 — 상태 코드와 본문의 detail, 그리고 다음에 할 일을 든다."""

    HINTS = {
        0: "게이트웨이 주소가 맞고 떠 있는지 본다 (--api)",
        401: "토큰이 틀렸다 — PIPER_API_TOKEN 이 게이트웨이 backend/.env 의 값과 같아야 한다",
        403: "이 토큰으로는 못 하는 일이다",
        404: "그런 것이 없다",
        409: "전제가 안 됐다(다른 활동·미션·준비 안 된 장치) — 사람이 화면에서 정리해야 한다",
        503: "외부 API 가 꺼져 있다 — 게이트웨이 backend/.env 에 PIPER_API_TOKEN 을 설정해야 켜진다",
    }

    def __init__(self, status: int, path: str, detail: str, hint: str | None = None):
        self.status, self.path, self.detail = status, path, detail
        hint = hint if hint is not None else self.HINTS.get(status)
        super().__init__(f"게이트웨이 {status} {path}: {detail or '(본문 없음)'}" + (f" — {hint}" if hint else ""))


class HeartbeatPump:
    """자기가 시작한 미션이 살아 있는 동안만 박동 — 끝남을 보면 스스로 멈춘다.

    스레드는 daemon 이다: 서버 프로세스가 죽으면 같이 죽는다. 그게 곧 "끊김" 이고 estopd 가
    그걸 보고 세운다. 박동 실패(네트워크·5xx)는 세어 두고 계속 시도한다 — 여기서 포기하면
    일시적 끊김이 곧 정지가 되는데, 그 판정은 estopd 의 것이다.
    """

    def __init__(self, api: Api, run_id: str, *, interval_s: float = HEARTBEAT_S, poll_s: float = POLL_S):
        self.api, self.run_id = api, run_id
        self.interval_s, self.poll_s = interval_s, poll_s
        self.beats = 0
        self.failures = 0
        self.ended_reason: str | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name=f"piper-mcp-heartbeat:{run_id}", daemon=True)

    #: 끝났나를 어디서 보나 — 직접 조종 세션은 다른 곳을 본다
    def _over(self) -> bool:
        return self._mission_over()

    def start(self) -> None:
        self._thread.start()

    def stop(self, reason: str = "stopped") -> None:
        if self.ended_reason is None:
            self.ended_reason = reason
        self._stop.set()

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout)

    def _loop(self) -> None:
        last_poll = time.monotonic()
        while not self._stop.is_set():
            try:
                r = self.api.post(f"{EXT}/heartbeat", timeout_s=1.0)
                if r.ok:
                    self.beats += 1
                else:
                    self.failures += 1
                    logger.warning("heartbeat %s: %s", r.status, r.detail or r.text[:120])
            except Exception as exc:
                self.failures += 1
                logger.warning("heartbeat 실패: %s", exc)
            now = time.monotonic()
            if now - last_poll >= self.poll_s:
                last_poll = now
                if self._over():
                    break
            self._stop.wait(self.interval_s)

    def _mission_over(self) -> bool:
        try:
            r = self.api.get(f"{EXT}/missions/{self.run_id}", timeout_s=3.0)
        except Exception as exc:
            logger.warning("미션 상태 조회 실패 — 계속 박동한다: %s", exc)
            return False
        if r.status == 404:
            self.stop("gone")
            return True
        if r.ok and not (r.json() or {}).get("live", True):
            self.stop("finished")
            return True
        return False


class MotionPump(HeartbeatPump):
    """직접 조종 세션의 박동. 사람이 화면에서 닫거나 예산이 다하면 멈춘다."""

    def _over(self) -> bool:
        try:
            r = self.api.get(f"{EXT}/motion/status", timeout_s=3.0)
        except Exception as exc:
            logger.warning("직접 조종 상태 조회 실패 — 계속 박동한다: %s", exc)
            return False
        if r.ok and not any(s.get("id") == self.run_id for s in (r.json() or {}).get("sessions", [])):
            self.stop("session closed")
            return True
        return False


def extract_zip(data: bytes, dest: Path, path: str = "bundle") -> list[str]:
    """zip → dest. 경로 이탈(`..`·절대 경로) 항목이 하나라도 있으면 묶음 **전체**를 거절한다."""
    import io
    import zipfile

    base = dest.resolve()
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise GatewayError(0, path, f"zip 이 아니다: {exc}", hint="게이트웨이가 묶음 대신 다른 것을 돌려줬다 — 주소·버전을 본다")
    out: list[str] = []
    with zf:
        for info in zf.infolist():
            name = info.filename
            if not name or name.endswith("/"):
                continue
            rel = Path(name)
            if rel.is_absolute() or ".." in rel.parts or not (base / rel).resolve().is_relative_to(base):
                raise GatewayError(0, path, f"묶음에 경로 이탈 항목이 있다: {name!r}",
                                   hint="게이트웨이가 만든 묶음이 아니다 — 버린다")
        for info in zf.infolist():
            name = info.filename
            if not name or name.endswith("/"):
                continue
            target = base / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(info))
            out.append(name)
    return sorted(out)


class PiperMcp:
    """도구의 본체 — SDK 없이 돈다. `build_server()` 가 이 메서드들을 MCP 도구로 감싼다."""

    def __init__(self, api: Api, *, heartbeat_s: float = HEARTBEAT_S, poll_s: float = POLL_S):
        self.api = api
        self.heartbeat_s, self.poll_s = heartbeat_s, poll_s
        self.pump: HeartbeatPump | None = None
        self.motion_pump: MotionPump | None = None
        self.started: list[str] = []      # 이 서버가 시작한 run id — 펌프 자격의 전부

    # ── REST ──

    def _call(self, method: str, path: str, body: dict | None = None, timeout_s: float | None = None) -> dict:
        try:
            r: Response = self.api.request(method, path, json_body=body, timeout_s=timeout_s)
        except Exception as exc:          # URLError 등 — 게이트웨이에 닿지 못했다
            raise GatewayError(0, path, f"연결 실패 ({self.api.base}): {exc}")
        if not r.ok:
            raise GatewayError(r.status, path, r.detail or r.text[:300])
        out = r.json()
        return out if isinstance(out, dict) else {"result": out}

    # ── 상태 ──

    def status(self) -> dict:
        out = self._call("GET", f"{EXT}/status")
        out["mcp"] = self.pump_status()
        return out

    def pump_status(self) -> dict:
        p = self.pump
        return {"heartbeat_for": p.run_id if p and p.alive else None,
                "beats": p.beats if p else 0, "failures": p.failures if p else 0,
                "last_ended": p.ended_reason if p else None,
                "started_here": list(self.started)}

    # ── 미션 ──

    def missions(self) -> dict:
        return self._call("GET", f"{EXT}/missions")

    def mission_get(self, mission_id: str) -> dict:
        return self._call("GET", f"{EXT}/missions/{mission_id}")

    def mission_start(self, type: str, config: dict | None = None, cameras: dict | None = None,
                      arms: dict | None = None, dry_run: bool = True) -> dict:
        body = {**(config or {}), "type": type, "dry_run": bool(dry_run),
                "cameras": cameras or {}, "arms": arms or {}}
        out = self._call("POST", f"{EXT}/missions", body)
        run_id = out.get("id")
        if run_id:
            self._pump_for(str(run_id))
            out["heartbeat"] = (f"이 서버가 run {run_id} 의 heartbeat 를 맡았다 — 이 프로세스가 죽으면 "
                                f"estopd 가 {ESTOP_TIMEOUT_S}초 안에 세운다")
        out["dry_run"] = bool(dry_run)
        return out

    def mission_cancel(self, mission_id: str) -> dict:
        out = self._call("POST", f"{EXT}/missions/{mission_id}/cancel")
        if self.pump and self.pump.run_id == mission_id:
            self.pump.stop("cancelled")
        return out

    def _pump_for(self, run_id: str) -> None:
        if self.pump and self.pump.alive:
            self.pump.stop("replaced")
        self.started.append(run_id)
        self.pump = HeartbeatPump(self.api, run_id, interval_s=self.heartbeat_s, poll_s=self.poll_s)
        self.pump.start()

    # ── 직접 조종 (--motion) ──

    def _motion(self, method: str, path: str, body: dict | None = None, timeout_s: float = 30.0) -> dict:
        try:
            return self._call(method, f"{EXT}/motion/{path}", body, timeout_s)
        except GatewayError as e:
            if e.status == 403:
                raise GatewayError(403, e.path, e.detail, hint="게이트웨이 설정은 사람이 바꾼다 — 사람에게 말한다") from None
            if e.status == 409:
                raise GatewayError(409, e.path, e.detail, hint="") from None
            raise

    def motion_start(self, follower: str = "sim_follower1", real_rules: bool = False) -> dict:
        # 옛 게이트웨이는 모르는 칸을 거절한다 — 켤 때만 보낸다
        out = self._motion("POST", "start", {"follower": follower, **({"real_rules": True} if real_rules else {})})
        if self.motion_pump:
            self.motion_pump.stop("replaced")
        self.motion_pump = MotionPump(self.api, str(out.get("id")), interval_s=self.heartbeat_s, poll_s=self.poll_s)
        self.motion_pump.start()
        # 화면을 위한 필드(호출 꼬리 등)는 모델에게 군더더기다
        return {k: out[k] for k in ("id", "follower", "state", "limits", "pose", "gripper", "boxes_mm", "down_min_z_mm", "budget", "cameras")
                if k in out}

    def move(self, body: dict) -> dict:
        return self._motion("POST", "move", body, MOVE_TIMEOUT_S)

    def look(self, cameras: list[str] | None = None) -> dict:
        q = f"?{urlencode({'cameras': ','.join(cameras)})}" if cameras else ""
        return self._motion("GET", f"look{q}", timeout_s=MOVE_TIMEOUT_S)

    def locate(self, **q) -> dict:
        return self._motion("GET", f"locate?{urlencode({k: v for k, v in q.items() if v is not None})}")

    def motion_stop(self) -> dict:
        out = self._motion("POST", "stop")
        if self.motion_pump:
            self.motion_pump.stop("stopped")
        return out

    # ── 플러그인 (미션이 아닌 것 — 검출기 등) ──

    def plugins(self) -> dict:
        return self._call("GET", f"{EXT}/plugins")

    def plugin_start(self, name: str, config: dict | None = None, cameras: dict | None = None,
                     inputs: dict | None = None, arms: dict | None = None) -> dict:
        return self._call("POST", f"{EXT}/plugins/{name}/start",
                          {"config": config or {}, "cameras": cameras or {}, "inputs": inputs or {}, "arms": arms or {}})

    def plugin_stop(self, name: str) -> dict:
        return self._call("POST", f"{EXT}/plugins/{name}/stop")

    # ── 검출 ──

    def detections(self) -> dict:
        return self._call("GET", f"{EXT}/detections")

    def vision_start(self, cams: dict, model: str | None = None, conf: float | None = None) -> dict:
        body: dict[str, Any] = {"cams": cams}
        if model:
            body["model"] = model
        if conf is not None:
            body["conf"] = conf
        return self._call("POST", f"{EXT}/vision/start", body)

    def vision_stop(self) -> dict:
        return self._call("POST", f"{EXT}/vision/stop")

    # ── 읽기 전용 (ext v1 §4-4) — 리소스와 piper_context 의 재료 ──

    def _text(self, path: str) -> str:
        try:
            r: Response = self.api.request("GET", path)
        except Exception as exc:
            raise GatewayError(0, path, f"연결 실패 ({self.api.base}): {exc}")
        if not r.ok:
            raise GatewayError(r.status, path, r.detail or r.text[:300])
        return r.text

    def context(self, since: str | None = None, unit: str = "all", lines: int = 200) -> str:
        q: dict[str, str] = {"unit": unit or "all", "lines": str(int(lines or 200)), "format": "markdown"}
        if since:
            q["since"] = since
        return self._text(f"{EXT}/diag/context?{urlencode(q)}")

    def datasets(self) -> dict:
        return self._call("GET", f"{EXT}/datasets")

    def episode(self, dataset_id: str, episode: int) -> dict:
        return self._call("GET", f"{EXT}/datasets/{quote(dataset_id, safe='/')}/episodes/{int(episode)}")

    def eval_stats(self, last_n: int = 0) -> dict:
        return self._call("GET", f"{EXT}/eval/stats?last_n={int(last_n or 0)}")

    def training(self) -> dict:
        return self._call("GET", f"{EXT}/training")

    def _bytes(self, path: str) -> bytes:
        try:
            r: Response = self.api.request("GET", path, timeout_s=120.0)   # mp4 직접 디코딩은 수 초 걸린다
        except Exception as exc:
            raise GatewayError(0, path, f"연결 실패 ({self.api.base}): {exc}")
        if not r.ok:
            raise GatewayError(r.status, path, r.detail or r.text[:300])
        return r.body

    def episode_bundle(self, dataset_id: str, episode: int, cams=None, at: str = "phases",
                       out_dir: str | None = None) -> dict:
        """묶음 zip 을 받아 **로컬 폴더**에 푼다 — 이 서버는 에이전트가 도는 기계에서 돌기 때문에
        여기 푼 키프레임을 에이전트가 자기 파일 도구로 바로 읽는다 (agent-cli.md §4-5)."""
        import tempfile

        q: dict[str, str] = {"at": at or "phases"}
        if cams:
            q["cams"] = ",".join(cams) if isinstance(cams, (list, tuple)) else str(cams)
        path = f"{EXT}/datasets/{quote(dataset_id, safe='/')}/episodes/{int(episode)}/bundle?{urlencode(q)}"
        data = self._bytes(path)
        dest = Path(out_dir).expanduser() if out_dir else Path(tempfile.mkdtemp(prefix="piper-episode-"))
        dest.mkdir(parents=True, exist_ok=True)
        files = extract_zip(data, dest, path)
        readme_p, tl_p = dest / "README.md", dest / "timeline.json"
        readme = readme_p.read_text(encoding="utf-8") if readme_p.exists() else ""
        timeline: dict = {}
        if tl_p.exists():
            try:
                timeline = json.loads(tl_p.read_text(encoding="utf-8"))
            except ValueError:
                timeline = {}
        keyframes: dict[str, list[str]] = {}
        for f in files:
            parts = Path(f).parts
            if len(parts) == 3 and parts[0] == "keyframes":
                keyframes.setdefault(parts[1], []).append(str(dest / f))
        kf = timeline.get("keyframes") or {}
        return {"dir": str(dest), "files": files, "keyframes": {k: sorted(v) for k, v in keyframes.items()},
                "length": timeline.get("length"), "fps": timeline.get("fps"), "tasks": timeline.get("tasks"),
                "phases": timeline.get("phases"), "selected_frames": kf.get("frames"), "fallback": kf.get("fallback"),
                "missing": kf.get("missing"), "readme": readme}

    # ── 안전 ──

    def estop(self) -> dict:
        return self._call("POST", f"{EXT}/estop")

    def close(self) -> None:
        """정상 종료. 연 세션은 **닫고 나간다** — 박동만 끊으면 E-stop 이 걸려 다른 팔의 토크까지 끊긴다."""
        if self.motion_pump and self.motion_pump.alive:
            try:
                self.api.post(f"{EXT}/motion/stop", timeout_s=3.0)
            except Exception as exc:
                logger.warning("직접 조종 세션을 못 닫았다 — 박동이 끊겨 선다: %s", exc)
            self.motion_pump.stop("closed")
        if self.pump:
            self.pump.stop("closed")


# ── MCP 서버 (SDK 가 있을 때만) ────────────────────────────────────────────────


def _sdk():
    """SDK v2(MCPServer) 또는 v1(FastMCP) — 둘 다 `tool()` 데코레이터와 `run("stdio")` 모양이 같다."""
    try:
        from mcp.server.mcpserver import MCPServer as Server
        from mcp.server.mcpserver.exceptions import ResourceError, ToolError
    except ImportError:
        try:
            from mcp.server.fastmcp import FastMCP as Server
            from mcp.server.fastmcp.exceptions import ResourceError, ToolError
        except ImportError as exc:
            raise SystemExit("mcp SDK 가 없다 — pip install 'piper_plugin[mcp]' (또는 pip install mcp)") from exc
    from mcp.types import ToolAnnotations

    return Server, ToolError, ResourceError, ToolAnnotations


def _ann(Ann, **camel):
    """ToolAnnotations — v1 은 camelCase 필드, v2 는 snake_case + alias. 둘 다 안 되면 없이 간다."""
    try:
        return Ann.model_validate(camel)
    except Exception:
        try:
            import re

            return Ann(**{re.sub(r"([A-Z])", lambda m: "_" + m.group(1).lower(), k): v for k, v in camel.items()})
        except Exception:
            return None


def _image_class():
    try:
        from mcp.server.mcpserver import Image
    except ImportError:
        from mcp.server.fastmcp import Image
    return Image


def _with_images(out: dict) -> list:
    """결과 → [글(JSON), 그림 …]. 그림마다 어느 카메라인지 글로 먼저 적는다."""
    import base64

    Image = _image_class()
    shots = out.pop("images", None) or []
    parts: list = [json.dumps(out, ensure_ascii=False)]
    for s in shots:
        parts.append(f"카메라 {s['camera']} ({s['width']}×{s['height']}, {s['age_s']}초 전)")
        parts.append(Image(data=base64.b64decode(s["jpeg_b64"]), format="jpeg"))
    return parts


MOVE_DESCRIPTION = """집게를 목표 자리로 옮기고, 팔이 선 뒤의 상태와 화면을 돌려준다.

좌표: 팔 기준, mm. x 앞(팔에서 멀어지는 쪽) · y 왼쪽 · z 위, z=0 은 팔이 놓인 테이블 면. 기준점은 **손가락 끝 사이**다 —
테이블 위 물건을 쥐려면 z 를 물건 윗면보다 10~20mm 아래로 내린다. 안 준 축은 지금 값을 유지한다.
방향: 위에서 내려다보고 잡을 때는 orient="down". 각도(roll·pitch·yaw, 도)를 직접 계산하지 않아도 된다. 아래를 보는 자세는
z 가 높으면 못 닿고, **down_min_z_mm(시작할 때와 piper_look 이 준다) 밑으로는 못 내려간다**. 손가락은
앞뒤(x)로 벌어진다 — 이때 yaw 가 93 이다. 돌아간 물건은 yaw 를 같이 준다(orient="down" 과 함께 줄 수 있는 각도는 이것뿐):
위에서 보아 반시계로 30° 돌아 있으면 yaw=123, 시계로 30° 면 yaw=63. 물건의 각도를 그대로 적는 것이 아니다. 팔이 접혀 있으면 먼저 아래를 보게 하고 멀리 간다.
boxes_mm(시작할 때와 piper_look 이 준다)은 방향을 맞게 고르면 어디든 닿는 상자다 — down 은 orient="down", slanted 는 아래에서 45° 안,
any 는 아무 방향. down 의 왼쪽(y+)은 yaw 123, 오른쪽은 93 이 닿는다. 그 밖도 닿는 자리가 많지만 거절당할 수 있다. 막는 상자는 box_mm 이다.
orient="demo1"~"demo3" 은 바로 그 자리에서 사람이 쓴 방향이다(많이 쓴 것부터, 자리마다 다르다). 높은 곳이나 옆은 이쪽이 잘 닿는다.
unreachable 이면 그 자리에 닿는 것들이 orients 로 온다 — tilt_deg 는 똑바로 아래에서 기운 각도다. 지어내지 말고 거기서 고른다.
gripper: 0 닫힘 ~ 100 열림(약 68mm). 그 자리에 **도착한 뒤에** 움직인다. 닫은 뒤 gripper.holding 이 true 면 무언가를 쥔 것이다.
한 걸음은 100mm·30° 까지다(orient="down" 은 각도 제한 없음, 이미 아래를 보는 채 yaw 를 줄 때는 30°). 더 먼 곳은 path 로 나눈다.
far=true: 한 걸음보다 먼 빈 곳을 한 번에 건너간다. 집게가 곧게 가지 않고 물건을 피하지도 않는다 — 물건 위로 먼저 올라간 뒤에
쓰고, 내려가 쥐는 데는 쓰지 않는다.
path: 자세를 넷까지 차례로 간다. 하나라도 범위 밖이면 **아무것도 움직이지 않고** 몇 번째(at)가 왜 걸렸는지 온다.
also 가 같이 오면 그 부름에서 더 걸린 것들이다 — reason 과 함께 **한 번에 다 고쳐** 다시 부른다.
범위 밖 목표는 잘라서 가지 않고 거절한다(ok=false). code: out_of_box · too_far · unreachable · floor · busy · budget · bad_request,
가다가 선 것은 tracking, 무언가에 닿아 선 것은 contact, 사람의 허락을 기다리는 중이면 waiting, 사람이 화면에서 멈춘 것은 halted — 이어 가기 전에 사람에게 묻는다.

예: {"x": 300, "y": 40, "z": 150, "orient": "down", "gripper": 100}
예: {"path": [{"x": 300, "y": 40, "z": 80}, {"z": 28, "gripper": 0}, {"z": 110}]}
상대로도 줄 수 있다: dx·dy·dz·droll·dpitch·dyaw. 절대 좌표가 덜 틀린다."""


LOCATE_DESCRIPTION = """화면의 한 점이 팔 기준으로 어디인지 잰다(mm, piper_move 와 같은 좌표계). 팔은 안 움직이고 동작 예산도 안 쓴다.

cam·u·v: 카메라 이름과 그 화면의 화소. 왼쪽 위가 (0,0), u 는 오른쪽, v 는 아래. **그 카메라에서 마지막으로 받은 화면**의 화소여야
한다 — 그 화면이 찍힐 때의 자세로 재므로 뒤에 팔이 움직였어도 된다. 물건이 움직였으면 다시 본다.
z 를 안 주면 그 점에 보이는 겉면의 높이를 깊이로 읽는다(source 가 depth). 못 읽는 자리나 카메라면 no_depth 로 거절한다.
높이를 알면 z(mm)를 준다 — 그 높이의 평면과 만나는 곳이다(plane). 테이블에 닿은 자리는 z=0. 높이가 틀리면 답도 그만큼 어긋난다.
같은 점을 다른 카메라에서도 찍어 cam2·u2·v2 를 주면 높이까지 잰다. gap_mm 은 두 시선이 어긋난 거리다 — 크면 같은 점이 아니다."""


def _motion_tools(server, core: PiperMcp, run, READ, ACT, STOP) -> None:
    def tool(**kw):
        try:
            return server.tool(structured_output=False, **kw)     # 그림이 섞인 목록은 구조화 출력이 아니다
        except TypeError:
            return server.tool(**kw)

    @tool(name="piper_motion_start", annotations=ACT,
          description="팔 직접 조종을 시작한다. 팔은 그 자리에 있고, 지금 자세·한 걸음의 한도(limits)·예산·카메라 이름이 온다. "
                      "성공하면 이 서버가 heartbeat 를 맡는다(이 프로세스가 죽으면 팔이 선다). state 가 waiting 이면 사람이 화면에서 "
                      "허락해야 움직인다 — 실물 팔은 늘 그렇고, 시뮬 팔(sim_*)은 real_rules 를 켰을 때 그렇다(실물 규칙으로 연습).")
    def piper_motion_start(follower: str = "sim_follower1", real_rules: bool = False) -> dict:
        return run(core.motion_start, follower, real_rules)

    @tool(name="piper_look", annotations=READ,
          description="지금 화면과 팔 상태 — 카메라마다 그림 한 장, 집게 중심 자세(mm·도, 팔 기준), 벌림, 작업 공간 상자(box_mm)와 방향별로 닿는 상자(boxes_mm), "
                      "아래를 볼 때의 최저 높이(down_min_z_mm), 남은 예산. "
                      "팔이 가는 중이면 선 뒤의 것이다. cameras 로 고를 수 있다(기본 전부).")
    def piper_look(cameras: list[str] | None = None) -> list:
        return _with_images(run(core.look, cameras))

    @tool(name="piper_locate", annotations=READ, description=LOCATE_DESCRIPTION)
    def piper_locate(cam: str, u: float, v: float, z: float | None = None,
                     cam2: str | None = None, u2: float | None = None, v2: float | None = None) -> dict:
        return run(core.locate, cam=cam, u=u, v=v, z=z, cam2=cam2, u2=u2, v2=v2)

    @tool(name="piper_move", annotations=ACT, description=MOVE_DESCRIPTION)
    def piper_move(x: float | None = None, y: float | None = None, z: float | None = None,
                   roll: float | None = None, pitch: float | None = None, yaw: float | None = None,
                   orient: str | None = None, gripper: float | None = None,
                   dx: float | None = None, dy: float | None = None, dz: float | None = None,
                   droll: float | None = None, dpitch: float | None = None, dyaw: float | None = None,
                   far: bool | None = None, path: list[dict[str, Any]] | None = None, look: bool = True) -> list:
        body = {k: v for k, v in dict(x=x, y=y, z=z, roll=roll, pitch=pitch, yaw=yaw, orient=orient, gripper=gripper,
                                      dx=dx, dy=dy, dz=dz, droll=droll, dpitch=dpitch, dyaw=dyaw, far=far, path=path).items()
                if v is not None}
        return _with_images(run(core.move, {**body, "look": look}))

    @tool(name="piper_motion_stop", annotations=STOP,
          description="조종을 끝낸다. 팔은 그 자리에 서고 세션 요약(동작 수·시간·거절 사유별 횟수·허공 쥐기)이 온다.")
    def piper_motion_stop() -> dict:
        return run(core.motion_stop)


def build_server(core: PiperMcp, *, motion: bool = False):
    Server, ToolError, ResourceError, Ann = _sdk()
    server = Server("piper", instructions=INSTRUCTIONS + (MOTION_INSTRUCTIONS if motion else ""))
    READ = _ann(Ann, readOnlyHint=True, openWorldHint=False)
    ACT = _ann(Ann, readOnlyHint=False, destructiveHint=False, openWorldHint=False)
    STOP = _ann(Ann, readOnlyHint=False, destructiveHint=True, openWorldHint=False)

    def run(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except GatewayError as e:
            raise ToolError(str(e)) from e

    @server.tool(name="piper_status", annotations=READ,
                 description="종합 상태 한 장 — 도는 활동·E-stop·플러그인·라이브 미션·detectord, 그리고 이 서버의 heartbeat 상태(mcp). 먼저 부른다.")
    def piper_status() -> dict:
        return run(core.status)

    @server.tool(name="piper_context", annotations=READ,
                 description="진단 꾸러미 한 장(markdown) — 버전·유닛(낡은 코드)·활동·E-stop·장치·경고 이상 저널·미션 저널·읽을 문서. "
                             "\"왜 죽었나 / 왜 안 되나\" 는 이것부터 읽는다. since 는 journald 문법(기본 30 minutes ago), "
                             "unit 은 all 또는 유닛 id, lines 는 유닛당 저널 상한.")
    def piper_context(since: str | None = None, unit: str = "all", lines: int = 200) -> str:
        return run(core.context, since, unit, lines)

    @server.tool(name="piper_episode_bundle", annotations=ACT,
                 description="에피소드 묶음을 받아 로컬 폴더에 푼다 — keyframes/<cam>/frame-N.jpg(at=phases: 페이즈 경계 앞·뒤 + 첫·끝, "
                             "at=every:N: 균등), timeline.json(페이즈 구간·신호), state_action.csv, README.md. 돌아온 dir 의 키프레임을 "
                             "이미지로 읽고 README 의 '어떻게 보나' 를 따른다. \"이 에피소드 왜 빗나갔나\" 의 재료. 페이즈 분석이 없으면 "
                             "균등 샘플로 떨어진다(fallback=true). cams 는 카메라 이름 목록(기본 전부).")
    def piper_episode_bundle(dataset_id: str, episode: int, cams: list[str] | None = None, at: str = "phases",
                             out_dir: str | None = None) -> dict:
        return run(core.episode_bundle, dataset_id, episode, cams, at, out_dir)

    @server.tool(name="piper_missions", annotations=READ,
                 description="미션 이력 — 저널 목록, 최신 먼저. 끝난 미션도 id 로 piper_mission_get 할 수 있다.")
    def piper_missions() -> dict:
        return run(core.missions)

    @server.tool(name="piper_mission_get", annotations=READ,
                 description="미션 하나 — 진행 중이면 라이브 상태(live=true, 플러그인 상태 KV), 끝났으면 저널의 회차 기록(events).")
    def piper_mission_get(mission_id: str) -> dict:
        return run(core.mission_get, mission_id)

    @server.tool(name="piper_mission_start", annotations=ACT,
                 description="미션 시작. type 은 설치된 미션 플러그인 이름(예: recycling), config 는 그 설정(max_episodes·episode_timeout_s 등), "
                             "cameras/arms 는 슬롯→스트림/인터페이스. dry_run 기본 true — 실물은 사람이 허락한 뒤에만 false. "
                             "성공하면 이 서버가 heartbeat 를 맡는다(이 프로세스가 죽으면 로봇이 선다). 미션은 동시에 하나(409).")
    def piper_mission_start(type: str, config: dict[str, Any] | None = None, cameras: dict[str, str] | None = None,
                            arms: dict[str, str] | None = None, dry_run: bool = True) -> dict:
        return run(core.mission_start, type, config, cameras, arms, dry_run)

    @server.tool(name="piper_mission_cancel", annotations=STOP,
                 description="진행 중 미션을 중단한다. 이 서버가 맡은 heartbeat 도 함께 끝난다.")
    def piper_mission_cancel(mission_id: str) -> dict:
        return run(core.mission_cancel, mission_id)

    @server.tool(name="piper_plugins", annotations=READ,
                 description="설치된 플러그인과 상태. mission=true 인 것이 piper_mission_start 의 type 후보다.")
    def piper_plugins() -> dict:
        return run(core.plugins)

    @server.tool(name="piper_plugin_start", annotations=ACT,
                 description="미션이 아닌 플러그인(검출기 등)을 켠다. 비운 값은 화면에서 저장한 설정으로 돈다. 팔을 움직이는 길은 아니다.")
    def piper_plugin_start(name: str, config: dict[str, Any] | None = None, cameras: dict[str, str] | None = None,
                           inputs: dict[str, str] | None = None, arms: dict[str, str] | None = None) -> dict:
        return run(core.plugin_start, name, config, cameras, inputs, arms)

    @server.tool(name="piper_plugin_stop", annotations=STOP, description="플러그인을 끈다.")
    def piper_plugin_stop(name: str) -> dict:
        return run(core.plugin_stop, name)

    @server.tool(name="piper_detections", annotations=READ,
                 description="살아 있는 검출 결과 — detectord 페이로드 그대로(라벨·좌표·text).")
    def piper_detections() -> dict:
        return run(core.detections)

    @server.tool(name="piper_vision_start", annotations=ACT,
                 description="검출기(detectord)를 켠다. cams 는 별칭→스트림 이름(piper_status 의 vision 이나 사람에게 묻는다). GPU 를 쓴다.")
    def piper_vision_start(cams: dict[str, str], model: str | None = None, conf: float | None = None) -> dict:
        return run(core.vision_start, cams, model, conf)

    @server.tool(name="piper_vision_stop", annotations=STOP, description="검출기를 끈다.")
    def piper_vision_stop() -> dict:
        return run(core.vision_stop)

    @server.tool(name="piper_estop", annotations=STOP,
                 description="지금 멈춘다 — 긍급 정지. 돌고 있는 추론·녹화·플러그인을 즉시 세운다. 위험하면 묻지 말고 누른다.")
    def piper_estop() -> dict:
        return run(core.estop)

    if motion:
        _motion_tools(server, core, run, READ, ACT, STOP)

    # ── 리소스 — 읽기 전용 GET 을 "읽기" 로 붙인다 (agent-cli.md §4-4) ──

    def read(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except GatewayError as e:
            raise ResourceError(str(e)) from e

    def resource(uri: str, fn, *, name: str, description: str, mime: str = "application/json") -> None:
        """`{+var}` 템플릿을 모르는 SDK 면 `{var}` 로 물러난다 — `/` 가 든 id 는 %2F 로 넣어야 한다."""
        try:
            server.resource(uri, name=name, description=description, mime_type=mime)(fn)
        except (ValueError, TypeError):
            server.resource(uri.replace("{+", "{"), name=name, description=description, mime_type=mime)(fn)

    def res_context() -> str:
        return read(core.context)

    def res_status() -> dict:
        return read(core.status)

    def res_missions() -> dict:
        return read(core.missions)

    def res_plugins() -> dict:
        return read(core.plugins)

    def res_datasets() -> dict:
        return read(core.datasets)

    def res_eval() -> dict:
        return read(core.eval_stats)

    def res_training() -> dict:
        return read(core.training)

    def res_episode(dataset_id: str, episode: str) -> dict:
        return read(core.episode, dataset_id, int(episode))

    resource("piper://context", res_context, name="context", mime="text/markdown",
             description="진단 꾸러미 — 버전·유닛·활동·E-stop·장치·경고 이상 저널(최근 30분)·미션 저널·읽을 문서")
    resource("piper://status", res_status, name="status", description="종합 상태 한 장 + 이 서버의 heartbeat 상태")
    resource("piper://missions", res_missions, name="missions", description="미션 이력 — 저널 목록, 최신 먼저")
    resource("piper://plugins", res_plugins, name="plugins", description="설치된 플러그인과 상태 (mission=true 가 미션 타입)")
    resource("piper://datasets", res_datasets, name="datasets",
             description="로컬 데이터셋 목록 — 에피소드·프레임·fps·카메라·구운 사본·노트")
    resource("piper://eval/stats", res_eval, name="eval_stats", description="평가 통계 — 성공률·프리셋/체크포인트/장면별")
    resource("piper://training", res_training, name="training", description="학습 상태·진행률·러너 + job 목록")
    resource(EPISODE_TEMPLATE, res_episode, name="episode",
             description="에피소드 요약 — 길이·task·페이즈 구간·노트. 예: piper://datasets/user/apple/episodes/3")

    return server


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="piper-mcp",
        description="PIPER 외부 제어 API 위의 MCP 서버 (stdio). 에이전트가 도는 기계에서 띄우고 로봇과는 REST 로 말한다.")
    p.add_argument("--api", default=os.environ.get("PIPER_API_BASE") or "http://127.0.0.1:8000",
                   help="게이트웨이 주소 (기본 PIPER_API_BASE 또는 http://127.0.0.1:8000)")
    p.add_argument("--token", default=os.environ.get("PIPER_API_TOKEN", ""),
                   help="외부 API 토큰 (기본 환경변수 PIPER_API_TOKEN) — 게이트웨이 backend/.env 의 값")
    p.add_argument("--heartbeat-s", type=float, default=HEARTBEAT_S, help="박동 주기(초). external-api 권장 0.5~1")
    p.add_argument("--poll-s", type=float, default=POLL_S, help="미션이 끝났나 보는 주기(초)")
    p.add_argument("--motion", action="store_true",
                   help="팔을 직접 움직이는 도구를 더한다. 게이트웨이의 PIPER_EXT_MOTION 도 켜져 있어야 한다")
    p.add_argument("--log-level", default="INFO")
    a = p.parse_args(argv)
    # ⚠ stdout 은 프로토콜 채널 — 로그는 stderr 로만
    logging.basicConfig(level=getattr(logging, a.log_level.upper(), logging.INFO), stream=sys.stderr,
                        format="%(asctime)s [%(levelname)s] piper-mcp: %(message)s")
    if not a.token:
        logger.warning("PIPER_API_TOKEN 이 비어 있다 — 외부 API 는 401/503 으로 거절한다")
    core = PiperMcp(Api(a.api, a.token), heartbeat_s=a.heartbeat_s, poll_s=a.poll_s)
    server = build_server(core, motion=a.motion)

    def _bye(_sig, _frame):
        # 클라이언트가 SIGTERM 으로 끝내면 finally 가 안 돈다. stdin 을 읽는 스레드가 남아 있어 그냥 나간다
        core.close()
        os._exit(0)

    signal.signal(signal.SIGTERM, _bye)
    logger.info("stdio 서버 시작 — 게이트웨이 %s, heartbeat %.2fs", a.api, a.heartbeat_s)
    try:
        server.run("stdio")
    finally:
        core.close()
        logger.info("종료 — heartbeat 끊김")
    return 0


if __name__ == "__main__":
    sys.exit(main())
