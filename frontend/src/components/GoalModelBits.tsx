import { msg, useT } from '../i18n'
import { DEFAULT_ID, type GoalModelRow, type GoalStage } from '../types/goalModels'

const STAGES: Record<GoalStage, { label: string; cls: string }> = {
  baking: { label: msg('굽는 중'), cls: 'bg-blue-900/60 text-blue-200' },
  failed: { label: msg('실패'), cls: 'bg-red-900/60 text-red-200' },
  unfit: { label: msg('검증 못 넘음'), cls: 'bg-red-900/60 text-red-200' },
  review: { label: msg('사람 확인'), cls: 'bg-amber-900/60 text-amber-200' },
  active: { label: msg('쓰는 중'), cls: 'bg-green-900/60 text-green-200' },
  retired: { label: msg('물림'), cls: 'bg-neutral-700 text-neutral-300' },
}

const BAKE_STEPS: Record<string, string> = { prior: msg('먼 목표 풀이'), path: msg('길'), check: msg('검증') }

export function StageChip({ row }: { row: Pick<GoalModelRow, 'stage' | 'progress' | 'checks_done' | 'checks_total' | 'unusable'> }) {
  const t = useT()
  const s = STAGES[row.stage]
  return (
    <span className="inline-flex items-center gap-1.5">
      <span className={`whitespace-nowrap rounded px-2 py-0.5 text-xs ${s.cls}`}>
        {t(s.label)}
        {row.stage === 'baking' && row.progress && ` ${Math.round(row.progress.ratio * 100)}%`}
        {row.stage === 'review' && ` ${row.checks_done}/${row.checks_total}`}
      </span>
      {row.unusable && <span className="whitespace-nowrap rounded bg-red-900/60 px-2 py-0.5 text-xs text-red-200" title={t(row.unusable)}>{t('낡음')}</span>}
    </span>
  )
}

export function BakeProgress({ progress }: { progress: NonNullable<GoalModelRow['progress']> }) {
  const t = useT()
  const pct = Math.round(progress.ratio * 100)
  return (
    <div className="space-y-1">
      <div className="h-1.5 overflow-hidden rounded bg-neutral-700">
        <div className="h-full bg-blue-500 transition-all" style={{ width: `${pct}%` }} />
      </div>
      <p className="text-xs text-neutral-400">{t(BAKE_STEPS[progress.stage] ?? progress.stage)} · {pct}%</p>
    </div>
  )
}

/** 번호는 기계마다 따로 센다. 릴리스에 실려 온 것은 번호가 없다 */
export function useModelId() {
  const t = useT()
  return (id: string) => (id === DEFAULT_ID ? t('기본') : id)
}

export const pct = (v: number) => `${(100 * v).toFixed(1)}%`
