"""`plugin.yaml` 의 모양 (feature/plugins.md §4). 게이트웨이와 `piper-plugin check` 가 **같은 모델**을 쓴다.

권한 범위(`permissions`)의 이름이 실재하는지는 게이트웨이만 안다(`core/plugin_scopes.py`) —
여기서는 구조만 본다. `check` 는 게이트웨이가 닿으면 범위도 물어본다.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import Version
from pydantic import BaseModel, Field, field_validator, model_validator

MANIFEST = "plugin.yaml"
# 이름이 유닛 이름·URL·버스 키·디렉토리 이름이 된다 — 스트림 이름과 같은 규칙
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
#: 설치할 때 따라오지 않는 것 — 게이트웨이의 복사와 `tree_hash` 가 **같은 목록**을 쓴다
#: (런타임·venv 는 게이트웨이가 폴더 밖 `.runtime/` 에 둔다)
INSTALL_IGNORE = (".git", "__pycache__", ".venv", ".runtime")
#: `requires` 가 아는 키 (feature/plugin-external-repo.md §3-2). 모르는 키는 경고만 한다
REQUIRES_KEYS = ("piper",)
#: SDK 세 패키지의 배포 이름 — 개명(`wego-` 접두, plugin-external-repo §3-8) 전·후 둘 다.
#: 플러그인의 `requirements.txt` 에 있으면 게이트웨이의 SDK 를 가린다 (§3-3)
SDK_DISTS = frozenset({"piper-bus", "piper-shm", "piper-plugin",
                       "wego-piper-bus", "wego-piper-shm", "wego-piper-plugin"})


class ConfigField(BaseModel):
    key: str
    kind: Literal["number", "bool", "text", "select", "model", "dataset", "camera"] = "text"
    default: float | int | bool | str | None = None
    min: float | None = None
    max: float | None = None
    step: float | None = None
    label: str = ""
    options: list[str] = []
    multiline: bool = False


class CameraSlot(BaseModel):
    key: str
    label: str = ""
    required: bool = True


class ArmSlot(BaseModel):
    """상태를 **읽을** 팔 하나 (feature/plugins.md §7-5). 값은 CAN 인터페이스(`can0`)다.

    읽기 전용이다 — 팔을 움직이는 길은 여전히 추론(REST)뿐이다.
    """
    key: str
    label: str = ""
    required: bool = True


class Resources(BaseModel):
    #: GPU 를 **쓸 수 있는** 플러그인인가. 실제로 쓰는지는 시작 시점의 설정이 정한다 — `gpu_field` 로 지정한
    #: 설정 값(기본 `device`)이 `cpu` 로 시작하면 그 실행은 GPU 플러그인이 아니다(학습과 배타가 아니다)
    gpu: bool = False
    gpu_field: str = "device"
    heartbeat: bool = False
    memory: str | None = None   # systemd MemoryMax (6단계)
    cpu: str | None = None      # systemd CPUQuota (6단계)


class InputSlot(BaseModel):
    """다른 플러그인(또는 검출기)의 출력을 받는 자리 (feature/plugins.md §7-3).

    `kind: detections` 는 버스 검출(`piper:vision:<source>`), `kind: topic` 은 플러그인 토픽
    (`piper:plugin:topic:<source>`). `source` 는 기본값 — 시작할 때 화면이 살아 있는 것들 중에서 고른다.
    """
    key: str
    kind: Literal["detections", "topic"] = "detections"
    source: str = ""
    label: str = ""
    required: bool = True


class Outputs(BaseModel):
    previews: list[str] = []
    detections: list[str] = []
    topics: list[str] = []
    state: list[dict] = []


class Manifest(BaseModel):
    name: str
    version: str = "0.0.0"
    title: str = ""
    description: str = ""
    entry: str = "main.py"
    python: Literal["system", "venv", "venv-isolated"] = "system"
    cameras: list[CameraSlot] = []
    arms: list[ArmSlot] = []
    inputs: list[InputSlot] = []
    config: list[ConfigField] = []
    permissions: list[str] = []
    resources: Resources = Field(default_factory=Resources)
    ui: bool | str = False
    outputs: Outputs = Field(default_factory=Outputs)
    commands: list[str] = []
    mission: bool = False
    #: 같은 폴더를 여러 인스턴스(`<name>:<label>`)로 띄울 수 있다 — 검출기·카메라별 감시 (feature/plugins.md §7-4)
    multi_instance: bool = False
    #: 도는 데 필요한 게이트웨이 버전 — `{piper: ">=0.5.30"}`, PEP 440 범위 (feature/plugin-external-repo.md §3-2).
    #: 플러그인은 **게이트웨이의 SDK** 로 돈다. 범위 밖이면 설치·시작을 거절한다
    requires: dict[str, str] = {}

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not NAME_RE.match(v):
            raise ValueError("이름은 영문자·숫자·_·- 만, 첫 글자는 영숫자, 1~40자")
        return v

    @field_validator("requires", mode="before")
    @classmethod
    def _requires(cls, v: Any) -> dict[str, str]:
        if v is None:
            return {}
        if not isinstance(v, dict):
            raise ValueError('requires 는 맵이어야 한다 — 예: requires: { piper: ">=0.5.30" }')
        out: dict[str, str] = {}
        for k, spec in v.items():
            # ⚠ YAML 에서 따옴표 없는 `>=0.5.30` 은 문법 오류고, `0.5` 는 숫자가 된다 — 둘 다 따옴표가 답이다
            if not isinstance(spec, str):
                raise ValueError(f'requires.{k} 는 따옴표로 감싼 범위여야 한다 — 예: piper: ">=0.5.30"')
            try:
                SpecifierSet(spec)
            except InvalidSpecifier:
                raise ValueError(f'requires.{k} 가 버전 범위가 아니다: {spec} — 예: ">=0.5.30", ">=0.5.30,<0.6"') from None
            out[str(k)] = spec
        return out

    @model_validator(mode="after")
    def _unique_keys(self):
        for what, items in (("config", self.config), ("cameras", self.cameras), ("arms", self.arms),
                            ("inputs", self.inputs)):
            keys = [i.key for i in items]
            dup = {k for k in keys if keys.count(k) > 1}
            if dup:
                raise ValueError(f"{what} 의 key 가 겹친다: {sorted(dup)}")
        if not self.title:
            self.title = self.name
        return self

    def defaults(self) -> dict:
        return {f.key: f.default for f in self.config if f.default is not None}


class ManifestError(ValueError):
    pass


def load_manifest(folder: Path) -> Manifest:
    """폴더 → Manifest. 깨졌으면 `ManifestError` 에 **줄 번호**까지 담아 던진다."""
    path = folder / MANIFEST
    if not path.is_file():
        raise ManifestError(f"{MANIFEST} 이 없다")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" ({mark.line + 1}번째 줄)" if mark is not None else ""
        raise ManifestError(f"{MANIFEST} 문법 오류{where}: {getattr(e, 'problem', e)}") from e
    if not isinstance(raw, dict):
        raise ManifestError(f"{MANIFEST} 은 맵이어야 한다")
    try:
        m = Manifest(**raw)
    except Exception as e:
        raise ManifestError(f"{MANIFEST}: {e}") from e
    if m.name != folder.name:
        raise ManifestError(f"폴더 이름({folder.name})과 매니페스트 name({m.name})이 다르다")
    if not (folder / m.entry).is_file():
        raise ManifestError(f"entry 가 없다: {m.entry}")
    return m


def manifest_warnings(m: Manifest) -> list[str]:
    """막지는 않지만 말해 둘 것 — `check` 가 보인다."""
    out = [f"requires 의 모르는 키 {k} — 지금은 {', '.join(REQUIRES_KEYS)} 만 읽는다"
           for k in m.requires if k not in REQUIRES_KEYS]
    if "datasets.files" in m.permissions:
        # 게이트웨이 표(app/core/plugin_scopes.py DECLARATIONS)와 같은 말 — 사람이 보고 책임을 정하는 자리다
        out.append("datasets.files — 데이터셋 폴더를 직접 읽고 쓴다. 플랫폼은 경로만 보장하고, 잠금(녹화·편집과 겹치지 "
                   "않기)·형식 호환·원본 보호·반쯤 쓴 폴더 정리는 이 플러그인의 책임이다. 할 수 있으면 "
                   "datasets.read·datasets.write 를 쓴다")
    return out


# ── 호환 (feature/plugin-external-repo.md §3-2) ──

_RELEASE_RE = re.compile(r"^v?(\d+\.\d+\.\d+)$")


def release_version(v: str | None) -> str | None:
    """`v0.5.30`·`0.5.30` → `0.5.30`. 릴리스가 아니면 None — 개발 빌드(`v0.5.27-20-g…-dirty`),
    도장 전 wheel(`0.1.0`, 저장소의 editable 설치), `unknown`. 그런 것은 **판정하지 않는다**:
    태그 뒤 커밋에는 아직 이름 없는 새 기능이 있을 수 있어 "옛 버전" 이라고 단정할 수 없다."""
    m = _RELEASE_RE.match((v or "").strip())
    if not m or m.group(1) == "0.1.0":
        return None
    return m.group(1)


def requires_check(m: Manifest, version: str | None) -> tuple[bool | None, str]:
    """게이트웨이(또는 SDK) 버전이 `requires.piper` 에 드나. → (맞나, 사유).

    True = 맞다(또는 조건이 없다) · False = 범위 밖, 설치·시작을 거절한다 · None = 버전이 릴리스가
    아니라 판정하지 못했다, 경고만 한다(개발 기계를 막지 않는다).
    """
    spec = m.requires.get("piper")
    if not spec:
        return True, ""
    v = release_version(version)
    if v is None:
        return None, f"이 플러그인은 PIPER {spec} 이 필요한데 지금 버전({version or '모름'})은 릴리스가 아니라 확인하지 못했습니다"
    if Version(v) in SpecifierSet(spec):
        return True, ""
    return False, f"이 플러그인은 PIPER {spec} 이 필요합니다 (지금 {v})"


def sdk_version() -> str | None:
    """깔린 SDK 의 배포 버전 — 릴리스 wheel 이면 게이트웨이 태그와 같은 숫자다 (§3-1)."""
    from importlib import metadata

    for dist in ("wego-piper-plugin", "piper_plugin"):
        try:
            return metadata.version(dist)
        except metadata.PackageNotFoundError:
            continue
    return None


# ── requirements.txt 의 SDK (§3-3) ──

_REQ_NAME_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)")
_DIRECT_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*@")
_EGG_RE = re.compile(r"[#&]egg=([A-Za-z0-9._-]+)")
_SUBDIR_RE = re.compile(r"[#&]subdirectory=(bus|shm|plugin-sdk|plugin)(?:[&/]|$)")


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()   # PEP 503


def sdk_requirements(folder: Path) -> list[str]:
    """`requirements.txt` 에서 SDK 세 패키지를 적은 줄들. 있으면 거절한다 — venv 에 깔린 SDK 가
    게이트웨이의 것을 **가려** 버스 계약이 어긋난 채 돈다. 옛·새 배포 이름, `이름 @ URL`,
    `-e`, 이 저장소의 git 하위 폴더 URL(`…wego-piper-web…#subdirectory=plugin-sdk`, 개명 전 `plugin`) 까지 본다."""
    path = folder / "requirements.txt"
    if not path.is_file():
        return []
    bad: list[str] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.split(" #", 1)[0].strip()
        if not line or line.startswith("#"):
            continue
        for opt in ("-e ", "--editable "):
            if line.startswith(opt):
                line = line[len(opt):].strip()
        if line.startswith("-"):
            continue                                   # -r · --index-url 같은 옵션
        direct = _DIRECT_RE.match(line)                # `이름 @ URL` (PEP 508) — 이름이 앞에 있다
        if direct:
            if _normalize(direct.group(1)) in SDK_DISTS:
                bad.append(raw.strip())
            continue
        if "://" in line or line.startswith(("git+", "file:")):
            egg = _EGG_RE.search(line)
            if (egg and _normalize(egg.group(1)) in SDK_DISTS) or \
                    ("wego-piper-web" in line.lower() and _SUBDIR_RE.search(line)):
                bad.append(raw.strip())
            continue
        name = _REQ_NAME_RE.match(line)
        if name and _normalize(name.group(1)) in SDK_DISTS:
            bad.append(raw.strip())
    return bad


# ── 설치 단위 ──


def tree_hash(folder: Path) -> str:
    """폴더 내용의 sha256 — 설치에서 빠지는 것(`INSTALL_IGNORE`)은 빼고, 경로 순으로. zip 이든 폴더든
    **같은 코드면 같은 값**이라 "로봇에 어느 빌드가 깔렸나" 를 견줄 수 있다."""
    h = hashlib.sha256()
    files = sorted(p for p in folder.rglob("*")
                   if p.is_file() and not any(part in INSTALL_IGNORE for part in p.relative_to(folder).parts))
    for p in files:
        data = p.read_bytes()
        h.update(p.relative_to(folder).as_posix().encode("utf-8") + b"\0")
        h.update(len(data).to_bytes(8, "big") + data)     # 길이를 앞에 — 내용 속 구분자에 속지 않는다
    return h.hexdigest()
