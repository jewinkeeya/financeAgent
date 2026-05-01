from __future__ import annotations

import json
from pathlib import Path
from typing import TypedDict, cast

from keeya_api.infra.ocr_prompt_reference import resolve_ocr_prompt_runtime
from keeya_contracts.prompts import PromptManifestContract
from keeya_contracts.shared import OcrRuntimeContextContract
from keeya_domain import (
    Channel,
    DesktopSurface,
    SourceChannel,
    TaskState,
    VerificationStatus,
)

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PROMPT_ROOT = BACKEND_ROOT / "prompts/tasks/ingestion"
MANIFEST_PATH = PROMPT_ROOT / "manifest.json"
FIXTURE_ROOT = BACKEND_ROOT / "tests/fixtures/prompts/ocr"

ALLOWED_CONTEXTS = {
    # 这里的白名单只守护 OCR prompt pack 已显式建模的 role/channel
    # 组合，避免 manifest 悄悄引入未评审入口。employee + desktop 仅覆盖
    # 报销材料上传与 `parse_invoice_document` OCR 解析，不放大为员工可执行
    # 财务确认、批量修正或企业级流水处理的权限；这些动作仍由具体 prompt
    # manifest、runtime allowed_actions 与下游 API 权限测试继续约束。
    ("employee", "desktop"),
    ("employee", "team_bot"),
    ("finance", "desktop"),
    ("finance", "team_bot"),
    ("owner", "desktop"),
    ("owner", "team_bot"),
}


class PromptContext(TypedDict):
    role: str
    channel: str


class PromptEntry(TypedDict):
    prompt_id: str
    prompt_version: str
    module_hint: str
    purpose: str
    path: str
    supported_role: list[str]
    supported_channel: list[str]
    supported_contexts: list[PromptContext]


class PromptFragment(TypedDict):
    fragment_id: str
    schema_version: str
    path: str


class PromptManifest(TypedDict):
    schema_version: str
    fragments: list[PromptFragment]
    prompts: list[PromptEntry]


def _load_manifest() -> PromptManifest:
    payload = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    return cast(PromptManifest, payload)


def _load_fixture(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return cast(dict[str, object], payload)


def _load_case_fixtures(case_kind: str) -> list[dict[str, object]]:
    fixtures = [_load_fixture(path) for path in sorted(FIXTURE_ROOT.glob("*.json"))]
    return [fixture for fixture in fixtures if fixture["case_kind"] == case_kind]


def _reference_expectations() -> dict[str, dict[str, object]]:
    return {
        str(fixture["prompt_id"]): fixture
        for fixture in _load_case_fixtures("reference_metadata")
    }


def test_ocr_prompt_pack_files_exist() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_prompt_pack_files_exist
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest = _load_manifest()
    prompts = manifest["prompts"]
    fragments = manifest["fragments"]

    assert isinstance(prompts, list)
    assert len(prompts) == 3
    assert isinstance(fragments, list)

    for prompt in prompts:
        assert isinstance(prompt, dict)
        path = PROMPT_ROOT / str(prompt["path"])
        assert path.exists()
    for fragment in fragments:
        assert isinstance(fragment, dict)
        path = PROMPT_ROOT / str(fragment["path"])
        assert path.exists()


def test_ocr_prompt_manifest_paths_stay_within_prompt_pack() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_prompt_manifest_paths_stay_within_prompt_pack
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest = _load_manifest()

    for prompt in manifest["prompts"]:
        path = (PROMPT_ROOT / str(prompt["path"])).resolve()
        assert path.suffix == ".md"
        assert path.is_file()
        path.relative_to(PROMPT_ROOT.resolve())
    for fragment in manifest["fragments"]:
        path = (PROMPT_ROOT / str(fragment["path"])).resolve()
        assert path.suffix == ".md"
        assert path.is_file()
        path.relative_to(PROMPT_ROOT.resolve())


def test_ocr_prompt_manifest_matches_shared_contract_schema() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_prompt_manifest_matches_shared_contract_schema
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    payload = _load_manifest()
    # L10 fragment metadata 是 OCR prompt pack 的本地扩展，不写入
    # shared contract。本测试继续用严格契约守护 prompts 子树，避免 fragment
    # 扩展误改 prompt_id / version / supported_contexts 等跨模块契约字段。
    manifest = PromptManifestContract.model_validate({"prompts": payload["prompts"]})

    assert len(manifest.prompts) == 3
    assert {prompt.prompt_id for prompt in manifest.prompts} == set(_reference_expectations())


def test_ocr_prompt_manifest_has_versions_and_valid_contexts() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_prompt_manifest_has_versions_and_valid_contexts
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest = _load_manifest()
    prompts = manifest["prompts"]
    prompt_ids: list[str] = []

    assert manifest["schema_version"] == "ingestion_prompt_manifest.v2"
    assert manifest["fragments"] == [
        {
            "fragment_id": "l10_memory_summary",
            "schema_version": "l10_memory_summary.v1",
            "path": "l10_memory_summary.md",
        },
        {
            "fragment_id": "ocr.result_summary",
            "schema_version": "1",
            "path": "result_summary.md",
        },
        {
            "fragment_id": "bank_statement.result_summary",
            "schema_version": "1",
            "path": "result_summary.md",
        },
    ]

    for prompt in prompts:
        prompt_ids.append(str(prompt["prompt_id"]))
        assert prompt["prompt_version"]
        assert prompt["module_hint"] == "ocr"
        assert prompt["purpose"]
        assert prompt["supported_role"]
        assert prompt["supported_channel"]

        contexts = {
            (str(context["role"]), str(context["channel"]))
            for context in prompt["supported_contexts"]
        }
        assert contexts
        assert contexts.issubset(ALLOWED_CONTEXTS)
        assert all(
            role in prompt["supported_role"] and channel in prompt["supported_channel"]
            for role, channel in contexts
        )

    assert len(prompt_ids) == len(set(prompt_ids))


def test_ocr_prompt_manifest_versions_match_phase_two_runtime() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_prompt_manifest_versions_match_phase_two_runtime
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest = _load_manifest()
    expected_versions = {
        prompt_id: cast(dict[str, str], fixture["expected_reference"])["prompt_version"]
        for prompt_id, fixture in _reference_expectations().items()
    }

    assert {
        prompt["prompt_id"]: prompt["prompt_version"]
        for prompt in manifest["prompts"]
    } == expected_versions


def test_ocr_prompt_manifest_role_channel_matrix_matches_reference_fixtures() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_prompt_manifest_role_channel_matrix_matches_reference_fixtures
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest = _load_manifest()
    reference_expectations = _reference_expectations()

    for prompt in manifest["prompts"]:
        expected_reference = cast(
            dict[str, object],
            reference_expectations[str(prompt["prompt_id"])]["expected_reference"],
        )
        assert sorted(
            f"{context['role']}:{context['channel']}"
            for context in prompt["supported_contexts"]
        ) == sorted(
            cast(list[str], expected_reference["supported_contexts"])
        )


def test_ocr_prompt_manifest_remains_the_source_of_truth_for_prompt_files() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_prompt_manifest_remains_the_source_of_truth_for_prompt_files
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest = _load_manifest()
    manifest_paths = {str(prompt["path"]) for prompt in manifest["prompts"]}
    fragment_paths = {str(fragment["path"]) for fragment in manifest["fragments"]}
    prompt_files = {
        path.name
        for path in PROMPT_ROOT.glob("*.md")
        if path.name != "README.md" and path.name not in fragment_paths
    }

    assert manifest_paths == prompt_files


def _ocr_runtime_context(
    *,
    company_name: str | None = None,
    accounting_standard: str | None = None,
    base_currency: str | None = None,
    tax_jurisdiction: str | None = None,
    data_status_summary: str | None = None,
    verifier_required: bool | None = None,
    verification_summary: str | None = None,
    evidence_refs: list[str] | None = None,
) -> OcrRuntimeContextContract:
    # 中文注释：OCR runtime context 测试默认走 finance + desktop，
    # 因为 ocr.parse_invoice_document 当前 manifest 同时支持 finance / employee /
    # owner desktop；finance 是最贴近 PRD08 财务复核入口的角色。L8/L9 业务上下文
    # 由测试入参显式注入或留空，验证 fallback unknown 行为。
    return OcrRuntimeContextContract(
        actor_id="user_finance_1",
        company_id="company_demo",
        role="finance",
        channel=Channel.DESKTOP,
        source_channel=SourceChannel.DESKTOP,
        locale="fr-FR",
        module_hint="ocr",
        desktop_surface=DesktopSurface.OCR_REVIEW,
        team_bot_mode=None,
        surface=DesktopSurface.OCR_REVIEW.value,
        mode=None,
        task_state=TaskState.PENDING,
        verification_status=VerificationStatus.PENDING,
        requires_user_action_type=None,
        allowed_actions=["task.view_self", "ocr.review"],
        company_name=company_name,
        accounting_standard=accounting_standard,
        base_currency=base_currency,
        tax_jurisdiction=tax_jurisdiction,
        data_status_summary=data_status_summary,
        verifier_required=verifier_required,
        verification_summary=verification_summary,
        evidence_refs=evidence_refs if evidence_refs is not None else [],
    )


def test_ocr_prompt_runtime_layers_include_l8_l9_context_contract_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_prompt_runtime_layers_include_l8_l9_context_contract_fields
    OCR prompt runtime 必须从 OcrRuntimeContextContract 注入 L8 业务上下文
    （company_name / accounting_standard / base_currency / tax_jurisdiction /
    data_status_summary）和 L9 任务/验证字段（verifier_required /
    verification_summary / evidence_refs），缺失时显式 fallback `unknown` / `[]`。
    OCR 与非 OCR runtime 必须暴露同名 key，避免 prompt 侧出现两套字段命名。
    """
    populated = resolve_ocr_prompt_runtime(
        "ocr.parse_invoice_document",
        runtime_context=_ocr_runtime_context(
            company_name="Acme SAS",
            accounting_standard="PCG_2026",
            base_currency="EUR",
            tax_jurisdiction="FR",
            data_status_summary="latest_intake=PASS;pending_jobs=0",
            verifier_required=True,
            verification_summary="WARN: amount_ttc missing",
            evidence_refs=["ev_inv_001"],
        ),
    )

    populated_l8 = populated.layers["l8_runtime_context"]
    populated_l9 = populated.layers["l9_task_verification"]

    # L8 / L9 字段在 OCR runtime sections 内的 key 名称必须与非 OCR runtime
    # layer builder 保持一致，且值来自 contract 注入；不允许把 None / 空字符串
    # 渲染为 "null" 或硬编码 "unknown"。
    assert "company_name=Acme SAS" in populated_l8
    assert "accounting_standard=PCG_2026" in populated_l8
    assert "base_currency=EUR" in populated_l8
    assert "tax_jurisdiction=FR" in populated_l8
    assert "data_status_summary=latest_intake=PASS;pending_jobs=0" in populated_l8
    assert "verifier_required=true" in populated_l9
    assert "verification_summary=WARN: amount_ttc missing" in populated_l9
    assert "evidence_refs=ev_inv_001" in populated_l9

    # 缺失场景：runtime context 没有注入任何 L8/L9 业务上下文字段，OCR
    # prompt runtime 必须 fallback 到 "unknown" / "[]"，不能漏字段或推断。
    missing = resolve_ocr_prompt_runtime(
        "ocr.parse_invoice_document",
        runtime_context=_ocr_runtime_context(),
    )

    missing_l8 = missing.layers["l8_runtime_context"]
    missing_l9 = missing.layers["l9_task_verification"]

    assert "company_name=unknown" in missing_l8
    assert "accounting_standard=unknown" in missing_l8
    assert "base_currency=unknown" in missing_l8
    assert "tax_jurisdiction=unknown" in missing_l8
    assert "data_status_summary=unknown" in missing_l8
    assert "verifier_required=unknown" in missing_l9
    assert "verification_summary=unknown" in missing_l9
    assert "evidence_refs=[]" in missing_l9


def test_prompt_body_contract_keywords_match_shared_prompt_fixtures() -> None:
    # benchmark 和 prompt pack contract test 必须共享同一份关键词期望，
    # 否则修改 prompt 文本时很容易出现“基准已更新、单测仍在守旧字符串”或反过来的漂移。
    """
    测试说明：
    测试场景标识：
    test_prompt_body_contract_keywords_match_shared_prompt_fixtures
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    for fixture in _load_case_fixtures("prompt_body_keywords"):
        prompt_id = str(fixture["prompt_id"])
        expected_keywords = cast(list[str], fixture["expected_keywords"])
        expected_reference = cast(
            dict[str, str],
            _reference_expectations()[prompt_id]["expected_reference"],
        )
        prompt_path = BACKEND_ROOT.parent / expected_reference["prompt_path"]
        contents = prompt_path.read_text(encoding="utf-8")

        for keyword in expected_keywords:
            assert keyword in contents
