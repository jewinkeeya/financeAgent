from pydantic import BaseModel, ConfigDict


class StrictContractModel(BaseModel):
    """严格模式的契约基类。

    `StrictContractModel` 是所有“技术数据契约（Data Contract）”的统一基类。
    `extra=\"forbid\"` 表示调用方不能传未声明字段，避免接口在跨服务调用时出现
    “字段漂移/静默吞字段”的兼容性问题。
    """

    model_config = ConfigDict(extra="forbid")
