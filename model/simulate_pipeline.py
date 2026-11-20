# -*- coding: utf-8 -*-
"""把模型结果交给主程序的模拟执行门，绝不连接真实小车。"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path


def gate(record: dict) -> dict:
    if record.get("valid") is not True:
        return {"execution_status": "blocked", "action": "停止", "reason": "模型输出未通过校验", "source_image_id": record.get("image_id")}
    parsed = record.get("parsed") or {}
    if parsed.get("execution_allowed") is not True:
        return {"execution_status": "blocked", "action": "停止", "reason": parsed.get("policy_reason", "程序策略禁止执行"), "source_image_id": record.get("image_id")}
    return {"execution_status": "simulated_only", "action": parsed.get("program_action", "停止"), "reason": parsed.get("policy_reason", "校验通过；本次仅模拟执行"), "source_image_id": record.get("image_id")}


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--input", type=Path, default=Path("vision_run/latest.json"))
    p.add_argument("--output", type=Path, default=Path("vision_run/main_program_link_log.json"))
    args = p.parse_args()
    data = json.loads(args.input.read_text(encoding="utf-8"))
    results = [gate(r) for r in data.get("records", [])]
    output = {"run_at_utc": datetime.now(timezone.utc).isoformat(), "mode": "simulation", "results": results}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
