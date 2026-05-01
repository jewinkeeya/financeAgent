from __future__ import annotations

import json
from pathlib import Path

FIXTURE_PATH = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "analysis"
    / "sql_50_benchmark.json"
)
REQUIRED_SAMPLE_KEYS = {
    "sample_id",
    "index",
    "category",
    "question",
    "gold_sql",
    "gold_result",
}


def _load_fixture() -> dict[str, object]:
    payload = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def test_analysis_sql_fixture_contains_50_samples() -> None:
    """
    测试说明：
    测试场景标识：
    test_analysis_sql_fixture_contains_50_samples
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    fixture = _load_fixture()
    assert fixture["suite"] == "analysis_sql_50"
    samples = fixture["samples"]
    assert isinstance(samples, list)
    assert len(samples) == 50


def test_analysis_sql_fixture_sample_keys_and_ids_are_stable() -> None:
    """
    测试说明：
    测试场景标识：
    test_analysis_sql_fixture_sample_keys_and_ids_are_stable
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    fixture = _load_fixture()
    samples = fixture["samples"]
    assert isinstance(samples, list)

    sample_ids: list[str] = []
    indexes: list[int] = []
    for sample in samples:
        assert isinstance(sample, dict)
        assert REQUIRED_SAMPLE_KEYS <= set(sample.keys())
        sample_id = sample["sample_id"]
        index = sample["index"]
        assert isinstance(sample_id, str)
        assert isinstance(index, int)
        sample_ids.append(sample_id)
        indexes.append(index)

    assert sample_ids == [f"analysis_sql_{index:03d}" for index in range(1, 51)]
    assert indexes == list(range(1, 51))


def test_analysis_sql_fixture_enforces_readonly_and_company_scope_constraints() -> None:
    """
    测试说明：
    测试场景标识：
    test_analysis_sql_fixture_enforces_readonly_and_company_scope_constraints
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    fixture = _load_fixture()
    samples = fixture["samples"]
    assert isinstance(samples, list)

    for sample in samples:
        assert isinstance(sample, dict)
        gold_sql = str(sample["gold_sql"]).strip().lower()
        # 50题夹具是 NL2SQL 的金标基线，必须先确保 SQL 本身满足受控执行边界，
        # 否则后续把该夹具接入自动评分时会出现“金标本身越界”的误报。
        assert "company_id" in gold_sql
        assert ":company_id" in gold_sql
        assert (
            gold_sql.startswith("select")
            or gold_sql.startswith("with")
            or gold_sql.startswith("--")
        )
        assert "insert " not in gold_sql
        assert "update " not in gold_sql
        assert "delete " not in gold_sql
        assert "drop " not in gold_sql
        assert "alter " not in gold_sql
        assert "truncate " not in gold_sql
