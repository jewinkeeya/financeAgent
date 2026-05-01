from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class NotificationDedupeKey:
    job_id: str | int
    event_type: str | int
    recipient_id: str | int
    channel: str | int
    message_version: str | int


class NotificationDedupeStore:
    def __init__(self) -> None:
        self._seen: set[NotificationDedupeKey] = set()

    def try_claim(self, key: NotificationDedupeKey) -> bool:
        if key in self._seen:
            return False

        self._seen.add(key)
        return True

    def known_keys(self) -> frozenset[NotificationDedupeKey]:
        return frozenset(self._seen)
