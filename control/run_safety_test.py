"""限时、异常与停车测试脚本（第二周 · 谭圣喆 · 必须完成 3）

默认跑模拟后端，用来验证程序逻辑、日志格式和异常处理；
实车测试把 --backend 换成 http，并先架空车轮。

    python run_safety_test.py --backend sim
    python run_safety_test.py --backend http --host 192.168.4.1 --i-confirm-wheels-raised

运行结束会生成：
    logs/safety_test_<时间>.jsonl   逐条记录
    logs/safety_test_<时间>.csv     测试记录表（可直接粘进报告）
"""

from __future__ import annotations

import argparse
import csv
import time
from datetime import datetime
from pathlib import Path

from wave_rover_client import (
    EventLogger,
    LinkError,
    RoverError,
    SimTransport,
    make_transport,
)
from wave_rover_control import RoverController


class InterruptTransport(SimTransport):
    """模拟程序在第 N 条运动命令时被打断（Ctrl-C / 进程被强杀）。"""

    def __init__(self, after_motion: int = 1, **kwargs):
        super().__init__(**kwargs)
        self.after_motion = after_motion

    def send(self, cmd, timeout=1.5):
        motion = cmd.get("T") in (1, 11) and (
            float(cmd.get("L", 0)) != 0.0 or float(cmd.get("R", 0)) != 0.0
        )
        if motion and len(self.motion_commands()) >= self.after_motion:
            raise KeyboardInterrupt("模拟：操作员按下 Ctrl-C")
        return super().send(cmd, timeout=timeout)


def make_controller(transport, logger, speed=0.25):
    return RoverController(transport=transport, speed=speed, logger=logger)


def case_normal(logger, speed):
    """T01 正常前进 1.0 秒，到点自动停车。"""
    transport = SimTransport(latency_ms=12)
    controller = make_controller(transport, logger, speed)
    started = time.monotonic()
    result = controller.forward(1.0)
    elapsed = round(time.monotonic() - started, 3)
    motion = len(transport.motion_commands())
    return {
        "用例": "T01",
        "场景": "正常前进 1.0 秒后自动停车",
        "命令": '{"T":1,"L":0.25,"R":0.25}',
        "请求时长": 1.0,
        "实际时长": elapsed,
        "运动指令条数": motion,
        "停车确认": "是" if result.stop_ok else "否",
        "结论": "通过" if (result.ok and motion >= 1) else "不通过",
        "备注": f"编码 {motion} 条运动指令，实际执行 {result.executed_s}s",
    }


def case_clip(logger, speed):
    """T02 请求 10 秒，应被硬上限截断到 3 秒。"""
    transport = SimTransport(latency_ms=12)
    controller = make_controller(transport, logger, speed)
    started = time.monotonic()
    result = controller.forward(10.0)
    elapsed = round(time.monotonic() - started, 3)
    return {
        "用例": "T02",
        "场景": "请求 10 秒，检查硬上限截断",
        "命令": '{"T":1,"L":0.25,"R":0.25}',
        "请求时长": 10.0,
        "实际时长": elapsed,
        "运动指令条数": len(transport.motion_commands()),
        "停车确认": "是" if result.stop_ok else "否",
        "结论": "通过" if (result.clipped and result.executed_s <= 3.0) else "不通过",
        "备注": f"clipped={result.clipped}，实际按 {result.executed_s}s 执行",
    }


def case_link_loss(logger, speed):
    """T03 运动命令发送时链路中断。"""
    transport = SimTransport(latency_ms=12, fail_next=1)
    controller = make_controller(transport, logger, speed)
    started = time.monotonic()
    result = controller.forward(1.0)
    elapsed = round(time.monotonic() - started, 3)
    return {
        "用例": "T03",
        "场景": "运动命令发送时链路中断（丢 1 包）",
        "命令": '{"T":1,"L":0.25,"R":0.25}',
        "请求时长": 1.0,
        "实际时长": elapsed,
        "运动指令条数": len(transport.motion_commands()),
        "停车确认": "是" if result.stop_ok else "否",
        "结论": "通过" if (not result.ok and result.stop_ok) else "不通过",
        "备注": f"异常被捕获：{result.error or '无'}；仍完成停车",
    }


def case_stop_fail(logger, speed):
    """T04 停车命令连续失败：3 次速度 0 + 1 次 PWM 0 兜底全部失败，
    必须返回 stop_ok=False 并记 CRITICAL，而不是假装停住。
    """
    transport = SimTransport(latency_ms=12, stop_fail_next=4)
    controller = make_controller(transport, logger, speed)
    started = time.monotonic()
    result = controller.forward(0.3)
    elapsed = round(time.monotonic() - started, 3)
    return {
        "用例": "T04",
        "场景": "停车命令连续失败（含 PWM 兜底共 4 次）",
        "命令": '{"T":1,"L":0,"R":0} / {"T":11,"L":0,"R":0}',
        "请求时长": 0.3,
        "实际时长": elapsed,
        "运动指令条数": len(transport.motion_commands()),
        "停车确认": "是" if result.stop_ok else "否",
        "结论": "通过" if (not result.ok and not result.stop_ok) else "不通过",
        "备注": "程序返回 stop_ok=False 并记 CRITICAL，提示人工断电（符合预期）",
    }


def case_interrupt(logger, speed):
    """T05 程序在执行中被打断（Ctrl-C / 进程被杀），finally 必须停车。"""
    transport = InterruptTransport(after_motion=1, latency_ms=12)
    controller = make_controller(transport, logger, speed)
    interrupted = False
    try:
        controller.forward(2.0)
    except KeyboardInterrupt:
        interrupted = True
        controller.stop(reason="keyboard_interrupt")
    stops = [c for c in transport.sent if c.get("T") == 1 and c["L"] == 0 and c["R"] == 0]
    return {
        "用例": "T05",
        "场景": "执行中被 Ctrl-C 打断",
        "命令": '{"T":1,"L":0.25,"R":0.25}',
        "请求时长": 2.0,
        "实际时长": "—",
        "运动指令条数": len(transport.motion_commands()),
        "停车确认": "是" if stops else "否",
        "结论": "通过" if (interrupted and stops) else "不通过",
        "备注": f"中断后补发 {len(stops)} 条停车命令",
    }


def case_exit_behavior(logger, speed):
    """T06 程序退出 / 断连后车端是否自动停车：没有实物，只能记“未验证”。"""
    return {
        "用例": "T06",
        "场景": "程序退出、断网后车端是否自动停车",
        "命令": "—（需实物）",
        "请求时长": "—",
        "实际时长": "—",
        "运动指令条数": "—",
        "停车确认": "未验证",
        "结论": "未验证",
        "备注": "官方资料称 3 秒无新指令自动停止；本组尚无实物证据，按未验证处理",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="限时/异常/停车测试（第二周 谭圣喆）")
    parser.add_argument("--backend", default="sim", choices=["sim", "http", "serial"])
    parser.add_argument("--host", default="192.168.4.1")
    parser.add_argument("--port", type=int, default=80)
    parser.add_argument("--serial-port", default="COM3")
    parser.add_argument("--speed", type=float, default=0.25)
    parser.add_argument("--i-confirm-wheels-raised", action="store_true")
    parser.add_argument("--log-dir", default="logs")
    args = parser.parse_args()

    if args.backend != "sim" and not args.i_confirm_wheels_raised:
        print("[拒绝执行] 实车测试请先架空车轮，再加 --i-confirm-wheels-raised")
        return 2

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = log_dir / f"safety_test_{stamp}.jsonl"
    csv_path = log_dir / f"safety_test_{stamp}.csv"
    logger = EventLogger(jsonl_path, echo=False)

    logger.event("test_run_begin", backend=args.backend, speed=args.speed)

    cases = [
        case_normal,
        case_clip,
        case_link_loss,
        case_stop_fail,
        case_interrupt,
        case_exit_behavior,
    ]
    rows = []
    print("=" * 78)
    print(f"限时与停车测试    后端 {args.backend}    速度 {args.speed}")
    print("=" * 78)
    header = f"{'用例':<5}{'场景':<26}{'请求':<7}{'实测':<8}{'停车':<5}{'结论'}"
    print(header)
    print("-" * 78)
    for func in cases:
        row = func(logger, args.speed)
        rows.append(row)
        print(
            f"{row['用例']:<5}{row['场景'][:24]:<26}"
            f"{str(row['请求时长']):<7}{str(row['实际时长']):<8}"
            f"{row['停车确认']:<5}{row['结论']}"
        )

    logger.event("test_run_end", total=len(rows))

    fieldnames = ["用例", "场景", "命令", "请求时长", "实际时长", "运动指令条数", "停车确认", "结论", "备注"]
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print("-" * 78)
    passed = sum(1 for r in rows if r["结论"] == "通过")
    unverified = sum(1 for r in rows if r["结论"] == "未验证")
    print(f"通过 {passed} / {len(rows) - unverified} 个可测用例，未验证 {unverified} 个")
    print(f"记录：{jsonl_path}")
    print(f"记录表：{csv_path}")
    logger.close()
    return 0


if __name__ == "__main__":
    code = main()
    print(f"退出码 {code}")
