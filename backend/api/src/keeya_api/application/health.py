from keeya_contracts.health import HealthResponse
from keeya_domain.jobs import JOB_STATE_ORDER


def build_health_response() -> HealthResponse:
    return HealthResponse(
        service="api",
        status="ok",
        supported_job_states=list(JOB_STATE_ORDER),
    )
