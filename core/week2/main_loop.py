# -*- coding: utf-8 -*-
"""主程序框架（F3 + F5–F8）—— 模拟数据跑通采集→判断→检查→执行→停车→重采

只读本地 JSON，不联网、不调模型、不连小车。
四类异常共用 check() 一个出口，execute() 只有一个入口。

用法：
    python main_loop.py --records records/latest.json
    python main_loop.py --records records/latest.json --inject timeout
    python main_loop.py --records records/latest.json --inject stale --limit 2
    python main_loop.py --records records/latest.json --inject invalid_action
    python main_loop.py --records records/latest.json --inject invalid_distance
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path

import config as C

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

INJECTIONS = ("", "timeout", "stale", "invalid_action", "invalid_distance")


def now() -> datetime:
    return datetime.now().astimezone()


def pad(text: str, width: int) -> str:
    used = sum(2 if ord(ch) > 127 else 1 for ch in text)
    return text + " " * max(0, width - used)


@dataclass
class Step:
    """一行状态日志：九项 + 重试信息 + 模拟标记。"""
    round: int
    state: str
    image_id: str = ""
    captured_at: str = ""
    model_ms: int = 0
    suggested_action: str = ""
    check_result: str = ""
    review_reason: str = ""
    execution_status: str = ""
    exception: str = ""
    retry_count: int = 0
    human_handoff: bool = False
    simulated: bool = True
    at: str = ""


class MainLoop:
    def __init__(self, records_path, log_path, distances=None, duration: float = 1.0,
                 inject: str = "", limit: int = 0, quiet: bool = False):
        self.records_path = Path(records_path) if records_path else None
        self.distances = distances or {}
        self.duration = duration
        self.inject = inject
        self.limit = limit
        self.quiet = quiet
        log_path = Path(log_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path = log_path
        self._fh = open(log_path, "w", encoding="utf-8")
        self.rows = []

    # ---------------- 日志 ----------------
    def log(self, st: Step) -> None:
        st.at = now().isoformat(timespec="milliseconds")
        row = asdict(st)
        self.rows.append(row)
        self._fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        self._fh.flush()
        if not self.quiet:
            detail = (st.check_result or st.review_reason or "")[:34]
            print("{}| {}| {}| {}| {}| {}".format(
                pad(str(st.round), 3), pad(st.state, 5), pad(st.image_id or "-", 6),
                pad(st.suggested_action or "-", 5), pad(detail, 36),
                st.execution_status or st.exception or ""))

    def last(self) -> dict:
        return self.rows[-1]

    def close(self) -> None:
        self._fh.close()

    # ---------------- 1 采集 ----------------
    def acquire(self, rnd: int, rec: dict) -> dict:
        captured = now()
        source = "loop_clock"
        if self.inject == "stale":
            captured = captured - timedelta(seconds=C.STALE_S + 2)
            source = "injected_stale"
        cap = {"image_id": rec["image_id"], "image_path": rec.get("image_path", ""),
               "captured_at": captured, "source": source}
        self.log(Step(rnd, "采集", image_id=cap["image_id"],
                      captured_at=captured.isoformat(timespec="milliseconds"),
                      check_result="来源{}".format(source)))
        return cap

    # ---------------- 2 判断（含有限重试） ----------------
    def judge_once(self, rnd: int, rec: dict, attempt: int, force_timeout: bool) -> dict:
        if force_timeout:
            self.log(Step(rnd, "判断", image_id=rec["image_id"], model_ms=30000,
                          check_result="第{}次调用失败".format(attempt),
                          exception=C.EX_TIMEOUT, retry_count=attempt - 1))
            return {"ok": False, "error": C.EX_TIMEOUT}

        parsed = dict(rec.get("parsed") or {})
        if self.inject == "invalid_action":
            parsed["action"] = "forward"          # 模型返回了英文动作
        out = {"ok": True, "valid": rec.get("valid"),
               "elapsed_ms": int(rec.get("elapsed_ms") or 0), "parsed": parsed}
        self.log(Step(rnd, "判断", image_id=rec["image_id"], model_ms=out["elapsed_ms"],
                      suggested_action=str(parsed.get("action") or ""),
                      check_result="valid" if out["valid"] else "invalid",
                      retry_count=attempt - 1))
        return out

    def judge(self, rnd: int, rec: dict, force_timeout: bool = False) -> dict:
        """有限重试：首次 + RETRY_MAX 次重试；用完转人工，不无限试。"""
        attempt = 0
        while True:
            attempt += 1
            out = self.judge_once(rnd, rec, attempt, force_timeout or self.inject == "timeout")
            if out["ok"]:
                out["retry_count"] = attempt - 1
                out["human_handoff"] = False
                return out
            if attempt - 1 >= C.RETRY_MAX:
                out["retry_count"] = attempt - 1
                out["human_handoff"] = True
                return out

    # ---------------- 3 检查（唯一出口） ----------------
    def _block(self, rnd: int, image_id: str, code: str, why: str,
               suggested: str = "停止", retries: int = 0, human: bool = False,
               captured_at: str = "") -> dict:
        self.log(Step(rnd, "检查", image_id=image_id, captured_at=captured_at,
                      suggested_action=suggested, execution_status="blocked",
                      check_result="拦截：{}".format(why),
                      review_reason="转人工处理" if human else "保持停止，不进入运动执行",
                      exception=code, retry_count=retries, human_handoff=human))
        return {"allowed": False, "action": "停止", "exception": code,
                "human": human, "image_id": image_id}

    def check(self, rnd: int, cap: dict, out: dict, distance_m) -> dict:
        image_id = cap["image_id"]
        cap_iso = cap["captured_at"].isoformat(timespec="milliseconds")

        if not out.get("ok"):
            return self._block(rnd, image_id, out.get("error", C.EX_TIMEOUT),
                               "模型调用失败，重试 {} 次已用尽".format(out.get("retry_count", 0)),
                               retries=out.get("retry_count", 0),
                               human=bool(out.get("human_handoff")), captured_at=cap_iso)

        p = out["parsed"]
        action = p.get("action")
        age = (now() - cap["captured_at"]).total_seconds()

        if out.get("valid") is not True:
            return self._block(rnd, image_id, C.EX_UNPARSED, "模型输出未通过校验",
                               captured_at=cap_iso)
        if action not in C.ACTIONS:
            return self._block(rnd, image_id, C.EX_BAD_ACTION,
                               "动作不在四枚举内：{}".format(action), captured_at=cap_iso)
        if p.get("cannot_judge") is True:
            return self._block(rnd, image_id, "cannot_judge", "模型无法判断", action,
                               captured_at=cap_iso)
        if not isinstance(p.get("confidence"), (int, float)) or p["confidence"] < C.CONF_MIN:
            return self._block(rnd, image_id, "low_confidence",
                               "置信度 {} < {}".format(p.get("confidence"), C.CONF_MIN),
                               action, captured_at=cap_iso)
        if age > C.STALE_S:
            return self._block(rnd, image_id, C.EX_STALE,
                               "图像过期 {:.1f}s > {:g}s".format(age, C.STALE_S),
                               action, captured_at=cap_iso)
        if distance_m is None:
            return self._block(rnd, image_id, C.EX_BAD_DISTANCE, "距离无效（null）",
                               action, captured_at=cap_iso)

        final = self.decide(p, distance_m)
        self.log(Step(rnd, "检查", image_id=image_id, captured_at=cap_iso,
                      suggested_action=action, execution_status="allowed",
                      check_result="通过：五项检查均通过",
                      review_reason="模型建议[{}] → 程序判定[{}]".format(action, final)))
        return {"allowed": True, "action": final, "exception": "", "human": False,
                "image_id": image_id}

    @staticmethod
    def decide(p: dict, distance_m) -> str:
        front, left, right = p.get("front_obstacle"), p.get("left_open"), p.get("right_open")
        if front is False:
            return "前进"
        if front is True and left is True and right is not True:
            return "左转"
        if front is True and right is True and left is not True:
            return "右转"
        return "停止"

    # ---------------- 4 执行（唯一入口） ----------------
    def execute(self, rnd: int, verdict: dict, distance_m) -> dict:
        image_id = verdict.get("image_id", "")
        if not verdict["allowed"] or verdict["action"] == "停止":
            self.log(Step(rnd, "执行", image_id=image_id, suggested_action="停止",
                          execution_status="blocked（未下发运动命令）"))
            return {"status": "blocked", "cmd": "stop", "duration_s": 0.0,
                    "image_id": image_id}

        action = verdict["action"]
        duration = 0.5 if (distance_m is not None and distance_m < 1.0) else self.duration
        duration = min(duration, C.MAX_DURATION_S)
        cmd = C.TO_CONTROL.get(action, "stop")
        self.log(Step(rnd, "执行", image_id=image_id, suggested_action=action,
                      execution_status="sim: {} {:.1f}s".format(cmd, duration)))
        return {"status": "simulated_only", "cmd": cmd, "duration_s": duration,
                "image_id": image_id}

    # ---------------- 5 停车 ----------------
    def stop(self, rnd: int, ex: dict) -> None:
        self.log(Step(rnd, "停车", image_id=ex.get("image_id", ""),
                      suggested_action=ex.get("cmd", "stop"),
                      execution_status="stop_ok=True"))

    # ---------------- 主循环 ----------------
    def run(self) -> int:
        data = json.loads(self.records_path.read_text(encoding="utf-8"))
        records = data.get("records") or []
        if self.limit:
            records = records[: self.limit]
        if not records:
            print("records 为空")
            return 1

        print("主程序框架（模拟）  记录 {}  注入 {}".format(
            self.records_path.name, self.inject or "无"))
        print("{}| {}| {}| {}| {}| {}".format(
            pad("轮", 3), pad("状态", 5), pad("图片", 6), pad("动作", 5),
            pad("检查结果 / 复核", 36), "执行 / 异常"))
        print("-" * 104)

        moved = blocked = 0
        for i, rec in enumerate(records, 1):
            distance = None if self.inject == "invalid_distance" \
                else self.distances.get(rec["image_id"], 0.85)
            cap = self.acquire(i, rec)
            out = self.judge(i, rec)
            verdict = self.check(i, cap, out, distance)
            ex = self.execute(i, verdict, distance)
            self.stop(i, ex)
            if ex["status"] == "blocked":
                blocked += 1
            else:
                moved += 1

        self.close()
        print("-" * 104)
        print("共 {} 轮：执行 {} 轮，停止 {} 轮；日志 {}".format(
            len(records), moved, blocked, self.log_path))
        print("全部为模拟结果（simulated=true），不能当作实车证据。")
        return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="主程序框架（模拟，不连小车）")
    ap.add_argument("--records", type=Path, default=Path("records/latest.json"))
    ap.add_argument("--log-dir", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--inject", default="", choices=INJECTIONS)
    ap.add_argument("--duration", type=float, default=1.0)
    ap.add_argument("--distances", default="", help="形如 01:0.6,02:null")
    args = ap.parse_args()

    if not args.records.exists():
        print("找不到记录文件：{}".format(args.records))
        return 2

    distances = {}
    for part in filter(None, args.distances.split(",")):
        k, v = part.split(":")
        distances[k.strip()] = None if v.strip().lower() in {"null", "none", "无"} else float(v)

    log_dir = Path(args.log_dir) if args.log_dir else Path(__file__).resolve().parent / "logs"
    loop = MainLoop(args.records, log_dir / "main_loop_{}.jsonl".format(
        now().strftime("%Y%m%d_%H%M%S_%f")[:-3]),
        distances=distances, duration=args.duration, inject=args.inject, limit=args.limit)
    return loop.run()


if __name__ == "__main__":
    raise SystemExit(main())
