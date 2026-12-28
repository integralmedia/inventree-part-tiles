"""SQLite-backed reader client registry for the Bambu collector Reader API.

Stores only SHA-256 hashes of claim secrets and Bearer tokens. Readers either:
1. Self-register as ``pending`` with a 6-character pairing code, wait for admin approval
   (``python -m bambu_collector readers approve <CODE>``), and claim their one-time token; or
2. Use a pre-issued token created with ``python -m bambu_collector readers create "<name>"``.
"""

from datetime import datetime, timezone
import hashlib
import hmac
import re
import secrets
import sqlite3
import threading

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
READER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$")
DEVICE_ID_RE = re.compile(r"^[0-9A-F]{6,64}$")


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _format_code(raw):
    return f"{raw[:3]}-{raw[3:]}"


def _normalize_code(value):
    cleaned = re.sub(r"[^A-Za-z0-9]", "", str(value or "")).upper()
    return cleaned if len(cleaned) == 6 else None


def _generate_code():
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))


def clean_reader_id(value):
    text = str(value or "").strip()
    if not READER_ID_RE.match(text):
        raise ValueError("reader_id must be 3-64 characters of letters, digits, '.', '_' or '-'.")
    return text


def clean_name(value, fallback=""):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return (text or fallback)[:80]


def clean_device_id(value):
    text = re.sub(r"[^0-9A-Fa-f]", "", str(value or "")).upper()
    if not text or set(text) == {"0"} or not DEVICE_ID_RE.match(text):
        return ""
    return text


class ReaderRegistry:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS readers (
                reader_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                status TEXT NOT NULL,
                pairing_code TEXT UNIQUE,
                claim_secret_hash TEXT NOT NULL DEFAULT '',
                token_hash TEXT NOT NULL DEFAULT '',
                token_claimed INTEGER NOT NULL DEFAULT 0,
                app_version TEXT NOT NULL DEFAULT '',
                device_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                approved_at TEXT,
                revoked_at TEXT,
                last_seen_at TEXT,
                last_ip TEXT NOT NULL DEFAULT ''
            )
            """
        )
        cols = {row["name"] for row in self.db.execute("PRAGMA table_info(readers)").fetchall()}
        if "device_id" not in cols:
            self.db.execute("ALTER TABLE readers ADD COLUMN device_id TEXT NOT NULL DEFAULT ''")

    def _public_row(self, row):
        raw_code = row["pairing_code"] or ""
        return {
            "reader_id": row["reader_id"],
            "name": row["name"],
            "status": row["status"],
            "pairing_code": _format_code(raw_code) if raw_code else None,
            "token_claimed": bool(row["token_claimed"]),
            "app_version": row["app_version"],
            "device_id": row["device_id"] or "",
            "created_at": row["created_at"],
            "approved_at": row["approved_at"],
            "revoked_at": row["revoked_at"],
            "last_seen_at": row["last_seen_at"],
            "last_ip": row["last_ip"],
        }

    def _unique_pairing_code(self):
        for _ in range(20):
            code = _generate_code()
            exists = self.db.execute("SELECT 1 FROM readers WHERE pairing_code = ?", (code,)).fetchone()
            if exists is None:
                return code
        raise RuntimeError("Could not allocate a unique pairing code.")

    def register(self, reader_id, name="", app_version="", ip="", device_id=""):
        """Create or resume a pending reader registration.

        Approved readers are never reset; revoked readers stay blocked until deleted or re-approved.
        """
        rid = clean_reader_id(reader_id)
        display = clean_name(name, fallback=rid)
        ver = str(app_version or "")[:40]
        dev_id = clean_device_id(device_id)
        now = _now()
        with self.lock:
            row = self.db.execute("SELECT * FROM readers WHERE reader_id = ?", (rid,)).fetchone()
            if row is not None:
                if row["status"] == "revoked":
                    return {"reader_id": rid, "status": "revoked", "pairing_code": None, "claim_secret": None}
                if row["status"] == "approved":
                    return {"reader_id": rid, "status": "approved", "pairing_code": None, "claim_secret": None}
                # Still pending: rotate claim_secret so a rebooted Pi can resume pairing safely.
                secret = secrets.token_urlsafe(24)
                code = row["pairing_code"] or self._unique_pairing_code()
                stored_dev_id = dev_id or (row["device_id"] or "")
                self.db.execute(
                    "UPDATE readers SET name = ?, app_version = ?, device_id = ?, pairing_code = ?, "
                    "claim_secret_hash = ?, last_seen_at = ?, last_ip = ? WHERE reader_id = ?",
                    (display, ver, stored_dev_id, code, _sha256(secret), now, str(ip or "")[:64], rid),
                )
                return {
                    "reader_id": rid,
                    "name": display,
                    "status": "pending",
                    "pairing_code": _format_code(code),
                    "claim_secret": secret,
                }
            secret = secrets.token_urlsafe(24)
            code = self._unique_pairing_code()
            self.db.execute(
                "INSERT INTO readers "
                "(reader_id, name, status, pairing_code, claim_secret_hash, token_hash, token_claimed, "
                " app_version, device_id, created_at, last_seen_at, last_ip) "
                "VALUES (?, ?, 'pending', ?, ?, '', 0, ?, ?, ?, ?, ?)",
                (rid, display, code, _sha256(secret), ver, dev_id, now, now, str(ip or "")[:64]),
            )
            return {
                "reader_id": rid,
                "name": display,
                "status": "pending",
                "pairing_code": _format_code(code),
                "claim_secret": secret,
            }

    def claim(self, reader_id, claim_secret, ip=""):
        """Check approval status and exchange an approved pairing for a one-time Bearer token."""
        rid = clean_reader_id(reader_id)
        secret = str(claim_secret or "")
        if not secret:
            return 401, {"error": "Missing claim_secret.", "code": "invalid_claim"}
        secret_hash = _sha256(secret)
        now = _now()
        with self.lock:
            row = self.db.execute("SELECT * FROM readers WHERE reader_id = ?", (rid,)).fetchone()
            if row is None:
                return 404, {"error": "Reader is not registered.", "code": "not_found"}
            if row["status"] == "revoked":
                return 403, {"error": "Reader has been revoked.", "code": "revoked"}
            if not row["claim_secret_hash"] or not hmac.compare_digest(row["claim_secret_hash"], secret_hash):
                if row["token_claimed"]:
                    return 409, {"error": "Token has already been claimed.", "code": "already_claimed"}
                return 401, {"error": "Invalid claim secret.", "code": "invalid_claim"}
            if row["status"] == "pending":
                self.db.execute(
                    "UPDATE readers SET last_seen_at = ?, last_ip = ? WHERE reader_id = ?",
                    (now, str(ip or "")[:64], rid),
                )
                return 200, {
                    "reader_id": rid,
                    "status": "pending",
                    "pairing_code": _format_code(row["pairing_code"]) if row["pairing_code"] else None,
                }
            # Approved and unclaimed -> issue token once and clear claim secret.
            token = f"bcr_{secrets.token_urlsafe(32)}"
            self.db.execute(
                "UPDATE readers SET token_hash = ?, token_claimed = 1, claim_secret_hash = '', "
                "pairing_code = NULL, last_seen_at = ?, last_ip = ? WHERE reader_id = ?",
                (_sha256(token), now, str(ip or "")[:64], rid),
            )
            return 200, {
                "reader_id": rid,
                "name": row["name"],
                "status": "approved",
                "token": token,
            }

    def verify(self, token, reader_id=None, ip=""):
        """Validate a Bearer token. Returns public reader dict on success, or None."""
        raw = str(token or "").strip()
        if not raw:
            return None
        candidate_hash = _sha256(raw)
        now = _now()
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM readers WHERE token_hash = ? AND status = 'approved'",
                (candidate_hash,),
            ).fetchone()
            if row is None or not hmac.compare_digest(row["token_hash"], candidate_hash):
                return None
            if reader_id and row["reader_id"] != str(reader_id).strip():
                return None
            clean_ip = str(ip or "")[:64]
            self.db.execute(
                "UPDATE readers SET last_seen_at = ?, last_ip = ? WHERE reader_id = ?",
                (now, clean_ip, row["reader_id"]),
            )
            out = self._public_row(row)
            out["last_seen_at"] = now
            out["last_ip"] = clean_ip
            return out

    def update_device_id(self, reader_id, device_id):
        """Record/update a reader's hardware device ID. Returns True if the stored value changed."""
        cleaned = clean_device_id(device_id)
        if not cleaned:
            return False
        rid = str(reader_id or "").strip()
        if not rid:
            return False
        with self.lock:
            row = self.db.execute("SELECT device_id FROM readers WHERE reader_id = ?", (rid,)).fetchone()
            if row is None or (row["device_id"] or "") == cleaned:
                return False
            self.db.execute("UPDATE readers SET device_id = ? WHERE reader_id = ?", (cleaned, rid))
            return True

    def _find_locked(self, target):
        raw = str(target or "").strip()
        if not raw:
            return None
        row = self.db.execute("SELECT * FROM readers WHERE reader_id = ?", (raw,)).fetchone()
        if row is not None:
            return row
        code = _normalize_code(raw)
        if code:
            return self.db.execute("SELECT * FROM readers WHERE pairing_code = ?", (code,)).fetchone()
        return None

    def approve(self, target, expected_code=None, name=None):
        now = _now()
        expected = _normalize_code(expected_code) if expected_code is not None and str(expected_code).strip() else None
        if expected_code is not None and str(expected_code).strip() and expected is None:
            raise ValueError("Invalid pairing code format.")
        with self.lock:
            row = self._find_locked(target)
            if row is None:
                return None
            if row["status"] == "approved":
                return self._public_row(row)
            if expected is not None and (row["pairing_code"] or "") != expected:
                raise ValueError("Pairing code no longer matches this pending reader.")
            new_name = clean_name(name, fallback=row["name"]) if name is not None else row["name"]
            self.db.execute(
                "UPDATE readers SET status = 'approved', name = ?, approved_at = ?, revoked_at = NULL WHERE reader_id = ?",
                (new_name, now, row["reader_id"]),
            )
            updated = self.db.execute("SELECT * FROM readers WHERE reader_id = ?", (row["reader_id"],)).fetchone()
            return self._public_row(updated)

    def rename(self, target, name):
        new_name = clean_name(name)
        if not new_name:
            raise ValueError("Reader name cannot be empty.")
        with self.lock:
            row = self._find_locked(target)
            if row is None:
                return None
            self.db.execute("UPDATE readers SET name = ? WHERE reader_id = ?", (new_name, row["reader_id"]))
            updated = self.db.execute("SELECT * FROM readers WHERE reader_id = ?", (row["reader_id"],)).fetchone()
            return self._public_row(updated)

    def has_pending(self):
        with self.lock:
            return self.db.execute("SELECT 1 FROM readers WHERE status = 'pending' LIMIT 1").fetchone() is not None

    def revoke(self, target):
        now = _now()
        with self.lock:
            row = self._find_locked(target)
            if row is None:
                return None
            self.db.execute(
                "UPDATE readers SET status = 'revoked', revoked_at = ?, token_hash = '', "
                "claim_secret_hash = '', pairing_code = NULL WHERE reader_id = ?",
                (now, row["reader_id"]),
            )
            updated = self.db.execute("SELECT * FROM readers WHERE reader_id = ?", (row["reader_id"],)).fetchone()
            return self._public_row(updated)

    def delete(self, target):
        with self.lock:
            row = self._find_locked(target)
            if row is None:
                return False
            self.db.execute("DELETE FROM readers WHERE reader_id = ?", (row["reader_id"],))
            return True

    def create_preissued(self, name, reader_id=None):
        """Create an immediately approved reader with a plaintext Bearer token returned once."""
        rid = clean_reader_id(reader_id) if reader_id else f"reader-{secrets.token_hex(4)}"
        display = clean_name(name, fallback=rid)
        token = f"bcr_{secrets.token_urlsafe(32)}"
        row = self.create_preissued_with_hash(display, _sha256(token), reader_id=rid)
        return row, token

    def create_preissued_with_hash(self, name, token_hash, reader_id=None):
        """Create an immediately approved reader from a pre-computed SHA-256 token hash."""
        digest = str(token_hash or "").strip().lower()
        if not re.match(r"^[0-9a-f]{64}$", digest):
            raise ValueError("token_hash must be a 64-character lowercase SHA-256 hex digest.")
        rid = clean_reader_id(reader_id) if reader_id else f"reader-{secrets.token_hex(4)}"
        display = clean_name(name, fallback=rid)
        now = _now()
        with self.lock:
            exists = self.db.execute("SELECT 1 FROM readers WHERE reader_id = ?", (rid,)).fetchone()
            if exists is not None:
                raise ValueError(f"Reader ID '{rid}' already exists.")
            self.db.execute(
                "INSERT INTO readers "
                "(reader_id, name, status, pairing_code, claim_secret_hash, token_hash, token_claimed, "
                " app_version, created_at, approved_at, last_ip) "
                "VALUES (?, ?, 'approved', NULL, '', ?, 1, 'manual', ?, ?, '')",
                (rid, display, digest, now, now),
            )
            row = self.db.execute("SELECT * FROM readers WHERE reader_id = ?", (rid,)).fetchone()
            return self._public_row(row)

    def list_readers(self):
        with self.lock:
            rows = self.db.execute("SELECT * FROM readers ORDER BY created_at DESC, reader_id ASC").fetchall()
            return [self._public_row(row) for row in rows]

    def close(self):
        with self.lock:
            self.db.close()
