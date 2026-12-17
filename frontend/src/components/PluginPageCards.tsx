import { useEffect, useState } from 'react'
import { api } from '../services/api'
import { useT } from '../i18n'
import type { PluginInfo, PluginStatus } from '../types/plugins'

/**
 * 화면 한 곳에 플러그인 카드를 띄우는 공용 칸. 플러그인 이름을 모른다.
 *
 * 돌고 있는 플러그인(인스턴스 포함)이 상태 KV 에 `page_card` 를 올리고, 그 `page` 가 이 칸의 `page` 와 같으면
 * 카드 하나를 그린다. 모양은 plugins/README.md "화면 카드". 버튼은 `POST /api/plugins/<이름>/command` 이고,
 * 매니페스트 `commands` 에 없는 명령은 게이트웨이가 400 으로 거절한다.
 * 카드를 올린 플러그인이 없으면 아무것도 그리지 않는다 — 화면은 지금과 같다.
 */

type Level = 'good' | 'note' | 'check' | 'redo' | 'info'
type Action = { command: string; label: string; enabled: boolean }
type Card = {
  plugin: string
  key: string
  level: Level
  title: string
  headline: string
  subtitle: string
  lines: string[]
  note: string
  actions: Action[]
}

const LEVEL_CLS: Record<Level, string> = {
  good: 'border-emerald-700 bg-emerald-950/40',
  note: 'border-sky-700 bg-sky-950/40',
  check: 'border-amber-600 bg-amber-950/40',
  redo: 'border-red-600 bg-red-950/40',
  info: 'border-neutral-600 bg-neutral-800/60',
}
const LEVEL_DOT: Record<Level, string> = {
  good: 'bg-emerald-400', note: 'bg-sky-400', check: 'bg-amber-400', redo: 'bg-red-400', info: 'bg-neutral-400',
}

const str = (v: unknown, max = 300) => (typeof v === 'string' ? v.slice(0, max) : '')

/** 플러그인이 올린 값은 믿지 않는다 — 모양이 틀리면 카드를 안 그리고, 글자는 글자로만 그린다 */
function parseCard(plugin: string, title: string, raw: unknown, page: string): Card | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const c = raw as Record<string, unknown>
  if (c.page !== page) return null
  const headline = str(c.headline)
  if (!headline) return null
  const level = (['good', 'note', 'check', 'redo', 'info'] as const).includes(c.level as Level) ? (c.level as Level) : 'info'
  const lines = Array.isArray(c.lines) ? c.lines.map((x) => str(x)).filter(Boolean).slice(0, 6) : []
  const actions = Array.isArray(c.actions)
    ? c.actions.flatMap((a): Action[] => {
        if (!a || typeof a !== 'object') return []
        const o = a as Record<string, unknown>
        const command = str(o.command, 64), label = str(o.label, 40)
        return command && label ? [{ command, label, enabled: o.enabled !== false }] : []
      }).slice(0, 3)
    : []
  return {
    plugin, key: str(c.key, 120), level, title: str(c.title, 60) || title, headline,
    subtitle: str(c.subtitle), lines, note: str(c.note), actions,
  }
}

function collect(plugins: PluginInfo[], page: string): Card[] {
  const out: Card[] = []
  const seen = new Set<string>()
  for (const p of plugins) {
    const title = p.manifest?.title || p.plugin || p.name
    const rows: PluginStatus[] = p.instances?.length ? p.instances : [p]
    for (const s of rows) {
      if (seen.has(s.name) || s.state !== 'running') continue
      seen.add(s.name)
      const card = parseCard(s.name, title, s.kv?.page_card, page)
      if (card) out.push(card)
    }
  }
  return out
}

export default function PluginPageCards({ page }: {
  /** 이 칸이 놓인 화면 — 카드의 `page` 와 같아야 그린다 (예: `recording`) */
  page: string
}) {
  const t = useT()
  const [cards, setCards] = useState<Card[]>([])
  const [busy, setBusy] = useState('')
  const [err, setErr] = useState<Record<string, string>>({})

  useEffect(() => {
    let alive = true
    const load = () => api.get<{ plugins: PluginInfo[] }>('/plugins')
      .then((r) => { if (alive) setCards(collect(r.plugins, page)) })
      .catch(() => { /* 다음 차례에 다시 — 이 칸 때문에 화면을 막지 않는다 */ })
    void load()
    const id = setInterval(() => { void load() }, 2000)
    return () => { alive = false; clearInterval(id) }
  }, [page])

  if (cards.length === 0) return null

  const run = async (c: Card, a: Action) => {
    const id = `${c.plugin}/${a.command}`
    setBusy(id)
    setErr((e) => ({ ...e, [c.plugin]: '' }))
    try {
      await api.post(`/plugins/${c.plugin}/command`, { name: a.command, args: {} })
    } catch (e) {
      setErr((x) => ({ ...x, [c.plugin]: `${t('명령 실패')}: ${(e as Error).message}` }))
    } finally {
      setBusy('')
    }
  }

  return (
    <div className="space-y-2">
      {cards.map((c) => (
        <div key={c.plugin} className={`rounded border px-3 py-2 text-sm ${LEVEL_CLS[c.level]}`}>
          <div className="flex items-center gap-2">
            <span className={`h-2 w-2 shrink-0 rounded-full ${LEVEL_DOT[c.level]}`} />
            <span className="text-xs text-neutral-400">{c.title}</span>
            {c.subtitle && <span className="text-xs text-neutral-500">· {c.subtitle}</span>}
          </div>
          <div className="mt-1 font-medium text-neutral-100">{c.headline}</div>
          {c.lines.length > 0 && (
            <ul className="mt-1 list-disc pl-5 text-xs text-neutral-300">
              {c.lines.map((l, i) => <li key={i}>{l}</li>)}
            </ul>
          )}
          {c.note && <div className="mt-1 text-xs text-neutral-500">{c.note}</div>}
          {c.actions.length > 0 && (
            <div className="mt-2 flex flex-wrap gap-2">
              {c.actions.map((a) => (
                <button key={a.command} onClick={() => void run(c, a)}
                  disabled={!a.enabled || busy !== ''}
                  className="rounded bg-neutral-700 px-2 py-1 text-xs text-neutral-100 hover:bg-neutral-600 disabled:opacity-40">
                  {a.label}
                </button>
              ))}
            </div>
          )}
          {err[c.plugin] && <div className="mt-1 text-xs text-red-400">{err[c.plugin]}</div>}
        </div>
      ))}
    </div>
  )
}
