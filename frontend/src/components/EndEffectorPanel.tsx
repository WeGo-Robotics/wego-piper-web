import { useCallback, useEffect, useState } from 'react'
import { api } from '../services/api'
import { useT } from '../i18n'

/**
 * 팔 끝에 무엇이 달렸나 — PIPER 그리퍼(기본) 또는 **외부 그리퍼** (feature/pika.md §6).
 *
 * 외부 그리퍼는 장치 확장이 쥐고, 팔을 쥔 데몬(robotd·simd)이 팔의 그리퍼 자리에 잇는다 — 녹화·추론·조그는
 * 아무것도 모른다. 여기서 정하는 것은 셋이다: 어느 그리퍼인가, 100 이 몇 mm 인가, 집게 중심이 손목에서 어디인가.
 *
 * ⚠ 셋 다 움직이는 중에 바꾸면 위험하다(눈금이 바뀌고 바닥 필터의 길이가 바뀐다). 막는 것은 백엔드고, 여기는 그
 *   이유를 그대로 보여 준다. 치수의 초기값은 확장이 준다 — 이 화면에 특정 장치의 숫자는 없다.
 */
type State = {
  opening_mm: number; max_mm: number | null; voltage: number | null
  enabled: boolean; powered: boolean; error: boolean; halted: boolean; code: number
}
type Config = { kind: 'external'; grip: string; stroke_mm: number; tcp_mm: [number, number, number] }
type Status = { stale: boolean; age_s: number | null; state: State | null; goal_mm: number | null; estopped: boolean }
type EE = { iface: string; config: Config | null; status: Status | null }
type Grip = {
  id: string; extension: string | null; used_by: string | null; age_s: number | null; state: State | null
  defaults: { stroke_mm: number; tcp_mm: [number, number, number] } | null
}
type Draft = { grip: string; stroke: string; x: string; y: string; z: string }

const POLL_MS = 1000
const field = 'w-20 rounded border border-neutral-700 bg-neutral-800 px-2 py-1 text-right font-mono text-xs '
  + 'text-neutral-100 focus:border-blue-500 focus:outline-none'

const draftOf = (c: Config | null): Draft | null => c && {
  grip: c.grip, stroke: String(c.stroke_mm),
  x: String(c.tcp_mm[0]), y: String(c.tcp_mm[1]), z: String(c.tcp_mm[2]),
}

/** 확장이 죽으면 세그먼트가 남는다 — 있는 것이 아니라 **지금 말하고 있는 것**을 본다 */
const speaking = (g: Grip) => !!g.state && g.age_s != null && g.age_s < 2

/** 부모가 `config` 를 알아야 한다 — 외부 그리퍼면 PIPER 그리퍼 설정(행정)을 감춘다 */
export default function EndEffectorPanel({ iface, role, onExternal }: {
  iface: string; role?: string; onExternal: (external: boolean) => void
}) {
  const t = useT()
  const [ee, setEe] = useState<EE | null>(null)
  const [grips, setGrips] = useState<Grip[]>([])
  const [draft, setDraft] = useState<Draft | null>(null)
  // 못 읽으면(SO-101·옛 데몬·리더) 안 그린다 — 다른 그리퍼 설정과 같은 규칙
  const [unsupported, setUnsupported] = useState(false)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const hidden = !iface || role === 'leader'

  const load = useCallback(async (first: boolean) => {
    try {
      const r = await api.get<EE>(`/robots/end-effector?iface=${encodeURIComponent(iface)}`)
      setEe(r)
      onExternal(!!r.config)
      if (first) setDraft(draftOf(r.config))
    } catch { if (first) setUnsupported(true) }
  }, [iface, onExternal])

  useEffect(() => {
    setEe(null); setDraft(null); setErr(''); setUnsupported(false); setGrips([])
    if (hidden) { onExternal(false); return }
    void load(true)
  }, [hidden, load, onExternal])

  // 외부 그리퍼가 달렸거나 고르는 중일 때만 계속 읽는다
  const live = !!ee?.config || !!draft
  useEffect(() => {
    if (hidden || unsupported || !live) return
    let on = true
    const tick = async () => {
      await load(false)
      try {
        const r = await api.get<{ grips: Grip[] }>('/robots/grips')
        if (on) setGrips(r.grips)
      } catch { /* 다음 틱에 */ }
      if (on) timer = window.setTimeout(tick, POLL_MS)
    }
    let timer = window.setTimeout(tick, 0)
    return () => { on = false; window.clearTimeout(timer) }
  }, [hidden, unsupported, live, load])

  const pick = (id: string) => {
    const g = grips.find((x) => x.id === id)
    setErr('')
    setDraft((d) => {
      const stroke = g?.defaults?.stroke_mm ?? g?.state?.max_mm
      const tcp = g?.defaults?.tcp_mm
      return {
        grip: id,
        stroke: stroke != null ? String(stroke) : d?.stroke ?? '',
        x: tcp ? String(tcp[0]) : d?.x || '0', y: tcp ? String(tcp[1]) : d?.y || '0', z: tcp ? String(tcp[2]) : d?.z ?? '',
      }
    })
  }

  const save = (body: Record<string, unknown>) => {
    if (busy) return
    setBusy(true); setErr('')
    api.put<EE>('/robots/end-effector', { iface, ...body })
      .then((r) => { setEe(r); setDraft(draftOf(r.config)); onExternal(!!r.config) })
      .catch((x) => setErr(x instanceof Error ? x.message : t('끝단 설정을 바꾸지 못했습니다')))
      .finally(() => setBusy(false))
  }

  if (hidden || unsupported || !ee) return null
  const num = (s: string) => (s.trim() === '' ? NaN : Number(s))
  const vals = draft && [draft.stroke, draft.x, draft.y, draft.z].map(num)
  const valid = !!draft?.grip && !!vals && vals.every((v) => Number.isFinite(v))
  const cfg = ee.config
  const same = !!cfg && !!draft && !!vals && draft.grip === cfg.grip && vals[0] === cfg.stroke_mm
    && vals[1] === cfg.tcp_mm[0] && vals[2] === cfg.tcp_mm[1] && vals[3] === cfg.tcp_mm[2]
  const set = (k: keyof Draft) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setDraft((d) => d && { ...d, [k]: e.target.value })
  const st = ee.status

  return (
    <div className="space-y-1">
      <div className="flex items-center gap-2 text-xs">
        <span className="w-40 shrink-0 text-neutral-400">{t('그리퍼')}</span>
        <div className="inline-flex overflow-hidden rounded border border-neutral-700">
          <button disabled={busy} onClick={() => { if (cfg) save({ grip: null }); else { setDraft(null); setErr('') } }}
            className={`px-3 py-1 text-xs disabled:opacity-50 ${!draft ? 'bg-blue-600 text-white'
              : 'bg-neutral-800 text-neutral-300 hover:bg-neutral-700'}`}>
            {t('PIPER 그리퍼')}
          </button>
          <button disabled={busy} onClick={() => { if (!draft) setDraft({ grip: '', stroke: '', x: '0', y: '0', z: '' }) }}
            className={`px-3 py-1 text-xs disabled:opacity-50 ${draft ? 'bg-blue-600 text-white'
              : 'bg-neutral-800 text-neutral-300 hover:bg-neutral-700'}`}>
            {t('외부 그리퍼')}
          </button>
        </div>
      </div>

      {draft && (
        <div className="space-y-2 rounded border border-neutral-800 p-2">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="w-32 shrink-0 text-neutral-400">{t('어느 그리퍼')}</span>
            <select value={draft.grip} onChange={(e) => pick(e.target.value)}
              className="min-w-0 flex-1 rounded border border-neutral-700 bg-neutral-800 px-2 py-1 text-xs text-neutral-100">
              <option value="">{grips.length ? t('고르세요') : t('보이는 외부 그리퍼가 없습니다')}</option>
              {grips.map((g) => (
                <option key={g.id} value={g.id} disabled={!!g.used_by && g.used_by !== iface}>
                  {g.id}
                  {g.extension ? ` · ${g.extension}` : ''}
                  {g.used_by && g.used_by !== iface ? ` · ${t('{arm} 에 달려 있음', { arm: g.used_by })}`
                    : speaking(g) ? '' : ` · ${t('상태 없음')}`}
                </option>
              ))}
            </select>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="w-32 shrink-0 text-neutral-400">{t('행정 (100 = mm)')}</span>
            <input inputMode="decimal" value={draft.stroke} onChange={set('stroke')} className={field}
              aria-label={t('행정 (100 = mm)')} />
          </div>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="w-32 shrink-0 text-neutral-400">{t('집게 중심 x·y·z (mm)')}</span>
            {(['x', 'y', 'z'] as const).map((k) => (
              <input key={k} inputMode="decimal" value={draft[k]} onChange={set(k)} className={field}
                aria-label={t('집게 중심 {axis} (mm)', { axis: k })} />
            ))}
          </div>
          <p className="text-[11px] text-neutral-500">
            {t('집게 중심은 손목 플랜지에서 잽니다 — z 가 앞, y 가 손가락이 벌어지는 쪽. 바닥 필터와 자세 조종이 이 길이를 봅니다.')}
          </p>
          <p className="text-[11px] text-neutral-500">
            {t('행정이 다른 그리퍼로 수집한 데이터·정책은 같은 값이 다른 폭이 됩니다.')}
          </p>
          <div className="flex items-center gap-2">
            <button disabled={!valid || same || busy}
              onClick={() => vals && save({ grip: draft.grip, stroke_mm: vals[0], tcp_mm: vals.slice(1) })}
              className="rounded bg-blue-600 px-3 py-1 text-xs text-white hover:bg-blue-500 disabled:opacity-50">
              {cfg ? t('바꾸기') : t('달기')}
            </button>
            {cfg && same && <StatusLine st={st} />}
          </div>
        </div>
      )}
      {err && <p className="text-[11px] text-red-400">{err}</p>}
    </div>
  )
}

/** 지금 그리퍼가 어떤가 — 한 줄. 문제가 여럿이면 **먼저 고쳐야 할 것** 하나만 말한다. */
function StatusLine({ st }: { st: Status | null }) {
  const t = useT()
  if (!st) return <span className="text-[11px] text-neutral-500">{t('팔이 연결돼 있지 않습니다')}</span>
  const s = st.state
  if (!s || st.stale) return <span className="text-[11px] text-amber-400">{t('상태가 오지 않습니다')}</span>
  if (!s.powered) {
    return (
      <span className="text-[11px] text-amber-400">
        {s.voltage == null ? t('모터 전원이 안 들어와 있습니다')
          : t('모터 전원이 안 들어와 있습니다 ({v}V)', { v: s.voltage.toFixed(1) })}
      </span>
    )
  }
  if (st.estopped || s.halted) {
    return <span className="text-[11px] text-red-400">{t('E-stop 으로 잠김 — 토크를 켜거나 파킹하면 풀립니다')}</span>
  }
  if (s.error) {
    return <span className="text-[11px] text-red-400">{t('장치가 이상을 알립니다 (0x{code})', { code: s.code.toString(16).toUpperCase() })}</span>
  }
  return (
    <span className="text-[11px] text-neutral-300">
      <span className="font-mono">{t('벌림 {mm}mm', { mm: s.opening_mm.toFixed(1) })}</span>
      {s.voltage != null && <span className="font-mono text-neutral-500"> · {s.voltage.toFixed(1)}V</span>}
      <span className="text-neutral-500"> · {s.enabled ? t('모터 켜짐') : t('모터 꺼짐 (첫 지령이 켭니다)')}</span>
    </span>
  )
}
