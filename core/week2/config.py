# -*- coding: utf-8 -*-
"""本周配置项 —— 数值仅用于演示，不代表最终参数。

改这里就能调行为，不需要动主流程代码。
"""

# 模型调用失败后的重试次数（不含第一次尝试）。演示值 1，即最多试 2 次。
RETRY_MAX = 1

# 图像时效阈值（秒）。采集时间到当前时间超过这个值，判为“图像过期”。
STALE_S = 2.0

# 置信度阈值。低于它一律转停止，与模型侧 0.60 保持一致。
CONF_MIN = 0.60

# 单次运动执行硬上限（秒），与谭圣喆 MAX_DURATION_S 一致。
MAX_DURATION_S = 3.0

# 四动作与执行映射
ACTIONS = ("停止", "前进", "左转", "右转")
TO_CONTROL = {"前进": "forward", "左转": "left", "右转": "right"}

# 异常原因码，写进日志 exception 字段
EX_TIMEOUT = "timeout"
EX_STALE = "stale_image"
EX_BAD_ACTION = "invalid_action"
EX_BAD_DISTANCE = "invalid_distance"
EX_UNPARSED = "unparsed"

# ---- 复核分支（必须完成第 4 项） ----
# 距离冲突判据：模型说“前方无障碍”，但距离小于这个值，视为冲突
DISTANCE_NEAR_M = 0.5

# 到达状态：本周没有到达判定模块，用模拟值占位，日志必须标 simulated
ARRIVED_SIMULATED = False

# 连续停止多少轮判“停滞”（必须是连续，单轮不算）
STAGNATION_N = 2
