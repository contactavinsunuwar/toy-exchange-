import base64, hashlib, hmac, json, os, secrets, time

DDL = """CREATE TABLE IF NOT EXISTS account(
 id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, pw_hash TEXT NOT NULL,
 household_id INTEGER UNIQUE REFERENCES household(id), role TEXT NOT NULL DEFAULT 'member',
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"""

SECRET = os.getenv("APP_SECRET") or secrets.token_hex(32)  # set APP_SECRET in production or sessions reset on restart
TOKEN_TTL = 8 * 3600

def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${h.hex()}"

def verify_password(pw: str, stored: str) -> bool:
    try:
        _, salt, h = stored.split("$")
        calc = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(calc.hex(), h)
    except Exception:
        return False

def check_password_policy(pw: str):
    if len(pw) < 10: raise ValueError("password must be at least 10 characters")
    if pw.lower() in {"password123", "1234567890", "qwertyuiop"}: raise ValueError("password too common")

def _b64(b: bytes) -> str: return base64.urlsafe_b64encode(b).decode().rstrip("=")
def _unb64(s: str) -> bytes: return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))

def make_token(account_id: int, role: str, household_id, ttl=TOKEN_TTL) -> str:
    body = _b64(json.dumps({"a": account_id, "r": role, "h": household_id, "exp": int(time.time()) + ttl}).encode())
    sig = _b64(hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"

def read_token(token: str):
    """Returns payload dict or None if invalid/expired."""
    try:
        body, sig = token.split(".")
        good = _b64(hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, good): return None
        data = json.loads(_unb64(body))
        return data if data["exp"] > time.time() else None
    except Exception:
        return None

class LoginLimiter:
    """Locks a key (email+ip) after max_fails failures within window seconds."""
    def __init__(self, max_fails=5, window=900):
        self.max, self.window, self.fails = max_fails, window, {}
    def _recent(self, key):
        now = time.time()
        self.fails[key] = [t for t in self.fails.get(key, []) if now - t < self.window]
        return self.fails[key]
    def blocked(self, key): return len(self._recent(key)) >= self.max
    def fail(self, key): self._recent(key).append(time.time())
    def reset(self, key): self.fails.pop(key, None)

DUMMY_HASH = hash_password("dummy-password-for-timing")  # equalizes timing for unknown emails