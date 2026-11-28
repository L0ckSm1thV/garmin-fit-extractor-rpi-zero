"""Timer entrypoint. Missing credentials is a safe no-send state."""
import os
from pathlib import Path
from .config import Settings
from .database import Database
from .notification_worker import NotificationWorker, WebhookConfig, WebhookProvider

def main() -> int:
    directory = os.environ.get("CREDENTIALS_DIRECTORY")
    if not directory:
        return 0
    root = Path(directory)
    endpoint, token = root / "notification-endpoint", root / "notification-token"
    if not endpoint.is_file() or not token.is_file():
        return 0
    provider = WebhookProvider(WebhookConfig(endpoint.read_text().strip(), token.read_text().strip()))
    worker = NotificationWorker(Database(Settings.from_env().database_path), provider)
    worker.database.migrate(); worker.recover_stale()
    while worker.process_one():
        pass
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
