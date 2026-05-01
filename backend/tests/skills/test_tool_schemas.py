from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

import pytest

from keeya_api.infra.tool_dispatch_schema import get_tools_for_module
from keeya_skills.registry import FUNCTION_REGISTRY, TOOL_SCHEMAS_BY_SKILL

try:
    from jsonschema import Draft7Validator
except ModuleNotFoundError:  # pragma: no cover - local dev dependency fallback
    Draft7Validator = None


EXPECTED_TOOL_NAMES_BY_SKILL = {
    "ingestion": (
        "parse_bank_statement",
        "parse_invoice_document",
        "confirm_parsed_fields",
    ),
    "reconciliation": (
        "match_invoice",
        "classify_transactions",
        "update_classification",
    ),
    "reports": ("generate_report",),
    "analysis": ("nl_query",),
    "approvals": (
        "submit_expense",
        "submit_external_service_purchase",
        "submit_customer_collection",
        "supplement_expense",
        "approve_request",
        "reject_request",
        "return_for_supplement",
        "close_approval",
    ),
}


def test_tool_schema_names_match_function_registry_exactly() -> None:
    """schema registry 必须与 FunctionHandler registry 完全同名，避免 LLM 可见 tool 漂移。"""

    schema_names = {
        str(tool_schema["name"])
        for module_schemas in TOOL_SCHEMAS_BY_SKILL.values()
        for tool_schema in module_schemas
    }

    assert set(TOOL_SCHEMAS_BY_SKILL) == set(EXPECTED_TOOL_NAMES_BY_SKILL)
    for skill_name, expected_names in EXPECTED_TOOL_NAMES_BY_SKILL.items():
        actual_names = tuple(
            str(tool_schema["name"])
            for tool_schema in TOOL_SCHEMAS_BY_SKILL[skill_name]
        )
        assert actual_names == expected_names
    assert schema_names == set(FUNCTION_REGISTRY)
    assert len(schema_names) == 16


def test_each_tool_schema_has_anthropic_draft7_input_schema() -> None:
    """每个 Anthropic tool schema 都要能作为 Draft 7 object schema 交给 provider。"""

    for module_schemas in TOOL_SCHEMAS_BY_SKILL.values():
        for tool_schema in module_schemas:
            assert set(tool_schema) == {"name", "description", "input_schema"}
            assert isinstance(tool_schema["name"], str) and tool_schema["name"]
            assert isinstance(tool_schema["description"], str) and tool_schema["description"]
            input_schema = cast(dict[str, object], tool_schema["input_schema"])
            _assert_draft7_object_schema(input_schema)


def test_ingestion_ocr_schemas_include_runtime_safe_business_hints() -> None:
    """OCR schema 暴露业务 hints，但不强迫模型提供 auth/job/token 这类 runtime 字段。"""

    schemas_by_name = _schemas_by_name()
    for tool_name in ("parse_bank_statement", "parse_invoice_document"):
        input_schema = cast(dict[str, object], schemas_by_name[tool_name]["input_schema"])
        properties = cast(dict[str, object], input_schema["properties"])
        for property_name in (
            "source_file_id",
            "detected_format",
            "locale",
            "language_hints",
        ):
            assert property_name in properties
        required = set(cast(list[str], input_schema["required"]))
        assert "actor_id" not in required
        assert "company_id" not in required
        assert "action_token" not in required


@pytest.mark.parametrize(
    ("module_hint", "expected_names"),
    (
        ("ocr", EXPECTED_TOOL_NAMES_BY_SKILL["ingestion"]),
        ("reconciliation", EXPECTED_TOOL_NAMES_BY_SKILL["reconciliation"]),
        ("reporting", EXPECTED_TOOL_NAMES_BY_SKILL["reports"]),
        ("reports", EXPECTED_TOOL_NAMES_BY_SKILL["reports"]),
        ("analysis", EXPECTED_TOOL_NAMES_BY_SKILL["analysis"]),
        ("approval", ("approve_request", "reject_request", "return_for_supplement")),
        ("approvals", ("approve_request", "reject_request", "return_for_supplement")),
        ("approval_intake", ("prepare_approval_submission_card",)),
        ("forecast", ()),
        ("general", ()),
    ),
)
def test_get_tools_for_module_returns_only_the_allowed_subset(
    module_hint: str,
    expected_names: tuple[str, ...],
) -> None:
    """module_hint 是 schema 注入硬边界，forecast/general 必须 fail closed 为空。"""

    tools = get_tools_for_module(module_hint)

    assert tuple(str(tool["name"]) for tool in tools) == expected_names


def test_approval_intake_tool_schema_exposes_all_current_approval_routes() -> None:
    """provider 可见的 approval_intake schema 必须覆盖 PRD 11 当前三类审批。"""

    tools = get_tools_for_module("approval_intake")
    assert len(tools) == 1
    input_schema = cast(dict[str, object], tools[0]["input_schema"])
    properties = cast(dict[str, object], input_schema["properties"])
    approval_route_schema = cast(dict[str, object], properties["approval_route"])

    assert approval_route_schema["enum"] == [
        "expense_claim",
        "service_purchase_request",
        "customer_collection_request",
    ]


def _schemas_by_name() -> dict[str, Mapping[str, object]]:
    return {
        str(tool_schema["name"]): tool_schema
        for module_schemas in TOOL_SCHEMAS_BY_SKILL.values()
        for tool_schema in module_schemas
    }


def _assert_draft7_object_schema(input_schema: dict[str, object]) -> None:
    if Draft7Validator is not None:
        Draft7Validator.check_schema(input_schema)
    else:
        _assert_local_draft7_subset_schema(input_schema)
    assert input_schema["type"] == "object"
    assert isinstance(input_schema["properties"], dict)
    assert isinstance(input_schema["required"], list)


def _assert_local_draft7_subset_schema(schema: Mapping[str, Any]) -> None:
    # 本地测试环境当前没有 jsonschema 依赖；这个 fallback 只检查本任务使用的
    # Draft 7 子集。带 jsonschema 的环境仍会走官方 Draft7Validator.check_schema。
    assert schema.get("type") == "object"
    properties = schema.get("properties")
    assert isinstance(properties, Mapping)
    required = schema.get("required")
    assert isinstance(required, list)
    assert all(isinstance(item, str) for item in required)
    assert set(required).issubset(set(properties))
    assert schema.get("additionalProperties") is False
    for property_schema in properties.values():
        assert isinstance(property_schema, Mapping)
        assert "description" in property_schema
        property_type = property_schema.get("type")
        if isinstance(property_type, list):
            assert all(isinstance(item, str) for item in property_type)
        elif property_type is not None:
            assert isinstance(property_type, str)
