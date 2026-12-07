"""검출 모델 카탈로그와 가중치 로더.

카탈로그는 화면의 선택지이고, 로더는 그 선택을 실제로 여는 코드다. **둘이
갈리면 고를 수는 있는데 시작만 하면 죽는 항목이 생긴다** — RT-DETR 를 넣으면서
정확히 그럴 뻔했다: ultralytics 로더 는 RT-DETR 가중치를 못 연다.
"""

import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_DAEMONS = _REPO / "daemons"
sys.path.insert(0, str(_DAEMONS))
# 검출 데몬은 플러그인이 됐고 로더는 SDK 로 들어갔다 (feature/plugins.md §13-4)
_DETECTOR_MAIN = _REPO / "plugins" / "detector" / "main.py"
_LOADER = _REPO / "plugin-sdk" / "piper_plugin" / "detector.py"


def _catalog():
    from app.routers.vision import _DETECTOR_CATALOG

    return _DETECTOR_CATALOG


def test_the_catalog_offers_only_rtdetr():
    """⚠ **ultralytics 는 AGPL-3.0 이다.** 목록에 AGPL 계열이 하나라도 남으면,
    그걸 고르는 순간 AGPL 라이브러리가 필요해진다 — 라이선스를 정리한 의미가
    사라진다. 그래서 "RT-DETR 이 있다"가 아니라 **"그것뿐이다"** 를 본다."""
    fams = {m["family"] for m in _catalog()}
    assert fams and all("RT-DETR" in f for f in fams), f"AGPL 계열이 남아 있다: {fams}"
    for m in _catalog():
        assert not m["file"].endswith(".pt"), f"{m['file']} 은 ultralytics 형식이다"


def test_the_weights_come_from_the_original_publisher():
    """⚠ **아키텍처가 Apache 인 것과 가중치가 Apache 인 것은 다르다.** 예전
    `rtdetr-l.pt` 는 아키텍처만 Apache 이고 가중치는 ultralytics 배포본이라
    AGPL 이었다. 출처를 안 바꾸면 이름만 바뀐다."""
    for m in _catalog():
        assert m["file"].startswith("PekingU/"), \
            f"{m['file']}: 원 배포본이 아니다"


def test_the_loader_does_not_touch_ultralytics():
    """로더가 AGPL 라이브러리를 부르면 그 한 줄로 전부 되돌아간다."""
    from conftest import python_code_only

    # ⚠ docstring 까지 걷어낸다 — 이 파일은 **왜** ultralytics 를 버렸는지
    #   설명하느라 그 낱말을 여러 번 쓴다. 설명문을 코드로 세면 안 된다.
    src = python_code_only(_LOADER.read_text())
    # ⚠ **낱말이 아니라 import 를 본다.** 이 파일은 `.pt` 를 거절하면서 그 이유를
    #   사용자에게 말하느라 "ultralytics" 를 **메시지 안에** 쓴다. 낱말로 세면
    #   친절한 에러 문구가 검사를 실패시킨다.
    assert "import ultralytics" not in src and "from ultralytics" not in src, \
        "로더가 아직 ultralytics 를 import 한다"
    assert "transformers" in src, "무엇으로 여는지 알 수 없다"


def test_the_loader_refuses_ultralytics_weights():
    """⚠ 조용히 무시하면 "왜 내 가중치가 안 먹지"로 돌아온다. `.pt` 는 열 수
    없다고 **말해야** 한다 — 그 형식을 열려면 AGPL 라이브러리가 필요하다."""
    from piper_plugin.detector import load_detector

    with pytest.raises(ValueError, match="ultralytics"):
        load_detector("ultra_nano.pt")


def test_unverified_numbers_are_left_blank():
    """모르는 값을 그럴듯하게 적으면 화면이 조용히 거짓말을 한다.

    UI 는 `params_m == null` 을 이미 견딘다 — 지어내는 것보다 비우는 게 낫다.
    """
    cat = _catalog()
    assert cat and all(m["params_m"] is None for m in cat), "확인 안 한 수치가 적혀 있다"
    assert all(m["size_mb"] for m in cat), "실측한 용량은 있어야 한다"


@pytest.mark.parametrize("daemon", [_DETECTOR_MAIN, _DAEMONS / "detector_prelabel.py", _DAEMONS / "detector_traind.py"])
def test_all_three_daemons_share_the_loader(daemon):
    """한 곳만 고치면 데모에서는 되는데 학습에서는 안 되는 식으로 갈린다."""
    from conftest import python_code_only

    src = python_code_only(daemon.read_text())
    assert "load_detector" in src or "rtdetr_train" in src or "self.detector(" in src, f"{daemon} 이 공용 조각을 안 쓴다"
    assert "ultralytics" not in src, f"{daemon} 이 아직 ultralytics 를 쓴다"


# ── 기본 선택은 이미 받아둔 가중치로 (화면) ──────────────────────────────────

_DEMO = (Path(__file__).resolve().parents[2] / "frontend" / "src"
         / "pages" / "DetectorDemoPage.tsx")


def test_the_list_still_shows_models_that_need_downloading():
    """⚠ 목록에서 빼면 **새 기기에서 첫 모델을 받을 길이 없어진다.**

    받아야 하는 것은 `(다운로드 필요)` 로 그대로 보인다 — 바뀌는 것은 기본값뿐이다.
    """
    src = _DEMO.read_text()
    assert "m.downloaded === false" in src, "받아야 하는 항목 표시가 사라졌다"
    assert ".filter((m) => m.downloaded" not in src, "목록에서 걸러내고 있다"


def test_the_default_moves_to_a_local_weight():
    """시작을 눌렀는데 100MB 를 받느라 멈춘 것처럼 보이지 않게."""
    src = _DEMO.read_text()
    body = src.split("const pickLocalDefault", 1)[1].split("\n  const ", 1)[0]
    assert "m.downloaded === true" in body, "로컬 여부를 안 본다"


def test_an_explicit_choice_is_not_overridden():
    """`?model=` 는 학습 직후 단축 경로다. 고른 것을 되돌리는 화면이 제일 나쁘다."""
    src = _DEMO.read_text()
    body = src.split("const pickLocalDefault", 1)[1].split("\n  const ", 1)[0]
    assert "urlModel.current" in body, "URL 로 지정한 모델을 덮어쓴다"
    assert "defaultFixed.current" in body, "폴링 때마다 선택이 되돌아간다"


def test_deleting_the_selected_model_falls_back_to_a_local_one():
    """⚠ **회귀** — 삭제 뒤 'ultra_nano.pt' 를 박아 넣었다. 그 파일이 이 기기에
    없으면 선택이 곧장 '받아야 하는 모델' 로 옮겨 앉는다."""
    src = _DEMO.read_text()
    body = src.split("const handleDeleteModel", 1)[1].split("\n  const ", 1)[0]
    assert "downloaded === true" in body, "삭제 뒤 로컬 가중치를 안 고른다"


# ── 런타임 산출물이 저장소에 안 들어가게 ────────────────────────────────────

_REPO = Path(__file__).resolve().parents[2]


def test_runtime_detection_artifacts_are_ignored():
    """⚠ `*.pt` 만으로는 부족하다.

    학습 유닛은 가중치 **옆에 지표 JSON** 을 남기고, 라벨러는 이미지와 `.txt`
    라벨을 남긴다. 확장자로만 막으면 그것들이 그대로 커밋에 섞인다.
    """
    import subprocess

    samples = [
        "backend/data/detector_models/best.pt",
        "backend/data/detector_models/best.json",      # 학습 지표 곁 파일
        "backend/data/detector_datasets/s/images/a.jpg",
        "backend/data/detector_datasets/s/labels/a.txt",
    ]
    for rel in samples:
        r = subprocess.run(["git", "check-ignore", "-q", rel],
                           cwd=_REPO, capture_output=True)
        assert r.returncode == 0, f"{rel} 이 커밋에 섞일 수 있다"


def test_the_directories_themselves_survive():
    """디렉토리가 사라지면 첫 실행이 mkdir 부터 해야 한다 — `.gitkeep` 을 남긴다."""
    import subprocess

    for rel in ("backend/data/detector_models/.gitkeep",
                "backend/data/detector_datasets/.gitkeep"):
        assert (_REPO / rel).exists(), f"{rel} 이 없다"
        r = subprocess.run(["git", "check-ignore", "-q", rel],
                           cwd=_REPO, capture_output=True)
        assert r.returncode != 0, f"{rel} 까지 무시하면 디렉토리가 안 남는다"


def test_predict_returns_a_list_like_ultralytics():
    """⚠ **회귀.** ultralytics 는 이미지별 결과 **리스트**를 주고, 두 데몬 모두
    `model.predict(...)[0]` 으로 첫 장을 꺼낸다. 어댑터가 하나만 돌려주자
    `TypeError: '_Result' object is not subscriptable` 로 검출이 즉사했다 —
    모델은 멀쩡히 로드된 뒤였으므로 "켜자마자 꺼진다"로만 보였다.
    """
    import inspect

    from piper_plugin.detector import RTDetr

    src = inspect.getsource(RTDetr.predict)
    assert "return [" in src, "리스트로 안 돌려준다"
    for daemon in (_DETECTOR_MAIN, _DAEMONS / "detector_prelabel.py"):
        body = daemon.read_text()
        if "model.predict(" in body:
            assert ")[0]" in body, f"{daemon} 의 호출 형태가 바뀌었다 — 어댑터도 같이 봐야 한다"


def test_the_adapter_covers_everything_the_daemons_use():
    """⚠ **같은 사고가 세 번 났다.** 어댑터가 ultralytics 모양을 흉내 내는데,
    흉내가 부족한 자리를 **실행해 봐야만** 알았다:

    - `predict(...)[0]` → 리스트가 아니라 즉사 (`not subscriptable`)
    - `result.plot()` → 프리뷰 그릴 때 즉사 (`--no-preview` 로 시험해 놓쳤다)
    - `model.task` / `speed` → 안 죽지만 화면 정보가 빈다

    그래서 **호출부 소스에서 쓰는 이름을 뽑아** 어댑터에 있는지 본다. 새 속성을
    쓰기 시작하면 여기서 걸린다 — 실기에서 만나기 전에.
    """
    import re

    from conftest import python_code_only
    from piper_plugin.detector import RTDetr, _Result

    used_model, used_result = set(), set()
    # 페이로드·자기소개(`model_meta`)는 SDK 로 옮겨 갔다 (feature/plugins.md §13-3) — 호출부가 셋이다
    sources = [_DETECTOR_MAIN, _DAEMONS / "detector_prelabel.py",
               _REPO / "plugin-sdk" / "piper_plugin" / "detections.py"]
    for path in sources:
        # ⚠ **주석·docstring 을 걷어내고 본다.** 이 파일들은 "예전에는
        #   `model.info()` 에서 읽었다" 같은 설명을 남기는데, 그걸 요구로 세면
        #   이미 없앤 것을 도로 만들라고 한다.
        src = python_code_only(path.read_text())
        used_model |= set(re.findall(r"\bmodel\.([a-zA-Z_]+)", src))
        used_model |= set(re.findall(r"getattr\(model, *['\"]([a-zA-Z_]+)", src))
        used_result |= set(re.findall(r"\bresult\.([a-zA-Z_]+)", src))
        used_result |= set(re.findall(r"getattr\(result, *['\"]([a-zA-Z_]+)", src))

    # ⚠ **인스턴스 속성까지 센다.** `names`·`task` 는 `__init__` 에서 붙으므로
    #   클래스만 보면 "없다"고 나온다. 모델을 실제로 만들면 가중치를 받게 되므로
    #   (테스트에서 네트워크를 쓸 수는 없다) 소스에서 `self.X =` 를 읽는다.
    loader_src = _LOADER.read_text()
    provided = set(dir(RTDetr)) | set(re.findall(r"self\.([a-zA-Z_]+)[ ,)]*=", loader_src))

    # ⚠ 정규식이 아무것도 못 찾으면 빈 집합이라 **무조건 통과한다.** 호출 형태가
    #   바뀌었을 때 조용히 검사가 꺼지는 것이 이 테스트의 유일한 실패 방식이다.
    assert {"predict", "names"} <= used_model, f"호출부를 못 읽었다: {used_model}"
    assert {"boxes", "plot"} <= used_result, f"호출부를 못 읽었다: {used_result}"

    missing_m = sorted(used_model - provided)
    assert not missing_m, f"어댑터에 없는 model 속성: {missing_m}"
    r_provided = set(_Result.__slots__) | set(dir(_Result))
    missing_r = sorted(used_result - r_provided)
    assert not missing_r, f"어댑터에 없는 result 속성: {missing_r}"


def test_the_colour_contract_holds_end_to_end(tmp_path):
    """⚠ **실기 사고(2026-09-29)**: 검출 데모에서 노란 통이 파랗게 나왔다.

    두 파일의 전제가 어긋나 있었다. `detectord` 는 "세그먼트는 **BGR**"로 바뀌어 프레임을
    그대로 넘기는데, 어댑터는 옛 전제("받는 것은 RGB")에 멈춰 `plot()` 에서 한 번 더
    뒤집었다 — 그래서 `cv2.imencode` 가 RGB 를 BGR 로 적었다.

    같은 어긋남이 **모델 입력**도 망가뜨렸다: RT-DETR 은 RGB 로 학습됐는데 BGR 을
    받고 있었다. 이쪽은 에러가 없고 검출이 조금 나빠질 뿐이라 오래 안 들켰다.

    그래서 둘을 한 함수(`as_rgb_bgr`)에 모으고 여기서 **양쪽 다** 잠근다.

    ⚠⚠ 이 자리에 있던 테스트가 **버그를 지키고 있었다.** `plot()` 소스에
    `"[..., ::-1]" in src` 를 요구했다 — 결과가 아니라 **구현**을 검사한 것이라,
    데몬 쪽 규약이 바뀌어 그 뒤집기가 틀린 것이 된 뒤에도 초록이었고 오히려 고치는
    것을 막았다. 그래서 여기서는 **색이 살아 오는지**를 본다.
    """
    import numpy as np

    from piper_plugin.detector import as_rgb_bgr

    # 노란 물체 한 장을 **BGR** 로 (detectord 가 넘기는 방식)
    yellow_bgr = np.zeros((4, 4, 3), np.uint8)
    yellow_bgr[..., 1:] = 255                      # B=0 G=255 R=255
    rgb, bgr = as_rgb_bgr(yellow_bgr)
    assert rgb[0, 0].tolist() == [255, 255, 0], "모델이 노랑을 파랑으로 본다"
    assert bgr[0, 0].tolist() == yellow_bgr[0, 0].tolist(), "그릴 원본이 뒤집혔다"

    # 파일 경로는 PIL 이 RGB 로 연다 — 사전라벨 경로가 그렇게 부른다
    png = tmp_path / "y.png"
    __import__("PIL.Image", fromlist=["Image"]).fromarray(
        np.dstack([np.full((4, 4), 255, np.uint8)] * 2
                  + [np.zeros((4, 4), np.uint8)])).save(png)   # RGB 노랑
    rgb2, bgr2 = as_rgb_bgr(str(png))
    assert rgb2[0, 0].tolist() == [255, 255, 0]
    assert bgr2[0, 0].tolist() == [0, 255, 255], "파일 경로에서 BGR 로 안 바꿨다"

    # `plot()` 은 들고 있는 것을 **그대로** 낸다
    from piper_plugin.detector import _Result

    class _Empty:
        xyxy = conf = property(lambda s: None)

    boxes = type("B", (), {
        "xyxy": type("T", (), {"tolist": lambda s: []})(),
        "conf": type("T", (), {"tolist": lambda s: []})(),
        "cls": type("T", (), {"int": lambda s: type("U", (), {"tolist": lambda s: []})()})(),
    })()
    out = _Result({}, boxes, bgr).plot()
    assert out[0, 0].tolist() == yellow_bgr[0, 0].tolist(), "plot() 이 또 뒤집는다"


def test_the_daemon_and_the_adapter_agree_on_what_a_frame_is():
    """⚠ 색 사고의 **진짜 원인은 두 파일의 전제가 갈린 것**이다. 한쪽만 고치면
    다음에 또 갈린다 — 그래서 양쪽 소스를 같이 본다.

    `detectord` 는 세그먼트를 **안 뒤집고** 넘겨야 하고(BGR), 어댑터는 numpy 입력을
    **BGR 로 받아** 모델에만 RGB 를 준다.
    """
    from conftest import python_code_only

    detectord = python_code_only(_DETECTOR_MAIN.read_text())
    call = detectord.split("model.predict(", 1)[0][-400:]
    assert "[..., ::-1]" not in call, "데몬이 다시 뒤집기 시작했다 — 어댑터와 갈린다"

    loader = python_code_only(_LOADER.read_text())
    assert "def as_rgb_bgr" in loader, "색 규약이 다시 흩어졌다"
    plot = loader.split("def plot", 1)[1].split("\n    def ", 1)[0]
    assert "::-1" not in plot, "plot() 이 또 뒤집는다 — 프리뷰 색이 뒤집힌다"
