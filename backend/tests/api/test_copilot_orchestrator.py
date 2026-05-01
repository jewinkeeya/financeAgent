"""CopilotKit 主 Agent 后端编排契约测试。

这些测试守住 20260417-26 的最小闭环边界：主聊天可以路由到已有后端能力，
但不能把自由聊天文本、前端上下文或未校验结果伪装成正式财务事实。
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from keeya_api.app import create_app
from keeya_api.application import copilot_orchestrator
from keeya_api.application.copilot_chat import build_copilot_chat_reply
from keeya_api.application.copilot_report_generation import (
    _extract_report_period,
    _extract_report_type,
)
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.database import reset_engine_cache
from keeya_contracts.auth import AuthContext
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
    RequiredActionType,
    TaskState,
    VerificationStatus,
)
from migrations.schema import (
    approval_tickets,
    bank_accounts,
    classifications,
    companies,
    export_files,
    jobs,
    metadata,
    report_artifacts,
    sessions,
    transactions,
    user_company_access,
    users,
)


def _seed_runtime_db(tmp_path: Path) -> str:
    """初始化主聊天 runtime 测试所需的最小企业与会话数据。"""

    database_url = f"sqlite:///{tmp_path / 'copilot_orchestrator.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)

    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert(),
            [
                {"id": "user_finance_1", "email": "finance@example.com"},
                {"id": "user_employee_1", "email": "employee@example.com"},
                {"id": "user_employee_2", "email": "employee.two@example.com"},
            ],
        )
        connection.execute(
            user_company_access.insert(),
            [
                {
                    "id": "access_finance_1",
                    "company_id": "company_demo",
                    "user_id": "user_finance_1",
                    "role": "finance",
                },
                {
                    "id": "access_employee_1",
                    "company_id": "company_demo",
                    "user_id": "user_employee_1",
                    "role": "employee",
                },
                {
                    "id": "access_employee_2",
                    "company_id": "company_demo",
                    "user_id": "user_employee_2",
                    "role": "employee",
                },
            ],
        )
        connection.execute(
            sessions.insert(),
            [
                {
                    "id": "web:desktop:finance-session",
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "channel": "desktop",
                },
                {
                    "id": "web:desktop:employee-session",
                    "company_id": "company_demo",
                    "actor_id": "user_employee_1",
                    "channel": "desktop",
                },
            ],
        )
        connection.execute(
            bank_accounts.insert().values(
                id="bank_demo_main",
                company_id="company_demo",
                display_name="BNP Main Account",
                enterprise_type="petite",
            )
        )
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": "txn_report_revenue_202603",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_main",
                    "booked_at": datetime(2026, 3, 15, tzinfo=UTC),
                    "amount_minor": 150_000,
                    "currency": "EUR",
                    "counterparty_name": "Client Alpha",
                    "description": "Consulting invoice paid",
                    "bank_reference": "REV-202603",
                    "reconciliation_status": "Matched",
                    "original_currency": "EUR",
                    "original_amount_minor": 150_000,
                },
                {
                    "id": "txn_report_expense_202603",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_main",
                    "booked_at": datetime(2026, 3, 18, tzinfo=UTC),
                    "amount_minor": -45_000,
                    "currency": "EUR",
                    "counterparty_name": "Orange Business",
                    "description": "Vendor invoice paid",
                    "bank_reference": "EXP-202603",
                    "reconciliation_status": "Matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -45_000,
                },
            ],
        )
        connection.execute(
            classifications.insert(),
            [
                {
                    "id": "classification_report_revenue_202603",
                    "company_id": "company_demo",
                    "transaction_id": "txn_report_revenue_202603",
                    "invoice_id": None,
                    "pcg_code": "706",
                    "pcg_name_fr": "Prestations de services",
                    "pcg_name_en": "Service revenue",
                    "classification_status": "auto_classified",
                    "reconciliation_status": "Matched",
                    "confidence": 0.99,
                    "source": "preset_keyword",
                    "reasoning": "deterministic revenue rule",
                    "matched_rule_id": "rule_revenue",
                    "industry_type": "generic",
                    "created_by": "user_finance_1",
                    "version_no": 1,
                    "status": "auto_classified",
                    "updated_at": datetime(2026, 3, 20, 9, 0, tzinfo=UTC),
                },
                {
                    "id": "classification_report_expense_202603",
                    "company_id": "company_demo",
                    "transaction_id": "txn_report_expense_202603",
                    "invoice_id": None,
                    "pcg_code": "606",
                    "pcg_name_fr": "Achats non stockes",
                    "pcg_name_en": "Operating expenses",
                    "classification_status": "auto_classified",
                    "reconciliation_status": "Matched",
                    "confidence": 0.99,
                    "source": "preset_keyword",
                    "reasoning": "deterministic expense rule",
                    "matched_rule_id": "rule_expense",
                    "industry_type": "generic",
                    "created_by": "user_finance_1",
                    "version_no": 1,
                    "status": "auto_classified",
                    "updated_at": datetime(2026, 3, 20, 9, 5, tzinfo=UTC),
                },
            ],
        )
        connection.execute(
            approval_tickets.insert(),
            [
                {
                    "id": "approval_finance_expense_1",
                    "company_id": "company_demo",
                    "ticket_type": "expense",
                    "source_doc_id": "source_doc_finance_expense_1",
                    "status": "pending_finance",
                    "current_node": "finance_review",
                    "applicant_id": "user_finance_1",
                    "amount_minor": 18_000,
                    "currency": "EUR",
                    "source_channel": "desktop",
                    "counterparty_name": "Taxi",
                },
                {
                    "id": "approval_employee_expense_1",
                    "company_id": "company_demo",
                    "ticket_type": "expense",
                    "source_doc_id": "source_doc_employee_expense_1",
                    "status": "pending_finance",
                    "current_node": "finance_review",
                    "applicant_id": "user_employee_1",
                    "amount_minor": 12_000,
                    "currency": "EUR",
                    "source_channel": "desktop",
                    "counterparty_name": "Train",
                },
            ],
        )

    engine.dispose()
    return database_url


def _auth_headers(session_id: str = "web:desktop:finance-session") -> dict[str, str]:
    return {
        "X-Keeya-Session-Id": session_id,
        "X-Keeya-Request-Source": "chat",
    }


def _runtime_payload(
    message_text: str,
    *,
    content: list[dict[str, object]] | None = None,
    forwarded_props: dict[str, object] | None = None,
) -> dict[str, Any]:
    return {
        "threadId": "keeya-main-chat",
        "runId": "run_main_chat_1",
        "messages": [
            {
                "id": "msg_user_1",
                "role": "user",
                "content": content if content is not None else message_text,
            }
        ],
        "tools": [],
        "context": [],
        "state": {},
        "forwardedProps": forwarded_props or {},
    }


def _parse_sse_events(response: Any) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []

    for line in response.text.splitlines():
        if not line.startswith("data: "):
            continue
        events.append(cast(dict[str, Any], json.loads(line.removeprefix("data: "))))

    return events


def _run_chat(
    client: TestClient,
    message_text: str,
    *,
    session_id: str = "web:desktop:finance-session",
) -> tuple[str, dict[str, Any]]:
    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(session_id),
        json=_runtime_payload(message_text),
    )

    assert response.status_code == 200
    events = _parse_sse_events(response)
    text_and_run_event_types = [
        event["type"]
        for event in events
        if not str(event["type"]).startswith("TOOL_CALL_")
    ]
    assert text_and_run_event_types == [
        "RUN_STARTED",
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
        "RUN_FINISHED",
    ]
    content_event = next(event for event in events if event["type"] == "TEXT_MESSAGE_CONTENT")
    return str(content_event["delta"]), cast(dict[str, Any], events[-1]["result"])


def _period_tuple(message_text: str) -> tuple[str, str, str]:
    period = _extract_report_period(message_text)
    assert period is not None
    return period.period_from, period.period_to, period.label


def test_copilot_orchestrator_stays_below_task_line_budget() -> None:
    """本任务要求 orchestrator 收缩到 900 行以下，避免继续承载共享 helper。"""

    source_path = Path(copilot_orchestrator.__file__)
    line_count = len(source_path.read_text(encoding="utf-8").splitlines())

    assert line_count < 900


@pytest.fixture(autouse=True)
def runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """为每个测试准备隔离数据库，并强制走正式 auth 恢复链路。"""

    monkeypatch.setenv("KEEYA_DATABASE_URL", _seed_runtime_db(tmp_path))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("KEYYA_EXPORT_STORE_DIR", str(tmp_path / "exports"))
    monkeypatch.setattr(
        "keeya_api.application.reporting.verifier_sync_gate.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_pass_decision(),
    )
    reset_engine_cache()
    yield
    reset_engine_cache()


def _verifier_pass_decision() -> SyncVerifierGateDecision:
    return SyncVerifierGateDecision(
        allow_write=True,
        verification_status=VerificationStatus.PASS,
        reason_codes=("verifier_passed",),
        degraded=False,
        provider_error_code=None,
        human_review_required=False,
        evidence={
            "verdict": "PASS",
            "reason_codes": ["verifier_passed"],
            "provider_error_code": None,
            "degraded": False,
            "human_review_required": False,
        },
    )


def test_report_intent_generates_verified_report_artifact_from_main_chat() -> None:
    client = TestClient(create_app())

    text, result = _run_chat(client, "请生成 2026-03 报表")

    assert "已生成" in text
    assert "artifact_id" in text
    assert result["status"] == "completed"
    assert result["reply_kind"] == "report_result"
    assert result["company_id"] == "company_demo"
    assert result["role"] == "finance"
    assert result["job_type"] == "report_generation"
    assert result["task_state"] == "succeeded"
    assert result["verification_status"] in {"PASS", "WARN"}
    assert isinstance(result["job_id"], str)
    preview = result["preview"]
    assert isinstance(preview, dict)
    assert preview["business_result_generated"] is True
    assert preview["response_language"] == "zh"
    assert preview["report_content_language"] == "zh"
    assert isinstance(preview["artifact_ids"], list)
    assert preview["artifact_ids"]
    assert isinstance(preview["detail_url"], str)
    assert preview["detail_url"] == f"/app/artifacts/reports/{preview['artifact_id']}"
    assert "报表详情页" in text
    assert preview["detail_url"] in text
    assert isinstance(preview["reports"], list)
    for report in preview["reports"]:
        assert isinstance(report, dict)
        assert report["detail_url"] == f"/app/artifacts/reports/{report['artifact_id']}"
        assert report["detail_url"] in text

    engine = create_engine(str(os.environ["KEEYA_DATABASE_URL"]))
    with engine.begin() as connection:
        job_row = (
            connection.execute(select(jobs).where(jobs.c.id == result["job_id"]))
            .mappings()
            .one()
        )
        artifact_rows = connection.execute(select(report_artifacts)).mappings().all()
        export_rows = connection.execute(select(export_files)).mappings().all()
    engine.dispose()

    assert job_row["company_id"] == "company_demo"
    assert job_row["job_type"] == "report_generation"
    assert job_row["task_state"] == "succeeded"
    assert len(artifact_rows) == 3
    assert len(export_rows) == 3


def test_report_intent_english_question_returns_english_summary() -> None:
    """英文提问时，Main Chat 报表摘要和结构化语言标记都必须默认英文。"""

    client = TestClient(create_app())

    text, result = _run_chat(client, "I would like to view March 2026 financial reports")

    assert text.startswith("Generated")
    assert "Report detail pages" in text
    assert "已生成" not in text
    assert "报表详情页" not in text
    preview = result["preview"]
    assert isinstance(preview, dict)
    assert preview["response_language"] == "en"
    assert preview["report_content_language"] == "en"


def test_report_intent_chinese_request_english_report_keeps_chinese_outer_reply() -> None:
    """中文请求英文版报表时，外层说明仍中文，报表内容语言标记为英文。"""

    client = TestClient(create_app())

    text, result = _run_chat(client, "我想看2026-03的英文版财务报表")

    assert text.startswith("已生成")
    assert "报表详情页" in text
    assert "Generated" not in text
    preview = result["preview"]
    assert isinstance(preview, dict)
    assert preview["response_language"] == "zh"
    assert preview["report_content_language"] == "en"


def test_explicit_profit_report_intent_generates_only_profit_artifact_from_main_chat() -> None:
    """明确利润报表意图只生成利润表，避免在聊天卡片里展示多余三表。"""

    client = TestClient(create_app())

    _text, result = _run_chat(client, "我想查看2026-03月的利润报表")

    assert result["status"] == "completed"
    assert result["reply_kind"] == "report_result"
    preview = result["preview"]
    assert isinstance(preview, dict)
    assert [report["report_type"] for report in preview["reports"]] == ["pnl"]

    engine = create_engine(str(os.environ["KEEYA_DATABASE_URL"]))
    with engine.begin() as connection:
        artifact_rows = connection.execute(select(report_artifacts)).mappings().all()
        export_rows = connection.execute(select(export_files)).mappings().all()
    engine.dispose()

    assert len(artifact_rows) == 1
    assert len(export_rows) == 1


def test_report_intent_missing_period_asks_one_clarification() -> None:
    client = TestClient(create_app())

    text, result = _run_chat(client, "generate report")

    assert "reporting period" in text
    assert result["status"] == "needs_input"
    assert result["reply_kind"] == "report_period_clarification"
    assert result["reason_code"] == "period_required"
    assert result["response_language"] == "en"
    assert result["report_content_language"] == "en"
    assert "job_id" not in result


def test_report_period_parser_accepts_prd_12_2_period_shapes() -> None:
    """Main Chat 报表意图需要覆盖 12.2 里的月/季/半年/年/自定义期间。"""

    assert _period_tuple("请生成 2026-03 报表") == ("2026-03-01", "2026-03-31", "2026-03")
    assert _period_tuple("generate 2026 Q1 P&L base") == ("2026-01-01", "2026-03-31", "2026-Q1")
    assert _period_tuple("做 2026年下半年 Bilan") == ("2026-07-01", "2026-12-31", "2026-H2")
    assert _period_tuple("生成 2026 年报") == ("2026-01-01", "2026-12-31", "2026")
    assert _period_tuple("生成 2026-01-15 至 2026-02-20 报表") == (
        "2026-01-15",
        "2026-02-20",
        "2026-01-15_2026-02-20",
    )


def test_report_type_parser_accepts_profit_report_aliases() -> None:
    """报表类型解析需要覆盖用户自然说法里的“利润报表”。"""

    assert _extract_report_type("我想查看2026-05月的利润报表") == "pnl"
    assert _extract_report_type("请生成 2026-05 利润报告") == "pnl"
    assert _extract_report_type("show me the May 2026 profit report") == "pnl"
    assert _extract_report_type("请生成 2026-05 报表") == "all"


def test_analysis_intent_uses_controlled_query_and_is_not_business_truth() -> None:
    client = TestClient(create_app())

    text, result = _run_chat(client, "top 5 expenses")

    assert "当前可查询到的流水" in text
    assert "受控只读查询输出" not in text
    assert result["status"] == "completed"
    assert result["reply_kind"] == "analysis_result"
    assert result["business_trustworthy"] is False
    assert result["query_intent"] == "top_expenses"
    assert result["execution_status"] == "succeeded"
    assert result["guardrail_status"] == "allowed"
    assert result["row_count"] == 1


def test_finance_main_chat_answers_requested_natural_language_queries() -> None:
    """财务角色在 Main Chat 中可查询审批、成员和报表数据可用性。"""

    client = TestClient(create_app())

    approval_text, approval_result = _run_chat(client, "我提交了多少个报销审批申请")
    assert approval_result["status"] == "completed"
    assert approval_result["query_intent"] == "expense_claim_approval_count"
    assert approval_result["result_data"][0]["expense_claim_approval_count"] == 1
    assert "在本系统中当前可查询到的报销审批申请有 1 个" in approval_text

    employee_text, employee_result = _run_chat(client, "我们公司有多少人？")
    assert employee_result["status"] == "completed"
    assert employee_result["query_intent"] == "company_employee_count"
    assert employee_result["result_data"][0]["company_user_count"] == 3
    assert employee_result["result_data"][0]["has_multiple_employees"] == 1
    assert "在本系统中当前可查询到你们公司有 3 人" in employee_text
    assert "是否多于" not in employee_text

    report_text, report_result = _run_chat(
        client,
        "目前有哪些月份有报表数据？或可生成报表数据？",
    )
    assert report_result["status"] == "completed"
    assert report_result["query_intent"] == "report_data_availability"
    assert report_result["result_data"][0]["month"] == "2026-03"
    assert report_result["result_data"][0]["generatable_report_types"] == "pnl,bilan,cash_flow"
    assert "2026年目前可生成报表的月份有：3月" in report_text
    assert "利润表、资产负债表、现金流量表" in report_text


def test_employee_main_chat_self_scope_allows_own_approval_and_denies_company_query() -> None:
    """普通员工只能查询本人数据，不能从聊天窗口读取公司级自然语言查询结果。"""

    client = TestClient(create_app())

    own_text, own_result = _run_chat(
        client,
        "我提交了多少个报销审批申请",
        session_id="web:desktop:employee-session",
    )
    assert own_result["status"] == "completed"
    assert own_result["query_intent"] == "expense_claim_approval_count"
    assert own_result["result_data"][0]["expense_claim_approval_count"] == 1
    assert "在本系统中当前可查询到的报销审批申请有 1 个" in own_text

    denied_text, denied_result = _run_chat(
        client,
        "我们公司有多少人？",
        session_id="web:desktop:employee-session",
    )
    assert denied_result["status"] == "blocked"
    assert denied_result["reply_kind"] == "analysis_result"
    assert denied_result["reason_code"] == "analysis_query_scope_not_allowed"
    assert "只能查询本人提交或与本人相关的数据" in denied_text


def test_ocr_intent_without_source_file_blocks_upload_context() -> None:
    client = TestClient(create_app())

    text, result = _run_chat(client, "识别这张发票")

    assert "upload" in text.lower() or "select" in text.lower()
    assert result["status"] == "needs_input"
    assert result["reply_kind"] == "needs_source_file"
    assert result["reason_code"] == "source_file_required"
    assert result["business_trustworthy"] is False
    assert "job_id" not in result


@pytest.mark.parametrize(
    ("message", "expected_topic"),
    [
        ("报销流程是什么", "expense_claim"),
        ("什么是回款审批", "customer_collection"),
        ("怎么做回款审批", "customer_collection"),
        ("什么是外部服务购买 审批", "service_purchase_request"),
        ("怎么进行外部服务购买", "service_purchase_request"),
    ],
)
def test_context_approval_questions_stay_on_model_text_path(
    message: str,
    expected_topic: str,
) -> None:
    client = TestClient(create_app())

    text, result = _run_chat(client, message)

    assert text.strip()
    assert result["status"] == "completed"
    assert result["reply_kind"] in {"plain_text", "model_text"}
    route_evidence = result["intent_route_evidence"]
    assert isinstance(route_evidence, dict)
    assert route_evidence["route_kind"] == "context_question"
    assert route_evidence["module_hint"] == "approvals"
    assert route_evidence["topic"] == expected_topic
    assert route_evidence["side_effect_allowed"] is False
    assert "approval_draft" not in result
    assert "ticket_id" not in result
    assert "job_id" not in result


def test_previous_ocr_issue_with_context_does_not_start_new_ocr() -> None:
    reply = build_copilot_chat_reply(
        auth_context=_auth_context(allowed_actions=["task.view_self", "ocr.confirm"]),
        request_payload={
            "thread_id": "thread_demo_ocr_followup",
            "run_id": "run_demo_ocr_followup",
            "messages": [
                {
                    "id": "msg_assistant_ocr",
                    "role": "assistant",
                    "content": "OCR evidence result: source_file_invoice_1 is in Review.",
                },
                {
                    "id": "msg_user_followup",
                    "role": "user",
                    "content": "刚才的凭证识别的结果不太对",
                },
            ],
            "tools": [],
            "forwardedProps": {},
        },
    )

    assert reply.result["reply_kind"] in {"plain_text", "model_text"}
    route_evidence = reply.result["intent_route_evidence"]
    assert isinstance(route_evidence, dict)
    assert route_evidence["route_kind"] == "context_question"
    assert route_evidence["module_hint"] == "ocr"
    assert route_evidence["intent"] == "review_previous_ocr_result"
    assert route_evidence["side_effect_allowed"] is False
    assert "job_id" not in reply.result
    assert "action_token" not in reply.result


def test_previous_ocr_issue_without_context_asks_for_target() -> None:
    client = TestClient(create_app())

    text, result = _run_chat(client, "刚才的凭证识别有问题")

    assert "upload" in text.lower() or "select" in text.lower()
    assert result["status"] == "needs_input"
    assert result["reply_kind"] == "needs_source_file"
    route_evidence = result["intent_route_evidence"]
    assert isinstance(route_evidence, dict)
    assert route_evidence["route_kind"] == "clarification_required"
    assert route_evidence["module_hint"] == "ocr"
    assert route_evidence["side_effect_allowed"] is False
    assert route_evidence["clarification_reason"] == "target_missing"
    assert "job_id" not in result


def test_invoice_category_question_uses_current_workspace_artifact_context() -> None:
    """右侧助手在凭证详情页追问分类原因时，必须消费当前页结构化凭证上下文。"""

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(
            allowed_actions=["task.view_self", "ocr.confirm", "classification.run"],
        ),
        request_payload={
            **_runtime_payload("当前这个凭证为什么没有分类"),
            "context": [
                {
                    "description": "Current Keeya workspace page context.",
                    "value": {
                        "currentArtifact": {
                            "artifact_id": "invoice_omniva_1",
                            "artifact_type": "invoice",
                            "display_name": "omniva",
                            "module_hint": "ocr",
                            "source_file_id": "source_file_omniva",
                            "status": {
                                "category_state": "missing",
                                "confirmation_status": "confirmed",
                                "invoice_status": "confirmed",
                                "match_state": "unmatched",
                                "verification_status": "PASS",
                            },
                            "summary": {
                                "amount_including_tax": "€22.60",
                                "category": None,
                                "category_display": "—",
                                "invoice_date": "2019-08-14",
                                "invoice_number": "J469660",
                                "supplier_name": "omniva",
                            },
                        }
                    },
                }
            ],
        },
    )

    assert reply.result["reply_kind"] == "invoice_category_context_explanation"
    assert reply.result["status"] == "completed"
    assert reply.result["business_trustworthy"] is False
    assert reply.result["artifact_id"] == "invoice_omniva_1"
    assert reply.result["source_file_id"] == "source_file_omniva"
    assert reply.result["reason_code"] == "invoice_category_missing_context"
    assert "classification_scope_required" not in reply.text
    assert "omniva" in reply.text
    assert "approved" in reply.text
    assert "transaction" in reply.text


def test_transaction_classification_question_uses_current_workspace_artifact_context() -> None:
    """右侧助手在流水详情页追问分类原因时，不能再要求用户补 period。"""

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(
            allowed_actions=["task.view_self", "classification.run"],
        ),
        request_payload={
            **_runtime_payload("这条流水为什么没有分类"),
            "context": [
                {
                    "description": "Current Keeya workspace page context.",
                    "value": {
                        "currentArtifact": {
                            "artifact_id": "txn_aws_1",
                            "artifact_type": "transaction",
                            "display_name": "AWS-2026-03",
                            "module_hint": "reconciliation",
                            "status": {
                                "classification_status": "pending",
                                "reconciliation_status": "unmatched",
                            },
                            "summary": {
                                "amount": "-€120.00",
                                "counterparty_name": "Amazon Web Services",
                                "pcg_code": "6135",
                            },
                        }
                    },
                }
            ],
        },
    )

    assert reply.result["reply_kind"] == "classification_context_explanation"
    assert reply.result["status"] == "completed"
    assert reply.result["business_trustworthy"] is False
    assert reply.result["artifact_id"] == "txn_aws_1"
    assert reply.result["artifact_type"] == "transaction"
    assert reply.result["reason_code"] == "current_artifact_context_available"
    assert "transaction scope or period" not in reply.text
    assert "AWS-2026-03" in reply.text
    assert "pending" in reply.text
    assert "6135" in reply.text


def test_attachment_only_message_reports_auto_dispatched_ocr_job() -> None:
    reply = build_copilot_chat_reply(
        auth_context=_auth_context(allowed_actions=["task.view_self", "ocr.confirm"]),
        request_payload=_runtime_payload(
            "Process the attached finance file.",
            content=[
                {"type": "text", "text": "Process the attached finance file."},
                {
                    "type": "document",
                    "source": {
                        "type": "url",
                        "value": "/source-files/source_file_invoice_1/download",
                        "mimeType": "application/pdf",
                    },
                    "metadata": {
                        "filename": "阿里云3月发票.pdf",
                        "source_file_id": "source_file_invoice_1",
                        "auto_dispatched_job": {
                            "job_id": "job_invoice_ocr_1",
                            "job_type": "invoice_ocr",
                            "task_state": "queued",
                        },
                    },
                },
            ],
        ),
    )

    assert reply.text.strip()
    assert reply.result["status"] == "accepted"
    assert reply.result["reply_kind"] == "ocr_task"
    assert reply.result["source_file_id"] == "source_file_invoice_1"
    assert reply.result["job_id"] == "job_invoice_ocr_1"
    assert reply.result["job_type"] == "invoice_ocr"
    assert reply.result["task_state"] == "queued"
    assert reply.result["business_trustworthy"] is False


def test_attachment_ocr_message_runs_auto_dispatched_invoice_job_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_process_once(
        auth_context: AuthContext,
        job: dict[str, str],
    ) -> copilot_orchestrator._AutoProcessedOcrTask:
        assert auth_context.company_id == "company_demo"
        assert job["job_id"] == "job_invoice_ocr_1"
        return copilot_orchestrator._AutoProcessedOcrTask(
            auto_processing_status="processed",
            auto_processed=True,
            task_state=TaskState.REQUIRES_USER_ACTION.value,
            verification_status=VerificationStatus.WARN.value,
            required_action_type=RequiredActionType.CONFIRM_FIELDS.value,
            business_ref_type="source_file",
            business_ref_id="source_file_invoice_1",
            current_job_item_id="job_item_review_1",
            action_token="action_token_review_1",
            action_expires_at="2026-04-18T00:00:00Z",
            object_version="job_version_2",
            required_actor_role="finance",
            error_code=None,
        )

    monkeypatch.setattr(
        copilot_orchestrator,
        "_process_auto_dispatched_ocr_job_once",
        fake_process_once,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(allowed_actions=["task.view_self", "ocr.confirm"]),
        request_payload=_runtime_payload(
            "帮我识别一下发票",
            content=[
                {"type": "text", "text": "帮我识别一下发票"},
                {
                    "type": "document",
                    "source": {
                        "type": "url",
                        "value": "/source-files/source_file_invoice_1/download",
                        "mimeType": "application/pdf",
                    },
                    "metadata": {
                        "filename": "阿里云3月发票.pdf",
                        "source_file_id": "source_file_invoice_1",
                        "auto_dispatched_job": {
                            "job_id": "job_invoice_ocr_1",
                            "job_type": "invoice_ocr",
                            "task_state": "queued",
                        },
                    },
                },
            ],
        ),
    )

    assert reply.text.strip()
    assert "queued" not in reply.text.lower()
    assert reply.result["status"] == "action_required"
    assert reply.result["reply_kind"] == "ocr_task"
    assert reply.result["auto_processing_status"] == "processed"
    assert reply.result["auto_processed"] is True
    assert reply.result["task_state"] == "requires_user_action"
    assert reply.result["verification_status"] == "WARN"
    assert reply.result["required_action_type"] == "confirm_fields"
    assert reply.result["current_job_item_id"] == "job_item_review_1"
    assert reply.result["action_token"] == "action_token_review_1"
    assert reply.result["business_trustworthy"] is False


def test_attachment_bank_statement_message_runs_auto_dispatched_job_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_process_once(
        auth_context: AuthContext,
        job: dict[str, str],
    ) -> copilot_orchestrator._AutoProcessedOcrTask:
        assert auth_context.company_id == "company_demo"
        assert job["job_type"] == "bank_statement_parse"
        return copilot_orchestrator._AutoProcessedOcrTask(
            auto_processing_status="processed",
            auto_processed=True,
            task_state=TaskState.SUCCEEDED.value,
            verification_status=VerificationStatus.PASS.value,
            required_action_type=None,
            business_ref_type="bank_statement",
            business_ref_id="source_file_statement_1",
            current_job_item_id=None,
            action_token=None,
            action_expires_at=None,
            object_version="job_version_2",
            required_actor_role=None,
            error_code=None,
        )

    monkeypatch.setattr(
        copilot_orchestrator,
        "_process_auto_dispatched_bank_statement_job_once",
        fake_process_once,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(allowed_actions=["task.view_self", "ocr.confirm"]),
        request_payload=_runtime_payload(
            "帮我解析一下这笔流水",
            content=[
                {"type": "text", "text": "帮我解析一下这笔流水"},
                {
                    "type": "document",
                    "source": {
                        "type": "url",
                        "value": "/source-files/source_file_statement_1/download",
                        "mimeType": "text/csv",
                    },
                    "metadata": {
                        "filename": "fr_bank_statement_demo.csv",
                        "source_file_id": "source_file_statement_1",
                        "auto_dispatched_job": {
                            "job_id": "job_bank_statement_1",
                            "job_type": "bank_statement_parse",
                            "task_state": "queued",
                        },
                    },
                },
            ],
        ),
    )

    assert reply.text.strip()
    assert "queued" not in reply.text.lower()
    assert reply.result["status"] == "completed"
    assert reply.result["reply_kind"] == "bank_statement_task"
    assert reply.result["job_type"] == "bank_statement_parse"
    assert reply.result["auto_processing_status"] == "processed"
    assert reply.result["auto_processed"] is True
    assert reply.result["task_state"] == "succeeded"
    assert reply.result["verification_status"] == "PASS"
    assert reply.result["business_trustworthy"] is False


def test_previous_attachment_does_not_route_plain_followup_to_ocr() -> None:
    reply = build_copilot_chat_reply(
        auth_context=_auth_context(allowed_actions=["task.view_self", "ocr.confirm"]),
        request_payload={
            "thread_id": "thread_demo_1",
            "run_id": "run_demo_1",
            "messages": [
                {
                    "id": "msg_user_with_attachment",
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Process the attached finance file."},
                        {
                            "type": "document",
                            "source": {
                                "type": "url",
                                "value": "/source-files/source_file_invoice_1/download",
                                "mimeType": "application/pdf",
                            },
                            "metadata": {
                                "source_file_id": "source_file_invoice_1",
                                "auto_dispatched_job": {
                                    "job_id": "job_invoice_ocr_1",
                                    "job_type": "invoice_ocr",
                                    "task_state": "queued",
                                },
                            },
                        },
                    ],
                },
                {
                    "id": "msg_assistant_1",
                    "role": "assistant",
                    "content": "OCR intake accepted for the attached file.",
                },
                {
                    "id": "msg_user_followup",
                    "role": "user",
                    "content": "Thanks, what else can you help with?",
                },
            ],
            "tools": [],
            "forwardedProps": {},
        },
    )

    assert reply.result["reply_kind"] == "plain_text"
    assert "source_file_id" not in reply.result


def test_forecast_intent_routes_to_forecast_without_nl2sql() -> None:
    client = TestClient(create_app())

    text, result = _run_chat(client, "forecast next month cash flow")

    assert "not included in this public distribution" in text.lower()
    assert result["status"] == "blocked"
    assert result["reply_kind"] == "forecast_handoff"
    assert result["reason_code"] == "forecast_gateway_required"
    assert result["business_trustworthy"] is False
    assert "query_intent" not in result


def test_report_intent_without_permission_fails_closed() -> None:
    reply = build_copilot_chat_reply(
        auth_context=_auth_context(allowed_actions=["task.view_self"]),
        request_payload=_runtime_payload("generate March 2026 report"),
    )

    assert reply.result["status"] == "blocked"
    assert reply.result["reply_kind"] == "permission_denied"
    assert reply.result["reason_code"] == "report_generate_not_allowed"
    assert reply.result["business_trustworthy"] is False
    assert "job_id" not in reply.result


def _auth_context(*, allowed_actions: list[str]) -> AuthContext:
    """构造可直接调用应用服务的最小鉴权上下文。"""

    return AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=allowed_actions,
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.PARTIAL_MASK,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("test:desktop:copilot", Channel.DESKTOP),
        request_source=RequestSource.CHAT,
        share_scope=None,
    )
