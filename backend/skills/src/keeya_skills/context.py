from collections.abc import Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class SkillContext:
    company_id: str
    role: str
    channel: str
    locale: str = "en-US"
    metadata: Mapping[str, object] = field(default_factory=dict)

    def snapshot(self) -> dict[str, object]:
        return {
            "company_id": self.company_id,
            "role": self.role,
            "channel": self.channel,
            "locale": self.locale,
            "metadata": dict(self.metadata),
        }
