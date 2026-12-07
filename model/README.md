# 视觉模型调用与动作检查

负责人：马一丁。按《2.docx》修订，沿用仓库已有 model/ 目录。只做静态图片模型调用和软件模拟，未接入小车执行器。

## 运行

Python 3.10+，仅依赖标准库。在仓库 model/ 目录运行。密钥通过 VISION_API_KEY 环境变量设置；兼容读取已有 ANTHROPIC_AUTH_TOKEN，但必须确保它是当前 DeepSeek 服务的密钥。不要提交真实配置。

```powershell
$env:VISION_BASE_URL = "https://api.deepseek.com"
$env:VISION_MODEL = "deepseek-flash"
python vision_action_checker.py --input-dir "vision_assets/场景图片与说明" --manifest "vision_assets/场景图片与说明/scene_manifest.json" --image-ids 01,02,03,04,05 --output-dir "records/新批次/live"
python simulate_pipeline.py --input "records/新批次/live/latest.json" --output "records/新批次/主程序串联日志.json"
python -m unittest -v test_vision_action_checker.py
python 验收测试.py
python 新增策略测试.py
```

`验收测试.py` 和 `新增策略测试.py` 为模拟测试，当前写入 records/20261126；重跑需改为新批次目录以保留证据。真实调用保存 JSONL、原始响应、提示词、解析结果、HTTP状态、耗时及模型目录返回值。`--retries` 当前表示最大尝试次数（至少1次）；改配置后请新建批次，不用旧记录断点续跑。

## 动作规则

模型原始 action 保留；program_action 是程序最终建议。模型停止始终停止；模型动作与规则候选冲突时停止并记录 conflict_reason；缺字段、格式错误、超时、HTTP错误均阻止运动。阈值保持0.60，自评置信度不是正确率或安全概率。

| 动作 | 必需观察 | 允许运动的条件 |
| --- | --- | --- |
| 前进 | front_obstacle | false，且模型也建议前进 |
| 左转 | front_obstacle、left_open、right_open | true、true、false，且模型建议左转 |
| 右转 | front_obstacle、left_open、right_open | true、false、true，且模型建议右转 |
| 停止 | 不依赖观察字段 | 始终保留停止 |

必需观察为null时校验拒绝运动。cannot_judge=true或置信度不足也停止。模拟执行门重新校验原始字段，旧 program_action/execution_allowed 不能绕过新规则。程序没有独立传感器验证；通过校验不等于场景正确。理由关键词校验仍是有限启发式，可能误拦侧方障碍描述。

## 交付与状态

- 源码：vision_action_checker.py；模拟主程序：simulate_pipeline.py；测试脚本共3份。
- 图片01–05与 scene_manifest.json：vision_assets/场景图片与说明/。06仅全景参考，程序排除，不参与统计。
- 最新真实API输出：records/20261126/final_live/；初次复跑：records/20261126/live/；历史资料：records/20261122/。
- 本轮核对表、策略测试、异常测试、单元测试日志、模拟接口日志与批次元数据：records/20261126/。
- 模型ID由配置记录，名称由/models返回；无明确version字段则版本为“未知”。历史记录中用名称冒充版本的写法已纠正于本轮，旧原始记录不覆盖。
- 本轮图像核对为AI辅助初核，真人核对待完成；03前方区域有争议，不能把历史参考回答当真值。
- 傅鏻颉的[第二周离线回放](../core/week2/README.txt) 使用历史输出。真实新图与在线调用的综合联调、人工核对和实车测试待完成。少量开发测试不构成总体准确率结论。

## 单图接口与后续对接

```python
from pathlib import Path
from dataclasses import asdict
from vision_action_checker import call_model
from simulate_pipeline import gate
record = call_model(Path("image.jpg"), "CAM_001", {}, api_key=api_key,
                    base_url=base_url, model=model, timeout=90,
                    retries=1, task="观察近处通路并建议动作")
decision = gate(asdict(record), threshold=0.60)
```

调用方先检查文件存在、等待模型时停车，保存asdict(record)以保留原始回答。本接口接受本地图片路径，不直接驱动车辆。接入实时图片前需双方约定image_id、captured_at_utc、expires_at_utc及最大延迟，由主程序拒绝编号不匹配和过期结果；当前未实现实时有效期门禁，不应直接用于实车。联调后补充真实调用与对应图片编号的记录。
