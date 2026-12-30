"""SQLite storage for settings and non-discreet download history (schema v2)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .config import DB_PATH, DEFAULT_SETTINGS
from .ephemeral import EphemeralMemoryStore

SCHEMA_VERSION = 2

_ALLOWED_DOWNLOAD_UPDATE_COLS = frozenset(
    {
        "title",
        "status",
        "progress",
        "speed_bps",
        "eta_seconds",
        "downloaded_bytes",
        "total_bytes",
        "file_path",
        "error",
        "thumbnail",
        "completed_at",
        "embed_metadata",
        "clip_start",
        "clip_end",
        "updated_at",
    }
)


class Storage:
    def __init__(
        self,
        db_path: Path | str = DB_PATH,
        ephemeral: EphemeralMemoryStore | None = None,
    ) -> None:
        self.db_path = str(db_path)
        self.ephemeral = ephemeral or EphemeralMemoryStore()
        self._lock = threading.RLock()
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA secure_delete = ON")
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            ver = conn.execute("PRAGMA user_version").fetchone()[0]
            if ver < SCHEMA_VERSION:
                conn.executescript(
                    """
                    DROP TABLE IF EXISTS downloads;
                    DROP TABLE IF EXISTS inbox;
                    """
                )
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS downloads (
                    id TEXT PRIMARY KEY,
                    url TEXT NOT NULL,
                    page_url TEXT,
                    site_name TEXT,
                    title TEXT NOT NULL,
                    format TEXT NOT NULL,
                    quality TEXT NOT NULL,
                    format_spec TEXT,
                    playlist_item INTEGER,
                    subtitle_mode TEXT DEFAULT 'none',
                    subtitle_lang TEXT,
                    embed_metadata INTEGER DEFAULT 0,
                    clip_start TEXT,
                    clip_end TEXT,
                    status TEXT NOT NULL,
                    progress REAL NOT NULL DEFAULT 0,
                    speed_bps REAL,
                    eta_seconds REAL,
                    downloaded_bytes INTEGER DEFAULT 0,
                    total_bytes INTEGER,
                    file_path TEXT,
                    output_dir TEXT NOT NULL,
                    error TEXT,
                    thumbnail TEXT,
                    source TEXT DEFAULT 'picker',
                    headers_json TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    completed_at REAL
                );
                """
            )
            # Non-destructive migration for existing v2 databases
            cols = {r[1] for r in conn.execute("PRAGMA table_info(downloads)").fetchall()}
            if "playlist_item" not in cols:
                conn.execute("ALTER TABLE downloads ADD COLUMN playlist_item INTEGER")
            if "embed_metadata" not in cols:
                conn.execute("ALTER TABLE downloads ADD COLUMN embed_metadata INTEGER DEFAULT 0")
            if "clip_start" not in cols:
                conn.execute("ALTER TABLE downloads ADD COLUMN clip_start TEXT")
            if "clip_end" not in cols:
                conn.execute("ALTER TABLE downloads ADD COLUMN clip_end TEXT")
            for k, v in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (k, json.dumps(v)),
                )
            # Mark any interrupted tasks from previous session
            conn.execute(
                """
                UPDATE downloads
                SET status = 'error',
                    error = 'Téléchargement interrompu (fermeture de l''application).',
                    updated_at = ?
                WHERE status IN ('downloading', 'processing', 'queued')
                """,
                (time.time(),),
            )
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.commit()

    def get_settings(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        data = dict(DEFAULT_SETTINGS)
        for row in rows:
            try:
                data[row["key"]] = json.loads(row["value"])
            except json.JSONDecodeError:
                data[row["key"]] = row["value"]
        return data

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        allowed = set(DEFAULT_SETTINGS.keys())
        with self._lock, self._connect() as conn:
            for k, v in updates.items():
                if k in allowed:
                    conn.execute(
                        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                        (k, json.dumps(v)),
                    )
            conn.commit()
        return self.get_settings()

    def is_discreet(self) -> bool:
        return bool(self.get_settings().get("discreet_mode", False))

    def create_download(self, item: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        dl_id = item.get("id") or str(uuid.uuid4())
        headers = item.get("headers") or {}
        discreet = bool(item.get("discreet", self.is_discreet()))

        record: dict[str, Any] = {
            "id": dl_id,
            "url": item["url"],
            "page_url": item.get("page_url") or item["url"],
            "site_name": item.get("site_name") or "",
            "title": (item.get("title") or "Vidéo").strip()[:200],
            "format": item.get("format") or "mp4",
            "quality": item.get("quality") or "best",
            "format_spec": item.get("format_spec"),
            "playlist_item": item.get("playlist_item"),
            "subtitle_mode": item.get("subtitle_mode") or "none",
            "subtitle_lang": item.get("subtitle_lang"),
            "embed_metadata": bool(item.get("embed_metadata", False)),
            "clip_start": item.get("clip_start"),
            "clip_end": item.get("clip_end"),
            "status": "queued",
            "progress": 0.0,
            "speed_bps": None,
            "eta_seconds": None,
            "downloaded_bytes": 0,
            "total_bytes": None,
            "file_path": None,
            "output_dir": item["output_dir"],
            "error": None,
            "thumbnail": None if discreet else item.get("thumbnail"),
            "source": item.get("source") or "picker",
            "headers": dict(headers),
            "created_at": now,
            "updated_at": now,
            "completed_at": None,
            "discreet": discreet,
        }

        if discreet:
            return self.ephemeral.create_discreet_download(record)

        db_row = {k: v for k, v in record.items() if k not in ("headers", "discreet")}
        db_row["embed_metadata"] = 1 if record.get("embed_metadata") else 0
        db_row["headers_json"] = json.dumps(headers)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO downloads (
                    id, url, page_url, site_name, title, format, quality, format_spec,
                    playlist_item, subtitle_mode, subtitle_lang, embed_metadata, clip_start, clip_end,
                    status, progress, speed_bps, eta_seconds,
                    downloaded_bytes, total_bytes, file_path, output_dir, error, thumbnail,
                    source, headers_json, created_at, updated_at, completed_at
                ) VALUES (
                    :id, :url, :page_url, :site_name, :title, :format, :quality, :format_spec,
                    :playlist_item, :subtitle_mode, :subtitle_lang, :embed_metadata, :clip_start, :clip_end,
                    :status, :progress, :speed_bps, :eta_seconds,
                    :downloaded_bytes, :total_bytes, :file_path, :output_dir, :error, :thumbnail,
                    :source, :headers_json, :created_at, :updated_at, :completed_at
                )
                """,
                db_row,
            )
            conn.commit()
        return record

    def update_download(self, dl_id: str, **fields: Any) -> dict[str, Any] | None:
        if not fields:
            return self.get_download(dl_id)

        # If stored in RAM discreet store, update strictly there
        if self.ephemeral.get_discreet_download(dl_id) is not None:
            return self.ephemeral.update_discreet_download(dl_id, **fields)

        if "embed_metadata" in fields:
            fields["embed_metadata"] = 1 if fields["embed_metadata"] else 0
        fields = {k: v for k, v in fields.items() if k in _ALLOWED_DOWNLOAD_UPDATE_COLS}
        if not fields:
            return self.get_download(dl_id)
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [dl_id]
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE downloads SET {cols} WHERE id = ?", vals)  # nosec B608 - cols filtered by _ALLOWED_DOWNLOAD_UPDATE_COLS
            conn.commit()
        return self.get_download(dl_id)

    def get_download(self, dl_id: str) -> dict[str, Any] | None:
        ram = self.ephemeral.get_discreet_download(dl_id)
        if ram is not None:
            return ram
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM downloads WHERE id = ?", (dl_id,)).fetchone()
        return self._row_to_dict(dict(row)) if row else None

    def list_downloads(self, limit: int = 200) -> list[dict[str, Any]]:
        ram_items = self.ephemeral.list_discreet_downloads()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM downloads ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        db_items = [self._row_to_dict(dict(r)) for r in rows]
        merged = ram_items + db_items
        merged.sort(key=lambda x: x.get("created_at", 0), reverse=True)
        return merged[:limit]

    def delete_download(self, dl_id: str) -> bool:
        if self.ephemeral.delete_discreet_download(dl_id):
            return True
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM downloads WHERE id = ?", (dl_id,))
            conn.commit()
            return cur.rowcount > 0

    def clear_finished_history(self) -> int:
        removed = 0
        for item in self.ephemeral.list_discreet_downloads():
            if item.get("status") in ("completed", "error", "cancelled"):
                if self.ephemeral.delete_discreet_download(item["id"]):
                    removed += 1
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM downloads WHERE status IN ('completed', 'error', 'cancelled')"
            )
            conn.commit()
            removed += cur.rowcount
        return removed

    def purge_history(self) -> int:
        """Delete ALL download records from SQLite, run VACUUM, and wipe RAM store."""
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute("DELETE FROM downloads")
                removed = cur.rowcount
                conn.commit()
            # VACUUM must run outside an active transaction
            vac_conn = sqlite3.connect(self.db_path, isolation_level=None)
            try:
                vac_conn.execute("PRAGMA secure_delete = ON")
                vac_conn.execute("VACUUM")
            finally:
                vac_conn.close()
        self.ephemeral.purge_all()
        return removed

    @staticmethod
    def _row_to_dict(row: dict[str, Any]) -> dict[str, Any]:
        headers_raw = row.pop("headers_json", "{}") or "{}"
        try:
            row["headers"] = json.loads(headers_raw)
        except json.JSONDecodeError:
            row["headers"] = {}
        row["embed_metadata"] = bool(row.get("embed_metadata", 0))
        row["discreet"] = False
        return row
