import { useSyncExternalStore } from 'react'
import { useSystemMessage } from '../components/SystemMessages'
import { useT, msg } from '../i18n'
import { api } from './api'

/**
 * 게이트웨이 재시작 — 누르고, 돌아올 때까지 기다리고, **정말 풀렸는지** 본다 (feature/service-restart.md §3).
 *
 * 버튼이 두 곳(경보 띠·설정 → 서비스)이라 상태를 모듈에 하나 둔다. 누른 화면을 떠나도 기다림은 이어진다.
 * 결과는 토스트로 안 보낸다 — 십여 초 기다린 답이 2초 만에 사라진다. `GatewayRestartStatus` 가 닫을 때까지 보인다.
 */

type State = {
  started: number | null
  mode: 'container' | 'exec' | null
  bus: boolean
  gpu: 'ok' | 'none' | 'lost' | 'error' | 'unknown'
}
/** `text` 는 번역 키다 — 그리는 쪽이 옮긴다(기다리는 사이 언어를 바꿀 수 있다). */
export type RestartPhase = { kind: 'idle' | 'busy' | 'ok' | 'failed'; text: string }

const BACK_TIMEOUT_MS = 90_000
const GPU_TIMEOUT_MS = 20_000

let phase: RestartPhase = { kind: 'idle', text: '' }
const listeners = new Set<() => void>()
const set = (p: RestartPhase) => { phase = p; listeners.forEach((l) => l()) }
const subscribe = (l: () => void) => { listeners.add(l); return () => { listeners.delete(l) } }

export const closeRestartResult = () => set({ kind: 'idle', text: '' })
export const useRestartPhase = () => useSyncExternalStore(subscribe, () => phase)

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))
const read = () => api.get<State>('/system/restart', { timeoutMs: 4000 })

function verdict(s: State): RestartPhase {
  if (!s.bus) return { kind: 'failed', text: msg('게이트웨이는 다시 떴지만 Redis 가 응답하지 않습니다. 게이트웨이 기계에서 Redis 가 떠 있는지 확인한 뒤 한 번 더 재시작하세요 (Linux: systemctl status redis-server)') }
  if (s.gpu === 'lost' || s.gpu === 'error') return { kind: 'failed', text: msg('게이트웨이는 다시 떴고 Redis 연결은 정상이지만, GPU 를 아직 쓸 수 없습니다. 게이트웨이 기계의 터미널에서 nvidia-smi 가 되는지 확인하세요.') }
  if (s.gpu === 'unknown') return { kind: 'ok', text: msg('게이트웨이가 다시 떴습니다. Redis 연결은 정상이고, GPU 상태는 확인하지 못했습니다.') }
  if (s.gpu === 'none') return { kind: 'ok', text: msg('게이트웨이가 다시 떴습니다. Redis 연결이 정상입니다.') }
  return { kind: 'ok', text: msg('게이트웨이가 다시 떴습니다. Redis 연결과 GPU 가 정상입니다.') }
}

async function waitAndCheck(before: number | null) {
  const t0 = Date.now()
  let back: State | null = null
  while (!back) {
    if (Date.now() - t0 > BACK_TIMEOUT_MS) {
      set({ kind: 'failed', text: msg('90초가 지나도 게이트웨이가 돌아오지 않습니다. 게이트웨이 기계에서 떠 있는지 확인하세요 (컨테이너: docker logs piper-web-backend)') })
      return
    }
    await sleep(1000)
    const s = await read().catch(() => null)     // 끊겨 있는 동안은 실패가 정상이다
    if (s && s.started !== before) back = s
  }
  set({ kind: 'busy', text: msg('게이트웨이가 다시 떴습니다 — Redis 와 GPU 를 확인하는 중입니다.') })
  // GPU 는 4초마다 도는 견본이 두 번 이어져야 고장이라 한다 — 막 떴을 때는 `unknown` 이다
  const t1 = Date.now()
  while ((back.gpu === 'unknown' || !back.bus) && Date.now() - t1 < GPU_TIMEOUT_MS) {
    await sleep(1500)
    back = await read().catch(() => back as State)
  }
  set(verdict(back))
}

export function useGatewayRestart(): () => Promise<void> {
  const t = useT()
  const { confirm } = useSystemMessage()
  return async () => {
    if (phase.kind === 'busy') return
    let before: State
    try { before = await read() } catch (e) {
      set({ kind: 'failed', text: e instanceof Error ? e.message : msg('재시작 실패') })
      return
    }
    // ⚠ `window.confirm` 을 쓰지 않는다 — 이벤트 루프를 막아 E-stop heartbeat 가 끊긴다. 논블로킹 모달이다.
    const yes = await confirm(before.mode === 'container'
      ? t('게이트웨이 컨테이너를 다시 띄웁니다.\n\n10초쯤 화면이 끊기고, 그동안은 화면의 비상 정지 버튼도 동작하지 않습니다.\n컨테이너 안에서 돌던 검출·분석은 꺼집니다. 데이터와 설정은 그대로입니다.')
      : t('게이트웨이를 재시작합니다.\n\n몇 초 동안 화면이 끊기고, 그동안 들어온 요청은 실패합니다.\n돌고 있는 학습·정책서버는 별도 유닛이라 영향받지 않습니다.'))
    if (!yes) return
    set({ kind: 'busy', text: msg('게이트웨이를 재시작하는 중입니다 — 그동안 화면의 비상 정지 버튼은 동작하지 않습니다.') })
    try { await api.post('/system/restart', {}) } catch (e) {
      set({ kind: 'failed', text: e instanceof Error ? e.message : msg('재시작 실패') })
      return
    }
    await waitAndCheck(before.started)
  }
}
