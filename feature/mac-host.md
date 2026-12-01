# Mac 을 로봇 호스트로 — 팔·카메라·추론을 전부 Mac 에서

> 상태: **◐ 1단계(실측 넷) ☑ (2026-11-04)** — 코드 수정 없이 Mac mini(M6·32GB·macOS 27.2,
> `192.168.0.118`)에서 CAN·카메라 권한·MPS 추론·RealSense 를 재 봤고 넷 다 통과했다(§2).
> **2단계(추론 `mps`) ◐ (2026-11-05)** — 장치 선택·linear 펴기·후처리 한 번 옮기기. 저장소 모듈로 Mac 에서 다시 재
> 같은 숫자가 나왔다. wrapper 전체 실행은 팔·카메라가 붙는 4~6단계 뒤. **3단계(shm 디렉토리) ☑** — `PIPER_SHM_DIR`, 카메라 세그먼트 0644.
> **4단계(robotd gs_usb) ☑ (2026-11-12)** — `piper_robot/can_darwin.py`. 팔 없이 어댑터 하나로 열거·이름 표·SDK 연결·다시 열기 확인.
> 11-10~11 팔 하나로 수신·연결·끊고 다시 연결·상태 발행 100Hz 확인. 찾아 고친 것 셋: Mac 이 잠들면 어댑터가 떨어진다 →
> `pmset`(§4-5), sleep 이 늘어진다 → 실시간 스레드 정책(§4-5), 열 때마다 하던 USB 리셋이 어댑터 수신을 굳힌다 → 리셋을
> 뺐다(§4-2). 명령 왕복(robotd 경로로 관절6 6° 왕복)까지 됐다(11-11). 팔 전원을 끈 채 보내면 프레임이 어댑터에 남았다가
> 켤 때 전달된다 → 오류 프레임으로 버스 상태를 읽어 Linux 와 같은 가드를 건다(§4-2). 어댑터 둘(팔로워·리더)을 한
> 프로세스에서 같이 돌려 둘 다 100Hz, 리더 → 팔로워 중계 60초(11-11). 팔 넷(리더 둘·팔로워 둘) 한 프로세스 99.8Hz(11-12, §4-2).
> 양팔 중계(리더 둘 → 팔로워 둘)까지 됐다(11-12). 안 움직인 리더의 가짜 0 자세와 세션 도중 팔로워 전원 꺼짐을 robotd 가
> 막는다 — 팔로워 전원을 내렸다 켜도 명령이 멈춘 채였다(11-13, §4-2).
> **5단계(rsd root + RAM 디스크) ◐ (2026-11-05)** — root 허브가 D435 를 스캔·컬러 연결까지 했고, 깊이를 붙이다 죽었다.
> Mac 의 librealsense 는 context 가 생기거나 사라질 때 깨진다 → 프로세스 끝까지 context 하나(§4-4). 사용자가 붙인 RAM
> 디스크는 로그아웃 때 떨어진다 → 부팅 때 root 가 붙이고, 그 디스크에서 wego 가 root 의 파일을 지우는 것까지 확인(§4-1).
> 11-13: RAM 디스크·버스(Valkey) LaunchDaemon 설치. root 허브 → wego 읽기 컬러·깊이 30fps — 스트리밍 중 재스캔의
> `get_info` 가 스트림을 끊고 카메라를 굳히던 것을 찾아 고쳤다(§4-4). launchd 의 root rsd 를 버스 RPC 로 불러 같은 30fps,
> 죽였다 다시 떠도 첫 연결이 된다. 남은 것: 재부팅 뒤 저절로 뜨는지, 게이트웨이 화면(7단계).
> 작업 분기 `mac-port`.
>
> 요청(2026-11-03): "PIPER STUDIO 를 MAC 에서도 쓸 수 있게" → "최종으로는 C(실물 호스트)까지.
> SDK 를 신버전으로 업데이트해서라도. 추론까지도 MAC 안에서." 범위(같은 날 확정): **양팔**, **RealSense(D435)**.
> [field-deployment.md §2](field-deployment.md#2-windows--mac) 의 "호스트는 Ubuntu, 이식하지 않는다" 를 뒤집는 결정이다.

## 0. 요지

Mac 에서는 **도커 없이 전부 네이티브로** 돈다. 게이트웨이·데몬·버스(Valkey)를 launchd 가 띄운다.
**계약은 그대로다.** shm 세그먼트 포맷, 버스 키, REST, wrapper 의 관측·액션 경로는 바뀌지 않는다.
바뀌는 것은 장치를 여는 자리 셋(CAN·UVC·RealSense)과 shm 디렉토리, 추론 장치(`mps`)다.

```
 launchd — 사용자 wego (로그인 세션)                       launchd — 시스템(부팅 때)
                                                             piper-shm  root — RAM 디스크 /Volumes/PiperShm (1777·noowners)
                                                             piper-valkey  wego — 버스 127.0.0.1:6379
   piper-gateway   uvicorn :8000 + 프론트 dist ── Popen ──▶ wrapper (MPS 추론)
   piper-estopd
   piper-robotd    gs_usb ×2 (libusb, 비root)
   PIPER Camera.app ─▶ camerad (AVFoundation — 카메라 권한)    piper-rsd  librealsense (root 필요)
                          │                                         │
                          └──────▶ /Volumes/PiperShm/piper.* ◀───────┘
```

## 1. 왜 전부 네이티브인가

| 길 | 막히는 곳 |
|---|---|
| Docker Desktop | 컨테이너는 Linux VM 안이다 — **USB 를 못 넘기고**(CAN·카메라), **MPS 가 없고**, 호스트 shm 을 못 나눈다 |
| 데몬만 네이티브, 게이트웨이는 컨테이너 | 추론은 게이트웨이의 **자식 프로세스**(`process_manager`)이고 shm 을 읽는다. 게이트웨이가 VM 안이면 추론도 VM 안이라 MPS 를 못 쓴다 |
| **전부 네이티브** | ✓ Linux 의 소스 설치(`deploy/install.sh` + `install-daemons.sh`)와 같은 모양이다. systemd 대신 launchd |

## 2. 실측 (2026-11-04, Mac mini M6, 코드 수정 없이)

| | 결과 | 이식에 남긴 것 |
|---|---|---|
| ① CAN | gs_usb 어댑터(1d50:606f)를 **비root 로 연다.** silent 루프백 300/300, 왕복 중앙 0.28ms | 패치 셋(§4-2). 팔을 붙이면 Linux 와 같은 주기로 받는다(§4-2, 11-10). 둘째 어댑터가 버스에 안 올라온다 |
| ② 카메라 권한(TCC) | SSH 에서 띄운 파이썬은 `not authorized`. `.app` 번들 스텁이 권한을 받은 뒤 자식 파이썬을 띄우면 UVC 640×480 30fps | camerad 는 `.app` 안의 자식으로 돈다(§4-3). D435 를 AVFoundation 으로 열면 **IR(흑백)** 만 나온다 |
| ③ MPS 추론 | 표 아래. 계산은 정확하다 | wrapper 세 줄짜리 수정 셋(§4-6) |
| ④ RealSense | 일반 사용자로는 `failed to set power state` / segfault. **root 로는** depth+color 640×480 30fps, 센서→호스트 지연 중앙 34ms(p95 37) — Linux 와 같다 | rsd 는 root LaunchDaemon(§4-4). 커뮤니티 휠 `pyrealsense2-macosx` 2.56.5 |

**③ 청크 추론 한 번** (이 기계의 2026-11-02 체크포인트, fp32):

| | RTX 5090 | Mac CPU | Mac MPS | Mac MPS + linear 펴기 |
|---|---|---|---|---|
| ACT (청크 100) | 5.6ms | 94ms | 134ms | **42.6ms** |
| SmolVLA (청크 50) | 90.6ms | – | **265ms** | 효과 없음 |

- **ACT 가 MPS 에서 CPU 보다 느린 이유**: MPS 는 3차원 입력의 `nn.Linear` 를 느린 커널로 돈다.
  ACT 인코더는 시퀀스 우선 `(602, 1, 512)` 이라 FFN linear 하나가 12.4ms 걸린다. 같은 곱을
  `(1, 602, 512)` 로 하면 0.48ms 다. 앞 차원을 펴서 2차원으로 곱하고 되접으면 42.6ms 가 되고,
  출력은 CPU 와 비트 단위로 같다.
- **반정밀도는 손해다**: SmolVLA fp16 352ms·bf16 302ms, ACT fp16 48.7ms. Mac 은 fp32 로 돈다.
- **정확도**: SmolVLA 에 같은 노이즈(CPU 생성기 → 장치)를 넣으면 MPS↔CPU 최대 차이 1.13,
  CUDA↔CPU 는 1.40 이다. 노이즈를 안 맞추면 장치 RNG 가 달라 차이가 12 로 보인다 — 계산 오류가 아니다.
- **wrapper 후처리**가 MPS 에서 14~20ms 다. 청크를 장치에 둔 채 행마다 후처리하기 때문이다
  ([lerobot_wrapper.py](../wrapper/lerobot_wrapper.py) 의 청크 후처리). CPU 로 한 번 옮기면 ACT·SmolVLA 둘 다
  0.5ms 이고 값은 같다(2단계 뒤 재측정).
- **운용**: ACT 를 청크 단위로 쓰면 42ms 로 넉넉하다. 매 스텝 temporal ensemble(30Hz → 33ms 안)에는
  빠듯하다. SmolVLA 265ms 는 30fps 로 8프레임 늦다(5090 은 4프레임) — 청크 경계 떨림이 더 드러나므로
  Mac 에서는 RTC([wrapper/rtc_feed.py](../wrapper/rtc_feed.py), 지금 기본 꺼짐)를 켜는 것이 기본이어야 한다.

## 3. 무엇이 어디서 바뀌나

| 층 | Linux | Mac | 고칠 곳 |
|---|---|---|---|
| shm 디렉토리 | `/dev/shm` (tmpfs) | `/Volumes/PiperShm` — RAM 디스크(§4-1) | `PIPER_SHM_DIR`. 상수 `piper_shm/segment.py`·`arm.py`, 하드코딩 `encoder_probe.py`·`routers/inference.py` 미리보기 |
| 카메라 세그먼트 권한 | 0600 (다 같은 사용자) | 0644 필요 — 쓰는 rsd 는 root, 읽는 게이트웨이는 wego | `segment.py` 의 생성 모드를 팔 세그먼트처럼 0644 + `fchmod` |
| CAN | socketcan, `ip link`, sysfs | python-can `gs_usb`(libusb), piper_sdk **0.6.2** | `piper_robot/can.py`(열거·비트레이트), `arm.py connect()`(버스 만들기). 이름 `can0`·`can1` 은 그대로 둔다(§4-2) |
| UVC 카메라 | V4L2 `/dev/video*` | AVFoundation(OpenCV `CAP_AVFOUNDATION`) | `piper_cam/v4l2.py` 옆에 백엔드 하나, camerad 는 `.app` 의 자식(§4-3) |
| RealSense | pyrealsense2, 사용자 | `pyrealsense2-macosx`, **root** | 코드는 거의 그대로. 유닛이 root(§4-4) |
| 유닛 | systemd 사용자 유닛 + linger | launchd plist(`KeepAlive`) | 설치기. `units.py` 는 `systemctl` 이 없으면 이미 "데몬에게 스스로 내려 달라" 로 폴백한다 — KeepAlive 와 맞물린다 |
| 추론 장치 | `cuda`·`cpu` | `mps` | `routers/models.py`(`Literal`·`/inference/devices`), `InferencePage.tsx`, wrapper(§4-6) |
| 프론트 | nginx 컨테이너 | 게이트웨이가 `frontend/dist` 를 직접 준다 | `main.py` 에 정적 마운트(설정으로 켤 때만) |
| 학습 | 로컬 CUDA 컨테이너 · 원격 | **원격(Vast·SSH)만** | 없음 — 로컬 MPS 학습은 범위 밖 |
| E-stop | estopd 가 버스의 PID 를 SIGKILL | 같다 | 없음 |

**Linux 에 미치는 영향**은 둘이다. 카메라 세그먼트가 0600 → 0644 가 된다(팔 세그먼트는 이미 0644).
rsd 의 프로파일 목록을 스캔이 읽을 때 캐시하고, 조회가 실패하면 빈 목록을 캐시하지 않는다(§4-4 — 전엔 한 번 실패하면
그 뒤 요청이 장치 기본값으로 떨어졌다). 나머지는 전부 Mac 에서만 켜지는 분기거나 기본값이 지금과 같은 설정이다.

## 4. 설계

### 4-1. shm — 부팅 때 root 가 만드는 RAM 디스크

- macOS 에는 `/dev/shm` 이 없다. POSIX `shm_open` 은 있지만 이름이 31자로 묶이고, 디렉토리처럼
  `glob` 할 수 없고, 두 번 `ftruncate` 할 수 없다 — 파일 기반 계약(`list_segments`·`dead_segments`·
  `rename` 교체)과 안 맞는다.
- `/tmp` 는 APFS 디스크다. 카메라 넷 × 30fps 면 SSD 에 쉬지 않고 쓴다.
- **RAM 디스크**: `diskutil image attach --noMount ram://524288`(256MB) + `diskutil erasevolume HFS+ PiperShm`
  ([piper-shm.sh](../deploy/mac/piper-shm.sh)). `hdiutil attach -nomount` 는 macOS 27 에서 폐기 예고가 뜬다.
  mmap 쓰기 48GB/s. 1080p 카메라 하나가 3슬롯 19MB 라 256MB 면 넉넉하다.
- ⚠ **사용자가 붙이면 로그아웃 때 떨어진다(실측 2026-11-05 13:11).** 콘솔 사용자가 로그아웃하자 diskarbitrationd 가
  `console user logout: unmounting` 으로 그 사용자가 붙인 디스크 이미지를 떼어 냈다 — 비root 로 붙이는 것 자체는 되지만
  쓸 수 없다. 그래서 **root LaunchDaemon(`com.wego.piper.shm`)이 부팅 때** 붙이고, `/dev/shm` 처럼 1777 + 소유권 무시
  (`diskutil disableOwnership`)로 둔다 — root rsd 가 남긴 죽은 세그먼트를 사용자 쪽 기동 정리가 지운다.
  root 로 붙인 디스크에서 wego 가 root 의 파일을 지우고 제 파일을 쓰고 지우는 것까지 확인했다(15:06).
  root 가 붙인 것이 로그아웃을 넘기는지는 아직 재 보지 않았다.
- ⚠ **디스크가 안 붙었는데 그 경로에 쓰면 안 된다.** root rsd 는 `/Volumes/PiperShm` 을 보통 디렉토리로
  만들어 부트 디스크에 쓸 수 있다. 데몬은 시작할 때 그 경로가 마운트 지점인지 보고, 아니면 redis 가
  없을 때처럼 `exit 1` 하고 다시 띄워지기를 기다린다(§4-5).

### 4-2. CAN — gs_usb, 이름은 can0·can1 그대로

- piper_sdk 0.6.2 가 Darwin 분기(rx·tx 가 버스 하나를 같이 씀)와 `_create_bus()` 훅을 넣었다.
  robotd 는 이 훅을 오버라이드해 `can.Bus(interface="gs_usb", bus=, address=, bitrate=)` 로 연다.
  python-can 의 gs_usb 는 `channel` 을 **정수 인덱스**로 읽으므로(`"can0"` 이면 터진다) 어댑터는
  USB 버스·주소로 짚는다.
- 패치 셋(실측으로 찾음):
  1. gs_usb 가 시스템 libusb 를 찾는다 → `libusb_package` 의 라이브러리를 `libusb1.get_backend` 에 넘긴다.
  2. `gs_usb.start()` 가 리셋 직후 `is_kernel_driver_active(0)` 을 묻는데, 약 0.5초 동안 True 가 나온다.
     True 를 맞으면 `detach_kernel_driver` 가 root 를 요구해 `Access denied` 로 터진다 →
     `is_kernel_driver_active` 를 False 로 둔다(macOS 에는 붙을 커널 드라이버가 없다).
  3. ⚠ **`gs_usb.start()` 의 USB 리셋을 뺀다(2026-11-11).** gs_usb 0.3.1 은 열 때마다 리셋부터 한다. 한 번 시작했던
     어댑터를 macOS 에서 리셋하면 **수신이 굳는다** — USB 에 보이고 시리얼도 읽히는데 프레임이 영영 안 오고, 정지·재시작·
     `clear_halt` 로도 안 풀려 뽑았다 꽂아야 풀린다. 그래서 팔을 끊었다 다시 연결하면(robotd 가 다시 떠도) 팔이 조용해졌다.
     팔은 멀쩡했다 — 다시 꽂은 어댑터가 리슨 온리로 바로 받았다. 리슨 온리로 갈랐다: 새 어댑터 ✓ · 같은 핸들로 정지 후
     재시작 ✓ · 핸들을 닫고 리셋 없이 다시 열기 ✓ · 리셋하며 다시 열기 **0**. Linux 커널 드라이버도 열 때 리셋하지 않는다.
- **이름**: 팔 세그먼트(`piper.arm.can0`)·robotd 의 소유 판정(`^v?can\d+$`)·설정·화면이 전부 `canN` 을
  쓴다. Mac 에도 `can0`·`can1` 을 그대로 두고, 이름 ↔ 어댑터 USB 시리얼 표를 설정으로 둔다(Linux 의
  udev 규칙 자리). 위치 ID 는 꽂는 허브 포트마다 바뀌어서(실측 02111000 → 02143000) 키로 못 쓴다.
- 비트레이트는 버스를 열 때 정한다 — `ip link set … bitrate` 단계가 없다. `usbstuck.py`(xHCI 복구)는 Linux 전용이라 끈다.

**구현(2026-11-05, [can_darwin.py](../robot/piper_robot/can_darwin.py)).** `can.py` 가 Darwin 에서 열거·상태·스니핑 함수를
이 모듈 것으로 갈아 끼운다 — hub·arm·publish·bus_watch 는 그대로다. 이름 표는 `PIPER_CONFIG_DIR/can_names.json`
(시리얼 → `canN`, 처음 보는 어댑터는 비어 있는 가장 작은 번호). SDK 의 `C_STD_CAN._create_bus` 를 클래스째 바꿔
`can0` → 그 어댑터의 USB 버스·주소로 연다. 실측으로 정한 것:

- **메아리를 버린다.** gs_usb 장치는 보낸 프레임을 되돌려 주고 python-can 은 그걸 `is_rx=False` 로 올린다(Linux 는 커널이
  거른다). 그대로 두면 SDK 가 우리 0x15x 지령을 "지령 피드백" 으로 받고 마스터/슬레이브 판정은 팔로워를 마스터로 읽는다.
  메아리는 tx 수로만 센다.
- **엿듣기는 탭으로.** USB 는 한 프로세스가 쥔다 — Linux 의 raw 소켓 스니핑 자리를, SDK 가 연 버스의 수신을 세는 것으로 바꿨다.
  버스가 안 열려 있으면 잠깐 열어 듣는다. ID 무리 판정(`sniff_result`)은 Linux 와 한 함수다.
- **닫을 때 USB 핸들을 놓는다.** python-can 은 닫아도 쥐고 있어서, 그동안 다른 프로세스가 열면 `[Errno 19] No such device` 다(실측).
- **여는 실패는 `CanError` 로 안 던진다.** SDK 의 `Init()` 이 그걸 삼키고 버스 없이 이어 가 "연결 성공" 으로 보인다.
- **시리얼을 못 읽는 어댑터는 이름을 안 준다.** 굳은 어댑터가 그렇다 — 자리로 이름을 지으면 표에 엉뚱한 `canN` 이 남는다.
- 컨트롤러 상태·오류 카운터는 "모름"(`None`) — 버스 상태 카드는 "알 수 없음" 으로 그린다.

**팔 하나를 붙여서(2026-11-10, 받기만 — 보낸 것은 연결 때 펌웨어 질의 하나).** 피드백 0x2A1~0x2A8 200Hz, 구동부 고속
0x251~0x256 100Hz, 저속 0x261~0x266 20Hz, 간격 흔들림 최대 0.2ms — Linux 와 같다. SDK 관절 수신 210~220Hz, `Arm.connect`
0.64초에 슬레이브·Standby·펌웨어 `S-V1.9-1`. 단 Mac 이 잠들면 어댑터가 떨어진다(§4-5 ⚠ — `pmset` 필수).
리셋을 뺀 뒤(11-11, 다른 팔·다른 어댑터): 정상 모드로 열고 닫기 두 번 · 다른 프로세스가 정리 없이 죽은 뒤 다시 열기 ·
`Arm.connect` → 상태 발행 → 끊기 두 번이 전부 됐다 — 상태 100.4Hz(간격 중앙 10.00ms), SDK 관절 210~220Hz, 보낸 명령 0.

**명령 왕복(2026-11-11, 팔이 움직였다 — 사용자 허락).** robotd 와 같은 길(ActionWriter → shm → ArmBridge → 안전 필터 →
`ModeCtrl`·`JointCtrl`·`GripperCtrl`, 30Hz·속도 30%)로 관절6 만 +5(6°) 갔다가 돌아왔다. 나가기 -11.55 → -6.53(목표
-6.55), 돌아오기 → -11.58: 첫 명령에서 움직이기 시작까지 71~81ms, 목표 ±0.3 안까지 262~270ms, 넘침 0.03 이하. 다른
관절은 관절2·3 이 범위 끝으로 잘린 것(쉬는 자세가 보정 범위 밖 -102·+101 — Linux 와 같은 동작) 말고 0.9 안. 오류 0,
명령 172 개·메아리 863(명령당 다섯 프레임). 끝난 뒤 토크는 켠 채 그 자세를 쥐고 있다.

⚠ **팔 없이 보내면 어댑터가 굳는다(2026-11-05 실측).** 받아 줄 노드가 없는 버스에 프레임을 보내자 USB 송신이 시간 초과로
막혔고, 그 뒤 어댑터는 USB 에는 보이는데 시리얼조차 못 읽었다(11-04 에 굳었던 것과 같은 증상 — 전원을 완전히 뺐다 꽂아야
풀린다). 원인 후보는 셋이다: ACK 없음(어댑터 송신 큐가 참) · silent 루프백 플래그 · 하드웨어 타임스탬프 프레임 형식.
**팔 전원이 꺼진 채 robotd 가 명령을 보내는 상황**이 같은 것이면 Mac 운용의 위험이다 — python-can gs_usb 의 `send()` 는
시간 제한을 안 받아(pyusb 기본 1초) 100Hz 명령 루프가 프레임마다 1초씩 막힌다. → 11-11 에 팔을 붙여 쟀다(아래).

**팔 전원을 끈 채 보내기(2026-11-11, 읽기 전용 0x4AF — robotd 가 조용한 팔에 실제로 보내는 프레임).**
- `send()` 는 안 막혔다(0.1~0.2ms, 세 번). 어댑터도 굳지 않았다(시리얼·다시 열기 정상) — 11-05 와 다르다(그때는
  silent 루프백·열 때마다의 USB 리셋이 섞여 있었다).
- 대신 **보낸 프레임이 어댑터 안에 남아 ACK 를 기다리며 끝없이 재전송된다.** 어댑터는 ERROR-PASSIVE(송신 오류 128)로
  내려가 ACK 오류 프레임을 초당 3~4.6천 개 올린다. 닫기(MODE_RESET)·다시 열기·10분으로도 안 비워졌고, **팔을 켜자
  남아 있던 질의 둘이 팔에 전달됐다**(메아리 2, 팔의 펌웨어 응답 55프레임). 꺼진 팔에 관절 지령을 보냈다면 켜는 순간
  그것이 들어간다는 뜻이다. Linux 커널 드라이버는 보낼 자리를 10개로 묶어 그 이상은 소켓에서 거절된다.
- 그래서 **오류 프레임을 컨트롤러 상태로 읽는다**([can_darwin.py](../robot/piper_robot/can_darwin.py) `can_state`): 1초 안에
  온 오류 프레임이면 그 상태(ERROR-PASSIVE·BUS-OFF), 데이터가 오면 ERROR-ACTIVE, 둘 다 없으면 모름. Linux 처럼
  `can_unhealthy_reason` 이 조그·원격조작 시작을 막는다(팔이 켜진 버스에서 ERROR-ACTIVE·가드 통과 확인). 오류 프레임은
  수신으로 세지도 SDK 에 넘기지도 않는다 — 세면 꺼진 팔이 "응답하는 마스터" 가 된다. ⚠ 아무것도 안 보낸 조용한 버스는
  여전히 모름이라 첫 명령은 못 막는다.
- 초당 150프레임(robotd 명령 루프만큼)으로 보내는 시험은 1ms 읽기가 2분 넘게 안 돌아와 끊었다 — 몇 번째 프레임에서였는지는
  못 남겼다. 어댑터는 그 뒤에도 멀쩡했다. 이 길로 robotd 가 막히는지는 아직 모른다(§6).
- 1ms 밑의 기다림은 python-can 이 0ms 로 반올림하고 libusb 는 0 을 **무한**으로 읽는다 — 탭이 1ms 로 올린다.
- **꺼진 팔에서 확인(11-11):** `Arm.connect` → 응답 없음·마스터/슬레이브 판정 안 함(전엔 "마스터"), 상태 ERROR-PASSIVE,
  가드가 막는다. 끊고 내려가다 segfault 한 것은 SDK 탓이었다 — `DisconnectPort()` 가 수신 스레드를 안 기다리고 닫아(join
  조건의 이름이 틀렸다) 도는 USB 읽기 밑에서 핸들을 놓고, 닫은 뒤의 읽기에서 pyusb 가 장치를 다시 열었다. 탭이 닫기와 읽기를
  줄 세운다 — 연결·끊기 두 번(끊기 78~100ms)과 종료가 깨끗했다. 팔을 켠 뒤 같은 코드로: ERROR-ACTIVE·가드 통과,
  연결·끊기 두 번(끊기 1~2ms), 상태 100.0Hz(간격 10.00ms)·SDK 220Hz 그대로.

**어댑터 둘 — 팔로워 + 리더(2026-11-11, 팔은 안 움직였다).** robotd 처럼 한 프로세스에서 `can1`(팔로워)·`can2`(리더, 그리퍼는
"벨크로" 가 잡는다)를 같이 연결했다. 판정이 맞았다 — `can1` 슬레이브, `can2` 마스터(피드백 없이 손으로 움직일 때만 지령
0x15x 를 보낸다). 상태 발행은 둘 다 100.0Hz·간격 10.00ms, 프로세스 CPU 한 코어의 13~17%. 리더의 상태는 지령에서 읽는다 —
20초 동안 손으로 움직이자 J1~J5 가 56~192(정규화) 폭으로 따라왔다. 리더의 그리퍼 지령(0x159)은 0 만 온다(벨크로가 그리퍼
지령을 안 낸다 — 사용자). 처음 꽂은 리더 버스에는 꽂기 전에 쌓였던 것으로 보이는 피드백·지령·모터 켜기(0x471)가 한 번씩 왔다.

**리더 → 팔로워 중계(2026-11-11, 팔로워가 움직였다 — 사용자 허락).** Linux `relay.py` 의 관절 복제와 같은 길(리더 상태 shm →
30Hz → 팔로워 명령 세그먼트 → 안전 필터)을 한 프로세스에서 60초. 처음 5초는 팔로워의 지금 자세에서 리더 자세로 천천히 옮겨
갔다(Linux 는 바로 복제). 목표 1518개·CAN 명령 1523개, 낡아서 건너뛴 것 0, 오류 0. 필터가 바꾼 182개는 쉬는 자세의 관절2
범위 끝 자르기와 빠르게 끈 순간의 변화율 제한(네 번). 리더가 움직인 폭(정규화) J1 28·J2 33·J3 61·J4 70·J5 15 를 팔로워가
따라갔다(사용자 확인). 지연은 못 쟀다 — 중앙값으로 잰 오차가 멈춰 있던 구간에 묻혔다.
⚠ **리더를 한 번도 안 움직였으면 리더 상태는 가짜 0 자세다.** 마스터는 가만히 있으면 아무것도 안 보내서 SDK 캐시가 0 이고,
robotd 는 그 0 을 정규화해 발행한다(J1·J4~J6 = 0, J2 -100, J3 100). 그래서 옮겨 가기 동안 팔로워는 리더의 실제 자세가 아니라
0 자세로 갔고(J5 37.8 → 0), 리더를 움직이는 순간 실제 J6(-62.5)이 와서 팔로워 J6 이 변화율 상한으로 약 75° 돌았다.
Linux 에서도 리더가 가만히 있으면 같을 것이다 → 고쳤다(아래 "가짜 0 자세·세션 도중 전원 꺼짐").

**팔 넷 — 리더 둘 + 팔로워 둘(2026-11-12, 팔은 안 움직였다).** 어댑터 넷이 허브 하나(`214b:7260`)에 물렸다. 빈 이름 표에서 시리얼
순으로 `can0`~`can3`. 한 프로세스에서 넷을 같이 연결해 판정이 맞았고(마스터 둘·슬레이브 둘, 넷 다 ERROR-ACTIVE), 30초 동안
상태 99.8~99.9Hz·간격 p99 10.4ms·최대 12.3ms, 프로세스 CPU 한 코어의 41~61%(대부분 팔로워 둘의 초당 약 4,600프레임을 Python
으로 받는 몫). 부팅 5분 뒤 첫 측정에서는 네 팔이 함께 약 146ms 멈추는 순간이 있었는데(95.7Hz), 다시 재니 가비지 컬렉션·USB
열거·GIL 전환 간격 어느 쪽도 아니었고 재현되지 않았다 — 부팅 직후 시스템 부하로 본다. 이번 리더들은 그리퍼 지령을 실제 값으로
낸다(75·93mm). 그리퍼 행정 설정(`gripper.json`)이 없으면 70mm 로 정규화돼 리더·팔로워 그리퍼가 100 을 넘게 읽힌다.

**양팔 중계(2026-11-12, 팔로워 둘이 움직였다 — 사용자 허락).** 짝은 사람이 팔을 하나씩 손으로 움직여 찾았다(명령 없이 — 토크가
꺼진 팔로워는 손으로 움직인다): 왼쪽 `can1` → `can2`, 오른쪽 `can0` → `can3`. ⚠ 한 번도 안 움직인 리더의 가짜 0 자세가 실제
자세로 바뀌는 순간을 움직임으로 세면 짝을 잘못 읽는다(첫 시도에서 그랬다). 중계는 쌍마다 **그 리더를 움직이는 순간** 시작해
(가짜 0 으로는 안 시작) 5초 옮겨 가기 뒤 복제 — 둘이 함께 60초씩, 목표·CAN 명령 1505개씩, 낡아서 건너뜀 0, 오류 0. 리더가
팔로워 범위 밖까지 간 관절(J3 174·J5 132 폭)은 범위·변화율 상한에 잘려 팔로워가 덜 갔다(J3 139·J5 117). 팔로워 그리퍼는
제 폭을 그대로 보냈다(100mm 행정 설정, 움직임 0~0.7) — 리더 핸들의 끝(`set_end`)을 재기 전에는 그리퍼를 넘기지 않았다.

**가짜 0 자세·세션 도중 전원 꺼짐 — robotd 가 막는다(2026-11-12·13, 3c07ef0, Linux 도 바뀐다).**
- 관절을 한 번도 못 들은 팔(SDK 의 피드백·지령 시각이 둘 다 0)은 `Arm` 이 관절값을 모름(`None`)으로 돌려주고 robotd 는
  발행하지 않는다 — 실패로도 안 센다. 손대지 않은 리더로 중계·녹화를 시작하면 "아직 관절값을 발행하지 않습니다" 로 막히고,
  리더를 한 번 움직이면 풀린다. Mac 확인(11-12): 손대지 않은 리더는 발행 안 함, 연결 때 쌓였던 지령이 들어온 리더는 발행.
  ⚠ Mac 에서 연결 때 들어오는 그 묶음은 robotd 가 꺼져 있던 동안 리더가 못 보낸 지령이라 지금 자세가 아닐 수 있다.
- 팔로워 피드백이 0.25초(`FEEDBACK_STALE_S`) 끊기면 `ArmBridge._send` 가 그 세션의 명령을 멈춘다 — 피드백이 돌아와도
  이어 보내지 않고, 소비자가 다시 붙어야(조작을 다시 시작해야) 풀린다.
- Mac 의 프레임 시각은 어댑터의 µs 카운터라 71.6분마다 0 으로 돌아간다. SDK 가 그걸 `time_stamp` 로 쓰므로 위 판정이
  71분 뒤 틀어진다 — 탭이 받은 순간의 벽시계로 바꾼다.
- **실기(11-13, 팔로워가 움직였다 — 사용자 허락).** `can2`(리더) → `can1`(팔로워) 중계 도중 사람이 팔로워 전원을 내렸다가
  15초 뒤 켰다. 마지막 피드백 뒤 0.30초에 robotd 가 멈췄고(기준 0.25초 + 30Hz 한 주기), 그 사이 나간 명령 7회(35프레임 —
  어댑터에 남아 켤 때 들어갈 수 있는 몫), 멈춘 뒤 나간 명령 0. 중계 쪽은 목표를 계속 썼다(1,390개 중 robotd 가 보낸 것 372).
  다시 켠 뒤 25초 동안 팔로워 관절·그리퍼 움직임 0.0, 오류 코드 0. ⚠ 이번 팔로워 그리퍼 목표는 닫힘(제 폭 0)이라 남은
  그리퍼 지령(그리퍼를 켜는 0x03)이 들어갔어도 보이지 않았다 — 열린 목표에서는 안 쟀다.

### 4-3. UVC 카메라 — AVFoundation + 권한 스텁

- macOS 카메라 권한(TCC)은 **책임 프로세스**에게 묻는다. SSH·launchd 에서 바로 띄운 파이썬은 묻지도 못하고
  거절된다. `PIPER Camera.app`(ad-hoc 서명, `NSCameraUsageDescription`, `LSUIElement`)이
  `AVCaptureDevice.requestAccess` 로 권한을 받은 뒤 camerad 를 **자식으로** 띄운다(exec 아님).
  첫 실행에 사용자가 화면에서 [허용]을 한 번 누른다. 재서명해도 같은 번들 ID 면 기억된다(실측).
- 장치 식별은 `/dev/video*` 경로 대신 AVFoundation `uniqueID` — id 는 `avf:<uniqueID>`([avf.py](../cam/piper_cam/avf.py)).
  uniqueID 에 USB 위치가 들어 있어(C922 `0x2143000046d085c`) 같은 포트에 다시 꽂으면 같다. OpenCV 는 순번으로 연다 —
  설치된 OpenCV 5.0 은 `devicesWithMediaType:` 순서로 센다(바이너리의 셀렉터로 확인, DiscoverySession 은 없다). 같은
  API 로 세되 **목록에서 뺀 RealSense 도 센다**. 권한 없이도 열거·포맷은 읽힌다(SSH 파이썬에서 확인).
- 포맷은 AVFoundation 하위 형식으로 보인다 — `420v` 는 macOS 가 MJPG 를 풀어 준 것(C922 1080p@30), `yuvs` 는 비압축
  (1080p@5). OpenCV 가 압축 쪽을 스스로 골라 MJPG 지정(`choose_fourcc`)은 Mac 에서 하지 않는다.
- **실기(2026-11-13, C922).** 로그인 세션의 LaunchAgent(`com.wego.piper.camerad`)가 `PiperCamera.app`(번들 ID
  `com.wego.piper.camera`, ad-hoc 서명)을 띄우자 권한이 `notDetermined` → 사람이 [허용] → `authorized`, 자식 camerad 가
  스캔했다. **launchd 로 직접 띄운 번들 실행 파일도 책임 프로세스로 인정된다.** 버스 RPC 로 640×480·1280×720·1920×1080
  @30 모두 장치가 그 값으로 열었고 30fps(간격 최대 66~68ms — 가끔 한 장 건너뜀), 발행→읽기 1.4·1.8·2.7ms, 끊은 뒤
  세그먼트 없음. ⚠ 서명 뒤 번들 안에 파일(빌드 도장)을 두면 봉인이 깨진다 — 도장은 번들 밖에 둔다.
- ⚠ **AVFoundation 의 장치 연결·분리 알림은 메인 런루프로 온다(실측 2026-11-16, C922).** 사흘 돈 camerad 가 뽑았다 다시
  꽂은 카메라를 `Cannot open` — 재시작하면 열렸다. 나란히 띄운 두 프로세스로 갈랐다: 런루프를 돌리면 뽑은 순간 목록에서
  빠지고 꽂은 순간 다시 보였고, 안 돌리면 끝까지 "연결됨". camerad 는 요청 루프(1초)와 찾기·순번 앞에서 메인 런루프를
  돌린다(`avf.pump`, 33e7cda). 다시 재니: 연결해 둔 채 뽑자 camerad 가 "장치 노드가 사라졌습니다" 로 발행을 끊었고(뽑은 시각을 안 적어 몇 초인지는 모른다 — 목록이
  따라가 `_present` 가 잡는다), 다시 꽂자 **재시작 없이** scan·connect 로 30fps(세 해상도)·잃어버림 해제.
  뽑는 순간 한 번 camerad 가 3초 넘게 요청에 답하지 못했다(§6).
- RealSense 는 AVFoundation 에 깊이/IR 노드로만 보인다 → camerad 는 RealSense 를 목록에서 뺀다. D435 는 rsd 몫이다.
- ⚠ AVFoundation 은 외부 UVC 의 노출·화이트밸런스를 안 준다. Mac 의 일반 웹캠에는 [카메라 프로파일](camera-profiles.md)·
  [회색 카드](gray-card-calibration.md)가 1차에서 안 먹는다(D435 는 librealsense 로 된다). 필요하면 UVC 제어 전송을 따로 붙인다.

### 4-4. RealSense — root LaunchDaemon

- macOS 의 librealsense 는 USB 전원 상태를 바꾸려고 root 를 요구한다(실측). rsd 는 `/Library/LaunchDaemons`
  에 root 로 올린다. root 프로세스가 하는 일은 RealSense 하나로 묶는다 — 버스 RPC 표면은 지금 rsd 그대로.
- 프레임은 RAM 디스크에 0644 로 쓴다(§3). root 가 0644 로 쓴 파일을 wego 가 읽는 것까지는
  실측했다. 지우는 쪽은 RAM 디스크의 1777·소유권 무시에 기댄다(§4-1).
- librealsense 시리얼(250122070363)과 USB 디스크립터 시리얼(419743020620)이 다르다 — 카메라를 짚는 값은 librealsense 쪽.
- sysfs 가 없다. 존재 판정은 "모름"(뽑힌 것은 빈 프레임 약 5초가 잡는다), USB 속도는 `usb_type_descriptor`
  (실측 `3.2` → 5000Mbps, `physical_port` 는 `1-2-1`).
- ⚠ **Mac 의 librealsense 는 context 가 생기거나 사라질 때 깨진다(실측 2026-11-05 13:10·15:06, root, 2.56.5).**
  커널 UVC 드라이버 없이 libusb 핸들 하나가 장치를 쥐어서다. 단계마다 따로 프로세스로 재서 갈랐다:
  - 스트리밍 중에 새 context 를 만들면 `query_devices()` 부터 `failed to set power state`.
  - 파이프라인(과 그 context)을 놓고 새 context 의 파이프라인으로 다시 열면 같은 오류. 허브가 컬러를 연 뒤
    color+depth 로 다시 열다 이걸 맞았다 — 옛 파이프라인을 쥔 채 새로 연 경우만 됐다.
  - 장치·파이프라인 객체가 **마지막 context 를 쥔 채 사라지면 segfault** — `stop()` 뒤든 함수 반환이든 인터프리터
    종료든. 장치 감시 스레드(polling_device_watcher)의 폴링과 context 소멸이 엇갈린다.
  - 된 것: 같은 context 하나로 열거·스트리밍·정지(1단계), 스트리밍 중 파이프라인이 연 장치에 묻기(프로파일 297개·
    노출값, 그동안 프레임 안 끊김).
- 그래서 Mac 의 rsd 는 **context 하나를 프로세스 끝까지** 쓴다 — 스캔·파이프라인·프로파일·컨트롤 전부
  ([hub.py](../rs/piper_rs/hub.py) `_context`). 프로파일은 스캔이 읽을 때 캐시하고, 스트리밍 중인 장치의 컨트롤은
  파이프라인이 연 장치에 묻는다(`_find_device`). 스트리밍 중 재스캔의 열거가 실패해도 지금 스트리밍 중인 카메라는
  목록에 남긴다. 내려갈 때는 정리를 마친 뒤 인터프리터 정리를 건너뛴다([rsd.py](../daemons/rsd.py) `os._exit`).
  Linux 는 그대로 부를 때마다 새 context 다.
- **Mac 재확인(2026-11-13, root, D435 USB 3.2).** 허브가 컬러 → 컬러+깊이로 다시 열어 둘 다 발행하고(첫 프레임 0.1~0.6s·
  0.9~1.2s), wego 가 RAM 디스크에서 읽었다 — 30초 두 번 모두 컬러·깊이 30.0~30.1fps, 간격 중앙 33.4ms·최대 34ms,
  발행→읽기 중앙 1.3~1.7ms, 세그먼트 0644·기동 정리가 남의 것을 안 지움. 변형을 따로 프로세스로 재 보니 컬러+깊이 바로·
  컬러 → 컬러+깊이 재시작·파이프라인마다 새 context·스트리밍 중 `query_devices()` 는 **전부 30/30fps 를 지켰다** —
  11-05 의 "새 context 면 깨진다" 는 다른 원인(아래 둘째)이 섞였던 것으로 보인다. context 하나는 그대로 둔다.
  - ⚠ **스트리밍 중 열거한 장치를 열어 정보를 읽고 놓으면 스트림이 끊긴다.** (11-13 에는 `get_info` 탓으로 적었는데
    `get_info` 와 장치 객체를 놓는 것을 **가르지 않고 낸 결론**이었다 — 11-30 크래시 스택으로는 놓는 쪽이다, 아래.)
    컬러·깊이가 그 순간부터 0fps. 허브의 재스캔이 이걸 해서 연결 몇 초 뒤 "프레임이 오지 않습니다" 가 났다. 카메라는
    그대로 굳어 다음 프로세스들이 깊이 센서를 못 열었다(`hardware_reset` 은 "cannot access depth sensor", 깊이
    프로파일 목록이 비고, USB 포트 리셋으로도 안 풀림 — **다시 꽂아야 풀렸다**). → Mac 에서 도는 장치가 있으면 스캔이
    장치를 건드리지 않고 지난 스캔이 본 것을 돌려준다(7947c62).
  - 둘 중 한 스트림을 끊으면 남은 것으로 다시 세우는데, 빠지는 스트림의 세그먼트가 발행자 없이 남았다(정지 화면, Linux
    도 같은 코드). → 재구성이 빠지는 스트림 것만 지운다(1376eb5). 깊이는 요청(640x480)과 달리 기본 프로파일(848x480)로
    열려 프로파일 비교가 늘 "다르다" 라, 스트림을 하나 끊을 때마다 재구성(약 1.3초 공백)이 난다.
  - ⚠ **화면으로 쓰자 rsd 가 죽었다(11-30, 2분에 네 번) — 위 11-13 확인은 화면이 부르는 것 중 일부(scan·connect·disconnect,
    컬러·깊이)뿐이었다.** probe·컨트롤·적외선은 안 불러 봤다. 크래시 보고서의 스택으로 본 원인 둘:
    - libusb(1.0.29)는 마지막 context 가 놓일 때 장치 참조가 남아 있으면 다음 초기화를 거절하고, librealsense 2.56.5 는 그
      실패를 무시해 빈 핸들로 죽는다(넷 중 셋, 주소 0x28). → rsd 가 libusb context 하나를 끝까지 쥔다(`_hold_libusb`).
      **A/B 실측**: 안 쥔 변형은 첫 시작 실패 직후마다 죽어 크래시 4건, 쥔 것은 시작 실패 15번쯤에도 0건·같은 pid.
    - macOS libusb 는 인터페이스를 놓는 순간 **USB 장치 전체를 다시 열거한다**(`darwin_reenumerate_device`). librealsense 는 안
      열린 센서에 무엇을 물을 때마다(컨트롤 범위·시각 동기) 전원을 켰다 끄므로 도는 스트림이 끊기고 여는 중이던 핸들이
      깨진다(넷째). → 전 스트림을 한 번에 열어 두고 더하고 빼는 것은 발행만 바꾼다, 시작은 자리 잡기를 기다려 재시도
      (`_ensure_streams_mac`). 깊이 요청 크기 비교가 늘 "다르다" 이던 것도 같이 없앴다(Mac).
    - ⚠ **둘째 수정은 아직 쓸 수 없다 — 시작을 못 한다.** 처음엔 "카메라가 굳었다" 로 적었는데 **틀렸다**: 다시 꽂은 뒤에도
      실패했고, 같은 때 수정 전 코드로는 컬러가 붙었다. 화면 조작과 섞이지 않은 회차(17:59~18:01, 다섯 번)만 추리면: 전 스트림을
      여는 수정본은 2/2 `failed to set power state`, 컬러만 여는 변형은 3/3 이 30.5fps 로 붙었다가 **컨트롤을 묻는 순간
      0.5fps** 로 끊겼다(둘째 원인 그대로). 그 뒤 회차는 사람이 화면에서 연결을 누르던 것과 섞여 버렸다 — 전 스트림이 붙어
      컨트롤·재연결까지 30.5fps 를 지킨 한 회도 거기 있어 **근거로 못 쓴다.**
    - **시작을 막는 것은 macOS 의 `UVCAssistant` 다 — 커널 로그로 확정(12-01, 화면 조작 0건인 회차).** 컬러·깊이를 다 여는 커밋된
      코드로 rsd 를 새로 띄워 첫 연결을 7번 쟀다. 실패한 6번은 모두 커널이 rsd 의 0번(깊이 제어) 열기를 17번씩 `provider is already
      opened for exclusive access by … UVCAssistant` 로 거절했고, 성공한 1번에는 그 거절이 없었다(ioreg 도 0~4 전부 rsd 소유).
      macOS 는 장치가 다시 열거될 때마다 깊이 쪽(0·1·2번)을 카메라로 집어 간다 — librealsense 는 열 때마다 재열거를 일으키니
      매번 선착순이다. 성공한 1번도 **컨트롤을 묻자 0.5fps** 로 끊겼다 — 전 스트림을 열어 두면 막힌다던 위 설명은 틀렸거나 모자라다.
    - 안 듣는 것: `UVCAssistant` 재시작(뒤로 0/4 — 새 프로세스가 곧바로 다시 잡는다), 장치를 떼어 쥐기(oldcap, 한 번), 컬러만
      열기(12번 중 3번 시작. 10초를 잰 두 번은 30.0fps 를 지켰으나 다시 연결 8번 중 1번만 됐다), 다시 꽂기·재부팅.
    - **남은 길: 컬러 인터페이스(3·4번)만 우리가 직접 연다.** rsd 가 장치를 안 건드리면 macOS 는 0·1·2번만 쥐고 3·4번은
      비워 둔다(22초 동안 확인). AVFoundation 은 깊이 모듈(`2vuy`)만 내놓아 camerad 로는 컬러를 못 받는다. 장치 열기는 root 라야
      한다(`AppleUSBHostUserClient::start: privileged/entitled client rejected: admin 0`) — rsd 는 root 다. 스파이크는
      `~/piper-spike/d435_uvc.py`(libusb, 떼기 없음) — **root 로는 아직 안 돌려 봤다.** 깊이·IR 은 이 길로 안 된다.
      다만 `UVCAssistant` 재시작 직후처럼 3·4번까지 macOS 가 쥔 때가 있었다 — 되는지는 재 봐야 한다.
  - **launchd 의 root rsd(11-13).** `com.wego.piper.rsd` 를 `load-daemon.sh` 로 올리고(패키지는 Linux 처럼 `uv pip install -e`
    bus·shm·cam·rs + redis-py 8.1), wego 가 게이트웨이와 같은 길(버스 RPC `scan`·`connect`·`disconnect`)로 불렀다 —
    scan 0.08s, 세그먼트 0.5~0.9s, 컬러·깊이 30.0~30.2fps·간격 최대 34ms·발행→읽기 1.6~1.8ms, 스트리밍 중 scan 0.00s(지난
    결과)에도 안 끊김, 끊은 뒤 세그먼트 없음. rsd 를 TERM 으로 죽이면 정리하고 내려가 2초 뒤 다시 뜨고, KILL 이면 곧바로
    다시 떠서 남은 세그먼트 하나를 기동 정리가 지웠다 — 둘 다 다시 뜬 직후 첫 연결이 30fps 였다.
  - ⚠ **첫 시작이 프레임 없이 끝나는 때가 있다.** 다시 꽂은 직후·프로세스가 죽은(segfault) 직후의 첫 `start` 가
    `failed to set power state` 이거나, 시작은 되는데 프레임이 0 이었다. 다음 시작은 됐다. 허브는 5초 뒤 잃어버림으로
    판정하고, 다시 연결하면 붙는다. rsd 를 TERM·KILL 로 죽인 뒤 다시 뜬 첫 연결은 둘 다 됐다(위) — 다시 꽂은 직후와
    파이썬이 segfault 한 직후에만 봤다.

### 4-5. 유닛 — launchd

- 유닛은 전부 `/Library/LaunchDaemons` 에 두고, root 가 필요 없는 것은 `UserName`(로그인 사용자)으로 돌린다 — 게이트웨이·
  robotd·estopd·Valkey. 부팅 때 뜨고 로그아웃에도 남는다(LaunchAgent 는 로그아웃에 내려간다). root 는 rsd·RAM 디스크뿐.
  `~/Library/LaunchAgents`(`gui/<uid>`)는 camerad 하나 — 카메라 권한이 로그인 세션에 있다(§4-3).
- **버스 = Valkey 9.1.3**([piper-valkey.sh](../deploy/mac/piper-valkey.sh), 2026-11-13). Linux 는 apt 의 redis-server 지만
  Mac 엔 패키지 관리자가 없고, Homebrew 는 관리자 비밀번호·대화형 설치가 필요하며, Redis 7.4 부터는 RSAL/SSPL·AGPL 이다.
  Valkey 는 Redis 7.2 에서 갈라진 BSD 판이라 redis-py 가 그대로 붙는다(`INFO` 의 `redis_version:7.2.4`). 스크립트가 소스를
  받아 공식 해시(valkey-io/valkey-hashes)로 확인하고 Xcode 명령행 도구로 빌드해 `~/.piper/valkey` 에 넣는다 — sudo 는
  LaunchDaemon 을 올릴 때 한 번. 루프백에만 묶는다(apt 기본 설정과 대조하지는 않았다). Mac 실측(빌드 시간은 안 쟀다): 죽이면 1초 만에
  다시 뜸, 다시 돌리면 빌드를 건너뛰고 데몬만 다시 올림, 코드가 쓰는 명령(get/set·TTL·hash·list·brpop·pipeline·scan·
  pub/sub)이 redis-py 8.1 로 통과, Mac 안 GET p50 0.015ms. ⚠ `launchctl bootout` 은 비동기라 바로 `bootstrap` 하면
  `5: Input/output error` 로 실패하고 서비스가 내려간 채 남는다 — 내려갈 때까지 기다린다.
  `KeepAlive=true` 가 `Restart=always` 자리다. launchd 에는 `After=` 가 없다 — 데몬은 지금도 기동 때
  redis 가 없으면 `exit 1` 하고, KeepAlive 가 다시 띄운다(launchd 는 재시작을 10초 간격으로 묶는다 — `ThrottleInterval`).
- **`ProcessType=Interactive`** 를 단다. 안 달면 App Nap 이 백그라운드 프로세스를 재운다.
- ⚠ **sleep 이 요청보다 길다 — 타이머 병합(실측 2026-11-10).** 화면이 꺼져 있으면 1.5배, 켜져 있으면 1.25배다
  (10ms → 15.0·12.5ms, `/bin/sleep` 도 같다). robotd 상태 발행이 77Hz 로 떨어졌다. `taskpolicy -l 0 -t 0`·스레드
  QoS(USER_INTERACTIVE)로는 안 바뀌고, **실시간 정책(THREAD_TIME_CONSTRAINT_POLICY)을 건 스레드만** 정확히 잔다.
  robotd 의 발행·명령 루프가 Mac 에서 그걸 건다([publish.py](../robot/piper_robot/publish.py) `_precise_timers`) —
  100.2Hz·간격 10.00ms, 명령 도착 지연 중앙 1.33 → 0.70ms. `ProcessType=Interactive` 만으로 풀리는지는 launchd 로 안 재 봤다.
- ⚠ **시스템 잠자기를 끈다 — 안 끄면 CAN 어댑터가 13초마다 떨어진다(실측 2026-11-10).** 출하 설정이 `sleep 1` 이다.
  팔이 프레임을 보내는 어댑터가 USB 로 Mac 을 깨우고(`DarkWake … ATC2_PMGR_USB_WAKEUP`), 10초 뒤 유지보수 잠자기,
  3초 뒤 다시 깸을 되풀이한다. 잠들 때마다 어댑터가 USB 열거에서 0.7초 빠지고, 열려 있던 핸들은 그 뒤로 영영 못
  받는다 — robotd 는 "CAN 인터페이스가 사라졌습니다" 로 발행을 끊는다. 아무도 어댑터를 안 열어도 빠진다.
  `sudo pmset -a sleep 0 powernap 0 disksleep 0` 뒤로 안 빠진다. 설치기가 건다.
- LaunchAgent 는 로그인해야 돈다. 카메라 권한도 로그인 세션이 필요하다 → 무인 부팅이면 **자동 로그인**을 켠다.
- 게이트웨이가 네이티브라 `units.py` 가 `launchctl kickstart -k` 를 직접 부를 수 있다. 1차는 지금의 폴백
  (데몬에게 스스로 내려 달라 → KeepAlive 가 다시 띄움)으로 가고, unitd 는 Mac 에 두지 않는다.
- 업데이트는 Linux(이미지 + `systemd-run`)와 길이 다르다. 1차 범위 밖 — 설치기를 다시 돌린다.

### 4-6. 추론 — `mps`

- 장치 목록에 `mps` 를 넣는다. `/inference/devices` 가 `torch.backends.mps.is_available()` 을 보고 알린다.
- wrapper 는 장치가 `mps` 일 때만:
  - `nn.Linear` 를 2차원으로 펴서 곱한다(§2). 추론 프로세스 안에서만 거는 패치라 다른 데는 안 닿는다.
  - autocast 를 안 건다(fp32 가 제일 빠르다 — 지금도 autocast 는 `cuda` 분기에만 있다).
- 청크 후처리는 장치와 상관없이 **CPU 로 한 번 옮긴 뒤** 행마다 돈다. Linux CUDA 에서도 조금 빨라진다.
- 첫 적재 때 resnet18(torch hub)·SmolVLM2(HF)를 받는다. 설치기가 미리 받아 둔다(오프라인 현장).

### 4-7. 게이트웨이·프론트·설치기

- 게이트웨이는 uvicorn 네이티브. `PIPER_FRONTEND_DIST` 를 주면 `frontend/dist` 를 정적으로 주고 SPA 경로는
  `index.html` 로 돌린다([frontend.py](../backend/app/core/frontend.py), 라우터 뒤에 건다). nginx 가 넘기던 경로(`/api`·`/ws`·
  플러그인 UI·`/docs`)는 라우터가 받고, 못 찾은 `/api/...` 는 index.html 이 아니라 404. ⚠ 로그인을 켜면 관문이 `/api` 밖도
  막아 **로그인 화면(SPA)까지 401** 이 된다 — 게이트웨이가 프론트를 줄 때만 그 정적 경로를 연다(Linux 에서 nginx 가 관문 앞에서
  주던 것과 같은 범위).
- **파이썬 환경 하나** `~/.piper/venv`([piper-venv.sh](../deploy/mac/piper-venv.sh)) — 게이트웨이가 녹화·추론을 자기 파이썬으로
  띄우므로 LeRobot 이 같은 환경에 있어야 한다. 외부 고정은 Linux 이미지와 같고(`requirements-mac.txt`), 로컬 패키지는
  `install.sh` 와 같은 목록을 편집 설치. 끝에 기동 import 12개(게이트웨이·데몬·lerobot·torch MPS)를 확인한다.
- **유닛**: rsd·RAM 디스크 = root LaunchDaemon, 게이트웨이·robotd·estopd·Valkey = 로그인 사용자 LaunchDaemon(UserName — 부팅 때,
  로그아웃에도 남는다), camerad = 로그인 세션 LaunchAgent(카메라 권한). 게이트웨이 plist 는 로봇·카메라 전송 shm·실행기 local 을
  **환경변수로** 박는다 — backend/.env 보다 우선이라 안전 필터·카메라 공유가 설정 실수로 빠지지 않는다. 로그 화면은 저널 대신
  `~/.piper/log/piper-<유닛>.log` 를 읽고(`syslog._fetch_files`), CPU 사용률은 `/proc/stat` 대신 psutil.
- 설치기 [piper-install-mac.sh](../deploy/mac/piper-install-mac.sh) — **한 방**이다: 준비물(Xcode 도구·uv·빌드된 프론트) → 잠자기
  끄기 → 파이썬 → 버스 → RAM 디스크 → 데몬 넷 → 카메라(로그인 세션이 있을 때) → 게이트웨이·데몬 생존 확인. 관리자 비밀번호는
  처음 한 번(터미널), 원격이면 `SUDO_ASKPASS`. 프론트는 Mac 에 node 가 없어 **빌드된 dist 를 싣는다**(릴리스 묶음 몫).
  **실측(2026-11-16, 스파이크로 깔려 있던 Mac 에 다시 돌림)**: 종료 코드 0, 스파이크 경로의 rsd·camerad 가 저장소·새 환경으로
  옮겨졌고 estopd·robotd·rsd·camerad 생존, Linux 브라우저에서 `:8000` 이 열린다. 인자 없는 GET 131개 중 오류는 끝나지 않는
  스트림(`/cameras/live`)과 토큰 없는 외부 API 뿐. **launchd 데몬(로그인 세션 없음) 안에서도 MPS 가 된다**(1024² 곱 0.12초) —
  추론이 게이트웨이의 자식이어도 된다.
- Mac 셸 함정(실측): bash 3.2(`mapfile` 없음), BSD `sed -i ''`, 로그인 셸 zsh(따옴표 없는 변수를 안 쪼갠다,
  매치 없는 glob 은 오류), rsync 는 openrsync(`--info` 없음). 설치기는 이 넷을 피해 쓴다.

## 5. 단계

| 단계 | 내용 | Linux 영향 | 끝내는 기준 |
|---|---|---|---|
| 1 | 실측 넷 | 없음 | ☑ 2026-11-04 (§2) |
| 2 | **추론 `mps`** — 장치 선택·wrapper 패치·후처리 | 후처리가 CPU 에서 돈다 | ◐ 저장소 `mps_linear.py` 로 ACT 42.6ms·후처리 0.5ms(Mac 재측정), Linux 테스트 통과. 남은 것: wrapper 전체를 Mac 에서 |
| 3 | **shm 디렉토리 설정화** + 카메라 세그먼트 0644 | 0644 | ☑ 카메라·팔이 같은 `PIPER_SHM_DIR` 을 본다(없으면 `/dev/shm`), umask 077 에서도 0644·남은 0600 은 다시 쓸 때 고쳐진다(테스트). 하드코딩 셋은 그대로 둔다 — `encoder_probe` 는 이미 임시 디렉토리로 폴백, 추론 미리보기 JPEG 는 gRPC 모드 전용, `rtdetr_train` 은 Linux 도커 워커 판정 |
| 4 | robotd gs_usb 분기 | 없음 | ☑ 열거·이름·SDK 연결·다시 열기(팔 없음, 11-05). 팔 하나로 수신·연결(슬레이브·펌웨어)·끊고 다시 연결·상태 발행 100Hz·명령 왕복(관절6 6°, 도착 270ms)(11-11). 팔 전원을 끈 채 송신 — 안 막힘·남은 프레임은 켤 때 전달 → 오류 프레임으로 버스 가드, 꺼진 팔에서 확인(11-11). 어댑터 둘(팔로워+리더) 한 프로세스 100Hz·리더 판정·리더 상태·중계 60초(11-11). 팔 넷 한 프로세스 99.8Hz(11-12). 양팔 중계 60초(11-12). 안 들린 팔 발행 안 함(11-12)·세션 도중 팔로워 전원 꺼짐에 명령 멈춤(11-13). |
| 5 | rsd root 유닛 + RAM 디스크 | 프로파일 조회 실패를 캐시하지 않는다 · 재구성이 빠지는 스트림 세그먼트를 지운다 | ◐ RAM 디스크 LaunchDaemon 설치·확인(11-13). root 허브 → wego 읽기 컬러·깊이 30fps·지연 1.3~1.7ms — 스트리밍 중 재스캔이 스트림을 끊던 것·빠진 스트림 세그먼트가 남던 것을 고쳤다. launchd 의 root rsd 를 버스 RPC 로 불러 같은 숫자, TERM·KILL 뒤 다시 떠서 첫 연결 됨(11-13, §4-4). 남은 것: 재부팅 뒤 셋(shm·valkey·rsd)이 저절로 뜨는지. 끝: 게이트웨이 화면에 D435 컬러·깊이(7단계와 같이) |
| 6 | camerad AVFoundation + `.app` | 없음 | ☑ launchd(LaunchAgent)가 띄운 `PiperCamera.app` → camerad 가 C922 를 버스 RPC 로 연결·발행, 1080p 까지 30fps·지연 1.4~2.7ms(11-13). 뽑았다 꽂기 — 메인 런루프를 돌려 재시작 없이 다시 붙음(11-16, §4-3). 남은 것: 재부팅 뒤(자동 로그인, 7단계) |
| 7 | launchd 유닛 · 정적 서빙 · 설치기 | 프론트 정적 서빙은 설정할 때만 · 로그 로컬 길이 unitd 를 경로로 가져온다 | ◐ 설치기 한 방으로 버스·RAM 디스크·데몬 넷·카메라·게이트웨이가 올라가고 브라우저로 열린다(11-16, §4-7). 재부팅 뒤 RAM 디스크·버스·rsd·robotd·estopd·게이트웨이가 저절로 뜬다(11-18·11-30 — robotd·rsd 는 RAM 디스크보다 먼저 떠 한 번 내려갔다가 10초 뒤). camerad 는 로그인 세션이 없어 안 뜬다(자동 로그인 결정 대기). 남은 것: 브라우저로 녹화 한 에피소드(D435 가 막혀 있다, §4-4), 빈 Mac |
| 8 | 끝까지 한 바퀴 | – | 양팔 녹화 → 원격 학습 → Mac 추론 한 회차 |

## 6. 열린 것

- ~~둘째 CAN 어댑터가 USB 에 안 올라온다(11-04)~~ — 11-12 어댑터 넷이 허브 하나에서 다 올라왔다(§4-2).
- 팔 없이 보내면 어댑터가 굳는다 — 원인 셋 중 무엇인지, 팔 전원 꺼짐에서도 그런지(§4-2 ⚠).
- **root 인 rsd 가 로그인 사용자가 고칠 수 있는 코드를 돌린다** — 저장소(`~/piper`)와 `~/.piper/venv`. wego 로 도는 것은 무엇이든
  그 파일을 바꿔 root 가 될 수 있다(RAM 디스크 유닛의 스크립트도 같다). 코드·환경을 root 소유 자리로 옮길지 정할 것.
- **Mac 의 버전이 `unknown`** — 컨텍스트 꾸러미의 배포형도 `image` 로 나온다(11-30).
- **RealSense 둘.** 하나가 스트리밍 중이면 Mac 의 스캔은 장치를 건드리지 않는다(§4-4 — `get_info` 가 도는 스트림을 끊는다).
  그동안 둘째를 찾지도 붙이지도 못한다. 지금은 D435 하나라 범위 밖이지만, 손목 카메라를 붙이는 순간 막힌다 — 열거한
  목록에서 **다른** 장치의 `get_info` 도 끊는지부터 본다.
- ~~launchd 로 띄운 `.app` 이 카메라 권한의 책임 프로세스로 인정되는지~~ — 된다(§4-3, 11-13).
- ~~AVFoundation 장치 목록이 꽂고 뽑을 때 갱신되는지~~ — 메인 런루프를 돌려야 갱신된다, 고쳤다(§4-3, 11-16).
- **웹캠을 뽑는 순간 camerad 가 3초 넘게 요청에 답하지 못했다(11-16, 한 번).** 그 뒤엔 0.00초로 답했다. 런루프가 분리
  알림을 처리하는 동안(OpenCV 캡처 세션 정리와 엇갈림)으로 추정하나 미확정. 게이트웨이의 `lost` 조회는 짧은 시간 제한에
  실패하면 빈 목록이라 한 번 놓치고 다음 조회(2초)에 잡는다.
- ~~로그아웃이 사용자 유닛을 내린다~~ — 게이트웨이·estopd·robotd·Valkey 는 `UserName` 을 단 LaunchDaemon 으로 올렸다(§4-7).
  로그인 세션이 필요한 것은 camerad 하나(카메라 권한) — 무인 부팅이면 자동 로그인이 있어야 카메라가 뜬다.
- ~~redis 를 무엇으로 깔지~~ — Valkey 소스 빌드(§4-5, 2026-11-13).
- Mac 업데이트 경로(§4-5).
- **sleep 이 늘어지는 다른 루프.** robotd 말고도 주기를 sleep 으로 맞추는 곳이 있다 — 추론 제어 루프
  ([lerobot_wrapper.py](../wrapper/lerobot_wrapper.py) `time.sleep(target_dt - elapsed)`)는 30Hz 가 1.25~1.5배로 늘어진다.
  wrapper 를 Mac 에서 돌리는 2단계 마무리에서 같은 정책을 건다(§4-5).
- ~~피드백도 지령도 한 번 안 온 팔의 상태를 robotd 가 발행한다~~ · ~~세션 도중 팔 전원이 꺼져도 명령 루프가 계속 보낸다~~ —
  3c07ef0 으로 고쳤고 실기 확인(§4-2 "가짜 0 자세·세션 도중 전원 꺼짐"). 남은 몫: 끊김을 알아채기 전 0.3초 동안 나간
  지령(실측 7회)은 어댑터에 남아 켤 때 들어갈 수 있다 — 관절은 켠 직후 움직이지 않았고, 그리퍼는 열린 목표로 안 쟀다.
  Mac 에서 robotd 가 뜰 때 들어오는 리더의 묵은 지령 묶음.
- 초당 150프레임으로 꺼진 팔에 보낼 때 1ms 읽기가 2분 넘게 안 돌아왔다(§4-2). robotd 의 SDK 수신 스레드가 같은 일을 겪는지.
- 일반 웹캠의 노출·WB 제어(§4-3).
