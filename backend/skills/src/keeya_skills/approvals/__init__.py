"""
审批 Skill 的导出入口。

这个文件只做一件事：把 `functions.py` 里注册好的函数表导出给运行时。
可类比 Java 里的“模块门面（Facade）”或 Spring 配置类的对外暴露点，本身不承载业务逻辑。
"""

from keeya_skills.approvals.functions import FUNCTIONS
from keeya_skills.approvals.schemas import TOOL_SCHEMAS

__all__ = ["FUNCTIONS", "TOOL_SCHEMAS"]
