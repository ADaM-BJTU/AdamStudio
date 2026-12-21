"""校验清单参数、组装 Harbor 分支目录并运行产物验收。"""
import json
from pathlib import Path
import shutil


def assemble(directory, params, source, here, instruction, truth):
    """将每题生成的数据与评分代码组装成 Harbor 目录。

    调用前由每题准备 environment/inputs；tests/ 保留输入快照和参考答案，
    在 Agent 执行结束后由 Harbor 上传。原题断言以原样副本保存在 tests/native/。
    """
    directory = Path(directory)
    tests=directory/'tests';tests.mkdir()
    shutil.copytree(directory/'environment/inputs',tests/'inputs')
    # 容器评分文件沿用原名，方便对照已有分支。
    shutil.copyfile(here / 'verifier.py', tests / 'verifier.py')
    shutil.copyfile(here / 'reference_solution.py', tests / 'expected.py')
    shutil.copyfile(here / 'oracle.py', tests / 'oracle.py')
    shutil.copyfile(Path(__file__).with_name('verifier_entry.py'),tests/'scoring_entry.py')
    (tests/'expected.json').write_text(json.dumps(truth,ensure_ascii=False,indent=2))
    (tests/'selection.json').write_text(json.dumps(params))
    if params['mode']=='original':
        (tests/'native').mkdir()
        shutil.copyfile(source/'tests/test_outputs.py',tests/'native/test_outputs.py')
        # 原生日历测试优先比较相邻 inputs/，使用输入原文核对即可。
    (tests/'test.sh').write_text('#!/bin/sh\nset -eu\ncd /app\nexec python3 /tests/scoring_entry.py\n')
    shutil.copyfile(source/'task.toml',directory/'task.toml')
    (directory/'instruction.md').write_text(instruction)
    (directory/'environment/Dockerfile').write_text(
        (source/'environment/Dockerfile').read_text().split('COPY ')[0]+'WORKDIR /app\nCOPY inputs/ /app/\n')


def acceptance_cases(branch, params, make_reference, mutations):
    """用真实产物执行验收；正例和每一种负例都保留逐项结果。"""
    import importlib.util
    import tempfile
    branch=Path(branch)
    spec=importlib.util.spec_from_file_location('package_accept_verifier',branch/'tests/verifier.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    checks=[]
    with tempfile.TemporaryDirectory() as temporary:
        root=Path(temporary);app=root/'app';app.mkdir()
        inputs=branch/'environment/inputs'
        make_reference(inputs,app,params)
        scored=module.evaluate(app,branch/'tests',inputs)
        checks.append({'name':'reference_passes','passed':all(c['status']=='passed' for c in scored),'details':scored})
        if params['mode']=='original':
            # 保留原生断言，仅在验收副本中把运行路径映射到临时提交目录。
            shutil.copytree(inputs,app,dirs_exist_ok=True)
            text=(branch/'tests/native/test_outputs.py').read_text().replace('/app/',str(app)+'/')
            text=text.replace('Path("/app")', 'Path('+repr(str(app))+')')
            scope={'__file__':str(branch/'tests/native/test_outputs.py')}
            exec(compile(text,'native_tests.py','exec'),scope)
            for name,fn in scope.items():
                if name.startswith('test_') and callable(fn):
                    try:fn();checks.append({'name':'native/'+name,'passed':True})
                    except Exception as exc:checks.append({'name':'native/'+name,'passed':False,'message':str(exc)})
        for name,mutate in mutations.items():
            make_reference(inputs,app,params)
            mutate(app,branch/'tests')
            result=module.evaluate(app,branch/'tests',inputs)
            checks.append({'name':name+'_rejected','passed':any(c['status']=='failed' for c in result),'details':result})
    return {'passed':all(c['passed'] for c in checks),'checks':checks,'method':'reference artifacts + negative cases','scoring_goal':params['goal']}
