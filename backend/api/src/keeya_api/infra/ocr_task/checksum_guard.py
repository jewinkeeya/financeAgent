from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.engine import Connection, RowMapping

from keeya_domain import (
    SourceChannel,
)
from migrations.schema import (
    jobs,
    source_files,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .models import (
    OCR_JOB_TYPE,
    OcrChecksumDuplicateConflictError,
    SourceFileNotFoundError,
)


def _ensure_source_file_exists(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
) -> None:
    _load_source_file_row(
        connection,
        company_id=company_id,
        source_file_id=source_file_id,
    )


def _load_source_file_row(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
) -> RowMapping:
    row = connection.execute(
        select(source_files).where(
            source_files.c.company_id == company_id,
            source_files.c.id == source_file_id,
        )
    ).mappings().one_or_none()
    if row is None:
        raise SourceFileNotFoundError(
            f"source_file not found for company_id={company_id} source_file_id={source_file_id}"
        )
    return row


def _load_ocr_checksum_candidate_jobs(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
    source_file_owner_id: str | None,
) -> list[RowMapping]:
    source_file_row = _load_source_file_row(
        connection,
        company_id=company_id,
        source_file_id=source_file_id,
    )
    # 候选必须通过 source_files.checksum 反查，而不是 jobs.dedupe_key。
    # OCR 当前仍保留 source_file 粒度 dedupe，以便兼容补传/历史任务；checksum 候选
    # 只用于提交期复用/冲突和正式写入 owner guard。
    query = (
        select(
            jobs,
            source_files.c.uploader_id.label("uploader_id"),
            source_files.c.id.label("candidate_source_file_id"),
        )
        .join(source_files, jobs.c.business_ref_id == source_files.c.id)
        .where(
            jobs.c.company_id == company_id,
            jobs.c.job_type == OCR_JOB_TYPE,
            source_files.c.company_id == company_id,
            source_files.c.checksum == source_file_row["checksum"],
            source_files.c.id != source_file_id,
        )
        .order_by(jobs.c.created_at.asc(), jobs.c.id.asc())
    )
    if source_file_owner_id:
        # OCR 结果后续按 source_file_id 绑定到审批草稿。
        # 同一公司里不同员工上传相同 checksum 时，不能复用另一名员工或历史空 owner
        # source_file 的 job；否则新草稿会绑定新 source_file，却永远查不到自己的
        # invoice/OCR record，只能停留在“处理中”。
        query = query.where(source_files.c.uploader_id == source_file_owner_id)
    return list(connection.execute(query).mappings().all())


def _is_ocr_checksum_canonical_owner(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
    job_id: str,
) -> bool:
    source_file_row = _load_source_file_row(
        connection,
        company_id=company_id,
        source_file_id=source_file_id,
    )
    query = (
        select(jobs.c.id)
        .join(source_files, jobs.c.business_ref_id == source_files.c.id)
        .where(
            jobs.c.company_id == company_id,
            jobs.c.job_type == OCR_JOB_TYPE,
            source_files.c.company_id == company_id,
            source_files.c.checksum == source_file_row["checksum"],
        )
        .order_by(jobs.c.created_at.asc(), jobs.c.id.asc())
    )
    if source_file_row["uploader_id"] is not None:
        # canonical owner 与提交期 checksum 复用保持同一边界：
        # 有明确 uploader 的 source_file 只和同 uploader 的历史 OCR job 比较。
        # 这样员工网页端重复上传同一张发票时，自己的新 source_file 可以产出
        # 自己的 OCR evidence，不会被其它用户或旧数据的同 checksum job 卡死。
        query = query.where(source_files.c.uploader_id == source_file_row["uploader_id"])
    canonical_job = connection.execute(query).mappings().first()
    if canonical_job is None:
        return True
    return str(canonical_job["id"]) == job_id


def _guard_cross_employee_checksum_duplicate(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
    source_file_owner_id: str,
    source_channel: SourceChannel,
) -> None:
    if source_channel is not SourceChannel.TEAM_BOT:
        return
    source_file_row = connection.execute(
        select(source_files).where(
            source_files.c.company_id == company_id,
            source_files.c.id == source_file_id,
        )
    ).mappings().one()
    if source_file_row["uploader_id"] != source_file_owner_id:
        # 同一个 Teams source_file_id 也必须保持员工 self-scope。
        # source_files.uploader_id 存的是内部 users.id，而 Teams actor_id 可能是
        # 外部平台用户标识；因此这里使用鉴权层解析出的 owner user id，避免误拒
        # 合法上传者，也避免 jobs.dedupe_key 复用并泄漏另一名员工的 OCR job。
        raise OcrChecksumDuplicateConflictError(
            "source_file already belongs to another employee OCR task"
        )
    duplicate_rows = connection.execute(
        select(source_files.c.id, source_files.c.uploader_id, jobs.c.id.label("job_id"))
        .select_from(
            source_files.join(
                jobs,
                (jobs.c.company_id == source_files.c.company_id)
                & (jobs.c.business_ref_id == source_files.c.id)
                & (jobs.c.job_type == OCR_JOB_TYPE),
            )
        )
        .where(
            source_files.c.company_id == company_id,
            source_files.c.checksum == source_file_row["checksum"],
            source_files.c.id != source_file_id,
        )
    ).mappings().all()
    # Teams 员工上传同一 checksum 时不能把另一名员工的 OCR job
    # 当作自己的幂等结果复用；这里只在“已有 OCR job 且 uploader 不同”时拒绝，
    # 既保留同员工重试能力，也避免跨员工 self-scope 泄漏任务状态。
    for duplicate_row in duplicate_rows:
        if duplicate_row["uploader_id"] != source_file_owner_id:
            raise OcrChecksumDuplicateConflictError(
                "same checksum already belongs to another employee OCR task"
            )
