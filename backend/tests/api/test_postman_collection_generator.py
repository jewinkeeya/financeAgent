from __future__ import annotations

import json

from keeya_api.app import create_app
from keeya_api.tooling.postman_collection import (
    build_postman_collection,
    build_postman_environment,
    build_postman_subcollections,
    count_collection_requests,
)


def test_postman_collection_covers_all_openapi_operations() -> None:
    """
    测试说明：
    test_postman_collection_covers_all_openapi_operations
    守护 Postman collection 与 FastAPI openapi 的接口覆盖一致性。
    若失败通常说明新增/删除接口后没有同步更新 collection 生成逻辑。
    """

    schema = create_app().openapi()

    collection = build_postman_collection(schema)

    operation_count = sum(len(methods) for methods in schema["paths"].values())
    assert count_collection_requests(collection) == operation_count


def test_postman_collection_requests_include_business_usage_comments() -> None:
    """
    测试说明：
    test_postman_collection_requests_include_business_usage_comments
    守护 collection 中每个请求都附带业务用途说明，避免导入 Postman 后只剩裸路径。
    若失败通常说明说明文案拼装逻辑被回退或遗漏。
    """

    collection = build_postman_collection(create_app().openapi())

    pending_items = list(collection["item"])
    request_descriptions: list[str] = []
    while pending_items:
        item = pending_items.pop()
        if "request" in item:
            request_descriptions.append(item["request"].get("description", ""))
            continue
        pending_items.extend(item.get("item", ()))

    assert request_descriptions
    assert all("业务用途" in description for description in request_descriptions)


def test_postman_environment_exposes_runtime_variables() -> None:
    """
    测试说明：
    test_postman_environment_exposes_runtime_variables
    守护导入 Postman 后最基本的 baseUrl、session 和账期变量直接可用。
    若失败通常说明环境模板缺失，用户导入后仍需大量手工补变量。
    """

    environment = build_postman_environment(create_app().openapi())
    keys = {entry["key"] for entry in environment["values"]}

    assert {"baseUrl", "sessionId", "requestSource", "periodFrom", "periodTo"} <= keys
    request_source_entry = next(
        entry for entry in environment["values"] if entry["key"] == "requestSource"
    )
    assert request_source_entry["value"] == "page_action"


def test_postman_subcollections_cover_all_openapi_operations_without_overlap() -> None:
    """
    测试说明：
    test_postman_subcollections_cover_all_openapi_operations_without_overlap
    守护 6 份业务子集合能把当前全部 OpenAPI 请求完整承接，且每个请求只出现一次。
    若失败通常说明新增接口没有被归类，或归类规则发生重叠。
    """

    schema = create_app().openapi()

    subcollections = build_postman_subcollections(schema)

    assert set(subcollections) == {
        "approvals",
        "classification-reconciliation",
        "login-auth",
        "ocr",
        "reporting",
        "task-system",
    }

    request_index: dict[str, str] = {}
    for subset_key, collection in subcollections.items():
        for request_signature in _collect_request_signatures(collection):
            assert request_signature not in request_index
            request_index[request_signature] = subset_key

    operation_signatures = {
        f"{method.upper()} {path}"
        for path, methods in schema["paths"].items()
        for method in methods
    }
    assert set(request_index) == operation_signatures


def test_postman_subcollections_route_representative_requests_to_expected_modules() -> None:
    """
    测试说明：
    test_postman_subcollections_route_representative_requests_to_expected_modules
    守护子集合不是机械按 tag 拆分，而是按当前业务模块边界归组。
    若失败通常说明模块映射被改坏，测试人员导入后会找不到对应场景接口。
    """

    subcollections = build_postman_subcollections(create_app().openapi())

    expected_subset_requests = {
        "login-auth": {
            "GET /auth/context",
            "GET /health",
            "GET /settings/team",
        },
        "ocr": {
            "GET /api/invoices",
            "POST /ocr/parse-invoice",
            "POST /source-files",
            "POST /batch-attachments/process",
        },
        "classification-reconciliation": {
            "GET /api/transactions",
            "POST /api/debug/transactions/pipeline",
            "POST /bank-statements/parse",
            "GET /settings/pcg-categories",
        },
        "approvals": {
            "POST /api/approvals/expense/submit",
            "GET /api/approvals/{ticket_id}",
        },
        "reporting": {
            "POST /api/reports/generate",
            "POST /api/posting/run",
            "GET /api/metrics/dashboard",
        },
        "task-system": {
            "GET /tasks/inbox",
            "POST /api/memory/recall",
            "POST /copilotkit/agent/{agent_id}/run",
            "POST /teams/bot/messages",
        },
    }

    for subset_key, expected_requests in expected_subset_requests.items():
        request_signatures = _collect_request_signatures(subcollections[subset_key])
        assert expected_requests <= request_signatures


def test_postman_collection_uses_runnable_debug_pipeline_example_payload() -> None:
    """
    测试说明：
    test_postman_collection_uses_runnable_debug_pipeline_example_payload
    守护 debug pipeline 请求在导入 Postman 后即可直接联调，不会因为互斥选中范围
    被通用 schema 示例同时填满而触发 422。
    """

    collection = build_postman_collection(create_app().openapi())
    request_item = _find_request_item(
        collection=collection,
        request_name="POST /api/debug/transactions/pipeline",
    )

    request_body = request_item["request"]["body"]
    assert request_body["mode"] == "raw"

    payload = json.loads(request_body["raw"])
    assert payload == {
        "company_id": "{{companyId}}",
        "source_file_id": "{{sourceFileId}}",
        "posting_mode": "prepare",
        "force_rebuild": False,
    }


def _collect_request_signatures(collection: dict[str, object]) -> set[str]:
    """
    测试辅助说明：
    这里把 collection 里的请求统一压平成 `METHOD raw-url` 签名，
    方便断言接口是否被归入正确的子集合，同时避免依赖文件输出顺序。
    """

    pending_items = list(collection.get("item", ()))
    request_signatures: set[str] = set()
    while pending_items:
        item = pending_items.pop()
        if "request" in item:
            # 请求名本身就是生成器写入的 `METHOD /path`，它保留了 OpenAPI 原始路径参数写法，
            # 适合和 schema["paths"] 做一一对照；如果改用 raw url，会混入 `{{baseUrl}}`
            # 与 path 变量占位，导致断言口径不一致。
            request_signatures.add(item["name"])
            continue
        pending_items.extend(item.get("item", ()))
    return request_signatures


def _find_request_item(
    *,
    collection: dict[str, object],
    request_name: str,
) -> dict[str, object]:
    """
    测试辅助说明：
    这里按生成器写入的请求名定位单个 request item，方便断言某个关键接口的
    body/description 是否符合预期，而不依赖 folder 顺序或导出文件细节。
    """

    pending_items = list(collection.get("item", ()))
    while pending_items:
        item = pending_items.pop()
        if "request" in item:
            if item["name"] == request_name:
                return item
            continue
        pending_items.extend(item.get("item", ()))
    raise AssertionError(f"request not found in collection: {request_name}")
