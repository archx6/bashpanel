import hashlib
import hmac
import secrets
import time

from .config import read_json, write_json

MAX_AGE_FAILS = 900


def digest(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**17, r=8, p=1, maxmem=2**28).hex()


class Auth:
    def __init__(self, data):
        self.path, self.sessions_path = data / "auth.json", data / "sessions.json"
        self.sessions = read_json(self.sessions_path, {})
        self.fails = {}

    @property
    def configured(self):
        return self.path.exists()

    def set_password(self, password):
        if not isinstance(password, str) or (password and not 10 <= len(password) <= 200):
            raise ValueError("Use 10 to 200 characters.")
        salt = secrets.token_bytes(16)
        if password:
            write_json(self.path, {"salt": salt.hex(), "hash": digest(password, salt)})
        else:
            self.path.unlink(missing_ok=True)
        self.sessions = {}
        write_json(self.sessions_path, {})

    def verify(self, password):
        stored = read_json(self.path)
        return bool(stored) and isinstance(password, str) and len(password) <= 200 and hmac.compare_digest(
            digest(password, bytes.fromhex(stored["salt"])), stored["hash"])

    def wait(self, peer):
        count, last = self.fails.get(peer, (0, 0))
        if time.time() - last > MAX_AGE_FAILS:
            self.fails.pop(peer, None)
            return 0
        return max(0, last + min(2 ** (count - 4), 600) - time.time()) if count >= 5 else 0

    def failed(self, peer):
        self.fails[peer] = (self.fails.get(peer, (0, 0))[0] + 1, time.time())

    def open(self, peer, hours):
        self.fails.pop(peer, None)
        now, token, csrf = time.time(), secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        self.sessions = {k: v for k, v in self.sessions.items() if v["until"] > now}
        self.sessions[hashlib.sha256(token.encode()).hexdigest()] = {"until": now + hours * 3600, "csrf": csrf}
        write_json(self.sessions_path, self.sessions)
        return token

    def session(self, token):
        s = self.sessions.get(hashlib.sha256((token or "").encode()).hexdigest())
        return s if s and s["until"] > time.time() else None

    def close(self, token):
        self.sessions.pop(hashlib.sha256((token or "").encode()).hexdigest(), None)
        write_json(self.sessions_path, self.sessions)
