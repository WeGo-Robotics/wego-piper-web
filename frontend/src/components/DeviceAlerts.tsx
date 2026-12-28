import { useEffect, useState } from 'react'
import { useWebSocket } from '../hooks/useWebSocket'
import { api } from '../services/api'
import type { DeviceAlert } from '../types/ws'
import { useSystemMessage } from './SystemMessages'
import { useT } from '../i18n'
import { useGatewayRestart, useRestartPhase } from '../services/gatewayRestart'

/**
 * 장치 경보를 **시스템 메시지로 흘려보낸다.** 자기 UI 는 하나뿐이다 — 게이트웨이 자신의 고장 띠.
 *
 * 예전에는 자기 배너를 `Layout` 안 문서 흐름에 그렸는데, 수집 페이지처럼 긴 화면에서는
 * 스크롤을 올려야 보였다 — 정작 그 경보가 필요한 순간에 안 보였다.
 * 이제 어디에 어떻게 그릴지는 `SystemMessageHost` 한 곳이 정한다.
 *
 * ⚠ **문구는 백엔드가 만든다.** "장치가 빠졌다"와 "데몬이 내려갔다"와 "꽂혀 있는데
 * 발행이 멈췄다"를 가르는 판정이 거기 있다 — 화면이 문장을 조립하면 한쪽만 고쳐져
 * 어긋난다(`usb_warning` 과 같은 규칙).
 *
 * ⚠ **`gateway` 경보(버스 끊김·GPU 잃음)만 띠로 남긴다.** 토스트는 2초면 사라지는데, 이 고장은 장치가
 * 통째로 안 보이고 비상 정지가 팔에 안 닿는 상태라 놓치면 안 된다. `Layout` 이 상태바 바로 아래(스크롤
 * 밖)에 두므로 긴 페이지에서도 보인다.
 */

const PREFIX = 'device:'

export default function DeviceAlerts() {
  const t = useT()
  const { notify, clear } = useSystemMessage()
  const [gateway, setGateway] = useState<DeviceAlert[]>([])
  const restart = useGatewayRestart()
  const restarting = useRestartPhase().kind === 'busy'

  const apply = (alerts: DeviceAlert[]) => {
    // 사라진 경보는 걷어낸다 — 장치가 돌아왔는데 경고가 남으면 아무도 안 믿는다
    clear(PREFIX)
    setGateway(alerts.filter((a) => a.kind === 'gateway'))
    for (const a of alerts) {
      if (a.kind === 'gateway') continue
      notify({
        id: `${PREFIX}${a.id}`,
        // `daemon_down`·`stalled` 는 사람이 고칠 수 있는 것이라 경고,
        // 장치가 없어진 것은 오류다. 판정은 백엔드가 `reason` 으로 준다.
        // 커널에서 멈춘 USB 는 오류다 — 사람이 할 수 있는 건 재부팅뿐이고, 다른 경보들은 그
        // 증상이다.
        level: a.reason === 'device_gone' || a.reason === 'kernel_stuck' ? 'error' : 'warn',
        text: a.text,
        source: a.kind === 'robot' ? t('로봇') : a.kind === 'usb' ? t('USB') : t('카메라'),
      })
    }
  }

  const { connected } = useWebSocket('/ws', {
    onMessage: (msg) => {
      if (msg.type === 'device_alert') apply(msg.data.alerts)
    },
  })

  // WS 는 **전이에서만** 온다 — 그 순간을 놓쳤으면 알 길이 없다. 그래서 소켓이
  // (다시) 붙을 때마다 현재 목록을 받아온다. 처음 한 번만 받으면 재연결 구간을
  // 통째로 놓치는데, 백엔드를 재시작하는 배포가 정확히 그 구간을 만든다.
  useEffect(() => {
    if (!connected) return
    api.get<{ alerts: DeviceAlert[] }>('/devices/alerts')
      .then((r) => apply(r.alerts))
      .catch(() => {})
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [connected])

  // 재시작하는 동안은 접는다 — 이미 손을 쓴 고장이고, 지금은 진행 띠를 봐야 한다
  if (gateway.length === 0 || restarting) return null
  return (
    <div role="alert" className="shrink-0 space-y-1 border-b border-red-600 bg-red-950 px-4 py-2 text-sm text-red-100">
      {gateway.map((a) => (
        <div key={a.id} className="flex items-start gap-3">
          <p className="min-w-0 flex-1 select-text break-words">⚠ {a.text}</p>
          {a.action === 'restart_gateway' && (
            <button onClick={restart} className="shrink-0 rounded bg-red-700 px-3 py-1 text-xs text-white hover:bg-red-600">
              {t('게이트웨이 재시작')}
            </button>
          )}
        </div>
      ))}
    </div>
  )
}
