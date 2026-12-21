#!/usr/bin/env python3
"""统一前端与 HTTP 接口服务，默认通过服务器回环地址及 SSH 转发访问。

GET 查询任务包、分支、运行和轨迹；POST 预览、创建、验收及提交评测。
业务操作统一通过 TaskPackageService，页面资源来自 web/。
"""
import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from task_framework.paths import ROOT
from task_framework.task_package_service import api
from tools.records import identifier


class Handler(BaseHTTPRequestHandler):
    """把 HTTP 请求转换为公共接口参数，响应 JSON 或已登记的文件内容。"""
    def send(self, data, code=200, content_type='application/json; charset=utf-8'):
        """编码响应并设置长度；no-store 让进度轮询获取最新记录。"""
        body=json.dumps(data, ensure_ascii=False).encode() if content_type.startswith('application/json') else data
        self.send_response(code);self.send_header('Content-Type',content_type)
        self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store')
        self.end_headers();self.wfile.write(body)

    def do_GET(self):
        """处理只读查询：任务声明、运行快照、字节游标轨迹及产物下载。"""
        try:
            url=urlsplit(self.path);path=url.path;query=parse_qs(url.query)
            if path=='/api/packages':return self.send(api.packages())
            if path.startswith('/api/packages/'):return self.send(api.describe(path.rsplit('/',1)[1]))
            if path=='/api/options':return self.send(api.runtime_options())
            if path=='/api/branches':
                # 分支元数据与验收报告分别存储，此处合并以显示启动按钮状态。
                records=api.branch_records()
                for record in records:
                    record['acceptance']=api.acceptance_report(record['branch_id'])
                return self.send(records)
            if path=='/api/runs':return self.send(api.runs())
            if path.startswith('/api/runs/'):
                parts=path.split('/');run_id=identifier(parts[3])
                if len(parts)==4:
                    # trial 是一次实际尝试；一个 run 可包含多次重复评测。
                    data=api.get_run(run_id)
                    data['trials']=api.trial_names(run_id)
                    data['files']=api.run_files(run_id)
                    return self.send(data)
                if parts[4]=='stream':
                    # offset 是上次响应返回的字节位置；trial 指定查看哪次尝试。
                    return self.send(api.read_stream(run_id,query.get('kind',['events'])[0],
                        query.get('trial',[None])[0],int(query.get('offset',['0'])[0])))
                if parts[4]=='file':
                    p=api.run_file(run_id,query.get('name',[''])[0])
                    return self.send(p.read_bytes(),content_type='application/octet-stream')
            # 静态资源由明确的路由表提供。
            assets={'/':'index.html','/app.js':'app.js','/style.css':'style.css','/package-controls.css':'package-controls.css'}
            if path not in assets:return self.send({'error':'页面不存在'},404)
            p=ROOT/'web'/assets[path]
            return self.send(p.read_bytes(),content_type=(mimetypes.guess_type(p.name)[0] or 'text/plain')+'; charset=utf-8')
        except (ValueError,KeyError,FileNotFoundError) as exc:self.send({'error':str(exc)},400)
        except Exception as exc:
            import traceback;traceback.print_exc();self.send({'error':str(exc)},500)

    def do_POST(self):
        """处理 JSON 操作请求。

        /api/branches: {task_id, selection, name?, experiment?, parent_branch_id?} → 201。
        /api/acceptance: {branch_id} → 验收报告；/api/runs: {branch_id, config} → 202。
        参数错误返回 400 和 error 文本，执行异常返回 500。
        """
        try:
            # 页面使用同源 JSON 请求，CLI 可直接提交 JSON；模型凭据由服务进程环境提供。
            origin=self.headers.get('Origin')
            if origin and urlsplit(origin).netloc!=self.headers.get('Host'):raise ValueError('请从当前页面提交请求')
            if not self.headers.get('Content-Type','').startswith('application/json'):raise ValueError('请使用 JSON 请求')
            data=json.loads(self.rfile.read(int(self.headers.get('Content-Length',0))))
            path=urlsplit(self.path).path
            if path=='/api/preview':return self.send(api.preview(data['task_id'],data.get('selection')))
            if path=='/api/branches':return self.send(api.materialize(data['task_id'],data.get('selection'),data.get('name'),data.get('experiment'),data.get('parent_branch_id')),201)
            if path=='/api/acceptance':return self.send(api.acceptance(data['branch_id']))
            if path=='/api/runs':return self.send(api.run(data['branch_id'],data.get('config')),202)
            self.send({'error':'接口不存在'},404)
        except (ValueError,KeyError,FileExistsError,FileNotFoundError) as exc:self.send({'error':str(exc)},400)
        except Exception as exc:
            import traceback;traceback.print_exc();self.send({'error':str(exc)},500)


def serve(host, port):
    """由 env_interface serve 启动任务实验室。"""
    with ThreadingHTTPServer((host, port), Handler) as server:
        print(f"Task packages: http://{host}:{server.server_port}", flush=True)
        server.serve_forever()
