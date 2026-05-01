from __future__ import annotations

from keeya_api.app import create_app


def test_task_inbox_openapi_exposes_list_and_detail_contract() -> None:
    """
    测试说明：
    测试场景标识：
    test_task_inbox_openapi_exposes_list_and_detail_contract
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    schema = create_app().openapi()
    paths = schema["paths"]

    assert "/tasks/inbox" in paths
    assert "/tasks/inbox/{item_id}" in paths
    list_parameters = paths["/tasks/inbox"]["get"]["parameters"]
    list_parameter_names = {parameter["name"] for parameter in list_parameters}

    list_response_ref = paths["/tasks/inbox"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]["$ref"]
    detail_response_ref = paths["/tasks/inbox/{item_id}"]["get"]["responses"]["200"][
        "content"
    ]["application/json"]["schema"]["$ref"]

    components = schema["components"]["schemas"]
    list_schema = components[list_response_ref.rsplit("/", 1)[-1]]
    detail_schema = components[detail_response_ref.rsplit("/", 1)[-1]]
    item_ref = list_schema["properties"]["items"]["items"]["$ref"].rsplit("/", 1)[-1]
    item_schema = components[item_ref]

    assert detail_schema["properties"] == item_schema["properties"]
    assert {"page", "page_size", "job_type", "assignee_scope", "search"} <= list_parameter_names
    assert set(list_schema["required"]) >= {"items", "count", "total"}
    assert set(item_schema["required"]) >= {
        "action_state",
        "action_token",
        "business_ref_id",
        "business_ref_type",
        "display_summary",
        "item_id",
        "item_ref_type",
        "job_id",
        "job_state",
        "job_type",
        "job_version",
        "verification_status",
    }
    assert item_schema["properties"]["action_state"]["enum"] == [
        "actionable",
        "readonly",
        "open_latest",
        "expired",
        "not_allowed",
    ]
    assert "anyOf" in item_schema["properties"]["action_token"]
    assert "anyOf" in list_schema["properties"]["page"]
    assert "anyOf" in list_schema["properties"]["page_size"]
