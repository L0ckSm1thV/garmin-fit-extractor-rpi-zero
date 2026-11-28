from garmin_node.database import Database
from garmin_node.notifications import NotificationQueue, TestProvider


def test_failed_notification_is_retried_without_duplicate_send(tmp_path):
    queue = NotificationQueue(Database(tmp_path / "db.sqlite"), TestProvider([False, True]))
    queue.initialize()
    event_id = queue.enqueue("import_completed", {"session": "test"})
    first_due = queue.event(event_id)["next_attempt_at"]
    assert queue.process_due(now=first_due) == 1
    assert queue.event(event_id)["status"] == "pending"
    assert queue.process_due(now=first_due + 31) == 1
    assert queue.event(event_id)["status"] == "sent"
    assert queue.process_due(now=999999) == 0
