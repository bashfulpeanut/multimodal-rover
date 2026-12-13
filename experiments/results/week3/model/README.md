# 第三周模型接口交付与验收

马一丁，2026 年 12 月 13 日。基线 13c8c89，开发起点 bea644c，已包含摄像头输出目录 PR #6。样图与回放均在电脑完成。尚未启动摄像头，三轮新图验收为 0/3。实车、人工签字和多人联调均未完成。

## 本次验证

| 步骤 | 实际结果 | 证据 |
| --- | --- | --- |
| 1　核对单图请求 | 单图接口请求的 JPEG 与仓库样图逐字节相同，共 61,308 字节。编号 sample_capture，HTTP 200，850 ms | [请求核对与原文](sample_online.json)，提交 87c4709 |
| 2　从根入口调用 | 同一张 [仓库样图](../../../../camera/sample_capture.jpg) 再次在线调用，HTTP 200，884 ms。模型看到天花板和窗户，无法观察地面，建议停止。模拟运动 0 次，模拟停车成功 | [完整轮次](sample.jsonl) |
| 3　回放历史回答 | 从 11 月 22 日记录取 01、02、03。最终动作依次为左转、停止、停止。运动接口调用 1、0、0 次，每轮模拟停车均成功 | [三轮历史回放](replay.jsonl) |
| 4　复跑原测试 | 单元 15/15，异常 13/13，策略 7/7。实车模式参数被拒绝 | [运行输出](baseline.json)、[异常明细](legacy_exceptions.json)、[策略明细](legacy_policy.json) |
| 5　入口故障注入 | 48/48 通过。以固定输入替换采集和网络，执行实际解析、共用规则、主程序轮次函数和模拟控制 | [用例、预期、实际、运动计数及暂停状态](regression.json) |
| 6　整理旧图 | 复用 11 月 26 日末轮五图及 03 的另外两次历史回答。06 不参与测试。原图采集时间未记录 | [马一丁、章佳卿共用核对表](../../../../docs/week3/五图人工核对表.docx) |

第 2 至 5 步对应代码提交 0672b7d。两次请求均使用 DeepSeek 的 deepseek-flash，固定版本未知。样图路径已转换为仓库相对路径，模拟异常日志仅保留临时文件名。三轮历史回放保留旧路径，以 model/ 为基准，采集时间缺失为 null，在线尝试数为 0。样图与历史图均不计入新图轮次。

## 复现

以下 PowerShell 命令在仓库根目录运行。实测独立 .venv 为 Python 3.10.22，pip 26.3.1。回放和在线样图仅用标准库。仅采集需要 OpenCV，版本见 [依赖文件](../../../../model/requirements-week3.txt)。

```powershell
py -3.10 -m venv .venv
$py = (Resolve-Path .venv/Scripts/python.exe).Path
& $py --version
& $py -m pip --version
& $py main.py
& $py -m unittest discover -s model -v
& $py model/验收测试.py
& $py model/新增策略测试.py
& $py -m model.week3_checks "local_runs/regression-$(Get-Date -Format yyyyMMddHHmmss).json"
```

本机已有 .venv 时跳过创建。依赖检查可用 `& $py -m pip check`。默认启动只在 local_runs 下生成独立批次。回放不需要密钥、摄像头或车辆。

在线验证前，把有效的 DeepSeek 密钥设为本机环境变量 VISION_API_KEY。示例配置只存变量名。为避免把密钥写入命令历史，可运行下列命令。

```powershell
$env:VISION_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'DeepSeek API key' -AsSecureString)).Password
& $py main.py --sample-online
```

## 新图联调交接

仅在测试场景就绪后执行下列两条命令。第二条开启电脑摄像头，向 DeepSeek 发送三轮新图。每轮重新调用 capture_image，文件和日志默认保留在本机 local_runs 的同一批次，不自动提交。发生异常会提前退出。解决故障后需显式重启，重新拍照。

```powershell
& $py -m pip install -r model/requirements-week3.txt
& $py main.py --camera --backend sim --config model/week3.example.json
```

1. 章佳卿与马一丁共用一份五图表。请按画面左右填写意见、日期、核对人。无法确认时写“信息不足”。
2. 傅鏻颉可从 [main.py](../../../../main.py) 的 Desktop.online 接入 [call_model](../../../../model/vision_action_checker.py)。传入本轮 Path(image_path)、image_id 和空元数据，retries=1。主程序统一计数，最多 2 次。仅网络瞬态故障、429 和服务端错误可重试，401 等直接失败。
3. 读取 RunRecord 的 valid、error、elapsed_ms、raw_response、parsed。parsed.action 为模型原始建议，parsed.program_action 和 execution_allowed 为规则结果。若解析失败，parsed 可以为空。入口统一调用 [gate](../../../../model/simulate_pipeline.py)，任何无效结果都停止。校验通过只代表满足字段与规则约束。通路判断由两人另行核对。
4. 逐轮对照 capture、attempts、decision、final_action、motion_calls、stop_ok 和 paused。校验图片编号、路径、哈希和原始带时区时间。stop_ok 只表示模拟软件停车返回成功。physical_stop_verified 为 null。若三轮新图全停止，用回归表中“前进对照”单独演示模拟运动和停车。
5. [配置](../../../../model/week3.example.json) 保持阈值 0.60、动作 0.5 秒、网络超时 10 秒。有效期试设 8 秒，参考样图 0.850 秒、0.884 秒及旧图 03 的 7.744 秒。新图在请求前、响应后及执行前均会检查时间，未来和过期直接停止。新图联调后需再核对该值。历史回放和固定样图不生成采集时间。

## 规则与案例

前进需前方明确无障碍。转向需前方受阻、目标侧开阔、另一侧明确不可通行，且建议方向与观察一致。停止、无法判断、显式禁止、缺少必需观察、无效置信度或矛盾理由均不放行。置信度只接受 0 至 1 的有限数，排除布尔值。它是模型自评，不能换算为正确率。中文理由检查使用关键词，仍可能误拦或漏判。

03 号图在 11 月 22 日的回答为前方无障碍、左侧不开阔、右侧开阔，建议右转。旧程序改成前进。本周共用规则发现动作冲突，最终停止。11 月 26 日末轮则建议左转，但右侧未知，同样被拦截。两个批次不能混为一次判断。

模拟超时连试两次后暂停，鉴权失败只请求一次。对超时、运动异常、停车失败和中断，撤除故障再触发一轮，均无新增运动。入口只支持 sim。此分支的根入口供团队联调，尚未与傅鏻颉共同确认。
