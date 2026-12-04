import { useCallback, useEffect, useState } from 'react'
import { api } from '../services/api'
import { useT } from '../i18n'

/**
 * 수집 화면의 "세팅 도우미" 칸 — 플러그인 `record-setup` 이 깔려 있을 때만 보인다.
 *
 * 저장해 둔 시작 자세 중 하나를 고르면 지금 팔로워 자세와 비교하고, "지금 자세로 새로 만들기"로 새 이름의 자세를 남긴다
 * (같은 이름은 덮지 않는다 · 삭제·내보내기는 플러그인 "UI 보기" 창에서). 판정·저장은 플러그인이 하고 이 칸은 보여 주기만 한다.
 * 플러그인이 켜져 있을 때만 보인다(켜기·팔 고르기는 플러그인 화면에서). ON/OFF 는 이 칸을 한 줄로 접을 뿐 플러그인은 그대로다.
 * 팔은 읽기만 하고, 녹화 데이터에는 아무것도 들어가지 않는다.
 */

const NAME = 'record-setup'
const UI = `/plugins/${NAME}/ui`

type Row = { joint: string; saved: number; now: number | null; diff: number | null; tol: number; ok: boolean; hint?: string | null }
type Status = {
  active: string
  setup: { name: string; saved_at: string; arms: string[] } | null
  result: { ok: boolean; message: string }
  arms: Record<string, Row[]>
}

const NEW = '@new'
const CHOICE_KEY = 'piper.recordSetup.choice'
const ON_KEY = 'piper.recordSetup.on'

/** 처음 보는 사람용 부위 이름 — 방향 말(hint)은 플러그인이 '로봇 뒤에서 볼 때' 기준으로 만든다 */
const JOINT: Record<string, string> = { joint1: '1 몸통', joint2: '2 어깨', joint3: '3 팔꿈치', joint4: '4 손목 돌림', joint5: '5 손목 꺾기', joint6: '6 손끝 돌림' }

async function ui<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(UI + path, { headers: { 'Content-Type': 'application/json' }, ...init })
  let j: unknown = null
  try { j = await r.json() } catch { /* 본문 없음 */ }
  if (!r.ok) throw new Error((j as { detail?: string } | null)?.detail || r.statusText)
  return j as T
}

function Bar({ r }: { r: Row }) {
  const span = Math.max(r.tol * 4, Math.abs(r.diff ?? 0) * 1.2, 1)
  const x = (v: number) => 50 + 50 * Math.max(-1, Math.min(1, v / span))
  const tl = x(-r.tol), tr = x(r.tol)
  return (
    <div className="relative h-2.5 rounded bg-neutral-700 overflow-hidden">
      <div className="absolute inset-y-0 bg-emerald-900" style={{ left: `${tl}%`, width: `${tr - tl}%` }} />
      <div className="absolute inset-y-0 left-1/2 w-px bg-neutral-400" />
      {r.diff !== null && (
        <div className={`absolute top-0 h-2.5 w-2.5 -ml-1 rounded-full ${r.ok ? 'bg-emerald-400' : 'bg-red-400'}`}
          style={{ left: `${x(r.diff)}%` }} />
      )}
    </div>
  )
}

/** 집게는 관절과 따로 — "얼마나 벌어졌나"(0 % 닫힘 ~ 100 % 최대). 채운 막대 = 지금, 흰 눈금 = 저장한 자세. 판정은 안 한다 */
function Grip({ r }: { r?: Row }) {
  const t = useT()
  if (!r) return null
  const pct = (v: number | null) => (v === null ? null : Math.round(Math.max(0, Math.min(100, v))))
  const now = pct(r.now), saved = pct(r.saved)
  return (
    <div className="grid grid-cols-[78px_1fr_150px] items-center gap-2 text-xs pt-1">
      <span className="text-neutral-400">{t('집게 벌림')}</span>
      <div className="relative h-2.5 rounded bg-neutral-700 overflow-hidden">
        {now !== null && <div className="absolute inset-y-0 left-0 bg-sky-700" style={{ width: `${now}%` }} />}
        {saved !== null && <div className="absolute inset-y-0 w-0.5 bg-white" style={{ left: `${saved}%` }} />}
      </div>
      <span className="text-neutral-300">{now === null ? t('못 읽음') : `${t('지금')} ${now}% · ${t('저장')} ${saved}%`}</span>
    </div>
  )
}

export default function RecordSetupPanel({ recording }: {
  /** 에피소드를 찍는 중이면 판정 줄을 회색으로 — 시연하면 팔이 시작 자세를 벗어나는 게 정상이다 */
  recording: boolean
}) {
  const t = useT()
  const [installed, setInstalled] = useState(false)
  const [running, setRunning] = useState(false)
  /** 칸의 ON/OFF — OFF 는 한 줄로 접기만(플러그인은 그대로). 플러그인 자체를 끄면 칸이 아예 사라진다 */
  const [on, setOn] = useState(() => localStorage.getItem(ON_KEY) !== '0')
  const [st, setSt] = useState<Status | null>(null)
  const [msg, setMsg] = useState('')
  const [statusErr, setStatusErr] = useState('')
  /** 비교할 저장된 자세 이름 — 비어 있으면 아직 안 고름 */
  const [choice, setChoice] = useState(() => localStorage.getItem(CHOICE_KEY) || '')
  const [list, setList] = useState<string[]>([])
  const [saving, setSaving] = useState(false)
  const [name, setName] = useState('')
  const [confirmOverwrite, setConfirmOverwrite] = useState(false)
  /** 새 자세의 허용 범위(정규화 눈금) — 보통 10 / 꼼꼼히 5 / 직접 입력 */
  const [tolMode, setTolMode] = useState<'normal' | 'strict' | 'custom'>('normal')
  const [tolCustom, setTolCustom] = useState('10')
  const toggle = () => { const v = !on; setOn(v); localStorage.setItem(ON_KEY, v ? '1' : '0'); if (!v) { setSaving(false) } }

  // 깔려 있나 · 켜져 있나 — E-STOP·다른 화면에서 꺼진 것도 따라간다
  useEffect(() => {
    const check = () => api.get<{ state?: string }>(`/plugins/${NAME}`)
      .then((p) => { setInstalled(true); setRunning(p.state === 'running' || p.state === 'starting') })
      .catch(() => setInstalled(false))
    check()
    const id = setInterval(check, 3000)
    return () => clearInterval(id)
  }, [])

  const refreshList = useCallback(() => ui<{ rows: { name: string }[] }>('/api/setups')
    .then((r) => setList(r.rows.map((x) => x.name)))
    .catch(() => { /* 꺼져 있음 */ }), [])

  // 고른 자세와 비교
  useEffect(() => {
    if (!running || !on) return
    refreshList()
    if (!choice) return
    ui('/api/select', { method: 'POST', body: JSON.stringify({ name: choice }) })
      .then(() => setMsg(''))
      .catch((e) => { setMsg((e as Error).message); setChoice(''); localStorage.removeItem(CHOICE_KEY) })
  }, [running, on, choice, refreshList])

  // 기존 자세를 고르면 불러오기만(이름 칸 닫힘). '새로 만들기'를 고를 때만 이름 칸이 열린다 — 그동안 비교는 고른 자세 그대로
  const pick = (v: string) => {
    setConfirmOverwrite(false)
    if (v === NEW) { setSaving(true); return }
    setSaving(false); setChoice(v)
    if (v) localStorage.setItem(CHOICE_KEY, v); else localStorage.removeItem(CHOICE_KEY)
  }

  /** 새 이름으로만 만든다 — 같은 이름이 있으면 덮어쓰지 않고 다른 이름을 쓰게 한다(지우기·덮어쓰기는 플러그인 화면에서) */
  const tolValue = tolMode === 'normal' ? 10 : tolMode === 'strict' ? 5 : Math.min(20, Math.max(1, Number(tolCustom) || 10))
  /** 눈금 → 관절별 실제 각도 범위(1번 1.5°/1 … 5번 0.64°/1) — 처음 보는 사람이 감을 잡게 */
  const tolDeg = `${t('약')} ±${Math.round(tolValue * 0.64)}~${Math.round(tolValue * 1.5)}°`
  const save = async () => {
    const n = name.trim()
    if (!n) return
    try {
      await ui('/api/setups/save', { method: 'POST', body: JSON.stringify({ name: n, joint_tol: tolValue }) })
      setSaving(false); setConfirmOverwrite(false); setName('')
      await refreshList()
      pick(n)
    } catch (e) {
      const m = (e as Error).message
      if (m.includes('이미 있습니다')) setConfirmOverwrite(true)
      else setMsg(m)
    }
  }

  useEffect(() => {
    if (!running || !on) return
    let alive = true
    const tick = async () => {
      try { const s = await ui<Status>('/api/status'); if (alive) { setSt(s); setStatusErr('') } }
      catch (e) { if (alive) { setSt(null); setStatusErr((e as Error).message || String(e)) } }
    }
    tick()
    const id = setInterval(tick, 500)
    return () => { alive = false; clearInterval(id) }
  }, [running, on])


  // 플러그인이 꺼져 있으면(또는 안 깔렸으면) 칸 자체를 안 그린다 — 원래 수집 화면 그대로
  if (!installed || !running) return null

  const verdictClass = recording || !choice ? 'bg-neutral-700 text-neutral-200'
    : st?.result.ok ? 'bg-emerald-900 text-emerald-100' : 'bg-orange-900 text-orange-100'
  const picked = !!choice && st?.active === choice
  const verdict = !choice ? t('위 목록에서 자세를 고르거나 새로 만드세요') : !picked ? t('확인 중…') : st ? (recording ? `${t('녹화 중')} · ${st.result.message}` : st.result.message) : t('확인 중…')

  return (
    <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-3 space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold">{t('세팅 도우미')}</h3>
        <button onClick={toggle}
          className={`px-2 py-0.5 rounded text-xs font-medium ${on ? 'bg-emerald-600 text-white' : 'bg-neutral-700 text-neutral-300'}`}>
          {on ? 'ON' : 'OFF'}
        </button>
        {!on && <span className="text-xs text-neutral-500">{t('저장해 둔 자세와 지금 로봇 자세를 비교합니다. 녹화 영상에는 들어가지 않습니다')}</span>}
        {on && (
          <select value={saving ? NEW : choice} onChange={(e) => pick(e.target.value)}
            className="px-2 py-1 rounded bg-neutral-900 border border-neutral-700 text-xs">
            <option value="">{t('— 자세를 고르세요 —')}</option>
            {list.map((n) => <option key={n} value={n}>{n}</option>)}
            {choice && !list.includes(choice) && <option value={choice}>{choice}</option>}
            {!recording && <option value={NEW}>{t('＋ 지금 자세로 새로 만들기')}</option>}
          </select>
        )}
      </div>

      {on && (
        <>
      {msg && <div className="text-xs text-red-300">{msg}</div>}
      {statusErr && <div className="text-xs text-red-300">{t('도우미 상태를 못 읽음')}: {statusErr}</div>}

      {saving && !recording && (
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <input value={name} onChange={(e) => { setName(e.target.value); setConfirmOverwrite(false) }}
            onKeyDown={(e) => { if (e.key === 'Enter') save() }} autoFocus
            placeholder={t('자세 이름 (예: 사과분류_양팔)')} className="px-2 py-1 rounded bg-neutral-900 border border-neutral-700 w-56" />
          <span className="text-neutral-400">{t('허용 범위')}</span>
          {(['normal', 'strict', 'custom'] as const).map((m) => (
            <button key={m} onClick={() => setTolMode(m)}
              className={`px-2 py-1 rounded ${tolMode === m ? 'bg-neutral-500 text-white' : 'bg-neutral-700 text-neutral-300'}`}>
              {m === 'normal' ? t('보통 ±10') : m === 'strict' ? t('꼼꼼히 ±5') : t('직접 입력')}
            </button>
          ))}
          {tolMode === 'custom' && (
            <input type="number" min={1} max={20} step={0.5} value={tolCustom} onChange={(e) => setTolCustom(e.target.value)}
              className="px-2 py-1 rounded bg-neutral-900 border border-neutral-700 w-16" />
          )}
          <span className="text-neutral-500">({tolDeg})</span>
          <button onClick={() => save()} className="px-2 py-1 rounded bg-blue-600 text-white">{t('만들기')}</button>
          <button onClick={() => { setSaving(false); setConfirmOverwrite(false) }} className="px-2 py-1 rounded bg-neutral-700 text-neutral-200">{t('취소')}</button>
          {confirmOverwrite
            ? <span className="text-amber-300">{t('같은 이름이 이미 있습니다 — 다른 이름을 쓰세요 (기존 것은 그대로 둡니다)')}</span>
            : <span className="text-neutral-500">{t('지금 로봇 자세가 새 이름으로 저장됩니다')}</span>}
        </div>
      )}

      {<div className={`rounded px-3 py-2 text-lg font-semibold ${verdictClass}`}>● {verdict}</div>}

      {picked && st?.setup && (
        <>
        <div className="grid gap-3" style={{ gridTemplateColumns: `repeat(${Math.max(1, Object.keys(st.arms).length)}, minmax(0, 1fr))` }}>
          {Object.entries(st.arms).map(([arm, rows]) => (
            <div key={arm} className="space-y-1">
              <div className="text-xs text-neutral-400">{arm === 'left' ? t('왼팔') : arm === 'right' ? t('오른팔') : arm}</div>
              {rows.filter((r) => r.joint !== 'gripper').map((r) => (
                <div key={r.joint} className="grid grid-cols-[78px_1fr_150px] items-center gap-2 text-xs">
                  <span className="text-neutral-400">{JOINT[r.joint] ?? r.joint}</span>
                  <Bar r={r} />
                  <span title={r.diff === null ? '' : `${t('저장')} ${r.saved} · ${t('지금')} ${r.now}`} className={r.ok ? 'text-emerald-300' : 'text-red-300'}>
                    {r.diff === null ? t('못 읽음') : r.ok ? t('맞음') : (r.hint ?? `${r.diff > 0 ? '▼' : '▲'} ${Math.abs(r.diff).toFixed(1)}`)}
                  </span>
                </div>
              ))}
              <Grip r={rows.find((r) => r.joint === 'gripper')} />
            </div>
          ))}
        </div>
        <div className="text-[11px] text-neutral-500">{t('왼쪽·오른쪽·시계 방향은 로봇 뒤에 서서 볼 때 기준')}</div>
        </>
      )}
        </>
      )}
    </div>
  )
}
