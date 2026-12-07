"""WAVE ROVER 动作控制层（第二周 · 谭圣喆）

对外只暴露少量函数，傅鏻颉的主程序直接调用即可：
    controller = RoverController(transport)
    controller.connect_and_stop()          # 连接并确认停车
    controller.forward(1.0)                # 前进 1 秒后自动停车
    controller.turn_left(0.5)              # 原地左转 0.5 秒
    controller.emergency_stop()            # 立即停车

安全约定（本周的核心要求）：
    1. 任何运动都必须带有限执行时长，函数返回前一定发过停止命令；
    2. 请求时长超过硬上限会被截断，并在结果里标出 clipped=True；
    3. 执行中按 1 秒间隔续发运动命令，避免触发车端 3 秒心跳超时；
    4. 出现异常也走 finally 停车，停车失败重试后返回 stop_ok=False，
       脚本必须提示“立即人工断电”，不允许假装停住了。
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Optional

from wave_rover_client import (
    EventLogger,
    LinkError,
    RoverError,
    emergency_cmd,
    pwm_cmd,
    speed_cmd,
    stop_cmd,
)

# 单条运动命令的硬上限（秒）。超过就截断，避免程序卡住时车一直跑。
MAX_DURATION_S = 3.0
# 续发间隔（秒）。必须小于车端 3 秒心跳超时，否则运动会被车端自己中断。
HEARTBEAT_S = 1.0
# 速度档位（官方范围 -0.5 ~ +0.5，0.25 约等于 50% PWM）
SPEED_SLOW = 0.15
SPEED_NORMAL = 0.25
SPEED_FAST = 0.35

# 动作 -> (左轮倍数, 右轮倍数)。左轮为正，右轮为正时前进。
ACTION_VECTORS = {
    "forward": (1.0, 1.0),
    "backward": (-1.0, -1.0),
    "left": (-1.0, 1.0),     # 原地左转：左轮后退、右轮前进
    "right": (1.0, -1.0),    # 原地右转：左轮前进、右轮后退
    "stop": (0.0, 0.0),
}

ACTION_NAMES_CN = {
    "forward": "前进",
    "backward": "后退",
    "left": "左转",
    "right": "右转",
    "stop": "停止",
}


@dataclass
class MoveResult:
    """一条运动命令的完整结果，主程序直接读这个结构就行。"""

    action: str
    action_cn: str
    requested_s: float
    executed_s: float
    clipped: bool
    speed: float
    cmd_left: float
    cmd_right: float
    stop_reason: str
    stop_ok: bool
    ok: bool
    error: str = ""
    sim: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class RoverController:
    """把“发命令 + 计时 + 停车 + 记录”封装成一个类。"""

    def __init__(
        self,
        transport,
        speed: float = SPEED_NORMAL,
        max_duration: float = MAX_DURATION_S,
        heartbeat: float = HEARTBEAT_S,
        stop_attempts: int = 3,
        logger: Optional[EventLogger] = None,
    ):
        self.transport = transport
        self.speed = float(speed)
        self.max_duration = float(max_duration)
        self.heartbeat = float(heartbeat)
        self.stop_attempts = int(stop_attempts)
        self.logger = logger or EventLogger()
        self.is_sim = getattr(transport, "name", "") == "sim"

    # ------------------------------------------------------------ 基础操作
    def _send(self, cmd: Dict[str, Any], purpose: str, timeout: float = 1.5):
        started = time.monotonic()
        try:
            reply = self.transport.send(cmd, timeout=timeout)
        except RoverError as exc:
            self.logger.event(
                "send_failed",
                purpose=purpose,
                cmd=cmd,
                error=str(exc),
                sim=self.is_sim,
            )
            raise
        latency_ms = round((time.monotonic() - started) * 1000, 1)
        self.logger.event(
            "send_ok",
            purpose=purpose,
            cmd=cmd,
            reply=reply,
            latency_ms=latency_ms,
            sim=self.is_sim,
        )
        return reply

    def connect_and_stop(self) -> Dict[str, Any]:
        """连接并停止：先用停车命令打通链路，再查一次反馈。

        链路不通时直接抛异常，不做任何运动，避免“以为在控制”其实没连上。
        """
        self.logger.event("connect_begin", link=self.transport.describe(), sim=self.is_sim)
        self._send(stop_cmd(), purpose="connect_stop")
        reply = None
        try:
            reply = self._send({"T": 130}, purpose="connect_feedback")
        except RoverError as exc:
            # 反馈查询失败不算致命：停车命令已经送达
            self.logger.event("feedback_unavailable", error=str(exc), sim=self.is_sim)
        self.logger.event("connect_ok", reply=reply, sim=self.is_sim)
        return {"link": self.transport.describe(), "feedback": reply, "sim": self.is_sim}

    def stop(self, reason: str = "manual") -> bool:
        """软件停车：速度 0，失败时换 PWM 0 再试，全部失败返回 False。"""
        for attempt in range(1, self.stop_attempts + 1):
            try:
                self._send(stop_cmd(), purpose=f"stop#{attempt}({reason})")
                return True
            except RoverError as exc:
                self.logger.event(
                    "stop_attempt_failed",
                    attempt=attempt,
                    reason=reason,
                    error=str(exc),
                    sim=self.is_sim,
                )
                time.sleep(0.1)
        # 速度命令失效时，再用 PWM 0 兜底一次
        try:
            self._send(pwm_cmd(0, 0), purpose=f"stop_pwm_fallback({reason})")
            self.logger.event("stop_pwm_fallback_ok", reason=reason, sim=self.is_sim)
            return True
        except RoverError as exc:
            self.logger.event(
                "stop_give_up",
                reason=reason,
                error=str(exc),
                level="CRITICAL",
                sim=self.is_sim,
            )
            return False

    def emergency_stop(self) -> bool:
        """急停：先发 {"T":0}，再发速度 0 并确认。"""
        ok = False
        try:
            self._send(emergency_cmd(), purpose="emergency")
            ok = True
        except RoverError:
            ok = False
        ok = self.stop(reason="emergency") and ok
        return ok

    # ------------------------------------------------------------ 有限时长运动
    def _pulse(self, left: float, right: float, duration: float) -> None:
        """在 duration 秒内按心跳间隔重复发送运动命令，到点立即退出循环。"""
        cmd = speed_cmd(left, right)
        deadline = time.monotonic() + duration
        next_beat = 0.0
        while True:
            now = time.monotonic()
            if now >= deadline:
                return
            if now >= next_beat:
                self._send(cmd, purpose="motion")
                next_beat = now + min(self.heartbeat, max(deadline - now, 0.05))
            time.sleep(0.01)

    def move(
        self,
        action: str,
        duration: float,
        speed: Optional[float] = None,
    ) -> MoveResult:
        """统一入口：发运动命令 → 限时执行 → 一定停车 → 返回结果。"""
        if action not in ACTION_VECTORS:
            raise ValueError(
                f"未知动作 {action}，只支持：{', '.join(ACTION_VECTORS)}"
            )
        requested = float(duration)
        if requested <= 0:
            raise ValueError("执行时长必须大于 0 秒")
        executed = min(requested, self.max_duration)
        clipped = executed < requested - 1e-9
        used_speed = self.speed if speed is None else float(speed)
        factor_l, factor_r = ACTION_VECTORS[action]
        left = factor_l * used_speed
        right = factor_r * used_speed

        self.logger.event(
            "move_begin",
            action=action,
            requested_s=round(requested, 3),
            executed_s=round(executed, 3),
            clipped=clipped,
            speed=used_speed,
            cmd_left=round(left, 3),
            cmd_right=round(right, 3),
            sim=self.is_sim,
        )
        if clipped:
            self.logger.event(
                "duration_clipped",
                requested_s=round(requested, 3),
                limit_s=self.max_duration,
                sim=self.is_sim,
            )

        error = ""
        stop_reason = "duration_elapsed"
        started = time.monotonic()
        try:
            self._pulse(left, right, executed)
        except Exception as exc:  # 通信异常：记下来，交给 finally 停车
            stop_reason = "exception"
            error = f"{type(exc).__name__}: {exc}"
            self.logger.event(
                "move_aborted", action=action, error=error, sim=self.is_sim
            )
        finally:
            actual = round(time.monotonic() - started, 3)
            stop_ok = self.stop(reason=f"after_{action}")
            self.logger.event(
                "move_end",
                action=action,
                actual_s=actual,
                stop_reason=stop_reason,
                stop_ok=stop_ok,
                ok=(not error) and stop_ok,
                sim=self.is_sim,
            )
        return MoveResult(
            action=action,
            action_cn=ACTION_NAMES_CN.get(action, action),
            requested_s=round(requested, 3),
            executed_s=round(executed, 3),
            clipped=clipped,
            speed=round(used_speed, 3),
            cmd_left=round(left, 3),
            cmd_right=round(right, 3),
            stop_reason=stop_reason,
            stop_ok=stop_ok,
            ok=(not error) and stop_ok,
            error=error,
            sim=self.is_sim,
        )

    # ------------------------------------------------------------ 四个动作
    def forward(self, duration: float, speed: Optional[float] = None) -> MoveResult:
        return self.move("forward", duration, speed)

    def backward(self, duration: float, speed: Optional[float] = None) -> MoveResult:
        return self.move("backward", duration, speed)

    def turn_left(self, duration: float, speed: Optional[float] = None) -> MoveResult:
        return self.move("left", duration, speed)

    def turn_right(self, duration: float, speed: Optional[float] = None) -> MoveResult:
        return self.move("right", duration, speed)

    def close(self) -> None:
        self.stop(reason="close")
        self.logger.close()
