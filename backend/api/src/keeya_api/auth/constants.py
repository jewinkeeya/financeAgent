"""Auth real-flow 相关常量。

本模块集中维护邀请、激活、登录挑战和会话链路中使用的固定值，
避免在 service / repository / router 中散落魔法值，便于统一调整
超时时间、状态集合和 ID 前缀。
"""

from __future__ import annotations

from datetime import timedelta

# 邀请链路默认值与状态集合。
DEFAULT_INVITATION_DELIVERY_MODE = "magic_link"
# 首次激活邀请仍然只有 pending 可被 resolve/complete；
# 但激活成功后不再删行，而是把记录推进到 activated 并回填 company_id，
# 这样平台后续可以直接基于 invitation 表做邀请转化与生命周期统计。
INVITATION_ACTIVE_STATUSES = ("pending",)
INVITATION_TERMINAL_STATUSES = ("expired", "activated")

# 登录挑战状态机配置。
LOGIN_CHALLENGE_ACTIVE_STATUS = "issued"
LOGIN_CHALLENGE_TERMINAL_STATUSES = (
    "consumed",
    "expired",
    "superseded",
    "attempts_exhausted",
)

# 时效与重试上限配置。
INVITATION_TTL = timedelta(days=7)
LOGIN_CHALLENGE_TTL = timedelta(minutes=10)
# 中文注释：产品要求当前登录 session 至少维持 7 天，activation complete 与
# login challenge verify 都通过这一个共享常量计算 `sessions.expires_at`。
# 统一只在这里调整，避免不同签发入口出现 12 小时/7 天并存的漂移语义。
SESSION_TTL = timedelta(days=7)
LOGIN_CHALLENGE_MAX_ATTEMPTS = 5
LOGIN_CHALLENGE_COOLDOWN_SECONDS_BY_DELIVERY_COUNT = (60, 120, 300, 600)

# Session ID 采用“命名空间:随机串”的格式，前缀用于兼容现有 auth 解析逻辑。
SESSION_ID_PREFIX = "web:desktop"
