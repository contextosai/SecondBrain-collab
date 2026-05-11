import sqlite3
from pathlib import Path
from typing import Any, Dict, List

from brain.models.capture import AudioSegment, ScreenEvent


class ContextDB:
    def __init__(self, db_path: str = "~/.config/secondbrain/context.db"):
        self.db_path = Path(db_path).expanduser()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self._init_db()

    def _init_db(self):
        cursor = self.conn.cursor()

        # Screen Events Table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS screen_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT,
                window_title TEXT,
                app_name TEXT,
                extracted_text TEXT,
                image_path TEXT,
                is_ocr_fallback BOOLEAN
            )
        """)

        # FTS5 Screen Events
        cursor.execute("""
            CREATE VIRTUAL TABLE IF NOT EXISTS screen_fts
            USING fts5(extracted_text, window_title, app_name, content='screen_events', content_rowid='id')
        """)  # noqa: E501

        # Audio Segments Table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS audio_segments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT,
                speaker TEXT,
                transcript TEXT
            )
        """)

        # FTS5 Audio Segments
        cursor.execute("""
            CREATE VIRTUAL TABLE IF NOT EXISTS audio_fts
            USING fts5(transcript, speaker, content='audio_segments', content_rowid='id')
        """)

        self.conn.commit()

    def insert_screen_event(self, event: ScreenEvent):
        cursor = self.conn.cursor()
        cursor.execute(
            """
            INSERT INTO screen_events (timestamp, window_title, app_name, extracted_text, image_path, is_ocr_fallback)
            VALUES (?, ?, ?, ?, ?, ?)
        """,  # noqa: E501
            (
                event.timestamp.isoformat(),
                event.window_title,
                event.app_name,
                event.extracted_text,
                event.image_path,
                event.is_ocr_fallback,
            ),
        )

        # Insert into FTS
        row_id = cursor.lastrowid
        cursor.execute(
            """
            INSERT INTO screen_fts (rowid, extracted_text, window_title, app_name)
            VALUES (?, ?, ?, ?)
        """,
            (row_id, event.extracted_text, event.window_title, event.app_name),
        )

        self.conn.commit()

    def insert_audio_segment(self, segment: AudioSegment):
        cursor = self.conn.cursor()
        cursor.execute(
            """
            INSERT INTO audio_segments (timestamp, speaker, transcript)
            VALUES (?, ?, ?)
        """,
            (segment.timestamp.isoformat(), segment.speaker, segment.transcript),
        )

        # Insert into FTS
        row_id = cursor.lastrowid
        cursor.execute(
            """
            INSERT INTO audio_fts (rowid, transcript, speaker)
            VALUES (?, ?, ?)
        """,
            (row_id, segment.transcript, segment.speaker),
        )

        self.conn.commit()

    def search_context(self, query: str, limit: int = 10) -> List[Dict[str, Any]]:
        cursor = self.conn.cursor()

        # Quick sample search hitting FTS for both tables
        cursor.execute(
            """
            SELECT 'screen' as source, timestamp, window_title, app_name, extracted_text
            FROM screen_events
            WHERE id IN (SELECT rowid FROM screen_fts WHERE screen_fts MATCH ?)
            ORDER BY timestamp DESC LIMIT ?
        """,
            (query, limit),
        )
        results = [
            {
                "source": row[0],
                "timestamp": row[1],
                "window_title": row[2],
                "app_name": row[3],
                "text": row[4],
            }
            for row in cursor.fetchall()
        ]

        cursor.execute(
            """
            SELECT 'audio' as source, timestamp, speaker, '', transcript
            FROM audio_segments
            WHERE id IN (SELECT rowid FROM audio_fts WHERE audio_fts MATCH ?)
            ORDER BY timestamp DESC LIMIT ?
        """,
            (query, limit),
        )
        results.extend(
            [
                {"source": row[0], "timestamp": row[1], "speaker": row[2], "text": row[4]}
                for row in cursor.fetchall()
            ]
        )

        return sorted(results, key=lambda x: x["timestamp"], reverse=True)

    def close(self):
        self.conn.close()
