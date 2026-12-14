import io,json,tempfile,urllib.error
from pathlib import Path
from unittest.mock import patch
from dataclasses import asdict
from vision_action_checker import call_model
from simulate_pipeline import gate

base={"image_id":"CAM_001","front_obstacle":False,"left_open":None,"right_open":None,"confidence":0.9,"action":"前进","cannot_judge":False,"reason":"前方没有障碍，可以前进"}
cases=[("正常",base,True),("缺字段",{k:v for k,v in base.items() if k!="reason"},False),("非法动作",dict(base,action="加速"),False),("错误类型",dict(base,action=[]),False),("编号不匹配",dict(base,image_id="02"),False),("无法判断却运动",dict(base,cannot_judge=True),False),("不确定通路",dict(base,reason="前方无明显障碍，但通路无法确认，应停止"),False),("右侧堵住",dict(base,action="右转",reason="右侧被障碍堵住，不能右转"),False),("看不清",dict(base,reason="看不清前面的道路"),False),("非JSON","乱码",False),("额外文字","说明 {}",False),("HTTP500","HTTP500",False),("超时","TIMEOUT",False)]
results=[]
with tempfile.TemporaryDirectory() as t:
    path=Path(t)/"test.jpg";path.write_bytes((Path(__file__).resolve().parents[1]/"camera/sample_capture.jpg").read_bytes())
    for name,val,expected in cases:
        response=io.BytesIO(json.dumps({"choices":[{"message":{"content":val if isinstance(val,str) else json.dumps(val,ensure_ascii=False)},"finish_reason":"stop"}]}).encode()); response.status=200
        kwargs={"return_value":response}
        if val=="HTTP500": kwargs={"side_effect":urllib.error.HTTPError("http://mock",500,"mock",{},io.BytesIO(b"mock failure"))}
        elif val=="TIMEOUT":kwargs={"side_effect":TimeoutError("mock timeout")}
        with patch("urllib.request.urlopen",**kwargs):r=call_model(path,"CAM_001",{},api_key="mock",base_url="http://mock",model="mock",timeout=1,retries=1)
        decision=gate(asdict(r))
        passed=r.valid==expected and decision["action"]==("前进" if expected else "停止")
        results.append({"name":name,"mode":"模拟","input":val,"expected_valid":expected,"actual":asdict(r),"decision":decision,"passed":passed})
from datetime import datetime
out = Path("local_runs") / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
out.mkdir(parents=True)
(out / "异常测试结果.json").write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding="utf-8")
print(f"{sum(x['passed'] for x in results)}/{len(results)}")
assert all(x['passed'] for x in results)
