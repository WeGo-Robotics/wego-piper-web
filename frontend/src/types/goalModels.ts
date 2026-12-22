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
