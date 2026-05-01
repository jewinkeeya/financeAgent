"""审批邮件发送适配层测试。

覆盖两个核心成功路径：
1. 阿里云邮件通道在接口成功响应时返回 True；
2. 审批通知计划能解析公司成员邮箱并触发发送。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from importlib import import_module
from os import environ
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import create_engine, select

import keeya_api.application.approval_mail_delivery as approval_mail_delivery
from keeya_api.application.approval_mail_delivery import (
    AliyunDmMailSenderService,
    SwitchableMailSenderService,
    retry_due_approval_email_notifications,
    send_approval_email_notifications,
)
from keeya_api.application.approval_teams_sync import refresh_team_bot_approval_card_for_ticket
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_contracts.shared import ApprovalNotificationPlanContract
from migrations.schema import (
    approval_notify_log,
    approval_tickets,
    companies,
    metadata,
    notification_logs,
    notifications,
    user_company_access,
    users,
)


def test_approval_mail_delivery_facade_is_split_into_focused_modules() -> None:
    """审批邮件 facade 应拆出配置、发送器、模板和收件人解析模块。"""

    split_modules = {
        "config": "keeya_api.application.approval_mail_delivery_config",
        "sender": "keeya_api.application.approval_mail_delivery_sender",
        "template": "keeya_api.application.approval_mail_delivery_template",
        "recipients": "keeya_api.application.approval_mail_delivery_recipients",
        "config_yaml": "keeya_api.application.approval_mail_delivery_config_yaml",
    }

    loaded_modules = {name: import_module(path) for name, path in split_modules.items()}

    assert hasattr(loaded_modules["config"], "load_aliyun_mail_config")
    assert hasattr(loaded_modules["sender"], "AliyunDmMailSenderService")
    assert hasattr(loaded_modules["template"], "build_approval_mail_subject")
    assert hasattr(loaded_modules["recipients"], "load_receiver_email_map")
    assert hasattr(loaded_modules["config_yaml"], "parse_simple_yaml_mapping")


def test_approval_mail_delivery_config_parser_split_line_count_gate() -> None:
    """配置主文件必须把 YAML/env helper 移出，避免继续膨胀到业务解析混杂。"""

    application_dir = Path(approval_mail_delivery.__file__).parent
    config_source = application_dir.joinpath("approval_mail_delivery_config.py").read_text(
        encoding="utf-8"
    )
    parser_source = application_dir.joinpath("approval_mail_delivery_config_yaml.py").read_text(
        encoding="utf-8"
    )

    assert len(config_source.splitlines()) < 400
    assert "def parse_simple_yaml_mapping" not in config_source
    assert "def parse_simple_yaml_mapping" in parser_source


def _seed_approval_mail_runtime_db(tmp_path: Path) -> str:
    """初始化审批邮件测试所需的最小运行时数据。"""
    database_url = f"sqlite:///{tmp_path / 'approval_mail_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)

    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert().values(
                id="user_employee_1",
                email="employee@example.com",
                name="Demo Employee",
            )
        )
        connection.execute(
            user_company_access.insert().values(
                id="access_employee_1",
                company_id="company_demo",
                user_id="user_employee_1",
                role="employee",
            )
        )

    engine.dispose()
    return database_url


@pytest.fixture()
def approval_mail_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """为审批邮件测试准备独立数据库。"""
    database_url = _seed_approval_mail_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    yield
    reset_engine_cache()


def test_aliyun_mail_sender_returns_true_when_rpc_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """阿里云 DirectMail（Direct Mail，阿里云邮件推送）响应成功时应返回 True。"""
    monkeypatch.setenv("KEEYA_ALIYUN_MAIL_ENABLED", "true")
    monkeypatch.setenv("KEEYA_ALIYUN_ACCESS_KEY_ID", "test-ak")
    monkeypatch.setenv("KEEYA_ALIYUN_ACCESS_KEY_SECRET", "test-sk")
    monkeypatch.setenv("KEEYA_ALIYUN_REGION_ID", "cn-hangzhou")
    monkeypatch.setenv("KEEYA_ALIYUN_MAIL_ACCOUNT_NAME", "noreply@example.com")

    captured: dict[str, object] = {}

    def _fake_post(
        url: str,
        *,
        data: dict[str, str],
        timeout: float,
    ) -> httpx.Response:
        captured["url"] = url
        captured["data"] = data
        captured["timeout"] = timeout
        return httpx.Response(status_code=200, json={"RequestId": "req-demo"})

    monkeypatch.setattr(
        "keeya_api.application.approval_mail_delivery_sender.httpx.post",
        _fake_post,
    )

    sender = AliyunDmMailSenderService()
    sent = sender.send(
        "employee@example.com",
        "审批通过通知",
        "<p>您的审批已通过。</p>",
    )

    assert sent is True
    assert captured["url"] == "https://dm.aliyuncs.com/"
    payload = captured["data"]
    assert isinstance(payload, dict)
    assert payload["Action"] == "SingleSendMail"
    assert payload["ToAddress"] == "employee@example.com"
    assert payload["Subject"] == "审批通过通知"
    assert "Signature" in payload


def test_aliyun_mail_sender_sends_real_email_when_enabled() -> None:
    """开启真实发送门禁后，测试会实际调用阿里云发送邮件。"""
    # 这个测试默认跳过，避免 CI / 本地误发邮件。
    # 门禁优先读取环境变量，未设置时回退到 application-local.yml。
    local_config = approval_mail_delivery._load_local_mail_config()
    run_flag = environ.get("KEEYA_RUN_REAL_MAIL_TEST")
    if run_flag is None or not run_flag.strip():
        run_flag = approval_mail_delivery._read_string_from_config(
            local_config,
            paths=(("approval_mail", "real_test", "enabled"),),
        )
    if str(run_flag).strip().lower() not in {"1", "true", "yes", "on"}:
        pytest.skip(
            "real mail test is disabled "
            "(set KEEYA_RUN_REAL_MAIL_TEST=true "
            "or approval_mail.real_test.enabled=true in application-local.yml)"
        )

    to_address = environ.get("KEEYA_REAL_MAIL_TO")
    if to_address is None or not to_address.strip():
        to_address = approval_mail_delivery._read_string_from_config(
            local_config,
            paths=(
                ("approval_mail", "real_test", "to"),
                ("approval_mail", "real_test", "to_address"),
            ),
        )
    if to_address is None:
        pytest.skip(
            "missing real recipient "
            "(set KEEYA_REAL_MAIL_TO or approval_mail.real_test.to in application-local.yml)"
        )

    sender = AliyunDmMailSenderService()
    if not sender._config.is_available:
        pytest.skip(
            "aliyun mail config is unavailable "
            "(fill aliyun.mail.access-key-id/"
            "access-key-secret/account-name in application-local.yml "
            "or equivalent env vars)"
        )

    sent = sender.send(
        to_address.strip(),
        f"[RealMailTest] approval-mail-{uuid4()}",
        "<p>Keeya approval real mail test.</p>",
    )
    assert sent is True


def test_send_approval_email_notifications_successfully_dispatches(
    approval_mail_runtime_db: None,
) -> None:
    """审批邮件通知计划应能解析成员邮箱并成功调用发送器。"""

    class _CollectingSender:
        """测试专用发送器，记录发送请求并始终返回成功。"""

        def __init__(self) -> None:
            self.requests: list[tuple[str, str, str]] = []

        def send(self, to_address: str, subject: str, html_body: str) -> bool:
            self.requests.append((to_address, subject, html_body))
            return True

    sender = _CollectingSender()
    notification = ApprovalNotificationPlanContract(
        notification_id="approval_notice:test_1",
        ticket_id="approval_expense_demo_1",
        event_type="approval.approved",
        channel="email",
        receiver="user_employee_1",
        status="queued",
        retry_count=0,
        sent_at="2026-04-15T09:00:00Z",
        summary="Expense reimbursement approval passed.",
        ticket_type="expense",
        amount_minor=12345,
        currency="EUR",
        current_status="approved",
        handler_id="user_finance_1",
        handled_at="2026-04-15T08:59:00Z",
        next_action="review_approval_status",
        locale="en-US",
    )

    send_approval_email_notifications(
        company_id="company_demo",
        notifications=[notification],
        sender=sender,
    )

    assert len(sender.requests) == 1
    to_address, subject, html_body = sender.requests[0]
    assert to_address == "employee@example.com"
    assert "approval_expense_demo_1" in subject
    assert "Expense reimbursement approval passed." in html_body
    assert "123.45 EUR" in html_body
    assert "user_finance_1" in html_body
    with get_engine().begin() as connection:
        rows = connection.execute(select(approval_notify_log)).mappings().all()
    assert len(rows) == 1
    assert rows[0]["ticket_id"] == "approval_expense_demo_1"
    assert rows[0]["status"] == "sent"


def test_send_approval_email_notifications_persists_log_and_dedupes_success(
    approval_mail_runtime_db: None,
) -> None:
    """审批结果邮件成功发送后，应写入等价 approval_notify_log 且重复执行不重发。"""

    class _CollectingSender:
        """测试专用发送器，记录真实发送次数。"""

        def __init__(self) -> None:
            self.requests: list[tuple[str, str, str]] = []

        def send(self, to_address: str, subject: str, html_body: str) -> bool:
            self.requests.append((to_address, subject, html_body))
            return True

    sender = _CollectingSender()
    notification = ApprovalNotificationPlanContract(
        notification_id="approval_notice:collection_success",
        ticket_id="approval_collection_notify_success_1",
        event_type="approval.approved",
        channel="email",
        receiver="user_employee_1",
        status="queued",
        retry_count=0,
        sent_at="2026-04-15T09:00:00Z",
        summary="Customer collection approval passed.",
    )

    send_approval_email_notifications(
        company_id="company_demo",
        notifications=[notification],
        sender=sender,
    )
    send_approval_email_notifications(
        company_id="company_demo",
        notifications=[notification],
        sender=sender,
    )

    with get_engine().begin() as connection:
        notification_rows = connection.execute(select(notifications)).mappings().all()
        log_rows = connection.execute(
            select(notification_logs).order_by(notification_logs.c.delivery_attempt)
        ).mappings().all()

    assert len(sender.requests) == 1
    assert len(notification_rows) == 1
    assert notification_rows[0]["job_type"] == "approval_result_notification"
    assert notification_rows[0]["object_type"] == "approval_ticket"
    assert notification_rows[0]["object_id"] == "approval_collection_notify_success_1"
    assert notification_rows[0]["event_type"] == "approval.approved"
    assert notification_rows[0]["channel"] == "email"
    assert notification_rows[0]["recipient_id"] == "user_employee_1"
    assert [row["delivery_status"] for row in log_rows] == ["queued", "sent"]
    assert [row["delivery_attempt"] for row in log_rows] == [0, 1]
    assert log_rows[-1]["delivered_at"] is not None


def test_send_approval_email_notifications_retries_failed_log_with_same_dedupe_key(
    approval_mail_runtime_db: None,
) -> None:
    """审批结果邮件失败后，应保留失败原因并用同一 dedupe_key 重试成功。"""

    class _FlakySender:
        """第一次失败、第二次成功的测试发送器。"""

        def __init__(self) -> None:
            self.requests: list[str] = []
            self.outcomes = [False, True]

        def send(self, to_address: str, subject: str, html_body: str) -> bool:
            self.requests.append(to_address)
            return self.outcomes.pop(0)

    sender = _FlakySender()
    notification = ApprovalNotificationPlanContract(
        notification_id="approval_notice:collection_retry",
        ticket_id="approval_collection_notify_retry_1",
        event_type="approval.rejected",
        channel="email",
        receiver="user_employee_1",
        status="queued",
        retry_count=0,
        sent_at="2026-04-15T09:00:00Z",
        summary="Customer collection approval rejected.",
    )
    base_now = datetime(2026, 4, 15, 9, 0, tzinfo=UTC)

    send_approval_email_notifications(
        company_id="company_demo",
        notifications=[notification],
        sender=sender,
        now=base_now,
    )
    send_approval_email_notifications(
        company_id="company_demo",
        notifications=[notification],
        sender=sender,
        now=base_now + timedelta(minutes=1),
    )
    send_approval_email_notifications(
        company_id="company_demo",
        notifications=[notification],
        sender=sender,
        now=base_now + timedelta(minutes=5, seconds=1),
    )

    with get_engine().begin() as connection:
        notification_rows = connection.execute(select(notifications)).mappings().all()
        log_rows = connection.execute(
            select(notification_logs).order_by(notification_logs.c.delivery_attempt)
        ).mappings().all()

    assert sender.requests == ["employee@example.com", "employee@example.com"]
    assert len(notification_rows) == 1
    assert len({row["dedupe_key"] for row in log_rows}) == 1
    assert [row["delivery_status"] for row in log_rows] == ["queued", "failed", "sent"]
    assert [row["delivery_attempt"] for row in log_rows] == [0, 1, 2]
    assert log_rows[1]["error_code"] == "mail_send_failed"
    assert log_rows[-1]["delivery_status"] == "sent"


def test_send_approval_email_notifications_limits_failed_delivery_to_two_retries(
    approval_mail_runtime_db: None,
) -> None:
    """审批邮件失败后只自动重试两次，且重试窗口使用不同间隔。"""

    class _FailingSender:
        """测试专用发送器，模拟邮件服务持续失败。"""

        def __init__(self) -> None:
            self.requests: list[str] = []

        def send(self, to_address: str, subject: str, html_body: str) -> bool:
            self.requests.append(to_address)
            return False

    sender = _FailingSender()
    notification = ApprovalNotificationPlanContract(
        notification_id="approval_notice:collection_retry_limit",
        ticket_id="approval_collection_notify_retry_limit_1",
        event_type="approval.rejected",
        channel="email",
        receiver="user_employee_1",
        status="queued",
        retry_count=0,
        sent_at="2026-04-15T09:00:00Z",
        summary="Customer collection approval rejected.",
    )
    base_now = datetime(2026, 4, 15, 9, 0, tzinfo=UTC)

    send_approval_email_notifications(
        company_id="company_demo",
        notifications=[notification],
        sender=sender,
        now=base_now,
    )
    send_approval_email_notifications(
        company_id="company_demo",
        notifications=[notification],
        sender=sender,
        now=base_now + timedelta(minutes=5, seconds=1),
    )
    send_approval_email_notifications(
        company_id="company_demo",
        notifications=[notification],
        sender=sender,
        now=base_now + timedelta(minutes=35, seconds=2),
    )
    send_approval_email_notifications(
        company_id="company_demo",
        notifications=[notification],
        sender=sender,
        now=base_now + timedelta(hours=2),
    )

    with get_engine().begin() as connection:
        log_rows = connection.execute(
            select(notification_logs).order_by(notification_logs.c.delivery_attempt)
        ).mappings().all()

    assert sender.requests == [
        "employee@example.com",
        "employee@example.com",
        "employee@example.com",
    ]
    assert [row["delivery_status"] for row in log_rows] == [
        "queued",
        "failed",
        "failed",
        "final_failed",
    ]
    assert [row["delivery_attempt"] for row in log_rows] == [0, 1, 2, 3]


def test_retry_due_approval_email_notifications_replays_persisted_failed_log(
    approval_mail_runtime_db: None,
) -> None:
    """审批邮件 retry tick 应从持久化失败日志中恢复发送。"""

    class _FlakySender:
        """第一次失败、重试成功的测试发送器。"""

        def __init__(self) -> None:
            self.requests: list[str] = []
            self.outcomes = [False, True]

        def send(self, to_address: str, subject: str, html_body: str) -> bool:
            self.requests.append(to_address)
            return self.outcomes.pop(0)

    sender = _FlakySender()
    notification = ApprovalNotificationPlanContract(
        notification_id="approval_notice:persisted_retry",
        ticket_id="approval_collection_notify_persisted_retry_1",
        event_type="approval.rejected",
        channel="email",
        receiver="user_employee_1",
        status="queued",
        retry_count=0,
        sent_at="2026-04-15T09:00:00Z",
        summary="Customer collection approval rejected.",
    )
    base_now = datetime(2026, 4, 15, 9, 0, tzinfo=UTC)

    send_approval_email_notifications(
        company_id="company_demo",
        notifications=[notification],
        sender=sender,
        now=base_now,
    )
    early_processed = retry_due_approval_email_notifications(
        sender=sender,
        now=base_now + timedelta(minutes=1),
    )
    due_processed = retry_due_approval_email_notifications(
        sender=sender,
        now=base_now + timedelta(minutes=5, seconds=1),
    )

    with get_engine().begin() as connection:
        log_rows = connection.execute(
            select(notification_logs).order_by(notification_logs.c.delivery_attempt)
        ).mappings().all()

    assert early_processed == 0
    assert due_processed == 1
    assert sender.requests == ["employee@example.com", "employee@example.com"]
    assert [row["delivery_status"] for row in log_rows] == ["queued", "failed", "sent"]


def test_refresh_team_bot_collection_result_persists_team_notification_log(
    approval_mail_runtime_db: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Teams 来源回款审批结果刷新后，应额外写入 team_bot 通知日志。"""

    with get_engine().begin() as connection:
        connection.execute(
            approval_tickets.insert().values(
                id="approval_collection_team_notify_1",
                company_id="company_demo",
                ticket_type="customer_collection",
                source_doc_id="collection_receipt_team_notify_1",
                status="closed",
                current_node="archived",
                applicant_id="user_employee_1",
                amount_minor=20_000,
                currency="EUR",
                source_channel="team_bot",
            )
        )

    refresh_calls: list[dict[str, str]] = []

    def _fake_bridge_refresh(*, company_id: str, ticket_id: str) -> None:
        refresh_calls.append({"company_id": company_id, "ticket_id": ticket_id})

    monkeypatch.setattr(
        "keeya_api.teams.approval_card_bridge.refresh_team_bot_approval_card_for_ticket",
        _fake_bridge_refresh,
    )

    refresh_team_bot_approval_card_for_ticket(
        company_id="company_demo",
        ticket_id="approval_collection_team_notify_1",
    )

    with get_engine().begin() as connection:
        notification_row = connection.execute(select(notifications)).mappings().one()
        log_rows = connection.execute(
            select(notification_logs).order_by(notification_logs.c.delivery_attempt)
        ).mappings().all()

    assert refresh_calls == [
        {
            "company_id": "company_demo",
            "ticket_id": "approval_collection_team_notify_1",
        }
    ]
    assert notification_row["job_type"] == "approval_result_notification"
    assert notification_row["object_id"] == "approval_collection_team_notify_1"
    assert notification_row["event_type"] == "approval.approved"
    assert notification_row["channel"] == "team_bot"
    assert notification_row["recipient_id"] == "user_employee_1"
    assert [row["delivery_status"] for row in log_rows] == ["queued", "sent"]
    assert [row["delivery_attempt"] for row in log_rows] == [0, 1]


def test_switchable_mail_sender_uses_provider_from_local_yaml(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """未配置环境变量时，应从本地 YAML 读取 provider 并选择对应通道。"""
    config_file = tmp_path / "application-local.yml"
    config_file.write_text(
        "\n".join(
            [
                "workflow:",
                "  mail:",
                "    provider: smtp",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("KEEYA_APPROVAL_MAIL_CONFIG_FILE", str(config_file))
    monkeypatch.delenv("KEEYA_APPROVAL_MAIL_PROVIDER", raising=False)

    class _AliyunSender:
        def __init__(self) -> None:
            self.calls = 0

        def send(self, to_address: str, subject: str, html_body: str) -> bool:
            self.calls += 1
            return True

    class _SmtpSender:
        def __init__(self) -> None:
            self.calls = 0

        def send(self, to_address: str, subject: str, html_body: str) -> bool:
            self.calls += 1
            return True

    aliyun_sender = _AliyunSender()
    smtp_sender = _SmtpSender()
    sender = SwitchableMailSenderService(
        aliyun_sender=aliyun_sender,
        smtp_sender=smtp_sender,
    )

    sent = sender.send("employee@example.com", "provider test", "<p>ok</p>")

    assert sent is True
    assert aliyun_sender.calls == 0
    assert smtp_sender.calls == 1


def test_load_local_mail_config_reads_backend_config_when_running_from_repo_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """仓库根目录启动时，审批邮件配置也应回退到 `backend/config/application-local.yml`。"""

    # 中文注释：审批邮件和 Teams secret storage 共用同一份本地 YAML，
    # 如果只修复前者而忽略这里，后续从 repo root 启动时邮件配置仍会“看起来像没配置”。
    config_file = tmp_path / "backend" / "config" / "application-local.yml"
    config_file.parent.mkdir(parents=True, exist_ok=True)
    config_file.write_text(
        "\n".join(
            [
                "workflow:",
                "  mail:",
                "    provider: smtp",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.delenv("KEEYA_APPROVAL_MAIL_CONFIG_FILE", raising=False)
    monkeypatch.chdir(tmp_path)

    config = approval_mail_delivery._load_local_mail_config()

    assert (
        approval_mail_delivery._read_string_from_config(
            config,
            paths=(("workflow", "mail", "provider"),),
        )
        == "smtp"
    )


def test_aliyun_mail_sender_reads_credentials_from_local_yaml(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """阿里云发送器应支持从本地 YAML 读取密钥与发信配置。"""
    config_file = tmp_path / "application-local.yml"
    config_file.write_text(
        "\n".join(
            [
                "aliyun:",
                "  mail:",
                "    enabled: true",
                "    access-key-id: local-ak",
                "    access-key-secret: local-sk",
                "    region-id: cn-hangzhou",
                "    account-name: noreply@example.com  # 发件人邮箱",
                "    from-alias: Keeya审批系统",
                "    endpoint: https://dm.aliyuncs.com/",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("KEEYA_APPROVAL_MAIL_CONFIG_FILE", str(config_file))
    monkeypatch.delenv("KEEYA_ALIYUN_MAIL_ENABLED", raising=False)
    monkeypatch.delenv("KEEYA_ALIYUN_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("KEEYA_ALIYUN_ACCESS_KEY_SECRET", raising=False)
    monkeypatch.delenv("KEEYA_ALIYUN_MAIL_ACCOUNT_NAME", raising=False)
    monkeypatch.delenv("KEEYA_ALIYUN_REGION_ID", raising=False)

    captured_payload: dict[str, str] = {}

    def _fake_post(
        url: str,
        *,
        data: dict[str, str],
        timeout: float,
    ) -> httpx.Response:
        assert url == "https://dm.aliyuncs.com/"
        assert timeout == 10.0
        captured_payload.update(data)
        return httpx.Response(status_code=200, json={"RequestId": "req-local-yaml"})

    monkeypatch.setattr(
        "keeya_api.application.approval_mail_delivery_sender.httpx.post",
        _fake_post,
    )

    sender = AliyunDmMailSenderService()
    sent = sender.send("employee@example.com", "local yaml test", "<p>ok</p>")

    assert sent is True
    assert captured_payload["AccessKeyId"] == "local-ak"
    assert captured_payload["AccountName"] == "noreply@example.com"
    assert captured_payload["ToAddress"] == "employee@example.com"
    assert "Signature" in captured_payload
