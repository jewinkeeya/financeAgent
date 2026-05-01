from collections.abc import Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class SkillResult:
    skill: str
    action: str
    status: str
    payload: Mapping[str, object] = field(default_factory=dict)

    def snapshot(self) -> dict[str, object]:
        return {
            "skill": self.skill,
            "action": self.action,
            "status": self.status,
            "payload": dict(self.payload),
        }
