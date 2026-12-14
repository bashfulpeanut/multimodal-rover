"""第三周桌面联调入口。默认只回放；显式 --camera 才取图并在线调用。"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import subprocess
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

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
    cfg.setdefault("capture_timeout_s", 15)
    for field in ("capture_timeout_s", "timeout_s", "max_age_s", "duration_s", "confidence_threshold"):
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


def capture_for_round(camera_index, output_dir, timeout_seconds=15):
    """每轮只启动一次采集，stdout 为单个 JSON，stderr 为倒计时或诊断。"""
    folder = Path(output_dir).resolve()
    command = [sys.executable, "-X", "utf8", str(ROOT / "camera/capture.py"),
               "--camera-index", str(camera_index), "--output-dir", str(folder)]
    try:
        result = subprocess.run(command, cwd=ROOT, capture_output=True, encoding="utf-8",
                                timeout=timeout_seconds)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"采集超时（{timeout_seconds} 秒）") from exc
    except (OSError, UnicodeError) as exc:
        raise RuntimeError(f"采集脚本调用失败（{type(exc).__name__}）") from exc
    try:
        cap = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"采集脚本未返回有效 JSON（退出码 {result.returncode}）"
                           f" {result.stderr.strip()[-300:]}") from exc
    if not isinstance(cap, dict):
        raise RuntimeError("采集结果应为 JSON 对象")
    if result.returncode != 0 or cap.get("ok") is not True or cap.get("error"):
        raise RuntimeError(cap.get("error") or f"采集失败（退出码 {result.returncode}）")
    for key in ("image_id", "image_path", "captured_at"):
        if not isinstance(cap.get(key), str) or not cap[key].strip():
            raise RuntimeError(f"采集结果缺少有效的 {key}")
    path = (ROOT / cap["image_path"]).resolve()
    if path.parent != folder or path.suffix.lower() != ".jpg" or path.stem != cap["image_id"]:
        raise RuntimeError("图片不属于本批次或编号与 JPG 文件名不符")
    if not path.is_file():
        raise RuntimeError("采集结果对应的 JPG 文件不存在")
    cap["image_path"] = str(path)
    return cap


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
            record["captured_at"] = cap["captured_at"]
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
                   stop_ok=None, paused=self.paused, error=None, attempt_count=0,
                   capture=None, execution_allowed=False)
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
                log["camera_index"] = cfg["camera_index"]
                log["capture_timeout_s"] = cfg["capture_timeout_s"]
                capture_start = time.monotonic()
                try:
                    cap = capture_for_round(cfg["camera_index"], folder, cfg["capture_timeout_s"])
                except RuntimeError as exc:
                    log["capture"] = dict(ok=False, image_id=None, image_path=None,
                                          captured_at=None, error=str(exc))
                    raise
                finally:
                    log["capture_elapsed_ms"] = round((time.monotonic() - capture_start) * 1000)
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


def code_version():
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT,
                                       stderr=subprocess.DEVNULL, text=True, timeout=3).strip()
    except (OSError, subprocess.SubprocessError):
        return "未知"


def append_index(folder, row):
    """逐轮生成与小组记录同列的本机索引。失败行也保留，回放和样图不填入。"""
    if row["capture_source"] != "computer_camera" or row["model_source"] != "online":
        return
    cap = row["capture"] or {}
    attempts = row["attempts"]
    def location(record):
        return " / ".join(str(record.get(k) or "未记录") for k in ("image_id", "image_path"))

    inputs = "；".join(location(r) for r in attempts) or "未调用"
    result = row["error"] or row["decision"]["reason"]
    values = [row["round"], cap.get("image_id"), cap.get("captured_at"), cap.get("image_path"),
              inputs, f'{row["model_action"] or "未返回"} / {row["final_action"]}',
              f'{row["motion_calls"]} / {row["stop_ok"]}',
              f'[第 {row["round"]} 行](rounds.jsonl) {result}']
    with (folder / "新图索引.md").open("a", encoding="utf-8") as f:
        if f.tell() == 0:
            f.write(f"# 电脑摄像头联调记录\n\n代码提交 {row.get('code_version', '未知')}。模拟控制。停车结果仅表示软件返回，实车停轮未验证。\n\n"
                    "| 轮次 | 图片编号 | 原始采集时间（含时区） | 照片路径 | 模型记录编号及输入路径 | 原始建议／最终动作 | 模拟运动次数／停车结果 | 日志路径与结论 |\n"
                    "|---|---|---|---|---|---|---|---|\n")
        cells = [str(v if v is not None else "未记录").replace("|", r"\|").replace("\n", " ").replace("\r", " ")
                 for v in values]
        f.write("| " + " | ".join(cells) + " |\n")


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
    folder = args.output.resolve() / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    folder.mkdir(parents=True)
    print(folder, flush=True)
    version = code_version()
    app = Desktop(cfg)
    try:
        with (folder / "rounds.jsonl").open("x", encoding="utf-8") as stream:
            for i in range(1 if args.sample_online else 3):
                row = app.run_round(i + 1, folder, replay=history[i] if history else None,
                                    sample=args.sample_online)
                row["code_version"] = version
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
                stream.flush()
                if args.camera:
                    append_index(folder, row)
                print(i+1, (row.get("capture") or {}).get("image_id"), row["final_action"],
                      row["error"], flush=True)
                if app.paused:
                    return 1
    finally:
        app.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
