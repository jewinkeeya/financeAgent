"""报表 artifact 应用服务 facade。

`keeya_api.application.reporting` 是 router、skills 与 worker 仍然依赖的稳定入口。
本文件只保留兼容包装和 re-export；具体生成、读取、trace、导出 exposure gate
与版本 helper 已拆到 `reporting_*.py`，避免继续把职责堆到 1500 行临界文件中。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from keeya_api.application.reporting_engine import ReportingError
from keeya_api.application.reporting_version_service import (
    ALL_REPORT_TYPES,
    DEFAULT_REPORT_LANGUAGE,
    HTTP_422_STATUS,
    OPERATING_DISCLAIMER,
    PDF_EXPORT_MIME,
    REPORT_ENGINE_VERSION,
    REPORT_GENERATION_TOOL_NAME,
    REPORTING_TELEMETRY_MESSAGE_TEMPLATE,
    XLSX_EXPORT_MIME,
)

if TYPE_CHECKING:
    from keeya_api.application.reporting_preview_export_service import (
        PreviewReportExportDownloadResult,
    )
    from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
    from keeya_contracts.auth import AuthContext
    from keeya_contracts.shared import (
        ReportArtifactDetailResponseContract,
        ReportArtifactExportMetadataResponseContract,
        ReportArtifactListResponseContract,
        ReportGenerateRequestContract,
        ReportGenerateResponseContract,
    )
    from keeya_domain import VerificationStatus


def generate_report_artifact(
    *,
    auth_context: AuthContext,
    request: ReportGenerateRequestContract,
) -> ReportGenerateResponseContract:
    """兼容旧 facade 导入，实际实现延迟加载以避免 verifier/skills 循环导入。"""

    from keeya_api.application.reporting_generation_service import (
        generate_report_artifact as _impl,
    )

    return _impl(auth_context=auth_context, request=request)


def _generate_report_artifact_core(
    *,
    auth_context: AuthContext,
    request: ReportGenerateRequestContract,
) -> ReportGenerateResponseContract:
    """兼容 worker runtime 既有 `_generate_report_artifact_core` 导入路径。"""

    from keeya_api.application.reporting_generation_service import (
        _generate_report_artifact_core as _impl,
    )

    return _impl(auth_context=auth_context, request=request)


def list_report_artifacts_view(
    *,
    auth_context: AuthContext,
    page: int = 1,
    page_size: int = 15,
    report_type: str | None = None,
) -> ReportArtifactListResponseContract:
    from keeya_api.application.reporting_detail_service import list_report_artifacts_view as _impl

    return _impl(
        auth_context=auth_context,
        page=page,
        page_size=page_size,
        report_type=report_type,
    )


def get_report_artifact_detail(
    *,
    auth_context: AuthContext,
    artifact_id: str,
) -> ReportArtifactDetailResponseContract:
    from keeya_api.application.reporting_detail_service import get_report_artifact_detail as _impl

    return _impl(auth_context=auth_context, artifact_id=artifact_id)


def archive_report_artifact(
    *,
    auth_context: AuthContext,
    artifact_id: str,
) -> dict[str, object]:
    from keeya_api.application.reporting_detail_service import archive_report_artifact as _impl

    return _impl(auth_context=auth_context, artifact_id=artifact_id)


def get_report_export_metadata(
    *,
    auth_context: AuthContext,
    artifact_id: str,
) -> ReportArtifactExportMetadataResponseContract:
    from keeya_api.application.reporting_detail_service import get_report_export_metadata as _impl

    return _impl(auth_context=auth_context, artifact_id=artifact_id)


def get_report_artifact_trace_view(
    *,
    auth_context: AuthContext,
    artifact_id: str,
) -> dict[str, object]:
    from keeya_api.application.reporting_detail_service import (
        get_report_artifact_trace_view as _impl,
    )

    return _impl(auth_context=auth_context, artifact_id=artifact_id)


def download_report_preview_export(
    *,
    auth_context: AuthContext,
    artifact_id: str,
    export_id: str,
) -> PreviewReportExportDownloadResult:
    from keeya_api.application.reporting_detail_service import (
        download_report_preview_export as _impl,
    )

    return _impl(
        auth_context=auth_context,
        artifact_id=artifact_id,
        export_id=export_id,
    )


def evaluate_report_verifier_gate(
    *,
    operation: str,
    prompt_id: str,
    reason_codes: Sequence[str],
    runtime_context: Mapping[str, object],
    verdict: VerificationStatus | None = None,
    block_on_warn: bool = False,
) -> SyncVerifierGateDecision:
    from keeya_api.application.reporting_checker_adapter import (
        evaluate_report_verifier_gate as _impl,
    )

    if verdict is None:
        return _impl(
            operation=operation,
            prompt_id=prompt_id,
            reason_codes=reason_codes,
            runtime_context=runtime_context,
            block_on_warn=block_on_warn,
        )
    return _impl(
        operation=operation,
        prompt_id=prompt_id,
        reason_codes=reason_codes,
        runtime_context=runtime_context,
        verdict=verdict,
        block_on_warn=block_on_warn,
    )


def raise_if_report_gate_blocked(
    *,
    reason_code: str,
    gate: SyncVerifierGateDecision,
) -> None:
    from keeya_api.application.reporting_checker_adapter import (
        raise_if_report_gate_blocked as _impl,
    )

    return _impl(reason_code=reason_code, gate=gate)


# `verifier_sync_gate` 是旧测试的 monkeypatch 入口。它必须在 facade
# public 函数定义之后再导入，否则 verifier -> skills -> reporting 的回环会看到
# 一个尚未提供 `generate_report_artifact` 的半初始化模块。
from keeya_api.application.verifier import sync_gate as verifier_sync_gate  # noqa: E402

__all__ = [
    "ALL_REPORT_TYPES",
    "DEFAULT_REPORT_LANGUAGE",
    "HTTP_422_STATUS",
    "OPERATING_DISCLAIMER",
    "PDF_EXPORT_MIME",
    "REPORT_ENGINE_VERSION",
    "REPORT_GENERATION_TOOL_NAME",
    "REPORTING_TELEMETRY_MESSAGE_TEMPLATE",
    "ReportingError",
    "XLSX_EXPORT_MIME",
    "_generate_report_artifact_core",
    "archive_report_artifact",
    "evaluate_report_verifier_gate",
    "download_report_preview_export",
    "generate_report_artifact",
    "get_report_artifact_detail",
    "get_report_artifact_trace_view",
    "get_report_export_metadata",
    "list_report_artifacts_view",
    "raise_if_report_gate_blocked",
    "verifier_sync_gate",
]
