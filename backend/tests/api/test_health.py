from fastapi.testclient import TestClient

from keeya_api.app import app


def test_health_endpoint_returns_supported_job_states() -> None:
    """
    测试说明：
    测试场景标识：
    test_health_endpoint_returns_supported_job_states
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.get("/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["service"] == "api"
    assert payload["status"] == "ok"
    assert "pending" in payload["supported_job_states"]
