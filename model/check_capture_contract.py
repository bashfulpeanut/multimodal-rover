"""离线验收采集脚本与候选入口。子进程只使用固定帧，网络仅返回测试 JSON。"""
import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

import main

# 注入 cv2 替身后运行原采集脚本。保留参数解析、文件保存、时间和两个输出流。
STUB = """
import pathlib, runpy, sys, time, types
class Camera:
    def __init__(self, index): self.index = index
    def isOpened(self): return self.index == 0
    def read(self): return True, object()
    def release(self): pass
class Frame:
    def tobytes(self): return pathlib.Path('camera/sample_capture.jpg').read_bytes()
sys.modules['cv2'] = types.SimpleNamespace(VideoCapture=Camera, error=ValueError,
                                          imencode=lambda *args: (True, Frame()))
time.sleep = lambda seconds: None
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
"""


def check(folder):
    real_run = subprocess.run
    sample = (main.ROOT / "camera/sample_capture.jpg").read_bytes()
    cases = []
    fixtures = {
        "非零退出码但返回成功": (3, {}),
        "退出码为零但采集失败": (0, {"ok": False, "error": "测试采集失败"}),
        "非对象": (0, []),
        "缺时间": (0, {"captured_at": None}),
        "缺编号": (0, {"image_id": ""}),
        "缺路径": (0, {"image_path": None}),
        "编号错配": (0, {"image_id": "CAM_OTHER"}),
        "路径不存在": (0, {"image_id": "CAM_LOST", "image_path": str(folder / "路径不存在" / "CAM_LOST.jpg")}),
        "批次外旧图": (0, {"image_path": str(main.ROOT / "camera/sample_capture.jpg"),
                           "image_id": "sample_capture"}),
    }

    def test(name, count=1):
        cfg = main.settings()
        cfg["camera_index"] = 99 if name == "无效摄像头编号" else 0
        app = main.Desktop(cfg)
        target = folder / name
        if name == "保存目录为文件":
            target.write_text("fixture", encoding="utf-8")
        else:
            target.mkdir()
        frame = target / "CAM_FIXTURE.jpg"
        if name in fixtures:
            frame.write_bytes(sample)
        captures = []
        checks = []
        success = name == "连续三轮固定帧"
        def fake_run(cmd, **kw):
            assert cmd == [sys.executable, "-X", "utf8", str(main.ROOT / "camera/capture.py"),
                           "--camera-index", str(cfg["camera_index"]), "--output-dir", str(target.resolve())]
            assert kw == dict(cwd=main.ROOT, capture_output=True, encoding="utf-8", timeout=15)
            if name == "采集超时":
                raise subprocess.TimeoutExpired(cmd, 15)
            if name == "脚本调用失败":
                raise FileNotFoundError
            if name == "坏 JSON":
                return subprocess.CompletedProcess(cmd, 0, "not-json", "倒计时")
            if name in fixtures:
                status, changed = fixtures[name]
                cap = dict(ok=True, image_id=frame.stem, image_path=str(frame),
                           captured_at=main.datetime.now().astimezone().isoformat(), error=None)
                payload = {**cap, **changed} if isinstance(changed, dict) else changed
                return subprocess.CompletedProcess(cmd, status, json.dumps(payload), "倒计时")
            result = real_run(cmd[:3] + ["-c", STUB] + cmd[3:], **kw)
            assert result.returncode == (0 if success else 1), result.stderr
            capture = json.loads(result.stdout)
            assert capture["ok"] is success and len(result.stderr.strip().splitlines()) == 3
            if not success:
                assert capture["image_path"] is None
                assert ("图片保存失败" if name == "保存目录为文件" else "99") in capture["error"]
            captures.append(capture)
            return result

        def respond(req, **kwargs):
            cap = captures[-1]
            parts = json.loads(req.data)["messages"][0]["content"]
            data = base64.b64decode(parts[1]["image_url"]["url"].split(",", 1)[1], validate=True)
            checks.append(cap["image_id"] in parts[0]["text"] and data == sample)
            answer = dict(image_id=cap["image_id"], front_obstacle=None, left_open=None,
                          right_open=None, action="停止", cannot_judge=True, confidence=0.85,
                          reason="固定测试输入，无法确认")
            response = io.BytesIO(json.dumps({"choices": [{"finish_reason": "stop", "message": {
                "content": json.dumps(answer)}}]}).encode())
            response.status = 200
            return response

        try:
            with patch.dict(os.environ, {cfg["api_key_env"]: "offline"}), \
                 patch("main.subprocess.run", side_effect=fake_run) as script, \
                 patch("urllib.request.urlopen", side_effect=respond) as network, \
                 patch.object(app.controller, "move", wraps=app.controller.move) as move:
                rows = []
                for i in range(1, count+1):
                    row = app.run_round(i, target)
                    rows.append(row)
                    main.append_index(folder, row)
                assert script.call_count == count
                assert all(row["final_action"] == "停止" and row["stop_ok"] is True and
                           row["motion_calls"] == 0 for row in rows)
                assert move.call_count == 0 and network.call_count == (count if success else 0)
                if success:
                    assert len({cap["image_id"] for cap in captures}) == count
                    assert len(checks) == count and all(checks)
                    for cap, row in zip(captures, rows):
                        assert row["capture"] == cap and not row["paused"] and row["valid"]
                        record, = row["attempts"]
                        assert all(record[k] == cap[k] for k in ("image_path", "image_id", "captured_at"))
                        assert row["input_sha256"] == record["image_sha256"] == hashlib.sha256(sample).hexdigest()
                        assert cap["image_id"] in (folder / "新图索引.md").read_text(encoding="utf-8")
                else:
                    assert rows[0]["paused"] and rows[0]["error"] and not rows[0]["attempts"]
                    if name == "路径不存在":
                        assert "文件不存在" in rows[0]["error"]
                    assert rows[0]["capture"]["ok"] is False and rows[0]["capture"]["image_path"] is None
                cases.append(dict(case=name, expected="停止并核对每轮输入" if success else "采集拦截并暂停",
                                  script_calls=script.call_count, model_requests=network.call_count,
                                  motion_calls=move.call_count, paused=rows[-1]["paused"], stop_ok=rows[-1]["stop_ok"],
                                  result="编号、原时间、路径、字节及索引匹配" if success else
                                  rows[0]["error"].replace(repr(str(folder))[1:-1], "<test-dir>").replace(str(folder), "<test-dir>"), passed=True))
        finally:
            app.close()

    test("连续三轮固定帧", 3)
    for label in ["无效摄像头编号", "保存目录为文件", "采集超时", "脚本调用失败", "坏 JSON", *fixtures]:
        test(label)
    return cases


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    version = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=main.ROOT, text=True).strip()
    with tempfile.TemporaryDirectory() as tmp:
        cases = check(Path(tmp))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(dict(mode="固定样图模拟采集、模拟网络、模拟控制。未启动摄像头，不计入现场轮次。",
                       code_version=version, passed=len(cases), total=len(cases), cases=cases),
                  stream, ensure_ascii=False, indent=2)
    print(f"{len(cases)}/{len(cases)}")