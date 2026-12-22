"""페이지 목록은 `pages.ts` 한 곳에서만 나온다 (feature/layout-redesign.md §3).

`config/pages.ts` 는 스스로를 *"페이지 정의 단일 소스"* 라고 적어 두었고,
라우트·내비·대시보드 카드가 전부 여기서 파생된다. **그런데 그걸 지키는 것이
지금까지 주석뿐이었다** — 사이드바가 자기 목록을 들어도 아무도 안 막았고,
그러면 페이지 추가가 다시 두 곳 수정이 되어 이 파일이 있는 이유가 사라진다.

세로 내비로 바꾸면서 목록이 커졌으므로(묶음 5개) 여기서 잠근다.
"""

import re
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"
_PAGES_TS = _SRC / "config" / "pages.ts"
_SIDEBAR = _SRC / "components" / "Sidebar.tsx"


def _pages_src() -> str:
    return _PAGES_TS.read_text()


def _entries() -> list[dict]:
    """`pages` 배열의 항목들 — `{ path: '/x', label: '…', … }` 를 얕게 읽는다."""
    src = _pages_src()
    body = src.split("export const pages", 1)[1]
    body = body.split("\nexport const navPages", 1)[0]
    out = []
    for raw in re.findall(r"\{[^{}]*\}", body):
        entry = {}
        # `label: msg('…')` — 번역 표지(`msg`)로 감싼 것도 같은 값이다
        for key, val in re.findall(r"(\w+):\s*(?:msg\()?'([^']*)'", raw):
            entry[key] = val
        for key in re.findall(r"(\w+):\s*true", raw):
            entry[key] = True
        if "path" in entry:
            out.append(entry)
    return out


def test_the_page_list_is_not_empty():
    """파서가 조용히 0개를 돌려주면 아래 테스트가 전부 무의미해진다."""
    assert len(_entries()) >= 10, "pages.ts 를 못 읽었다 — 아래 검사가 다 헛돈다"


def test_the_sidebar_does_not_keep_its_own_list():
    """**사이드바는 그리는 법만 갖는다.** 무엇을 그릴지는 `pages.ts` 가 정한다.

    경로가 사이드바에 직접 적히기 시작하면 페이지 추가가 두 곳 수정이 되고,
    한쪽만 고치는 사고가 바로 이 파일을 만들게 된 원인이다.
    """
    src = _SIDEBAR.read_text()
    # 라우트처럼 생긴 문자열 리터럴 — `to={page.path}` 같은 파생은 안 걸린다
    hardcoded = re.findall(r"""['"](/[a-z][a-z0-9-]*)['"]""", src)
    assert not hardcoded, f"사이드바가 경로를 직접 들고 있다: {hardcoded}"
    assert "pages" in src, "pages.ts 에서 목록을 안 받아온다"


def test_every_nav_page_has_an_icon():
    """접으면 **아이콘만 남는다** — 없으면 그 항목은 점 하나로 보인다."""
    missing = [e["label"] for e in _entries() if e.get("nav") and not e.get("icon")]
    assert not missing, f"아이콘이 없는 내비 항목: {missing}"


def test_grouped_pages_use_a_declared_group():
    """오타 난 묶음 이름은 **조용히 사라진다** — `navGroups` 가 이름으로 거르므로
    그 페이지만 사이드바에서 안 보이고 아무 에러도 안 난다."""
    declared = set(re.findall(r"'([^']+)'", _pages_src().split("PAGE_GROUPS = [", 1)[1]
                              .split("]", 1)[0]))
    assert declared, "PAGE_GROUPS 를 못 읽었다"
    bad = [(e["label"], e["group"]) for e in _entries()
           if e.get("group") and e["group"] not in declared]
    assert not bad, f"선언 안 된 묶음: {bad}"


def test_no_page_is_stranded_when_it_leaves_the_nav():
    """⚠ **회귀** — 예전에 `모델`·`데이터셋` 이 `card` 만 달고 `nav` 가 없어
    **대시보드 카드가 유일한 입구**였다. 그 카드를 걷어내면 갈 길이 없어진다.

    지금 `모델` 은 다시 `nav` 에서 빠졌지만 **끊기지 않았다** — `저장소` 화면이
    `ModelsPage` 를 그대로 품고 있고 그 화면은 `nav` 에 있다. 메뉴에 같은 화면이
    두 번 있을 이유가 없어서 뺀 것이다.

    지키려는 것은 "nav 에 있어야 한다" 가 아니라 **"갈 길이 있어야 한다"** 다.
    """
    hub = (_SRC / "pages" / "HubPage.tsx").read_text()
    for page in ("ModelsPage", "DatasetsPage"):
        assert page in hub, f"{page} 가 저장소 화면에서 빠졌다"

    entry = next(e for e in _entries() if e.get("label") == "저장소")
    assert entry.get("nav"), "저장소가 내비에 없다 — 모델·데이터셋이 통째로 고립된다"


def test_inference_analysis_lives_next_to_inference_inside_the_shell():
    """⚠ 예전 "디버그"는 시스템 묶음에서 **새 창**(external+standalone)으로 떴다 — 로그
    페이지와 이름이 겹치고, 앱 밖으로 나가 E-stop·상태바·내비가 없는 화면이 됐다.
    추론 런의 분석이니 LeRobot 묶음의 **추론 바로 뒤**, 셸 안의 보통 페이지다(사용자
    요청 2026). 경로 `/debug` 는 남긴다 — API(`/api/debug/*`)와 북마크가 그 이름이다."""
    entries = _entries()
    e = next(x for x in entries if x["path"] == "/debug")
    assert e["label"] == "추론 분석" and e["group"] == "LeRobot" and e.get("nav")
    assert not e.get("external") and not e.get("standalone"), "아직 새 창으로 뜬다"
    nav = [x["path"] for x in entries if x.get("nav")]
    assert nav.index("/debug") == nav.index("/inference") + 1, "추론 바로 뒤가 아니다"
    # 셸 안 페이지는 자기 헤더("PIPER Studio"·메인으로)를 갖지 않는다 — 코드만 본다,
    # 주석은 옛 모습을 설명하느라 그 단어를 쓴다
    from conftest import code_only
    page = code_only((_SRC / "pages" / "DebugLogsPage.tsx").read_text())
    for stray in ("<header", "메인으로", "min-h-screen"):
        assert stray not in page, f"새 창 시절의 셸이 남았다: {stray}"
    # 추론이 끝날 때 가리키는 이름도 같아야 한다
    assert '"추론 분석"에서 확인' in (_SRC / "pages" / "InferencePage.tsx").read_text()


@pytest.mark.parametrize("page", ["LogsPage.tsx", "CloudPage.tsx", "PluginDetailPage.tsx", "DirectControlPage.tsx"])
def test_in_page_tabs_sit_right_beside_the_title(page):
    """⚠ **규칙(사용자, 2026-09-11): 페이지 안의 탭은 항상 페이지 제목 옆에 둔다.**

    로그 페이지가 탭을 같은 줄에 두고도 `justify-between` 으로 **오른쪽 끝**에 밀어
    놓았다 — "옆"이 아니다. 카메라·로봇처럼 제목 바로 옆(`flex items-center gap-4`)
    이어야 하고, 제목 아래 별도 줄로 쌓아도 안 된다 — 머리가 두 줄이면 정작 봐야 할
    내용이 그만큼 밀린다.

    ⚠ **탭을 새로 다는 페이지는 여기 목록에 더한다.** 한 페이지만 잠가 두면 규칙이
    아니라 그 페이지의 사연이 되고, 다음 페이지가 같은 실수를 되풀이한다.
    """
    from conftest import code_only

    # 코드만 본다 — 머리줄 위 주석이 "justify-between 은 안 된다"고 적어 두느라 그 단어를 쓴다
    src = code_only((_SRC / "pages" / page).read_text())
    head = src.split("<h1", 1)[0][-200:]            # h1 을 감싼 여는 태그
    assert "flex items-center gap-4" in head, f"{page}: 탭이 제목 바로 옆 머리줄에 없다"
    assert "justify-between" not in head, f"{page}: 탭을 오른쪽 끝으로 밀었다"
    after = src.split("</h1>", 1)[1]
    assert after.index(".map(") < after.index("</div>"), f"{page}: 탭이 제목과 같은 상자 안이 아니다"


def test_the_status_bar_opens_with_the_logo_and_closes_with_the_estop():
    """⚠ **양 끝이 정해져 있다.** 로고는 왼쪽 끝(사용자 결정 2026-09-29), E-STOP 은
    오른쪽 끝(2026-09-21) — 그쪽은 x 위치가 **창 너비에만** 달려야 하는 자리라 장식이
    끼어들면 안 된다. 둘을 같이 잠가 둔다: 하나만 보면 다음 사람이 반대쪽에 넣는다.
    """
    src = (_SRC / "components" / "StatusBar.tsx").read_text()
    body = src.split("<header", 1)[1]
    logo = body.index("wego-logo-white.png")
    estop = body.index("<EStopButton />")
    assert logo < body.index("PIPER Studio") < estop, "로고가 왼쪽 끝이 아니다"
    assert body.index("</header>") - estop < 40, "E-STOP 뒤에 무언가 들어왔다"
    assert "shrink-0" in body[logo - 200:logo + 200], "좁은 창에서 로고가 찌그러진다"


def test_the_estop_button_sits_at_the_end_of_the_status_bar_and_never_shrinks():
    """E-stop 은 **상태바 맨 끝**이다 (사용자 요청 2026-09-21).

    ⚠ 예전 규칙은 "바로 옮기지 않는다" 였다. 이유는 **급할 때 크기·위치가 달라지면 안 된다**
    였고 그 이유는 지금도 맞다 — 바뀐 것은 자리이지 이유가 아니다. 옮기면서 그 이유를
    지키는 방법이 둘이고, 이 테스트가 그 둘을 잡는다:

    1. **맨 끝.** 앞의 활동 칩·장치 수·디스크·알림은 내용에 따라 늘고 준다. 맨 끝에 두면
       x 위치가 **창 너비에만** 달린다 — 무엇이 도는지와 무관하게 늘 같은 자리다.
       뒤에 무엇을 하나라도 더 붙이면 그 성질이 깨지므로 여기서 막는다.
    2. **`shrink-0`.** 창이 좁아져도 안 줄어든다. 면적도 옛 원(56×56)과 비슷하게 잡았다.

    그리고 **한 곳에서만 그린다** — 두 군데면 눌러도 안 듣는 쪽이 생긴다(실제로 옮기는
    중에 Layout 과 StatusBar 양쪽에 잠깐 있었다).
    """
    bar = (_SRC / "components" / "StatusBar.tsx").read_text()
    assert "<EStopButton />" in bar, "상태바에 E-stop 이 없다"
    tail = bar.split("<EStopButton />", 1)[1].split("</header>", 1)[0]
    assert "<" not in tail, f"E-stop 뒤에 무언가 더 있다 — 맨 끝이 아니다: {tail.strip()[:60]}"

    estop = (_SRC / "components" / "EStopButton.tsx").read_text()
    assert "shrink-0" in estop, "좁아지면 줄어든다 — 급할 때 작아지는 버튼이 된다"
    assert "fixed" not in estop, "아직 떠 있는 자리 지정이 남았다"

    # 앱 틀 밖의 창(`standalone`)은 상태바가 없다 — 조작판은 자기 것을 하나 둔다. 한 화면에 하나인 것은 같다
    sites = [f for f in _SRC.rglob("*.tsx") if "<EStopButton" in f.read_text() and f.name != "PilotPage.tsx"]
    assert [f.name for f in sites] == ["StatusBar.tsx"], \
        f"E-stop 을 그리는 곳이 하나가 아니다: {[f.name for f in sites]}"


def test_the_status_bar_does_not_compose_its_own_activity_names():
    """활동 이름은 백엔드 `LABELS` 를 그대로 쓴다.

    화면이 자기 사전을 들면 같은 활동이 버튼 옆에서는 "정책 서버"인데 상태바에서는
    "정책서버"가 된다 — `DeviceAlerts` 가 문구를 백엔드에서 받는 것과 같은 이유다.
    """
    src = (_SRC / "components" / "StatusBar.tsx").read_text()
    assert "labelOf" in src, "백엔드 라벨을 안 쓴다"
    # 한글 활동 이름을 직접 적어두면 그게 곧 두 번째 사전이다
    for word in ("'추론'", '"추론"', "'학습'", '"학습"', "'녹화'", '"녹화"'):
        assert word not in src, f"상태바가 활동 이름을 직접 적고 있다: {word}"


def test_the_status_bar_stays_read_only():
    """좁은 줄의 작은 버튼은 오조작이 나고, 정작 눌러야 할 때는 큰 버튼이 필요하다.

    상태바는 보여주기만 한다 — 시작·정지는 각 페이지와 E-stop 이 맡는다.
    """
    src = (_SRC / "components" / "StatusBar.tsx").read_text()
    assert "api.post" not in src, "상태바가 명령을 보낸다"
    assert "<button" not in src, "상태바에 버튼이 생겼다 — 읽기 전용이어야 한다"


def test_the_status_bar_does_not_poll_the_disk_walk():
    """`check_disk_usage()` 는 데이터셋·모델 디렉토리를 **통째로 훑는다.**

    장치 요약과 같은 5초 주기에 태우면 그 폴링 자체가 부하가 된다. 디스크는
    녹화·업로드가 끝났을 때만 다시 읽는다 — 그게 디스크를 실제로 움직이는 일이다.
    """
    src = (_SRC / "components" / "StatusBar.tsx").read_text()
    assert "disk-usage" in src, "디스크를 아예 안 읽는다"
    # `setInterval` 로 도는 것은 장치 요약(별도 훅)뿐이어야 한다
    assert "setInterval" not in src, "상태바가 자체 타이머를 돌린다 — 디스크가 딸려간다"
    assert "record_state" in src, "녹화가 끝나도 디스크 표시가 안 바뀐다"


# ── 깊이 범위 슬라이더 (카메라 설정) ──────────────────────────────────────

def _cameras_page() -> str:
    return (_SRC / "pages" / "CamerasPage.tsx").read_text()


def test_depth_range_commits_on_release_not_on_every_tick():
    """`type=range` 는 **끄는 내내** `onChange` 를 쏜다.

    깊이 범위 한 번은 장치 RPC 고 배타 가드(`require_idle`)까지 탄다 — 틱마다
    보내면 슬라이더 한 번 끄는 데 수십 번이 나간다. 놓을 때 한 번만 보낸다.
    """
    src = _cameras_page()
    assert src.count("onCommit={(v) => setDepthRange") == 2, "놓을 때 보내지 않는다"
    # **한 짝이라도** 드래그로 서버를 부르면 그 슬라이더가 홍수를 낸다.
    # 개수로 본다 — 한쪽만 고쳐도 다른 쪽 문구가 검사를 통과시키기 때문이다.
    assert src.count("onChange={(v) => setDepthDraft") == 2, \
        "드래그가 화면 값이 아니라 서버 호출을 움직인다"


def test_depth_sliders_cannot_be_dragged_past_each_other():
    """`far > near` 는 백엔드 규칙이다 (`depth.py` 가 `ValueError` 를 던진다).

    끌어서 넘길 수 있게 두면 **놓는 순간 거부**당한다 — 막을 수 있는 실수를
    굳이 하게 하고, 그 사이 화면은 잘못된 값을 보여준다.
    """
    src = _cameras_page()
    assert "max={Math.max(0, depthDraft.far_mm - DEPTH_STEP)}" in src, \
        "가까운 쪽 손잡이가 먼 쪽을 넘어갈 수 있다"
    assert "min={depthDraft.near_mm + DEPTH_STEP}" in src, \
        "먼 쪽 손잡이가 가까운 쪽을 밑돌 수 있다"


def test_a_rejected_depth_change_snaps_back_to_the_server_value():
    """거부됐는데 끌던 값이 남으면 **화면은 바뀐 척하고 장치는 안 바뀐다.**

    깊이 범위는 녹화한 데이터의 픽셀값 해석이 걸린 값이라 그 거짓말이 특히 비싸다.
    """
    src = _cameras_page()
    body = src.split("const setDepthRange", 1)[1].split("\n  }", 1)[0]
    assert "setDepthDraft(server)" in body, "거부돼도 끌던 값이 남는다"


def test_the_slider_default_matches_the_daemon_default():
    """화면 기본값이 rsd 와 다르면 **아무도 안 바꾼 카메라의 값을 잘못 말한다.**"""
    import re

    front = _cameras_page().split("const DEPTH_DEFAULT = ", 1)[1].split("\n", 1)[0]
    near = int(re.search(r"near_mm:\s*(\d+)", front).group(1))
    far = int(re.search(r"far_mm:\s*(\d+)", front).group(1))

    depth_py = (Path(__file__).resolve().parents[2] / "rs" / "piper_rs" / "depth.py").read_text()
    assert f"near_mm: int = {near}" in depth_py, f"rsd 기본 near 와 다르다 ({near})"
    assert f"far_mm: int = {far}" in depth_py, f"rsd 기본 far 와 다르다 ({far})"


def test_param_slider_still_streams_when_no_commit_is_given():
    """추론 파라미터는 **끄는 동안 팔이 따라오는 게 요점**이다.

    `onCommit` 을 추가하면서 그쪽 동작이 바뀌면 안 된다 — 선택형이어야 한다.
    """
    src = (_SRC / "components" / "ParamSlider.tsx").read_text()
    assert "onCommit?:" in src, "필수 prop 이 되면 기존 호출부가 전부 깨진다"
    assert "onCommit?.(value)" in src, "없을 때를 안 봐준다"


def test_the_hf_token_name_is_labelled_as_a_token():
    """⚠ **회귀** — `wego-hansu (yeonsei_02)` 를 보고 "저게 뭐냐"는 질문이 나왔다.

    괄호 안의 토큰 이름은 데이터셋이나 조직명처럼 읽힌다. 계정명 옆에 그냥
    붙이지 않고 **무엇인지 밝혀서** 적는다.
    """
    # ⚠ **대시보드에서 설정으로 옮겼다.** 대시보드는 "지금 괜찮은가" 에만 답하는
    #   자리이고 로그인은 상태가 아니라 설정이다. 옮기면서 이 수정이 사라지지
    #   않도록 검사도 따라온다.
    # ⚠ 자리가 두 번 옮겨졌다: 대시보드 배지 → 설정 배지 → **설정의 저장소 탭
    #   패널**. 옮길 때마다 이 수정이 따라와야 한다 — 원래 문구가 아니라 그
    #   **이유**(정체가 안 보인다)가 지켜야 할 것이다.
    src = (_SRC / "components" / "HfAccountPanel.tsx").read_text()
    assert "t('토큰 {token_name}', { token_name: acc.token_name })" in src, "토큰이라고 안 밝힌다"
    assert "` (${acc.token_name})`" not in src, "괄호로만 붙여 정체가 안 보인다"
    settings = (_SRC / "pages" / "SettingsPage.tsx").read_text()
    assert "HfAccountPanel" in settings, "옮겼는데 아무 데도 안 쓰인다"


def test_the_repository_header_is_one_row():
    """⚠ 제목·탭 / 로컬·Hub·새로고침 / 디스크 상자가 **세 줄**로 쌓여 있었다 —
    정작 봐야 할 목록이 그만큼 아래로 밀렸다. 셋 다 "무엇을 어디서 보나" 를
    정하는 것이라 한 줄에 있어도 읽힌다."""
    hub = (_SRC / "pages" / "HubPage.tsx").read_text()
    header = hub.split("<h1", 1)[0][-400:] + hub.split("<h1", 1)[1].split("</div>\n\n", 1)[0]
    assert "flex flex-wrap items-center" in header, "머리줄이 한 줄로 안 붙는다"
    assert "DiskUsageBar compact" in hub, "디스크가 아직 상자다"


def test_the_source_choice_is_shared_between_tabs():
    """⚠ `로컬|Hub` 는 모델·데이터셋 **둘이 공유하는 선택**이다. 각 페이지가 따로
    들고 있으면 탭을 옮길 때마다 `로컬` 로 되돌아간다."""
    hub = (_SRC / "pages" / "HubPage.tsx").read_text()
    assert "tab={source}" in hub, "출처를 자식에게 안 넘긴다"
    for page in ("ModelsPage.tsx", "DatasetsPage.tsx"):
        src = (_SRC / "pages" / page).read_text()
        assert "const tab = tabProp ?? ownTab" in src, f"{page} 가 부모 선택을 무시한다"


def test_refresh_does_not_look_like_a_third_choice():
    """⚠ `로컬|Hub|새로고침` 이 한 묶음에 같은 모양으로 있었다. `로컬`·`Hub` 는
    **고르는 것**이고 `새로고침` 은 **하는 것**인데, 같이 두면 세 번째 선택지처럼
    읽힌다 — 누르면 `Hub` 가 꺼지는 줄 안다.

    선택은 묶음 안의 켜진 칸으로, 동작은 늘 테두리 있는 버튼으로 둔다.
    """
    hub = (_SRC / "pages" / "HubPage.tsx").read_text()
    picker = hub.split("setSource('hub')", 1)[1].split("setRefreshKey", 1)[0]
    assert "</div>" in picker, "새로고침이 아직 선택 묶음 안에 있다"
    assert "w-px bg-neutral-700" in picker, "칸막이가 없다"
    action = hub.split("setRefreshKey((n) => n + 1)", 1)[1][:200]
    assert "className={action}" in action, "동작 버튼 모양이 아니다"
    assert "border border-neutral-600" in hub, "테두리가 항상 있지 않다"


def test_every_menu_page_titles_itself_the_same_way():
    """⚠ **페이지 제목은 한 가지 모양이다** — `text-2xl font-bold` (사용자 요청 2026-09-28:
    "가상환경 페이지가 다른 메뉴들과 달라 통일하자").

    가상환경만 고치면 그건 규칙이 아니라 그 페이지의 사연이 된다(탭 규칙에 같은 말을
    적어 뒀다). 그래서 **등록부에서 메뉴 페이지를 끌어와** 전부 본다 — 새 페이지는
    가만히 있어도 이 규칙에 들어온다.

    ⚠ 아래 두 목록은 **잔고**다. 지운 만큼 규칙이 넓어진다:
    - `PENDING` — 아직 제목이 다른 페이지. 사용자가 지목한 것은 가상환경 하나라 나머지는
      묻고 맞춘다. 하나를 맞추면 **여기서 지워야** 테스트가 통과한다.
    - `NO_TITLE` — h1 이 아예 없는 페이지(머리 모양이 다르다). 제목을 다는 날 규칙이 따라붙는다.
    """
    import re

    TITLE = "text-2xl font-bold"
    # 2026-09-28 에 넷을 맞춰 잔고를 비웠다. 다시 채우지 않는다 —
    # 새 페이지가 여기 들어오면 그건 제목을 고치라는 뜻이지 목록을 늘리라는 뜻이 아니다.
    PENDING: set[str] = set()
    # 대시보드는 카드 격자라 제목 자리가 없고, 비전·판단은 h2 로 연다. 둘 다
    # 제목을 다는 것은 클래스 한 줄이 아니라 **머리를 새로 짜는** 일이라 남겨 둔다.
    NO_TITLE = {"DashboardPage", "VisionPage"}

    reg = (_SRC / "config" / "pages.ts").read_text()
    body = reg.split("export const pages: PageEntry[] = [", 1)[1]
    menu = [m.group(1) for e in re.findall(r"\{[^{}]*?\}", body, re.S) if "nav: true" in e
            for m in [re.search(r"component:\s*(\w+)", e)] if m]
    assert len(menu) > 10, "등록부에서 메뉴 페이지를 못 읽었다 — 목록 모양이 바뀌었나"

    seen_no_title, wrong = set(), set()
    for comp in menu:
        src = (_SRC / "pages" / f"{comp}.tsx").read_text()
        m = re.search(r'<h1 className="([^"]*)"', src)
        if m is None:
            seen_no_title.add(comp)
        elif m.group(1) != TITLE:
            wrong.add(comp)

    assert "ScenePage" not in wrong and "ScenePage" not in seen_no_title, \
        "가상환경 페이지가 다시 달라졌다"
    assert wrong == PENDING, (
        f"제목 모양이 다른 페이지가 바뀌었다: 지금 {sorted(wrong)}, 적어 둔 잔고 {sorted(PENDING)} "
        "— 맞췄으면 PENDING 에서 지우고, 새로 어긋났으면 제목을 고쳐라")
    assert seen_no_title == NO_TITLE, f"h1 없는 페이지가 바뀌었다: {sorted(seen_no_title)}"


def test_the_scene_page_uses_the_same_card_and_accent_as_the_rest():
    """⚠ 가상환경 편집기만 **배경 없는 테두리 카드**를 썼다(앱 전체는 `bg-neutral-900`
    위에 얹는다: 실측 152곳) 그리고 파랑이 한 단 어두웠다(`blue-700` 7곳 vs
    `blue-600` 84곳). 화면이 "다른 프로그램" 처럼 보이던 실체가 이 둘이다.
    """
    import re

    src = (_SRC / "pages" / "ScenePage.tsx").read_text()
    assert "bg-blue-700" not in src and "bg-blue-800" not in src, \
        "앱의 주요 버튼 파랑은 blue-600/500 이다"
    assert 'className="rounded border border-neutral-700 p-3' not in src, \
        "배경 없는 카드가 남아 있다"
    # 집 카드: `rounded-lg border border-neutral-700 bg-neutral-800 p-4` (실측 50곳)
    assert src.count("rounded-lg border border-neutral-700 bg-neutral-800 p-4") >= 3, \
        "섹션 카드가 다른 페이지와 같은 모양이 아니다"

    # ⚠ **카드를 앱 셸과 같은 색으로 칠하면 안 칠한 것과 같다.** 처음 고칠 때 카드에
    #   `bg-neutral-900` 을 줬는데 셸이 바로 그 색이라 화면은 그대로였다 — 사용자가
    #   "아직도 배경이 없다"고 했다. 색을 세는 것으로는 못 잡고, **둘을 견줘야** 잡힌다.
    # 물체는 한 줄에 하나씩이 아니라 **흘러야** 한다 — 이름은 짧은데 한 줄씩 쓰면
    # 물체 열 개짜리 가상환경에서 목록만 화면을 다 먹는다 (사용자 요청 2026-09-28).
    objects = src.split("{spec?.objects.map((o) =>", 1)[0].rsplit("<ul", 1)[1]
    assert "flex flex-wrap" in objects, "물체 목록이 아직 한 줄에 하나씩이다"
    assert "w-full" not in objects, "칩이 줄을 통째로 먹는다"

    shell = re.search(r"bg-(neutral-\d+)", (_SRC / "components" / "Layout.tsx").read_text())
    assert shell, "레이아웃 셸의 배경색을 못 찾았다"
    assert f"bg-{shell.group(1)} p-4" not in src, \
        f"카드가 앱 셸과 같은 색이다(bg-{shell.group(1)}) — 보이지 않는다"


def test_the_control_panel_is_a_bare_window_with_nothing_but_its_own_buttons():
    """조작판은 화면을 누르는 모델이 쓴다 (feature/llm-direct-control.md §4-4). 앱 틀이 있으면 다른 페이지로
    새고, 모달·사라지는 알림은 못 보고, 누르고 있기·글자 입력은 못 한다. 실물의 [허락]을 두면 스스로 누른다."""
    from conftest import code_only

    e = next(x for x in _entries() if x["path"] == "/pilot")
    assert e.get("standalone") and not e.get("nav")
    page = code_only((_SRC / "pages" / "PilotPage.tsx").read_text())
    assert "<EStopButton" in page, "이 창에는 상태바가 없다 — E-stop 과 heartbeat 가 같이 사라진다"
    for stray in ("confirm(", "Modal", "useSystemMessage", "onMouseDown", "onPointerDown", "onKeyDown", "<input", "<Link",
                  "/leader/goal/arm"):
        assert stray not in page, f"조작판에 {stray} 가 있다"
    assert "/stream" not in page, "MJPEG 스트림은 브라우저 연결을 붙잡고, 멎어도 모른다 — 스냅샷을 이어 받는다"
