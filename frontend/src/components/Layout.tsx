import { useState } from 'react'
import { Outlet } from 'react-router-dom'
import AgentChatDrawer, { AgentChatProvider } from './AgentChatDrawer'
import CloudOrphanAlerts from './CloudOrphanAlerts'
import DeviceAlerts from './DeviceAlerts'
import GatewayRestartStatus from './GatewayRestartStatus'
import LoadAlerts from './LoadAlerts'
import Sidebar from './Sidebar'
import StatusBar from './StatusBar'
import { SystemMessageHost } from './SystemMessages'

/**
 * 2단 골격 — 좌측 세로 내비 + 상단 상태바 (feature/layout-redesign.md).
 *
 * 상단 가로 내비가 자리를 다 써서 **모델·데이터셋이 내비에서 밀려나 있었다.**
 * 세로로 내리면 자리가 생기고, 비워진 상단은 상태 표시에 쓴다.
 */

const COLLAPSE_KEY = 'piper.sidebar.collapsed'

export default function Layout() {
  // 사용자가 접었으면 넓은 화면에서도 접힌 채로 둔다 — 다음에 와도 그대로다
  const [collapsed, setCollapsed] = useState(
    () => localStorage.getItem(COLLAPSE_KEY) === '1',
  )
  const toggle = () => {
    setCollapsed((c) => {
      localStorage.setItem(COLLAPSE_KEY, c ? '0' : '1')
      return !c
    })
  }

  return (
    // `data-app-shell` — index.css 가 이 표지가 있을 때만 문서 스크롤을 막는다(확장 프로그램이
    // `body` 에 붙인 요소가 문서를 늘려 스크롤바가 하나 더 생기던 일).
    // 우측 채팅의 열림 상태는 프로바이더가 든다 — 상태바의 토글과 오른쪽 열이 같은 것을 본다
    <AgentChatProvider>
    <div data-app-shell className="h-screen flex flex-col bg-neutral-900 text-neutral-100">
      <StatusBar />
      {/* 장치 경보를 시스템 메시지로 흘려보낸다. 게이트웨이 자신의 고장만 여기 띠로 남는다 — 스크롤되는
          본문 밖이라 긴 페이지에서도 보인다. */}
      <DeviceAlerts />
      <GatewayRestartStatus />
      <div className="flex flex-1 min-h-0">
        <Sidebar collapsed={collapsed} onToggle={toggle} />
        {/* ⚠ 본문에 `max-w` 를 두지 않는다. 사이드바가 왼쪽을 먹은 뒤에도 가운데
            정렬하면 오른쪽이 비어 보인다 — 폭 제한이 필요한 페이지가 스스로 건다. */}
        <main className="flex-1 min-w-0 overflow-y-auto px-4 py-6">
          <Outlet />
        </main>
        {/* 우측 열 — 모달이 아니다. 본문을 가리지 않고 heartbeat 를 막지 않는다 (feature/agent-cli.md §4-6) */}
        <AgentChatDrawer />
      </div>
      {/* ⚠ 본문 흐름에 배너를 두면 긴 페이지에서 스크롤을 올려야 보인다 —
          수집 페이지에서 안 보인다는 지적이 그거였다. 호스트는 `fixed` 다. */}
      <LoadAlerts />
      {/* 빌린 GPU 가 관리 밖에서 돌고 있다 — **돈이 나가는 상태**라 클라우드 페이지를
          열어야 보이면 늦는다. 여기에 두면 어느 페이지에 있든 알림함에 쌓인다. */}
      <CloudOrphanAlerts />
      <SystemMessageHost />
      {/* E-stop 은 **상태바 맨 끝**으로 옮겼다 (사용자 요청 2026-09-21). "어느 페이지든
          같은 자리" 라는 요건은 그대로다 — 상태바는 스크롤과 무관하게 늘 보이고, 맨 끝이라
          앞의 내용이 변해도 자리가 안 밀린다. 근거는 그 컴포넌트 주석에 있다. */}
    </div>
    </AgentChatProvider>
  )
}
