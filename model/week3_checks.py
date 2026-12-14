"""离线触发 main.Desktop.run_round。拦截摄像头和网络，保留真实解析与模拟控制。"""
import argparse
import base64
import hashlib
import io
import json
import subprocess
import tempfile
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from main import Desktop, ROOT, settings
from model.vision_action_checker import call_model

BASE = dict(image_id="CAM_TEST_A", action="前进", cannot_judge=False,
            confidence=0.90, front_obstacle=False, left_open=None,
            right_open=None, reason="前方没有障碍物")
RIGHT = dict(BASE, front_obstacle=True, left_open=False, right_open=True,
             action="右转", reason="前方受阻，仅右侧开阔")


def check(folder):
    results = []
    version = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    sample = (ROOT / "camera/sample_capture.jpg").read_bytes()
    path = folder / "CAM_TEST_A.jpg"
    path.write_bytes(sample)

    def run(name, data, expected="停止", *, fault="", calls=1, paused=False,
            follow=False, stop_error=False):
        app = Desktop(settings())
        cfg = app.cfg
        timestamp = datetime.now(timezone.utc)
        if fault in ("expired", "future"):
            timestamp += timedelta(seconds=-60 if fault == "expired" else 60)
        cap = dict(ok=True, captured_at=timestamp.isoformat(), image_id=path.stem,
                   image_path=str(path), error=None)
        if fault == "missing_image":
            cap["image_path"] = str(folder / "absent" / path.name)
        path.write_bytes(b"broken" if fault == "corrupt" else sample)
        if fault == "capture":
            cap.update(ok=False, error="模拟采集失败")
        request_checks = []

        def respond(req, **kwargs):
            body = json.loads(req.data)
            parts = body["messages"][0]["content"]
            encoded = parts[1]["image_url"]["url"].split(",", 1)[1]
            request_checks.append(base64.b64decode(encoded, validate=True) == sample
                                  and cap["image_id"] in parts[0]["text"])
            if fault == "timeout" or (fault == "recover" and len(request_checks) == 1):
                raise TimeoutError("模拟超时")
            if fault in ("401", "503"):
                raise urllib.error.HTTPError(req.full_url, int(fault), "模拟服务错误", {}, io.BytesIO(b"error"))
            if fault == "expired_response":
                # 调用后模拟时钟前进，原始采集时间不变。
                clock.now.return_value = timestamp + timedelta(seconds=60)
            if fault == "interrupt":
                raise KeyboardInterrupt
            content = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
            response = io.BytesIO(json.dumps({"choices": [{"message": {"content": content},
                                                            "finish_reason": "stop"}]}).encode())
            response.status = 200
            return response

        with patch("main.datetime", wraps=datetime) as clock, \
             patch.dict("os.environ", {cfg["api_key_env"]: "offline-test"}), \
             patch("main.capture_for_round", return_value=cap) as camera, \
             patch("urllib.request.urlopen", side_effect=respond) as network, \
             patch("main.call_model", wraps=call_model) as model, \
             patch.object(app.controller, "move", wraps=app.controller.move) as move, \
             patch.object(app.controller, "stop", wraps=app.controller.stop) as stop:
            clock.now.side_effect = None
            clock.now.return_value = timestamp if fault == "expired_response" else datetime.now(timezone.utc)
            if stop_error:
                stop.side_effect = [True, False]
            if fault == "move_error":
                move.side_effect = RuntimeError("模拟运动失败")
            row = app.run_round(1, folder)
            actual_calls = move.call_count
            next_row = None
            if follow:
                # 故障已解除，下一轮若调用任意输入或运动接口即判失败。
                stop.side_effect = None
                move.side_effect = None
                fault_before_reset = fault
                fault = ""
                data_before_reset = data
                data = BASE
                cap = dict(cap, image_id="CAM_TEST_B", image_path=str(folder / "CAM_TEST_B.jpg"))
                (folder / "CAM_TEST_B.jpg").write_bytes(sample)
                next_row = app.run_round(2, folder)
                data, fault = data_before_reset, fault_before_reset
            target_calls = int(expected != "停止" or fault == "move_error")
            parsed = (row["attempts"][-1].get("parsed") or {}) if row["attempts"] else {}
            model_action = parsed.get("program_action", "停止")
            ok = (row["final_action"] == expected and row["paused"] == paused
                  and network.call_count == calls and len(request_checks) == calls
                  and all(request_checks) and actual_calls == target_calls == move.call_count
                  and row["motion_calls"] == actual_calls and camera.call_count == 1
                  and all(c.kwargs["retries"] == 1 for c in model.call_args_list)
                  and row["stop_ok"] == (not stop_error)
                  and (fault in ("move_error", "expired_response") or model_action == expected)
                  and (not follow or (next_row["paused"] and next_row["motion_calls"] == 0)))
            if fault == "expired_response":
                ok = ok and "过期" in (row["error"] or "") and cap["captured_at"] == timestamp.isoformat()
            if name == "03式冲突":
                ok = ok and "规则候选前进" in row["decision"]["conflict_reason"]
            if not ok:
                print(name, row.get("error"), actual_calls, network.call_count, model_action)
            results.append(dict(case=name, input=data, fault=fault or ("stop_error" if stop_error else None),
                                expected=dict(action=expected, paused=paused, requests=calls, motion_calls=target_calls),
                                actual=dict(action=row["final_action"], paused=row["paused"], requests=network.call_count,
                                            motion_calls=actual_calls, stop_ok=row["stop_ok"], reason=(row["error"] or row["decision"]["reason"]).replace(repr(str(folder))[1:-1], "<test-dir>").replace(str(folder), "<test-dir>"),
                                            model_program_action=model_action, request_checks=request_checks,
                                            next_round=next_row, decision=row.get("decision")),
                                passed=ok, code_version=version, evidence="regression.json#"+str(len(results)+1)))
        app.close()

    run("前进对照", BASE, "前进")
    run("右转对照", RIGHT, "右转")
    run("左转对照", dict(RIGHT, left_open=True, right_open=False, action="左转", reason="前方受阻，仅左侧开阔"), "左转")
    run("模型停止却携带前进派生值", dict(BASE, action="停止", program_action="前进", execution_allowed=True))
    run("03式冲突", dict(BASE, action="右转", left_open=False, right_open=True, reason="前方无障碍，右侧开阔"))
    run("明确禁止执行", dict(BASE, execution_allowed=False))
    run("旧程序停止不得覆盖", dict(BASE, program_action="停止"))
    run("无法判断", dict(BASE, action="停止", cannot_judge=True, reason="无法确认"))
    run("低于阈值", dict(BASE, confidence=0.59))
    run("达到阈值", dict(BASE, confidence=0.60), "前进")
    run("两侧都开阔", dict(RIGHT, left_open=True, reason="两侧开阔"))
    run("转向对侧未知", dict(RIGHT, left_open=None), paused=True)
    run("目标侧未知", dict(RIGHT, right_open=None), paused=True)
    run("前方未知", dict(BASE, front_obstacle=None), paused=True)
    run("缺字段", {k: v for k, v in BASE.items() if k != "reason"}, paused=True)
    run("非法动作", dict(BASE, action="后退"), paused=True)
    run("返回其他编号", dict(BASE, image_id="CAM_OLD"), paused=True)
    run("无法判断却运动", dict(BASE, cannot_judge=True), paused=True)
    run("无法确认仍转向", dict(RIGHT, reason="右侧通路无法确认"), paused=True)
    run("无法确认仍前进", dict(BASE, reason="前方无障碍但通路无法确认"), paused=True)
    run("否定不能抵消障碍", dict(BASE, reason="左侧没有障碍，前方有障碍物"), paused=True)
    run("前后相互矛盾", dict(BASE, reason="前方无障碍，但有木板挡住前方"), paused=True)
    run("目标侧受阻", dict(RIGHT, reason="前方受阻，右侧有障碍物"), paused=True)
    for value in (True, False, -0.1, 1.01, "0.8", None):
        run("无效置信度 "+repr(value), dict(BASE, confidence=value), paused=True)
    for literal in ("NaN", "Infinity", "-Infinity", "1e9999"):
        run("非有限置信度 "+literal, json.dumps(BASE).replace("0.9", literal), paused=True)
    run("响应到达时已过期", BASE, fault="expired_response", paused=True)
    run("损坏的图像", BASE, fault="corrupt", calls=0, paused=True)
    run("重复动作字段", '{"action":"停止",' + json.dumps(BASE)[1:], paused=True)
    run("非JSON", "错误响应", paused=True)
    run("采集失败", BASE, fault="capture", calls=0, paused=True)
    run("路径不存在", BASE, fault="missing_image", calls=0, paused=True)
    run("时间过期", BASE, fault="expired", calls=0, paused=True)
    run("未来时间", BASE, fault="future", calls=0, paused=True)
    run("鉴权立即退出", BASE, fault="401", paused=True)
    run("服务错误", BASE, fault="503", calls=2, paused=True)
    run("超时后恢复", BASE, "前进", fault="recover", calls=2)
    run("超时持续暂停", BASE, fault="timeout", calls=2, paused=True, follow=True)
    run("停车失败持续暂停", dict(BASE, action="停止"), stop_error=True, paused=True, follow=True)
    run("运动异常持续暂停", BASE, fault="move_error", paused=True, follow=True)
    run("中断后停止", BASE, fault="interrupt", paused=True, follow=True)
    return dict(mode="模拟采集、模拟模型、SimTransport，未连接设备", code_version=version,
                sample_sha256=hashlib.sha256(sample).hexdigest(), cases=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        log = check(Path(tmp))
    rows = log["cases"]
    log.update(total=len(rows), passed=sum(r["passed"] for r in rows))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(log, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(log["passed"], "/", log["total"])
    raise SystemExit(int(log["total"] != log["passed"]))
