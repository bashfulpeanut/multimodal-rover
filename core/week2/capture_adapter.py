# -*- coding: utf-8 -*-
r"""采集适配层：把章佳卿 capture.py 的输出，转成主程序能用的采集结果。

他的输出（真实字段）：
    {"ok": true, "image_id": "CAM_20261126_212501_123456",
     "captured_at": "2026-11-26T21:25:01.123456+08:00",
     "image_path": "D:\\rover_project\\camera_test\\....jpg", "error": null}

接口 v1 要的：
    {"image_id", "captured_at", "image_path", "status": "ok"/"failed", "reason_code"}

用法：
    python capture_adapter.py --demo          # 用假数据验证映射（不需要摄像头）
    python capture_adapter.py                 # 真调 capture.py 拍一张
    python capture_adapter.py --py python --script ..\capture.py
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# 他的 error 是自由文本，只能粗分类；细分留给以后加 reason_code
REASON_RULES = (
    ("无法导入", "dependency_missing"),
    ("打不开", "camera_open_failed"),
    ("没有读到画面", "empty_frame"),
    ("编码失败", "encode_failed"),
    ("保存失败", "save_failed"),
)


def classify(error: str | None) -> str:
    if not error:
        return "unknown"
    for keyword, code in REASON_RULES:
        if keyword in error:
            return code
    return "unknown"


def parse_capture(raw: dict) -> dict:
    """把 capture.py 的一条输出转成接口 v1 的采集结果。"""
    ok = bool(raw.get("ok"))
    captured = raw.get("captured_at")
    # 校验时间必须是带时区的 ISO 8601，否则当作没拿到
    valid_time = False
    if isinstance(captured, str) and captured:
        try:
            valid_time = datetime.fromisoformat(captured).tzinfo is not None
        except ValueError:
            valid_time = False

    status = "ok" if (ok and valid_time and raw.get("image_path")) else "failed"
    return {
        "image_id": raw.get("image_id") or "",
        "captured_at": captured if valid_time else None,
        "image_path": raw.get("image_path") or "",
        "status": status,
        "reason_code": None if status == "ok" else classify(raw.get("error")),
        "raw_error": raw.get("error"),
        "captured_at_source": "camera",
        "simulated": False,
    }


def capture_via_script(python: str, script: Path, camera_index: int = 0,
                       timeout: int = 30) -> dict:
    """调他的脚本拍一张。注意：他会先倒计时 3 秒，所以 timeout 别设太小。"""
    cmd = [python, str(script), "--camera-index", str(camera_index)]
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)
    text = (proc.stdout or "").strip()
    if not text:
        return {"ok": False, "error": "采集脚本没有输出 JSON（stderr：{}）".format(
            (proc.stderr or "").strip()[:120])}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"ok": False, "error": "采集脚本输出不是 JSON：{}".format(text[:120])}


FAKE_CASES = {
    "正常": {"ok": True, "image_id": "CAM_20261126_212501_123456",
             "captured_at": "2026-11-26T21:25:01.123456+08:00",
             "image_path": "D:\\rover_project\\camera_test\\a.jpg", "error": None},
    "摄像头打不开": {"ok": False, "image_id": None, "captured_at": None,
                    "image_path": None, "error": "摄像头 0 打不开。"},
    "没装 opencv": {"ok": False, "image_id": None, "captured_at": None,
                    "image_path": None,
                    "error": "OpenCV 无法导入，请检查 opencv-python 安装。"},
    "时间缺时区（应判失败）": {"ok": True, "image_id": "CAM_X",
                             "captured_at": "2026-11-26T21:25:01",
                             "image_path": "a.jpg", "error": None},
}


def pad(text: str, width: int) -> str:
    used = sum(2 if ord(ch) > 127 else 1 for ch in text)
    return text + " " * max(0, width - used)


def demo() -> int:
    print("{}{}{}{}{}".format(pad("场景", 26), pad("status", 10),
                              pad("reason_code", 18), pad("时间保留", 10), "说明"))
    print("-" * 92)
    bad = 0
    for name, raw in FAKE_CASES.items():
        out = parse_capture(raw)
        keep = "是" if out["captured_at"] else "否"
        note = ""
        if name == "正常" and out["status"] != "ok":
            note = "应通过却失败"
        if name.startswith("时间缺") and out["status"] != "failed":
            note = "无时区时间被当成有效了"
        if name != "正常" and not name.startswith("时间缺") and out["status"] != "failed":
            note = "应失败却通过"
        if note:
            bad += 1
        print("{}{}{}{}{}".format(
            pad(name, 26), pad(out["status"], 10), pad(out["reason_code"] or "—", 18),
            pad(keep, 10), note or "符合预期"))
    print("-" * 92)
    print("映射检查：{}".format("全部符合预期" if bad == 0 else f"{bad} 处不符合"))
    return 0 if bad == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="采集适配层")
    ap.add_argument("--demo", action="store_true", help="用假数据验证映射")
    ap.add_argument("--py", default=sys.executable)
    ap.add_argument("--script",
                    default=str(Path(__file__).resolve().parent.parent
                                / "capture.py"))
    ap.add_argument("--camera-index", type=int, default=0)
    args = ap.parse_args()

    if args.demo:
        return demo()

    script = Path(args.script)
    if not script.exists():
        print("找不到采集脚本：{}".format(script))
        return 2
    raw = capture_via_script(args.py, script, args.camera_index)
    out = parse_capture(raw)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())

