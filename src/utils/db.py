import logging
import os
import sqlite3


class LeadDB:
    """SQLite persistence for lead IDs that have already been processed."""

    _CREATE_TABLE_SQL = """
        CREATE TABLE IF NOT EXISTS seen_leads(
            lead_id TEXT PRIMARY KEY
        )
    """

    def __init__(self, db_path):
        self.db_path = db_path
        if db_path != ":memory:":
            parent_dir = os.path.dirname(os.path.abspath(db_path))
            if parent_dir:
                os.makedirs(parent_dir, exist_ok=True)
        self.conn = self._connect()

    def _connect(self):
        conn = sqlite3.connect(self.db_path)
        try:
            self._create_schema(conn)
        except sqlite3.DatabaseError:
            # Recover from a placeholder or corrupted file that is not a valid DB.
            conn.close()
            if self.db_path == ":memory:":
                raise
            logging.warning(
                "Existing file at %s is not a valid SQLite database; recreating it",
                self.db_path,
            )
            try:
                os.remove(self.db_path)
            except FileNotFoundError:
                pass
            conn = sqlite3.connect(self.db_path)
            self._create_schema(conn)
        return conn

    def _create_schema(self, conn):
        conn.execute(self._CREATE_TABLE_SQL)
        conn.commit()

    def is_seen(self, lead_id):
        cur = self.conn.execute(
            "SELECT 1 FROM seen_leads WHERE lead_id=?", (str(lead_id),)
        )
        return cur.fetchone() is not None

    def mark_seen(self, lead_id):
        self.conn.execute(
            "INSERT OR IGNORE INTO seen_leads(lead_id) VALUES(?)", (str(lead_id),)
        )
        self.conn.commit()

    def mark_seen_many(self, lead_ids):
        rows = [(str(lead_id),) for lead_id in lead_ids if lead_id is not None]
        if not rows:
            return
        with self.conn:
            self.conn.executemany(
                "INSERT OR IGNORE INTO seen_leads(lead_id) VALUES(?)", rows
            )

    def close(self):
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
