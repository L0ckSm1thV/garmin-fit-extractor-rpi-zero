"""Production notification worker with durable SQLite claims.

The worker never logs payloads or credential values. Deployment supplies a root-owned
secret reference through a separate credential mechanism; this draft ships none.
"""
from __future__ import annotations

import json
import time
import urllib.request
from dataclasses import dataclass


@dataclass(frozen=True)
class WebhookConfig:
    endpoint: str
    bearer_token: str


class WebhookProvider:
    def __init__(self, config: WebhookConfig):
        if not config.endpoint.startswith("https://"):
            raise ValueError("notification endpoint must use HTTPS")
        self.config = config

    def send(self, payload: dict) -> None:
        request = urllib.request.Request(
            self.config.endpoint,
            data=json.dumps(payload, separators=(",", ":")).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.config.bearer_token}"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            if response.status < 200 or response.status >= 300:
                raise RuntimeError(f"webhook HTTP {response.status}")


class NotificationWorker:
    schedule = (30, 120, 600, 3600, 21600)

    def __init__(self, database, provider):
        self.database, self.provider = database, provider

    def recover_stale(self, now: int | None = None, stale_after: int = 300) -> int:
        now = int(time.time() if now is None else now)
        with self.database.connect() as connection:
            return connection.execute("UPDATE notification_events SET status='pending', next_attempt_at=? WHERE status='processing' AND next_attempt_at<?", (now, now - stale_after)).rowcount

    def process_one(self, now: int | None = None) -> bool:
        now = int(time.time() if now is None else now)
        with self.database.connect() as connection:
            row = connection.execute("SELECT * FROM notification_events WHERE status='pending' AND next_attempt_at<=? ORDER BY created_at LIMIT 1", (now,)).fetchone()
            if not row or not connection.execute("UPDATE notification_events SET status='processing', next_attempt_at=? WHERE id=? AND status='pending'", (now, row["id"])).rowcount:
                return False
        error = None
        try:
            self.provider.send(json.loads(row["payload"]))
        except Exception as exc:  # Persist only class, not remote response/payload.
            error = type(exc).__name__
        attempts = row["attempts"] + 1
        with self.database.connect() as connection:
            if error is None:
                connection.execute("UPDATE notification_events SET status='sent', attempts=?, sent_at=? WHERE id=?", (attempts, now, row["id"]))
                connection.execute("INSERT INTO notification_attempts(event_id,attempted_at,success,error_class,detail) VALUES(?,?,?,?,NULL)", (row["id"], now, 1, None))
            else:
                delay = self.schedule[min(attempts - 1, len(self.schedule) - 1)]
                connection.execute("UPDATE notification_events SET status='pending', attempts=?, next_attempt_at=? WHERE id=?", (attempts, now + delay, row["id"]))
                connection.execute("INSERT INTO notification_attempts(event_id,attempted_at,success,error_class,detail) VALUES(?,?,?,?,NULL)", (row["id"], now, 0, error))
        return True
