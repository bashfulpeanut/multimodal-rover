"""WAVE ROVER 通信客户端（第二周 · 谭圣喆）

三种后端：
    http   —— 电脑与小车处于同一网络，GET http://<ip>/js?json=<JSON>
    serial —— USB 或 40PIN UART 连驱动板，115200 8N1，JSON 以换行结尾
    sim    —— 无硬件时的模拟后端，用于跑通程序、验证日志与异常处理

只依赖 Python 标准库；串口后端需要额外安装 pyserial。

官方依据：
    https://www.waveshare.com/wiki/WAVE_ROVER
    JSON 指令集：CMD_SPEED_CTRL {"T":1,"L":0.5,"R":0.5}（L/R 范围 -0.5 ~ +0.5）
    HTTP 示例：http://<ip>/js?json={"T":1,"L":0.5,"R":0.5}
    串口示例：ser.write((json.dumps(data) + '\n').encode())
    车端心跳：3 秒内没有新的运动指令则自动停止（官方资料声明，本组尚未实测）
"""

from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------- 错误类型


class RoverError(Exception):
    """本程序所有自定义错误的基类。"""


class LinkError(RoverError):
    """链路问题：连不上、超时、HTTP 状态非 200。"""


class CommandError(RoverError):
    """命令无法被接受，或返回内容无法解析。"""


# ---------------------------------------------------------------- 命令构造
# 命令类型编号全部取自官方 JSON 指令集，不要自行发明。

CMD_TYPE_SPEED = 1        # 左右轮速度控制，推荐使用
CMD_TYPE_PWM = 11         # 左右轮 PWM 控制，仅调试用
CMD_TYPE_EMERGENCY = 0    # 官方上位机中的急停命令
CMD_TYPE_BASE_FEEDBACK = 130   # 底盘信息反馈
CMD_TYPE_IMU = 126        # IMU 数据
CMD_TYPE_OLED = 3         # OLED 文本
CMD_TYPE_OLED_RESET = -3  # 恢复 OLED 默认显示

SPEED_LIMIT = 0.5         # 官方：-0.5 ~ +0.5
PWM_LIMIT = 255           # 官方：-255 ~ +255


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def speed_cmd(left: float, right: float) -> Dict[str, Any]:
    """{"T":1,"L":...,"R":...}，自动限幅到官方允许范围。"""
    return {
        "T": CMD_TYPE_SPEED,
        "L": round(_clamp(float(left), -SPEED_LIMIT, SPEED_LIMIT), 3),
        "R": round(_clamp(float(right), -SPEED_LIMIT, SPEED_LIMIT), 3),
    }


def pwm_cmd(left: int, right: int) -> Dict[str, Any]:
    """{"T":11,"L":...,"R":...}，PWM 调试命令，代码里只用于兜底停车。"""
    return {
        "T": CMD_TYPE_PWM,
        "L": int(_clamp(int(left), -PWM_LIMIT, PWM_LIMIT)),
        "R": int(_clamp(int(right), -PWM_LIMIT, PWM_LIMIT)),
    }


def stop_cmd() -> Dict[str, Any]:
    """软件停车：速度 0。这是本程序最主要的停车方式。"""
    return speed_cmd(0.0, 0.0)


def emergency_cmd() -> Dict[str, Any]:
    """官方上位机 gimbal_emergency_stop 使用的 {"T":0}。"""
    return {"T": CMD_TYPE_EMERGENCY}


def feedback_cmd() -> Dict[str, Any]:
    return {"T": CMD_TYPE_BASE_FEEDBACK}


def imu_cmd() -> Dict[str, Any]:
    return {"T": CMD_TYPE_IMU}


# ---------------------------------------------------------------- 日志


class EventLogger:
    """把每一次发令、回包、异常写成 JSONL，方便出事后逐条复盘。"""

    def __init__(self, path: Optional[str] = None, echo: bool = False):
        self.path = Path(path) if path else None
        self.echo = echo
        self._fh = None
        self.seq = 0
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(self.path, "a", encoding="utf-8")

    def event(self, kind: str, **fields: Any) -> None:
        self.seq += 1
        record = {
            "seq": self.seq,
            "time": datetime.now().isoformat(timespec="milliseconds"),
            "t_mono": round(time.monotonic(), 3),
            "kind": kind,
            **fields,
        }
        line = json.dumps(record, ensure_ascii=False)
        if self._fh is not None:
            self._fh.write(line + "\n")
            self._fh.flush()
        if self.echo:
            print(f"  [log] {line}")

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None


# ---------------------------------------------------------------- 传输后端


class BaseTransport:
    """三个后端共用的接口：send(命令) -> 回包或 None。"""

    name = "base"

    def send(self, cmd: Dict[str, Any], timeout: float = 1.5) -> Optional[dict]:
        raise NotImplementedError

    def describe(self) -> str:
        return self.name

    def feedback(self) -> Optional[dict]:
        """主动查询一次底盘反馈，用于连通性自检。"""
        return self.send(feedback_cmd())

    def close(self) -> None:
        pass


class HttpTransport(BaseTransport):
    """HTTP 后端：GET http://<ip>/js?json=<JSON>，官方 http_simple_ctrl.py 的做法。"""

    name = "http"

    def __init__(self, host: str, port: int = 80, path: str = "/js"):
        self.host = host
        self.port = int(port)
        self.path = path if path.startswith("/") else "/" + path
        self.last_latency_ms: Optional[float] = None

    def describe(self) -> str:
        return f"http://{self.host}:{self.port}{self.path}"

    def send(self, cmd: Dict[str, Any], timeout: float = 1.5) -> Optional[dict]:
        payload = json.dumps(cmd, separators=(",", ":"), ensure_ascii=False)
        url = (
            f"http://{self.host}:{self.port}{self.path}?json="
            + urllib.parse.quote(payload, safe="")
        )
        request = urllib.request.Request(url, headers={"User-Agent": "rover-control/1.0"})
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                status = response.status
                body = response.read().decode("utf-8", "replace").strip()
        except urllib.error.HTTPError as exc:
            raise LinkError(f"HTTP 状态 {exc.code}：{url}") from exc
        except urllib.error.URLError as exc:
            raise LinkError(f"无法连接 {self.describe()}：{exc.reason}") from exc
        except (socket.timeout, TimeoutError) as exc:
            raise LinkError(f"请求超时（{timeout}s）：{url}") from exc
        except OSError as exc:
            raise LinkError(f"网络错误：{exc}") from exc
        self.last_latency_ms = round((time.monotonic() - started) * 1000, 1)
        if status != 200:
            raise LinkError(f"HTTP 状态 {status}")
        if not body:
            return None
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            # 固件回包格式若不同，保留原文，不当作错误
            return {"raw": body}


class SerialTransport(BaseTransport):
    """串口后端：USB 或 40PIN UART，115200 8N1，一行一个 JSON。

    需要 pyserial：pip install pyserial
    """

    name = "serial"

    def __init__(self, port: str, baud: int = 115200, timeout: float = 0.3):
        try:
            import serial  # type: ignore  # 延迟导入，没装也不影响 http/sim 模式
        except ImportError as exc:
            raise RoverError(
                "串口模式需要 pyserial，请先执行：pip install pyserial"
            ) from exc
        self._serial_mod = serial
        self.port = port
        self.baud = int(baud)
        self.timeout = timeout
        self._ser = serial.Serial(port, baud, timeout=timeout)
        try:
            self._ser.setDTR(False)
            self._ser.setRTS(False)
        except Exception:
            # 部分虚拟串口不支持这两条控制线，忽略
            pass
        self.last_latency_ms: Optional[float] = None

    def describe(self) -> str:
        return f"serial://{self.port}@{self.baud}"

    def send(self, cmd: Dict[str, Any], timeout: float = 0.3) -> Optional[dict]:
        line = json.dumps(cmd, separators=(",", ":"))
        started = time.monotonic()
        try:
            self._ser.write(line.encode("utf-8") + b"\n")
            self._ser.flush()
        except Exception as exc:
            raise LinkError(f"串口写入失败：{exc}") from exc
        reply = None
        try:
            raw = self._ser.readline().decode("utf-8", "replace").strip()
            if raw:
                try:
                    reply = json.loads(raw)
                except json.JSONDecodeError:
                    reply = {"raw": raw}
        except Exception:
            reply = None
        self.last_latency_ms = round((time.monotonic() - started) * 1000, 1)
        return reply

    def close(self) -> None:
        try:
            self._ser.close()
        except Exception:
            pass


class SimTransport(BaseTransport):
    """模拟后端：没有实物小车时验证程序与日志，所有记录必须标明“模拟”。"""

    name = "sim"

    def __init__(
        self,
        latency_ms: float = 12.0,
        fail_next: int = 0,
        stop_fail_next: int = 0,
    ):
        self.latency_ms = float(latency_ms)
        self.fail_next = int(fail_next)          # 接下来 N 次发送失败（模拟丢包）
        self.stop_fail_next = int(stop_fail_next)  # 停车命令失败 N 次（模拟停车失败）
        self.sent: List[Dict[str, Any]] = []
        self.last_latency_ms: Optional[float] = None

    def describe(self) -> str:
        return "sim://模拟后端（未连接真实小车）"

    def is_stop(self, cmd: Dict[str, Any]) -> bool:
        return cmd.get("T") in (CMD_TYPE_SPEED, CMD_TYPE_PWM) and (
            float(cmd.get("L", 0)) == 0.0 and float(cmd.get("R", 0)) == 0.0
        )

    def send(self, cmd: Dict[str, Any], timeout: float = 1.5) -> Optional[dict]:
        time.sleep(self.latency_ms / 1000.0)
        if self.fail_next > 0:
            self.fail_next -= 1
            raise LinkError("模拟链路失败：命令未送达")
        if self.is_stop(cmd) and self.stop_fail_next > 0:
            self.stop_fail_next -= 1
            raise LinkError("模拟停车失败：停止命令未确认")
        self.last_latency_ms = self.latency_ms
        stamp = datetime.now().isoformat(timespec="milliseconds")
        self.sent.append({**cmd, "_at": stamp})
        return {"T": 1001, "cmd": cmd.get("T"), "ok": 1, "sim": True}

    def motion_commands(self) -> List[Dict[str, Any]]:
        """只挑出真正让电机转动的命令，便于核对“是否发过运动指令”。"""
        return [
            c
            for c in self.sent
            if c.get("T") in (CMD_TYPE_SPEED, CMD_TYPE_PWM)
            and (float(c.get("L", 0)) != 0.0 or float(c.get("R", 0)) != 0.0)
        ]


# ---------------------------------------------------------------- 工厂函数


def make_transport(
    backend: str = "sim",
    host: str = "192.168.4.1",
    port: int = 80,
    serial_port: str = "COM3",
    baud: int = 115200,
) -> BaseTransport:
    backend = backend.lower()
    if backend == "http":
        return HttpTransport(host=host, port=port)
    if backend == "serial":
        return SerialTransport(port=serial_port, baud=baud)
    if backend == "sim":
        return SimTransport()
    raise ValueError(f"未知后端：{backend}（可选 http / serial / sim）")


def main() -> int:
    """连通性自检：python wave_rover_client.py --backend http --host 192.168.4.1"""
    import argparse

    parser = argparse.ArgumentParser(description="WAVE ROVER 通信自检（只发停车命令，不动作）")
    parser.add_argument("--backend", default="sim", choices=["http", "serial", "sim"])
    parser.add_argument("--host", default="192.168.4.1")
    parser.add_argument("--port", type=int, default=80)
    parser.add_argument("--serial-port", default="COM3")
    parser.add_argument("--baud", type=int, default=115200)
    args = parser.parse_args()

    try:
        transport = make_transport(
            args.backend, args.host, args.port, args.serial_port, args.baud
        )
    except RoverError as exc:
        print(f"[无法建立链路] {exc}")
        return 1
    print(f"后端：{transport.describe()}")
    ok = False
    try:
        print("1) 发送停车命令 ...", end=" ")
        reply = transport.send(stop_cmd())
        print("已发送", reply)
        print("2) 查询底盘反馈 ...", end=" ")
        reply = transport.feedback()
        print(reply)
        print("3) 再发一次停车命令 ...", end=" ")
        transport.send(stop_cmd())
        print("已发送")
        ok = True
    except RoverError as exc:
        print(f"\n[失败] {exc}")
        print("排查顺序：网络/串口是否连通 → 小车 IP 是否正确 → 固件是否运行")
    finally:
        transport.close()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
