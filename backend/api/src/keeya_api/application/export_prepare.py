from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote, unquote

from fastapi import status
from sqlalchemy import select, update
from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.exc import IntegrityError

from keeya_api.infra.database import get_engine
from keeya_api.infra.export_checker import evaluate_export_checker
from keeya_api.infra.export_store import (
    EXPORT_PREPARE_JOB_TYPE,
    SUPPORTED_EXPORT_FORMATS,
    ExportFileChecksumMismatchError,
    ExportFileStorageMissingError,
    assert_export_file_integrity,
    build_export_file_name,
    build_export_id,
    build_export_job_id,
    build_export_payload,
    build_storage_key,
    export_file_row_to_contract,
    get_export_file_by_id,
    get_export_file_by_unique_key,
    get_report_artifact_by_id,
    insert_export_file,
    render_export_content,
    write_export_bytes,
)
from keeya_api.infra.reporting_store import (
    backfill_report_file_materialization,
    is_report_artifact_archived,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import ReportExportFileContract
from keeya_domain import TaskState, VerificationStatus
from migrations.schema import audit_logs, job_items, jobs

"""报表导出准备（export_prepare）服务。

1. 这个文件相当于 Java 项目里的 `ExportPrepareApplicationService`，
   负责“导出受理 + 幂等 + 状态流转”；
2. 真正的文件渲染/写盘能力在 infra 层（`export_store`），这里主要做编排和边界控制；
3. 该服务针对“已定稿 artifact”工作，不处理预览态结果；
4. 对外是两阶段：
   - `prepare_report_export()`：受理/复用任务，推进导出文件生成与校验；
   - `download_prepared_export()`：下载前再做完整性校验，防止返回损坏文件。

为什么会看到一些“失败时 commit”：
- 这不是异常处理错误，而是有意保留审计日志与任务失败状态。
- 类比 Java/Spring：相当于“业务失败也要单独提交一笔审计事务”，避免异常把审计回滚掉。
"""

EXPORT_PREPARE_TELEMETRY_MESSAGE_TEMPLATE = "export_prepare_telemetry %s"
EXPORT_PREPARE_TOOL_NAME = "export_prepare"
EXPORT_BUSINESS_REF_TYPE = "report_artifact"
EXPORT_FILE_RESULT_REF_TYPE = "export_file"
EXPORT_PREPARE_TASK_ITEM_KEYS = (
    "prepare_input",
    "render_file",
    "run_checker",
    "persist_result",
    "publish_notification",
)

logger = logging.getLogger(__name__)


class ExportPrepareError(Exception):
    """export_prepare 业务错误。

    这里不直接抛 FastAPI HTTPException，是为了让 application 层可复用、
    并把错误码映射（detail）与 HTTP 状态（status_code）统一封装。
    """

    def __init__(self, *, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class ExportPrepareResult:
    """prepare 阶段返回给 router 的结果对象。

    字段语义：
    - `job_id`：本次受理/复用到的任务 id（幂等复用时可能是旧任务）；
    - `task_state`：当前任务状态（queued/running/succeeded/failed）；
    - `verification_status`：业务可信状态（pending/pass/fail）；
    - `export_file`：仅当已存在可复用正式文件时返回，否则为 None；
    - `idempotent_reused`：是否命中既有 job 或既有 export 文件；
    - `retry_attempted`：是否触发 failed job 重试。
    """

    job_id: str | None
    task_state: str
    verification_status: str
    artifact_id: str
    export_file: ReportExportFileContract | None
    idempotent_reused: bool
    retry_attempted: bool


@dataclass(frozen=True, slots=True)
class ExportDownloadResult:
    """下载阶段返回给 router 的最小对象。"""

    content: bytes
    file_name: str
    mime_type: str


@dataclass(frozen=True, slots=True)
class ExportPrepareDedupeFields:
    """dedupe_key 反解析后的结构体。"""

    company_id: str | None
    job_type: str
    artifact_id: str
    export_format: str
    source_version: str


def prepare_report_export(
    *,
    auth_context: AuthContext,
    artifact_id: str,
    export_format: str,
) -> ExportPrepareResult:
    """受理“定稿报表导出准备”请求。
    关键边界：
    1. 这里只处理定稿 artifact（通过 artifact_id 查正式表）；
    2. 支持幂等复用：已有同源版本导出时直接复用，不重复渲染；
    3. 失败时会保留审计与失败状态（因此 `ExportPrepareError` 分支会 commit）。
    """

    normalized_format = export_format.strip().lower()
    engine = get_engine()
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            result = _prepare_report_export_in_connection(
                connection=connection,
                auth_context=auth_context,
                artifact_id=artifact_id,
                normalized_format=normalized_format,
            )
        except ExportPrepareError:
            # 失败路径需要保留 audit/job failed 状态；不能让异常传播时回滚
            # 已写入的审计事实，否则“明确错误与审计”的验收会失效。
            transaction.commit()
            raise
        except Exception:
            transaction.rollback()
            raise
        transaction.commit()
    return result


def prepare_report_export_now(
    *,
    auth_context: AuthContext,
    artifact_id: str,
    export_format: str,
) -> ExportPrepareResult:
    """同步准备一个可下载的报表导出文件。

    等效于先调用 prepare_report_export(auth_context, artifact_id, export_format)
    受理或复用导出任务；若还没有正式文件，再立即交给 export_prepare worker
    推进一次，并再次调用 prepare_report_export(...) 读取最终 export_file。

    输入/输出形态示例：
    - 输入：artifact_id=`report_pnl_202604_v3_xxx`, export_format=`pdf`
    - 输出：ExportPrepareResult.export_file.download_url 指向
      `/api/reports/{artifact_id}/export/files/{export_id}`。
    """

    accepted = prepare_report_export(
        auth_context=auth_context,
        artifact_id=artifact_id,
        export_format=export_format,
    )
    if accepted.export_file is not None:
        return accepted
    if accepted.job_id is None:
        raise ExportPrepareError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="export_prepare_job_missing",
        )

    # AI 编辑注释：Reports 页面需要“生成后立即可下载”的端到端体验；
    # 这里仍复用 export_prepare worker 的正式渲染、checker、落库链路，而不是在 API
    # handler 中直接双写 export_files，避免绕过文件完整性校验和审计任务状态。
    from keeya_worker.runtime.export_prepare import process_queued_export_prepare_job

    worker_result = process_queued_export_prepare_job(accepted.job_id)
    if worker_result is None or worker_result["task_state"] != TaskState.SUCCEEDED.value:
        raise ExportPrepareError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="export_prepare_not_completed",
        )

    ready = prepare_report_export(
        auth_context=auth_context,
        artifact_id=artifact_id,
        export_format=export_format,
    )
    if ready.export_file is None:
        raise ExportPrepareError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="export_file_not_ready",
        )
    return ExportPrepareResult(
        job_id=accepted.job_id,
        task_state=ready.task_state,
        verification_status=ready.verification_status,
        artifact_id=ready.artifact_id,
        export_file=ready.export_file,
        idempotent_reused=ready.idempotent_reused,
        retry_attempted=ready.retry_attempted,
    )


def _prepare_report_export_in_connection(
    *,
    connection: Connection,
    auth_context: AuthContext,
    artifact_id: str,
    normalized_format: str,
) -> ExportPrepareResult:
    """prepare 主流程（单连接内执行）。
    流程顺序：
    1. 校验格式；
    2. 校验并加载 artifact（含租户隔离）；
    3. 先查既有 export_files（文件级幂等）；
    4. 再查/建 jobs（任务级幂等）；
    5. 必要时重置 failed/succeeded 但缺结果的旧任务；
    6. 初始化 job_items，返回当前受理结果。
    """

    if normalized_format not in SUPPORTED_EXPORT_FORMATS:
        _audit_failure(
            connection=connection,
            auth_context=auth_context,
            action="export_prepare.failed",
            artifact_id=artifact_id,
            error_code="unsupported_export_format",
            job_id=None,
        )
        _log_failed_event(
            auth_context=auth_context,
            artifact_id=artifact_id,
            error_code="unsupported_export_format",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            job_id=None,
        )
        raise ExportPrepareError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="unsupported_export_format",
        )

    artifact_row = _load_authorized_artifact(
        connection=connection,
        auth_context=auth_context,
        artifact_id=artifact_id,
        operation="prepare",
    )
    existing_export = get_export_file_by_unique_key(
        connection,
        company_id=auth_context.company_id,
        artifact_id=artifact_id,
        export_format=normalized_format,
        source_version=str(artifact_row["source_version"]),
    )
    if existing_export is not None:
        # 第一层幂等：同一 artifact + format + source_version 已有正式文件，
        # 直接走完整性检查后复用，不再创建或推进新任务。
        return _handle_existing_export_row(
            connection=connection,
            auth_context=auth_context,
            artifact_id=artifact_id,
            export_row=existing_export,
            prepare_mode=True,
        )

    try:
        dedupe_key = _build_dedupe_key(
            company_id=auth_context.company_id,
            artifact_id=artifact_id,
            export_format=normalized_format,
            source_version=str(artifact_row["source_version"]),
        )
    except ValueError as exc:
        _audit_failure(
            connection=connection,
            auth_context=auth_context,
            action="export_prepare.failed",
            artifact_id=artifact_id,
            error_code="export_prepare_dedupe_key_invalid",
            job_id=None,
        )
        _log_failed_event(
            auth_context=auth_context,
            artifact_id=artifact_id,
            error_code="export_prepare_dedupe_key_invalid",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            job_id=None,
        )
        raise ExportPrepareError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="export_prepare_dedupe_key_invalid",
        ) from exc
    existing_job = _get_job_by_dedupe_key(
        connection,
        company_id=auth_context.company_id,
        dedupe_key=dedupe_key,
    )
    if existing_job is None:
        # 第二层幂等（兼容历史 key）：
        # 老版本 dedupe_key 未编码 company_id，新版本编码了 company_id。
        # 这里先查新 key，再查 legacy key，避免升级后重复建任务。
        existing_job = _get_job_by_dedupe_key(
            connection,
            company_id=auth_context.company_id,
            dedupe_key=_legacy_dedupe_key(
                artifact_id=artifact_id,
                export_format=normalized_format,
                source_version=str(artifact_row["source_version"]),
            ),
        )
    retry_attempted = False
    idempotent_reused = existing_job is not None
    response_task_state = TaskState.QUEUED.value
    response_verification_status = VerificationStatus.PENDING.value
    now = datetime.now(UTC)
    if existing_job is None:
        # 无同 key job：新建 queued 任务，等待 worker 执行渲染/校验/持久化。
        job_id = build_export_job_id(
            company_id=auth_context.company_id,
            artifact_id=artifact_id,
            export_format=normalized_format,
            source_version=str(artifact_row["source_version"]),
        )
        _create_job(
            connection=connection,
            auth_context=auth_context,
            job_id=job_id,
            artifact_id=artifact_id,
            dedupe_key=dedupe_key,
            now=now,
        )
    else:
        # 已有 job：复用既有任务上下文，按当前状态决定“直接返回”还是“重置重试”。
        job_id = str(existing_job["id"])
        response_task_state = str(existing_job["task_state"])
        response_verification_status = str(existing_job["verification_status"])
        if str(existing_job["task_state"]) == TaskState.FAILED.value:
            attempt_count = int(existing_job["attempt_count"])
            max_attempts = int(existing_job["max_attempts"])
            if attempt_count >= max_attempts:
                _audit_failure(
                    connection=connection,
                    auth_context=auth_context,
                    action="export_prepare.failed",
                    artifact_id=artifact_id,
                    error_code="export_prepare_retry_exhausted",
                    job_id=job_id,
                )
                _log_failed_event(
                    auth_context=auth_context,
                    artifact_id=artifact_id,
                    error_code="export_prepare_retry_exhausted",
                    status_code=status.HTTP_409_CONFLICT,
                    job_id=job_id,
                )
                raise ExportPrepareError(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="export_prepare_retry_exhausted",
                )
            retry_attempted = True
            _reset_failed_job_for_retry(
                connection=connection,
                job_id=job_id,
                attempt_count=attempt_count + 1,
                now=now,
            )
            response_task_state = TaskState.QUEUED.value
            response_verification_status = VerificationStatus.PENDING.value
        elif str(existing_job["task_state"]) == TaskState.SUCCEEDED.value:
            # 理论上 succeeded job 应已经有 export_files；如果没有，说明之前
            # 发生了“任务成功但正式结果缺失”的不一致。这里不新建第二个 job，只复用
            # 既有 job 继续收敛正式结果，避免破坏 dedupe 边界。
            _reset_failed_job_for_retry(
                connection=connection,
                job_id=job_id,
                attempt_count=int(existing_job["attempt_count"]) + 1,
                now=now,
            )
            retry_attempted = True
            response_task_state = TaskState.QUEUED.value
            response_verification_status = VerificationStatus.PENDING.value

    _ensure_job_items(connection=connection, job_id=job_id, now=now)
    return ExportPrepareResult(
        job_id=job_id,
        task_state=response_task_state,
        verification_status=response_verification_status,
        artifact_id=artifact_id,
        export_file=None,
        idempotent_reused=idempotent_reused,
        retry_attempted=retry_attempted,
    )


def download_prepared_export(
    *,
    auth_context: AuthContext,
    artifact_id: str,
    export_id: str,
) -> ExportDownloadResult:
    """下载已准备好的正式导出文件。

    与 prepare 一样，这里也采用“业务失败保留审计”的事务策略：
    - `ExportPrepareError`：提交审计后返回；
    - 未预期异常：回滚，交给上层按 500 处理。
    """

    engine = get_engine()
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            result = _download_prepared_export_in_connection(
                connection=connection,
                auth_context=auth_context,
                artifact_id=artifact_id,
                export_id=export_id,
            )
        except ExportPrepareError:
            transaction.commit()
            raise
        except Exception:
            transaction.rollback()
            raise
        transaction.commit()
    return result


def _download_prepared_export_in_connection(
    *,
    connection: Connection,
    auth_context: AuthContext,
    artifact_id: str,
    export_id: str,
) -> ExportDownloadResult:
    """下载主流程（单连接内执行）。

    安全边界：
    1. 先校验 artifact 归属，阻断跨公司访问；
    2. 再按 export_id 读取正式文件元数据；
    3. 返回前必须做 storage + checksum + size 三重完整性校验。
    """

    _load_authorized_artifact(
        connection=connection,
        auth_context=auth_context,
        artifact_id=artifact_id,
        operation="download",
    )
    export_row = get_export_file_by_id(
        connection,
        company_id=auth_context.company_id,
        artifact_id=artifact_id,
        export_id=export_id,
    )
    if export_row is None:
        _audit_failure(
            connection=connection,
            auth_context=auth_context,
            action="export_prepare.download_failed",
            artifact_id=artifact_id,
            error_code="export_file_not_found",
            job_id=None,
        )
        _log_failed_event(
            auth_context=auth_context,
            artifact_id=artifact_id,
            error_code="export_file_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
            job_id=None,
        )
        raise ExportPrepareError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="export_file_not_found",
        )
    try:
        content = assert_export_file_integrity(export_row)
    except ExportFileStorageMissingError as exc:
        _audit_failure(
            connection=connection,
            auth_context=auth_context,
            action="export_prepare.download_failed",
            artifact_id=artifact_id,
            error_code="export_file_storage_missing",
            job_id=str(export_row["job_id"]),
        )
        _log_failed_event(
            auth_context=auth_context,
            artifact_id=artifact_id,
            error_code="export_file_storage_missing",
            status_code=status.HTTP_404_NOT_FOUND,
            job_id=str(export_row["job_id"]),
        )
        raise ExportPrepareError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="export_file_storage_missing",
        ) from exc
    except ExportFileChecksumMismatchError as exc:
        _audit_failure(
            connection=connection,
            auth_context=auth_context,
            action="export_prepare.download_failed",
            artifact_id=artifact_id,
            error_code="export_file_checksum_mismatch",
            job_id=str(export_row["job_id"]),
        )
        _log_failed_event(
            auth_context=auth_context,
            artifact_id=artifact_id,
            error_code="export_file_checksum_mismatch",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            job_id=str(export_row["job_id"]),
        )
        raise ExportPrepareError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="export_file_checksum_mismatch",
        ) from exc
    return ExportDownloadResult(
        content=content,
        file_name=str(export_row["file_name"]),
        mime_type=str(export_row["mime_type"]),
    )


def _handle_existing_export_row(
    *,
    connection: Connection,
    auth_context: AuthContext,
    artifact_id: str,
    export_row: RowMapping,
    prepare_mode: bool,
) -> ExportPrepareResult:
    """处理“命中既有 export_files 记录”的路径。

    这里不会盲目信任数据库元数据，而是再次执行 checker：
    - PASS：可直接复用；
    - FAIL/WARN：按 prepare/download 场景映射稳定错误码后阻断。
    """

    checker_result = evaluate_export_checker(export_row)
    if checker_result.status != VerificationStatus.PASS.value:
        reason_code = checker_result.reason_code or "export_file_integrity_failed"
        error_code = _prepare_error_code_for_checker_failure(
            reason_code=reason_code,
            prepare_mode=prepare_mode,
        )
        http_status = (
            status.HTTP_404_NOT_FOUND
            if not prepare_mode and reason_code == "export_file_missing"
            else status.HTTP_500_INTERNAL_SERVER_ERROR
        )
        _audit_failure(
            connection=connection,
            auth_context=auth_context,
            action="export_prepare.failed",
            artifact_id=artifact_id,
            error_code=error_code,
            job_id=str(export_row["job_id"]),
        )
        _log_failed_event(
            auth_context=auth_context,
            artifact_id=artifact_id,
            error_code=error_code,
            status_code=http_status,
            job_id=str(export_row["job_id"]),
        )
        raise ExportPrepareError(
            status_code=http_status,
            detail=error_code,
        )
    # fast path 直接复用既有正式文件时，也顺手把 12.9 `report_files` 的
    # file_hash/file_size 回填到最新值，避免历史版本链路长期停留在“只登记路径”状态。
    backfill_report_file_materialization(
        connection,
        artifact_id=artifact_id,
        export_format=str(export_row["export_format"]),
        file_path=str(export_row["storage_key"]),
        file_hash=str(export_row["checksum"]) if export_row["checksum"] is not None else None,
        file_size=int(export_row["size_bytes"]) if export_row["size_bytes"] is not None else None,
    )
    return ExportPrepareResult(
        job_id=str(export_row["job_id"]),
        task_state=TaskState.SUCCEEDED.value,
        verification_status=VerificationStatus.PASS.value,
        artifact_id=artifact_id,
        export_file=export_file_row_to_contract(export_row),
        idempotent_reused=True,
        retry_attempted=False,
    )


def _prepare_error_code_for_checker_failure(*, reason_code: str, prepare_mode: bool) -> str:
    """把 checker 的内部 reason_code 转成 API 层稳定错误码。"""

    if reason_code == "export_file_missing":
        # prepare 场景不暴露“文件缺失”细节，统一归到完整性失败；
        # download 场景才返回更准确的 storage_missing，便于调用方区分重试策略。
        return "export_file_integrity_failed" if prepare_mode else "export_file_storage_missing"
    if reason_code in {"export_file_checksum_mismatch", "export_file_size_mismatch"}:
        return "export_file_checksum_mismatch"
    return reason_code


def _load_authorized_artifact(
    *,
    connection: Connection,
    auth_context: AuthContext,
    artifact_id: str,
    operation: str,
) -> RowMapping:
    """加载并校验 artifact 访问权限。

    注意这里故意是“先全局查 id，再校验 company_id”：
    - 能区分“真不存在(404)”与“跨公司访问(403)”；
    - 这对审计非常关键，避免把越权行为伪装成 not found。
    """

    artifact_row = get_report_artifact_by_id(connection, artifact_id=artifact_id)
    if artifact_row is None:
        _audit_failure(
            connection=connection,
            auth_context=auth_context,
            action=f"export_prepare.{operation}_failed",
            artifact_id=artifact_id,
            error_code="report_artifact_not_found",
            job_id=None,
        )
        _log_failed_event(
            auth_context=auth_context,
            artifact_id=artifact_id,
            error_code="report_artifact_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
            job_id=None,
        )
        raise ExportPrepareError(
            status_code=status.HTTP_404_NOT_FOUND, detail="report_artifact_not_found"
        )
    if str(artifact_row["company_id"]) != auth_context.company_id:
        # 这里必须先按 artifact id 全局命中，再判断 company，才能把跨公司
        # 访问和“不存在”区分开，并按 PRD 验收写入明确的越权审计。
        _audit_failure(
            connection=connection,
            auth_context=auth_context,
            action="auth.scope_mismatch_denied",
            artifact_id=artifact_id,
            error_code="cross_company_artifact_denied",
            job_id=None,
        )
        _log_failed_event(
            auth_context=auth_context,
            artifact_id=artifact_id,
            error_code="cross_company_artifact_denied",
            status_code=status.HTTP_403_FORBIDDEN,
            job_id=None,
        )
        raise ExportPrepareError(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="cross_company_artifact_denied",
        )
    if is_report_artifact_archived(connection, artifact_id=artifact_id):
        # Reports 列表的 Delete 是归档动作；已归档版本仍保留审计和快照，
        # 但普通导出/下载入口不能继续把它当作可交付报表暴露给用户。
        _audit_failure(
            connection=connection,
            auth_context=auth_context,
            action=f"export_prepare.{operation}_failed",
            artifact_id=artifact_id,
            error_code="report_artifact_archived",
            job_id=None,
        )
        _log_failed_event(
            auth_context=auth_context,
            artifact_id=artifact_id,
            error_code="report_artifact_archived",
            status_code=status.HTTP_410_GONE,
            job_id=None,
        )
        raise ExportPrepareError(
            status_code=status.HTTP_410_GONE,
            detail="report_artifact_archived",
        )
    return artifact_row


def _render_check_and_persist_export(
    *,
    connection: Connection,
    artifact_row: RowMapping,
    job_id: str,
    export_format: str,
    now: datetime,
) -> RowMapping:
    """执行“渲染 -> checker -> 落库”主链路。

    这个函数是 worker 处理 export_prepare 任务的核心执行段：
    1. 按 artifact 元数据渲染文件并写盘；
    2. 计算并携带 checksum/size 进入 payload；
    3. 按唯一键写入 export_files（并发冲突走幂等复用）；
    4. 维护 job_items 状态，供任务看板与审计使用。
    """

    _mark_item_state(
        connection=connection,
        job_id=job_id,
        item_key="render_file",
        task_state=TaskState.RUNNING,
        now=now,
    )
    export_id = build_export_id(
        company_id=str(artifact_row["company_id"]),
        artifact_id=str(artifact_row["id"]),
        export_format=export_format,
        source_version=str(artifact_row["source_version"]),
    )
    file_name = build_export_file_name(artifact_row=artifact_row, export_format=export_format)
    storage_key = build_storage_key(
        company_id=str(artifact_row["company_id"]),
        artifact_id=str(artifact_row["id"]),
        export_id=export_id,
        file_name=file_name,
    )
    content = render_export_content(artifact_row=artifact_row, export_format=export_format)
    checksum, size_bytes = write_export_bytes(storage_key=storage_key, content=content)
    _mark_item_state(
        connection=connection,
        job_id=job_id,
        item_key="render_file",
        task_state=TaskState.SUCCEEDED,
        now=now,
    )
    _mark_item_state(
        connection=connection,
        job_id=job_id,
        item_key="run_checker",
        task_state=TaskState.RUNNING,
        now=now,
    )
    payload = build_export_payload(
        artifact_row=artifact_row,
        job_id=job_id,
        export_format=export_format,
        checksum=checksum,
        size_bytes=size_bytes,
        generated_at=now,
    )
    # 这里先把 run_checker 标记为 succeeded，是因为 checker 行为已经在
    # build_export_payload/evaluate_export_checker 中完成（字段合法性 + 元信息一致性）。
    # 若后续 insert 失败，会由 persist_result 分支覆盖成失败态。
    _mark_item_state(
        connection=connection,
        job_id=job_id,
        item_key="run_checker",
        task_state=TaskState.SUCCEEDED,
        now=now,
    )
    _mark_item_state(
        connection=connection,
        job_id=job_id,
        item_key="persist_result",
        task_state=TaskState.RUNNING,
        now=now,
    )
    try:
        # 唯一键冲突属于并发幂等路径，必须用 savepoint 包住 insert。
        # Postgres 在普通 IntegrityError 后会把外层事务标记为 aborted；savepoint
        # 能让后续 reread 既有 export_files 记录保持可用。
        with connection.begin_nested():
            insert_export_file(connection, payload=payload)
    except IntegrityError:
        existing = get_export_file_by_unique_key(
            connection,
            company_id=str(artifact_row["company_id"]),
            artifact_id=str(artifact_row["id"]),
            export_format=export_format,
            source_version=str(artifact_row["source_version"]),
        )
        if existing is None:
            raise
        # 唯一键冲突后的 reread 不能只信任 DB row。这里复用下载前的
        # 完整性 checker，确保“复用已存在正式文件”和普通 prepare/download 使用
        # 同一套 storage_key、checksum、size_bytes 可信边界。
        assert_export_file_integrity(existing)
        _mark_item_state(
            connection=connection,
            job_id=job_id,
            item_key="persist_result",
            task_state=TaskState.SUCCEEDED,
            now=now,
        )
        return existing
    _mark_item_state(
        connection=connection,
        job_id=job_id,
        item_key="persist_result",
        task_state=TaskState.SUCCEEDED,
        now=now,
    )
    row = get_export_file_by_id(
        connection,
        company_id=str(artifact_row["company_id"]),
        artifact_id=str(artifact_row["id"]),
        export_id=str(payload["id"]),
    )
    if row is None:
        raise RuntimeError("export file was not persisted")
    return row


def _create_job(
    *,
    connection: Connection,
    auth_context: AuthContext,
    job_id: str,
    artifact_id: str,
    dedupe_key: str,
    now: datetime,
) -> None:
    """创建 export_prepare 任务主记录（jobs）。"""

    # prepare API 只负责受理并排队，不能再同步渲染正式文件。
    # 这样 worker 才是唯一推进 running/checker/persist/terminal notification 的执行者，
    # 避免 API 与 worker 在同一个 dedupe_key 上产生双写。
    connection.execute(
        jobs.insert().values(
            id=job_id,
            company_id=auth_context.company_id,
            job_type=EXPORT_PREPARE_JOB_TYPE,
            source_channel=auth_context.channel.value,
            initiator_id=auth_context.actor_id,
            required_actor_role=None,
            required_actor_ref=None,
            business_ref_type=EXPORT_BUSINESS_REF_TYPE,
            business_ref_id=artifact_id,
            task_state=TaskState.QUEUED.value,
            verification_status=VerificationStatus.PENDING.value,
            dedupe_key=dedupe_key,
            job_version=1,
            latest_message="Export prepare queued",
            attempt_count=1,
            max_attempts=3,
            retryable=True,
            cancel_requested=False,
            created_at=now,
            updated_at=now,
        )
    )


def _ensure_job_items(*, connection: Connection, job_id: str, now: datetime) -> None:
    """补齐 export_prepare 的固定任务步骤（job_items）。

    设计意图：
    - 任务步骤是“固定编排模板”，不是按条件动态增删；
    - 即使重试也复用同一组 item_key，保持审计可对比性。
    """

    existing = {
        str(row["item_key"]): row
        for row in connection.execute(
            select(job_items).where(job_items.c.job_id == job_id)
        ).mappings()
    }
    for seq_no, item_key in enumerate(EXPORT_PREPARE_TASK_ITEM_KEYS, start=1):
        if item_key in existing:
            continue
        connection.execute(
            job_items.insert().values(
                id=f"{job_id}_{item_key}",
                job_id=job_id,
                item_key=item_key,
                seq_no=seq_no,
                task_state=TaskState.PENDING.value,
                job_version=1,
                attempt_count=0,
                max_attempts=3,
                retryable=True,
                created_at=now,
                updated_at=now,
            )
        )


def _reset_failed_job_for_retry(
    *,
    connection: Connection,
    job_id: str,
    attempt_count: int,
    now: datetime,
) -> None:
    """把已失败/需补偿的任务重置为 queued，并清空运行态字段。

    这里等价于 Java 里的“重试前重置运行上下文”：
    - job 维度清除 started/finished/current item/failure reason；
    - item 维度统一回到 pending，attempt_count 自增，保留重试历史。
    """

    connection.execute(
        update(jobs)
        .where(jobs.c.id == job_id)
        .values(
            task_state=TaskState.QUEUED.value,
            verification_status=VerificationStatus.PENDING.value,
            attempt_count=attempt_count,
            failure_reason=None,
            timeout_reason=None,
            current_job_item_id=None,
            deadline_at=None,
            started_at=None,
            finished_at=None,
            updated_at=now,
        )
    )
    connection.execute(
        update(job_items)
        .where(job_items.c.job_id == job_id)
        .values(
            task_state=TaskState.PENDING.value,
            attempt_count=job_items.c.attempt_count + 1,
            last_error=None,
            started_at=None,
            finished_at=None,
            updated_at=now,
        )
    )


def _mark_job_state(
    *,
    connection: Connection,
    job_id: str,
    task_state: TaskState,
    verification_status: VerificationStatus,
    now: datetime,
    started: bool = False,
) -> None:
    """更新 job 主状态（轻量通用函数）。"""

    values: dict[str, object] = {
        "task_state": task_state.value,
        "verification_status": verification_status.value,
        "updated_at": now,
    }
    if started:
        values["started_at"] = now
    connection.execute(update(jobs).where(jobs.c.id == job_id).values(**values))


def _mark_job_succeeded(
    *,
    connection: Connection,
    job_id: str,
    current_job_item_id: str,
    now: datetime,
) -> None:
    """把 job 收口为 succeeded。"""

    connection.execute(
        update(jobs)
        .where(jobs.c.id == job_id)
        .values(
            task_state=TaskState.SUCCEEDED.value,
            verification_status=VerificationStatus.PASS.value,
            failure_reason=None,
            current_job_item_id=current_job_item_id,
            finished_at=now,
            updated_at=now,
        )
    )


def _mark_job_failed(
    *,
    connection: Connection,
    job_id: str,
    error_code: str,
    now: datetime,
) -> None:
    """把 job 收口为 failed，并记录 failure_reason。"""

    connection.execute(
        update(jobs)
        .where(jobs.c.id == job_id)
        .values(
            task_state=TaskState.FAILED.value,
            verification_status=VerificationStatus.FAIL.value,
            failure_reason=error_code,
            finished_at=now,
            updated_at=now,
        )
    )


def _mark_item_state(
    *,
    connection: Connection,
    job_id: str,
    item_key: str,
    task_state: TaskState,
    now: datetime,
) -> None:
    """更新某个 job_item 的状态与时间戳。"""

    values: dict[str, object] = {"task_state": task_state.value, "updated_at": now}
    if task_state is TaskState.RUNNING:
        values["started_at"] = now
    if task_state in {TaskState.SUCCEEDED, TaskState.FAILED}:
        values["finished_at"] = now
    connection.execute(
        update(job_items)
        .where(job_items.c.job_id == job_id, job_items.c.item_key == item_key)
        .values(**values)
    )


def _get_persist_item_id(connection: Connection, job_id: str) -> str:
    """读取 `persist_result` 步骤的 item id。

    用途：job 成功收口时把 current_job_item_id 指向最终持久化步骤，
    方便任务详情页与审计快速定位“最终完成点”。
    """

    row = (
        connection.execute(
            select(job_items.c.id).where(
                job_items.c.job_id == job_id,
                job_items.c.item_key == "persist_result",
            )
        )
        .mappings()
        .one()
    )
    return str(row["id"])


def _get_job_by_dedupe_key(
    connection: Connection,
    *,
    company_id: str,
    dedupe_key: str,
) -> RowMapping | None:
    """按 company + dedupe_key 查询既有任务。"""

    return (
        connection.execute(
            select(jobs).where(jobs.c.company_id == company_id, jobs.c.dedupe_key == dedupe_key)
        )
        .mappings()
        .one_or_none()
    )


def build_export_prepare_dedupe_key(
    *,
    company_id: str,
    artifact_id: str,
    export_format: str,
    source_version: str,
) -> str:
    """构造 v2 dedupe_key（幂等键）。

    键语义显式包含公司、业务类型、artifact、格式、源版本。
    这样可以防止“同 artifact 不同 source_version”误复用旧导出结果。
    """

    # PRD 要求 dedupe_key 语义显式包含 company_id/job_type/artifact/
    # format/source_version。这里使用 URL quote 避免 source_version 中的冒号破坏
    # worker 反解析，同时保留可读性，便于 audit 与问题排查。
    key = "|".join(
        (
            "v2",
            quote(company_id, safe=""),
            EXPORT_PREPARE_JOB_TYPE,
            quote(artifact_id, safe=""),
            quote(export_format, safe=""),
            quote(source_version, safe=""),
        )
    )
    if len(key) > 255:
        raise ValueError("export_prepare_dedupe_key_too_long")
    return key


def parse_export_prepare_dedupe_key(dedupe_key: str) -> ExportPrepareDedupeFields:
    """解析 dedupe_key，兼容 v2 与 legacy 两种格式。"""

    if dedupe_key.startswith("v2|"):
        parts = dedupe_key.split("|", 5)
        if len(parts) != 6 or parts[2] != EXPORT_PREPARE_JOB_TYPE:
            raise ValueError(f"invalid export_prepare dedupe key: {dedupe_key}")
        return ExportPrepareDedupeFields(
            company_id=unquote(parts[1]),
            job_type=parts[2],
            artifact_id=unquote(parts[3]),
            export_format=unquote(parts[4]),
            source_version=unquote(parts[5]),
        )
    parts = dedupe_key.split(":", 3)
    if len(parts) == 4 and parts[0] == EXPORT_PREPARE_JOB_TYPE:
        # 旧行只把 company_id 放在 jobs.company_id，而不是 dedupe_key
        # 字符串内。worker 只为了历史/测试行恢复而兼容解析，新的 submit 绝不再
        # 生成 legacy key。
        return ExportPrepareDedupeFields(
            company_id=None,
            job_type=parts[0],
            artifact_id=parts[1],
            export_format=parts[2],
            source_version=parts[3],
        )
    raise ValueError(f"invalid export_prepare dedupe key: {dedupe_key}")


def _build_dedupe_key(
    *,
    company_id: str,
    artifact_id: str,
    export_format: str,
    source_version: str,
) -> str:
    """内部统一入口：当前总是生成 v2 key。"""

    return build_export_prepare_dedupe_key(
        company_id=company_id,
        artifact_id=artifact_id,
        export_format=export_format,
        source_version=source_version,
    )


def _legacy_dedupe_key(*, artifact_id: str, export_format: str, source_version: str) -> str:
    """历史 dedupe_key 生成器。

    仅用于“向后兼容查询旧任务”，新逻辑不应再写入此格式。
    """

    return f"{EXPORT_PREPARE_JOB_TYPE}:{artifact_id}:{export_format}:{source_version}"


def _audit_failure(
    *,
    connection: Connection,
    auth_context: AuthContext,
    action: str,
    artifact_id: str,
    error_code: str,
    job_id: str | None,
) -> None:
    """写入失败审计日志（audit_logs）。"""

    now = datetime.now(UTC)
    reason = json.dumps(
        {
            "error_code": error_code,
            "artifact_id": artifact_id,
            "job_id": job_id,
        },
        sort_keys=True,
    )
    connection.execute(
        audit_logs.insert().values(
            id=f"audit_export_{now.strftime('%Y%m%d%H%M%S%f')}",
            company_id=auth_context.company_id,
            actor_id=auth_context.actor_id,
            actor_role=auth_context.role.value,
            action=action,
            object_type=EXPORT_BUSINESS_REF_TYPE,
            object_id=artifact_id,
            request_source=auth_context.request_source.value,
            job_id=job_id,
            reason=reason,
            created_at=now,
        )
    )


def _log_success_events(
    *,
    auth_context: AuthContext,
    artifact_id: str,
    job_id: str,
    export_file: ReportExportFileContract,
    source_version: str,
) -> None:
    """输出成功路径 telemetry 事件序列。

    事件序列语义：
    task.created -> queued -> running -> verification.completed
    -> business.result_persisted -> succeeded
    """

    occurred_at = _utc_now_isoformat()
    base = _base_event(
        auth_context=auth_context,
        artifact_id=artifact_id,
        job_id=job_id,
        occurred_at=occurred_at,
    )
    events = [
        {
            **base,
            "event_type": "task.created",
            "task_state": TaskState.PENDING.value,
            "verification_status": VerificationStatus.PENDING.value,
            "job_type": EXPORT_PREPARE_JOB_TYPE,
        },
        {
            **base,
            "event_type": "task.state_changed",
            "task_state": TaskState.QUEUED.value,
            "verification_status": VerificationStatus.PENDING.value,
            "previous_task_state": TaskState.PENDING.value,
            "next_task_state": TaskState.QUEUED.value,
        },
        {
            **base,
            "event_type": "task.state_changed",
            "task_state": TaskState.RUNNING.value,
            "verification_status": VerificationStatus.PENDING.value,
            "previous_task_state": TaskState.QUEUED.value,
            "next_task_state": TaskState.RUNNING.value,
        },
        {
            **base,
            "event_type": "verification.completed",
            "task_state": TaskState.SUCCEEDED.value,
            "verification_status": VerificationStatus.PASS.value,
        },
        {
            **base,
            "event_type": "business.result_persisted",
            "task_state": TaskState.SUCCEEDED.value,
            "verification_status": VerificationStatus.PASS.value,
            "result_ref_type": EXPORT_FILE_RESULT_REF_TYPE,
            "result_ref_id": export_file.export_id,
            "export_format": export_file.export_format,
            "source_version": source_version,
            "download_url": export_file.download_url,
            "checksum": export_file.checksum,
            "size_bytes": export_file.size_bytes,
        },
        {
            **base,
            "event_type": "task.state_changed",
            "task_state": TaskState.SUCCEEDED.value,
            "verification_status": VerificationStatus.PASS.value,
            "previous_task_state": TaskState.RUNNING.value,
            "next_task_state": TaskState.SUCCEEDED.value,
        },
    ]
    for event in events:
        logger.info(EXPORT_PREPARE_TELEMETRY_MESSAGE_TEMPLATE, event)


def _log_failed_event(
    *,
    auth_context: AuthContext,
    artifact_id: str,
    error_code: str,
    status_code: int,
    job_id: str | None,
) -> None:
    """输出失败 telemetry 事件。"""

    event = {
        **_base_event(
            auth_context=auth_context,
            artifact_id=artifact_id,
            job_id=job_id,
            occurred_at=_utc_now_isoformat(),
        ),
        "event_type": "task.state_changed",
        "task_state": TaskState.FAILED.value,
        "verification_status": VerificationStatus.FAIL.value,
        "next_task_state": TaskState.FAILED.value,
        "error_code": error_code,
        "http_status": status_code,
    }
    logger.info(EXPORT_PREPARE_TELEMETRY_MESSAGE_TEMPLATE, event)


def _base_event(
    *,
    auth_context: AuthContext,
    artifact_id: str,
    job_id: str | None,
    occurred_at: str,
) -> dict[str, object]:
    """构造 telemetry 公共字段。"""

    return {
        "event_id": f"evt_export_{datetime.now(UTC).strftime('%Y%m%d%H%M%S%f')}",
        "occurred_at": occurred_at,
        "company_ref": auth_context.company_id,
        "role": auth_context.role.value,
        "channel": auth_context.channel.value,
        "module": "reporting",
        "tool_name": EXPORT_PREPARE_TOOL_NAME,
        "job_id": job_id,
        "task_id": job_id,
        "business_ref_type": EXPORT_BUSINESS_REF_TYPE,
        "business_ref_id": artifact_id,
    }


def _utc_now_isoformat() -> str:
    """返回 UTC ISO8601 时间，统一用于 telemetry/audit 事件。"""

    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
