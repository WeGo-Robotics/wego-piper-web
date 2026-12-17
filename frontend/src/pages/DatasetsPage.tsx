import { useEffect, useState, useCallback } from 'react'
import NotesEditor from '../components/NotesEditor'
import { useSystemMessage } from '../components/SystemMessages'
import { api } from '../services/api'
import { copyText } from '../services/clipboard'
import { useWebSocket, type WsMessage } from '../hooks/useWebSocket'
import type { Dataset, DatasetDetail, LeadIn } from '../types/models'
import DiskUsageBar from '../components/DiskUsageBar'
import HubBrowser from '../components/HubBrowser'
import LogViewer from '../components/LogViewer'
import DatasetBrowser from '../components/DatasetBrowser'
import { useT, fmt } from '../i18n'


export default function DatasetsPage({ embedded = false, tab: tabProp, refreshKey }: { embedded?: boolean; tab?: 'local' | 'hub'; refreshKey?: number }) {
  const t = useT()
  // ⚠ `window.alert` 를 쓰지 않는다 — 이벤트 루프를 막아 E-stop heartbeat 가
  //   끊기고, 2초 타임아웃에 추론이 강제 종료된다 (confirm 으로 실제로 겪었다).
  const { notify, confirm: askConfirm } = useSystemMessage()
  const notifyError = (text: string) =>
    notify({ level: 'error', text, source: t('데이터셋') })
  const [ownTab, setTab] = useState<'local' | 'hub'>('local')
  // ⚠ **묶여 있을 때는 부모가 정한다.** `로컬|Hub` 는 모델·데이터셋 두 탭이
  //   공유하는 선택이라, 각 페이지가 따로 들고 있으면 탭을 옮길 때마다 되돌아간다.
  const tab = tabProp ?? ownTab

  // 부모(저장소 화면)의 "새로고침" 을 받는다
  useEffect(() => { if (refreshKey !== undefined) fetchDatasets() }, [refreshKey])
  const [datasets, setDatasets] = useState<Dataset[]>([])
  const [loading, setLoading] = useState(true)
  const [detail, setDetail] = useState<DatasetDetail | null>(null)
  // 끊긴 녹화가 남긴 반쪽 상태. `null` 은 "아직 안 봤다".
  const [health, setHealth] = useState<Consistency | null>(null)
  const [repairing, setRepairing] = useState(false)
  const [converting, setConverting] = useState(false)
  // 앞 정지 재기 — 어느 데이터셋의 것인지 같이 둔다(빨리 넘기면 늦게 온 응답이 다른 상세에 붙는다)
  const [leadIn, setLeadIn] = useState<{ id: string; m: LeadIn } | null>(null)
  const [selectedEpisodes, setSelectedEpisodes] = useState<number[]>([])
  const [editingTask, setEditingTask] = useState<string | null>(null)  // 선택된 에피소드에 적용할 task
  // Hub 업로드
  const [uploadId, setUploadId] = useState<string | null>(null)
  const [uploadLogs, setUploadLogs] = useState<string[]>([])
  const [uploadState, setUploadState] = useState<string>('idle')
  // hf-cli 설정
  const [hfCliPath, setHfCliPath] = useState('')
  const [hfCliResolved, setHfCliResolved] = useState('')

  useWebSocket('/ws', {
    onMessage: useCallback((msg: WsMessage) => {
      if (msg.type === 'upload_log') setUploadLogs((prev) => [...prev.slice(-200), msg.data as string])
      else if (msg.type === 'upload_state') {
        setUploadState(msg.data as string)
        if (msg.data === 'idle' || msg.data === 'error') fetchDatasets()
      }
    }, []),
  })

  // hf-cli 경로 로드
  useEffect(() => {
    api.get<{ configured: string; resolved: string }>('/datasets/hf-cli')
      .then((r) => { setHfCliPath(r.configured); setHfCliResolved(r.resolved) })
      .catch(() => {})
  }, [])

  const handleSaveHfCli = async () => {
    try {
      const r = await api.post<{ resolved: string }>('/datasets/hf-cli', { path: hfCliPath })
      setHfCliResolved(r.resolved)
    } catch { notifyError(t('경로 저장 실패')) }
  }

  const handleUpload = async (id: string) => {
    // 미결 실패는 사이드카와 같이 올라간다 — 받는 쪽도 미결을 보지만, 올리기 전에 알게 한다 (scenario-designer §8-3)
    const pending = datasets.find((d) => d.id === id)?.scenario?.pending ?? 0
    // 올라가는 곳은 접속된 계정 아래다 — 로컬 id 의 앞부분(녹화한 사람 폴더)이 아니다. 누르기 전에 보여 준다
    const who = await api.get<{ logged_in: boolean; username: string }>('/hub/whoami').catch(() => null)
    const ask = who?.logged_in && who.username
      ? t('"{id}" 를 HuggingFace Hub 의 {target} 로 업로드하시겠습니까?', { id, target: `${who.username}/${id.split('/').pop()}` })
      : t('"{id}"를 HuggingFace Hub에 업로드하시겠습니까?', { id })
    if (!await askConfirm(pending
      ? `${ask}\n\n${t('⚠ 학습에 넣을지 아직 안 정한 실패 에피소드가 {n}개 있습니다 — 표시는 같이 올라가므로 받는 쪽도 미결로 봅니다', { n: pending })}`
      : ask)) return
    setUploadId(id)
    setUploadLogs([])
    setUploadState('starting')
    try {
      await api.post(`/datasets/${id}/upload`, { private: false })
    } catch (e) {
      setUploadLogs((prev) => [...prev, `[ERROR] ${e instanceof Error ? e.message : t('업로드 실패')}`])
      setUploadState('error')
    }
  }

  // 편집 유닛(델타·자르기)이 끝날 때까지 기다린다. 실패면 마지막 로그 세 줄로 던지고, 끝났으면 로그를 돌려준다.
  // **"안 돌고 있음" 은 성공이 아니다** (EpisodesPage.waitEditDone 과 같은 이유) — 부른 쪽이 사본을 확인한다
  const waitEditUnit = async (fail: (log: string) => string): Promise<string[]> => {
    let log: string[] = []
    for (let i = 0; i < 900; i++) {                         // 최대 15분
      await new Promise((res) => setTimeout(res, 1000))
      const st = await api.get<{ state: string; running: boolean; log?: string[] }>('/datasets/edit-status')
        .catch(() => null)                                   // 게이트웨이 순단만 삼킨다
      if (!st || st.running) continue
      log = st.log ?? []
      if (st.state === 'error') throw new Error(fail(log.slice(-3).join(' / ') || 'journalctl --user -u piper-xfer-edit'))
      break
    }
    return log
  }

  // 델타 변환 — 액션을 관절 이동 변화량으로 바꾼 `<이름>_delta` 사본 (feature/act-delta.md).
  // 편집 유닛으로 돈다. 마지막 판정은 사본이 목록에 델타로 떴는가다.
  const handleDelta = async (id: string) => {
    const exists = datasets.some((d) => d.id === `${id}_delta`)
    const ok = await askConfirm(exists
      ? t('"{id}_delta" 가 이미 있습니다. 지우고 다시 만들까요?', { id })
      : t('"{id}" 의 액션을 관절 이동 변화량(델타)으로 바꾼 사본 "{id}_delta" 를 만듭니다. 원본은 그대로이고, 그리퍼는 절대값을 유지합니다.', { id }))
    if (!ok) return
    setConverting(true)
    try {
      const r = await api.post<{ output_id: string }>(`/datasets/${id}/delta`, { force: exists })
      const log = await waitEditUnit((log) => t('델타 변환 실패: {log}', { log }))
      const list = await api.get<Dataset[]>('/datasets')
      setDatasets(list)
      if (!list.some((d) => d.id === r.output_id && d.delta)) {
        throw new Error(t('델타 사본이 생기지 않았습니다: {log}', { log: log.slice(-3).join(' / ') || '?' }))
      }
      notify({ level: 'info', source: t('데이터셋'),
               text: t('델타 사본을 만들었습니다 → {output_id}. 이 데이터로 학습한 체크포인트는 추론할 때 절대 위치로 되돌립니다', { output_id: r.output_id }) })
      handleSelect(r.output_id)
    } catch (e) {
      notifyError(e instanceof Error ? e.message : t('델타 변환 실패'))
    } finally { setConverting(false) }
  }

  // 앞 정지 자르기 — 재 둔 범위(`/lead-in`)를 그대로 `/trim` 에 넘긴다 (feature/idle-trim.md).
  // 꼬리·무출발 에피소드는 안 자른다. 마지막 판정은 사본이 목록에 자른 사본으로 떴는가다.
  const handleTrimLeadIn = async (id: string, m: LeadIn) => {
    const out = `${id}_trim`
    const exists = datasets.some((d) => d.id === out)
    const what = t('에피소드 {n}개에서 출발 전 정지 {frames}프레임({pct}%)을 잘라 "{out}" 사본을 만듭니다. 출발 앞 {keep}프레임은 남기고, 무출발 {none}개와 꼬리는 그대로 둡니다. 원본은 그대로입니다.', {
      n: m.episodes_cut, frames: fmt.number(m.cut_frames), pct: m.cut_pct, out, keep: m.params.keep, none: m.no_start.length })
    const ok = await askConfirm(exists ? `${t('"{id}" 가 이미 있습니다. 지우고 다시 만들까요?', { id: out })}\n\n${what}` : what)
    if (!ok) return
    setConverting(true)
    try {
      const r = await api.post<{ output_id: string }>(`/datasets/${id}/trim`, { ranges: m.ranges, note: m.note, force: exists })
      const log = await waitEditUnit((log) => t('앞 정지 자르기 실패: {log}', { log }))
      const list = await api.get<Dataset[]>('/datasets')
      setDatasets(list)
      if (!list.some((d) => d.id === r.output_id && d.trim)) {
        throw new Error(t('자른 사본이 생기지 않았습니다: {log}', { log: log.slice(-3).join(' / ') || '?' }))
      }
      notify({ level: 'info', source: t('데이터셋'),
               text: t('앞 정지를 자른 사본을 만들었습니다 → {output_id}', { output_id: r.output_id }) })
      handleSelect(r.output_id)
    } catch (e) {
      notifyError(e instanceof Error ? e.message : t('앞 정지 자르기 실패'))
    } finally { setConverting(false) }
  }

  const fetchDatasets = () => {
    setLoading(true)
    api
      .get<Dataset[]>('/datasets')
      .then(setDatasets)
      .catch(() => {})
      .finally(() => setLoading(false))
  }

  useEffect(() => {
    fetchDatasets()
  }, [])

  type Consistency = {
    ok: boolean
    declared_episodes: number
    indexed_episodes: number
    stored_episodes: number
    recoverable: number[]
    unrecoverable: number
    /** 되살릴 수 없는 손상 — 파일 자체가 미완성인 경우. */
    broken: string[]
    orphan_tmp_dirs: string[]
  }

  /** 색인 복구. **미리 보여주고 확인받은 뒤에** 쓴다 — 남의 데이터를 고치는 일이다. */
  const handleRepair = async (id: string) => {
    const n = health?.recoverable.length ?? 0
    if (!await askConfirm(
      t('에피소드 {n}개의 색인을 다시 만듭니다. 프레임은 그대로 두고 목록만 채웁니다.\n원본 색인은 .bak 으로 남습니다.', { n }))) return
    setRepairing(true)
    try {
      await api.post(`/datasets/${id}/repair-index?apply=true`)
      await handleSelect(id)
    } catch (e) {
      notifyError(e instanceof Error ? e.message : t('색인 복구 실패'))
    } finally { setRepairing(false) }
  }

  const handleSelect = async (id: string) => {
    try {
      const d = await api.get<DatasetDetail>(`/datasets/${id}`)
      setDetail(d)
      setSelectedEpisodes([])
      // 앞 정지는 뒤에서 잰다 — action 만 읽어 빠르지만 상세가 그걸 기다릴 까닭은 없다
      setLeadIn(null)
      api.get<LeadIn>(`/datasets/${id}/lead-in`).then((m) => setLeadIn({ id, m })).catch(() => {})
      // ⚠ 정합성을 **같이** 본다. 이것 없이 목록만 보여주면 "개수는 50인데
      //   목록에 2개" 인 상태가 조용히 지나가고, 사용자는 데이터가 날아간 줄
      //   알고 지운다 — 실제로 그렇게 지워졌다.
      setHealth(await api.get<Consistency>(`/datasets/${id}/consistency`).catch(() => null))
    } catch {
      // 눌렀는데 창이 안 뜨면 고장으로 읽힌다 — 왜 안 열리는지 말한다
      notifyError(t('데이터셋을 열 수 없습니다: {id}', { id }))
    }
  }

  const handleDelete = async (id: string) => {
    if (!await askConfirm(t('"{id}" 데이터셋을 삭제하시겠습니까?', { id }))) return
    await api.delete(`/datasets/${id}`)
    fetchDatasets()
    if (detail?.id === id) setDetail(null)
  }

  const handleDeleteEpisodes = async () => {
    if (!detail || selectedEpisodes.length === 0) return
    if (!await askConfirm(t('{length}개 에피소드를 삭제하시겠습니까?', { length: selectedEpisodes.length })))
      return
    await api.post(`/datasets/${detail.id}/edit`, {
      operation: 'delete_episodes',
      params: { episode_indices: JSON.stringify(selectedEpisodes) },
    })
    handleSelect(detail.id)
  }

  const handleUpdateTask = async () => {
    if (!detail || selectedEpisodes.length === 0 || !editingTask?.trim()) return
    try {
      await api.post(`/datasets/${detail.id}/update-task`, {
        episode_indices: selectedEpisodes,
        task: editingTask.trim(),
      })
      setEditingTask(null)
      setSelectedEpisodes([])
      handleSelect(detail.id)
    } catch { notifyError(t('Task 변경 실패')) }
  }

  const toggleEpisode = (idx: number) => {
    setSelectedEpisodes((prev) =>
      prev.includes(idx) ? prev.filter((i) => i !== idx) : [...prev, idx],
    )
  }

  // 상세 응답에는 사본 표시(delta·baked)가 없다 — 목록의 것을 쓴다
  const detailEntry = detail ? datasets.find((d) => d.id === detail.id) : undefined

  return (
    <div className="space-y-6">
      {!embedded && (
        <div className="flex items-center justify-between">
          <h1 className="text-2xl font-bold">{t('데이터셋')}</h1>
          <div className="flex gap-1">
            <button onClick={() => setTab('local')}
              className={`px-3 py-1.5 rounded text-sm ${tab === 'local' ? 'bg-neutral-700 text-white' : 'text-neutral-400 hover:text-white'}`}>
              {t('로컬')}
            </button>
            <button onClick={() => setTab('hub')}
              className={`px-3 py-1.5 rounded text-sm ${tab === 'hub' ? 'bg-neutral-700 text-white' : 'text-neutral-400 hover:text-white'}`}>
              Hub
            </button>
            <button onClick={fetchDatasets} disabled={loading}
              className="px-3 py-1.5 rounded text-sm text-neutral-400 hover:text-white hover:bg-neutral-700 disabled:opacity-50">
              {loading ? t('스캔 중...') : t('새로고침')}
            </button>
          </div>
        </div>
      )}

      {!embedded && <DiskUsageBar />}

      {/* hf-cli 설정 */}
      {tab === 'local' && (
        <details className="text-xs">
          <summary className="text-neutral-500 cursor-pointer hover:text-neutral-300">{t('huggingface-cli 설정')}</summary>
          <div className="mt-2 flex items-center gap-2">
            <input type="text" value={hfCliPath} onChange={(e) => setHfCliPath(e.target.value)}
              placeholder={hfCliResolved || t('자동 탐색')}
              className="flex-1 px-2 py-1 rounded bg-neutral-900 border border-neutral-700 text-neutral-100 text-xs placeholder:text-neutral-500" />
            <button onClick={handleSaveHfCli}
              className="px-3 py-1 rounded bg-neutral-700 hover:bg-blue-600 text-neutral-300 hover:text-white text-xs">{t('저장')}</button>
            {hfCliResolved && <span className="text-neutral-500 truncate max-w-[300px]" title={hfCliResolved}>{hfCliResolved}</span>}
          </div>
        </details>
      )}

      {tab === 'hub' ? <HubBrowser type="datasets" /> : null}

      {tab === 'local' && loading ? (
        <p className="text-neutral-400">{t('스캔 중...')}</p>
      ) : tab === 'local' && datasets.length === 0 ? (
        <p className="text-neutral-400">
          {t('로컬 데이터셋이 없습니다. 데이터 수집을 시작하거나 Hub에서 다운로드하세요.')}
        </p>
      ) : tab === 'local' ? (
        // ⚠ 목록이 본문이다 — 에피소드 페이지의 [선택하기] 창과 같은 것(표 | 썸네일).
        //   예전에는 왼쪽 좁은 카드 목록 + 오른쪽 상세였고, 이름·길이·카메라를 나란히 볼 수 없었다.
        //   누르면 상세가 창으로 뜬다.
        <DatasetBrowser datasets={datasets} value={detail?.id} onRenamed={fetchDatasets}
          onOpen={(d) => void handleSelect(d.id)}
          // ⚠ 목록에서 바로 올린다 — 예전 카드에 있던 버튼이다. 상세 창에만 두었더니 사라진 것으로 보였다
          actions={(d) => (
            <button type="button" onClick={() => void handleUpload(d.id)}
              className="rounded bg-neutral-700 px-2 py-0.5 text-xs text-neutral-300 hover:bg-blue-600 hover:text-white">
              {t('Hub 업로드')}
            </button>
          )} />
      ) : null}

      {/* 상세 — 창으로 띄운다. ⚠ Esc 로 닫지 않는다(전역 E-stop) — ✕ 와 바깥 클릭으로 닫는다.
          업로드 창(z-50, 뒤에 그려짐)과 확인 창(z-[60])은 이 위에 뜬다. */}
      {tab === 'local' && detail && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4" onClick={() => setDetail(null)}>
          <div className="flex max-h-[90vh] w-full max-w-4xl flex-col rounded-lg border border-neutral-700 bg-neutral-800"
            onClick={(e) => e.stopPropagation()}>
            <div className="flex items-start gap-3 border-b border-neutral-700 px-5 py-3">
              <div className="min-w-0">
                <h2 className="truncate text-lg font-semibold">{detailEntry?.notes?.name || detail.id}</h2>
                {detailEntry?.notes?.name && <p className="truncate text-xs text-neutral-500">{detail.id}</p>}
              </div>
              <button type="button" onClick={() => setDetail(null)} title={t('닫기')}
                className="ml-auto rounded px-2 py-0.5 text-neutral-400 hover:bg-neutral-700 hover:text-white">✕</button>
            </div>
            <div className="min-h-0 space-y-4 overflow-y-auto p-5">
              <div className="flex gap-1">
                <button onClick={() => { copyText((detail as Record<string, unknown>).path as string ?? detail.id) }}
                  className="px-2 py-1 text-xs rounded bg-neutral-700 hover:bg-neutral-600 text-neutral-300 hover:text-white">
                  {t('경로 복사')}
                </button>
                <button onClick={async () => {
                  if (!await askConfirm(t('영상을 프레임별 JPG로 디코딩합니다. 학습 속도가 향상됩니다.'))) return
                  setUploadId(detail.id); setUploadLogs([]); setUploadState('starting')
                  api.post(`/datasets/${detail.id}/decode-cache`, {}).catch((e) => {
                    setUploadLogs(prev => [...prev, `[ERROR] ${e instanceof Error ? e.message : t('실패')}`])
                    setUploadState('error')
                  })
                }}
                  className="px-2 py-1 text-xs rounded bg-neutral-700 hover:bg-green-600 text-neutral-300 hover:text-white">
                  {t('디코딩 캐시')}
                </button>
                <button onClick={async () => {
                  if (!await askConfirm(t('디코딩 캐시(프레임 JPG)를 삭제합니다.'))) return
                  const r = await api.post<{ deleted_files: number }>(`/datasets/${detail.id}/decode-cache/delete`, {})
                  notify({ level: 'info', text: t('{deleted_files}개 파일 삭제됨', { deleted_files: r.deleted_files }), source: t('데이터셋') })
                  handleSelect(detail.id)
                }}
                  className="px-2 py-1 text-xs rounded bg-neutral-700 hover:bg-orange-600 text-neutral-300 hover:text-white">
                  {t('캐시 삭제')}
                </button>
                {/* 원본에서만 — 델타 사본을 또 바꾸거나 구운 사본(_stage)을 바꾸지 않는다 (델타 → 굽기 순서) */}
                {!detailEntry?.delta && !detailEntry?.baked && (
                  <button onClick={() => void handleDelta(detail.id)} disabled={converting}
                    title={t('액션을 관절 이동 변화량으로 바꾼 사본을 만든다 — 영점이 바뀌어도 액션이 안 망가진다 (feature/act-delta.md)')}
                    className="px-2 py-1 text-xs rounded bg-neutral-700 hover:bg-emerald-600 text-neutral-300 hover:text-white disabled:opacity-50">
                    {converting ? t('변환 중…') : t('델타 변환')}
                  </button>
                )}
                <button onClick={() => handleUpload(detail.id)}
                  className="px-2 py-1 text-xs rounded bg-neutral-700 hover:bg-blue-600 text-neutral-300 hover:text-white">
                  {t('Hub 업로드')}
                </button>
                {/* 목록 카드에 있던 [삭제] — 이제 목록은 표·썸네일이라 여기 둔다 */}
                <button onClick={() => void handleDelete(detail.id)}
                  className="px-2 py-1 text-xs rounded bg-neutral-700 hover:bg-red-600 text-neutral-300 hover:text-white">
                  {t('삭제')}
                </button>
              </div>
              {leadIn?.id === detail.id && (
                // 앞 정지 — 정책의 예측 길이보다 늦게 출발하는 시연이 많으면 자른 사본이 낫다 (feature/idle-trim.md)
                <div className="flex flex-wrap items-center gap-2 text-xs text-neutral-400">
                  <span title={t('출발 = 액션이 첫 프레임에서 {th} 눈금 넘게 벗어나, 프레임 간 변화가 {step} 이하인 데까지 되감은 자리 ({rule})', {
                    th: leadIn.m.params.th, step: leadIn.m.params.step, rule: leadIn.m.params.rule })}>
                    ⏱ {t('앞 정지 중앙값 {med}초 · p90 {p90}초 · 전체의 {pct}% · 무출발 {none}개', {
                      med: leadIn.m.lead_median_s ?? '-', p90: leadIn.m.lead_p90_s ?? '-',
                      pct: leadIn.m.lead_pct, none: leadIn.m.no_start.length })}
                  </span>
                  {/* 원본에서만 — 자른 사본을 또 자르지 않고, 델타·목표·구운 사본은 게이트웨이가 받지 않는다(refuse) */}
                  {!leadIn.m.refuse && !detailEntry?.trim && leadIn.m.episodes_cut > 0 && (
                    <button onClick={() => void handleTrimLeadIn(detail.id, leadIn.m)} disabled={converting}
                      title={t('출발 전 정지를 잘라 낸 사본을 만든다 — 영상은 다시 만들지 않는다. 순서는 자르기 → 델타 → 목표 → 굽기')}
                      className="px-2 py-1 rounded bg-neutral-700 hover:bg-orange-600 text-neutral-300 hover:text-white disabled:opacity-50">
                      {converting ? t('변환 중…') : `✂ ${t('앞 정지 자르기 (−{pct}%)', { pct: leadIn.m.cut_pct })}`}
                    </button>
                  )}
                </div>
              )}
              {detailEntry?.delta && (
                <div className="rounded border border-emerald-700/50 bg-emerald-950/20 p-3 text-xs space-y-1">
                  <p className="text-emerald-300 font-medium">
                    Δ {t('델타 사본 — 관절 {joints}축은 이동 변화량, {absolute} 는 절대값', {
                      joints: detailEntry.delta.delta_names.length,
                      absolute: detailEntry.delta.absolute_names.join(', ') || '-',
                    })}
                  </p>
                  <p className="text-neutral-400">{t('원본: {source}', { source: detailEntry.delta.source ?? '?' })}</p>
                  <p className="text-neutral-400">
                    {t('이 데이터로 학습한 체크포인트는 추론할 때 절대 위치로 자동으로 되돌립니다 (로컬 추론만). 한 스텝 변화는 데모에서 나온 최대치로 자릅니다.')}
                  </p>
                </div>
              )}
              {detailEntry?.trim && (
                // 자른 사본 — 무엇을 얼마나 잘랐나. 범위를 만든 쪽(화면·플러그인 규칙)이 메모를 남긴다 (feature/idle-trim.md)
                <div className="rounded border border-orange-700/50 bg-orange-950/20 p-3 text-xs space-y-1">
                  <p className="text-orange-300 font-medium">
                    ✂ {t('잘라 낸 사본 — 에피소드 {n}/{total}개, 프레임 {before} → {after} (−{pct}%)', {
                      n: detailEntry.trim.episodes_trimmed ?? '?',
                      total: detailEntry.trim.episodes_total ?? '?',
                      before: detailEntry.trim.frames_before ?? '?',
                      after: detailEntry.trim.frames_after ?? '?',
                      pct: detailEntry.trim.removed_pct ?? '?',
                    })}
                  </p>
                  <p className="text-neutral-400">
                    {t('원본: {source}', { source: detailEntry.trim.source ?? '?' })}
                    {detailEntry.trim.by && ` · ${detailEntry.trim.by === 'web' ? t('화면에서') : t('플러그인 {name}', { name: detailEntry.trim.by })}`}
                    {detailEntry.trim.made_at && ` · ${detailEntry.trim.made_at}`}
                  </p>
                  {detailEntry.trim.note && <p className="text-neutral-400 whitespace-pre-wrap">{detailEntry.trim.note}</p>}
                </div>
              )}
              {detailEntry?.scene && (
                // 어느 세계에서 모았나 — 가상환경이 늘수록 이게 없으면 데이터가 섞인다
                <p className="text-xs text-purple-300/90">
                  🧱 {t('가상환경 {name} · 물체 {objects}개', { name: detailEntry.scene.name || detailEntry.scene.id, objects: detailEntry.scene.objects })}
                </p>
              )}
              {/* 이름·설명 — LeRobot 에 없는 자리라 사이드카로. key 로 대상 전환 시
                  초안이 초기화된다 (다른 데이터셋에 눌러붙는 사고 방지). */}
              <NotesEditor key={detail.id} endpoint={`/datasets/${detail.id}/notes`} source={t('데이터셋')} onSaved={fetchDatasets} />
              <div className="grid grid-cols-3 gap-3 text-sm">
                <div>
                  <span className="text-neutral-400">{t('에피소드')}</span>
                  <p>{detail.total_episodes}</p>
                </div>

                <div>
                  <span className="text-neutral-400">{t('프레임')}</span>
                  <p>{fmt.number(detail.total_frames)}</p>
                </div>
                <div>
                  <span className="text-neutral-400">FPS</span>
                  <p>{detail.fps ?? '-'}</p>
                </div>
              </div>

              {/* ⚠ 끊긴 녹화 경고. **목록보다 위에** 둔다 — 목록이 짧은 이유를
                     모른 채 스크롤하면 데이터가 없어진 줄 안다. */}
              {health && !health.ok && (
                <div className="rounded border border-amber-600/60 bg-amber-950/30 p-3 text-sm space-y-2">
                  <p className="font-semibold text-amber-300">
                    {t('에피소드 색인이 끊겼습니다 — 녹화가 정상 종료되지 않았습니다')}
                  </p>
                  <p className="text-neutral-300">
                    {t.rich('개수는 {b}인데 목록에는 {b_2}개만 있습니다. 프레임은 {b_3}개 남아 있습니다.', {
                      b: <b>{health.declared_episodes}</b>,
                      b_2: <b>{health.indexed_episodes}</b>,
                      b_3: <b>{health.stored_episodes}</b>,
                    })}
                  </p>
                  {health.recoverable.length > 0 && (
                    <p className="text-neutral-400 text-xs">
                      {t.rich('LeRobot 은 에피소드 목록을 10개씩 모아 쓰고 개수는 매번 씁니다. 강제 종료되면 아직 안 쓴 목록이 사라집니다 —{b}', {
                        b: <b className="text-neutral-200">{' '}{t('프레임은 그대로라 되살릴 수 있습니다.')}</b>,
                      })}
                    </p>
                  )}
                  {health.unrecoverable > 0 && (
                    <p className="text-neutral-400 text-xs">
                      {t('그중 {unrecoverable}개는 프레임까지 없어 되살릴 수 없습니다.', { unrecoverable: health.unrecoverable })}
                    </p>
                  )}
                  {/* ⚠ 색인만 빠진 것과 **파일이 미완성인 것**은 다르다.
                      후자는 되돌릴 방법이 없는데, 그냥 "되살릴 것 없음" 으로
                      보여주면 왜 복구 버튼이 없는지 알 수가 없다 — 실제로
                      그 질문을 받았다. 무엇이 어떻게 깨졌는지 적는다. */}
                  {health.broken.length > 0 && (
                    <div className="rounded bg-neutral-900/60 p-2 space-y-1">
                      <p className="text-neutral-300">
                        {t.rich('아래는 {b}이라 되살릴 수 없습니다 — 녹화가 쓰는 도중 끊겼습니다.', { b: <b>{t('파일 자체가 미완성')}</b> })}
                      </p>
                      <ul className="text-[11px] text-neutral-400 font-mono space-y-0.5">
                        {health.broken.map((b) => <li key={b}>· {b}</li>)}
                      </ul>
                    </div>
                  )}
                  {health.recoverable.length > 0 ? (
                    <button
                      onClick={() => void handleRepair(detail.id)}
                      disabled={repairing}
                      className="px-3 py-1.5 rounded bg-amber-700 hover:bg-amber-600 disabled:opacity-50 text-xs"
                    >
                      {repairing ? t('복구 중…') : t('색인 복구 ({length}개)', { length: health.recoverable.length })}
                    </button>
                  ) : (
                    <p className="text-xs text-neutral-400">
                      {t('되살릴 수 있는 에피소드가 없습니다. 남은 파일은 위 [삭제] 로 치울 수 있습니다.')}
                    </p>
                  )}
                </div>
              )}

              {/* 에피소드 목록 */}
              {detail.episodes.length > 0 && (
                <div>
                  <div className="flex items-center justify-between mb-2">
                    <span className="text-sm text-neutral-400">
                      {t('에피소드 목록')}
                    </span>
                    {selectedEpisodes.length > 0 && (
                      <div className="flex items-center gap-2">
                        <input type="text" value={editingTask ?? ''}
                          onChange={(e) => setEditingTask(e.target.value)}
                          onKeyDown={(e) => { if (e.key === 'Enter') handleUpdateTask() }}
                          placeholder={t('새 Task 입력...')}
                          className="px-2 py-1 text-xs rounded bg-neutral-900 border border-neutral-600 text-neutral-100 w-48 placeholder:text-neutral-500" />
                        <button onClick={handleUpdateTask} disabled={!editingTask?.trim()}
                          className="px-3 py-1 text-xs rounded bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-50">
                          {t('Task 변경 ({length})', { length: selectedEpisodes.length })}
                        </button>
                        <button
                          onClick={handleDeleteEpisodes}
                          className="px-3 py-1 text-xs rounded bg-red-600 hover:bg-red-500 text-white"
                        >
                          {t('삭제 ({length})', { length: selectedEpisodes.length })}
                        </button>
                      </div>
                    )}
                  </div>
                  <div className="max-h-64 overflow-auto rounded border border-neutral-700">
                    <table className="w-full text-xs">
                      <thead className="bg-neutral-900 sticky top-0">
                        <tr>
                          <th className="p-2 w-8"></th>
                          <th className="p-2 text-left">Index</th>
                          <th className="p-2 text-left">Task</th>
                          <th className="p-2 text-left">Length</th>
                        </tr>
                      </thead>
                      <tbody>
                        {detail.episodes.map((ep, i) => (
                          <tr
                            key={i}
                            className="border-t border-neutral-700 hover:bg-neutral-700/30"
                          >
                            <td className="p-2 text-center">
                              <input
                                type="checkbox"
                                checked={selectedEpisodes.includes(i)}
                                onChange={() => toggleEpisode(i)}
                              />
                            </td>
                            <td className="p-2">{(ep as Record<string, unknown>).episode_index as number ?? i}</td>
                            <td className="p-2 truncate max-w-[200px]">
                              {(() => {
                                const r = ep as Record<string, unknown>
                                const t = r.tasks ?? r.task
                                return Array.isArray(t) ? t.join(', ') : (t as string) ?? '-'
                              })()}
                            </td>
                            <td className="p-2">
                              {(ep as Record<string, unknown>).length as number ?? '-'}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {/* Feature 구조 */}
              <details>
                <summary className="text-sm text-neutral-400 cursor-pointer">
                  {t('Feature 구조')}
                </summary>
                <pre className="mt-2 text-xs bg-neutral-900 p-3 rounded overflow-auto max-h-48">
                  {JSON.stringify(detail.features, null, 2)}
                </pre>
              </details>
            </div>
          </div>
        </div>
      )}

      {/* 업로드 모달 */}
      {uploadId && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60" onClick={() => { if (uploadState !== 'running' && uploadState !== 'starting') setUploadId(null) }}>
          <div className="bg-neutral-800 border border-neutral-600 rounded-lg w-[600px] max-h-[80vh] flex flex-col" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between p-4 border-b border-neutral-700">
              <h3 className="text-sm font-semibold">{t('Hub 업로드: {uploadId}', { uploadId })}</h3>
              <div className="flex items-center gap-2">
                <span className={`px-2 py-0.5 rounded text-[10px] font-medium ${
                  uploadState === 'running' || uploadState === 'starting' ? 'bg-blue-500/20 text-blue-400' :
                  uploadState === 'error' ? 'bg-red-500/20 text-red-400' :
                  uploadState === 'idle' ? 'bg-green-500/20 text-green-400' : 'bg-neutral-700 text-neutral-400'
                }`}>{uploadState}</span>
                {uploadState !== 'running' && uploadState !== 'starting' && (
                  <button onClick={() => setUploadId(null)} className="text-neutral-400 hover:text-white text-lg leading-none">&times;</button>
                )}
              </div>
            </div>
            <div className="flex-1 overflow-hidden p-2">
              <LogViewer logs={uploadLogs} height="min-h-[280px] max-h-[50vh]" placeholder={t('시작 대기...')} searchable />
            </div>
            <div className="p-3 border-t border-neutral-700 flex justify-end gap-2">
              {(uploadState === 'running' || uploadState === 'starting') && (
                <button onClick={() => api.post('/datasets/upload-stop')} className="px-3 py-1 text-xs rounded bg-red-600 hover:bg-red-500 text-white">{t('중지')}</button>
              )}
              {uploadState !== 'running' && uploadState !== 'starting' && (
                <button onClick={() => setUploadId(null)} className="px-3 py-1 text-xs rounded bg-neutral-700 hover:bg-neutral-600 text-neutral-300">{t('닫기')}</button>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
