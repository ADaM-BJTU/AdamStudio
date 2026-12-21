"""分支生命周期核心组件：TaskPackage、BranchService 与原生运行记录。

core 是跨评测共用的一层，不含评测名与框架名。
这里导出 branch_service.BranchService（分支的校验、原子创建、干净重建、删除、验收落盘）、task_package.TaskPackage（单题基类）和 runs 里的 create_run / finish / status / submit（运行记录的读写）。
各评测的适配器继承或组合它们，见 env_interface.adapters。

同目录另外三个模块不在这里导出，按需从子模块导入：layout.py 定 output/ 的目录布局，traces.py 按声明的布局索引原生试次的轨迹，solver.py 给出项目默认的求解模型。
"""
from .branch_service import BranchService
from .runs import create_run, finish, status, submit
from .task_package import TaskPackage

__all__ = ["BranchService", "TaskPackage", "create_run", "finish", "status", "submit"]
