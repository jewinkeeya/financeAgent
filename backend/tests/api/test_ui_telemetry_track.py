from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from keeya_api.app import create_app


def _auth_headers(
    *,
    role: str = "finance",
    channel: str = "desktop",
    company_id: str = "company_demo",
) -> dict[str, str]:
    # UI telemetry 入口必须依赖服务端恢复出的 AuthContext，而不是
    # 只相信前端 payload；测试用本地鉴权头模拟桌面端/Teams Bot 的最小身份边界。
    return {
        "X-Keeya-Local-Actor-Id": "user_finance_1",
        "X-Keeya-Local-User-Id": "user_finance_1",
        "X-Keeya-Local-Role": role,
        "X-Keeya-Local-Channel": channel,
        "X-Keeya-Local-Company-Id": company_id,
        "X-Keeya-Request-Source": "page_action",
    }


def _valid_payload(**overrides: object) -> dict[str, object]:
    # payload 固定使用 PRD 15 的必填字段，避免测试误把后端任务
    # TelemetryEventContract 的 job/task 字段当成前端轻量探针的输入契约。
    payload: dict[str, object] = {
        "event_id": "evt-ui-001",
        "event_type": "artifact_export_clicked",
        "occurred_at": "2026-04-16T08:30:00Z",
        "company_ref": "company_demo",
        "role": "finance",
        "channel": "desktop",
        "module": "reporting",
        "task_id": "job_report_1",
        "business_ref_type": "report_artifact",
        "business_ref_id": "artifact_1",
        "context": {
            "action_name": "export_pdf",
            "surface": "report_center",
        },
    }
    payload.update(overrides)
    return payload


def _extract_ui_events(caplog: pytest.LogCaptureFixture) -> list[dict[str, object]]:
    # 埋点入口当前只允许写结构化日志，不允许悄悄写业务事实表；
    # 因此测试直接检查日志 payload，守住“执行成功不等于业务真相落库”的边界。
    events: list[dict[str, object]] = []
    for record in caplog.records:
        if record.msg != "ui_telemetry %s" or not record.args:
            continue
        event = record.args[0] if isinstance(record.args, tuple) else record.args
        if isinstance(event, dict):
            events.append(event)
    return events


@pytest.mark.parametrize(
    "event_type",
    [
        "ui.action",
        "artifact_export_clicked",
        "notification_opened",
        "open_desktop_from_bot",
        "handoff_to_finance_desktop",
    ],
)
def test_track_ui_telemetry_accepts_prd_ui_event_types(
    caplog: pytest.LogCaptureFixture,
    event_type: str,
) -> None:
    # PRD 15 要求这些 UI 事件至少可被后端接收；测试同时确认
    # role 使用前端埋点口径 finance，而不是内部鉴权枚举 finance。
    """
    测试说明：
    测试场景标识：
    test_track_ui_telemetry_accepts_prd_ui_event_types
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(create_app())
    caplog.set_level(logging.INFO)

    response = client.post(
        "/api/telemetry/track",
        json=_valid_payload(event_type=event_type),
        headers=_auth_headers(),
    )

    assert response.status_code == 202
    assert response.json() == {"accepted": True, "event_id": "evt-ui-001"}
    events = _extract_ui_events(caplog)
    assert len(events) == 1
    assert events[0]["event_type"] == event_type
    assert events[0]["company_ref"] == "company_demo"
    assert events[0]["role"] == "finance"
    assert events[0]["channel"] == "desktop"
    assert events[0]["module"] == "reporting"


@pytest.mark.parametrize("missing_field", ["company_ref", "role", "channel"])
def test_track_ui_telemetry_rejects_missing_scope_fields_without_logging(
    caplog: pytest.LogCaptureFixture,
    missing_field: str,
) -> None:
    # company/role/channel 是租户与角色归因的最小边界，缺失时
    # 不能降级为匿名日志，否则后续漏斗会把不可归属事件混入正常观测。
    """
    测试说明：
    测试场景标识：
    test_track_ui_telemetry_rejects_missing_scope_fields_without_logging
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(create_app())
    payload = _valid_payload()
    payload.pop(missing_field)

    response = client.post(
        "/api/telemetry/track",
        json=payload,
        headers=_auth_headers(),
    )

    assert response.status_code == 422
    assert _extract_ui_events(caplog) == []


@pytest.mark.parametrize(
    ("payload_override", "detail"),
    [
        (
            {"company_ref": "other_company"},
            "request company_ref does not match auth context",
        ),
        ({"role": "owner"}, "request role does not match auth context"),
        ({"channel": "team_bot"}, "request channel does not match auth context"),
    ],
)
def test_track_ui_telemetry_rejects_obvious_scope_forgery_without_logging(
    caplog: pytest.LogCaptureFixture,
    payload_override: dict[str, object],
    detail: str,
) -> None:
    # 前端 payload 可以被伪造，服务端必须用 AuthContext 二次比对；
    # 被拒绝的事件不写入日志，避免攻击流量污染正常 UI 行为指标。
    """
    测试说明：
    测试场景标识：
    test_track_ui_telemetry_rejects_obvious_scope_forgery_without_logging
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(create_app())
    caplog.set_level(logging.INFO)

    response = client.post(
        "/api/telemetry/track",
        json=_valid_payload(**payload_override),
        headers=_auth_headers(),
    )

    assert response.status_code == 403
    assert response.json()["detail"] == detail
    assert _extract_ui_events(caplog) == []


def test_track_ui_telemetry_logs_only_allowlisted_sanitized_context(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # UI 埋点上下文容易夹带金额、客户名、原始文本或文件内容；
    # 后端只保留 allowlist 的低敏归因字段，保护日志不变成业务明细副本。
    """
    测试说明：
    测试场景标识：
    test_track_ui_telemetry_logs_only_allowlisted_sanitized_context
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(create_app())
    caplog.set_level(logging.INFO)

    response = client.post(
        "/api/telemetry/track",
        json=_valid_payload(
            context={
                "action_name": "export_pdf",
                "surface": "report_center",
                "latency_ms": 42,
                "amount": "1200.00",
                "customer_name": "ACME SARL",
                "raw_text": "invoice text with customer details",
                "file_content": "base64-pdf-content",
            }
        ),
        headers=_auth_headers(),
    )

    assert response.status_code == 202
    events = _extract_ui_events(caplog)
    assert len(events) == 1
    assert events[0]["context"] == {
        "action_name": "export_pdf",
        "surface": "report_center",
        "latency_ms": 42,
    }
    serialized_event = str(events[0])
    assert "1200.00" not in serialized_event
    assert "ACME SARL" not in serialized_event
    assert "invoice text with customer details" not in serialized_event
    assert "base64-pdf-content" not in serialized_event
