import hashlib
import json
import os
import time
import uuid
from abc import ABC, abstractmethod
from pathlib import Path

from .secrets import ProductionSecretStore

EVENT_TYPES = ("import_success", "import_failure", "remote_upload_failure", "low_disk", "system_error")


class SecretStore(ABC):
    @abstractmethod
    def get(self, reference: str): raise NotImplementedError
    @abstractmethod
    def set(self, reference: str, value: str): raise NotImplementedError
    @abstractmethod
    def remove(self, reference: str): raise NotImplementedError


class TestSecretStore(SecretStore):
    """In-memory test-only secret store; no webhook is ever invoked."""
    __test__ = False
    def __init__(self): self._values = {}
    def get(self, reference): return self._values.get(reference)
    def set(self, reference, value): self._values[reference] = value
    def remove(self, reference): self._values.pop(reference, None)


class FileTestSecretStore(SecretStore):
    """Test-only local secret store below the ignored development data root."""
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def _path(self, reference):
        return self.root / hashlib.sha256(reference.encode()).hexdigest()

    def get(self, reference):
        path = self._path(reference)
        return path.read_text(encoding="utf-8") if path.is_file() else None

    def set(self, reference, value):
        path = self._path(reference)
        temporary = path.with_suffix(".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(value)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        os.chmod(path, 0o600)

    def remove(self, reference):
        self._path(reference).unlink(missing_ok=True)


class TestProvider:
    __test__ = False
    def __init__(self, outcomes=None): self.outcomes, self.payloads = list(outcomes or [True]), []
    def send(self, payload):
        self.payloads.append(payload)
        return self.outcomes.pop(0) if self.outcomes else True


class NotificationQueue:
    schedule = (0, 30, 120, 600, 3600)
    WEBHOOK_REF = "notification:webhook"

    def __init__(self, db, provider, secret_store=None):
        self.db, self.provider, self.secret_store = db, provider, secret_store or TestSecretStore()

    def initialize(self): self.db.migrate()

    def settings(self):
        with self.db.connect() as connection:
            row = connection.execute("SELECT enabled, secret_ref FROM notification_settings WHERE id=1").fetchone()
            rows = connection.execute("SELECT event_type, enabled FROM notification_event_settings").fetchall()
        events = {event: True for event in EVENT_TYPES}
        events.update({row["event_type"]: bool(row["enabled"]) for row in rows})
        return {"enabled": bool(row["enabled"]), "configured": bool(row["secret_ref"] and self.secret_store.get(row["secret_ref"])), "events": events}

    def update_settings(self, enabled, events=None, webhook_secret=None, remove_webhook=False):
        if webhook_secret is not None and (not isinstance(webhook_secret, str) or not webhook_secret):
            raise ValueError("webhook secret must be a non-empty string")
        if events is not None:
            unknown = set(events) - set(EVENT_TYPES)
            if unknown or any(not isinstance(value, bool) for value in events.values()):
                raise ValueError("invalid notification event settings")
        with self.db.connect() as connection:
            secret_ref = self.WEBHOOK_REF if webhook_secret is not None else None
            connection.execute("UPDATE notification_settings SET enabled=?, secret_ref=CASE WHEN ? THEN NULL WHEN ? IS NOT NULL THEN ? ELSE secret_ref END, updated_at=? WHERE id=1", (int(enabled), int(remove_webhook), secret_ref, self.WEBHOOK_REF, int(time.time())))
            if events:
                for event, event_enabled in events.items():
                    connection.execute("UPDATE notification_event_settings SET enabled=?, updated_at=? WHERE event_type=?", (int(event_enabled), int(time.time()), event))
        if webhook_secret is not None: self.secret_store.set(self.WEBHOOK_REF, webhook_secret)
        if remove_webhook: self.secret_store.remove(self.WEBHOOK_REF)
        return self.settings()

    def enqueue(self, event_type, payload, now=None):
        # Preserve the original C1 queue event name while storing the stricter
        # per-event preference name introduced in schema v3.
        event_type = {"import_completed": "import_success"}.get(event_type, event_type)
        if event_type not in EVENT_TYPES:
            raise ValueError("unknown notification event type")
        settings = self.settings()
        if not settings["enabled"] or not settings["events"][event_type]: return None
        now, event_id = int(time.time() if now is None else now), uuid.uuid4().hex
        with self.db.connect() as connection:
            connection.execute("INSERT INTO notification_events(id,event_type,payload,status,attempts,next_attempt_at,created_at) VALUES(?,?,?,'pending',0,?,?)", (event_id, event_type, json.dumps(payload), now, now))
        return event_id

    def event(self, event_id):
        with self.db.connect() as connection:
            row = connection.execute("SELECT * FROM notification_events WHERE id=?", (event_id,)).fetchone()
        return dict(row) if row else None

    def process_due(self, now=None):
        now, done = int(time.time() if now is None else now), 0
        with self.db.connect() as connection:
            rows = connection.execute("SELECT * FROM notification_events WHERE status='pending' AND next_attempt_at<=? ORDER BY created_at", (now,)).fetchall()
            for row in rows:
                if not connection.execute("UPDATE notification_events SET status='processing' WHERE id=? AND status='pending'", (row["id"],)).rowcount: continue
                success, attempts = self.provider.send(json.loads(row["payload"])), row["attempts"] + 1
                if success: connection.execute("UPDATE notification_events SET status='sent',attempts=?,sent_at=? WHERE id=?", (attempts, now, row["id"]))
                else: connection.execute("UPDATE notification_events SET status='pending',attempts=?,next_attempt_at=? WHERE id=?", (attempts, now + self.schedule[min(attempts, len(self.schedule)-1)], row["id"]))
                connection.execute("INSERT INTO notification_attempts(event_id,attempted_at,success,error_class,detail) VALUES(?,?,?,?,?)", (row["id"], now, int(success), None if success else "test_failure", None))
                done += 1
        return done
