"""게이트웨이가 플러그인 프로세스에 넘기는 것 — 전부 환경변수다 (feature/plugins.md §6).

| 변수 | 뜻 |
|---|---|
| `PIPER_PLUGIN_NAME` | 인스턴스 id — 기본 인스턴스는 폴더 이름(`detector`), 추가 인스턴스는 `detector:cam2`. 버스 키·유닛 이름이 이것이다 |
| `PIPER_PLUGIN_BASE_NAME` · `PIPER_PLUGIN_INSTANCE` | 폴더 이름과 인스턴스 라벨(기본 인스턴스는 빈 문자열) |
| `PIPER_PLUGIN_DIR` | 플러그인 폴더 |
| `PIPER_PLUGIN_RUNTIME_DIR` | 설정·저널·venv 가 사는 곳 (`<plugins_dir>/.runtime/<name>`) |
| `PIPER_PLUGIN_CONFIG` | 설정 JSON — 매니페스트 기본값이 채워져 온다 |
| `PIPER_PLUGIN_CAMERAS` | `{슬롯 키: 스트림 이름}` JSON |
| `PIPER_PLUGIN_ARMS` | `{슬롯 키: CAN 인터페이스}` JSON — 매니페스트 `arms` 에 고른 팔 (읽기 전용) |
| `PIPER_PLUGIN_INPUTS` | `{입력 키: 소스}` JSON — 매니페스트 `inputs` 에 고른 검출 이름·토픽 |
| `PIPER_PLUGIN_HEARTBEAT` | `1` 이면 SDK 가 데드맨 박동을 돈다 (`resources.heartbeat`) |
| `PIPER_API_BASE` | 게이트웨이 주소 (`http://127.0.0.1:8000`) |
| `PIPER_API_TOKEN` | 이번 실행의 범위 토큰 — 끝나면 죽는다 |
| `PIPER_REDIS_URL` | 버스 (`injected_env` 가 모든 자식에게 준다) |
| `PIPER_PLUGIN_RUN_ID` | (미션) 저널 id — 외부 API 의 미션 id 와 같다 |
| `PIPER_PLUGIN_UI_SOCKET` | (`ui: server`) 자기 화면 HTTP 서버를 띄울 유닉스 소켓 |
| `PIPER_PLUGIN_LEROBOT_DIR` | (`datasets.files` 를 선언했을 때만) 게이트웨이가 로컬 데이터셋을 찾는 폴더. 직접 읽고 쓰는 책임은 플러그인에 있다 |

터미널에서 `python -m piper_plugin run <폴더>` 로 돌릴 때는 같은 변수를 그 명령이 채운다.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Env:
    name: str
    #: 인스턴스일 때 폴더 이름(`detector`). `name` 은 인스턴스 id(`detector:cam2`) — 버스 키·유닛이 그 이름을 쓴다
    base_name: str = ""
    instance: str = ""
    dir: Path = Path(".")
    runtime_dir: Path = Path(".runtime")
    config: dict = field(default_factory=dict)
    cameras: dict[str, str] = field(default_factory=dict)
    #: `{슬롯 키: CAN 인터페이스}` — 매니페스트 `arms` 에 고른 팔. 상태를 읽기만 한다 (§7-5)
    arms: dict[str, str] = field(default_factory=dict)
    #: `{입력 키: 소스 이름}` — 매니페스트 `inputs` 의 슬롯에 고른 검출 이름·토픽 (§7-3)
    inputs: dict[str, str] = field(default_factory=dict)
    api_base: str = ""
    token: str = ""
    heartbeat: bool = False
    redis_url: str | None = None
    #: 이번 실행의 저널 id — 게이트웨이가 정해 준다(미션 조회가 이 id 로 온다). 없으면 플러그인이 만든다
    run_id: str = ""
    #: `ui: server` — 자기 화면 HTTP 서버를 띄울 유닉스 소켓. 없으면 터미널 실행(개발 포트)
    ui_socket: str = ""
    #: 데이터셋 폴더 — 매니페스트 `permissions` 에 `datasets.files` 를 선언했을 때만 온다(아니면 None).
    #: **플랫폼이 보장하는 것은 이 경로가 맞다는 것 하나다.** 잠금(녹화·편집과 겹치지 않기)·형식 호환·
    #: 원본 보호·반쯤 쓴 폴더 정리는 플러그인 책임이다. 할 수 있으면 REST(`datasets.read`·`datasets.write`)를 쓴다
    lerobot_dir: Path | None = None

    @classmethod
    def from_environ(cls, environ: dict | None = None) -> "Env":
        e = os.environ if environ is None else environ
        name = e.get("PIPER_PLUGIN_NAME") or Path.cwd().name
        d = Path(e.get("PIPER_PLUGIN_DIR") or Path.cwd())
        rt = Path(e.get("PIPER_PLUGIN_RUNTIME_DIR") or (d / ".runtime"))
        return cls(
            name=name, base_name=e.get("PIPER_PLUGIN_BASE_NAME") or name.split(":", 1)[0],
            instance=e.get("PIPER_PLUGIN_INSTANCE") or (name.split(":", 1)[1] if ":" in name else ""),
            dir=d, runtime_dir=rt,
            config=_json(e.get("PIPER_PLUGIN_CONFIG")),
            cameras=_json(e.get("PIPER_PLUGIN_CAMERAS")),
            arms=_json(e.get("PIPER_PLUGIN_ARMS")),
            inputs=_json(e.get("PIPER_PLUGIN_INPUTS")),
            api_base=(e.get("PIPER_API_BASE") or "").rstrip("/"),
            token=e.get("PIPER_API_TOKEN") or "",
            heartbeat=e.get("PIPER_PLUGIN_HEARTBEAT") == "1",
            redis_url=e.get("PIPER_REDIS_URL"),
            run_id=e.get("PIPER_PLUGIN_RUN_ID") or "",
            ui_socket=e.get("PIPER_PLUGIN_UI_SOCKET") or "",
            lerobot_dir=Path(e["PIPER_PLUGIN_LEROBOT_DIR"]) if e.get("PIPER_PLUGIN_LEROBOT_DIR") else None,
        )

    def to_environ(self) -> dict[str, str]:
        """`from_environ` 의 역 — `python -m piper_plugin run` 이 쓴다."""
        out = {
            "PIPER_PLUGIN_NAME": self.name,
            "PIPER_PLUGIN_BASE_NAME": self.base_name or self.name.split(":", 1)[0],
            "PIPER_PLUGIN_INSTANCE": self.instance,
            "PIPER_PLUGIN_DIR": str(self.dir),
            "PIPER_PLUGIN_RUNTIME_DIR": str(self.runtime_dir),
            "PIPER_PLUGIN_CONFIG": json.dumps(self.config, ensure_ascii=False),
            "PIPER_PLUGIN_CAMERAS": json.dumps(self.cameras),
            "PIPER_PLUGIN_ARMS": json.dumps(self.arms),
            "PIPER_PLUGIN_INPUTS": json.dumps(self.inputs),
            "PIPER_PLUGIN_HEARTBEAT": "1" if self.heartbeat else "0",
            "PIPER_API_BASE": self.api_base,
            "PIPER_API_TOKEN": self.token,
        }
        if self.redis_url:
            out["PIPER_REDIS_URL"] = self.redis_url
        if self.run_id:
            out["PIPER_PLUGIN_RUN_ID"] = self.run_id
        if self.ui_socket:
            out["PIPER_PLUGIN_UI_SOCKET"] = self.ui_socket
        if self.lerobot_dir:
            out["PIPER_PLUGIN_LEROBOT_DIR"] = str(self.lerobot_dir)
        return out


def _json(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        v = json.loads(raw)
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}
