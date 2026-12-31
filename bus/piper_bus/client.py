"""Redis 연결 — 게이트웨이와 데몬이 같은 방식으로 붙는다.

ZMQ 소켓 3개(5555/5556/5557)를 대체하는 자리다. 상태가 Redis 에 남으므로
**게이트웨이가 재시작해도 다시 읽으면 그만인 무상태가 된다** —
지금 서버 리로드 시 학습 상태가 날아가던 버그 클래스가 구조적으로 사라진다.
"""

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

import redis

from piper_bus import contract as C


def url() -> str:
    return os.environ.get("PIPER_REDIS_URL", C.DEFAULT_REDIS_URL)


def connect(decode: bool = True, timeout: float = 1.0) -> redis.Redis:
    """동기 클라이언트. 데몬은 이걸 쓴다.

    ⚠ **타임아웃이 있어야 한다.** 게이트웨이가 추론 중에 파라미터를 보내는데
    Redis 가 응답하지 않으면 이벤트 루프가 통째로 멈추고, 그러면 heartbeat 이 끊겨
    2초 뒤 E-stop 이 추론을 죽인다. 느린 버스가 팔을 세우게 두지 않는다.
    블로킹 pop 은 자기 타임아웃(`BRPOP`)을 쓰므로 `socket_timeout` 을 따로 넘긴다.
    """
    return redis.Redis.from_url(
        url(),
        decode_responses=decode,
        socket_timeout=timeout,
        socket_connect_timeout=timeout,
    )


class Bus:
    """계약을 아는 얇은 래퍼. 키 이름을 호출부에 흘리지 않는다."""

    def __init__(
        self,
        client: redis.Redis | None = None,
        binary_client: redis.Redis | None = None,
    ) -> None:
        self.r = client or connect()
        self._rb = binary_client
        # 블로킹 pop 을 이 한도보다 짧은 조각으로 나눈다 (`_brpop` 참고).
        # 주입된 클라이언트면 그쪽 설정을 읽고, 없으면 기본값을 쓴다.
        try:
            self._socket_timeout = float(
                self.r.connection_pool.connection_kwargs.get("socket_timeout") or 1.0
            )
        except Exception:
            self._socket_timeout = 1.0

    @property
    def rb(self) -> redis.Redis:
        """바이너리 클라이언트 — JPEG 처럼 디코드하면 안 되는 값에 쓴다.

        `self.r` 은 `decode_responses=True` 라 바이트를 문자열로 바꾸려다 깨진다.
        프리뷰에서만 필요하므로 지연 생성한다.
        """
        if self._rb is None:
            self._rb = connect(decode=False)
        return self._rb

    # ── E-stop ──

    def beat(self, at: float | None = None) -> None:
        self.r.set(C.ESTOP_HEARTBEAT, repr(at if at is not None else time.time()))

    def last_beat(self) -> float | None:
        v = self.r.get(C.ESTOP_HEARTBEAT)
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    def set_armed(self, armed: bool, hold: bool = False) -> None:
        """감시를 켜고 끈다. `hold` 는 박동이 끊기면 힘을 끊지 않고 버티라는 뜻이다 (`contract.ESTOP_HOLD`)."""
        self.r.mset({C.ESTOP_ARMED: "1" if armed else "0", C.ESTOP_HOLD: "1" if armed and hold else "0"})

    def is_armed(self) -> bool:
        return self.r.get(C.ESTOP_ARMED) == "1"

    def holds(self) -> bool:
        return self.r.get(C.ESTOP_HOLD) == "1"

    def record_estop(self, reason: str, stopped: list[str], pids: list[int], hold: bool = False) -> dict:
        payload = {
            "at": time.time(),
            "reason": reason,
            "stopped": stopped,
            "pids": pids,
            "hold": hold,
        }
        self.r.hset(C.ESTOP_LAST, mapping={k: json.dumps(v) for k, v in payload.items()})
        self.r.publish(C.CH_ESTOP, json.dumps(payload))
        return payload

    def estop_events(self, stop=None, timeout: float = 1.0):
        """E-stop 알림을 하나씩 내놓는다. `stop` 은 `threading.Event`.

        **폴링이 아니라 구독이다** — E-stop 은 늦으면 의미가 없다.

        ⚠ 소비자가 죽지 않게 예외를 삼킨다. Redis 가 잠깐 끊겨도 다시 붙어야
        한다 — 이 이터레이터가 멈추면 그걸 듣던 안전 장치가 조용히 사라진다.
        """
        import json as _json

        while stop is None or not stop.is_set():
            try:
                pubsub = self.r.pubsub(ignore_subscribe_messages=True)
                pubsub.subscribe(C.CH_ESTOP)
                while stop is None or not stop.is_set():
                    msg = pubsub.get_message(timeout=timeout)
                    if not msg:
                        continue
                    try:
                        yield _json.loads(msg["data"])
                    except Exception:
                        yield {}
            except GeneratorExit:
                raise
            except Exception:
                # 다시 붙는다. 여기서 빠져나가면 듣던 쪽이 영영 못 듣는다.
                time.sleep(0.5)

    def last_estop(self) -> dict | None:
        raw = self.r.hgetall(C.ESTOP_LAST)
        if not raw:
            return None
        out: dict[str, Any] = {}
        for k, v in raw.items():
            try:
                out[k] = json.loads(v)
            except (TypeError, ValueError):
                out[k] = v
        return out

    # ── 활동 PID ──

    def set_activity_pid(self, activity: str, pid: int | None) -> None:
        """실행 중인 활동의 PID 를 알린다. `None` 이면 지운다.

        estopd 가 이 PID 를 **직접** kill 한다 — 게이트웨이가 응답하지 않아도
        팔이 서야 하기 때문이다.
        """
        if pid is None:
            self.r.hdel(C.ACTIVITY_PIDS, activity)
        else:
            self.r.hset(C.ACTIVITY_PIDS, activity, str(pid))
        self.r.publish(
            C.CH_ACTIVITY, json.dumps({"activity": activity, "pid": pid})
        )

    def activity_pids(self) -> dict[str, int]:
        out = {}
        for k, v in (self.r.hgetall(C.ACTIVITY_PIDS) or {}).items():
            try:
                out[k] = int(v)
            except (TypeError, ValueError):
                continue
        return out

    # ── 큐 공통 ──

    def _brpop(self, key: str, timeout: int) -> tuple[str, str] | None:
        """블로킹 pop. **요청한 시간을 실제로 다 기다린다.**

        ⚠ `connect()` 가 건 `socket_timeout`(1초)이 `BRPOP` 대기보다 짧으면 redis-py 가
        `TimeoutError` 를 던진다. 예전에는 그걸 그냥 "빈 큐"로 흡수했는데, 그러면
        **아무리 긴 타임아웃을 줘도 1초 만에 포기한다.** 실제로 `probe` 같은
        수 초짜리 데몬 RPC 가 40초를 요청하고도 1초에 "응답 없음"으로 실패했다.
        (소켓 타임아웃을 없애면 안 된다 — 느린 Redis 가 이벤트 루프를 멈추면
        heartbeat 이 끊겨 E-stop 이 돈다.)

        그래서 소켓 한도보다 짧은 조각으로 나눠 **마감까지 반복**한다.

        ⚠ **조각은 소켓 한도의 절반이다 — 같으면 요청이 사라진다.** 둘 다 1초였을 때는 매초
        우리가 먼저 연결을 끊었고, Redis 가 그걸 알기 전에 들어온 요청은 끊긴 연결로 나가
        없어졌다. 받은 쪽도 보낸 쪽도 모른다. .117 에서 하룻밤에 네 번, 팔 넷이 차례로
        "연결 안 됨" 이 됐다(2026-12-31). 끊는 순간을 노려 재면 720개 중 14개 → 0개.
        (소수 초는 Redis 6.0 부터다 — Ubuntu 22.04 가 6.0.)
        """
        deadline = time.monotonic() + timeout
        chunk = self._socket_timeout / 2
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            try:
                # 0 은 "끝없이" 라는 뜻이라 바닥을 둔다
                got = self.r.brpop(key, timeout=max(0.01, min(chunk, remaining)))
            except redis.exceptions.TimeoutError:
                continue          # 소켓 한도일 뿐 — 마감까지 다시 기다린다
            if got is not None:
                return got

    # ── 추론 파라미터 큐 (게이트웨이 → wrapper) ──

    def push_params(self, params: dict) -> None:
        self.r.lpush(C.PARAMS_QUEUE, json.dumps(params))

    def pop_params(self, timeout: int = C.DEFAULT_POP_TIMEOUT_S) -> dict | None:
        """블로킹 pop. 타임아웃이면 `None` — 호출부가 종료 플래그를 확인할 틈을 준다."""
        item = self._brpop(C.PARAMS_QUEUE, timeout)
        if item is None:
            return None
        try:
            value = json.loads(item[1])
        except (TypeError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    def clear_params(self) -> int:
        """지난 세션의 잔여 파라미터를 버린다. **시작·종료 때 반드시 부른다.**"""
        return int(self.r.delete(C.PARAMS_QUEUE))

    # ── 녹화 제어 큐 (게이트웨이 → wrapper) ──

    def push_control(self, command: str) -> None:
        self.r.lpush(C.RECORD_CONTROL_QUEUE, command)

    def pop_control(self, timeout: int = C.DEFAULT_POP_TIMEOUT_S) -> str | None:
        item = self._brpop(C.RECORD_CONTROL_QUEUE, timeout)
        return item[1] if item else None

    def clear_control(self) -> int:
        """세션 격리 — 이전 녹화의 명령이 다음 녹화로 새면 엉뚱한 에피소드가 버려진다."""
        return int(self.r.delete(C.RECORD_CONTROL_QUEUE))

    # ── 녹화 task (게이트웨이 → wrapper) ──

    def set_record_task(self, task: str) -> None:
        """다음 에피소드부터 쓸 task. 큐가 아니라 키 — 최신 값만 의미가 있다."""
        self.r.set(C.RECORD_TASK, task)

    def record_task(self) -> str | None:
        """설정된 task. 없으면 `None` → wrapper 는 CLI 로 받은 값을 그대로 쓴다."""
        return self.r.get(C.RECORD_TASK)

    def clear_record_task(self) -> int:
        """세션 격리 — 지난 녹화의 task 가 다음 녹화 첫 에피소드에 새면 안 된다."""
        return int(self.r.delete(C.RECORD_TASK))

    # ── 녹화 시나리오 (계획: 게이트웨이 → wrapper, 진행: wrapper → 게이트웨이) ──

    def set_record_scenario_plan(self, plan: dict) -> None:
        self.r.set(C.RECORD_SCENARIO_PLAN, json.dumps(plan, ensure_ascii=False))

    def record_scenario_plan(self) -> dict | None:
        return self._json_key(C.RECORD_SCENARIO_PLAN)

    def set_record_scenario_state(self, state: dict) -> None:
        self.r.set(C.RECORD_SCENARIO_STATE, json.dumps(state, ensure_ascii=False))

    def record_scenario_state(self) -> dict | None:
        return self._json_key(C.RECORD_SCENARIO_STATE)

    def clear_record_scenario(self) -> int:
        """세션 격리 — 지난 녹화의 계획을 다음 녹화의 wrapper 가 집으면 안 된다."""
        return int(self.r.delete(C.RECORD_SCENARIO_PLAN, C.RECORD_SCENARIO_STATE))

    def _json_key(self, key: str) -> dict | None:
        raw = self.r.get(key)
        if raw is None:
            return None
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    # ── 녹화 프리뷰 (wrapper → 게이트웨이) ──

    def put_preview(self, name: str, jpeg: bytes) -> None:
        """최신 프레임으로 덮어쓴다. TTL 이 stale 판정을 대신한다."""
        self.rb.set(C.preview_key(name), jpeg, px=C.PREVIEW_TTL_MS)

    def get_preview(self, name: str) -> bytes | None:
        return self.rb.get(C.preview_key(name))

    def preview_names(self) -> list[str]:
        """살아 있는(TTL 안 지난) 프리뷰 카메라 이름."""
        return sorted(
            C.preview_name(k) for k in self.r.scan_iter(match=C.PREVIEW_PATTERN)
        )

    def clear_previews(self) -> int:
        keys = list(self.r.scan_iter(match=C.PREVIEW_PATTERN))
        return int(self.r.delete(*keys)) if keys else 0

    # ── 시각 검출 (detectord → 소비자) ──

    def put_detections(self, name: str, payload: dict) -> None:
        """최신 검출로 덮어쓴다. TTL 이 stale 판정의 안전망이다 (계약 주석 참고)."""
        self.r.set(C.vision_key(name), json.dumps(payload), px=C.VISION_TTL_MS)

    def get_detections(self, name: str) -> dict | None:
        raw = self.r.get(C.vision_key(name))
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return None

    def detection_names(self) -> list[str]:
        """살아 있는(TTL 안 지난) 검출 카메라 이름."""
        return sorted(
            C.vision_name(k) for k in self.r.scan_iter(match=C.VISION_PATTERN)
        )

    # ── 조명 측정 (게이트웨이 샘플러 → 소비자) ──

    def put_light(self, name: str, payload: dict) -> None:
        """최신 조명 특징으로 덮어쓴다. vision 과 같은 규칙 (계약 주석 참고)."""
        self.r.set(C.light_key(name), json.dumps(payload), px=C.LIGHT_TTL_MS)

    def get_light(self, name: str) -> dict | None:
        raw = self.r.get(C.light_key(name))
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return None

    def light_names(self) -> list[str]:
        """살아 있는(TTL 안 지난) 조명 측정 카메라 이름."""
        return sorted(
            C.light_name(k) for k in self.r.scan_iter(match=C.LIGHT_PATTERN)
        )

    # ── 가드 (밖의 감시 → 도는 추론·텔레옵, feature/space-middleware.md) ──

    def put_guard(self, arm: str, hold: bool, why: str = "", by: str = "", ttl_ms: int = C.GUARD_TTL_MS, scale: float = 1.0,
                  walls: list[dict] | None = None, at: dict[str, float] | None = None) -> None:
        """세우거나(`hold`) 늦추거나(`scale` < 1) 가까운 벽을 말하거나(`walls` — 관절이 `at` 일 때 잰) 괜찮다고 한다.
        `ttl_ms` 안에 다시 안 쓰면 듣는 쪽은 팔을 세운다. 모양은 contract.py."""
        p = self.r.pipeline()
        said = {"hold": bool(hold), "why": why, "by": by, "scale": float(scale), **({"walls": walls, "at": at} if walls and at else {})}
        p.set(C.guard_key("lease", arm), json.dumps(said, ensure_ascii=False), px=ttl_ms)
        p.set(C.guard_key("on", arm), by or "?")
        p.execute()

    def drop_guard(self, arm: str) -> None:
        """손을 뗀다 — 이제 안 써도 서지 않는다."""
        self.r.delete(C.guard_key("on", arm), C.guard_key("lease", arm))

    def guard(self, arm: str) -> dict | None:
        """None 이면 아무도 손을 안 댔다. `stale` 이면 손을 대던 감시가 끊겼다(`hold` 는 True)."""
        on, lease = self.r.mget(C.guard_key("on", arm), C.guard_key("lease", arm))
        if on is None:
            return None
        if lease is None:
            return {"hold": True, "why": "감시가 끊겼습니다", "by": on, "stale": True}
        return {**json.loads(lease), "stale": False}

    def put_guard_reader(self, arm: str, info: dict) -> None:
        self.r.set(C.guard_key("reader", arm), json.dumps(info), px=C.GUARD_READER_TTL_MS)

    def guard_reader(self, arm: str) -> dict | None:
        raw = self.r.get(C.guard_key("reader", arm))
        return json.loads(raw) if raw else None

    def drop_guard_reader(self, arm: str) -> None:
        self.r.delete(C.guard_key("reader", arm))

    # ── 카메라 자세 (보정한 쪽 → 좌표를 재는 쪽) ──

    def put_cam_views(self, arm: str, cams: dict[str, dict], by: str = "") -> None:
        """이 팔에서 본 카메라들. `CAM_VIEWS_TTL_MS` 안에 다시 안 쓰면 사라진다. 모양은 contract.py."""
        self.r.set(C.cam_views_key(arm), json.dumps({"by": by, "cams": cams}, ensure_ascii=False), px=C.CAM_VIEWS_TTL_MS)

    def cam_views(self, arm: str) -> dict[str, dict]:
        """컬러 세그먼트 이름 → 카메라. 알리는 쪽이 없으면 빈 dict."""
        raw = self.r.get(C.cam_views_key(arm))
        return json.loads(raw)["cams"] if raw else {}

    # ── 플러그인 상태 (plugin → 화면) ──

    def put_plugin_state(self, name: str, state: dict) -> None:
        """플러그인 자기 상태 KV. 루프마다 갱신 — TTL 이 stale 판정을 대신한다."""
        self.r.set(C.plugin_state_key(name), json.dumps(state), px=C.PLUGIN_STATE_TTL_MS)

    def get_plugin_state(self, name: str) -> dict | None:
        raw = self.r.get(C.plugin_state_key(name))
        return json.loads(raw) if raw else None

    def push_plugin_command(self, name: str, command: dict) -> None:
        key = C.plugin_cmd_key(name)
        self.r.rpush(key, json.dumps(command))
        self.r.pexpire(key, C.PLUGIN_CMD_TTL_MS)

    def pop_plugin_command(self, name: str) -> dict | None:
        """논블로킹 — 없으면 None. 플러그인 루프가 매 바퀴 비운다."""
        raw = self.r.lpop(C.plugin_cmd_key(name))
        return json.loads(raw) if raw else None

    # ── 플러그인 토픽 (plugin → plugin) ──

    def put_topic(self, topic: str, data, publisher: str = "", ttl_ms: int | None = None) -> dict:
        """토픽 최신값. `seq` 는 발행마다 1씩 — 소비자가 "새 값인가"를 가른다."""
        key = C.plugin_topic_key(topic)
        prev = self.r.get(key)
        seq = (json.loads(prev).get("seq", 0) + 1) if prev else 1
        payload = {"topic": topic, "publisher": publisher, "seq": seq, "ts": time.time(), "data": data}
        self.r.set(key, json.dumps(payload, ensure_ascii=False), px=ttl_ms or C.PLUGIN_TOPIC_TTL_MS)
        return payload

    def get_topic(self, topic: str) -> dict | None:
        raw = self.r.get(C.plugin_topic_key(topic))
        return json.loads(raw) if raw else None

    def topic_names(self) -> list[str]:
        return sorted(C.plugin_topic_name(k) for k in self.r.scan_iter(match=C.PLUGIN_TOPIC_PATTERN))

    def put_vision_meta(self, publisher: str, meta: dict) -> None:
        """검출 발행자 자기소개(모델·설정). 발행자별 키 — 루프마다 갱신, TTL 이 stale 판정을 대신한다."""
        self.r.set(C.vision_meta_key(publisher), json.dumps({**meta, "publisher": publisher}),
                   px=C.VISION_META_TTL_MS)

    def get_vision_meta(self, publisher: str) -> dict | None:
        raw = self.r.get(C.vision_meta_key(publisher))
        return json.loads(raw) if raw else None

    def vision_meta_names(self) -> list[str]:
        """살아 있는 검출 발행자 이름들."""
        return sorted(C.vision_meta_name(k) for k in self.r.scan_iter(match=C.VISION_META_PATTERN))


    # ── 학습 job 레지스트리 ──

    def put_job(self, job_id: str, record: dict) -> None:
        self.r.hset(C.TRAIN_JOBS, job_id, json.dumps(record))
        self.r.publish(C.CH_TRAIN_JOBS, json.dumps({"job_id": job_id}))

    def get_job(self, job_id: str) -> dict | None:
        raw = self.r.hget(C.TRAIN_JOBS, job_id)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return None

    def list_jobs(self) -> list[dict]:
        out = []
        for raw in (self.r.hgetall(C.TRAIN_JOBS) or {}).values():
            try:
                out.append(json.loads(raw))
            except (TypeError, ValueError):
                continue
        return out

    def delete_job(self, job_id: str) -> None:
        self.r.hdel(C.TRAIN_JOBS, job_id)
        self.r.delete(C.train_log_key(job_id))
        self.r.hdel(C.TRAIN_LOG_LINES, job_id)
        self.r.publish(C.CH_TRAIN_JOBS, json.dumps({"job_id": job_id, "deleted": True}))

    # ── 로더 실측 프로파일 ──

    def put_loader_profile(self, key: str, profile: dict) -> None:
        self.r.hset(C.TRAIN_LOADER_PROFILES, key, json.dumps(profile))

    def get_loader_profile(self, key: str) -> dict | None:
        raw = self.r.hget(C.TRAIN_LOADER_PROFILES, key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return None

    # ── GPU 메모리 실측 프로파일 ──

    def put_mem_profile(self, key: str, profile: dict) -> None:
        self.r.hset(C.TRAIN_MEM_PROFILES, key, json.dumps(profile))

    def get_mem_profile(self, key: str) -> dict | None:
        raw = self.r.hget(C.TRAIN_MEM_PROFILES, key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return None

    # ── job 로그 링버퍼 ──

    def append_job_log(self, job_id: str, line: str) -> int:
        """줄을 붙이고 **전체 줄 수**를 돌려준다 — 그 값이 다음 `from` 커서다.

        `LTRIM` 으로 앞을 버리므로 리스트 길이는 상한에서 멈추지만,
        커서는 **버린 것까지 포함한 누적 개수**여야 프론트가 "몇 줄 놓쳤나"를 안다.
        """
        key = C.train_log_key(job_id)
        pipe = self.r.pipeline()
        pipe.rpush(key, line)
        pipe.ltrim(key, -C.TRAIN_LOG_MAX, -1)
        pipe.hincrby(C.TRAIN_LOG_LINES, job_id, 1)
        return int(pipe.execute()[-1])

    def job_logs(self, job_id: str, start: int = 0, limit: int = 500) -> list[str]:
        """링버퍼에서 잘라 읽는다. `start` 는 **버퍼 내 인덱스**다."""
        return self.r.lrange(C.train_log_key(job_id), start, start + limit - 1) or []

    def job_log_stats(self, job_id: str) -> dict:
        """버퍼 길이와 누적 줄 수. 둘이 다르면 앞부분이 잘렸다는 뜻이다."""
        buffered = int(self.r.llen(C.train_log_key(job_id)) or 0)
        total = int(self.r.hget(C.TRAIN_LOG_LINES, job_id) or 0)
        return {"buffered": buffered, "total": total, "dropped": max(0, total - buffered)}

    # ── 데몬 RPC ──

    def rpc_call(self, daemon: str, method: str, args: list | None = None,
                 timeout: int = C.RPC_TIMEOUT_S):
        """데몬에 요청하고 응답을 기다린다. 데몬이 없으면 `TimeoutError`.

        요청 id 를 여기서 만들고 응답 전용 키로 받는다 — 여러 요청자가 섞이지 않는다.
        """
        rid = uuid.uuid4().hex
        self.r.lpush(C.rpc_queue(daemon), json.dumps(
            {"id": rid, "method": method, "args": args or []}))
        item = self._brpop(C.rpc_reply_key(rid), timeout)
        if item is None:
            raise TimeoutError(f"{daemon}.{method} 응답 없음 ({timeout}s) — 데몬이 떠 있나요?")
        reply = json.loads(item[1])
        if not reply.get("ok"):
            raise RuntimeError(f"{daemon}.{method}: {reply.get('error')}")
        return reply.get("result")

    def rpc_next_request(self, daemon: str, timeout: int = 1) -> dict | None:
        """데몬 쪽 — 다음 요청. 타임아웃이면 `None` (종료 플래그 확인용)."""
        item = self._brpop(C.rpc_queue(daemon), timeout)
        if item is None:
            return None
        try:
            return json.loads(item[1])
        except (TypeError, ValueError):
            return None

    def rpc_reply(self, request_id: str, ok: bool, result=None, error: str = "") -> None:
        payload = {"ok": ok, "result": result} if ok else {"ok": False, "error": error}
        key = C.rpc_reply_key(request_id)
        pipe = self.r.pipeline()
        pipe.lpush(key, json.dumps(payload))
        # 요청자가 타임아웃으로 떠나면 응답이 영원히 남는다 — TTL 로 청소한다
        pipe.pexpire(key, C.RPC_REPLY_TTL_MS)
        pipe.execute()

    # ── 데몬 생존 ──

    def mark_alive(self, daemon: str, info: dict | None = None) -> None:
        """생존 표시. `info` 를 주면 자기 보고(pid·기동 시각·소스 mtime)를 싣는다.

        게이트웨이가 컨테이너 안이면 호스트의 systemd 도 파일도 안 보인다 —
        그쪽에서 알 수 있는 건 이 키에 실어 보낸 것이 전부다.
        """
        value = json.dumps(info) if info else "1"
        self.r.set(C.daemon_alive_key(daemon), value, px=C.DAEMON_ALIVE_TTL_MS)

    def is_alive(self, daemon: str) -> bool:
        # 값이 "1"(구버전)이든 JSON 이든, 키가 살아 있으면 데몬이 살아 있는 것이다
        try:
            return self.r.get(C.daemon_alive_key(daemon)) is not None
        except Exception:
            return False

    def daemon_info(self, daemon: str) -> dict | None:
        """생존 키의 자기 보고. 죽었으면 `None`, 구버전 데몬("1")이면 `{}`."""
        try:
            raw = self.r.get(C.daemon_alive_key(daemon))
        except Exception:
            return None
        if raw is None:
            return None
        try:
            info = json.loads(raw)
            return info if isinstance(info, dict) else {}
        except (TypeError, ValueError):
            return {}

    def ping(self) -> bool:
        try:
            return bool(self.r.ping())
        except Exception:
            return False


# ── 데몬 자기 보고 ──────────────────────────────────────────────────────────────

_SELF_STARTED = time.time()
_self_scan = {"at": 0.0, "mtime": 0.0}


def self_report(repo, sources, rescan_s: float = 10.0) -> dict:
    """`mark_alive(info=)` 에 실을 자기 보고.

    "이 유닛보다 새 코드가 있나"는 파일이 보이는 쪽만 잴 수 있다 — 데몬 자신이다.
    스캔은 `rescan_s` 마다 한 번만 한다: 하트비트는 초 단위로 도는데 rglob 을
    매번 돌리면 그게 하트비트를 늦춘다.
    """
    now = time.time()
    if now - _self_scan["at"] > rescan_s:
        newest = 0.0
        for rel in sources:
            p = Path(repo) / rel
            files = [p] if p.is_file() else (p.rglob("*.py") if p.is_dir() else [])
            for f in files:
                if "__pycache__" in f.parts:
                    continue
                try:
                    newest = max(newest, f.stat().st_mtime)
                except OSError:
                    pass
        _self_scan.update(at=now, mtime=newest)
    if "versions" not in _self_scan:
        _self_scan["versions"] = dist_versions(sources)
    return {"pid": os.getpid(), "started": _SELF_STARTED,
            "code_mtime": _self_scan["mtime"],
            # 이 데몬이 실제로 깐 패키지 버전 — 화면의 [버전] 이 그린다. 한 번만 잰다:
            # 프로세스가 도는 동안 바뀔 수 없다 (바뀌면 그건 재시작이다)
            "versions": _self_scan["versions"]}


def dist_versions(sources) -> dict[str, str]:
    """이 데몬의 소스 목록에서 **pip 배포명**을 끌어내 버전을 잰다.

    `bus` → `piper-bus` 처럼 우리 패키지는 디렉토리 이름에서, 바깥 것(mujoco·
    pyrealsense2…)은 계약의 `DAEMON_DISTS` 에서 — 데몬 이름은 `daemons/<이름>.py` 로
    안다. 없는 배포는 **빼놓는다** — "-" 를 지어내지 않는다.
    """
    from importlib import metadata

    from piper_bus import contract as C

    wanted: list[str] = []
    for rel in sources:
        rel = str(rel)
        if rel.startswith("daemons/") and rel.endswith(".py"):
            wanted.extend(C.DAEMON_DISTS.get(rel[len("daemons/"):-3], ()))
        elif "/" not in rel:
            wanted.append(f"piper-{rel}")
    out: dict[str, str] = {}
    for name in wanted:
        try:
            out[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            continue
        except Exception:
            continue
    return out
