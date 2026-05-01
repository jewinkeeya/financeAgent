from __future__ import annotations

import json
from pathlib import Path
from typing import TypedDict, cast

from keeya_contracts.prompts import PromptManifestContract

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PROMPT_ROOT = BACKEND_ROOT / "prompts/tasks/verification"
MANIFEST_PATH = PROMPT_ROOT / "manifest.json"


class PromptEntry(TypedDict):
    prompt_id: str
    prompt_version: str
    module_hint: str
    purpose: str
    path: str
    supported_role: list[str]
    supported_channel: list[str]


class PromptManifest(TypedDict):
    prompts: list[PromptEntry]


def _load_manifest() -> PromptManifest:
    payload = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    return cast(PromptManifest, payload)


def test_verification_prompt_manifest_matches_shared_contract_schema() -> None:
    """
    测试说明：
    测试场景标识：
    test_verification_prompt_manifest_matches_shared_contract_schema
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest_payload = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    manifest = PromptManifestContract.model_validate(
        {"prompts": manifest_payload["prompts"]}
    )

    assert {prompt.prompt_id for prompt in manifest.prompts} == {
        "verification.ocr_high_risk"
    }


def test_verification_prompt_pack_files_exist_and_stay_in_pack() -> None:
    """
    测试说明：
    测试场景标识：
    test_verification_prompt_pack_files_exist_and_stay_in_pack
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest = _load_manifest()

    for prompt in manifest["prompts"]:
        path = (PROMPT_ROOT / prompt["path"]).resolve()
        assert path.is_file()
        assert path.suffix == ".md"
        path.relative_to(PROMPT_ROOT.resolve())


def test_verification_prompt_requires_structured_output_and_guardrails() -> None:
    """
    测试说明：
    测试场景标识：
    test_verification_prompt_requires_structured_output_and_guardrails
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest = _load_manifest()
    prompt_path = PROMPT_ROOT / manifest["prompts"][0]["path"]
    contents = prompt_path.read_text(encoding="utf-8")

    for keyword in (
        "PASS",
        "WARN",
        "FAIL",
        "verifier_agent_result.v1",
        "reason_code",
        "suggested_action",
        "conflict_detected",
        "Do not modify formal results",
        "Do not claim OCR extraction",
        "ingestion write decision",
        "independent verifier",
    ):
        assert keyword in contents
