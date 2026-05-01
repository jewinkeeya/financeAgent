"""PCG 设置管理常量。

本模块把维护页专用的校验白名单、默认值与错误文案集中管理，避免 router / service /
validation 层散落同一批魔法值，后续如果要放宽或收紧页面维护口径，只需要改这一处。
"""

from __future__ import annotations

PCG_BALANCE_DIRECTIONS: tuple[str, ...] = ("DEBIT", "CREDIT", "MIXED")
PCG_DEFAULT_ACCOUNTING_STANDARD = "PCG_2026"
PCG_DEFAULT_CHART_VERSION = "2026.01"
PCG_DEFAULT_INDUSTRY_SCOPE: tuple[str, ...] = ("generic",)
PCG_CODE_MAX_LENGTH = 16
PCG_ICON_MAX_LENGTH = 32
PCG_COLOR_MAX_LENGTH = 32
