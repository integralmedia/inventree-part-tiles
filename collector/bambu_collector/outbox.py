"""Durable outbox: the latest unsent snapshot per printer survives restarts and InvenTree outages."""

import json
import sqlite3
import threading


class Outbox:
    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS snapshots ("
            " printer TEXT PRIMARY KEY, observed_at TEXT NOT NULL, payload TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0)"
        )

    def put(self, snapshot):
        """Queue a snapshot, replacing an older unsent one for the same printer."""
        with self.lock:
            self.db.execute(
                "INSERT INTO snapshots (printer, observed_at, payload, attempts) VALUES (?, ?, ?, 0) "
                "ON CONFLICT(printer) DO UPDATE SET observed_at = excluded.observed_at, payload = excluded.payload, attempts = 0 "
                "WHERE excluded.observed_at > snapshots.observed_at",
                (snapshot["printer"], snapshot["observed_at"], json.dumps(snapshot)),
            )

    def peek(self):
        with self.lock:
            row = self.db.execute(
                "SELECT printer, observed_at, payload, attempts FROM snapshots ORDER BY observed_at LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        return {"printer": row[0], "observed_at": row[1], "payload": json.loads(row[2]), "attempts": row[3]}

    def done(self, printer, observed_at):
        """Remove a delivered snapshot unless a newer one replaced it meanwhile."""
        with self.lock:
            self.db.execute("DELETE FROM snapshots WHERE printer = ? AND observed_at = ?", (printer, observed_at))

    def failed(self, printer, observed_at):
        with self.lock:
            self.db.execute(
                "UPDATE snapshots SET attempts = attempts + 1 WHERE printer = ? AND observed_at = ?", (printer, observed_at),
            )

    def depth(self):
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]

    def close(self):
        with self.lock:
            self.db.close()
