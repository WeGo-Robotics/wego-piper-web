#!/usr/bin/env python3
"""CAN 어댑터의 시리얼 ↔ 현재 인터페이스 이름을 보여준다.

`99-piper-can.rules` 를 다시 만들 때 쓴다. 팔을 다른 어댑터로 옮겨 물렸으면
규칙의 시리얼도 같이 바꿔야 하는데, 그때 무엇이 무엇인지 알려면 이게 필요하다.

⚠ **시리얼만으로는 어느 팔인지 알 수 없다.** 펌웨어는 보통 두 대가 같으므로
구분법이 못 된다 (한 번 달랐던 건 우연이다). 확실한 건 **팔을 움직여 보는 것**뿐이다:

    python3 deploy/udev/list-can-adapters.py --watch

를 띄워놓고 한쪽 팔을 손으로 움직이면, 그 팔이 어느 인터페이스인지 찍힌다.
udev 규칙을 쓰기 **전에** 이걸로 확인한다 — 등록은 그 뒤 일이다.
"""

import re
import subprocess
from pathlib import Path

USB = Path("/sys/bus/usb/devices")


def _attr(node: Path, name: str) -> str:
    try:
        return (node / name).read_text().strip()
    except OSError:
        return ""


def watch() -> int:
    """어느 인터페이스의 팔이 움직이는지 보여준다.

    robotd 를 거친다 — CAN 은 데몬이 독점하므로 여기서 직접 열면 충돌한다.
    """
    import time

    from piper_bus import contract as C
    from piper_bus.client import Bus

    bus = Bus()
    ifaces = [d["iface"] for d in bus.rpc_call(C.ROBOTD, "scan", [], timeout=30) or []]
    for i in ifaces:
        bus.rpc_call(C.ROBOTD, "connect", [i], timeout=30)
    if not ifaces:
        print("robotd 가 CAN 을 못 찾았습니다. 데몬이 떠 있나요?")
        return 1

    base = {i: bus.rpc_call(C.ROBOTD, "read_joints_raw", [i], timeout=15) for i in ifaces}
    # ⚠ flush 한다 — 파이프로 넘기면 버퍼링돼서 "아무것도 안 뜬다"로 보인다
    print(f"팔을 손으로 움직이세요. 감시 중: {', '.join(ifaces)}   (Ctrl-C 로 종료)",
          flush=True)
    try:
        while True:
            time.sleep(0.2)
            for i in ifaces:
                now = bus.rpc_call(C.ROBOTD, "read_joints_raw", [i], timeout=15)
                if not now or not base[i]:
                    base[i] = now
                    continue
                delta = max(abs(a - b) for a, b in zip(now, base[i]))
                if delta > 5000:          # 손으로 밀면 쉽게 넘는 값
                    print(f"  ▶ {i} 이 움직였습니다 (Δ{delta})", flush=True)
                    base[i] = now
    except KeyboardInterrupt:
        return 0


def _names(rows) -> list[str]:
    """어댑터마다 고정할 이름 — **지금 이름 그대로.** 이름이 없거나 `canN` 이 아니면 남는 번호를 준다.

    ⚠ 새 이름을 지어내지 않는다. 등록·행정·프리셋이 이름을 키로 쓰므로 바꾸는 순간 전부 끊기고,
    robotd 는 `canN` 만 자기 것으로 안다(`robotd.owns_segment`).
    """
    now = []
    for _usb, _serial, iface in rows:
        m = re.fullmatch(r"p?can(\d+)", iface)
        now.append(m.group(1) if m else None)
    free = (str(n) for n in range(1000) if str(n) not in now)
    return [f"can{n if n is not None else next(free)}" for n in now]


def _rule_text(rows) -> str:
    """**이 머신의** udev 규칙. 시리얼은 실제로 꽂힌 것에서 읽는다.

    ⚠ **규칙 파일을 배포물에 넣어 나눠 줄 수 없다.** 시리얼은 어댑터마다 다르므로
    남의 시리얼이 든 규칙은 그 머신에서 **아무 줄도 매칭되지 않는다** — 그런데
    udev 는 그걸 에러로 치지 않아서, 증상이 "팔 0개" 뿐이고 원인을 찾기 어렵다.
    그래서 규칙은 **쓰는 머신에서 만든다.**

    ⚠ **`NAME="can0"` 한 번으로는 안 된다.** 두 어댑터가 서로의 이름을 달고 뜨면 커널이 둘 다
    거부하고(File exists) 뒤바뀐 채 남는다 — 막으려던 바로 그 고장이다. 그래서 먼저 `pcanN` 으로
    비켜 주고, 자리가 비면 `canN` 으로 바꾼다. 끝내 못 바꾸면 `pcanN` 으로 남는다: 팔이 안 보이는
    쪽이 반대 팔이 움직이는 쪽보다 낫다. 이미 맞는 이름이면 아무것도 안 한다(`KERNEL!=`).
    """
    lines = [
        "# PIPER CAN 어댑터 이름 고정 — **이 머신에서 생성됨** (list-can-adapters.py --write-rule)",
        "#",
        "# `can0`/`can1` 은 커널 열거 순서다. 포트를 바꿔 꽂거나 부팅 순서가 달라지면 이름이 뒤바뀌고,",
        "# 등록·행정·프리셋이 이름을 키로 쓰므로 **저장된 설정이 반대 팔을 가리킨다.**",
        "# 아래는 만들 때의 이름을 어댑터 시리얼에 묶는다. `pcanN` 은 자리가 빌 때까지 거치는 임시 이름이다.",
        "#",
        "# 어댑터를 바꿨으면 여기서 그 이름의 시리얼을 새 어댑터의 것으로 고치세요",
        "# (시리얼은 python3 list-can-adapters.py 가 보여 준다).",
        "",
    ]
    for (usb, serial, _iface), name in zip(rows, _names(rows)):
        move = (f"i=0; while [ $$i -lt 50 ]; do ip link set p{name} name {name} && exit 0; "
                "i=$$((i+1)); sleep 0.1; done; exit 1")
        lines += [
            f"# {name} (만들 때 USB {usb})",
            f'SUBSYSTEM=="net", ACTION=="add", KERNEL!="{name}", ATTRS{{idVendor}}=="1d50", '
            f'ATTRS{{idProduct}}=="606f", ATTRS{{serial}}=="{serial}", NAME="p{name}", '
            f"RUN+=\"/bin/sh -c '{move}'\"",
        ]
    return "\n".join(lines) + "\n"


def main() -> int:
    import sys

    if "--watch" in sys.argv:
        return watch()
    write_rule = "--write-rule" in sys.argv
    # 인터페이스 → USB 노드
    iface_of: dict[str, str] = {}
    for net in Path("/sys/class/net").iterdir():
        dev = net / "device"
        if not dev.exists():
            continue
        # .../usb3/3-11/3-11.1/3-11.1:1.0/net/can0 → 3-11.1
        for part in dev.resolve().parts:
            if part.count("-") == 1 and part[0].isdigit() and ":" not in part:
                iface_of[part] = net.name

    rows = []
    for node in sorted(USB.iterdir()):
        if _attr(node, "idVendor") != "1d50" or _attr(node, "idProduct") != "606f":
            continue
        rows.append((node.name, _attr(node, "serial"), iface_of.get(node.name, "-")))

    if not rows:
        print("CAN 어댑터(1d50:606f)를 못 찾았습니다.", file=sys.stderr)
        return 1

    if write_rule:
        # 표를 같이 찍지 않는다 — 이 출력이 그대로 규칙 파일이 된다
        serials = [serial for _usb, serial, _iface in rows]
        if "" in serials or len(set(serials)) < len(serials):
            print("시리얼이 없거나 겹치는 어댑터가 있어 이름을 고정할 수 없습니다.", file=sys.stderr)
            return 1
        print(_rule_text(rows), end="")
        return 0

    print(f"{'USB':<10} {'시리얼':<26} {'현재 이름':<16} 상태")
    for usb, serial, iface in rows:
        state = ""
        if iface != "-":
            out = subprocess.run(["ip", "-br", "link", "show", iface],
                                 capture_output=True, text=True).stdout.split()
            state = out[1] if len(out) > 1 else ""
        print(f"{usb:<10} {serial:<26} {iface:<16} {state}")

    print("\n⚠ 어느 팔인지는 이 표로 알 수 없습니다 — `--watch` 로 움직여서 확인하세요.")
    print("\n이 머신의 규칙을 만들려면:")
    print("  python3 list-can-adapters.py --write-rule | sudo tee /etc/udev/rules.d/99-piper-can.rules")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
