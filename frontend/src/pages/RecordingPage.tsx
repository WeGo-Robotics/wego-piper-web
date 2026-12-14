import { useEffect, useMemo, useRef, useState, useCallback } from 'react'
import { useSystemMessage } from '../components/SystemMessages'
import RepoIdInput from '../components/RepoIdInput'
import { api } from '../services/api'
import GripperEffortSlider from '../components/GripperEffortSlider'
import PoseTeleopPanel from '../components/PoseTeleopPanel'
import { useWebSocket, type WsMessage } from '../hooks/useWebSocket'
import type { ProcessState } from '../types/ws'
import { useActivity, isStateMessage } from '../hooks/useActivity'
import LogViewer from '../components/LogViewer'
import CameraProfilePicker from '../components/CameraProfilePicker'
import LightStrip from '../components/LightStrip'
import PluginPageCards from '../components/PluginPageCards'
import RecordPreview from '../components/RecordPreview'
import { twoColumns } from '../components/LayoutToggle'
import { normalizeMapping } from '../types/camera'
import { useCameraStreams } from '../hooks/useCameraStreams'
import CameraStreamSelect, { IdleStreams } from '../components/CameraStreamPicker'
import { useT } from '../i18n'
import ScenarioDesigner from '../components/scenario/ScenarioDesigner'
import RecordGuide, { useScenarioProgress } from '../components/scenario/RecordGuide'
import { designRequest, storedDesign } from '../components/scenario/design'
import { useNavigate } from 'react-router-dom'

type ReadyArm = { iface: string; role: string; side?: string | null }

/**
 * 리더 "자세 조종" — 장치가 아니라 리더 종류다. 가상 리더 이름은 팔로워가 정한다(`pose_<팔로워>`)라 고른 값은
 * 이 표시로 두고, 보낼 때 푼다 — 팔로워를 바꿔도 리더가 낡은 팔 이름을 들고 있지 않게 (feature/pika.md §5-녹화).
 */
const POSE_LEADER = 'pose'
const leaderOf = (leader: string, follower: string) => (leader === POSE_LEADER ? `pose_${follower}` : leader)
type RecordStatusData = { state?: string; current_episode: number; total_episodes: number; phase: string; progress: number }
type DemoStatus = {
  running: boolean; state: string; phase: string; episode: number; episodes: number
  cycle_s: number; cycle_plan_s: number; leader: string; error: string
}

const VCODECS = ['auto', 'libsvtav1', 'h264', 'hevc', 'h264_nvenc', 'libx264']

// 정지 요청을 기다리는 시간 — 서버의 저장 대기(recording.GRACEFUL_STOP_S = 60초)보다 길어야 한다
const STOP_WAIT_MS = 90_000

// 백엔드가 `play_sounds=false`로 녹화를 돌리므로(컨테이너엔 스피커가 없다) lerobot_record가
// spd-say로 내려던 안내를 여기서 대신 읽는다. lerobot_record.py의 log_say() 호출 5곳과 맞춘 목록.
const SPEAKABLE_PATTERNS = [
  /Recording episode \d+/,
  /Reset the environment/,
  /Re-record episode/,
  /Stop recording/,
  /Exiting/,
]

function extractSpeech(line: string): string | null {
  for (const re of SPEAKABLE_PATTERNS) {
    const m = line.match(re)
    if (m) return m[0]
  }
  return null
}

function formatElapsed(ms: number): string {
  const totalSec = Math.floor(ms / 1000)
  const m = Math.floor(totalSec / 60)
  const s = totalSec % 60
  return `${m}:${String(s).padStart(2, '0')}`
}

export default function RecordingPage() {
  const t = useT()
  // [수집 | 시나리오] — 시나리오 설계기(feature/scenario-designer.md)는 처음 열 때 붙이고, 탭을
  // 오가도 설계 중인 값이 날아가지 않게 감추기만 한다. 수집 화면도 같은 이유로 감추기만 한다.
  const [tab, setTab] = useState<'record' | 'scenario'>('record')
  const [scenarioOpened, setScenarioOpened] = useState(false)
  const { notify, confirm: askConfirm } = useSystemMessage()
  const [followers, setFollowers] = useState<ReadyArm[]>([])
  const [leaders, setLeaders] = useState<ReadyArm[]>([])
  // SO-101 리더 — robotd 등록부(/robots/ready)에 없다. so101d 가 연결·캘리브레이션
  // 완료한 팔만 Leader 선택지에 얹는다. 고르면 teleop_type 이 so101_leader 가 된다
  // (플러그인 so101_leader_shm 이 정합 기준 관절 매칭을 LeRobot 안에서 돌린다).
  const [so101Leaders, setSo101Leaders] = useState<ReadyArm[]>([])
  // 카메라는 **스트림 이름**으로 부른다 — 등록되고 연결된 것만 고를 수 있다.
  const { streams, loaded: streamsLoaded, connect: connectStreams, connecting } = useCameraStreams()

  // 설정
  // 모든 설정값을 localStorage에서 복원
  const _saved = (() => { try { return JSON.parse(localStorage.getItem('piper_record_settings') || '{}') } catch { return {} } })()
  const [followerPort, setFollowerPort] = useState(_saved.followerPort || '')
  const [leaderPort, setLeaderPort] = useState(_saved.leaderPort || '')
  // 양팔 (feature/bimanual.md 2단계) — 좌/우는 등록(side)에서 프리필한다
  const [armMode, setArmMode] = useState<'single' | 'bimanual'>(_saved.armMode || 'single')
  const [leftFollower, setLeftFollower] = useState(_saved.leftFollower || '')
  const [rightFollower, setRightFollower] = useState(_saved.rightFollower || '')
  const [leftLeader, setLeftLeader] = useState(_saved.leftLeader || '')
  const [rightLeader, setRightLeader] = useState(_saved.rightLeader || '')
  const [cameraMapping, setCameraMapping] = useState<Record<string, string>>(_saved.cameraMapping || {})
  const [cameraProfile, setCameraProfile] = useState<string>(_saved.cameraProfile || '')
  // ⚠ **무접두사 카메라는 전부 왼팔로 간다.** 규칙은 아래에 적혀 있지만, 그
  //   결과로 오른팔이 카메라 없이 녹화되는 것은 아무도 말해주지 않았다 —
  //   실제로 `two_arm_test` 가 `left_top`·`left_hand` 둘뿐인 채로 남았다.
  //   정책은 못 본 팔을 학습할 수 없고, 그 사실은 추론 때야 드러난다.
  const rightArmBlind = armMode === 'bimanual'
    && Object.entries(cameraMapping).some(([, id]) => id)
    && !Object.entries(cameraMapping).some(([k, id]) => id && k.startsWith('right_'))
  const [camWidth, setCamWidth] = useState(_saved.camWidth ?? 480)
  const [camHeight, setCamHeight] = useState(_saved.camHeight ?? 360)
  const [repoId, setRepoId] = useState(_saved.repoId || '')
  // 네임스페이스를 제안하려고 HF 로그인 사용자를 읽는다 (없으면 안내만)
  const [hfUser, setHfUser] = useState('')
  const [singleTask, setSingleTask] = useState(_saved.singleTask || '')
  // 데이터셋 제목·설명 — 정지 시 meta/piper_notes.json 사이드카로 남는다 (백엔드).
  // 제목이 사이드카의 name 이다 — 목록·허브 카드가 이 이름을 쓴다.
  const [title, setTitle] = useState(_saved.title || '')
  const [description, setDescription] = useState(_saved.description || '')
  const [numEpisodes, setNumEpisodes] = useState(_saved.numEpisodes ?? 50)
  // 시나리오 계획을 따른다 (feature/scenario-designer.md §9) — 설계는 시나리오 탭의 마지막 것.
  // 켜면 task 와 에피소드 수는 계획이 정한다.
  const [followScenario, setFollowScenario] = useState<boolean>(_saved.followScenario ?? false)
  // 첫 에피소드 전에 [준비 완료]를 기다린다 — LeRobot 은 시작하자마자 찍어서 판을 놓을 틈이 없었다
  const [waitFirst, setWaitFirst] = useState<boolean>(_saved.waitFirst ?? true)
  // 준비 대기 상한(초) — 지나면 [준비 완료] 없이 첫 에피소드를 찍는다. 0 이면 [준비 완료]까지
  const [waitFirstS, setWaitFirstS] = useState<number>(_saved.waitFirstS ?? 0)
  // 시뮬 스크립트 시연 — 사람 대신 프로그램이 리더를 민다 (feature/sim-env.md 4단계).
  // 조종 창과 **같은 리더 세그먼트**를 쓰므로 수집 쪽은 아무것도 안 바뀐다.
  const [demo, setDemo] = useState<DemoStatus | null>(null)
  const [fps, setFps] = useState(_saved.fps ?? 15)
  const [episodeTime, setEpisodeTime] = useState(_saved.episodeTime ?? 60)
  const [resetTime, setResetTime] = useState(_saved.resetTime ?? 60)
  const [streamingEncoding, setStreamingEncoding] = useState(_saved.streamingEncoding ?? true)
  const [vcodec, setVcodec] = useState(_saved.vcodec || 'auto')
  const [encoderThreads, setEncoderThreads] = useState(_saved.encoderThreads ?? 4)
  const [encoderQueue, setEncoderQueue] = useState(_saved.encoderQueue ?? 100)
  const [pushToHub, setPushToHub] = useState(_saved.pushToHub ?? true)
  const [webPreview, setWebPreview] = useState(_saved.webPreview ?? true)
  // 서버(컨테이너)엔 스피커가 없어 음성 안내를 브라우저에서 대신 재생한다
  const [voiceEnabled, setVoiceEnabled] = useState(_saved.voiceEnabled ?? true)
  const [resume, setResume] = useState(false)
  const [cliArgs, setCliArgs] = useState('')
  const [cliEdited, setCliEdited] = useState(false)
  const [datasetExists, setDatasetExists] = useState<{ exists: boolean; size_mb: number } | null>(null)
  const [checkTrigger, setCheckTrigger] = useState(0)

  // 실행 상태
  const [recordState, setRecordState] = useState<ProcessState>('idle')
  const [status, setStatus] = useState<RecordStatusData | null>(null)
  const [logs, setLogs] = useState<string[]>([])
  const MAX_LOGS = 500

  const isRunning = recordState === 'running' || recordState === 'starting' || recordState === 'stopping'

  // 현재 에피소드 경과 시간 — 백엔드가 episode_N 시작 시각을 안 주므로
  // "Recording episode N" 로그로 phase가 recording 되는 순간을 여기서 기준삼는다
  const [episodeElapsedMs, setEpisodeElapsedMs] = useState(0)
  const episodeStartRef = useRef<number | null>(null)
  const episodeSeenRef = useRef<number | null>(null)

  useEffect(() => {
    if (status?.phase === 'recording') {
      if (episodeSeenRef.current !== status.current_episode) {
        episodeSeenRef.current = status.current_episode
        episodeStartRef.current = Date.now()
        setEpisodeElapsedMs(0)
      }
    } else {
      episodeStartRef.current = null
      episodeSeenRef.current = null
    }
  }, [status?.phase, status?.current_episode])

  useEffect(() => {
    if (status?.phase !== 'recording') return
    const id = setInterval(() => {
      if (episodeStartRef.current !== null) setEpisodeElapsedMs(Date.now() - episodeStartRef.current)
    }, 250)
    return () => clearInterval(id)
  }, [status?.phase])

  // 리셋 남은 시간 — 플러그인 카드의 [다시 찍기] 같은 "리셋 시간 안에만" 되는 버튼에 붙인다.
  // 경과 시간과 같은 방식: 백엔드가 리셋 시작 시각을 안 주므로 phase 가 resetting 이 되는 순간을 기준으로 삼는다.
  const resetStartRef = useRef<number | null>(null)
  const [resetLeftS, setResetLeftS] = useState<number | null>(null)
  useEffect(() => {
    if (status?.phase !== 'resetting') { resetStartRef.current = null; setResetLeftS(null); return }
    if (resetStartRef.current === null) resetStartRef.current = Date.now()
    const tick = () => setResetLeftS(Math.max(0, resetTime - (Date.now() - (resetStartRef.current ?? Date.now())) / 1000))
    tick()
    const id = setInterval(tick, 250)
    return () => clearInterval(id)
  }, [status?.phase, status?.current_episode, resetTime])

  // 배타 규칙은 백엔드 exclusivity.py 한 곳에만 있다
  const { isBlocked, blockedBy, refresh: refreshActivity } = useActivity()

  const { connected } = useWebSocket('/ws', {
    onMessage: useCallback((msg: WsMessage) => {
      if (isStateMessage(msg.type)) refreshActivity()
      if (msg.type === 'record_state') {
        setRecordState(msg.data as ProcessState)
        // 녹화 종료 시 데이터셋 존재 재확인 트리거
        if (msg.data === 'idle' || msg.data === 'error') {
          setCheckTrigger(n => n + 1)
        }
      }
      else if (msg.type === 'record_status') setStatus(msg.data as RecordStatusData)
      else if (msg.type === 'record_log') {
        const line = msg.data as string
        setLogs((prev) => {
          const next = [...prev, line]
          return next.length > MAX_LOGS ? next.slice(-MAX_LOGS) : next
        })
        if (voiceEnabled && 'speechSynthesis' in window) {
          const speech = extractSpeech(line)
          if (speech) window.speechSynthesis.speak(new SpeechSynthesisUtterance(speech))
        }
      }
    }, [refreshActivity, voiceEnabled]),
  })

  // 저장돼 있던 매핑(옛 장치 id·옛 이름)을 현재 스트림 이름으로 맞춘다. 서버도 둘 다 받지만
  // 화면은 이름으로 그려야 선택기가 "골라져 있음"을 보여준다.
  useEffect(() => {
    if (streamsLoaded) setCameraMapping((prev) => normalizeMapping(prev, streams))
  }, [streamsLoaded, streams])

  const connectIdle = async (deviceIds: string[]) => {
    const failed = await connectStreams(deviceIds)
    for (const f of failed) notify({ level: 'error', text: f.reason, source: t('카메라') })
  }

  useEffect(() => {
    api.get<ReadyArm[]>('/robots/ready').then((all) => {
      setFollowers(all.filter(a => a.role === 'follower'))
      setLeaders(all.filter(a => a.role === 'leader'))
    }).catch(() => {})
    api.get<{ serial?: { attached?: { arm: string; running: boolean; calibrated: boolean; side?: string } | null }[] }>('/robots/ports')
      .then((r) => setSo101Leaders((r.serial ?? [])
        .filter((sp) => sp.attached?.running && sp.attached.calibrated)
        .map((sp) => ({ iface: sp.attached!.arm, role: 'leader',
                        side: (sp.attached!.side || null) as ReadyArm['side'] } as ReadyArm))))
      .catch(() => {})
    api.get<{ username: string }>('/hub/whoami').then((r) => setHfUser(r.username || '')).catch(() => {})
    // ⚠ `status`(phase) 도 여기서 복원한다. WS 푸시는 **단계가 바뀔 때만** 오므로
    //   리셋 대기 중에 다른 페이지를 갔다 오면 다음 푸시가 올 계기가 없다 —
    //   `status` 가 null 로 남아 "준비 완료" 녹색 버튼이 사라졌다 (실기 보고).
    //   REST 미러가 WS 와 같은 모양을 주니 둘 다 여기서 채운다.
    api.get<RecordStatusData>('/recording/status').then((s) => {
      setRecordState(s.state as ProcessState)
      setStatus(s)
    }).catch(() => {})
  }, [])

  // 좌/우 프리필 — 등록(side)이 정본이라 화면은 채워 줄 뿐이다 (RobotsPage 에서 지정)
  useEffect(() => {
    setLeftFollower((v: string) => v || followers.find(a => a.side === 'left')?.iface || '')
    setRightFollower((v: string) => v || followers.find(a => a.side === 'right')?.iface || '')
    setLeftLeader((v: string) => v || leaders.find(a => a.side === 'left')?.iface || '')
    setRightLeader((v: string) => v || leaders.find(a => a.side === 'right')?.iface || '')
  }, [followers, leaders])

  // 단팔/양팔 공용 팔 페이로드 — 시작과 미리보기가 같은 것을 보내야 한다
  const armPayload = armMode === 'bimanual'
    ? {
        robot_type: 'bi_piper_follower', teleop_type: 'bi_piper_leader',
        robot_ports: [leftFollower, rightFollower],
        teleop_ports: [leaderOf(leftLeader, leftFollower), leaderOf(rightLeader, rightFollower)],
      }
    : {
        robot_port: followerPort, teleop_port: leaderOf(leaderPort, followerPort),
        ...(so101Leaders.some((a) => a.iface === leaderPort) ? { teleop_type: 'so101_leader' } : {}),
      }

  // 설정값 변경 시 localStorage에 통합 저장
  useEffect(() => {
    localStorage.setItem('piper_record_settings', JSON.stringify({
      followerPort, leaderPort, cameraMapping, cameraProfile, camWidth, camHeight,
      armMode, leftFollower, rightFollower, leftLeader, rightLeader,
      repoId, singleTask, title, description, numEpisodes, fps, episodeTime, resetTime,
      streamingEncoding, vcodec, encoderThreads, encoderQueue, pushToHub, webPreview, voiceEnabled, followScenario, waitFirst, waitFirstS,
    }))
  }, [followerPort, leaderPort, cameraMapping, cameraProfile, camWidth, camHeight, armMode, leftFollower, rightFollower, leftLeader, rightLeader, repoId, singleTask, title, description, numEpisodes, fps, episodeTime, resetTime, streamingEncoding, vcodec, encoderThreads, encoderQueue, pushToHub, webPreview, voiceEnabled, followScenario, waitFirst, waitFirstS])

  // 데이터셋 존재 여부 확인
  useEffect(() => {
    if (!repoId || repoId.split('/').length < 2) { setDatasetExists(null); return }
    api.get<{ exists: boolean; size_mb: number }>(`/recording/check-dataset/${repoId}`)
      .then(setDatasetExists).catch(() => setDatasetExists(null))
  }, [repoId, checkTrigger])

  const handleDeleteDataset = async () => {
    if (!repoId || !await askConfirm(t('"{repoId}" 데이터셋을 삭제하시겠습니까? 복구할 수 없습니다.', { repoId: String(repoId) }))) return
    try {
      await api.delete(`/recording/delete-dataset/${repoId}`)
      setDatasetExists({ exists: false, size_mb: 0 })
      setLogs(prev => [...prev, t('[INFO] 데이터셋 {repoId} 삭제 완료', { repoId: String(repoId) })])
    } catch { setLogs(prev => [...prev, t('[ERROR] 데이터셋 삭제 실패')]) }
  }

  // 카메라 매핑 JSON 빌드 (preview/start 공용)
  // 카메라 JSON 조립은 **백엔드가 한다** (`services/camera_config.py`).
  // 여기서 조립하면 백엔드 설정(`camera_transport`)을 몰라 녹화만 옛 경로를 탄다.
  // 매핑과 해상도만 보낸다.

  // CLI 미리보기
  useEffect(() => {
    if (cliEdited || !repoId) return
    api.post<{ command: string }>('/recording/preview', {
      ...armPayload,
      camera_mapping: cameraMapping,
      camera_width: camWidth, camera_height: camHeight, camera_fps: fps,
      repo_id: repoId, single_task: singleTask,
      num_episodes: numEpisodes, fps, episode_time_s: episodeTime, reset_time_s: resetTime,
      streaming_encoding: streamingEncoding, vcodec, encoder_threads: encoderThreads, encoder_queue_maxsize: encoderQueue, push_to_hub: pushToHub, resume,
    }).then(r => setCliArgs(r.command)).catch(() => {})
  }, [followerPort, leaderPort, armMode, leftFollower, rightFollower, leftLeader, rightLeader, cameraMapping, repoId, singleTask, numEpisodes, fps, episodeTime, resetTime, streamingEncoding, vcodec, pushToHub, resume, cliEdited])

  // 자세 조종을 리더로 고른 팔 — 그 팔의 줄을 이 화면에 띄운다(시작·정합·녹화 중 상태)
  const poseFollowers = (armMode === 'bimanual'
    ? [{ iface: leftFollower, label: leftFollower, side: 'left', leader: leftLeader },
       { iface: rightFollower, label: rightFollower, side: 'right', leader: rightLeader }]
    : [{ iface: followerPort, label: followerPort, side: null, leader: leaderPort }]
  ).filter((f) => f.iface && f.leader === POSE_LEADER)
  // 자세 소스가 있을 때만 리더 선택지에 얹는다 (로봇 페이지의 [자세 조종] 과 같은 규칙)
  const [poseSources, setPoseSources] = useState(0)
  useEffect(() => {
    if (isRunning || tab !== 'record') return
    const tick = () => api.get<{ sources: unknown[] }>('/leader/pose/sources')
      .then((r) => setPoseSources(r.sources.length)).catch(() => {})
    tick()
    const iv = window.setInterval(tick, 3000)
    return () => window.clearInterval(iv)
  }, [isRunning, tab])
  const poseOption = (current: string) => (poseSources > 0 || current === POSE_LEADER) && (
    <option value={POSE_LEADER}>{poseSources > 0 ? t('자세 조종 (손잡이)') : t('자세 조종 (소스 없음)')}</option>
  )

  const recordBlockedBy = blockedBy('recording')
  // LeRobot 은 `repo_id.split("/")` 를 2개로 언패킹한다. 슬래시가 없으면 녹화 시작
  // 직후 ValueError 로 죽는데, 그땐 이미 팔·카메라를 다 잡은 뒤라 원인을 알기 어렵다.
  // 백엔드 `hf_layout.repo_id_error` 와 같은 규칙을 여기서도 미리 알려준다.
  const repoIdError = (() => {
    const v = repoId.trim()
    if (!v) return null                                   // 비어 있으면 그냥 시작 불가
    if (!v.includes('/')) return t('\'네임스페이스/이름\' 형식이어야 합니다 — 예: {hfUser}/{v}', { hfUser: hfUser || 'my-org', v: String(v) })
    if (v.split('/').length > 2) return t('슬래시는 하나만 쓸 수 있습니다')
    if (!/^[A-Za-z0-9][A-Za-z0-9._-]*\/[A-Za-z0-9][A-Za-z0-9._-]*$/.test(v))
      return t('영문·숫자와 -_. 만 쓸 수 있고 각 부분은 영문·숫자로 시작해야 합니다')
    return null
  })()

  const armsChosen = armMode === 'bimanual'
    ? !!leftFollower && !!rightFollower && !!leftLeader && !!rightLeader
    : !!followerPort && !!leaderPort
  // 시연 상태 — 시뮬 팔을 리더 없이 모는 중일 때만 본다(그 외에는 물어볼 이유가 없다)
  const simDemoable = leaderPort === 'web_leader1' && followerPort.startsWith('sim_')
  useEffect(() => {
    if (!simDemoable) { setDemo(null); return }
    const tick = () => api.get<DemoStatus>('/sim/demo/status').then(setDemo).catch(() => {})
    tick()
    const iv = window.setInterval(tick, 1000)
    return () => window.clearInterval(iv)
  }, [simDemoable])

  const toggleDemo = useCallback(async () => {
    try {
      if (demo?.running) { setDemo(await api.post<DemoStatus>('/sim/demo/stop')) ; return }
      // ⚠ 수집 중이면 릴레이를 **안 켠다** — 녹화 프로세스가 팔로워 세그먼트를 쥐고 있어
      //   둘이 같이 못 쥔다. 수집 전이면 켜서 눈으로 보고 시작할 수 있게 한다.
      setDemo(await api.post<DemoStatus>('/sim/demo/start',
        { episodes: numEpisodes, relay: !isRunning, randomize: true }))
    } catch (e) {
      setDemo((d) => ({ ...(d ?? {} as DemoStatus), error: e instanceof Error ? e.message : t('시연 실패') }))
    }
  }, [demo, numEpisodes, isRunning, t])

  // 시나리오 탭에서 고친 설계를 탭을 오갈 때마다 다시 읽는다 (그 탭이 브라우저에 적어 둔다)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const scenarioDesign = useMemo(() => storedDesign(), [tab])
  const scenarioOn = followScenario && !!scenarioDesign
  const scenario = useScenarioProgress(isRunning)
  const scenarioLive = isRunning && !!scenario?.active && !!scenario.recording
  // 정지 직후 요약 (§8-3) — 실패로 표시한 것이 있으면 "아직 안 정했다" 를 바로 말한다
  const navigate = useNavigate()
  const [scenarioEnded, setScenarioEnded] = useState<{ repo: string; saved: number; failed: number; finished: boolean } | null>(null)
  const wasScenarioLive = useRef(false)
  useEffect(() => {
    if (scenarioLive) { wasScenarioLive.current = true; setScenarioEnded(null); return }
    if (isRunning || !wasScenarioLive.current) return
    wasScenarioLive.current = false
    api.get<{ active: boolean; session?: { saved: number; failed: number }; finished?: boolean }>('/recording/scenario')
      .then(d => {
        if (d.active && d.session) {
          setScenarioEnded({ repo: repoId, saved: d.session.saved, failed: d.session.failed, finished: !!d.finished })
        }
      }).catch(() => {})
  }, [scenarioLive, isRunning, repoId])

  const canStart = armsChosen && !!repoId && !repoIdError && (scenarioOn || !!singleTask) && !isRunning && !isBlocked('recording')

  const handleStart = async () => {
    try {
      if (cliEdited) {
        // custom 미지원 — preview에서 빌드된 args 사용
      }
      const r = await api.post<{
        camera_profile?: { warnings?: string[] } | null
        arm_reset?: { warnings?: string[] } | null
        scenario?: { remaining: number; done: number; total: number } | null
      }>('/recording/start', {
        ...armPayload,
        camera_mapping: cameraMapping,
        camera_profile: cameraProfile,
        camera_width: camWidth, camera_height: camHeight, camera_fps: fps,
        repo_id: repoId, single_task: singleTask,
        title, description,
        num_episodes: numEpisodes, fps, episode_time_s: episodeTime, reset_time_s: resetTime,
        streaming_encoding: streamingEncoding, vcodec, encoder_threads: encoderThreads, encoder_queue_maxsize: encoderQueue, push_to_hub: pushToHub, resume,
        web_preview: webPreview,
        wait_first: waitFirst, wait_first_s: waitFirstS,
        scenario: scenarioOn && scenarioDesign ? designRequest(scenarioDesign) : undefined,
      }, { timeoutMs: 60_000 })
      if (r.scenario) {
        notify({ level: 'info', source: t('시나리오'), text: r.scenario.done
          ? t('시나리오: 시도 {total}개 중 {done}개는 이미 찍었습니다 — 남은 {remaining}개를 이어 찍습니다', r.scenario)
          : t('시나리오: 시도 {remaining}개', r.scenario) })
      }
      // 프로파일이 못 덮은 카메라, 리셋이 드러낸 관절 슬립 — 막을 일은 아니지만
      // 시작 전에 알아야 한다. 문구는 백엔드가 만든다.
      for (const w of r.camera_profile?.warnings ?? [])
        notify({ level: 'warn', text: w, source: t('녹화') })
      for (const w of r.arm_reset?.warnings ?? [])
        notify({ level: 'warn', text: w, source: t('녹화') })
    } catch (e) {
      const msg = e instanceof Error ? e.message : t('알 수 없는 오류')
      setLogs(prev => [...prev, `[ERROR] ${msg}`])
    }
  }

  // 정지는 즉시 끝나지 않는다 — `escape` 를 받은 LeRobot 이 현재 에피소드를
  // 데이터셋에 쓰고 비디오를 인코딩한 뒤에야 종료한다(60초 에피소드면 수 초).
  // 버튼이 멈춘 것처럼 보이지 않게 진행 중임을 알린다.
  const [stopping, setStopping] = useState(false)
  // 녹화 중 task 변경 — 에피소드 경계에서만 반영된다
  const [taskDraft, setTaskDraft] = useState('')
  const [liveTask, setLiveTask] = useState('')
  const [taskMsg, setTaskMsg] = useState('')
  const handleTaskChange = async () => {
    const task = taskDraft.trim()
    if (!task) return
    try {
      await api.post('/recording/task', { task })
      setLiveTask(task)
      setTaskDraft('')
      setTaskMsg(t('다음 에피소드부터 "{task}" 로 기록됩니다', { task }))
    } catch (e) {
      setTaskMsg(t('변경 실패: {message}', { message: (e as Error).message }))
    }
  }
  // ⚠ 조용히 실패하지 않는다. 실기(2026-09-14): 탭에 요청이 수백 개 쌓여 세 버튼의 요청이 브라우저
  //   밖으로 나가지도 못했는데(ERR_INSUFFICIENT_RESOURCES) 화면은 아무 말이 없었다 — 사용자는
  //   "정지가 안 된다"만 봤다. 실패 이유를 알림으로 띄운다(같은 id 라 쌓이지 않는다).
  const control = async <T,>(path: string, label: string, timeoutMs = 10_000): Promise<T | undefined> => {
    try { return await api.post<T>(path, undefined, { timeoutMs }) }
    catch (e) {
      notify({ id: 'record-control', level: 'error', source: t('수집'),
               text: t('{label} 요청 실패: {message} — 페이지를 새로 고친 뒤 다시 시도하세요', { label, message: (e as Error).message }) })
    }
  }
  // ⚠ 정지는 서버가 에피소드 저장을 **최대 60초**(recording.GRACEFUL_STOP_S) 기다린 뒤에 답한다. 다른 제어처럼
  //   10초에 끊으면 저장이 잘 되고 있어도 "정지 요청 실패" 가 떠서, 정지가 안 되는 줄 알고 또 누르게 된다(실기 2026-10-29).
  const handleStop = async () => {
    setStopping(true)
    try {
      const r = await control<{ uploading?: boolean }>('/recording/stop', t('정지'), STOP_WAIT_MS)
      if (r?.uploading) {
        notify({ id: 'record-control', level: 'info', source: t('수집'),
                 text: t('에피소드는 저장됐습니다 — 허브에 올리는 중이고, 끝나면 녹화가 닫힙니다') })
      }
    } finally { setStopping(false) }
  }
  const handleSkip = () => control('/recording/skip', t('저장하고 다음'))
  const handleRerecord = () => control('/recording/rerecord', t('재녹화'))

  // ESC = 정지. 버튼 라벨은 오래전부터 "(ESC)" 라고 말했는데 처리기가 없었다(실기 2026-09-14).
  // 수집 중에만, 입력 칸에 타이핑 중이 아닐 때만.
  useEffect(() => {
    if (!isRunning) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      const t = e.target as HTMLElement | null
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return
      e.preventDefault(); void handleStop()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isRunning])

  return (
    <div className="space-y-6">
      <div className="flex items-center gap-4">
        <h1 className="text-2xl font-bold">{t('데이터 수집')}</h1>
        <div className="flex overflow-hidden rounded-lg border border-neutral-700 text-sm">
          {([['record', t('수집')], ['scenario', t('시나리오')]] as const).map(([k, label]) => (
            <button key={k} onClick={() => { setTab(k); if (k === 'scenario') setScenarioOpened(true) }}
              className={`px-4 py-1.5 ${tab === k
                ? 'bg-neutral-700 text-white' : 'bg-neutral-900 text-neutral-400 hover:text-white'}`}>
              {label}
            </button>
          ))}
        </div>
        <div className="ml-auto flex items-center gap-3">
          <span className={`w-2 h-2 rounded-full ${connected ? 'bg-green-500' : 'bg-red-500'}`} />
          {isRunning && (
            <span className="px-2 py-0.5 rounded text-xs font-medium bg-green-500/20 text-green-400">{recordState}</span>
          )}
        </div>
      </div>

      {scenarioOpened && (
        <div className={tab === 'scenario' ? '' : 'hidden'}><ScenarioDesigner /></div>
      )}

      <div className={tab === 'record' ? 'space-y-6' : 'hidden'}>
      {!isRunning ? (
        <>
          {scenarioEnded && (
            <div className={`rounded-lg border p-3 flex flex-wrap items-center gap-3 text-sm ${scenarioEnded.failed
              ? 'border-amber-500/40 bg-amber-500/10' : 'border-neutral-700 bg-neutral-800'}`}>
              <span className="text-neutral-200">
                {scenarioEnded.finished ? t('계획을 다 찍었습니다.') : t('시나리오 수집을 멈췄습니다.')}{' '}
                {t('이번 수집: 시도 {saved}개 저장', { saved: scenarioEnded.saved })}
              </span>
              {scenarioEnded.failed > 0 && (
                <>
                  <span className="text-amber-300">
                    {t('실패로 표시한 에피소드 {failed}개 — 학습에 넣을지 아직 안 정했습니다', { failed: scenarioEnded.failed })}
                  </span>
                  <button onClick={() => navigate(`/episodes?dataset=${encodeURIComponent(scenarioEnded.repo)}&scenario=pending`)}
                    className="px-3 py-1 rounded bg-amber-600 hover:bg-amber-500 text-white text-xs">{t('지금 정하기')}</button>
                </>
              )}
              <button onClick={() => setScenarioEnded(null)} className="ml-auto text-xs text-neutral-400 hover:text-white">
                {t('닫기')}
              </button>
            </div>
          )}
          {/* 설정 화면 — 로봇·데이터셋을 한 줄에 나란히 두고,
              로그와 CLI 는 가로를 다 쓴다. 예전에는 2:1 세로 분할이라
              로그가 좁고 길게 눌려 한 줄이 자꾸 접혔다. */}
          <div {...twoColumns([1, 1], [420, 420])}>
          {/* 로봇 선택 */}
          <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4 space-y-2">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold">{t('로봇')}</h3>
              <div className="flex gap-3 text-xs text-neutral-300">
                <label className="flex items-center gap-1 cursor-pointer">
                  <input type="radio" name="recArmMode" checked={armMode === 'single'}
                    onChange={() => { setArmMode('single'); setCliEdited(false) }} className="accent-blue-500" />
                  {t('단팔')}
                </label>
                <label className="flex items-center gap-1 cursor-pointer">
                  <input type="radio" name="recArmMode" checked={armMode === 'bimanual'}
                    onChange={() => { setArmMode('bimanual'); setCliEdited(false) }} className="accent-blue-500" />
                  {t('양팔')}
                </label>
              </div>
            </div>
            {armMode === 'single' ? (
            <div className="grid grid-cols-2 gap-2">
              <div>
                <label className="text-xs text-neutral-400">Follower</label>
                <select value={followerPort} onChange={e => { setFollowerPort(e.target.value); setCliEdited(false) }}
                  className="w-full px-2 py-1.5 rounded bg-neutral-900 border border-neutral-700 text-sm text-neutral-100">
                  <option value="">{t('선택...')}</option>
                  {followers.map(a => <option key={a.iface} value={a.iface}>{a.iface}</option>)}
                </select>
              </div>
              <div>
                <label className="text-xs text-neutral-400">{t('Leader (텔레오퍼레이션)')}</label>
                <select value={leaderPort} onChange={e => { setLeaderPort(e.target.value); setCliEdited(false) }}
                  className="w-full px-2 py-1.5 rounded bg-neutral-900 border border-neutral-700 text-sm text-neutral-100">
                  <option value="">{t('선택...')}</option>
                  {leaders.map(a => <option key={a.iface} value={a.iface}>{a.iface}</option>)}
                  {so101Leaders.map(a => <option key={a.iface} value={a.iface}>{a.iface} (SO-101)</option>)}
                  {/* 게이트웨이 리더 — 장치가 아니라 리더 종류다. 녹화 프로세스는
                      piper_leader_shm 으로 그 세그먼트를 읽을 뿐 **누가 쓰는지는 안 본다**:
                      조종 창(사람)이든 스크립트 시연(시뮬)이든 같은 자리다
                      (feature/web-leader.md §6, feature/sim-env.md 4단계) */}
                  <option value="web_leader1">{t('게이트웨이 리더 (조종 창 · 시뮬 시연)')}</option>
                  {poseOption(leaderPort)}
                </select>
                {leaderPort === 'web_leader1' && (
                  <button type="button" onClick={() => window.open(`/teleop?follower=${encodeURIComponent(followerPort)}`, 'piper-teleop', 'popup,width=1280,height=820')}
                    disabled={!followerPort}
                    className="mt-1 w-full px-2 py-1 text-xs rounded bg-purple-800 hover:bg-purple-700 text-white disabled:opacity-40">
                    {t('조종 창 열기')}
                  </button>
                )}
                {simDemoable && (
                  // 스크립트 시연 — 사람 대신 프로그램이 같은 리더를 민다. 20 에피소드를
                  // 사람이 앉아서 20번 집어 넣는 대신 4분에 모은다.
                  <div className="mt-1 space-y-1">
                    <button type="button" onClick={toggleDemo}
                      className={`w-full px-2 py-1 text-xs rounded text-white ${
                        demo?.running ? 'bg-amber-700 hover:bg-amber-600' : 'bg-teal-800 hover:bg-teal-700'}`}>
                      {demo?.running
                        ? t('시연 정지 — {episode}/{episodes} · {phase}', { episode: demo.episode, episodes: demo.episodes, phase: demo.phase || t('준비') })
                        : t('시연 시작 (사람 대신 프로그램이 조종)')}
                    </button>
                    {demo?.error && <p className="text-[11px] text-red-400">{demo.error}</p>}
                    {demo && !demo.running && episodeTime > demo.cycle_plan_s * 1.5 && (
                      // ⚠ 에피소드 시간이 한 바퀴보다 훨씬 길면 한 에피소드에 여러 바퀴가
                      //   담긴다 — 정책은 "집어 넣고 또 집어 넣는" 것을 한 동작으로 배운다
                      <p className="text-[11px] text-amber-300">
                        {t.rich('한 바퀴가 약 {cycle_plan_s}초입니다 — 에피소드 시간({episodeTime}초)을 그에 맞추지 않으면 한 에피소드에 여러 바퀴가 담깁니다.', {
                          cycle_plan_s: demo.cycle_plan_s,
                          episodeTime,
                        })}
                      </p>
                    )}
                    <p className="text-[11px] text-neutral-500">
                      {isRunning
                        ? t('수집 중이라 발행만 합니다 — 팔은 녹화 프로세스가 움직입니다.')
                        : t('큐브를 무작위로 놓고 집어 통에 넣기를 반복합니다. 수집을 시작하면 그대로 기록됩니다.')}
                    </p>
                  </div>
                )}
              </div>
            </div>
            ) : (
            <div className="grid grid-cols-2 gap-2">
              {([
                { label: t('왼팔 Follower'), value: leftFollower, set: setLeftFollower, opts: followers },
                { label: t('오른팔 Follower'), value: rightFollower, set: setRightFollower, opts: followers },
                { label: t('왼팔 Leader'), value: leftLeader, set: setLeftLeader, opts: leaders, pose: true },
                { label: t('오른팔 Leader'), value: rightLeader, set: setRightLeader, opts: leaders, pose: true },
              ] as { label: string; value: string; set: (v: string) => void; opts: ReadyArm[]; pose?: boolean }[]).map(({ label, value, set, opts, pose }) => (
                <div key={label}>
                  <label className="text-xs text-neutral-400">{label}</label>
                  <select value={value} onChange={e => { set(e.target.value); setCliEdited(false) }}
                    className="w-full px-2 py-1.5 rounded bg-neutral-900 border border-neutral-700 text-sm text-neutral-100">
                    <option value="">{t('선택...')}</option>
                    {opts.map(a => <option key={a.iface} value={a.iface}>{a.iface}{a.side ? ` (${a.side === 'left' ? t('왼') : t('오른')})` : ''}</option>)}
                    {pose && poseOption(value)}
                  </select>
                </div>
              ))}
              <p className="col-span-2 text-[10px] text-neutral-500">
                {t('좌/우는 로봇 페이지의 등록(side)에서 프리필됩니다. 카메라 키는 left_/right_ 접두사로 팔에 배정되고, 무접두사(top 등)는 왼팔 소속이 됩니다.')}
              </p>
              {rightArmBlind && (
                <p className="col-span-2 rounded border border-amber-500/40 bg-amber-500/10
                              px-2 py-1.5 text-[11px] leading-relaxed text-amber-300">
                  {t.rich('{b} 지금 매핑은 전부 왼팔로 들어갑니다 — 정책은 오른팔이 무엇을 하는지 못 봅니다. 오른팔 카메라 키에 {code} 접두사를 붙이세요 (예: {code_2}).', {
                    b: <b>{t('오른팔에 배정된 카메라가 없습니다.')}</b>,
                    code: <code>right_</code>,
                    code_2: <code>right_hand</code>,
                  })}
                </p>
              )}
            </div>
            )}
            {/* 자세 조종 — 녹화 전에 시작해 두면(해제 상태) 수집 시작이 팔을 넘겨받는다 */}
            {poseFollowers.length > 0 && <PoseTeleopPanel followers={poseFollowers} />}
            {/* 그리퍼 힘 — 시작 전에만 고친다. 녹화 중에 바꾸면 한 데이터셋 안에서 잡는 힘이
                달라지고 그 차이는 프레임 어디에도 남지 않는다(백엔드도 거절한다). */}
            <div className="space-y-1 border-t border-neutral-700 pt-2 empty:hidden">
              {armMode === 'single'
                ? <GripperEffortSlider iface={followerPort} />
                : (<>
                    <GripperEffortSlider iface={leftFollower} label={t('그리퍼 힘 (왼팔)')} />
                    <GripperEffortSlider iface={rightFollower} label={t('그리퍼 힘 (오른팔)')} />
                  </>)}
            </div>
            {/* 카메라 */}
            {streams.length > 0 && (
              <div className="space-y-1 pt-2">
                <div className="flex items-center justify-between">
                  <label className="text-xs text-neutral-400">{t('카메라 매핑')}</label>
                  <div className="flex gap-1">
                    {([
                      { label: 'top', preset: { top: '' } },
                      { label: 'top+hand', preset: { top: '', hand: '' } },
                      { label: 'top+wrist', preset: { top: '', wrist: '' } },
                      { label: 'top+left+right', preset: { top: '', left_hand: '', right_hand: '' } },
                      { label: 'top+wrist+side', preset: { top: '', wrist: '', side: '' } },
                      { label: 'front+side', preset: { front: '', side: '' } },
                    ] as { label: string; preset: Record<string, string> }[]).map(({ label, preset }) => (
                      <button key={label} onClick={() => { setCameraMapping(preset); setCliEdited(false) }}
                        className="text-[10px] px-1.5 py-0.5 rounded bg-neutral-700 text-neutral-400 hover:text-white hover:bg-neutral-600">
                        {label}
                      </button>
                    ))}
                    <button onClick={() => {
                      const name = `cam${Object.keys(cameraMapping).length}`
                      setCameraMapping(prev => ({ ...prev, [name]: '' }))
                      setCliEdited(false)
                    }} className="text-[10px] px-1.5 py-0.5 rounded bg-blue-600/30 text-blue-400 hover:bg-blue-600 hover:text-white">{t('+ 추가')}</button>
                  </div>
                </div>
                <IdleStreams streams={streams} connecting={connecting} onConnect={connectIdle} />
                {Object.entries(cameraMapping).map(([name, devId], idx) => (
                  <div key={idx} className="flex items-center gap-1.5 text-xs">
                    <input type="text" value={name}
                      onChange={e => {
                        const newName = e.target.value
                        setCameraMapping(prev => {
                          const entries = Object.entries(prev).map(([k, v], i) => i === idx ? [newName, v] : [k, v])
                          return Object.fromEntries(entries)
                        })
                        setCliEdited(false)
                      }}
                      className="w-16 px-1.5 py-1 rounded bg-neutral-900 border border-neutral-700 text-neutral-100 font-mono" />
                    <CameraStreamSelect value={devId} streams={streams} placeholder={t('없음')}
                      onChange={(v) => { setCameraMapping(prev => ({ ...prev, [name]: v })); setCliEdited(false) }}
                      takenBy={(st) => Object.entries(cameraMapping).find(([k, v]) => v === st && k !== name)?.[0] ?? ''}
                      className="flex-1 min-w-0 px-2 py-1 rounded bg-neutral-900 border border-neutral-700 text-neutral-100" />
                    <button onClick={() => {
                      setCameraMapping(prev => {
                        const entries = Object.entries(prev).filter((_, i) => i !== idx)
                        return Object.fromEntries(entries)
                      })
                      setCliEdited(false)
                    }} className="text-red-400 hover:text-red-300 px-1">✕</button>
                  </div>
                ))}
                {/* 시작 직전에 노출·WB 를 이 프로파일로 한 번 밀어 넣는다 —
                    수집은 색·밝기가 곧 데이터셋 품질이다 */}
                <CameraProfilePicker value={cameraProfile} onChange={setCameraProfile} />
                {/* 카메라 해상도/FPS */}
                {Object.keys(cameraMapping).length > 0 && (
                  <div className="flex gap-2 pt-1">
                    {[
                      { label: 'W', val: camWidth, set: setCamWidth },
                      { label: 'H', val: camHeight, set: setCamHeight },
                    ].map(({ label, val, set }) => (
                      <div key={label} className="flex items-center gap-1 text-xs">
                        <span className="text-neutral-500">{label}</span>
                        <input type="number" value={val}
                          onChange={e => { set(Number(e.target.value)); setCliEdited(false) }}
                          className="w-14 px-1 py-0.5 rounded bg-neutral-900 border border-neutral-700 text-neutral-100 text-center" />
                      </div>
                    ))}
                    <div className="flex gap-1 ml-auto">
                      {[
                        { label: '480p', w: 640, h: 480 },
                        { label: '360p', w: 480, h: 360 },
                        { label: '240p', w: 320, h: 240 },
                      ].map(({ label, w, h }) => (
                        <button key={label} onClick={() => { setCamWidth(w); setCamHeight(h); setCliEdited(false) }}
                          className={`px-1.5 py-0.5 text-[10px] rounded ${camWidth === w ? 'bg-blue-600 text-white' : 'bg-neutral-700 text-neutral-400'}`}>
                          {label}
                        </button>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>

          {/* 데이터셋 설정 */}
          <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4 space-y-2">
            <h3 className="text-sm font-semibold">{t('데이터셋')}</h3>
            <div>
              <label className="text-xs text-neutral-400">Repo ID</label>
              {/* ⚠ 통째로 타이핑하면 `/` 를 빠뜨린다 — LeRobot 이 두 개로
                  언패킹하므로 녹화가 시작에서 죽는다. 네임스페이스는 고른다. */}
              <RepoIdInput value={repoId} uploads={pushToHub}
                onChange={(v) => { setRepoId(v); setCliEdited(false) }} />
              {repoIdError && (
                <div className="flex items-center justify-between gap-2 mt-1 px-2 py-1 rounded bg-red-500/10 border border-red-500/30 text-xs">
                  <span className="text-red-300">{repoIdError}</span>
                  {!repoId.includes('/') && (
                    <button onClick={() => { setRepoId(`${hfUser || 'my-org'}/${repoId.trim()}`); setCliEdited(false) }}
                      className="shrink-0 px-2 py-0.5 rounded bg-neutral-700 hover:bg-blue-600 text-neutral-300 hover:text-white text-[10px]">
                      {t('{hfUser}/ 붙이기', { hfUser: hfUser || 'my-org' })}
                    </button>
                  )}
                </div>
              )}
              {datasetExists?.exists && (
                <div className="flex items-center justify-between mt-1 px-2 py-1 rounded bg-amber-500/10 border border-amber-500/30 text-xs">
                  <span className="text-amber-300">{t('기존 데이터셋 존재 ({size_mb} MB) — 이어서 녹화됩니다', { size_mb: datasetExists.size_mb })}</span>
                  <button onClick={handleDeleteDataset}
                    className="px-2 py-0.5 rounded bg-red-600 hover:bg-red-500 text-white text-[10px]">
                    {t('삭제')}
                  </button>
                </div>
              )}
            </div>
            <div className="rounded border border-neutral-700 px-2 py-1.5 space-y-1">
              <label className="flex items-center gap-2 text-sm cursor-pointer">
                <input type="checkbox" checked={followScenario} onChange={e => setFollowScenario(e.target.checked)}
                  className="accent-blue-500" />
                {t('시나리오 계획 따르기')}
              </label>
              <div className="flex items-center gap-3 text-sm">
                <label className="flex items-center gap-2 cursor-pointer"
                  title={t('켜면 녹화를 시작해도 바로 찍지 않고, 판을 놓은 뒤 [준비 완료]를 눌러야 첫 에피소드를 찍는다')}>
                  <input type="checkbox" checked={waitFirst} onChange={e => setWaitFirst(e.target.checked)}
                    className="accent-blue-500" />
                  {t('첫 에피소드 전에 준비 대기')}
                </label>
                {waitFirst && (
                  <label className="flex items-center gap-1 text-xs text-neutral-400"
                    title={t('이 시간이 지나면 [준비 완료]를 누르지 않아도 첫 에피소드를 찍는다. 0 이면 [준비 완료]를 누를 때까지 기다린다')}>
                    {t('최대')}
                    <input type="number" value={waitFirstS} min={0} max={3600} step={10}
                      onChange={e => setWaitFirstS(Math.max(0, Math.round(Number(e.target.value) || 0)))}
                      className="w-16 px-1.5 py-0.5 rounded bg-neutral-900 border border-neutral-700 text-sm text-neutral-100" />
                    {t('초 (0 = 무제한)')}
                  </label>
                )}
              </div>
              {followScenario && (scenarioDesign ? (
                <p className="text-xs text-neutral-400">
                  {t('시나리오 탭의 설계로 — 시도 {episodes}개, 시드 {seed}. task 와 에피소드 수는 계획이 정하고, 같은 데이터셋이면 찍은 시도는 건너뜁니다', {
                    episodes: scenarioDesign.common.episodes, seed: scenarioDesign.seed })}
                </p>
              ) : (
                <p className="text-xs text-amber-300">{t('시나리오 탭에서 설계를 먼저 만드세요')}</p>
              ))}
            </div>
            <div>
              <label className="text-xs text-neutral-400">{t('Task 설명')}</label>
              <input type="text" value={scenarioOn ? '' : singleTask} disabled={scenarioOn}
                onChange={e => { setSingleTask(e.target.value); setCliEdited(false) }}
                placeholder={scenarioOn ? t('시도마다 계획이 정합니다') : 'Pick the cube and put in the box'}
                className="w-full px-3 py-1.5 rounded bg-neutral-900 border border-neutral-700 text-sm text-neutral-100 disabled:opacity-50" />
            </div>
            <div>
              <label className="text-xs text-neutral-400">{t('데이터셋 제목 (선택)')}</label>
              <input type="text" value={title}
                onChange={e => setTitle(e.target.value)}
                placeholder={t('사람이 읽는 이름 — 목록과 허브 카드에 repo id 대신 보입니다')}
                className="w-full px-3 py-1.5 rounded bg-neutral-900 border border-neutral-700 text-sm text-neutral-100" />
            </div>
            <div>
              <label className="text-xs text-neutral-400">{t('데이터셋 설명 (선택)')}</label>
              <textarea value={description} rows={2}
                onChange={e => setDescription(e.target.value)}
                placeholder={t('무엇을, 어떤 조건에서 — 정지할 때 데이터셋 옆에 남고, 허브 업로드 시 카드가 됩니다')}
                className="w-full px-3 py-1.5 rounded bg-neutral-900 border border-neutral-700 text-sm text-neutral-100" />
            </div>
            <div className="grid grid-cols-2 gap-2">
              {[
                { label: t('에피소드 수'), val: numEpisodes, set: setNumEpisodes, min: 1, max: 1000, off: scenarioOn },
                { label: 'FPS', val: fps, set: setFps, min: 10, max: 60 },
                { label: t('에피소드 시간(s)'), val: episodeTime, set: setEpisodeTime, min: 5, max: 300 },
                { label: t('리셋 시간(s)'), val: resetTime, set: setResetTime, min: 5, max: 300 },
              ].map(({ label, val, set, min, max, off }: { label: string; val: number; set: (n: number) => void; min: number; max: number; off?: boolean }) => (
                <div key={label}>
                  <label className="text-xs text-neutral-400">{label}</label>
                  <input type="number" value={val} min={min} max={max} disabled={off}
                    title={off ? t('시나리오 계획의 남은 시도 수로 정해집니다') : undefined}
                    onChange={e => { set(Number(e.target.value)); setCliEdited(false) }}
                    className="w-full px-2 py-1 rounded bg-neutral-900 border border-neutral-700 text-sm text-neutral-100 disabled:opacity-50" />
                </div>
              ))}
            </div>
            <div className="grid grid-cols-3 gap-2 pt-1">
              <div>
                <label className="text-xs text-neutral-400">Codec</label>
                <select value={vcodec} onChange={e => { setVcodec(e.target.value); setCliEdited(false) }}
                  className="w-full px-2 py-1 rounded bg-neutral-900 border border-neutral-700 text-sm text-neutral-100">
                  {VCODECS.map(v => <option key={v} value={v}>{v}</option>)}
                </select>
              </div>
              <div>
                <label className="text-xs text-neutral-400">Enc Threads</label>
                <input type="number" value={encoderThreads} min={1} max={16}
                  onChange={e => { setEncoderThreads(Number(e.target.value)); setCliEdited(false) }}
                  className="w-full px-2 py-1 rounded bg-neutral-900 border border-neutral-700 text-sm text-neutral-100" />
              </div>
              <div>
                <label className="text-xs text-neutral-400">Enc Queue</label>
                <input type="number" value={encoderQueue} min={30} max={500}
                  onChange={e => { setEncoderQueue(Number(e.target.value)); setCliEdited(false) }}
                  className="w-full px-2 py-1 rounded bg-neutral-900 border border-neutral-700 text-sm text-neutral-100" />
              </div>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <div className="flex flex-col gap-1">
                <label className="flex items-center gap-1.5 text-xs cursor-pointer">
                  <input type="checkbox" checked={streamingEncoding} onChange={e => { setStreamingEncoding(e.target.checked); setCliEdited(false) }} className="accent-blue-500" />
                  <span className="text-neutral-400">{t('스트리밍 인코딩')}</span>
                </label>
                <label className="flex items-center gap-1.5 text-xs cursor-pointer">
                  <input type="checkbox" checked={pushToHub} onChange={e => { setPushToHub(e.target.checked); setCliEdited(false) }} className="accent-blue-500" />
                  <span className="text-neutral-400">{t('Hub 업로드')}</span>
                </label>
                <label className="flex items-center gap-1.5 text-xs cursor-pointer">
                  <input type="checkbox" checked={resume} onChange={e => { setResume(e.target.checked); setCliEdited(false) }} className="accent-blue-500" />
                  <span className="text-neutral-400">{t('이어서 녹화 (Resume)')}</span>
                </label>
                <label className="flex items-center gap-1.5 text-xs cursor-pointer">
                  <input type="checkbox" checked={webPreview} onChange={e => setWebPreview(e.target.checked)} className="accent-blue-500" />
                  <span className="text-neutral-400">{t('녹화 중 웹 미리보기')}</span>
                </label>
                <label className="flex items-center gap-1.5 text-xs cursor-pointer">
                  <input type="checkbox" checked={voiceEnabled} onChange={e => setVoiceEnabled(e.target.checked)} className="accent-blue-500" />
                  <span className="text-neutral-400">{t('음성 안내 (브라우저)')}</span>
                </label>
              </div>
            </div>
          </div>

          </div>

          {/* CLI 미리보기 */}
          <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4 space-y-2">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold">{t('CLI 명령어')}</h3>
              {cliEdited && <button onClick={() => setCliEdited(false)} className="text-xs text-blue-400 hover:underline">{t('초기화')}</button>}
            </div>
            <textarea value={cliArgs} onChange={e => { setCliArgs(e.target.value); setCliEdited(true) }}
              rows={4}
              className="w-full px-3 py-2 rounded bg-neutral-900 border border-neutral-700 text-xs font-mono text-neutral-100 resize-y" />
            {recordBlockedBy && (
              <p className="text-xs text-amber-400">{t('{recordBlockedBy} 실행 중 — 먼저 중지하세요', { recordBlockedBy })}</p>
            )}
            <button onClick={handleStart} disabled={!canStart}
              className="w-full px-4 py-2 rounded bg-blue-600 hover:bg-blue-500 disabled:opacity-50 text-white text-sm font-medium">
              {t('녹화 시작')}
            </button>
          </div>

          <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4">
            <h3 className="text-sm font-semibold mb-2">{t('로그')}</h3>
            <LogViewer logs={logs} onClear={() => setLogs([])} height="h-64" />
          </div>
        </>
      ) : (
        <>
          {/* 녹화 중 — 미리보기가 주인공이라 좌측을 넓게 준다 */}
          <div {...twoColumns([2, 1], [480, 320])}>
            <div className="space-y-4">
              {webPreview && <RecordPreview />}
              {scenarioLive && scenario && <RecordGuide data={scenario} voice={voiceEnabled} />}
              {/* 조명 급변은 경보로 오지만, "지금 몇인가"는 여기서 계속 보인다 */}
              <LightStrip />
              {status?.phase === 'recording' && (
                <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4">
                  <div className="text-xs text-neutral-400 mb-1">{t('현재 에피소드 경과 시간')}</div>
                  <div className="text-2xl font-mono text-neutral-100">
                    {formatElapsed(episodeElapsedMs)}
                    <span className="text-sm text-neutral-500 ml-1">/ {formatElapsed(episodeTime * 1000)}</span>
                  </div>
                </div>
              )}
            </div>
            <div className="space-y-4">
              {/* 손잡이 정합 상태 — 해제된 채면 멈춘 팔이 찍힌다. 두 번 쥐기로 바꾸지만 여기서도 보인다 */}
              {poseFollowers.length > 0 && <PoseTeleopPanel followers={poseFollowers} />}
              {/* 녹화 중: 상태 + 제어 */}
              <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4 space-y-3">
                <h3 className="text-sm font-semibold">{t('녹화 진행')}</h3>

                {status && (
                  <>
                    <div className="flex justify-between text-xs text-neutral-400">
                      <span>{t('에피소드 {current_episode} / {total_episodes}', { current_episode: status.current_episode, total_episodes: status.total_episodes })}</span>
                      <span>{Math.round(status.progress * 100)}%</span>
                    </div>
                    <div className="w-full h-2 bg-neutral-700 rounded overflow-hidden">
                      <div className="h-full bg-blue-500 rounded transition-all" style={{ width: `${status.progress * 100}%` }} />
                    </div>

                    <div className="flex items-center gap-2">
                      <span className={`px-2 py-0.5 rounded text-xs font-medium ${
                        status.phase === 'recording' ? 'bg-red-500/20 text-red-400' :
                        status.phase === 'resetting' ? 'bg-amber-500/20 text-amber-400' :
                        status.phase === 'saving' || status.phase === 'uploading' ? 'bg-blue-500/20 text-blue-400' :
                        'bg-neutral-700 text-neutral-400'
                      }`}>
                        {status.phase === 'recording' && t('녹화 중')}
                        {status.phase === 'resetting' && t('리셋 대기')}
                        {status.phase === 'saving' && t('저장 중')}
                        {status.phase === 'uploading' && t('허브 업로드 중')}
                        {status.phase === 'done' && t('완료')}
                        {status.phase === 'idle' && t('대기')}
                      </span>
                    </div>
                  </>
                )}
              </div>

              {/* 플러그인 카드 — 실행 중인 플러그인이 이 화면에 올린 것(예: 녹화 점검의 판정). 없으면 아무것도 안 그린다 */}
              <PluginPageCards page="recording" resetLeftS={resetLeftS} />

              {/* 에피소드 제어 */}
              <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4 space-y-3">
                <h3 className="text-sm font-semibold">{t('에피소드 제어')}</h3>

                {/* 정지 뒤 허브 업로드 — 에피소드는 이미 저장됐다. 서버는 이걸 죽이지 않고 끝나길 둔다 */}
                {status?.phase === 'uploading' && (
                  <p className="rounded bg-blue-500/10 border border-blue-500/30 px-2 py-1.5 text-sm text-blue-300">
                    {t('에피소드는 저장됐습니다 — 허브에 올리는 중이고, 끝나면 녹화가 닫힙니다')}
                  </p>
                )}

                {/* 리셋 대기 중: 준비 완료 버튼 강조 */}
                {status?.phase === 'resetting' && (
                  <button onClick={handleSkip}
                    className="w-full px-4 py-3 rounded bg-green-600 hover:bg-green-500 text-white text-sm font-semibold animate-pulse">
                    {t('준비 완료 — 다음 에피소드 시작')}
                  </button>
                )}

                <div className="grid grid-cols-3 gap-2">
                  {/* ⚠ "건너뛰기"가 아니다 — LeRobot 은 이 신호로 루프를 빠져나온 뒤
                      `dataset.save_episode()` 로 떨어진다. **에피소드는 저장된다.**
                      버리는 것은 재녹화뿐이다. 단계에 따라 뜻이 갈려 라벨도 나눈다. */}
                  <button onClick={handleSkip}
                    title={status?.phase === 'resetting'
                      ? t('리셋을 마쳤으니 다음 에피소드를 지금 시작한다')
                      : t('지정 시간을 다 안 채우고 이번 에피소드를 여기서 마감해 저장한다')}
                    className="px-3 py-2 rounded bg-neutral-700 hover:bg-neutral-600 text-sm text-neutral-200">
                    {status?.phase === 'resetting' ? t('준비 완료 →') : t('저장하고 다음 →')}
                  </button>
                  <button onClick={handleRerecord}
                    className="px-3 py-2 rounded bg-amber-600 hover:bg-amber-500 text-sm text-white">
                    {t('← 재녹화')}
                  </button>
                  <button onClick={handleStop} disabled={stopping}
                    className="px-3 py-2 rounded bg-red-600 hover:bg-red-500 text-sm text-white disabled:opacity-60">
                    {stopping ? t('정지 중… (에피소드 저장)') : t('정지 (ESC)')}
                  </button>
                </div>
                <p className="text-[10px] text-neutral-500">
                  {t.rich('{b}: 지정 시간을 다 안 채우고 이번 에피소드를 마감해 {b_2} · {b_3}: 이번 에피소드를 {b_4}하고 다시 · {b_5}: 이번 에피소드까지 저장하고 녹화 종료', {
                    b: <b>{t('저장하고 다음')}</b>,
                    b_2: <b>{t('저장')}</b>,
                    b_3: <b>{t('재녹화')}</b>,
                    b_4: <b>{t('폐기')}</b>,
                    b_5: <b>{t('정지')}</b>,
                  })}
                </p>
              </div>

              {/* 녹화 중 Task 메모 (녹화 후 일괄 변경용) — 시나리오면 시도가 task 를 정한다 */}
              {!scenarioLive && <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4 space-y-2">
                <h3 className="text-sm font-semibold">{t('Task 변경')}</h3>
                <div className="text-xs text-neutral-400">
                  {t.rich('현재: {span}', { span: <span className="text-neutral-100">{liveTask || singleTask}</span> })}
                </div>
                <div className="flex gap-1.5">
                  <input type="text" value={taskDraft} onChange={e => setTaskDraft(e.target.value)}
                    onKeyDown={e => { if (e.key === 'Enter') handleTaskChange() }}
                    placeholder={t('다음 에피소드부터 쓸 task')}
                    className="flex-1 px-2 py-1 text-xs rounded bg-neutral-900 border border-neutral-700 text-neutral-100 placeholder:text-neutral-600" />
                  <button onClick={handleTaskChange} disabled={!taskDraft.trim()}
                    className="px-3 py-1 text-xs rounded bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-40">{t('적용')}</button>
                </div>
                {taskMsg && <p className="text-[10px] text-amber-300">{taskMsg}</p>}
                <p className="text-[10px] text-neutral-500">
                  {t.rich('⚠ {b} 적용됩니다. LeRobot 은 에피소드 시작 시점의 task 를 그 에피소드의 모든 프레임에 찍기 때문에, 진행 중인 에피소드는 바뀌지 않습니다. 이미 녹화된 에피소드는 데이터셋 페이지에서 고칠 수 있습니다.', {
                    b: <b>{t('다음 에피소드부터')}</b>,
                  })}
                </p>
              </div>}
            </div>
          </div>

          <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4">
            <h3 className="text-sm font-semibold mb-2">{t('로그')}</h3>
            <LogViewer logs={logs} onClear={() => setLogs([])} />
          </div>
        </>
      )}
      </div>
    </div>
  )
}
