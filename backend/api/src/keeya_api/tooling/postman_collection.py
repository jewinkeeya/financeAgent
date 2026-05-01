"""Postman collection 生成器。

本模块把 FastAPI `openapi()` 作为唯一接口真相源，统一生成：

1. 可直接导入 Postman 的 collection JSON；
2. 配套的本地环境变量模板；
3. 每个请求的业务用途说明、参数提示和基础测试脚本。

这样做的目标不是替代正式 API 文档，而是把“真实可调接口 + 最小调试上下文”
直接落成 Postman 可消费的工件，减少手工逐条拼请求的时间。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import json
from pathlib import Path
import re
from typing import Any


COLLECTION_SCHEMA = (
    "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"
)
DEFAULT_COLLECTION_NAME = "Keeya API Full"
DEFAULT_ENVIRONMENT_NAME = "Keeya API Local"
DEFAULT_BASE_URL = "http://127.0.0.1:8000"

# 这里维护“业务常用变量”的默认值。它们会同时写入 collection variable
# 和 environment 模板，让用户导入后就能看到一套可直接调整的占位值。
DEFAULT_VARIABLE_VALUES: dict[str, str] = {
    "agentId": "default",
    "artifactId": "report_demo_202604",
    "baseUrl": DEFAULT_BASE_URL,
    "bankAccountId": "bank_demo_1",
    "companyId": "company_demo_service",
    "contentSha256": "",
    "inviteCode": "invite_demo_001",
    "itemId": "notif_demo_1",
    "jobId": "job_demo_1",
    "locale": "en-US",
    "periodFrom": "2026-04-01",
    "periodTo": "2026-04-30",
    "queryId": "query_demo_1",
    "requestSource": "page_action",
    "ruleId": "rule_demo_1",
    "sessionId": "session_owner",
    "sourceBatchId": "batch_demo_1",
    "sourceFileId": "source_file_demo_1",
    "sourceFilePath": "/absolute/path/to/sample-file.pdf",
    "sourceFilename": "sample-file.pdf",
    "taskId": "task_demo_1",
    "threadId": "thread-demo-001",
    "ticketId": "approval_demo_1",
    "transactionId": "txn_demo_1",
    "userId": "user_demo_owner",
}

TAG_PURPOSES: dict[str, str] = {
    "analysis": "财务分析查询与查询日志回读。",
    "approvals": "审批提交流转、详情读取与动作推进。",
    "auth": "登录、激活、邀请与 Teams 身份绑定。",
    "bank-statements": "银行流水解析、重复件处理与任务摘要读取。",
    "batch-attachments": "批量附件受理与处理结果回读。",
    "classification": "PCG 分类目录、交易列表、人工分类与对账动作。",
    "copilotkit": "CopilotKit runtime 协议层与会话调度。",
    "dashboard": "统一 dashboard 发布门禁与摘要状态。",
    "debug": "专项调试入口，用于按 transaction 批量触发分类、对账与记账链路。",
    "export_prepare": "报表导出准备与导出文件元数据。",
    "health": "服务健康检查。",
    "invoices": "凭证列表与详情读取，用于查看 OCR 结果和与交易的匹配上下文。",
    "memory": "记忆召回、维护、规则与运行态观测。",
    "metrics": "质量指标、聚合看板与 NL2SQL 指标。",
    "ocr": "票据 OCR 解析、确认、无效标记与员工动作。",
    "posting": "总账过账准备、执行与收款/收入 bridge 写入。",
    "reporting": "报表 artifact 列表、详情与生成。",
    "settings": "企业配置、Teams 集成、PCG 与银行账户设置。",
    "source-files": "原始文件上传、元数据读取与下载。",
    "tasks": "统一任务 Inbox 列表与详情。",
    "teams-bot": "Teams Bot webhook 健康检查与消息接收入口。",
    "telemetry": "UI 埋点接收与轻量遥测。",
}

PUBLIC_PATH_PREFIXES = (
    "/auth/invitations/issue",
    "/auth/invitations/resolve",
    "/auth/activations/complete",
    "/auth/login-challenges/issue",
    "/auth/login-challenges/verify",
    "/health",
)


@dataclass(frozen=True)
class OperationSpec:
    """表示一个 OpenAPI operation 的最小视图。"""

    tag: str
    method: str
    path: str
    detail: dict[str, Any]


@dataclass(frozen=True)
class SubcollectionSpec:
    """描述一个业务子集合的命名、定位与输出标识。"""

    key: str
    name: str
    summary: str


SUBCOLLECTION_SPECS: tuple[SubcollectionSpec, ...] = (
    SubcollectionSpec(
        key="login-auth",
        name="Keeya API 登录认证",
        summary="登录、邀请、激活、会话上下文与团队绑定配置。",
    ),
    SubcollectionSpec(
        key="ocr",
        name="Keeya API OCR",
        summary="文件上传、票据 OCR、批量附件受理与 OCR 任务查询。",
    ),
    SubcollectionSpec(
        key="classification-reconciliation",
        name="Keeya API 分类对账",
        summary="银行流水、交易分类、PCG 配置与对账匹配链路。",
    ),
    SubcollectionSpec(
        key="approvals",
        name="Keeya API 审批",
        summary="审批单提交、详情查询与审批动作推进。",
    ),
    SubcollectionSpec(
        key="reporting",
        name="Keeya API 报表",
        summary="总账过账、报表生成、导出、分析与指标读取。",
    ),
    SubcollectionSpec(
        key="task-system",
        name="Keeya API 任务系统",
        summary="任务 Inbox、CopilotKit runtime、记忆运行态与遥测。",
    ),
)

# 这里优先用 path 前缀做路由，是因为 `settings` 这类 tag 会同时承载登录配置、
# 分类上下文和其他横切能力。显式前缀比“只看 tag”更稳定，也更贴近测试同学在
# Postman 里按业务流程找接口的习惯。
SUBCOLLECTION_PATH_PREFIXES: dict[str, tuple[str, ...]] = {
    "login-auth": (
        "/auth",
        "/company/profile",
        "/settings/team",
        "/health",
    ),
    "ocr": (
        "/ocr",
        "/source-files",
        "/batch-attachments",
        "/api/invoices",
    ),
    "classification-reconciliation": (
        "/bank-statements",
        "/api/debug/transactions",
        "/api/transactions",
        "/api/pcg-categories",
        "/api/reconciliation",
        "/api/classifications",
        "/api/dashboard/summary",
        "/settings/accounting-profile",
        "/settings/bank-accounts",
        "/settings/pcg-categories",
    ),
    "approvals": ("/api/approvals",),
    "reporting": (
        "/api/reports",
        "/api/posting",
        "/api/analysis",
        "/api/metrics",
        "/api/dashboard/gate-status",
        "/api/journal-entries",
    ),
    "task-system": (
        "/tasks",
        "/copilotkit",
        "/api/memory",
        "/api/telemetry",
        "/teams/bot",
    ),
}

# path 规则没命中时再回退到 tag，保证未来同模块新增接口即使路径略有变化，
# 仍然能落到一个合理的默认集合；若 tag 也未知，则主动 fail，避免静默漏接口。
TAG_TO_SUBCOLLECTION_KEY: dict[str, str] = {
    "analysis": "reporting",
    "approvals": "approvals",
    "auth": "login-auth",
    "bank-statements": "classification-reconciliation",
    "batch-attachments": "ocr",
    "classification": "classification-reconciliation",
    "copilotkit": "task-system",
    "dashboard": "reporting",
    "debug": "classification-reconciliation",
    "export_prepare": "reporting",
    "health": "login-auth",
    "invoices": "ocr",
    "memory": "task-system",
    "metrics": "reporting",
    "ocr": "ocr",
    "posting": "reporting",
    "reporting": "reporting",
    "settings": "classification-reconciliation",
    "source-files": "ocr",
    "tasks": "task-system",
    "teams-bot": "task-system",
    "telemetry": "task-system",
}


def build_postman_collection(schema: dict[str, Any]) -> dict[str, Any]:
    """根据 OpenAPI schema 构建 Postman collection。

    这里按 tag 分组请求，并把业务说明、参数说明、请求体样例与基础测试脚本
    一起写进 collection。生成结果刻意保持“可导入、可阅读、可二次编辑”，
    不依赖 Postman 之外的私有转换器。
    """

    operations = list(_iter_operations(schema))
    return _build_collection_document(
        schema=schema,
        operations=operations,
        collection_id="keeya-api-full-collection",
        collection_name=DEFAULT_COLLECTION_NAME,
        collection_description=_build_collection_description(operations),
    )


def build_postman_subcollections(schema: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """按业务模块构建多份 Postman 子集合。

    设计目标：
    1. 让测试或联调时可以只导入当前关心的业务域；
    2. 保持“每个接口只落一个业务集合”，避免重复维护与导入后混淆；
    3. 对 `settings` 这类横切 tag，允许按 path 细分到更贴近实际流程的集合。
    """

    operations_by_key: dict[str, list[OperationSpec]] = {
        spec.key: [] for spec in SUBCOLLECTION_SPECS
    }
    for operation in _iter_operations(schema):
        subset_key = _classify_subcollection_key(operation)
        operations_by_key[subset_key].append(operation)

    collections: dict[str, dict[str, Any]] = {}
    for spec in SUBCOLLECTION_SPECS:
        tagged_operations = operations_by_key[spec.key]
        collections[spec.key] = _build_collection_document(
            schema=schema,
            operations=tagged_operations,
            collection_id=f"keeya-api-{spec.key}-collection",
            collection_name=spec.name,
            collection_description=_build_subcollection_description(
                spec=spec,
                operations=tagged_operations,
            ),
        )
    return collections


def build_postman_environment(schema: dict[str, Any]) -> dict[str, Any]:
    """构建 Postman environment 模板。"""

    variable_values = _build_variable_values(schema)
    return {
        "id": "keeya-api-local-environment",
        "name": DEFAULT_ENVIRONMENT_NAME,
        "values": [
            {
                "key": key,
                "value": value,
                "enabled": True,
                "type": "default",
            }
            for key, value in sorted(variable_values.items())
        ],
        "_postman_variable_scope": "environment",
        "_postman_exported_at": _exported_at(),
        "_postman_exported_using": "Codex",
    }


def count_collection_requests(collection: dict[str, Any]) -> int:
    """统计 collection 内的请求数量，供测试守护覆盖率。"""

    pending_items = list(collection.get("item", ()))
    request_count = 0
    while pending_items:
        item = pending_items.pop()
        if "request" in item:
            request_count += 1
            continue
        pending_items.extend(item.get("item", ()))
    return request_count


def write_postman_artifacts(
    *,
    schema: dict[str, Any],
    collection_path: Path,
    environment_path: Path,
) -> tuple[Path, Path]:
    """把 collection / environment 写入磁盘。"""

    collection_path.parent.mkdir(parents=True, exist_ok=True)
    environment_path.parent.mkdir(parents=True, exist_ok=True)

    collection = build_postman_collection(schema)
    environment = build_postman_environment(schema)

    collection_path.write_text(
        json.dumps(collection, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    environment_path.write_text(
        json.dumps(environment, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return collection_path, environment_path


def write_postman_subcollection_artifacts(
    *,
    schema: dict[str, Any],
    output_dir: Path,
) -> list[Path]:
    """把业务子集合写入磁盘并返回产物路径列表。

    这里把拆分产物单独落成多份 collection，而不是继续往全量 collection
    里叠更多 folder。原因是测试同学通常会按业务域导入、分享和回归某一类接口，
    独立文件更适合作为“可直接点开的一组测试入口”。
    """

    output_dir.mkdir(parents=True, exist_ok=True)
    written_paths: list[Path] = []
    for subset_key, collection in build_postman_subcollections(schema).items():
        output_path = output_dir / f"keeya-api-{subset_key}.postman_collection.json"
        output_path.write_text(
            json.dumps(collection, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        written_paths.append(output_path)
    return written_paths


def _iter_operations(schema: dict[str, Any]) -> list[OperationSpec]:
    """按 path/method 遍历 OpenAPI operation。"""

    operations: list[OperationSpec] = []
    for path, methods in schema.get("paths", {}).items():
        for method, detail in methods.items():
            operations.append(
                OperationSpec(
                    tag=(detail.get("tags") or ["untagged"])[0],
                    method=method.upper(),
                    path=path,
                    detail=detail,
                )
            )
    return operations


def _build_variable_values(schema: dict[str, Any]) -> dict[str, str]:
    """收集 collection / environment 需要的变量集合。

    除了固定常量外，这里还会从所有 path parameter 中自动提取变量名，
    确保新增带 path 参数的接口后，导入 Postman 时仍然有占位值可改。
    """

    values = dict(DEFAULT_VARIABLE_VALUES)
    for operation in _iter_operations(schema):
        for parameter in operation.detail.get("parameters", ()):
            if parameter.get("in") != "path":
                continue
            variable_name = _to_variable_name(parameter["name"])
            values.setdefault(variable_name, _default_string_for_name(parameter["name"]))
    return values


def _build_folder_description(tag: str, operations: list[OperationSpec]) -> str:
    purpose = TAG_PURPOSES.get(tag, "按真实 OpenAPI 导出的接口集合。")
    return (
        f"业务域：{purpose}\n\n"
        f"- 接口标签：`{tag}`\n"
        f"- 请求数量：`{len(operations)}`\n"
        "- 说明：每个请求都附带业务用途、参数说明与基础测试脚本。"
    )


def _build_collection_document(
    *,
    schema: dict[str, Any],
    operations: list[OperationSpec],
    collection_id: str,
    collection_name: str,
    collection_description: str,
) -> dict[str, Any]:
    """构建单份 Postman collection 文档。

    无论是全量集合还是业务子集合，都复用同一套文档骨架：
    - 顶层负责 collection 信息、变量与统一 pre-request script；
    - 中间层继续按 tag 分 folder，保留 OpenAPI 原始语义；
    - 最底层才是单个请求的 body / header / 测试脚本。
    """

    variable_values = _build_variable_values(schema)
    exported_at = _exported_at()
    return {
        "info": {
            "_postman_id": collection_id,
            "name": collection_name,
            "description": collection_description,
            "schema": COLLECTION_SCHEMA,
        },
        "item": _build_folder_items(schema=schema, operations=operations),
        "event": [
            {
                "listen": "prerequest",
                "script": {
                    "type": "text/javascript",
                    "exec": [
                        "// 统一预请求说明：",
                        "// 1. 默认使用 {{baseUrl}} 作为 API 根地址；",
                        "// 2. 默认携带 X-Keeya-Session-Id / X-Keeya-Request-Source；",
                        "// 3. 对公开接口可以把 sessionId 留空，服务端会按公开链路处理。",
                    ],
                },
            }
        ],
        "variable": [
            {
                "key": key,
                "value": value,
                "type": "string",
            }
            for key, value in sorted(variable_values.items())
        ],
        "_postman_exported_at": exported_at,
        "_postman_exported_using": "Codex",
    }


def _build_folder_items(
    *,
    schema: dict[str, Any],
    operations: list[OperationSpec],
) -> list[dict[str, Any]]:
    """把 operation 列表继续按 tag 组织成 Postman folder。"""

    folder_items: list[dict[str, Any]] = []
    for tag in sorted({operation.tag for operation in operations}):
        tagged_operations = [operation for operation in operations if operation.tag == tag]
        folder_items.append(
            {
                "name": tag,
                "description": _build_folder_description(tag, tagged_operations),
                "item": [
                    _build_request_item(schema=schema, operation=operation)
                    for operation in sorted(
                        tagged_operations,
                        key=lambda item: (item.path, item.method),
                    )
                ],
            }
        )
    return folder_items


def _build_collection_description(operations: list[OperationSpec]) -> str:
    return (
        "Keeya API 全量 Postman 集合。\n\n"
        "### 生成规则\n"
        "- 真相源：`create_app().openapi()`\n"
        "- 覆盖范围：当前 FastAPI 实际挂载的全部接口\n"
        "- 业务说明：优先使用路由 docstring / OpenAPI description，缺失时回退到 summary 与 tag 语义\n\n"
        "### 使用说明\n"
        "- 导入 collection 后，建议同时导入配套环境模板；\n"
        "- 默认变量包括 `baseUrl`、`sessionId`、`requestSource`、常用账期与典型业务对象 ID；\n"
        "- 文件上传接口默认使用 `{{sourceFilePath}}` 作为 binary 文件路径占位。\n\n"
        f"### 当前统计\n- 接口请求数：`{len(operations)}`"
    )


def _build_subcollection_description(
    *,
    spec: SubcollectionSpec,
    operations: list[OperationSpec],
) -> str:
    """生成业务子集合说明，帮助导入者理解边界。"""

    included_tags = ", ".join(f"`{tag}`" for tag in sorted({operation.tag for operation in operations}))
    return (
        f"{spec.name}。\n\n"
        "### 业务边界\n"
        f"- 模块定位：{spec.summary}\n"
        "- 归组规则：优先按 path 前缀归组，未命中时回退到 OpenAPI tag。\n"
        f"- 当前覆盖标签：{included_tags or '无'}\n\n"
        "### 使用说明\n"
        "- 导入前建议同步导入 `keeya-api-local.postman_environment.json`；\n"
        "- 该子集合只保留当前业务域相关接口，适合专项回归与冒烟测试。\n\n"
        f"### 当前统计\n- 接口请求数：`{len(operations)}`"
    )


def _build_request_item(schema: dict[str, Any], operation: OperationSpec) -> dict[str, Any]:
    """生成单个 Postman request item。"""

    return {
        "name": f"{operation.method} {operation.path}",
        "request": {
            "method": operation.method,
            "header": _build_headers(operation),
            "description": _build_request_description(operation),
            "url": _build_url(operation),
            **_build_body(schema=schema, operation=operation),
        },
        "event": [
            {
                "listen": "test",
                "script": {
                    "type": "text/javascript",
                    "exec": _build_test_script(operation),
                },
            }
        ],
    }


def _build_headers(operation: OperationSpec) -> list[dict[str, Any]]:
    """统一构建请求头。

    这里默认给全部请求带上 session / request source 两个标准头，公开接口即使
    忽略它们也不会出错；对显式声明的 header 参数，则再按 OpenAPI 补充。
    """

    headers: list[dict[str, Any]] = [
        {
            "key": "X-Keeya-Session-Id",
            "value": "{{sessionId}}",
            "type": "text",
            "description": "标准登录会话头。公开接口可留空。",
            "disabled": operation.path in PUBLIC_PATH_PREFIXES,
        },
        {
            "key": "X-Keeya-Request-Source",
            "value": "{{requestSource}}",
            "type": "text",
            "description": "请求来源标识，常用值：page_action / chat / bot_card。",
        },
    ]

    for parameter in operation.detail.get("parameters", ()):
        if parameter.get("in") != "header":
            continue
        key = parameter["name"]
        headers.append(
            {
                "key": key,
                "value": _header_value_for_name(key),
                "type": "text",
                "description": _parameter_note(parameter),
            }
        )

    if _has_json_request_body(operation):
        headers.append(
            {
                "key": "Content-Type",
                "value": "application/json",
                "type": "text",
                "description": "JSON 请求体接口统一使用 application/json。",
            }
        )
    return headers


def _build_request_description(operation: OperationSpec) -> str:
    """拼装 Postman 中可见的业务说明。"""

    summary = operation.detail.get("summary") or f"{operation.method} {operation.path}"
    business_usage = _business_usage(operation)
    parameter_lines = _parameter_lines(operation)
    request_body = operation.detail.get("requestBody")

    description_lines = [
        f"### 接口概要\n- `{summary}`",
        "### 业务用途",
        business_usage,
        "### 调试说明",
        f"- 标签：`{operation.tag}`",
        f"- 方法：`{operation.method}`",
        f"- 路径：`{operation.path}`",
        (
            "- 认证：默认携带 `X-Keeya-Session-Id` 与 "
            "`X-Keeya-Request-Source`；公开接口可留空会话头。"
        ),
        "### 参数说明",
        *parameter_lines,
    ]
    if request_body is not None:
        description_lines.extend(
            [
                "### 请求体",
                _request_body_note(request_body),
            ]
        )
    return "\n".join(description_lines)


def _build_url(operation: OperationSpec) -> dict[str, Any]:
    """把 OpenAPI path/query 参数翻译成 Postman URL。"""

    raw = "{{baseUrl}}"
    path_segments: list[str] = []
    for segment in operation.path.strip("/").split("/"):
        if segment.startswith("{") and segment.endswith("}"):
            name = segment[1:-1]
            variable_name = _to_variable_name(name)
            rendered = f"{{{{{variable_name}}}}}"
            raw += f"/{rendered}"
            path_segments.append(rendered)
            continue
        raw += f"/{segment}"
        path_segments.append(segment)

    query_items: list[dict[str, Any]] = []
    for parameter in operation.detail.get("parameters", ()):
        if parameter.get("in") != "query":
            continue
        parameter_name = parameter["name"]
        query_items.append(
            {
                "key": parameter_name,
                "value": _query_value_for_parameter(parameter),
                "description": _parameter_note(parameter),
                "disabled": _query_disabled(parameter),
            }
        )

    if query_items:
        query_string = "&".join(
            f"{item['key']}={item['value']}"
            for item in query_items
            if not item["disabled"]
        )
        if query_string:
            raw = f"{raw}?{query_string}"

    return {
        "raw": raw,
        "host": ["{{baseUrl}}"],
        "path": path_segments,
        "query": query_items,
    }


def _build_body(schema: dict[str, Any], operation: OperationSpec) -> dict[str, Any]:
    """生成 Postman request body。

    大多数接口都是 JSON contract；`/source-files` 例外，它接收 raw binary stream，
    需要显式生成 file body 才能在 Postman 里直接挑选本地文件。
    """

    if operation.path == "/source-files" and operation.method == "POST":
        return {
            "body": {
                "mode": "file",
                "file": {"src": "{{sourceFilePath}}"},
            }
        }

    body_override = _build_body_override(operation)
    if body_override is not None:
        return {"body": body_override}

    request_body = operation.detail.get("requestBody")
    if request_body is None or not schema:
        return {}

    content = request_body.get("content", {})
    json_body = content.get("application/json")
    if json_body is None:
        return {}

    body_schema = json_body.get("schema", {})
    example_payload = _build_example_from_schema(
        schema=body_schema,
        root_schema=schema,
        field_name=None,
    )
    return {
        "body": {
            "mode": "raw",
            "raw": json.dumps(example_payload, ensure_ascii=False, indent=2),
            "options": {"raw": {"language": "json"}},
        }
    }


def _build_body_override(operation: OperationSpec) -> dict[str, Any] | None:
    """为少量“通用 schema 示例不足以直接运行”的接口提供显式请求体。

    中文注释：像 debug pipeline 这类接口存在“多种选中范围三选一”的业务约束，
    仅靠通用 schema 自动拼 example 会把多个可选范围一起填满，导入 Postman 后
    反而第一枪就会打成校验失败。因此这里给它一份最小可运行 payload，保证测试
    同学导入 collection 后，替换少量变量即可直接触发整条调试链路。
    """

    if operation.method == "POST" and operation.path == "/api/debug/transactions/pipeline":
        return {
            "mode": "raw",
            "raw": json.dumps(
                {
                    "company_id": "{{companyId}}",
                    "source_file_id": "{{sourceFileId}}",
                    "posting_mode": "prepare",
                    "force_rebuild": False,
                },
                ensure_ascii=False,
                indent=2,
            ),
            "options": {"raw": {"language": "json"}},
        }
    return None


def _build_test_script(operation: OperationSpec) -> list[str]:
    """生成每个请求自带的基础测试脚本。"""

    business_usage = _business_usage(operation)
    return [
        f"// 业务用途：{business_usage}",
        "// 说明：这是自动生成的基础测试脚本，只验证响应存在与 JSON 可解析性，",
        "// 不直接强断言 200/201，避免公开接口、鉴权失败或业务前置条件不足时出现误报。",
        'pm.test("response code is present", function () {',
        "  pm.expect(pm.response.code).to.be.a('number');",
        "});",
        "",
        "const contentType = pm.response.headers.get('Content-Type') || '';",
        "const responseText = pm.response.text();",
        "if (contentType.includes('application/json') && responseText) {",
        '  pm.test("json response is parseable", function () {',
        "    pm.response.json();",
        "  });",
        "}",
        "",
        "// 登录/激活类接口若返回 session_id，会自动回填到环境变量，方便后续串联调试。",
        "try {",
        "  if (contentType.includes('application/json') && responseText) {",
        "    const payload = pm.response.json();",
        "    const nextSessionId = payload?.session_id || payload?.session?.id || null;",
        "    if (nextSessionId) {",
        "      pm.environment.set('sessionId', String(nextSessionId));",
        "    }",
        "  }",
        "} catch (error) {",
        "  console.log('skip auto variable extraction:', error);",
        "}",
    ]


def _business_usage(operation: OperationSpec) -> str:
    description = (operation.detail.get("description") or "").strip()
    if description:
        return _normalize_business_usage_text(description)
    summary = (operation.detail.get("summary") or "").strip()
    if summary:
        return f"{TAG_PURPOSES.get(operation.tag, '该业务域接口。')} 当前请求用于：{summary}。"
    return TAG_PURPOSES.get(operation.tag, "该业务域接口。")


def _classify_subcollection_key(operation: OperationSpec) -> str:
    """判定单个接口应落到哪个业务子集合。

    这里故意把规则写成“先 path、后 tag、未知就报错”的顺序：
    - path 负责解决横切 tag 的细分归属；
    - tag 负责给同模块新增接口提供稳定兜底；
    - 报错负责提醒维护者补规则，而不是静默把接口遗漏掉。
    """

    for subset_key, prefixes in SUBCOLLECTION_PATH_PREFIXES.items():
        if any(_path_matches_prefix(operation.path, prefix) for prefix in prefixes):
            return subset_key

    fallback_subset_key = TAG_TO_SUBCOLLECTION_KEY.get(operation.tag)
    if fallback_subset_key is not None:
        return fallback_subset_key

    raise ValueError(
        "Unmapped Postman subcollection for operation "
        f"{operation.method} {operation.path} (tag={operation.tag!r})"
    )


def _path_matches_prefix(path: str, prefix: str) -> bool:
    """判断当前接口 path 是否命中某个业务前缀。"""

    normalized_prefix = prefix.rstrip("/")
    return path == normalized_prefix or path.startswith(f"{normalized_prefix}/")


def _parameter_lines(operation: OperationSpec) -> list[str]:
    parameters = operation.detail.get("parameters", ())
    if not parameters:
        return ["- 无显式 path/query/header 参数。"]
    return [
        f"- `{parameter['in']}` `{parameter['name']}`：{_parameter_note(parameter)}"
        for parameter in parameters
    ]


def _parameter_note(parameter: dict[str, Any]) -> str:
    schema = parameter.get("schema", {})
    title = schema.get("title")
    enum_values = schema.get("enum")
    default = schema.get("default")
    note_parts: list[str] = []
    if title:
        note_parts.append(title)
    if enum_values:
        note_parts.append(f"可选值：{', '.join(map(str, enum_values))}")
    if default is not None:
        note_parts.append(f"默认值：{default}")
    if parameter.get("required"):
        note_parts.append("必填")
    else:
        note_parts.append("选填")
    return "；".join(note_parts)


def _request_body_note(request_body: dict[str, Any]) -> str:
    content = request_body.get("content", {})
    json_body = content.get("application/json")
    if json_body is None:
        return "当前接口请求体不是 application/json，请按 content-type 手动补充。"
    body_schema = json_body.get("schema", {})
    if "$ref" in body_schema:
        return f"JSON Contract：`{body_schema['$ref'].rsplit('/', 1)[-1]}`。"
    return "JSON Contract：内联 schema。"


def _has_json_request_body(operation: OperationSpec) -> bool:
    """判断当前 operation 是否声明了 JSON 请求体。"""

    request_body = operation.detail.get("requestBody")
    if request_body is None:
        return False
    return "application/json" in request_body.get("content", {})


def _query_value_for_parameter(parameter: dict[str, Any]) -> str:
    name = parameter["name"]
    schema = parameter.get("schema", {})
    if name == "period_from":
        return "{{periodFrom}}"
    if name == "period_to":
        return "{{periodTo}}"
    if name == "page":
        return str(schema.get("default", 1))
    if name == "page_size":
        return str(schema.get("default", 20))
    if name == "locale":
        return "{{locale}}"
    if schema.get("enum"):
        return str(schema["enum"][0])
    if "anyOf" in schema:
        for option in schema["anyOf"]:
            if option.get("enum"):
                return str(option["enum"][0])
    return _default_string_for_name(name)


def _query_disabled(parameter: dict[str, Any]) -> bool:
    """控制 query 参数是否默认启用。"""

    name = parameter["name"]
    if name in {"period_from", "period_to", "page", "page_size", "locale"}:
        return False
    return not parameter.get("required", False)


def _header_value_for_name(name: str) -> str:
    if name == "X-Keeya-Source-Filename":
        return "{{sourceFilename}}"
    if name == "X-Keeya-Content-Sha256":
        return "{{contentSha256}}"
    return _default_string_for_name(name)


def _build_example_from_schema(
    *,
    schema: dict[str, Any],
    root_schema: dict[str, Any],
    field_name: str | None,
    seen_refs: set[str] | None = None,
) -> Any:
    """从 OpenAPI schema 生成一个稳定的示例 payload。

    这里优先保证“结构可读、变量可替换”，而不是生成完全真实的业务数据。
    因此当字段名明显对应常用上下文（如 company_id、period_from、ticket_id）时，
    会优先写成 Postman 变量占位，方便导入后直接联调。
    """

    seen_refs = set() if seen_refs is None else seen_refs
    if "$ref" in schema:
        ref = schema["$ref"]
        if ref in seen_refs:
            return {}
        seen_refs.add(ref)
        resolved = _resolve_ref(root_schema, ref)
        return _build_example_from_schema(
            schema=resolved,
            root_schema=root_schema,
            field_name=field_name,
            seen_refs=seen_refs,
        )

    if "anyOf" in schema:
        for option in schema["anyOf"]:
            if option.get("type") == "null":
                continue
            return _build_example_from_schema(
                schema=option,
                root_schema=root_schema,
                field_name=field_name,
                seen_refs=seen_refs,
            )
        return None

    if "oneOf" in schema:
        return _build_example_from_schema(
            schema=schema["oneOf"][0],
            root_schema=root_schema,
            field_name=field_name,
            seen_refs=seen_refs,
        )

    if "allOf" in schema:
        merged: dict[str, Any] = {}
        for option in schema["allOf"]:
            value = _build_example_from_schema(
                schema=option,
                root_schema=root_schema,
                field_name=field_name,
                seen_refs=seen_refs,
            )
            if isinstance(value, dict):
                merged.update(value)
        return merged

    if schema.get("enum"):
        return schema["enum"][0]

    schema_type = schema.get("type")
    if schema_type == "object" or "properties" in schema:
        properties = schema.get("properties", {})
        payload: dict[str, Any] = {}
        for property_name, property_schema in properties.items():
            payload[property_name] = _build_example_from_schema(
                schema=property_schema,
                root_schema=root_schema,
                field_name=property_name,
                seen_refs=seen_refs.copy(),
            )
        return payload

    if schema_type == "array":
        item_schema = schema.get("items", {})
        return [
            _build_example_from_schema(
                schema=item_schema,
                root_schema=root_schema,
                field_name=field_name,
                seen_refs=seen_refs.copy(),
            )
        ]

    if schema_type == "integer":
        return _default_integer_for_name(field_name)
    if schema_type == "number":
        return _default_number_for_name(field_name)
    if schema_type == "boolean":
        return _default_boolean_for_name(field_name)
    return _default_string_for_name(field_name)


def _resolve_ref(root_schema: dict[str, Any], ref: str) -> dict[str, Any]:
    """解析 `#/components/...` 风格的 schema 引用。"""

    value: Any = root_schema
    for part in ref.removeprefix("#/").split("/"):
        value = value[part]
    assert isinstance(value, dict)
    return value


def _default_integer_for_name(field_name: str | None) -> int:
    name = (field_name or "").lower()
    if "page_size" in name:
        return 20
    if "page" in name:
        return 1
    if "amount" in name:
        return 12345
    if "version" in name:
        return 1
    return 1


def _default_number_for_name(field_name: str | None) -> float:
    name = (field_name or "").lower()
    if "confidence" in name:
        return 0.96
    return 1.0


def _default_boolean_for_name(field_name: str | None) -> bool:
    name = (field_name or "").lower()
    if "auto_dispatch" in name:
        return True
    if "apply_to_future" in name:
        return False
    return True


def _default_string_for_name(field_name: str | None) -> str:
    name = (field_name or "value").lower()
    variable_name = _to_variable_name(name)
    if variable_name in DEFAULT_VARIABLE_VALUES:
        return f"{{{{{variable_name}}}}}"
    if "email" in name:
        return "demo.finance@keeya.local"
    if "locale" in name:
        return "{{locale}}"
    if "period_from" in name:
        return "{{periodFrom}}"
    if "period_to" in name:
        return "{{periodTo}}"
    if "token" in name:
        return "token_demo_001"
    if "invite" in name and "code" in name:
        return "{{inviteCode}}"
    if "url" in name or "link" in name:
        return "https://example.keeya.local/demo"
    if "date" in name or name.endswith("_at"):
        return "2026-04-20T10:00:00Z"
    if "currency" in name:
        return "EUR"
    if "channel" in name:
        return "web"
    if "role" in name:
        return "owner"
    if "reason" in name:
        return "manual verification for demo"
    if "name" in name:
        return "demo-value"
    if "notes" in name or "message" in name or "description" in name:
        return "demo note"
    if name.endswith("_id") or name == "id":
        return f"{name}_demo_1"
    return "demo-value"


def _to_variable_name(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", name)
    parts = [part for part in cleaned.split("_") if part]
    if not parts:
        return name
    return parts[0] + "".join(part[:1].upper() + part[1:] for part in parts[1:])


def _exported_at() -> str:
    return datetime.now(tz=UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _normalize_business_usage_text(text: str) -> str:
    """清理 docstring 中的参数段落，只保留业务用途主句。"""

    normalized = re.sub(r"\s+", " ", text).strip()
    normalized = re.split(r"\b(?:Args|Returns|Raises|Example|Examples):", normalized, maxsplit=1)[
        0
    ].strip()
    return normalized
