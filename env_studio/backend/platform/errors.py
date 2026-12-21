"""领域异常：业务层和基础层只抛这些，HTTP 状态码的映射只在 main.py 注册一次。

路由里不抛 HTTPException，也不自己拼错误响应：失败时抛这里的异常（或普通的 ValueError），
  由 main.py 里的 exception_handler 统一变成 {"detail": "可读的原因"}。
StudioError 继承 ValueError，于是在没有登记状态码的地方也能被接住——普通函数的直接调用方、测试里的 assertRaises(ValueError) 都只需要认 ValueError。

每个子类对应一类情况，status 是它最终变成的 HTTP 状态码：

- StudioError（400）：请求本身不成立。
  例：助手对话的最后一条消息不是用户提问。
- NotFound（404）：按标识找不到对象。
  例：评测未注册、任务包不存在、题集不存在、批次不存在。
- Conflict（409）：与现有状态冲突。
  例：题集名称已被占用；已有批次在执行时又提交新批次。
- Invalid（422）：内容不满足约束。
  例：预览里没有可解释的公开题面；助手请求的推理强度不是 env_studio/opencode.json 里声明的档位。
- BadReply（502）：上游模型进程给了回复，但不可用，或者报告了运行错误。
  例：回答没有正常结束、返回的 JSON 不合要求、模型接口拒绝了请求。
- ModelUnavailable（503）：模型通道没有建立起来。
  例：项目模型配置读不出、缺少启动凭据、可执行文件缺失。
- ModelTimeout（504）：等模型回复超过了时限。
"""


class StudioError(ValueError):
    """领域异常的基类，对应 400。

    子类只需覆盖 status；消息原样成为响应里的 detail。
    """

    status = 400


class NotFound(StudioError):
    """要访问的对象不存在，或标识没有登记。"""
    status = 404


class Conflict(StudioError):
    """请求与已有状态冲突，用户需要先处理冲突再重试。"""
    status = 409


class Invalid(StudioError):
    """请求能解析，但内容不满足业务约束。"""
    status = 422


class BadReply(StudioError):
    """模型进程返回了，但回复不完整或格式不对，或者报告了运行错误；区别于通道不可用和超时。"""
    status = 502


class ModelUnavailable(StudioError):
    """模型通道不可用：配置、凭据或运行环境缺失，或模型进程启动失败。"""
    status = 503


class ModelTimeout(StudioError):
    """模型进程在时限内没有返回。"""
    status = 504


# 状态码到异常类的反查表。
# failure() 用它把一个已有的状态码换回具体的异常类型。
BY_STATUS = {cls.status: cls for cls in StudioError.__subclasses__()}


def failure(status, message):
    """按状态码构造对应的异常，消息换成 message。

    例：failure(503, '题面解释模型暂不可用。')
    返回 ModelUnavailable；504 返回 ModelTimeout；其余状态码没有专门的子类（例如 400，或将来新增而尚未登记的状态码），返回基类 StudioError。
    workspace/explanation.py 用它把 opencode/client.py 抛出的异常换成面向题面解读用户的说明，状态码保持不变。
    """
    return BY_STATUS.get(status, StudioError)(message)
