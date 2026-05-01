from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import Response

from keeya_api.infra.local_demo_database import ensure_local_demo_database_ready
from keeya_api.infra.sql_debug_logging import (
    reset_sql_debug_request_context,
    set_sql_debug_request_context,
)
from keeya_api.routers.analysis import router as analysis_router
from keeya_api.routers.approvals import router as approvals_router
from keeya_api.routers.auth import router as auth_router
from keeya_api.routers.bank_statement import router as bank_statement_router
from keeya_api.routers.batch_attachment import router as batch_attachment_router
from keeya_api.routers.classification import router as classification_router
from keeya_api.routers.copilotkit import router as copilotkit_router
from keeya_api.routers.dashboard import router as dashboard_router
from keeya_api.routers.debug_transactions import router as debug_transactions_router
from keeya_api.routers.export_prepare import router as export_prepare_router
from keeya_api.routers.health import router as health_router
from keeya_api.routers.invoices import router as invoices_router
from keeya_api.routers.memory import router as memory_router
from keeya_api.routers.metrics import router as metrics_router
from keeya_api.routers.ocr import router as ocr_router
from keeya_api.routers.posting import router as posting_router
from keeya_api.routers.reporting import router as reporting_router
from keeya_api.routers.settings import router as settings_router
from keeya_api.routers.source_files import router as source_files_router
from keeya_api.routers.tasks import router as tasks_router
from keeya_api.routers.teams_bot import router as teams_bot_router
from keeya_api.routers.telemetry import router as telemetry_router

REQUEST_ID_HEADER = "X-Request-Id"


@asynccontextmanager
async def app_lifespan(_: FastAPI) -> AsyncIterator[None]:
    # 默认本地 SQLite 若还是空库，`/login` 里的登录挑战会在第一次查询
    # `users` 表时直接抛 500。这里仅在“未显式配置数据库”的默认 demo 场景
    # 自动补齐 schema 和最小 auth 数据，避免影响外部 PostgreSQL / 自定义 SQLite。
    ensure_local_demo_database_ready()
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="Keeya API", version="0.1.0", lifespan=app_lifespan)

    @app.middleware("http")
    async def bind_sql_debug_request_context(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        """为当前 HTTP 请求绑定 SQL debug 日志归因信息。"""

        request_id = _resolve_request_id(request.headers.get(REQUEST_ID_HEADER))
        token = set_sql_debug_request_context(
            request_id=request_id,
            path=request.url.path,
        )
        try:
            response = await call_next(request)
        finally:
            # AI 编辑注释：SQLAlchemy 的事件监听器是全局挂在 engine 上的；
            # 每个请求结束后必须 reset contextvar，避免并发/复用线程时 SQL 日志串到别的请求。
            reset_sql_debug_request_context(token)
        response.headers.setdefault(REQUEST_ID_HEADER, request_id)
        return response

    app.include_router(analysis_router)
    app.include_router(approvals_router)
    app.include_router(batch_attachment_router)
    app.include_router(bank_statement_router)
    app.include_router(auth_router)
    app.include_router(classification_router)
    # CopilotKit runtime 只补协议层与安全回复闭环，不在这里声明
    # 任何“业务已经执行成功”的语义；真正财务真相仍由正式应用服务与 checker 产出。
    app.include_router(copilotkit_router)
    # Unified dashboard gate 是只读发布状态聚合，不在 app bootstrap 中执行
    # 财务计算，也不把 Dashboard UI 状态写回任何业务真相源。
    app.include_router(dashboard_router)
    # debug transaction pipeline 只服务联调/回归入口，仍复用正式分类/对账/posting service；
    # 在这里注册路由不代表新增了第二套财务真相写入链路。
    app.include_router(debug_transactions_router)
    app.include_router(export_prepare_router)
    app.include_router(health_router)
    app.include_router(invoices_router)
    app.include_router(memory_router)
    # metrics router 只暴露只读聚合 API；真实口径在 application/store，
    # 这里仅完成 FastAPI 挂载，不把 Dashboard 计算逻辑塞进 app bootstrap。
    app.include_router(metrics_router)
    app.include_router(ocr_router)
    app.include_router(posting_router)
    app.include_router(reporting_router)
    app.include_router(settings_router)
    app.include_router(tasks_router)
    # Teams Bot webhook 只承接 Bot Connector 活动与最小回复，不在这里编排
    # 复杂审批/OCR 业务；后续 richer card/action 仍继续下沉到 teams-bot 适配层。
    app.include_router(teams_bot_router)
    # source_files 只负责原始文件受理、留存和下载校验；注册该路由不代表
    # OCR、流水解析或任何财务业务结果已经执行成功，后续可信度仍由任务与 checker 决定。
    app.include_router(source_files_router)
    # UI telemetry 是轻量探针入口，只注册 API 路由，不引入
    # 数据库或业务任务依赖，确保埋点不会被误用为正式业务真相源。
    app.include_router(telemetry_router)
    return app


def _resolve_request_id(raw_request_id: str | None) -> str:
    """优先沿用调用方传入的 request id，没有时生成短随机 ID。"""

    normalized = raw_request_id.strip() if raw_request_id is not None else ""
    if normalized:
        return normalized
    return uuid4().hex


app = create_app()
