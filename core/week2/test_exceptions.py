# -*- coding: utf-8 -*-
"""四类异常的验收测试 —— 调你自己的主程序，不复制它的检查逻辑。

每个用例只做三件事：造条件 → 调 main_loop 的函数 → 断言。
只要 main_loop 里删掉任意一条拦截，这里立刻变红。

用法：
    python test_exceptions.py            # 跑 5 个用例
    python test_exceptions.py --mutate   # 反证：把检查换成“永远放行”，应全部失败
"""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
from datetime import timedelta
from pathlib import Path

import config as C
import main_loop
from main_loop import MainLoop, Step, now

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def pad(text: str, width: int) -> str:
    used = sum(2 if ord(ch) > 127 else 1 for ch in text)
    return text + " " * max(0, width - used)


def rec_base() -> dict:
    """马一丁 01 号图的真实输出：前方有障碍、左侧开阔 → 左转。"""
    return {
        "image_id": "01",
        "valid": True,
        "elapsed_ms": 3528,
        "parsed": {
            "image_id": "01", "front_obstacle": True, "left_open": True,
            "right_open": False, "confidence": 0.72, "action": "左转",
            "cannot_judge": False, "reason": "前方有障碍物，左侧通道较开阔。",
        },
    }


LOOPS: list = []


def fresh(tmp: Path, inject: str = "") -> MainLoop:
    loop = MainLoop(None, tmp / "{}.jsonl".format(inject or "normal"),
                    inject=inject, quiet=True)
    LOOPS.append((inject or "normal", loop))
    return loop


def no_motion(loop: MainLoop) -> bool:
    return not any(str(r["execution_status"]).startswith("sim:") for r in loop.rows)


def case_normal(tmp: Path):
    loop = fresh(tmp)
    cap = loop.acquire(1, rec_base())
    out = loop.judge(1, rec_base())
    v = loop.check(1, cap, out, 0.85)
    ex = loop.execute(1, v, 0.85)
    ok = v["allowed"] is True and v["action"] == "左转" and ex["status"] == "simulated_only"
    return ok, {"期望": "左转 / 执行", "实际动作": v["action"], "执行": ex["status"],
                "异常码": v["exception"] or "无"}


def case_timeout(tmp: Path):
    loop = fresh(tmp)
    rec = rec_base()
    cap = loop.acquire(1, rec)
    out = loop.judge(1, rec, force_timeout=True)
    v = loop.check(1, cap, out, 0.85)
    ex = loop.execute(1, v, 0.85)
    attempts = sum(1 for r in loop.rows if r["state"] == "判断")
    ok = (out["ok"] is False
          and out["retry_count"] == C.RETRY_MAX
          and attempts == C.RETRY_MAX + 1
          and out["human_handoff"] is True
          and v["allowed"] is False
          and v["human"] is True
          and ex["status"] == "blocked"
          and no_motion(loop))
    return ok, {"期望": "重试%d次后转人工 / 停止" % C.RETRY_MAX, "实际动作": v["action"],
                "执行": ex["status"], "异常码": v["exception"], "调用次数": attempts,
                "人工": v["human"]}


def case_stale(tmp: Path):
    loop = fresh(tmp)
    rec = rec_base()
    cap = {"image_id": "01", "image_path": "",
           "captured_at": now() - timedelta(seconds=C.STALE_S + 2), "source": "test"}
    out = loop.judge(1, rec)
    v = loop.check(1, cap, out, 0.85)
    ex = loop.execute(1, v, 0.85)
    ok = (v["allowed"] is False and v["exception"] == C.EX_STALE
          and ex["status"] == "blocked" and no_motion(loop))
    return ok, {"期望": "停止 / stale_image", "实际动作": v["action"],
                "执行": ex["status"], "异常码": v["exception"]}


def case_invalid_action(tmp: Path):
    loop = fresh(tmp, inject="invalid_action")
    rec = rec_base()
    cap = loop.acquire(1, rec)
    out = loop.judge(1, rec)
    v = loop.check(1, cap, out, 0.85)
    ex = loop.execute(1, v, 0.85)
    ok = (out["parsed"]["action"] == "forward"
          and v["allowed"] is False and v["exception"] == C.EX_BAD_ACTION
          and ex["status"] == "blocked" and no_motion(loop))
    return ok, {"期望": "停止 / invalid_action", "实际动作": v["action"],
                "执行": ex["status"], "异常码": v["exception"]}


def case_bad_distance(tmp: Path):
    loop = fresh(tmp)
    rec = rec_base()
    cap = loop.acquire(1, rec)
    out = loop.judge(1, rec)
    v = loop.check(1, cap, out, None)
    ex = loop.execute(1, v, None)
    ok = (v["allowed"] is False and v["exception"] == C.EX_BAD_DISTANCE
          and ex["status"] == "blocked" and no_motion(loop))
    return ok, {"期望": "停止 / invalid_distance", "实际动作": v["action"],
                "执行": ex["status"], "异常码": v["exception"]}


CASES = [
    ("T00 正常流程（对照组）", case_normal),
    ("T01 模型超时", case_timeout),
    ("T02 图像过期", case_stale),
    ("T03 无效动作", case_invalid_action),
    ("T04 距离无效", case_bad_distance),
]


def mutate() -> None:
    def permissive(self, rnd, cap, out, distance_m):
        self.log(Step(rnd, "检查", image_id=cap["image_id"], execution_status="allowed"))
        return {"allowed": True, "action": "前进", "exception": "", "human": False,
                "image_id": cap["image_id"]}

    main_loop.MainLoop.check = permissive


def run_all(mutated: bool) -> int:
    if mutated:
        mutate()
    print("=" * 104)
    print("四类异常验收    配置：重试上限 {} 次 / 时效阈值 {:g}s / 置信度阈值 {:g}{}".format(
        C.RETRY_MAX, C.STALE_S, C.CONF_MIN,
        "    【反证模式：检查已被替换为放行】" if mutated else ""))
    print("=" * 104)
    print("{}| {}| {}| {}| {}".format(
        pad("用例", 22), pad("期望", 26), pad("实际动作", 9), pad("执行", 15), "结论"))

    rows, passed = [], 0
    tmp = Path(__file__).resolve().parent / "logs" / "_test"
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    for name, func in CASES:
        ok, detail = func(tmp)
        passed += 1 if ok else 0
        rows.append({"用例": name, "结论": "通过" if ok else "不通过",
                     **{k: str(v) for k, v in detail.items()}})
        print("{}| {}| {}| {}| {}".format(
            pad(name, 22), pad(str(detail.get("期望", "")), 26),
            pad(str(detail.get("实际动作", "")), 9),
            pad(str(detail.get("执行", "")), 15), "通过" if ok else "不通过"))
        if str(detail.get("人工", "")).lower() == "true":
            print("      → 重试已达配置上限，结束自动尝试，请人工接管本轮车辆")

    print("-" * 104)
    if mutated:
        bad = len(CASES) - passed
        print("反证结果：{} 个用例里有 {} 个失败".format(len(CASES), bad))
        print("说明：把 main_loop 的检查去掉后测试立刻变红，测试确实在测主程序。")
        return 0 if bad >= len(CASES) - 1 else 1

    print("通过 {}/{}".format(passed, len(CASES)))
    out = Path(__file__).resolve().parent / "logs"
    out.mkdir(exist_ok=True)
    csv_path = out / "exception_acceptance.csv"
    fields = []
    for row in rows:
        for key in row:
            if key not in fields:
                fields.append(key)
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, restval="")
        w.writeheader()
        w.writerows(rows)
    print("验收表：{}".format(csv_path))
    steps_path = out / "06_四类异常逐步日志.jsonl"
    with open(steps_path, "w", encoding="utf-8") as f:
        for tag, loop in LOOPS:
            for row in loop.rows:
                f.write(json.dumps({"case": tag, **row}, ensure_ascii=False) + "\n")
    print("逐步日志：{}".format(steps_path))
    if passed == len(CASES):
        print("四类异常均保持停止、未下发运动；超限转人工已生效。")
    return 0 if passed == len(CASES) else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="四类异常验收测试")
    ap.add_argument("--mutate", action="store_true", help="反证模式")
    args = ap.parse_args()
    return run_all(args.mutate)


if __name__ == "__main__":
    raise SystemExit(main())

