"""카메라 프로파일을 파일로 주고받기 (feature/camera-profiles.md 후속 — 불러오기/내보내기).

가상환경의 [환경 불러오기/내보내기]와 같은 모양이다. 지키는 것:

1. **내보낸 파일을 그대로 올리면 같은 값이 된다** — 왕복에서 값이 바뀌면 백업이 아니다
2. **불러오기는 추가다** — 같은 이름을 덮지 않고, 활성도 안 바꾼다
3. **검사를 통과해야 디스크에 닿는다** — 여기 저장된 값은 연결할 때 장치로 들어간다
4. **이 기계의 어느 카메라에 붙는지 말한다** — 다른 기계의 파일은 시리얼이 달라
   키로는 하나도 안 붙는다. 그걸 숨기면 "불러왔는데 왜 안 먹지" 가 된다
"""

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.services import camera_profiles, presets


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(presets, "PRESETS_ROOT", tmp_path / "presets")
    monkeypatch.setattr(camera_profiles, "ACTIVE_PATH", tmp_path / "active.json")
    return camera_profiles


def _cam(serial: str, model: str = "D405 Color", label: str = ""):
    cam_id = f"rs:{serial}:color"
    return SimpleNamespace(
        id=cam_id, profile_key=cam_id, name=model, label=label, cam_type="realsense",
        usb_port="2-1", serial=serial, stream_type="color",
        width=None, height=None, fps=None, fourcc=None, ready=True)


def _entry(serial: str, model: str = "D405 Color", **controls):
    cam_id = f"rs:{serial}:color"
    return {
        "key": cam_id,
        "match": {"cam_type": "realsense", "usb_port": "2-1", "name": model,
                  "serial": serial, "stream_type": "color", "last_dev": cam_id},
        "stream": {"width": None, "height": None, "fps": None, "fourcc": None},
        "controls": controls or {"enable_auto_exposure": 0, "exposure": 10000, "gain": 16,
                                 "enable_auto_white_balance": 0, "white_balance": 5530},
    }


def _file(entries, **top):
    return json.dumps({"name": "LED조명", "values": {"cameras": entries}, **top},
                      ensure_ascii=False)


# ── 1. 왕복 ──

def test_an_exported_file_imports_back_to_the_same_values(store):
    saved = presets.save("camera", "LED조명", {"cameras": [_entry("111"), _entry("222")]},
                         note="전시장 LED")
    text = store.export_text("LED조명")
    assert json.loads(text)["domain"] == "camera", "내려받은 파일이 무엇의 파일인지 안 적혔다"
    assert "LED조명" in text, "한글이 \\u 로 풀려 사람이 못 읽는다"

    again = store.import_text(text)
    assert again["values"] == saved.values
    assert again["note"] == "전시장 LED"


def test_the_file_on_disk_imports_as_is(store):
    """`presets/camera/*.json` 을 scp 로 가져온 사람도 같은 버튼을 쓴다 — 디스크 파일에는
    `domain` 이 없다(경로가 말하므로)."""
    presets.save("camera", "야간", {"cameras": [_entry("111")]})
    on_disk = (presets.PRESETS_ROOT / "camera" / "야간.json").read_text()
    assert "domain" not in json.loads(on_disk)
    assert store.import_text(on_disk)["name"] == "야간 (2)"


# ── 2. 추가다 ──

def test_importing_never_overwrites_and_never_changes_the_active_profile(store):
    """⚠ 덮어쓰면 이 기계에서 다듬은 값이 다른 기계의 같은 이름 파일에 말없이 사라진다.
    활성까지 바꾸면 다음 연결에서 확인 안 된 값이 장치로 들어간다."""
    presets.save("camera", "LED조명", {"cameras": [_entry("111", exposure=82)]})
    store.set_active("LED조명")

    first = store.import_text(_file([_entry("999", exposure=5000)]))
    second = store.import_text(_file([_entry("999", exposure=5000)]))
    assert (first["name"], second["name"]) == ("LED조명 (2)", "LED조명 (3)")
    kept = presets.get("camera", "LED조명").values["cameras"][0]["controls"]
    assert kept == {"exposure": 82}, "원래 프로파일이 바뀌었다"
    assert store.active_name() == "LED조명"


def test_a_long_name_still_fits_after_the_suffix(store):
    long = "가" * 64
    presets.save("camera", long, {"cameras": [_entry("111")]})
    made = store.import_text(_file([_entry("111")], name=long))
    assert len(made["name"]) <= 64 and made["name"].endswith("(2)")


def test_the_uploaded_filename_names_a_file_that_has_no_name(store):
    text = json.dumps({"values": {"cameras": [_entry("111")]}})
    assert store.import_text(text, "창고_형광등")["name"] == "창고_형광등"
    with pytest.raises(store.ProfileFileError, match="이름이 없습니다"):
        store.import_text(text)
    with pytest.raises(store.ProfileFileError, match="이름으로 쓸 수 없습니다"):
        store.import_text(_file([_entry("111")], name="../../etc/passwd"))


# ── 3. 검사 ──

@pytest.mark.parametrize("text, said", [
    ('{\n  "values": {\n    "cameras": [{"key": "x",}]\n  }\n}', "3번째 줄"),
    ("[]", "JSON 객체가 아닙니다"),
    (json.dumps({"name": "a", "objects": []}), "카메라 프로파일 파일이 아닙니다"),       # 가상환경 파일
    (json.dumps({"name": "a", "domain": "robot", "values": {"cameras": [{}]}}), "domain: robot"),
    (json.dumps({"name": "a", "values": {"cameras": []}}), "카메라 항목이 없습니다"),
    (json.dumps({"name": "a", "values": {"cameras": ["rs:1:color"]}}), "1번째 카메라 항목"),
    (json.dumps({"name": "a", "values": {"cameras": [{"controls": [1, 2]}]}}), "controls"),
])
def test_a_file_that_is_not_a_profile_is_refused_and_says_why(store, text, said):
    with pytest.raises(store.ProfileFileError, match=said):
        store.import_text(text)
    assert presets.list_presets("camera") == [], "거절한 파일이 디스크에 닿았다"


def test_a_file_that_is_too_big_is_refused(store):
    with pytest.raises(store.ProfileFileError, match="너무 큽니다"):
        store.import_text(" " * (store.MAX_FILE_BYTES + 1))


@pytest.mark.parametrize("bad", [True, "312", None, float("nan"), float("inf"), [1]])
def test_a_control_value_must_be_a_finite_number(store, bad):
    """⚠ `true` 를 1 로 받으면 menu 컨트롤(auto_exposure: 1=수동, 3=자동)에서 뜻이 뒤집힌 채
    조용히 들어간다. 문자열 "312" 를 숫자로 넘겨짚는 것도 같은 종류의 친절이다."""
    text = json.dumps({"name": "a", "values": {"cameras": [
        _entry("111", auto_exposure=1) | {"controls": {"exposure": bad}}]}})
    with pytest.raises(store.ProfileFileError, match="exposure 값이 숫자가 아닙니다"):
        store.import_text(text)


def test_depth_units_never_comes_in_through_a_file(store):
    """깊이 스케일은 데이터셋 계약이다 — 캡처가 안 담는 값이 손으로 고친 파일을 타고
    들어오면 조명 프로파일을 적용할 때 깊이 픽셀의 뜻이 바뀐다."""
    made = store.import_text(_file([_entry("111", exposure=82, depth_units=0.0001)]))
    assert made["values"]["cameras"][0]["controls"] == {"exposure": 82}
    assert made["dropped"] == ["rs:111:color: depth_units"], "뺀 것을 말하지 않았다"


def test_numbers_keep_their_kind_and_unknown_fields_are_dropped(store):
    entry = _entry("111", exposure=82.0, gamma=0.5) | {"junk": {"a": 1}}
    made = store.import_text(_file([entry]))["values"]["cameras"][0]
    assert made["controls"] == {"exposure": 82, "gamma": 0.5}
    assert isinstance(made["controls"]["exposure"], int)
    assert "junk" not in made


def test_an_auto_profile_from_a_file_is_flagged_like_a_captured_one(store):
    made = store.import_text(_file([_entry("111", enable_auto_exposure=1,
                                           enable_auto_white_balance=1)]))
    assert any("자동" in w["text"] for w in made["warnings"]), made["warnings"]


# ── 4. 이 기계의 어느 카메라에 붙는가 ──

def test_a_profile_from_this_machine_binds_by_key(store):
    cams = [_cam("111", label="wrist_l"), _cam("222", label="wrist_r")]
    got = store.bindings([_entry("222"), _entry("111")], cams)
    assert [(b["display_name"], b["how"], b["auto"]) for b in got] == [
        ("wrist_r", "key", True), ("wrist_l", "key", True)]


def test_a_profile_from_another_machine_binds_only_where_the_model_is_unique(store):
    """다른 기계의 파일은 시리얼이 달라 키가 하나도 안 맞는다. 모델이 하나뿐이면 이름으로
    붙지만 **연결 시 자동 적용은 안 된다**(`controls_for` 는 이름으로 넘겨짚지 않는다) —
    `auto` 가 그 차이를 말한다. 같은 모델 둘은 어느 쪽인지 알 수 없어 안 붙는다."""
    here = [_cam("111"), _cam("222"), _cam("333", model="D435I Color", label="top")]
    theirs = [_entry("777"), _entry("888"), _entry("999", model="D435I Color")]
    got = store.bindings(theirs, here)
    assert got[0] is None and got[1] is None, "같은 모델 둘에 넘겨짚어 붙였다"
    assert got[2] == {"cam_id": "rs:333:color", "display_name": "top",
                      "how": "name", "auto": False}
    assert store.controls_for(here[2]) == {}, "전제가 깨졌다 — 자동 적용이 이름을 본다"


def test_match_and_bindings_are_the_same_rule(store):
    """화면이 보여 주는 것과 [지금 적용]이 실제로 붙이는 것이 다르면 안 된다."""
    here = [_cam("111"), _cam("333", model="D435I Color")]
    entries = [_entry("111"), _entry("888"), _entry("999", model="D435I Color")]
    bound = {b["cam_id"] for b in store.bindings(entries, here) if b}
    assert set(store.match(entries, here)) == bound == {"rs:111:color", "rs:333:color"}


def test_a_key_match_is_never_taken_by_an_earlier_name_guess(store):
    """⚠ 항목 순서대로 한 번에 정하면 앞 항목의 이름 폴백이 뒤 항목의 키 짝을 가로챈다.
    그러면 [지금 적용]은 남의 기계 값을 넣고 연결 시 자동 적용(키만 본다)은 제 값을 넣어,
    같은 프로파일이 길에 따라 다른 값을 장치에 넣는다."""
    here = [_cam("111")]
    entries = [_entry("777", exposure=5000), _entry("111", exposure=82)]
    got = store.bindings(entries, here)
    assert got[0] is None and got[1]["how"] == "key", got
    assert store.match(entries, here)["rs:111:color"]["controls"] == {"exposure": 82}
    presets.save("camera", "섞인것", {"cameras": entries})
    store.set_active("섞인것")
    assert store.controls_for(here[0]) == {"exposure": 82}, "두 길이 다른 값을 넣는다"


def test_one_camera_is_not_guessed_for_two_entries_of_the_same_model(store):
    """양팔 기계의 프로파일(D405 둘)을 한 팔 기계(D405 하나)로 가져오면 어느 손목의 값인지
    알 수 없다. 먼저 적힌 쪽을 붙이면 그건 순서가 정한 것이지 사람이 정한 게 아니다."""
    got = store.bindings([_entry("777"), _entry("888")], [_cam("111")])
    assert got == [None, None], got


def test_an_entry_moved_to_a_camera_here_binds_by_key(store):
    """항목을 이 기계의 카메라로 옮겨 붙이는 재료 — 화면은 `identities` 가 준 `key`·`match`
    를 그대로 덮어쓴다(키를 조립하지 않는다). 그러면 자동 적용까지 된다."""
    here = [_cam("111", label="wrist_l"), _cam("222", label="wrist_r")]
    theirs = [_entry("777", exposure=82)]
    assert store.bindings(theirs, here) == [None]

    ident = next(i for i in store.identities(here) if i["display_name"] == "wrist_r")
    moved = [theirs[0] | {"key": ident["key"], "match": ident["match"]}]
    assert store.bindings(moved, here)[0] | {"display_name": ""} == {
        "cam_id": "rs:222:color", "display_name": "", "how": "key", "auto": True}
    assert moved[0]["controls"] == {"exposure": 82}, "값은 그대로여야 한다"


# ── 5. 길 ──

@pytest.fixture
def client(store, monkeypatch):
    from app.main import app
    from app.services.camera_manager import camera_manager

    monkeypatch.setattr(camera_manager, "cameras", {
        c.id: c for c in (_cam("111", label="wrist_l"), _cam("333", "D435I Color", "top"))})
    return TestClient(app)


def test_the_routes_carry_a_file_out_and_back_in(client):
    presets.save("camera", "LED조명", {"cameras": [_entry("111")]})

    out = client.get("/api/cameras/profiles/LED조명/export")
    assert out.status_code == 200 and out.text.lstrip().startswith("{")
    assert client.get("/api/cameras/profiles/없는것/export").status_code == 404

    made = client.post("/api/cameras/profiles/import", json={"text": out.text})
    assert made.status_code == 200 and made.json()["name"] == "LED조명 (2)"
    names = {p["name"] for p in client.get("/api/presets/camera").json()}
    assert names == {"LED조명", "LED조명 (2)"}

    bad = client.post("/api/cameras/profiles/import", json={"text": "{"})
    assert bad.status_code == 400 and "JSON" in bad.json()["detail"]


def test_validate_says_where_each_entry_lands_on_this_machine(client):
    body = client.post("/api/cameras/profiles/validate", json={
        "cameras": [_entry("111"), _entry("777"), _entry("999", model="D435I Color")],
    }).json()
    assert [b and (b["display_name"], b["auto"]) for b in body["bindings"]] == [
        ("wrist_l", True), None, ("top", False)]
    assert {c["display_name"] for c in body["cameras"]} == {"wrist_l", "top"}
    assert "warnings" in body
