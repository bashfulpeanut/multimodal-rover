# 视觉语言模型调用与输出检查

## 目标

对场景图片逐张调用同一个支持图片输入的视觉模型，让模型只返回一个结构化动作：`停止`、`前进`、`左转`、`右转`。程序检查 JSON 是否完整、动作是否在枚举中，以及“无法判断时必须停止”的安全规则。

## 输入素材

`vision_assets/场景图片与说明/` 来自补充的压缩包，包含 6 张 JPG。`scene_manifest.json` 只作为本地人工核对资料，不会把场景说明、参考答案或人工评价发送给模型。主测试使用 01–05 五张低视角图；06 场地全景单独运行并标注用途。

## 配置

程序不把密钥写进代码。默认读取已有的 `ANTHROPIC_AUTH_TOKEN`，也可以显式设置：

```powershell
$env:VISION_API_KEY = "你的密钥"
$env:VISION_BASE_URL = "https://api.deepseek.com"
$env:VISION_MODEL = "deepseek-flash"
```

`deepseek-flash` 支持图片输入。调用使用 OpenAI 兼容的 `/chat/completions` 接口并关闭思考模式；提示词要求只返回 JSON，程序随后本地严格解析和校验字段。这样即使服务端返回占位对象或非 JSON 文本，也会被记录为失败，不会被误当成有效动作。

## 运行

```powershell
python vision_action_checker.py --input-dir "vision_assets/场景图片与说明" --image-ids 01,02,03,04,05 --manifest "vision_assets/场景图片与说明/scene_manifest.json"
```

每张图片只发送图片、统一任务和图片编号，打印图片编号、原始模型 JSON、耗时和校验状态；完整记录写入 `vision_run/latest.json`，包括本地核对元数据、提示词、模型标识、原始回答、解析结果、用时、token usage 和失败状态。

运行开始时还会请求服务端 `/models` 目录，保存平台、模型 ID、模型名称/版本和输入模态。若目录不可访问，版本写为“未知”，不会根据图片文件名或模型别名推断。

解析规则是严格 JSON，仅允许外层 Markdown JSON 代码围栏；不会从普通说明文字中截取 JSON。`test_vision_action_checker.py` 提供可重复的本地契约测试，`simulate_pipeline.py` 演示只有 `valid=true` 的结果才进入模拟执行门。

模型输出现在先包含 `front_obstacle`、`left_open`、`right_open` 和 `confidence`，再给出模型建议 `action`。程序使用 `--confidence-threshold`（默认 0.60）和确定性策略计算 `program_action`；主程序只读取 `program_action`，不会直接采用模型的 `action`。置信度不足、cannot_judge=true 或关键方向为 null 时，`execution_allowed` 为 false，动作保持停止。

最新记录中的后续流程保留为三个待核实接口：摄像头如何获取图像、模型怎样用 API 调用、小车怎样接受电脑指令。模型输出之后仍要检查字段、限制动作，异常时停止；这些是后续接入小车前的设计要求。

## 结果判定

程序把以下情况判为失败：缺字段、JSON 无法解析、动作不在四个枚举值内、`cannot_judge` 不是布尔值、无法判断却没有选择停止、HTTP 错误或超时。模型输出永远保留在 `raw_response` 中，便于人工复核。
