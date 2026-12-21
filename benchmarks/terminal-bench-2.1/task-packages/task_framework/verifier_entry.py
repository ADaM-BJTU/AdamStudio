"""复制到分支 tests/ 的独立评分入口，由容器的 Python 执行。"""
import json
from pathlib import Path
import runpy
import time
from verifier import evaluate

tests=Path(__file__).parent
out=Path('/logs/verifier');out.mkdir(parents=True,exist_ok=True)
started=time.time()
audit=evaluate(Path('/app'),tests,Path('/app'))
(out/'audit.json').write_text(json.dumps(audit,ensure_ascii=False,indent=2))
params=json.loads((tests/'selection.json').read_text())
if params['mode']=='original':
    # 原始 test_* 函数保持原样；native/ 相邻的 inputs/ 提供原生测试的输入快照。
    namespace=runpy.run_path(str(tests/'native/test_outputs.py'))
    checks=[]
    for name,fn in namespace.items():
        if name.startswith('test_') and callable(fn):
            try:fn();checks.append({'name':name,'status':'passed'})
            except Exception as exc:checks.append({'name':name,'status':'failed','message':str(exc)[:1500]})
    version='native-v1/'+params['goal']
else:
    checks=audit;version='generated-v1/'+params['goal']
passed=sum(c['status']=='passed' for c in checks)
summary={'tests':len(checks),'passed':passed,'failed':len(checks)-passed,'skipped':0,'pending':0,'other':0,'start':started,'stop':time.time()}
report={'results':{'tool':{'name':'task-package-verifier','version':version},'summary':summary,'tests':checks}}
(out/'ctrf.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
(out/'reward.txt').write_text('1\n' if checks and passed==len(checks) else '0\n')
(out/'setup-status.json').write_text('{"status":"ready","stage":"tests"}\n')
print(json.dumps(report,ensure_ascii=False,indent=2))
