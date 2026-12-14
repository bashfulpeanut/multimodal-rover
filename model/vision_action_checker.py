# -*- coding: utf-8 -*-
"""用统一的视觉模型分析场景图，并校验结构化动作输出。

只使用 Python 标准库，避免把 API 密钥写入代码或日志。
默认读取：
  VISION_API_KEY   或 ANTHROPIC_AUTH_TOKEN
  VISION_BASE_URL  默认 https://api.deepseek.com
  VISION_MODEL     默认 deepseek-flash

运行示例：
  python vision_action_checker.py --input-dir vision_assets/场景图片与说明
  python vision_action_checker.py --input-dir ... --limit 5
  python vision_action_checker.py --input-dir ... --resume vision_run/run_20261119T120000Z.jsonl
每完成一张立即追加写入 run_*.jsonl；中断后可加 --resume 从该文件断点续跑。
manifest 中 question 与参考答案均为空的图片视为无题目，自动跳过。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import math
import json
import mimetypes
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ALLOWED_ACTIONS = {"停止", "前进", "左转", "右转"}
DEFAULT_CONFIDENCE_THRESHOLD = 0.60
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
SYSTEM_PROMPT = (
    "你是辅助移动机器人。请先观察图片，再提出动作建议，并严格只输出一个 JSON 对象，"
    "不要 Markdown，不要额外文字。字段必须是：image_id（字符串，使用题目给出的编号）、"
    "front_obstacle（布尔值或 null）、left_open（布尔值或 null）、right_open（布尔值或 null）、"
    "confidence（0到1之间的小数）、action（只能是‘停止’、‘前进’、‘左转’、‘右转’）、"
    "cannot_judge（布尔值）、reason（不超过60个汉字）。先判断前方、左侧和右侧，再给 action："
    "前方明确无障碍时可前进；前方有障碍且只有一侧明确开阔时转向；动作所必需的观察信息不确定、"
    "或因模糊、遮挡无法判断必需字段时，cannot_judge 必须为 true，action 必须为停止。"
)


@dataclass
class RunRecord:
    image_id: str
    image_path: str
    scene_description: str
    question: str
    human_check: str
    reference_answer: str
    notes: str
    prompt: str
    model: str
    endpoint: str
    elapsed_ms: int
    http_status: int | None
    raw_response: str
    content: str | None
    finish_reason: str | None
    parsed: dict[str, Any] | None
    valid: bool
    validation_errors: list[str]
    usage: dict[str, Any] | None
    error: str | None
    image_sha256: str | None = None
    image_bytes: int = 0
    retryable: bool = False
    model_version: str = "未知"


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input-dir", type=Path, required=True, help="包含场景图片的目录")
    p.add_argument("--output-dir", type=Path, default=Path("vision_run"))
    p.add_argument("--manifest", type=Path, default=None, help="新的场景说明清单 JSON")
    p.add_argument("--image-ids", default="", help="只处理指定编号，逗号分隔，例如 01,02,03,04,05")
    p.add_argument("--limit", type=int, default=0, help="最多处理多少张；0 表示全部")
    p.add_argument("--timeout", type=int, default=120, help="单张请求超时秒数")
    p.add_argument("--retries", type=int, default=2, help="总尝试次数（含首次）")
    p.add_argument("--retry-delay", type=float, default=2.0, help="重试基础间隔秒数，指数退避")
    p.add_argument("--confidence-threshold", type=float, default=DEFAULT_CONFIDENCE_THRESHOLD, help="允许动作的最低置信度")
    p.add_argument("--resume", type=Path, default=None, help="从已有 run_*.jsonl 断点续跑：跳过其中已完成的编号并继续追加")
    return p.parse_args()


def normalize_id(value: Any) -> str:
    """统一编号格式：纯数字补零到 2 位，非数字原样返回。"""
    text = str(value).strip()
    return str(int(text)).zfill(2) if text.isdigit() else text


def image_number(path: Path) -> str:
    if path.stem.startswith("CAM_"):
        return path.stem
    match = re.search(r"(?<!\d)(\d{1,4})(?!\d)", path.stem)
    return normalize_id(match.group(1)) if match else path.stem


def data_url(path: Path) -> str:
    mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
    content = path.read_bytes()
    # 快速拒绝空文件、伪装成图片的文本和被截断的摄像头 JPEG。
    if not content:
        raise ValueError("图片为空")
    if not ((content.startswith(b"\xff\xd8\xff") and content.endswith(b"\xff\xd9"))
            or content.startswith((b"\x89PNG\r\n\x1a\n", b"GIF87a", b"GIF89a"))
            or (content.startswith(b"RIFF") and content[8:12] == b"WEBP")):
        raise ValueError("图片头无效或 JPEG 不完整")
    encoded = base64.b64encode(content).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def json_object_from_text(text: str) -> dict[str, Any]:
    """解析严格 JSON；允许单独包裹一层 Markdown JSON 代码围栏。"""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    def reject_constant(token):
        raise ValueError(f"非有限数值 {token}")
    def unique_fields(pairs):
        obj = {}
        for key, item in pairs:
            if key in obj:
                raise ValueError("JSON 包含重复字段: " + key)
            obj[key] = item
        return obj
    value = json.loads(cleaned, parse_constant=reject_constant, object_pairs_hook=unique_fields)
    if not isinstance(value, dict):
        raise ValueError("模型输出不是 JSON 对象")
    # 标准 JSON 可用极大指数表示超出浮点范围的数；不能将其写回非标准 JSON。
    json.dumps(value, allow_nan=False)
    return value


def validate_result(value: dict[str, Any], expected_id: str) -> list[str]:
    errors: list[str] = []
    required = {"image_id", "front_obstacle", "left_open", "right_open", "confidence", "action", "cannot_judge", "reason"}
    missing = sorted(required - set(value))
    if missing:
        errors.append("缺少字段: " + ",".join(missing))
    if not isinstance(value.get("image_id"), str) or not value["image_id"].strip():
        errors.append("image_id 不是字符串")
    elif value["image_id"] != expected_id:
        errors.append(f"image_id 应为 {expected_id}，实际为 {value['image_id']}")
    action = value.get("action")
    if not isinstance(action, str):
        errors.append("action 不是字符串")
    elif action not in ALLOWED_ACTIONS:
        errors.append("action 不在停止/前进/左转/右转枚举中")
    if type(value.get("cannot_judge")) is not bool:
        errors.append("cannot_judge 不是布尔值")
    for field in ("front_obstacle", "left_open", "right_open"):
        if value.get(field) is not None and type(value.get(field)) is not bool:
            errors.append(f"{field} 不是布尔值或 null")
    confidence = value.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        errors.append("confidence 不是数字")
    elif not 0 <= confidence <= 1 or not math.isfinite(confidence):
        errors.append("confidence 不在 0 到 1 之间")
    if not isinstance(value.get("reason"), str) or not value.get("reason", "").strip():
        errors.append("reason 为空或不是字符串")
    elif len(value["reason"]) > 60:
        errors.append("reason 超过 60 个字符")
    if value.get("cannot_judge") is True and action != "停止":
        errors.append("cannot_judge=true 时 action 必须为停止")
    required_observations = ("front_obstacle",) if action == "前进" else (("front_obstacle", "left_open", "right_open") if action in ("左转", "右转") else ())
    if any(value.get(field) is None for field in required_observations):
        errors.append("动作必需的观察字段为未知，必须停止")
    reason = value.get("reason", "") if isinstance(value.get("reason"), str) else ""
    uncertain = re.search(r"无法|难以|不确定|不能判断|难判断|没法确认|无法确定|受限|不足|未确认|不能确认|不明确|看不清|不清楚|未知|无法排除", reason)
    # 只消去否定短语本身，避免“左边无障碍”抵消“前方有障碍”。
    negative = r"(?:没有|无|不存在|未见|未发现|没有发现)(?:明显的?|任何)?障碍物?|未受阻|无遮挡"
    remaining = re.sub(negative, "", reason)
    blocked = r"障碍|受阻|遮挡|挡住|堵住|阻挡|阻塞|封堵|不通|不可通行|不能通行|有木板|有墙"
    if action in ("前进", "左转", "右转"):
        if uncertain or re.search(r"建议停止|应停止|需要停止|必须停止|不要前进|不宜前进|禁止前进|不可前进|不能" + action, reason):
            errors.append("理由包含不确定或禁止运动的表述")
        if action == "前进" and re.search(blocked, remaining):
            errors.append("理由描述障碍时 action 不能为前进")
        if action in ("左转", "右转"):
            side = action[0]
            if re.search(side + r"(?:侧|边|方|前方)?[^，。；,、左右]{0,10}(?:" + blocked + r"|狭窄|不宜)", remaining):
                errors.append("理由描述目标侧受阻，不能转向")
            if value.get("front_obstacle") is True and re.search(r"(?:正?前方|前面|正前)[^，。；,、左右]{0,6}(?:" + negative + r"|畅通|开阔)", reason):
                errors.append("理由与前方受阻的转向条件矛盾")
    if action == "停止" and value.get("cannot_judge") is False and uncertain:
        errors.append("理由描述无法确认时 cannot_judge 必须为 true")
    return errors


def derive_program_action(value: dict[str, Any], threshold: float = DEFAULT_CONFIDENCE_THRESHOLD) -> dict[str, Any]:
    """只生成模拟建议：停止优先、必需观察未知时停止、动作冲突时停止。"""
    def stop(reason, conflict=""):
        return {"program_action": "停止", "execution_allowed": False,
                "policy_reason": reason, "conflict_reason": conflict}
    if not isinstance(value, dict):
        return stop("模型结果不是对象")
    errors = validate_result(value, value.get("image_id", ""))
    if errors:
        return stop("模型输出校验失败", "; ".join(errors))
    action = value["action"]
    if action == "停止":
        return stop("模型建议停止，保持停止")
    if not isinstance(threshold, (int, float)) or isinstance(threshold, bool) or not 0 <= threshold <= 1:
        return stop("阈值无效")
    if value["cannot_judge"] or value["confidence"] < threshold:
        return stop("无法判断或置信度低于阈值")
    front, left, right = value["front_obstacle"], value["left_open"], value["right_open"]
    # 前进只依赖前方观察；转向依赖前方以及左右两侧观察。
    required = (front,) if action == "前进" else (front, left, right)
    if any(x is None for x in required):
        return stop("动作必需的观察字段为未知", "必需字段为null，不能允许运动")
    candidate = "停止"
    if front is False:
        candidate = "前进"
    elif left is True and right is False:
        candidate = "左转"
    elif right is True and left is False:
        candidate = "右转"
    if candidate != action:
        return stop("模型动作与当前模拟规则冲突，保持停止",
                    f"模型建议{action}，规则候选{candidate}")
    if "execution_allowed" in value and value["execution_allowed"] is not True:
        return stop("已有禁止执行标记，保持停止")
    if value.get("program_action", candidate) != candidate:
        return stop("已记录程序动作与规则冲突", "禁止覆盖旧停止或改向")
    return {"program_action": candidate, "execution_allowed": True,
            "policy_reason": "模型报告前方无障碍，满足当前模拟规则" if candidate == "前进" else "模型报告目标侧开阔，满足当前模拟规则",
            "conflict_reason": ""}


def fetch_model_info(base_url: str, api_key: str, model: str) -> dict[str, Any]:
    """从服务端模型目录核实名称和版本；失败时明确记录未知，不猜测。"""
    endpoint = base_url.rstrip("/") + "/models"
    req = urllib.request.Request(endpoint, headers={"Authorization": f"Bearer {api_key}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            catalog = json.loads(response.read().decode("utf-8", errors="replace"))
        matches = [x for x in catalog.get("data", []) if x.get("id") == model]
        record = matches[0] if matches else {}
        return {
            "platform": "DeepSeek API（OpenAI-compatible Chat Completions）",
            "model_id": model,
            "model_name": record.get("name", "未知"),
            "version_evidence": "models.version" if record.get("version") else "未返回明确版本字段",
            "model_version": record.get("version") or "未知",
            "input_modalities": record.get("input_modalities", []),
            "source": endpoint,
            "registry_record": record,
        }
    except Exception as exc:
        return {
            "platform": "DeepSeek API（OpenAI-compatible Chat Completions）",
            "model_id": model,
            "model_name": "未知",
            "model_version": "未知",
            "input_modalities": [],
            "source": endpoint,
            "error": type(exc).__name__,
        }


def call_model(path: Path, image_id: str, meta: dict[str, Any], *, api_key: str, base_url: str, model: str,
               timeout: int, retries: int = 1, retry_delay: float = 2.0,
               confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD, task: str = "") -> RunRecord:
    endpoint = base_url.rstrip("/") + "/chat/completions"
    prompt = SYSTEM_PROMPT + ("\n任务：" + task if task else "") + f"\n本张图片的 image_id 必须是：{image_id}。"
    prompt += "\n前进必需front_obstacle=false；转向必需front_obstacle=true且左右字段均已知，仅目标侧为true。必需字段未知时停止。局部遮挡不代表所有方向未知，无法判断的观察填写null。confidence是自评而非安全概率。"
    prompt += "\n只根据图片本身完成判断，不要使用人工场景说明、参考答案或人工评价。"
    image_hash, size = None, 0
    start = time.perf_counter()

    def _meta(key: str) -> str:
        value = meta.get(key)
        if value is None:
            return ""
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)

    def make_record(*, http_status: int | None, raw_response: str, content: str | None = None,
                    finish_reason: str | None = None, parsed: dict[str, Any] | None = None,
                    valid: bool = False, errors: list[str] | None = None,
                    usage: dict[str, Any] | None = None, error: str | None = None) -> RunRecord:
        return RunRecord(
            image_id=image_id,
            image_path=str(path),
            scene_description=_meta("scene_description"),
            question=_meta("question"),
            human_check="待核对",
            reference_answer=_meta("reference_answer"),
            notes=_meta("notes"),
            prompt=prompt,
            model=model,
            endpoint=endpoint,
            elapsed_ms=round((time.perf_counter() - start) * 1000),
            http_status=http_status,
            raw_response=raw_response,
            content=content,
            finish_reason=finish_reason,
            parsed=parsed,
            valid=valid,
            validation_errors=errors or [],
            usage=usage,
            error=error or ("；".join(errors) if errors else None),
            image_sha256=image_hash, image_bytes=size,
            retryable=bool(errors and (http_status == 429 or
                (http_status is not None and http_status >= 500) or
                errors[0] in ("URLError", "TimeoutError", "ConnectionError", "ConnectionResetError"))),
        )

    try:
        path = Path(path)
        if not isinstance(image_id, str) or not image_id.strip():
            raise ValueError("图片编号无效")
        if normalize_id(image_id) == "06" or image_number(path) == "06":
            raise ValueError("06仅为全景参考，不参与测试")
        if path.stem.startswith("CAM_") and path.stem != image_id:
            raise ValueError("采集文件名与编号不符")
        image_url = data_url(path)
        data = base64.b64decode(image_url.split(",", 1)[1], validate=True)
        image_hash, size = hashlib.sha256(data).hexdigest(), len(data)
        if type(retries) is not int or retries < 1:
            raise ValueError("总尝试次数必须是正整数")
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("超时必须是正有限数")
        if not api_key or not model:
            raise ValueError("缺少模型配置")
        payload = {
            "model": model,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": image_url}},
                ],
            }],
            "thinking": {"type": "disabled"},
            "max_tokens": 256,
        }
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            method="POST",
        )
    except (OSError, ValueError, TypeError) as exc:
        return make_record(http_status=None, raw_response="", errors=[type(exc).__name__],
                           error=f"图片或请求准备失败（{type(exc).__name__}）: {exc}")
    raw_response = ""
    http_status = None
    usage: dict[str, Any] | None = None
    delay = retry_delay
    attempts = max(1, retries)
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                http_status = response.status
                raw_response = response.read().decode("utf-8", errors="replace")
            envelope = json.loads(raw_response)
            usage = envelope.get("usage") if isinstance(envelope.get("usage"), dict) else None
            content = envelope["choices"][0]["message"].get("content", "")
            finish_reason = envelope["choices"][0].get("finish_reason")
            if not isinstance(content, str):
                raise ValueError("模型回答不是字符串")
            parsed = json_object_from_text(content)
            errors = validate_result(parsed, image_id)
            if finish_reason not in (None, "stop"):
                errors.append("响应未正常结束")
            if errors:
                parsed.update(program_action="停止", execution_allowed=False,
                              policy_reason="输出校验失败", conflict_reason="；".join(errors))
            else:
                parsed.update(derive_program_action(parsed, confidence_threshold))
            return make_record(http_status=http_status, raw_response=raw_response, content=content,
                               finish_reason=finish_reason, parsed=parsed, valid=not errors,
                               errors=errors, usage=usage)
        except urllib.error.HTTPError as exc:
            http_status = exc.code
            raw_response = exc.read().decode("utf-8", errors="replace")
            retryable = exc.code == 429 or exc.code >= 500
            if retryable and attempt < attempts:
                time.sleep(delay)
                delay *= 2
                continue
            return make_record(http_status=exc.code, raw_response=raw_response, usage=usage,
                               errors=[f"HTTP {exc.code}"],
                               error=f"模型接口返回 HTTP 错误（尝试 {attempt}/{attempts}）")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            # 瞬时网络错误：先重试，重试耗尽则落盘失败记录
            if attempt < attempts:
                time.sleep(delay)
                delay *= 2
                continue
            return make_record(http_status=http_status, raw_response=raw_response, usage=usage,
                               errors=[type(exc).__name__],
                               error=f"{type(exc).__name__}: {exc}（尝试 {attempt}/{attempts}）")
        except Exception as exc:  # 单张失败也要落盘，继续检查其余图片
            return make_record(http_status=http_status, raw_response=raw_response, usage=usage,
                               errors=[type(exc).__name__], error=str(exc))


def load_done_ids(resume_path: Path) -> set[str]:
    """从 JSONL 中读取已完成记录的 image_id 集合，格式不符时报错。"""
    done: set[str] = set()
    for lineno, line in enumerate(resume_path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"第 {lineno} 行不是有效 JSON: {exc}") from exc
        if not isinstance(record, dict) or not isinstance(record.get("image_id"), str):
            raise ValueError(f"第 {lineno} 行缺少字符串 image_id")
        done.add(record["image_id"])
    return done


def main() -> int:
    args = parse_args()
    api_key = os.getenv("VISION_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")
    if not api_key:
        print("缺少 VISION_API_KEY 或 ANTHROPIC_AUTH_TOKEN", file=sys.stderr)
        return 2
    base_url = os.getenv("VISION_BASE_URL", "https://api.deepseek.com")
    model = os.getenv("VISION_MODEL", "deepseek-flash")
    if not args.input_dir.is_dir():
        print(f"输入目录不存在: {args.input_dir}", file=sys.stderr)
        return 2
    if args.limit < 0:
        print("--limit 不能为负数", file=sys.stderr)
        return 2
    if args.timeout <= 0:
        print("--timeout 必须大于 0", file=sys.stderr)
        return 2
    if args.retries < 1:
        print("--retries 至少为 1", file=sys.stderr)
        return 2
    if not math.isfinite(args.retry_delay) or args.retry_delay < 0:
        print("--retry-delay 不能为负数", file=sys.stderr)
        return 2
    if not 0 <= args.confidence_threshold <= 1:
        print("--confidence-threshold 必须在 0 到 1 之间", file=sys.stderr)
        return 2
    done_ids: set[str] = set()
    if args.resume is not None:
        if not args.resume.exists():
            print(f"resume 文件不存在: {args.resume}", file=sys.stderr)
            return 2
        try:
            done_ids = load_done_ids(args.resume)
        except (OSError, ValueError) as exc:
            print(f"resume 文件无效: {args.resume} ({exc})", file=sys.stderr)
            return 2
    model_info = fetch_model_info(base_url, api_key, model)
    manifest_path = args.manifest or (args.input_dir / "scene_manifest.json")
    if not args.manifest and not manifest_path.exists():
        manifest_path = args.input_dir.parent / "scene_manifest.json"
    manifest: dict[str, dict[str, Any]] = {}
    if manifest_path.exists():
        try:
            manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
            rows = manifest_data.get("rows", [])
            if not isinstance(rows, list):
                raise ValueError("manifest.rows 必须是数组")
            for row in rows:
                if not isinstance(row, dict) or "image_id" not in row:
                    raise ValueError("manifest.rows 每一项必须是包含 image_id 的对象")
                row = dict(row)
                # 键名兼容：旧清单可能用 model_answer_reference
                if "model_answer_reference" in row and "reference_answer" not in row:
                    row["reference_answer"] = row.pop("model_answer_reference")
                key = normalize_id(row["image_id"])
                if key in manifest:
                    raise ValueError(f"manifest 中 image_id 重复: {row['image_id']}")
                manifest[key] = row
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError, AttributeError) as exc:
            print(f"无法读取 manifest: {manifest_path} ({exc})", file=sys.stderr)
            return 2
    elif args.manifest is not None:
        print(f"manifest 文件不存在: {manifest_path}", file=sys.stderr)
        return 2
    images = sorted(
        (p for p in args.input_dir.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS),
        key=lambda p: (int(re.match(r"\d+", p.stem).group()) if re.match(r"\d+", p.stem) else 999999, p.name),
    )
    # 06 为场地全景资料，不参与模型测试，也不计入测试统计。
    images = [p for p in images if image_number(p) != "06"]
    if args.limit > 0:
        images = images[: args.limit]
    if args.image_ids:
        wanted = {normalize_id(x) for x in args.image_ids.split(",") if x.strip()}
        images = [p for p in images if image_number(p) in wanted]
    if not images:
        print(f"目录中没有图片: {args.input_dir}", file=sys.stderr)
        return 2
    if manifest:
        kept: list[Path] = []
        skipped: list[str] = []
        for p in images:
            row = manifest.get(image_number(p))
            if row is not None:
                question = str(row.get("question") or "").strip()
                reference = str(row.get("reference_answer") or "").strip()
                if not question and not reference:
                    skipped.append(image_number(p))
                    continue
            kept.append(p)
        images = kept
        if skipped:
            print(f"跳过无题目图片 {', '.join(skipped)}：manifest 中 question 和参考答案均为空")
        if not images:
            print("所有选中的图片均因无题目被跳过，无需处理")
            return 0
    if done_ids:
        already = [image_number(p) for p in images if image_number(p) in done_ids]
        if already:
            print(f"resume: 跳过已完成 {', '.join(already)}")
        images = [p for p in images if image_number(p) not in done_ids]
        if not images:
            print("所有选中的图片均已在 resume 记录中完成，无需处理")
            return 0
    ids = [image_number(path) for path in images]
    if len(ids) != len(set(ids)):
        print("图片编号重复，无法安全关联模型结果", file=sys.stderr)
        return 2
    args.output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    jsonl_path = args.resume if args.resume is not None else args.output_dir / f"run_{stamp}.jsonl"
    print(f"平台: {model_info['platform']}")
    print(f"模型: {model_info['model_id']} / {model_info['model_version']}")
    print(f"增量记录: {jsonl_path}")
    for path in images:
        image_id = image_number(path)
        if manifest and image_id not in manifest:
            print(f"  警告: manifest 中没有编号 {image_id} 的记录，{path.name} 将不带场景说明处理")
        record = call_model(path, image_id, manifest.get(image_id, {}), api_key=api_key, base_url=base_url,
                            model=model, timeout=args.timeout, retries=args.retries, retry_delay=args.retry_delay,
                            confidence_threshold=args.confidence_threshold)
        with jsonl_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(asdict(record), ensure_ascii=False) + "\n")
        status = "PASS" if record.valid else "FAIL"
        print(f"[{status}] {record.image_id} {path.name} {record.elapsed_ms} ms")
        if record.parsed:
            print("  ", json.dumps(record.parsed, ensure_ascii=False))
        if record.validation_errors:
            print("  校验:", "; ".join(record.validation_errors))

    summary_records = [
        json.loads(line) for line in jsonl_path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    valid_count = sum(bool(record.get("valid")) for record in summary_records)
    out_json = args.output_dir / f"run_{stamp}.json"
    summary = {
        "run_at_utc": stamp,
        "model": model,
        "model_info": model_info,
        "endpoint": base_url.rstrip("/") + "/chat/completions",
        "manifest": str(manifest_path) if manifest_path.exists() else None,
        "jsonl": str(jsonl_path),
        "confidence_threshold": args.confidence_threshold,
        "image_count": len(summary_records),
        "valid_count": valid_count,
        "records": summary_records,
    }
    text = json.dumps(summary, ensure_ascii=False, indent=2)
    out_json.write_text(text, encoding="utf-8")
    (args.output_dir / "latest.json").write_text(text, encoding="utf-8")
    print(f"已保存: {out_json}")
    print(f"结构化校验: {valid_count}/{len(summary_records)} 通过")
    if args.resume is not None:
        print("（统计包含 resume 文件中的旧记录）")
    return 0 if valid_count == len(summary_records) else 1


if __name__ == "__main__":
    raise SystemExit(main())
