from garmin_node.database import Database
from garmin_node.notification_worker import NotificationWorker

class Provider:
    def __init__(self, fail=False): self.fail = fail
    def send(self, _payload):
        if self.fail: raise RuntimeError("unavailable")

def queued(db, now=0):
    db.migrate()
    with db.connect() as c:
        c.execute("INSERT INTO notification_events(id,event_type,payload,status,attempts,next_attempt_at,created_at) VALUES('e','import_success','{}','pending',0,?,?)", (now, now))

def test_worker_retries_without_storing_error_detail(tmp_path):
    db = Database(tmp_path / "state.sqlite"); queued(db)
    assert NotificationWorker(db, Provider(True)).process_one(0)
    with db.connect() as c:
        event = c.execute("SELECT status,attempts,next_attempt_at FROM notification_events").fetchone()
        attempt = c.execute("SELECT error_class,detail FROM notification_attempts").fetchone()
    assert tuple(event) == ("pending", 1, 30)
    assert tuple(attempt) == ("RuntimeError", None)
    assert NotificationWorker(db, Provider()).process_one(30)
    with db.connect() as c: assert c.execute("SELECT status FROM notification_events").fetchone()[0] == "sent"
