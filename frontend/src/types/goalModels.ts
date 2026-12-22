/** 길 모델 기록 — 백엔드 `services/goal_models.py` 의 짝 (feature/ai-ik-solver.md §5-6). */

export type GoalStage = 'baking' | 'failed' | 'unfit' | 'review' | 'active' | 'retired'

/** 남긴 이동으로 잰 것. 배열은 [길 모델, 관절 직선] */
export type PathScore = {
  n: number
  demo: number
  ok: number
  end_mm: number
  ms: [number, number]
  sec: [number, number]
  wrist_mm?: [number, number]
  tip_mm?: [number, number]
}
export type PathScores = { in_demo: PathScore; across: PathScore }

export type GoalModelRow = {
  id: string
  name: string
  created: number | null
  /** 릴리스에 실려 온 것만 — 구운 날짜 */
  baked?: string
  stage: GoalStage
  datasets: number
  checks_done: number
  checks_total: number
  /** 지금 팔에 못 쓰는 까닭. 쓸 수 있으면 빈 문자열 */
  unusable: string
  path: PathScores | null
  progress?: { stage: string; ratio: number }
}

export type GoalModelList = {
  items: GoalModelRow[]
  current: string
  /** 실제로 쓰는 것 — 고른 것을 못 쓰게 되면 기본이다 */
  using: string
  shipped_changed: boolean
}

export type GoalModelDetail = GoalModelRow & {
  memo: string
  sets: { id: string; frames?: number; episodes?: number }[]
  excluded: string[]
  held: string[]
  checks: { key: string; label: string; auto: boolean; at: number | null }[]
  criteria: { label: string; limit: string; value: string; ok: boolean }[]
  activity: { at: number; text: string; detail: string }[]
  error: string
  files: { name: string; bytes: number }[]
  result: {
    at: number
    seconds: number
    frames: number
    episodes: number
    prior: { n: number; ok: number; same: number; iters_p50: number; iters_p95: number; ms_p95: number }
    path: PathScores
  } | null
}

export type BakeDataset = {
  id: string
  frames: number
  episodes: number
  created: string | null
  /** 있으면 처음부터 꺼 두는 까닭 */
  skip: string
}

export type CurvePoint = { stage: 'prior' | 'path'; what: 'trial' | 'ship'; step: number; loss: number }

export const DEFAULT_ID = 'default'

// ── 시험 창 ──

export type FrameRef = { dataset: string; episode: number; frame: number; side: string }
/** 말단(link6) 자세. mm · 도, 팔 기준 */
export type GoalPose = { x: number; y: number; z: number; rx: number; ry: number; rz: number }
export type TrialStart = { kind: 'park' } | { kind: 'arm'; arm: string } | { kind: 'frame'; frame: FrameRef }
export type TrialTarget = { kind: 'pose'; pose: GoalPose } | { kind: 'frame'; frame: FrameRef }

export type TrialCase = { start: FrameRef; target: FrameRef; inside: boolean; note?: string }
export type TrialCases = { compare: TrialCase[]; fallbacks: TrialCase[]; tried: number }

/** 마디 여섯의 자리 (mm). 마지막이 집게 끝 */
export type Stick = [number, number, number][]
export type TrialPath = {
  key: 'model' | 'using' | 'joint' | 'demo'
  model?: string
  ok: boolean
  /** 실제로 쓴 길 — 길 모델(demo) · 관절 직선(joint). 시연에는 없다 */
  via?: 'demo' | 'joint'
  note?: string
  reason?: string
  seconds: number
  land_deg?: number
  end_mm?: number
  end_deg?: number
  sticks: Stick[]
}
export type TrialPlan = {
  start: GoalPose
  target: GoalPose
  paths: TrialPath[]
  /** 가장 가까운 시연 자세까지의 거리 (mm 상당). 둘 다 known 안이어야 길 모델을 쓴다 */
  familiar: { start: number; target: number }
  known: number
}

type TrialCounts = {
  via?: 'demo' | 'joint'
  off_deg?: number | null
  /** 걷다가 닿은 물체 */
  hits?: string[]
  rounds?: number
  done?: number
  put?: number
  touched?: number
  moves?: number
  by_model?: number
}
export type SimStatus = TrialCounts & {
  running: boolean
  kind: '' | 'walk' | 'pick'
  model: string
  phase: string
  error: string
  /** 켜지면 sticks 가 재는 길에서 간 자리 전부다. 아니면 지금 자세 하나 */
  tracing: boolean
  sticks: Stick[]
}
export type TrialRow = TrialCounts & { at: number; kind: 'walk' | 'pick'; seconds: number; stopped: boolean; error: string }
export type TrialHistory = { items: TrialRow[]; rounds: number; put: number; touched: number }
