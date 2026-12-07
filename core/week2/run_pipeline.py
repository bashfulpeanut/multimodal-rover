# -*- coding: utf-8 -*-
"""综合主程序：接入三家交付 + 冲突与停滞复核（傅鏻颉 · 第二周）

一条命令跑完整流程：采集 → 判断 → 检查 → 短时执行 → 停车 →（下一轮）

三个适配层（都不改别人的代码）：
    ① 采集适配  章佳卿 capture.py 的 {ok, image_id, captured_at, image_path, error}
    ② 模型适配  马一丁 vision_action_checker.py 的 RunRecord / records/latest.json
    ③ 控制适配  谭圣喆 wave_rover_control.RoverController（中文动作 → 英文，停止走 stop()）

用法：
    python run_pipeline.py --records "..\\records\\latest.json"                    # 全模拟回放
    python run_pipeline.py --records ... --distances "03:0.2|1.5"                  # 一次冲突后解除
    python run_pipeline.py --records ... --distances "03:0.2|0.3"                  # 冲突持续 → 复核
    python run_pipeline.py --records ... --capture script --capture-script ..\\capture.py
    python run_pipeline.py --records ... --control real                            # 需要谭的 .py 到位

数据默认全部为模拟/回放；接真模块时只换 --capture / --control / --model。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import config as C

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def now() -> datetime:
    return datetime.now().astimezone()


def pad(text: str, width: int) -> str:
    used = sum(2 if ord(ch) > 127 else 1 for ch in text)
    return text + " " * max(0, width - used)


@dataclass
class Step:
    round: int
    state: str
    image_id: str = ""
    captured_at: str = ""
    captured_at_source: str = ""
    model_ms: int = 0
    suggested_action: str = ""
    check_result: str = ""
    review_reason: str = ""
    execution_status: str = ""
    exception: str = ""
    retry_count: int = 0
    human_handoff: bool = False
    conflict_type: str = ""
    conflict_count: int = 0
    stop_streak: int = 0
    arrival_state: str = ""
    simulated: bool = True
    at: str = ""


# ============================================================ ① 采集适配
class CaptureSource:
    """章佳卿 capture.py 的适配；replay 模式下用现成图片 + 运行时刻。"""

    def __init__(self, mode: str = "replay", script: Path | None = None,
                 python: str = sys.executable, stale_round: int = 0):
        self.mode = mode
        self.script = script
        self.python = python
        self.stale_round = stale_round

    def grab(self, rnd: int, rec: dict) -> dict:
        if self.mode == "script" and self.script and self.script.exists():
            raw = self._call_script()
            return self._parse(raw, fallback_id=rec["image_id"])

        stamp = now()
        source = "loop_clock"
        if self.stale_round == rnd:
            stamp = stamp - timedelta(seconds=C.STALE_S + 2)
            source = "injected_stale"
        return {"image_id": rec["image_id"], "captured_at": stamp,
                "image_path": rec.get("image_path", ""), "status": "ok",
                "reason_code": None, "source": source}

    def _call_script(self) -> dict:
        cmd = [self.python, str(self.script), "--camera-index", "0"]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=30)
        text = (proc.stdout or "").strip()
        if not text:
            return {"ok": False, "error": "采集脚本无输出：{}".format((proc.stderr or "")[:100])}
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return {"ok": False, "error": "采集输出不是 JSON"}

    @staticmethod
    def _parse(raw: dict, fallback_id: str) -> dict:
        ok = bool(raw.get("ok"))
        captured = raw.get("captured_at")
        stamp = None
        if isinstance(captured, str):
            try:
                stamp = datetime.fromisoformat(captured)
                if stamp.tzinfo is None:
                    stamp = None
            except ValueError:
                stamp = None
        status = "ok" if (ok and stamp and raw.get("image_path")) else "failed"
        return {"image_id": raw.get("image_id") or fallback_id, "captured_at": stamp,
                "image_path": raw.get("image_path") or "", "status": status,
                "reason_code": None if status == "ok" else "capture_failed",
                "source": "camera"}


# ============================================================ ② 模型适配
class ModelSource:
    """马一丁 RunRecord 的适配；replay 模式离线回放，api 模式真调。"""

    def __init__(self, mode: str = "replay", inject: str = ""):
        self.mode = mode
        self.inject = inject

    def infer(self, rec: dict) -> dict:
        if self.inject == "timeout":
            return {"ok": False, "error": C.EX_TIMEOUT}

        if self.mode == "api":
            return self._call_api(rec)

        parsed = dict(rec.get("parsed") or {})
        if self.inject == "invalid_action":
            parsed["action"] = "forward"
        return {"ok": True, "valid": rec.get("valid"),
                "elapsed_ms": int(rec.get("elapsed_ms") or 0), "parsed": parsed}

    @staticmethod
    def _call_api(rec: dict) -> dict:
        """真调马一丁的 vision_action_checker.call_model（需要 VISION_API_KEY）。"""
        try:
            sys.path.insert(0, str(Path(rec.get("_module_dir", "."))))
            import os
            from dataclasses import asdict as _asdict
            import vision_action_checker as v
            out = v.call_model(Path(rec["image_path"]), rec["image_id"], {}, 
                               api_key=os.environ.get("VISION_API_KEY", ""),
                               base_url="https://api.deepseek.com", model="deepseek-flash",
                               timeout=60, retries=1, task="判断可见障碍与左右通路")
            d = _asdict(out)
            return {"ok": True, "valid": d["valid"], "elapsed_ms": d["elapsed_ms"],
                    "parsed": d.get("parsed") or {}}
        except Exception as exc:                       # 任何失败都按“模型不可用”处理
            return {"ok": False, "error": "api_error: {}".format(exc)}


# ============================================================ ③ 控制适配
class Control:
    """谭圣喆 RoverController 的适配：中文动作 → 英文，停止走 stop()。"""

    def __init__(self, mode: str = "sim", code_dir: str = ""):
        self.mode = mode
        self.code_dir = code_dir
        self.controller = None
        if mode == "real":
            self._connect()

    def _connect(self) -> None:
        try:
            if self.code_dir:
                sys.path.insert(0, self.code_dir)
            from wave_rover_control import RoverController
            from wave_rover_client import make_transport
            self.controller = RoverController(make_transport("sim"))
        except Exception as exc:
            print("[控制] 未找到谭圣喆的 .py，退回模拟执行：{}".format(exc))
            self.mode = "sim"

    def act(self, action_cn: str, duration_s: float) -> dict:
        if action_cn == "停止":
            return self.halt("policy")

        cmd = C.TO_CONTROL.get(action_cn)
        if cmd is None:
            return {"status": "blocked", "cmd": "stop", "duration_s": 0.0,
                    "stop_ok": True, "sim": True}

        if self.mode == "real" and self.controller is not None:
            r = self.controller.move(cmd, duration_s)
            return {"status": "done" if r.ok else "blocked", "cmd": cmd,
                    "duration_s": r.executed_s, "stop_ok": r.stop_ok, "sim": r.sim,
                    "clipped": r.clipped}
        return {"status": "simulated_only", "cmd": cmd, "duration_s": duration_s,
                "stop_ok": True, "sim": True}

    def halt(self, reason: str) -> dict:
        if self.mode == "real" and self.controller is not None:
            ok = self.controller.stop(reason=reason)
            return {"status": "blocked", "cmd": "stop", "duration_s": 0.0,
                    "stop_ok": ok, "sim": False}
        return {"status": "blocked", "cmd": "stop", "duration_s": 0.0,
                "stop_ok": True, "sim": True}


# ============================================================ ④ 主程序 + 复核
class Runner:
    """六状态主循环；异常、冲突、停滞三种拦截都在这里。"""

    def __init__(self, records_path: Path, log_path: Path, distances: dict,
                 capture: CaptureSource, model: ModelSource, control: Control,
                 duration: float = 1.0, limit: int = 0, quiet: bool = False):
        self.records_path = records_path
        self.distances = distances
        self.capture = capture
        self.model = model
        self.control = control
        self.duration = duration
        self.limit = limit
        self.quiet = quiet

        # 复核状态（跨轮记忆——只有主程序有）
        self.conflict_count = 0
        self.stop_streak = 0
        self.last_distance: float | None = None
        self.arrived = C.ARRIVED_SIMULATED
        self.cur_source = ""

        log_path = Path(log_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path = log_path
        self._fh = open(log_path, "w", encoding="utf-8")
        self.rows: list[dict] = []

    # ---------- 日志 ----------
    def log(self, st: Step) -> dict:
        if not st.captured_at_source and self.cur_source:
            st.captured_at_source = self.cur_source
        st.at = now().isoformat(timespec="milliseconds")
        row = asdict(st)
        self.rows.append(row)
        self._fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        self._fh.flush()
        if not self.quiet:
            detail = (st.check_result or st.review_reason or "")[:30]
            print("{}| {}| {}| {}| {}| {}".format(
                pad(str(st.round), 3), pad(st.state, 5), pad(st.image_id or "-", 6),
                pad(st.suggested_action or "-", 5), pad(detail, 32),
                st.execution_status or st.exception or ""))
        return row

    def close(self) -> None:
        self._fh.close()

    # ---------- 距离（模拟源，可给同轮两次观察） ----------
    def observe(self, image_id: str) -> float | None:
        queue = self.distances.get(image_id)
        if isinstance(queue, list):
            return queue.pop(0) if queue else None
        return queue if queue is not None else 0.85

    # ---------- 冲突判定 ----------
    @staticmethod
    def conflicts(p: dict, distance_m: float | None) -> tuple[bool, str]:
        if distance_m is None:
            return False, ""
        if p.get("front_obstacle") is False and distance_m < C.DISTANCE_NEAR_M:
            return True, "model_vs_distance"
        return False, ""

    # ---------- 主循环 ----------
    def run(self) -> int:
        data = json.loads(self.records_path.read_text(encoding="utf-8"))
        records = data.get("records") or []
        if self.limit:
            records = records[: self.limit]

        print("综合主流程  采集={} 模型={} 控制={}  到达状态={}".format(
            self.capture.mode, self.model.mode, self.control.mode,
            "模拟:{}".format(self.arrived)))
        print("{}| {}| {}| {}| {}| {}".format(
            pad("轮", 3), pad("状态", 5), pad("图片", 6), pad("动作", 5),
            pad("检查结果 / 复核", 32), "执行 / 异常"))
        print("-" * 100)

        for i, rec in enumerate(records, 1):
            self.round(i, rec)

        self.close()
        moved = sum(1 for r in self.rows if str(r["execution_status"]).startswith("sim"))
        blocked = sum(1 for r in self.rows if r["execution_status"].startswith("blocked（"))
        print("-" * 100)
        print("共 {} 轮：执行 {}，停止 {}；冲突 {} 次；末轮停止连续 {} 轮；日志 {}".format(
            len(records), moved, blocked, self.conflict_count, self.stop_streak,
            self.log_path))
        print("到达状态为模拟值，停滞判定仅演示分支存在，不代表具备到达检测能力。")
        return 0

    def round(self, rnd: int, rec: dict) -> None:
        cap = self.capture.grab(rnd, rec)
        self.cur_source = cap["source"]
        cap_iso = cap["captured_at"].isoformat(timespec="milliseconds") if cap["captured_at"] else ""
        self.log(Step(rnd, "采集", image_id=cap["image_id"], captured_at=cap_iso,
                      captured_at_source=cap["source"],
                      check_result="来源{}".format(cap["source"]),
                      arrival_state="simulated:{}".format(self.arrived)))

        if cap["status"] != "ok":
            self.log(Step(rnd, "检查", image_id=cap["image_id"],
                          check_result="拦截：采集失败",
                          execution_status="blocked", exception="capture_failed"))
            ex = self.control.halt("capture_failed")
            self.log(Step(rnd, "停车", image_id=cap["image_id"],
                          execution_status="stop_ok=%s" % ex["stop_ok"]))
            return

        out = self.judge_with_retry(rnd, rec, cap_iso)
        verdict = self.decide(rnd, cap, cap_iso, out)
        ex = (self.control.act(verdict["action"], verdict["duration"])
              if verdict["allowed"] else self.control.halt(verdict["exception"] or "blocked"))
        self.log(Step(rnd, "执行", image_id=cap["image_id"],
                      suggested_action=verdict["action"],
                      execution_status=("sim: {} {:.1f}s".format(ex["cmd"], ex["duration_s"])
                                        if verdict["allowed"] else "blocked（未下发运动命令）")))
        self.log(Step(rnd, "停车", image_id=cap["image_id"],
                      suggested_action="stop",
                      execution_status="stop_ok=%s" % ex["stop_ok"],
                      stop_streak=self.stop_streak))
        self.check_stagnation(rnd, cap, cap_iso)

    def check_stagnation(self, rnd: int, cap: dict, cap_iso: str) -> None:
        """连续停止达到阈值且未到终点 → 判停滞，转人工，并清零避免每轮重复报。"""
        if self.stop_streak < C.STAGNATION_N or self.arrived:
            return
        self.log(Step(rnd, "复核", image_id=cap["image_id"], captured_at=cap_iso,
                      suggested_action="停止", execution_status="blocked",
                      check_result="停滞：连续 {} 轮停止且未到终点".format(self.stop_streak),
                      exception="stagnation",
                      review_reason="转人工：疑似卡住，不再自动重试",
                      human_handoff=True, stop_streak=self.stop_streak,
                      arrival_state="simulated:{}".format(self.arrived)))
        self.stop_streak = 0

    # ---------- 判断（有限重试） ----------
    def judge_with_retry(self, rnd: int, rec: dict, cap_iso: str) -> dict:
        attempt = 0
        while True:
            attempt += 1
            out = self.model.infer(rec)
            if out["ok"]:
                out["retry_count"] = attempt - 1
                out["human_handoff"] = False
                self.log(Step(rnd, "判断", image_id=rec["image_id"], captured_at=cap_iso,
                              model_ms=out["elapsed_ms"],
                              suggested_action=str(out["parsed"].get("action") or ""),
                              check_result="valid" if out["valid"] else "invalid",
                              retry_count=attempt - 1))
                return out
            self.log(Step(rnd, "判断", image_id=rec["image_id"], captured_at=cap_iso,
                          model_ms=30000, check_result="第{}次调用失败".format(attempt),
                          exception=out.get("error", C.EX_TIMEOUT), retry_count=attempt - 1))
            if attempt - 1 >= C.RETRY_MAX:
                out["retry_count"] = attempt - 1
                out["human_handoff"] = True
                return out

    # ---------- 检查：异常 → 冲突 → 停滞 ----------
    def decide(self, rnd: int, cap: dict, cap_iso: str, out: dict) -> dict:
        image_id = cap["image_id"]

        def block(code: str, why: str, human: bool = False, action: str = "停止") -> dict:
            self.log(Step(rnd, "检查", image_id=image_id, captured_at=cap_iso,
                          suggested_action=action, execution_status="blocked",
                          check_result="拦截：{}".format(why),
                          review_reason="转人工处理" if human else "保持停止，不进入运动执行",
                          exception=code, human_handoff=human,
                          conflict_count=self.conflict_count,
                          stop_streak=self.stop_streak,
                          arrival_state="simulated:{}".format(self.arrived)))
            self.stop_streak = 0 if human else self.stop_streak + 1
            return {"allowed": False, "action": "停止", "exception": code,
                    "duration": 0.0, "human": human}

        # ① 模型侧失败
        if not out.get("ok"):
            return block(out.get("error", C.EX_TIMEOUT),
                         "模型调用失败，重试 {} 次已用尽".format(out.get("retry_count", 0)),
                         human=True)

        p = out["parsed"]
        action = p.get("action")
        age = (now() - cap["captured_at"]).total_seconds() if cap["captured_at"] else 999

        # ② 四类异常
        if out.get("valid") is not True:
            return block(C.EX_UNPARSED, "模型输出未通过校验")
        if action not in C.ACTIONS:
            return block(C.EX_BAD_ACTION, "动作不在四枚举内：{}".format(action))
        if p.get("cannot_judge") is True:
            return block("cannot_judge", "模型无法判断", action=action)
        if not isinstance(p.get("confidence"), (int, float)) or p["confidence"] < C.CONF_MIN:
            return block("low_confidence", "置信度 {} < {}".format(p.get("confidence"), C.CONF_MIN),
                         action=action)
        if age > C.STALE_S:
            return block(C.EX_STALE, "图像过期 {:.1f}s > {:g}s".format(age, C.STALE_S), action=action)

        # ③ 距离 + 冲突复核
        distance = self.observe(image_id)
        if distance is None:
            return block(C.EX_BAD_DISTANCE, "距离无效（null）", action=action)

        is_conflict, ctype = self.conflicts(p, distance)
        if is_conflict:
            self.conflict_count += 1
            self.log(Step(rnd, "检查", image_id=image_id, captured_at=cap_iso,
                          suggested_action=action, execution_status="blocked",
                          check_result="冲突：{}（{:.2f}m 但模型称前方无障碍）".format(ctype, distance),
                          review_reason="首次冲突：拦截并更新观察",
                          conflict_type=ctype, conflict_count=self.conflict_count,
                          stop_streak=self.stop_streak,
                          arrival_state="simulated:{}".format(self.arrived)))

            distance2 = self.observe(image_id)          # ← 更新观察
            still, ctype2 = self.conflicts(p, distance2)
            if still or distance2 is None:
                self.conflict_count += 1
                self.log(Step(rnd, "复核", image_id=image_id, captured_at=cap_iso,
                              suggested_action=action, execution_status="blocked",
                              check_result="复核：冲突仍在（{:.2f}m）".format(
                                  distance2 if distance2 is not None else -1),
                              review_reason="持续冲突：停止自动判断，转人工",
                              conflict_type=ctype2 or ctype,
                              conflict_count=self.conflict_count,
                              human_handoff=True,
                              arrival_state="simulated:{}".format(self.arrived)))
                return block("conflict_unresolved", "持续冲突，转人工", human=True)
            self.log(Step(rnd, "复核", image_id=image_id, captured_at=cap_iso,
                          suggested_action=action,
                          check_result="观察更新后冲突解除（{:.2f}m）".format(distance2),
                          review_reason="复采后一致，继续判断",
                          conflict_type=ctype, conflict_count=self.conflict_count))
            distance = distance2

        # ④ 动作取舍
        final = self.decide_action(p, distance)
        if final == "停止":
            return block("stopped_by_policy", "程序判定停止", action="停止")

        self.stop_streak = 0
        self.log(Step(rnd, "检查", image_id=image_id, captured_at=cap_iso,
                      suggested_action=action, execution_status="allowed",
                      check_result="通过：异常/冲突/停滞三项均通过",
                      review_reason="模型建议[{}] → 程序判定[{}]（距离 {:.2f}m）".format(
                          action, final, distance),
                      conflict_count=self.conflict_count,
                      arrival_state="simulated:{}".format(self.arrived)))
        duration = 0.5 if distance < 1.0 else self.duration
        return {"allowed": True, "action": final, "exception": "",
                "duration": min(duration, C.MAX_DURATION_S), "human": False}

    @staticmethod
    def decide_action(p: dict, distance_m: float) -> str:
        front, left, right = p.get("front_obstacle"), p.get("left_open"), p.get("right_open")
        if front is False:
            return "前进"
        if front is True and left is True and right is not True:
            return "左转"
        if front is True and right is True and left is not True:
            return "右转"
        return "停止"


def parse_distances(text: str) -> dict:
    """'03:0.2|1.5,01:0.6' → {'03': [0.2, 1.5], '01': [0.6]}"""
    out: dict = {}
    for part in filter(None, (text or "").split(",")):
        key, value = part.split(":")
        vals = []
        for v in value.split("|"):
            v = v.strip()
            vals.append(None if v.lower() in {"null", "none", "无"} else float(v))
        out[key.strip()] = vals
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="综合主程序（三家接入 + 复核分支）")
    ap.add_argument("--records", type=Path, default=Path("records/latest.json"))
    ap.add_argument("--log-dir", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--capture", default="replay", choices=["replay", "script"])
    ap.add_argument("--capture-script", default="")
    ap.add_argument("--model", default="replay", choices=["replay", "api"])
    ap.add_argument("--control", default="sim", choices=["sim", "real"])
    ap.add_argument("--control-dir", default="", help="谭圣喆 .py 所在目录")
    ap.add_argument("--inject", default="", choices=["", "timeout", "invalid_action"])
    ap.add_argument("--stale-round", type=int, default=0)
    ap.add_argument("--distances", default="03:1.5")
    ap.add_argument("--duration", type=float, default=1.0)
    args = ap.parse_args()

    if not args.records.exists():
        print("找不到记录文件：{}".format(args.records))
        return 2

    log_dir = Path(args.log_dir) if args.log_dir else Path(__file__).resolve().parent / "logs"
    runner = Runner(
        args.records,
        log_dir / "pipeline_{}.jsonl".format(now().strftime("%Y%m%d_%H%M%S_%f")[:-3]),
        distances=parse_distances(args.distances),
        capture=CaptureSource(args.capture,
                              Path(args.capture_script) if args.capture_script else None,
                              stale_round=args.stale_round),
        model=ModelSource(args.model, inject=args.inject),
        control=Control(args.control, args.control_dir),
        duration=args.duration, limit=args.limit,
    )
    return runner.run()


if __name__ == "__main__":
    raise SystemExit(main())




