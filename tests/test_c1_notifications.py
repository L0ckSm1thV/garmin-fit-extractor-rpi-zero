from garmin_node.database import Database
from garmin_node.notifications import EVENT_TYPES, NotificationQueue, TestProvider, TestSecretStore


def test_notification_settings_persist_enabled_state_without_persisting_secret(tmp_path):
    database = Database(tmp_path / "db.sqlite")
    secrets = TestSecretStore()
    queue = NotificationQueue(database, TestProvider(), secret_store=secrets)
    queue.initialize()

    saved = queue.update_settings(False, webhook_secret="test-only-token")

    assert saved["enabled"] is False
    assert saved["configured"] is True
    assert saved["events"] == {event: True for event in EVENT_TYPES}
    restarted = NotificationQueue(database, TestProvider(), secret_store=secrets)
    restarted.initialize()
    assert restarted.settings()["enabled"] is False
    assert restarted.settings()["configured"] is True
    assert secrets.get("notification:webhook") == "test-only-token"
    with database.connect() as connection:
        assert "test-only-token" not in " ".join(str(value) for row in connection.execute("SELECT * FROM notification_settings") for value in row)


def test_disabled_notification_settings_prevent_enqueue(tmp_path):
    queue = NotificationQueue(Database(tmp_path / "db.sqlite"), TestProvider(), secret_store=TestSecretStore())
    queue.initialize()
    queue.update_settings(False)

    assert queue.enqueue("import_completed", {"session": "test"}) is None
