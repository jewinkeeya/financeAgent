from keeya_skills.analysis import FUNCTIONS as ANALYSIS_FUNCTIONS
from keeya_skills.analysis import TOOL_SCHEMAS as ANALYSIS_TOOL_SCHEMAS
from keeya_skills.approvals import FUNCTIONS as APPROVAL_FUNCTIONS
from keeya_skills.approvals import TOOL_SCHEMAS as APPROVAL_TOOL_SCHEMAS
from keeya_skills.base import FunctionHandler, UnknownFunctionError
from keeya_skills.ingestion import FUNCTIONS as INGESTION_FUNCTIONS
from keeya_skills.ingestion import TOOL_SCHEMAS as INGESTION_TOOL_SCHEMAS
from keeya_skills.reconciliation import FUNCTIONS as RECONCILIATION_FUNCTIONS
from keeya_skills.reconciliation import TOOL_SCHEMAS as RECONCILIATION_TOOL_SCHEMAS
from keeya_skills.reports import FUNCTIONS as REPORT_FUNCTIONS
from keeya_skills.reports import TOOL_SCHEMAS as REPORT_TOOL_SCHEMAS

FUNCTIONS_BY_SKILL: dict[str, dict[str, FunctionHandler]] = {
    "ingestion": INGESTION_FUNCTIONS,
    "reconciliation": RECONCILIATION_FUNCTIONS,
    "reports": REPORT_FUNCTIONS,
    "analysis": ANALYSIS_FUNCTIONS,
    "approvals": APPROVAL_FUNCTIONS,
}

TOOL_SCHEMAS_BY_SKILL: dict[str, list[dict[str, object]]] = {
    "ingestion": INGESTION_TOOL_SCHEMAS,
    "reconciliation": RECONCILIATION_TOOL_SCHEMAS,
    "reports": REPORT_TOOL_SCHEMAS,
    "analysis": ANALYSIS_TOOL_SCHEMAS,
    "approvals": APPROVAL_TOOL_SCHEMAS,
}

FUNCTION_REGISTRY: dict[str, FunctionHandler] = {}

for functions in FUNCTIONS_BY_SKILL.values():
    duplicate_names = set(FUNCTION_REGISTRY).intersection(functions)
    if duplicate_names:
        duplicate_list = ", ".join(sorted(duplicate_names))
        raise ValueError(f"duplicate function registrations: {duplicate_list}")
    FUNCTION_REGISTRY.update(functions)


def _validate_tool_schema_registry() -> None:
    # 中文注释：schema registry 是 LLM 可见 tool 名的唯一可执行真相源。
    # 启动时直接比对 FunctionHandler 注册表，任何漏配或多配都 fail fast，
    # 避免模型看到不存在的工具，或正式函数缺少 schema 而无法按 module 注入。
    schema_names_by_skill: dict[str, set[str]] = {}
    all_schema_names: set[str] = set()
    for skill_name, tool_schemas in TOOL_SCHEMAS_BY_SKILL.items():
        names: list[str] = []
        for tool_schema in tool_schemas:
            raw_name = tool_schema.get("name")
            if not isinstance(raw_name, str) or not raw_name.strip():
                raise ValueError(f"invalid tool schema name in skill: {skill_name}")
            names.append(raw_name)
        duplicate_names = sorted({name for name in names if names.count(name) > 1})
        if duplicate_names:
            duplicate_list = ", ".join(duplicate_names)
            raise ValueError(f"duplicate tool schemas in {skill_name}: {duplicate_list}")
        schema_names_by_skill[skill_name] = set(names)
        overlapping_names = all_schema_names.intersection(names)
        if overlapping_names:
            duplicate_list = ", ".join(sorted(overlapping_names))
            raise ValueError(f"duplicate tool schemas across skills: {duplicate_list}")
        all_schema_names.update(names)

    for skill_name, functions in FUNCTIONS_BY_SKILL.items():
        function_names = set(functions)
        schema_names = schema_names_by_skill.get(skill_name, set())
        if function_names != schema_names:
            missing_schema_names = sorted(function_names - schema_names)
            extra_schema_names = sorted(schema_names - function_names)
            raise ValueError(
                "tool schema/function mismatch for "
                f"{skill_name}: missing={missing_schema_names}, extra={extra_schema_names}"
            )

    if set(FUNCTION_REGISTRY) != all_schema_names:
        missing_schema_names = sorted(set(FUNCTION_REGISTRY) - all_schema_names)
        extra_schema_names = sorted(all_schema_names - set(FUNCTION_REGISTRY))
        raise ValueError(
            "tool schema registry mismatch: "
            f"missing={missing_schema_names}, extra={extra_schema_names}"
        )


_validate_tool_schema_registry()


def list_skills() -> tuple[str, ...]:
    return tuple(FUNCTIONS_BY_SKILL)


def list_functions(skill_name: str | None = None) -> tuple[str, ...]:
    if skill_name is None:
        return tuple(FUNCTION_REGISTRY)
    return tuple(FUNCTIONS_BY_SKILL[skill_name])


def get_function_handler(function_name: str) -> FunctionHandler:
    try:
        return FUNCTION_REGISTRY[function_name]
    except KeyError as exc:
        raise UnknownFunctionError(function_name) from exc
