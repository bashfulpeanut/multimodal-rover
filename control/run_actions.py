"""四动作演示脚本（第二周 · 谭圣喆 · 必须完成 2）

用法（无硬件，先验证程序逻辑）：
    python run_actions.py --backend sim --speed 0.25 --duration 1.0

用法（实车，必须先架空车轮）：
    python run_actions.py --backend http --host 192.168.4.1 \
        --i-confirm-wheels-raised --duration 0.8

安全闸门：只要不是 sim 后端，必须显式加 --i-confirm-wheels-raised，
否则程序只做连通性与停车自检，绝不发运动命令。
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

from wave_rover_client import EventLogger, RoverError, make_transport
from wave_rover_control import RoverController, SPEED_NORMAL


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="WAVE ROVER 四动作演示（带限时与停车）")
    parser.add_argument("--backend", default="sim", choices=["http", "serial", "sim"])
    parser.add_argument("--host", default="192.168.4.1", help="AP 模式默认 192.168.4.1")
    parser.add_argument("--port", type=int, default=80)
    parser.add_argument("--serial-port", default="COM3")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--speed", type=float, default=SPEED_NORMAL, help="0.05 ~ 0.5")
    parser.add_argument("--duration", type=float, default=1.0, help="每个动作的时长（秒）")
    parser.add_argument("--pause", type=float, default=1.0, help="动作之间停顿（秒）")
    parser.add_argument(
        "--i-confirm-wheels-raised",
        action="store_true",
        help="确认车轮已架空、现场有人守电源，才允许发运动命令",
    )
    parser.add_argument(
        "--log-dir", default="logs", help="日志目录，默认 logs/"
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_dir = Path(args.log_dir)
    logger = EventLogger(log_dir / f"actions_{stamp}.jsonl")

    try:
        transport = make_transport(
            args.backend, args.host, args.port, args.serial_port, args.baud
        )
    except RoverError as exc:
        print(f"[无法建立链路] {exc}")
        logger.close()
        return 1
    controller = RoverController(transport=transport, speed=args.speed, logger=logger)

    print("=" * 62)
    print(f"WAVE ROVER 四动作演示    后端：{transport.describe()}")
    print(f"速度 {args.speed}    单动作时长 {args.duration}s    日志 {logger.path}")
    if transport.name != "sim":
        print("实车模式：速度 0.25 约等于 50% PWM，请从低速开始")
    else:
        print("模拟模式：没有真实运动，仅验证程序与日志（记录里会标 sim）")
    print("=" * 62)

    if transport.name != "sim" and not args.i_confirm_wheels_raised:
        print("\n[拒绝执行] 未加 --i-confirm-wheels-raised。")
        print("安全要求：首次测试必须架空车轮，现场有人守电源开关。")
        print("本次只做连通性与停车自检：\n")
        try:
            controller.connect_and_stop()
            print("链路正常，停车命令已发送。加参数后可重新运行。")
        except RoverError as exc:
            print(f"链路不通：{exc}")
        finally:
            transport.close()
            logger.close()
        return 2

    ok_count = 0
    results = []
    try:
        info = controller.connect_and_stop()
        print(f"已连接并停车，反馈：{info['feedback']}")

        plan = [
            ("forward", controller.forward),
            ("left", controller.turn_left),
            ("right", controller.turn_right),
            ("backward", controller.backward),
        ]
        for name_cn, func in plan:
            result = func(args.duration)
            results.append(result)
            ok_count += 1 if result.ok else 0
            flag = "OK" if result.ok else "异常"
            print(
                f"  {result.action_cn:<2} 请求 {result.requested_s:.2f}s"
                f" / 实际 {result.executed_s:.2f}s"
                f" / 停车 {'成功' if result.stop_ok else '失败'}"
                f" / {flag}"
            )
            if not result.stop_ok:
                print("  [CRITICAL] 停车未确认，立即人工断电！")
                break
            import time

            time.sleep(args.pause)

        controller.stop(reason="demo_end")
        print("-" * 62)
        print(f"完成 {ok_count}/{len(plan)} 个动作，最后已主动停车。")
    except KeyboardInterrupt:
        print("\n[人工中断] 正在发送停止命令 ...")
        ok = controller.emergency_stop()
        print("停车成功" if ok else "[CRITICAL] 停车失败，立即断电")
        return 130
    except RoverError as exc:
        print(f"\n[失败] {exc}")
        ok = controller.stop(reason="error_exit")
        print("已尝试停车" if ok else "[CRITICAL] 停车失败，立即断电")
        return 1
    finally:
        try:
            controller.stop(reason="finally")
        except Exception:
            pass
        transport.close()
        logger.close()

    print("视频/记录：见 logs 目录，注意录像时把车轮架空状态和电源开关一起拍进去。")
    return 0 if ok_count == 4 else 1


if __name__ == "__main__":
    sys.exit(main())
