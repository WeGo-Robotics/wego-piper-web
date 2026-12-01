import { useEffect, useState } from 'react'
import { api } from '../services/api'
import { useT } from '../i18n'

type StartPose = {
  record: { episodes: number; spread: number; dataset?: string } | null
  pose: Record<string, number> | null
  note: string
}

/**
 * 초기 자세로 이동하고 추론 시작 — 체크포인트에 남은 값을 보여 주고 켜고 끈다
 * (feature/start-pose.md). 값은 데이터에서 재므로 여기서 고치지 않는다.
 */
export default function StartPoseToggle({ id, bimanual, checked, onChange }: {
  id: string
  bimanual: boolean
  checked: boolean
  onChange: (v: boolean) => void
}) {
  const t = useT()
  const [data, setData] = useState<StartPose | null>(null)

  useEffect(() => {
    setData(null)
    if (!id) return
    let live = true
    api.get<StartPose>(`/models/${id}/start-pose?bimanual=${bimanual}`)
      .then((r) => { if (live) setData(r) })
      .catch(() => { if (live) setData(null) })
    return () => { live = false }
  }, [id, bimanual])

  const pose = data?.pose
  return (
    <div className="space-y-1">
      <label className="flex items-center gap-1.5 text-xs cursor-pointer">
        <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)}
          className="accent-blue-500" />
        <span className="text-neutral-400">{t('기록된 초기 자세로 이동하고 시작')}</span>
      </label>
      {pose && (
        <p className="text-[11px] text-neutral-500 break-words">
          {(bimanual ? ['left_', 'right_'] : ['']).map((p) => (
            <span key={p} className="block font-mono">
              {p ? `${p === 'left_' ? 'L' : 'R'}: ` : ''}
              {[1, 2, 3, 4, 5, 6].map((i) => pose[`${p}joint${i}.pos`].toFixed(0)).join(' · ')}
              {' · '}{t('그리퍼 {v}', { v: pose[`${p}gripper.pos`].toFixed(0) })}
            </span>
          ))}
          {t('에피소드 {n}개의 시작 자세에서 잰 값', { n: data?.record?.episodes ?? 0 })}
        </p>
      )}
      {data && !pose && (
        <p className={`text-[11px] ${data.note ? 'text-amber-400' : 'text-neutral-500'}`}>
          {data.note ? t(data.note) : t('기록된 초기 자세가 없습니다 — 기본 파킹 자세에서 시작합니다')}
        </p>
      )}
    </div>
  )
}
