"""Settings 模块共享异常定义。"""

from __future__ import annotations


class SettingsFlowError(RuntimeError):
    """携带 HTTP 语义的设置域异常。"""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
