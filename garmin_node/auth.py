import hashlib
import hmac
import os
import secrets
import time
from dataclasses import dataclass

from .audit import write_audit


class PinError(ValueError):
    pass


@dataclass
class Session:
    token: str
    csrf_token: str
    expires_at: int


class AuthManager:
    N, R, P, DKLEN = 2**14, 8, 1, 32

    def __init__(self, db, idle=1200, maximum=28800, now=None):
        self.db, self.idle, self.maximum = db, idle, maximum
        self._now = now or time.time

    def _time(self):
        return int(self._now())

    def initialize(self):
        self.db.migrate()

    def _hash(self, pin, salt, n=None, r=None, p=None):
        return hashlib.scrypt(pin.encode(), salt=salt, n=n or self.N, r=r or self.R, p=p or self.P, dklen=self.DKLEN, maxmem=64 * 1024 * 1024)

    @staticmethod
    def _validate_pin(pin):
        if not (pin.isascii() and pin.isdigit() and len(pin) >= 6):
            raise PinError("PIN must contain at least six digits")

    def set_pin(self, pin):
        self._validate_pin(pin)
        now, salt, digest = self._time(), os.urandom(16), None
        digest = self._hash(pin, salt)
        with self.db.connect() as c:
            old = c.execute("SELECT generation FROM auth_config WHERE id=1").fetchone()
            generation = old["generation"] + 1 if old else 1
            c.execute("INSERT OR REPLACE INTO auth_config(id,salt,pin_hash,n,r,p,changed_at,generation) VALUES(1,?,?,?,?,?,?,?)", (salt, digest, self.N, self.R, self.P, now, generation))
            c.execute("DELETE FROM auth_sessions")
            c.execute("DELETE FROM login_failures")
            c.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('login_locked_until','0',?)", (now,))
        write_audit(self.db, "pin_changed", "success")

    def locked_until(self):
        with self.db.connect() as c:
            row = c.execute("SELECT value FROM settings WHERE key='login_locked_until'").fetchone()
        return int(row["value"]) if row and int(row["value"]) > self._time() else None

    def login(self, ip, pin):
        now, outcome, lock_activated, session = self._time(), "failure", False, None
        with self.db.connect() as c:
            locked = c.execute("SELECT value FROM settings WHERE key='login_locked_until'").fetchone()
            if locked and int(locked["value"]) > now:
                outcome = "locked"
            else:
                row = c.execute("SELECT * FROM auth_config WHERE id=1").fetchone()
                valid = bool(row) and hmac.compare_digest(self._hash(pin, row["salt"], row["n"], row["r"], row["p"]), row["pin_hash"])
                if not valid:
                    failures = c.execute("SELECT COUNT(*) n FROM login_failures WHERE success=0 AND attempted_at>=?", (now - 900,)).fetchone()["n"] + 1
                    c.execute("INSERT INTO login_failures(ip,attempted_at,success,delay_seconds) VALUES(?,?,0,?)", (ip, now, 2 if failures <= 3 else 10))
                    if failures >= 5:
                        c.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('login_locked_until',?,?)", (str(now + 900), now))
                        lock_activated = True
                else:
                    c.execute("INSERT INTO login_failures(ip,attempted_at,success,delay_seconds) VALUES(?,?,1,0)", (ip, now))
                    token, csrf, expires = secrets.token_urlsafe(32), secrets.token_urlsafe(24), now + self.maximum
                    c.execute("INSERT INTO auth_sessions(token_hash,csrf_hash,ip,created_at,last_seen_at,expires_at,generation) VALUES(?,?,?,?,?,?,?)", (hashlib.sha256(token.encode()).hexdigest(), hashlib.sha256(csrf.encode()).hexdigest(), ip, now, now, expires, row["generation"]))
                    session, outcome = Session(token, csrf, expires), "success"
        if lock_activated:
            write_audit(self.db, "login_lock", "activated", ip)
        write_audit(self.db, "login", outcome, ip)
        return session

    def verify_pin(self, pin):
        with self.db.connect() as c:
            row = c.execute("SELECT * FROM auth_config WHERE id=1").fetchone()
        return bool(row) and hmac.compare_digest(self._hash(pin, row["salt"], row["n"], row["r"], row["p"]), row["pin_hash"])

    def change_pin(self, current_pin, new_pin):
        if not self.verify_pin(current_pin):
            raise PinError("current PIN is incorrect")
        if hmac.compare_digest(current_pin, new_pin):
            raise PinError("new PIN must differ from current PIN")
        self.set_pin(new_pin)

    def session(self, token, csrf=None):
        if not token:
            return None
        now, token_hash = self._time(), hashlib.sha256(token.encode()).hexdigest()
        with self.db.connect() as c:
            row = c.execute("SELECT s.*,a.generation current_generation FROM auth_sessions s JOIN auth_config a ON a.id=1 WHERE token_hash=?", (token_hash,)).fetchone()
            if not row:
                return None
            if row["expires_at"] <= now or row["generation"] != row["current_generation"] or row["last_seen_at"] + self.idle <= now:
                c.execute("DELETE FROM auth_sessions WHERE token_hash=?", (token_hash,))
                return None
            if csrf and not hmac.compare_digest(row["csrf_hash"], hashlib.sha256(csrf.encode()).hexdigest()):
                return None
            c.execute("UPDATE auth_sessions SET last_seen_at=? WHERE token_hash=?", (now, row["token_hash"]))
            return row

    def logout(self, token, ip=None):
        with self.db.connect() as c:
            c.execute("DELETE FROM auth_sessions WHERE token_hash=?", (hashlib.sha256(token.encode()).hexdigest(),))
        write_audit(self.db, "logout", "success", ip)
