from __future__ import annotations

from pathlib import Path

from keeya_api.auth.policy import parse_session_identifier
from keeya_api.memory.short_term_runtime import (
    finalize_chat_memory_context,
    prepare_chat_memory_context,
)
from keeya_api.memory.topics import parse_topic_file
from keeya_contracts.auth import AuthContext, ShareScopeContract
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
)


def test_finalize_chat_memory_context_promotes_explicit_feedback_topics(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_finalize_chat_memory_context_promotes_explicit_feedback_topics
    确认主聊天 turn 结束后，显式用户偏好会自动沉淀到 `topics/feedback/*.md`，
    并同步刷新 `MEMORY.md` feedback section。
    """

    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path / "memory-runtime"))

    preparation = prepare_chat_memory_context(
        auth_context=_auth_context(),
        request_payload={},
        user_message="以后请用中文回答，回复尽量简洁，不要在结尾总结。",
        occurred_at="2026-04-21T08:00:00Z",
    )

    finalize_chat_memory_context(preparation, assistant_reply="收到。")

    feedback_files = sorted(_company_root(tmp_path).joinpath("topics", "feedback").glob("*.md"))
    descriptions = {
        str(parse_topic_file(path)[0].get("description", "")) for path in feedback_files
    }
    memory_index = _company_root(tmp_path).joinpath("MEMORY.md").read_text(encoding="utf-8")

    assert len(feedback_files) >= 2
    assert any("Chinese" in description or "中文" in description for description in descriptions)
    assert any("concise" in description or "简洁" in description for description in descriptions)
    assert any("summary" in description or "总结" in description for description in descriptions)
    assert "## feedback" in memory_index
    assert any(path.name in memory_index for path in feedback_files)


def test_finalize_chat_memory_context_promotes_project_constraint_topic(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_finalize_chat_memory_context_promotes_project_constraint_topic
    确认显式项目约束会被晋升到 `topics/project/*.md`，而不是只留在 session working set。
    """

    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path / "memory-runtime"))

    preparation = prepare_chat_memory_context(
        auth_context=_auth_context(),
        request_payload={},
        user_message="本项目必须统一走真实数据库，不能用 mock DB。",
        occurred_at="2026-04-21T08:10:00Z",
    )

    finalize_chat_memory_context(preparation, assistant_reply="我会按这个约束执行。")

    project_files = sorted(_company_root(tmp_path).joinpath("topics", "project").glob("*.md"))
    project_contents = [path.read_text(encoding="utf-8") for path in project_files]
    memory_index = _company_root(tmp_path).joinpath("MEMORY.md").read_text(encoding="utf-8")

    assert len(project_files) == 1
    assert "真实数据库" in project_contents[0]
    assert "mock DB" in project_contents[0]
    assert "## project" in memory_index
    assert project_files[0].name in memory_index


def test_finalize_chat_memory_context_promotes_explicit_rule_topic_when_allowed(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_finalize_chat_memory_context_promotes_explicit_rule_topic_when_allowed
    确认聊天里的显式“以后默认这样分类”规则，在具备 `memory.rule_write`
    时会自动落成 `topics/rules/*.md`。
    """

    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path / "memory-runtime"))

    preparation = prepare_chat_memory_context(
        auth_context=_auth_context(allowed_actions=("analysis.query", "memory.rule_write")),
        request_payload={"state": {"module_hint": "classification"}},
        user_message="以后把 Amazon Ads 默认归到 PCG 623400。",
        occurred_at="2026-04-21T08:20:00Z",
    )

    finalize_chat_memory_context(preparation, assistant_reply="我会把它作为未来默认分类规则。")

    rule_files = sorted(_company_root(tmp_path).joinpath("topics", "rules").glob("*.md"))
    assert len(rule_files) == 1

    metadata, body = parse_topic_file(rule_files[0])
    memory_index = _company_root(tmp_path).joinpath("MEMORY.md").read_text(encoding="utf-8")

    assert metadata["type"] == "rule"
    assert metadata["counterparty_normalized"] == "AMAZON ADS"
    assert metadata["pcg_code"] == "623400"
    assert metadata["apply_to_future"] == "true"
    assert "Amazon Ads" in body
    assert rule_files[0].name in memory_index


def test_finalize_chat_memory_context_updates_existing_feedback_topic_in_place(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_finalize_chat_memory_context_updates_existing_feedback_topic_in_place
    确认同一条显式偏好重复出现时，会更新既有 topic，而不是重复创建多份文件。
    """

    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path / "memory-runtime"))
    auth_context = _auth_context()

    first_preparation = prepare_chat_memory_context(
        auth_context=auth_context,
        request_payload={},
        user_message="以后请用中文回答。",
        occurred_at="2026-04-21T08:30:00Z",
    )
    finalize_chat_memory_context(first_preparation, assistant_reply="收到。")

    feedback_dir = _company_root(tmp_path).joinpath("topics", "feedback")
    first_files = sorted(feedback_dir.glob("*.md"))
    assert len(first_files) == 1
    first_metadata, _ = parse_topic_file(first_files[0])

    second_preparation = prepare_chat_memory_context(
        auth_context=auth_context,
        request_payload={},
        user_message="之后继续用中文回复。",
        occurred_at="2026-04-21T09:00:00Z",
    )
    finalize_chat_memory_context(second_preparation, assistant_reply="继续使用中文。")

    second_files = sorted(feedback_dir.glob("*.md"))
    assert second_files == first_files

    second_metadata, _ = parse_topic_file(second_files[0])
    assert second_metadata["created_at"] == first_metadata["created_at"]
    assert second_metadata["updated_at"] != first_metadata["updated_at"]


def test_finalize_chat_memory_context_skips_share_scope_and_weak_turns(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_finalize_chat_memory_context_skips_share_scope_and_weak_turns
    确认分享会话和弱语义 turn 不会误写中期记忆，避免跨 scope 或低质量输入污染 topics。
    """

    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path / "memory-runtime"))

    share_preparation = prepare_chat_memory_context(
        auth_context=_auth_context(
            share_scope=ShareScopeContract(
                share_link_id="share_link_1",
                scope_code="approval_context_only",
                permissions=["task.view_self"],
            )
        ),
        request_payload={},
        user_message="以后请用中文回答。",
        occurred_at="2026-04-21T09:10:00Z",
    )
    finalize_chat_memory_context(share_preparation, assistant_reply="收到。")

    weak_preparation = prepare_chat_memory_context(
        auth_context=_auth_context(),
        request_payload={},
        user_message="ok",
        occurred_at="2026-04-21T09:20:00Z",
    )
    finalize_chat_memory_context(weak_preparation, assistant_reply="好的。")

    company_root = _company_root(tmp_path)
    assert sorted(company_root.joinpath("topics", "feedback").glob("*.md")) == []
    assert sorted(company_root.joinpath("topics", "project").glob("*.md")) == []
    assert sorted(company_root.joinpath("topics", "rules").glob("*.md")) == []


def _company_root(tmp_path: Path) -> Path:
    return tmp_path / "memory-runtime" / "companies" / "company_demo"


def _auth_context(
    *,
    allowed_actions: tuple[str, ...] = ("analysis.query",),
    share_scope: ShareScopeContract | None = None,
) -> AuthContext:
    return AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=list(allowed_actions),
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("web:desktop:finance-session", Channel.DESKTOP),
        request_source=RequestSource.CHAT,
        share_scope=share_scope,
    )
