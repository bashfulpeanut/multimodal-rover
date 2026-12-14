# -*- coding: utf-8 -*-
"""把模型结果交给主程序的模拟执行门，绝不连接真实小车。"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path


def gate(record: dict, threshold: float = 0.60) -> dict:
    if __package__:
        from .vision_action_checker import derive_program_action, validate_result
    else:
        from vision_action_checker import derive_program_action, validate_result
    parsed = record.get("parsed")
    if record.get("valid") is not True or not isinstance(parsed, dict):
        return {"execution_status": "blocked", "action": "停止", "reason": "; ".join(record.get("validation_errors") or ["模型输出未通过校验"]), "model_action": parsed.get("action") if isinstance(parsed, dict) else None, "conflict_reason": "输出未通过校验，程序停止", "source_image_id": record.get("image_id")}
    errors = validate_result(parsed, record.get("image_id"))
    policy = derive_program_action(parsed, threshold)
    veto = (record.get("execution_allowed", True) is not True or
            record.get("program_action", policy["program_action"]) != policy["program_action"])
    if veto:
        errors.append("外层禁止执行或动作不一致")
    allowed = not errors and policy["execution_allowed"]
    return {"execution_status": "simulated_only" if allowed else "blocked",
            "action": policy["program_action"] if allowed else "停止",
            "model_action": parsed.get("action"),
            "reason": "; ".join(errors) if errors else policy["policy_reason"],
            "conflict_reason": policy["conflict_reason"],
            "source_image_id": record.get("image_id")}


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--input", type=Path, default=Path("vision_run/latest.json"))
    p.add_argument("--output", type=Path, default=Path("vision_run/main_program_link_log.json"))
    args = p.parse_args()
    data = json.loads(args.input.read_text(encoding="utf-8"))
    results = [gate(r, data.get("confidence_threshold", 0.60)) for r in data.get("records", [])]
    output = {"run_at_utc": datetime.now(timezone.utc).isoformat(), "mode": "simulation", "results": results}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
