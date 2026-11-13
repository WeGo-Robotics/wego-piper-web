// PiperCamera — camerad 를 카메라 권한(TCC) 안에서 띄우는 실행기 (feature/mac-host.md §4-3).
//
// macOS 카메라 권한은 **책임 프로세스**에게 묻는다. SSH·launchd 가 바로 띄운 파이썬은 묻지도 못하고 거절된다.
// 이 실행 파일은 .app 번들 안에 있어 번들 ID 로 권한을 받고, camerad 를 **자식으로** 띄워 그 권한을 물려준다.
// (exec 로 갈아타면 신분이 파이썬으로 바뀌어 TCC 가 번들을 못 본다.)
//
// 1) 권한이 아직 정해지지 않았으면 요청하고 **사람이 누를 때까지 기다린다** — OpenCV 는 요청만 하고 안 기다려서
//    파이썬이 먼저 끝나 버린다(허용 창이 뜰 틈이 없다, 실측 2026-11-04).
// 2) 자식을 띄우고, SIGTERM·SIGINT 를 자식에게 넘긴다 — launchd 가 내릴 때 camerad 가 세그먼트를 치우고 내려가게.
// 3) 자식이 끝나면 같은 종료 코드로 끝난다 — KeepAlive 가 다시 띄운다.
//
// 인자: PiperCamera <python> <script> [args...]
import AVFoundation
import Foundation

func log(_ s: String) {
    FileHandle.standardError.write(("[PiperCamera] " + s + "\n").data(using: .utf8)!)
}

func name(_ s: AVAuthorizationStatus) -> String {
    switch s {
    case .notDetermined: return "notDetermined"
    case .restricted: return "restricted"
    case .denied: return "denied"
    case .authorized: return "authorized"
    @unknown default: return "?"
    }
}

let args = CommandLine.arguments
guard args.count >= 3 else {
    log("사용: PiperCamera <python> <script> [args...]")
    exit(2)
}

var status = AVCaptureDevice.authorizationStatus(for: .video)
log("카메라 권한: \(name(status))")
if status == .notDetermined {
    var answered = false
    AVCaptureDevice.requestAccess(for: .video) { _ in
        DispatchQueue.main.async { answered = true; CFRunLoopStop(CFRunLoopGetMain()) }
    }
    // 세마포어 대신 **메인 런루프를 돌린다** — TCC 응답이 메인 큐로 오면 세마포어는 영영 안 풀린다(실측 2026-11-04).
    let deadline = Date().addingTimeInterval(600)
    while !answered && Date() < deadline {
        CFRunLoopRunInMode(.defaultMode, 1.0, true)
    }
    status = AVCaptureDevice.authorizationStatus(for: .video)
    log("허용 창 응답 뒤: \(name(status))")
}
if status != .authorized {
    // 그래도 camerad 는 띄운다 — 스캔·버스는 되고, 연결이 "열 수 없다" 로 실패한다. 안 띄우면 데몬이 없다고만 보인다.
    log("권한이 없다 — 시스템 설정 → 개인정보 보호 및 보안 → 카메라 에서 PiperCamera 를 켠다")
}

let child = Process()
child.executableURL = URL(fileURLWithPath: args[1])
child.arguments = Array(args[2...])
child.terminationHandler = { p in exit(p.terminationStatus) }

var sources: [DispatchSourceSignal] = []
for sig in [SIGTERM, SIGINT] {
    signal(sig, SIG_IGN)
    let src = DispatchSource.makeSignalSource(signal: sig, queue: .main)
    src.setEventHandler { if child.isRunning { kill(child.processIdentifier, sig) } }
    src.resume()
    sources.append(src)
}

do {
    try child.run()
} catch {
    log("camerad 를 못 띄웠다: \(error)")
    exit(1)
}
dispatchMain()
