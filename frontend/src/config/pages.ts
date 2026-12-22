import { lazy } from 'react'
import type { ComponentType } from 'react'
import DashboardPage from '../pages/DashboardPage'
import RobotsPage from '../pages/RobotsPage'
import CamerasPage from '../pages/CamerasPage'
import RecordingPage from '../pages/RecordingPage'
import InferencePage from '../pages/InferencePage'
import ModelsPage from '../pages/ModelsPage'
import DatasetsPage from '../pages/DatasetsPage'
import TrainingPage from '../pages/TrainingPage'
import CloudPage from '../pages/CloudPage'
import HubPage from '../pages/HubPage'
import PolicyServerPage from '../pages/PolicyServerPage'
import VisionPage from '../pages/VisionPage'
import DetectorDemoPage from '../pages/DetectorDemoPage'
import PluginsPage from '../pages/PluginsPage'
import PluginDetailPage from '../pages/PluginDetailPage'
import DirectControlPage from '../pages/DirectControlPage'
import PilotPage from '../pages/PilotPage'
import DetectorTrainPage from '../pages/DetectorTrainPage'
import EncoderProbePage from '../pages/EncoderProbePage'
import LogsPage from '../pages/LogsPage'
import SettingsPage from '../pages/SettingsPage'
import ScenePage from '../pages/ScenePage'
import GoalModelsPage from '../pages/GoalModelsPage'
import GoalModelNewPage from '../pages/GoalModelNewPage'
import { msg } from '../i18n'

// 추론 분석은 Plotly를 포함하므로 lazy 로드해 메인 번들에서 코드 분리
const DebugLogsPage = lazy(() => import('../pages/DebugLogsPage'))
// 에피소드 뷰어도 같은 이유 (신호 그래프 = Plotly)
const EpisodesPage = lazy(() => import('../pages/EpisodesPage'))
// 길 모델 기록도 같은 이유 (손실 곡선 = Plotly)
const GoalModelPage = lazy(() => import('../pages/GoalModelPage'))
// 조종 창 — 별도 브라우저 창(window.open)으로만 연다. 사이드바엔 없다 (feature/web-leader.md §5)
const TeleopWindowPage = lazy(() => import('../pages/TeleopWindowPage'))
const ScenarioGuidePage = lazy(() => import('../pages/ScenarioGuidePage'))

/**
 * 사이드바 묶음. **순서가 곧 화면 순서다** — 정렬 규칙을 따로 두지 않는다.
 *
 * 플랫폼 별로 나눈다: 하드웨어(장치) → LeRobot(모방학습 본선) → 객체 검출(인식)
 * → 통합(플랫폼을 엮는 파이프라인: 검출→LLM→VLA) → 시스템.
 *
 * ⚠ **화면에 특정 검출 모델의 이름을 쓰지 않는다.** 지금 구현이 무엇이든
 * 갈아끼울 수 있어야 하고, 라이선스가 그 교체를 강제할 수도 있다.
 * 묶음 **안**에서는 여전히 작업 흐름 순서다 (수집하고 → 학습하고 → 돌린다).
 */
export const PAGE_GROUPS = ['장치', 'LeRobot', '객체 검출', '통합', '시스템'] as const
export type PageGroup = (typeof PAGE_GROUPS)[number]

export type PageEntry = {
  /** 라우트 경로. '/'는 인덱스 라우트 */
  path: string
  /** 내비게이션 링크 / 대시보드 카드 제목 */
  label: string
  /** 대시보드 카드 설명 (card: true일 때만 사용) */
  description?: string
  component: ComponentType
  /** 내비게이션에 노출 */
  nav?: boolean
  /** 사이드바에서 어느 묶음에 들어가나. 없으면 묶음 밖(맨 위) */
  group?: PageGroup
  /** 사이드바를 접었을 때 이것만 보인다 */
  icon?: string
  /** 대시보드 카드로 노출 */
  card?: boolean
  /** 새 탭으로 열기 (Layout 밖 전체화면 페이지 등) */
  external?: boolean
  /** Layout(내비/E-stop) 밖에서 단독 렌더 */
  standalone?: boolean
}

/**
 * 페이지 정의 단일 소스.
 * 페이지를 추가하려면 컴포넌트를 import하고 아래 리스트에 한 줄 추가하면 된다.
 * 라우트 등록(main.tsx), 내비게이션(Sidebar.tsx), 대시보드 카드(DashboardPage.tsx)가
 * 모두 이 리스트에서 파생된다. 리스트 순서가 곧 내비/카드 노출 순서다.
 *
 * ⚠ **사이드바가 자기 목록을 갖게 하면 안 된다.** 그러면 페이지 추가가 다시 두 곳
 * 수정이 되고 이 파일이 존재하는 이유가 사라진다 (feature/layout-redesign.md §3).
 */
export const pages: PageEntry[] = [
  { path: '/', label: msg('대시보드'), component: DashboardPage, nav: true, icon: '🏠' },

  // ── 장치 ──
  {
    path: '/robots',
    label: msg('로봇'),
    description: msg('CAN 포트 스캔, 팔 연결, 역할 지정'),
    component: RobotsPage,
    nav: true,
    group: msg('장치'),
    icon: '🦾',
    card: true,
  },
  {
    path: '/cameras',
    label: msg('카메라'),
    description: msg('카메라 스캔, 연결, 설정, 프리뷰'),
    component: CamerasPage,
    nav: true,
    group: msg('장치'),
    icon: '📷',
    card: true,
  },
  {
    path: '/scene',
    label: msg('가상환경'),
    description: msg('테이블 위 사물 편집 — 만들고 올리고 불러온다'),
    component: ScenePage,
    nav: true,
    group: msg('장치'),
    icon: '🧱',
    card: true,
  },
  // 팔이 먼 목표까지 가는 길 (feature/ai-ik-solver.md §5-6). 과제마다 배우는 정책이 아니라 팔 하나에 하나라 장치 묶음이다
  {
    path: '/goal-models',
    label: msg('길 모델'),
    description: msg('팔이 가는 길을 시연에서 배우고, 확인하고, 바꿔 쓴다'),
    component: GoalModelsPage,
    nav: true,
    group: msg('장치'),
    icon: '🧭',
    card: true,
  },
  { path: '/goal-models/new', label: msg('길 모델 새로 굽기'), component: GoalModelNewPage, nav: false },
  { path: '/goal-models/:id', label: msg('길 모델'), component: GoalModelPage, nav: false },

  // ── LeRobot (모방학습 본선: 수집 → 학습 → 실행) ──
  { path: '/recording', label: msg('수집'), component: RecordingPage, nav: true, group: 'LeRobot', icon: '⏺' },
  // ⚠ `데이터셋`·`모델` 은 이제 내비에 없다. `저장소` 화면이 **같은 컴포넌트**를
  //   탭으로 그리므로 메뉴에 같은 화면이 두 번 있었다.
  //   경로는 남긴다 — 북마크나 링크가 있으면 열려야 한다.
  //   ⚠ 예전에는 반대 문제였다: 상단 가로바에 자리가 없어 `card` 만 달았고,
  //     그때는 **대시보드 카드가 유일한 입구**였다(feature/layout-redesign.md §1).
  //     지금은 `저장소` 가 그 입구다 — 입구가 없어지지 않았는지 테스트가 본다.
  { path: '/datasets', label: msg('데이터셋'), component: DatasetsPage, group: 'LeRobot', icon: '🗂' },
  {
    path: '/episodes',
    label: msg('에피소드'),
    description: msg('에피소드 재생·신호·페이즈 열람'),
    component: EpisodesPage,
    nav: true,
    group: 'LeRobot',
    icon: '🎬',
    card: true,
  },
  { path: '/training', label: msg('학습'), component: TrainingPage, nav: true, group: 'LeRobot', icon: '📈' },
  // 학습 바로 뒤가 자리다 — 로컬 GPU 로 모자랄 때 그 다음에 보는 화면이다.
  // ⚠ 자격증명은 여기가 아니라 설정 → 클라우드 다 (feature/vast-training.md §9-1).
  { path: '/cloud', label: msg('클라우드 GPU'), component: CloudPage, nav: true, group: 'LeRobot', icon: '☁️' },
  // ⚠ `모델` 항목을 없앴다. `저장소` 의 `모델` 탭이 **같은 컴포넌트**를 그리고
  //   있어서 메뉴에 같은 화면이 두 번 있었다. 경로는 남겨 둔다 — 다른 화면이
  //   `/models` 로 링크하거나 북마크가 있을 수 있고, 열면 그대로 동작한다.
  { path: '/models', label: msg('모델'), component: ModelsPage, group: 'LeRobot', icon: '🧠' },
  { path: '/encoder', label: msg('엔코더'), component: EncoderProbePage, nav: true, group: 'LeRobot', icon: '🔬' },
  {
    path: '/inference',
    label: msg('추론'),
    description: msg('모델 배포, 실시간 파라미터 튜닝, 평가'),
    component: InferencePage,
    nav: true,
    group: 'LeRobot',
    icon: '▶',
    card: true,
  },
  // 추론 런의 사후 분석(프레임·관절 궤적·액션 청크·필터 시뮬). 런은 추론에서 "디버그 모드"를
  // 켜야 생기니 추론 바로 옆이 자리다. 예전엔 시스템 묶음의 "디버그"로 새 창(standalone)에
  // 떴는데, 로그 페이지와 이름이 겹치고 앱 밖으로 나가 흐름이 끊겼다(사용자 지적 2026).
  // 경로 `/debug` 는 남긴다 — API(`/api/debug/*`)와 북마크가 그 이름이다.
  { path: '/debug', label: msg('추론 분석'), component: DebugLogsPage, nav: true, group: 'LeRobot', icon: '📊' },
  { path: '/policy-server', label: msg('정책서버'), component: PolicyServerPage, nav: true, group: 'LeRobot', icon: '🛰' },
  // 로컬 + HuggingFace Hub 를 한 화면에서 본다. 모델·데이터셋 탭이 여기 있다.
  { path: '/hub', label: msg('저장소'), component: HubPage, nav: true, group: 'LeRobot', icon: '☁' },

  // ── 객체 검출 (인식: 데모 → 커스텀 학습) ──
  {
    path: '/detector',
    label: msg('검출 데모'),
    description: msg('시연용 대형 검출 뷰'),
    component: DetectorDemoPage,
    nav: true,
    group: msg('객체 검출'),
    icon: '🎯',
  },
  {
    path: '/detector-train',
    label: msg('검출 학습'),
    description: msg('이미지 캡처·라벨링·커스텀 가중치 학습'),
    component: DetectorTrainPage,
    nav: true,
    group: msg('객체 검출'),
    icon: '🏷',
    card: true,
  },

  // ── 통합 (플랫폼을 엮는 파이프라인 — 객체 검출 → LLM 판단 → VLA 실행) ──
  {
    path: '/vision',
    label: msg('비전·판단'),
    description: msg('객체 검출·LLM 판단 테스트 (분리수거 파이프라인)'),
    component: VisionPage,
    nav: true,
    group: msg('통합'),
    icon: '👁',
    card: true,
  },

  // 에이전트가 팔을 직접 움직이는 것을 지켜본다 (feature/llm-direct-control.md §4-6). 조종하는 화면이 아니다
  {
    path: '/direct',
    label: msg('직접 조종'),
    description: msg('외부 에이전트가 팔을 움직이는 것을 지켜보고 세운다'),
    component: DirectControlPage,
    nav: true,
    group: msg('통합'),
    icon: '🕹',
    card: true,
  },

  // 플러그인 — 폴더 하나로 얹는 사용자 파이썬 (feature/plugins.md §8-1). 목록 하나 + 플러그인별 상세
  {
    path: '/plugins',
    label: msg('플러그인'),
    description: msg('카메라·검출·추론을 엮는 파이썬 플러그인을 켜고 끈다'),
    component: PluginsPage,
    nav: true,
    group: msg('통합'),
    icon: '🧩',
    card: true,
  },
  { path: '/plugins/:name', label: msg('플러그인'), component: PluginDetailPage, nav: false },

  // ── 시스템 ──
  { path: '/logs', label: msg('로그'), component: LogsPage, nav: true, group: msg('시스템'), icon: '📄' },
  { path: '/settings', label: msg('설정'), component: SettingsPage, nav: true, group: msg('시스템'), icon: '⚙' },
  { path: '/teleop', label: msg('조종 창'), component: TeleopWindowPage, nav: false, standalone: true },
  // 조작판 — 화면을 누르는 모델이 쓰는 창이라 앱 틀이 없다 (feature/llm-direct-control.md §4-4)
  { path: '/pilot', label: msg('조작판'), component: PilotPage, nav: false, standalone: true },
  { path: '/scenario-guide', label: msg('시나리오 안내 창'), component: ScenarioGuidePage, nav: false, standalone: true },
]

export const navPages = pages.filter((p) => p.nav)
export const cardPages = pages.filter((p) => p.card)
export const layoutPages = pages.filter((p) => !p.standalone)
export const standalonePages = pages.filter((p) => p.standalone)

/** 묶음 밖 항목(대시보드) — 사이드바 맨 위에 따로 놓는다. */
export const ungroupedNavPages = navPages.filter((p) => !p.group)

/**
 * `[묶음, 그 묶음의 페이지들]` — 사이드바가 그대로 그린다.
 *
 * 비어 있는 묶음은 내보내지 않는다. 그래야 `PAGE_GROUPS` 에 이름을 미리
 * 적어두고 페이지는 나중에 붙여도 빈 제목이 안 뜬다.
 */
export const navGroups: [PageGroup, PageEntry[]][] = PAGE_GROUPS
  .map((g) => [g, navPages.filter((p) => p.group === g)] as [PageGroup, PageEntry[]])
  .filter(([, items]) => items.length > 0)
