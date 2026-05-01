from pydantic import BaseModel


class HealthResponse(BaseModel):
    service: str
    status: str
    supported_job_states: list[str]
