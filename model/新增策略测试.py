import json
from pathlib import Path
from vision_action_checker import derive_program_action
from simulate_pipeline import gate
base=dict(image_id="03",front_obstacle=False,left_open=False,right_open=True,confidence=0.9,action="前进",cannot_judge=False,reason="近处中央开阔")
cases=[("模型停止优先",dict(base,action="停止"),"停止"),("03动作冲突",dict(base,action="右转"),"停止"),("前方未知",dict(base,front_obstacle=None),"停止"),("转向另一侧未知",dict(base,action="右转",front_obstacle=True,left_open=None),"停止"),("转向目标侧未知",dict(base,action="右转",front_obstacle=True,right_open=None),"停止"),("合法前进",base,"前进"),("合法右转",dict(base,action="右转",front_obstacle=True),"右转")]
rows=[]
for name,inp,expected in cases:
 actual=derive_program_action(inp)
 decision=gate(dict(image_id=inp["image_id"],valid=True,parsed=dict(inp,program_action="前进" if expected=="停止" else expected,execution_allowed=True)))
 rows.append(dict(name=name,mode="软件模拟",input=inp,expected_action=expected,expected_execution_allowed=expected!="停止",actual=actual,gate_actual=decision,passed=actual["program_action"]==expected and actual["execution_allowed"]==(expected!="停止") and decision["action"]==expected))
from datetime import datetime
out=Path("local_runs") / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
out.mkdir(parents=True)
(out/"新增策略测试结果.json").write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding="utf-8")
assert all(x["passed"] for x in rows)
print(f"{len(rows)}/{len(rows)}")
