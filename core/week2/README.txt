傅鏻颉 · 第二周提交说明
==============================

一、内容
  code\                主程序与适配层
    config.py           全部阈值（重试上限 / 时效阈值 / 置信度 / 时长 / 冲突 / 停滞）
    run_pipeline.py     综合主程序：六状态 + 四类异常 + 冲突与停滞复核
    main_loop.py        最小主流程（F3 基线，单文件，便于对照）
    test_exceptions.py  四类异常验收（import 主程序，不复制逻辑）
    capture_adapter.py  采集输出适配（ok/error → status/reason_code）
  logs\                运行证据
    01_正常流程.jsonl         4 轮六状态
    02_冲突单次解除.jsonl     首次冲突 → 复采解除 → 执行
    03_冲突持续复核.jsonl     两次观察仍冲突 → 转人工
    04_连续停止判停滞.jsonl   连续 2 轮停止 → 判停滞
    05_四类异常验收表.csv     5 个用例的期望/实际/结论
    06_四类异常逐步日志.jsonl 每行一个状态，带 case 标记
    07_四类异常运行输出.txt   终端原始输出（UTF-8）
  docs\                接口说明 v1、验收记录、运行输出.png（截图）
  records\latest.json  模型侧 5 条真实输出（马一丁提供），用于离线回放


二、环境
  Python 3.9 及以上，仅标准库。实测 Python 3.14.7。
  不需要虚拟环境，不需要联网。


三、运行
从仓库根目录进入 core/week2。
python run_pipeline.py --records records/latest.json --limit 4 --distances "03:1.5"
python test_exceptions.py
验收证据见 experiments/results/week2/integration/。控制层 Word 附录复现副本留在原提交包内，正式联调使用 control/ 中的正式源文件。

四、口径声明（重要）
  1. 全部执行均为模拟：日志 execution_status 为 sim: 或 blocked，simulated=true。
  2. 距离为模拟值；采集时间为程序运行时刻（captured_at_source=loop_clock）。
  3. 到达状态为模拟值（arrival_state=simulated:False），停滞判定只证明分支存在。
  4. 真实摄像头、真实模型调用、实车动作均未验证，详见 docs\验收记录.docx 第五节。


五、尚未接入
  - 章佳卿：capture.py 需安装 opencv-python 且保存目录存在；本机未装，故仅完成适配层。
  - 马一丁：真实调用需 VISION_API_KEY；本包使用 records\latest.json 回放。
    正式交付应以他的源文件替换，并保留其原始版权。
