傅鏻颉的第二周离线回放
======================

环境
Python 3.10 或以上，仅使用标准库。默认回放无需联网、摄像头或小车。

从仓库根目录运行
cd core/week2
python run_pipeline.py --records records/latest.json --limit 4 --distances "03:1.5"
python test_exceptions.py

文件与证据
- run_pipeline.py：离线综合流程，包含距离冲突与停滞分支演示。
- main_loop.py：最小流程基线，供 test_exceptions.py 调用。
- capture_adapter.py、config.py：采集输出适配与回放配置。
- records/latest.json：五条历史模型结果，用于回放。
- logs/：重跑生成的本地日志。
- ../../docs/week2/integration/：接口说明。
- ../../experiments/results/week2/integration/：归档的验收记录、原始日志及截图。

结果口径
回放命令运行四轮。异常脚本验证 main_loop.py，覆盖一个正常对照和四类异常。距离、执行及到达状态均为模拟，回放使用程序时钟。03 号原始动作建议与回放执行动作存在差异，留待第三周人工核对。

实时取图、在线模型和正式控制模块需另做桌面联调。Word 附录复现的控制副本保存在原提交包中。
