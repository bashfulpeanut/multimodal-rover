"""第三周桌面联调入口。默认只回放；显式 --camera 才取图并在线调用。"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from camera.capture import capture_image
from model.vision_action_checker import call_model, json_object_from_text, derive_program_action, validate_result
from model.simulate_pipeline import gate

ROOT = Path(__file__).resolve().parent
# 第二周控制模块使用同目录绝对导入。只加载模拟传输。
sys.path.insert(0, str(ROOT / "control"))
from wave_rover_client import SimTransport
from wave_rover_control import RoverController

CONFIG = ROOT / "model/week3.example.json"
HISTORY = ROOT / "model/records/20261122/latest.json"
MOTION = {"前进": "forward", "左转": "left", "右转": "right"}


def settings(path=CONFIG):
    cfg = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if cfg["backend"] != "sim":
        raise ValueError("仅允许 sim")
    for field in ("timeout_s", "max_age_s", "duration_s", "confidence_threshold"):
        v = cfg[field]
        if type(v) not in (int, float) or not math.isfinite(v):
            raise ValueError(field)
        if not (0 <= v <= 1 if field == "confidence_threshold" else v > 0):
            raise ValueError(field)
    if type(cfg["max_attempts"]) is not int or not 1 <= cfg["max_attempts"] <= 2:
        raise ValueError("max_attempts 只能为 1 或 2")
    if not isinstance(cfg["model"], str) or not cfg["model"].strip():
        raise ValueError("缺少模型名称")
    if type(cfg["camera_index"]) is not int or cfg["camera_index"] < 0:
        raise ValueError("camera_index")
    return cfg


def age(capture, cfg):
    timestamp = datetime.fromisoformat(capture["captured_at"])
    if timestamp.utcoffset() is None:
        raise ValueError("采集时间缺少时区")
    seconds = (datetime.now(timezone.utc) - timestamp).total_seconds()
    if not 0 <= seconds <= cfg["max_age_s"]:
        raise ValueError("采集时间在未来或结果已过期")
    return round(seconds, 4)


def historical(record, threshold):
    """只回放历史原文，旧版动作仅供比较，显式禁止执行仍然有效。"""
    p = json_object_from_text(record["content"])
    errors = validate_result(p, record["image_id"])
    old = record.get("parsed") or {}
    if old.get("execution_allowed", True) is not True or old.get("program_action") == "停止":
        p["execution_allowed"] = False
    p.update(derive_program_action(p, threshold))
    return dict(image_id=record["image_id"], image_path=record["image_path"],
                valid=not errors and record["valid"] is True, parsed=p,
                validation_errors=errors, historical_program_action=old.get("program_action"),
                raw_content=record["content"], model=record["model"],
                historical_elapsed_ms=record["elapsed_ms"])


class Desktop:
    def __init__(self, cfg):
        self.cfg = cfg
        self.controller = RoverController(SimTransport())
        self.paused = False
        self.ids = set()

    def online(self, cap, log, *, sample=False):
        cfg = self.cfg
        key = os.getenv(cfg["api_key_env"])
        if not key:
            raise ValueError("缺少模型密钥环境变量")
        path = Path(cap["image_path"])
        if sample and not path.is_absolute():
            path = ROOT / path
        if path.stem != cap["image_id"]:
            raise ValueError("采集编号与路径不匹配")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        log["input_sha256"] = digest
        for _ in range(cfg["max_attempts"]):
            if not sample:
                age(cap, cfg)
            r = call_model(path, cap["image_id"], {}, api_key=key,
                           base_url="https://api.deepseek.com", model=cfg["model"],
                           timeout=cfg["timeout_s"], retries=1,
                           confidence_threshold=cfg["confidence_threshold"])
            record = asdict(r)
            log["attempts"].append(record)
            log["model_action"] = (r.parsed or {}).get("action")
            if r.image_id != cap["image_id"] or Path(r.image_path) != path:
                raise ValueError("模型记录与本轮图片不匹配")
            if r.image_sha256 != digest or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise ValueError(r.error or "图片内容发生变化")
            if not sample:
                log["response_age_s"] = age(cap, cfg)
            if r.valid or not r.retryable:
                break
        return record

    def run_round(self, number, folder, *, replay=None, sample=False):
        cfg = self.cfg
        live = replay is None and not sample
        log = dict(round=number, capture_source="computer_camera" if live else "history",
                   model_source="online" if live else "history", backend="sim",
                   started_at=datetime.now(timezone.utc).isoformat(), attempts=[],
                   max_age_s=cfg["max_age_s"] if live else None, model_action=None,
                   final_action="停止", motion_calls=0, physical_stop_verified=None,
                   stop_ok=None, paused=self.paused, error=None)
        if sample:
            log.update(capture_source="repository_sample", model_source="online")
        if self.paused:
            log["error"] = "已暂停，需显式重启后重新采集"
            return log
        start = time.monotonic()
        try:
            if not self.controller.is_sim or cfg["backend"] != "sim":
                raise ValueError("拒绝非模拟控制")
            log["waiting_stop_ok"] = self.controller.stop() is True
            if not log["waiting_stop_ok"]:
                raise RuntimeError("等待前模拟停车失败")
            if sample:
                cap = dict(ok=True, image_id="sample_capture", image_path="camera/sample_capture.jpg",
                           captured_at=None)
            elif live:
                cap = capture_image(cfg["camera_index"], output_dir=folder)
            else:
                cap = dict(ok=True, image_id=replay["image_id"], image_path=replay["image_path"],
                           captured_at=replay.get("captured_at"))
            log["capture"] = cap
            if cap.get("ok") is not True:
                raise ValueError(cap.get("error") or "采集失败")
            image_id = cap["image_id"]
            if not isinstance(image_id, str) or not image_id.strip() or image_id in self.ids or image_id == "06":
                raise ValueError("编号无效、重复或为全景")
            self.ids.add(image_id)
            if live or sample:
                record = self.online(cap, log, sample=sample)
            else:
                record = historical(replay, cfg["confidence_threshold"])
                log["history"] = record
            parsed = record.get("parsed") or {}
            log["model_action"] = parsed.get("action")
            decision = gate(record, cfg["confidence_threshold"])
            log["decision"] = decision
            log["valid"] = record["valid"]
            log["program_action"] = parsed.get("program_action", "停止")
            log["execution_allowed"] = decision["execution_status"] == "simulated_only"
            if not record["valid"] or parsed.get("image_id") != image_id:
                raise ValueError(record.get("error") or decision["reason"])
            if live:
                log["execution_age_s"] = age(cap, cfg)
            if decision["action"] != "停止":
                if (decision["execution_status"] != "simulated_only" or
                        parsed.get("execution_allowed") is not True or
                        parsed.get("program_action") != decision["action"]):
                    raise ValueError("未获一致放行")
                motion = MOTION[decision["action"]]
                log["motion_calls"] += 1
                result = self.controller.move(motion, cfg["duration_s"])
                log["control"] = result.to_dict()
                if result.ok is not True or result.stop_ok is not True or result.sim is not True:
                    raise RuntimeError("模拟运动或停车失败")
                log["final_action"] = decision["action"]
        except (Exception, KeyboardInterrupt) as exc:
            self.paused = True
            log["execution_allowed"] = False
            log["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            try:
                log["stop_ok"] = self.controller.stop() is True
            except (Exception, KeyboardInterrupt) as exc:
                log["stop_ok"] = False
                log["stop_error"] = type(exc).__name__
            if not log["stop_ok"]:
                self.paused = True
                log["error"] = log["error"] or "轮末模拟停车失败"
            log["paused"] = self.paused
            log["attempt_count"] = len(log["attempts"])
            log["elapsed_ms"] = round((time.monotonic() - start) * 1000)
        return log

    def close(self):
        try:
            self.controller.close()
        finally:
            self.controller.transport.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--sample-online", action="store_true", help="只发送仓库样图，单轮模拟")
    inputs.add_argument("--camera", action="store_true", help="启用电脑摄像头并向 DeepSeek 发送新图")
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--output", type=Path, default=ROOT / "local_runs")
    parser.add_argument("--backend", choices=["sim"], default="sim")
    args = parser.parse_args()
    cfg = settings(args.config)
    if (args.camera or args.sample_online) and not os.getenv(cfg["api_key_env"]):
        parser.error("缺少模型密钥，未启动采集")
    history = [] if args.camera or args.sample_online else json.loads(HISTORY.read_text(encoding="utf-8"))["records"][:3]
    folder = args.output / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    folder.mkdir(parents=True)
    print(folder)
    app = Desktop(cfg)
    try:
        with (folder / "rounds.jsonl").open("x", encoding="utf-8") as stream:
            for i in range(1 if args.sample_online else 3):
                row = app.run_round(i + 1, folder, replay=history[i] if history else None,
                                    sample=args.sample_online)
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
                stream.flush()
                print(i+1, row.get("capture", {}).get("image_id"), row["final_action"], row["error"])
                if app.paused:
                    return 1
    finally:
        app.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
