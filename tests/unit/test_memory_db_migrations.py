"""
Unit tests for MemoryDB SQLite schema initialization and migration behavior.
Strictly isolated in tmp_path.
"""

import sqlite3
import pytest

from services.memory_db import MemoryDB


def test_memory_db_preserves_existing_rows_and_creates_missing_tables_on_legacy_db(tmp_path):
    """
    Если в старой БД существовала только таблица user_memory с записями,
    инициализация MemoryDB поверх этого файла сохраняет старые записи
    и создаёт недостающие таблицы (reminders, rp_memory) и представление (memories).
    """
    db_file = tmp_path / "legacy_memory.db"
    conn = sqlite3.connect(str(db_file))
    try:
        conn.execute(
            """
            CREATE TABLE user_memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fact TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            "INSERT INTO user_memory (fact, created_at) VALUES (?, ?)",
            ("Пользователь предпочитает тёмную тему", "2026-01-01T10:00:00"),
        )
        conn.commit()
    finally:
        conn.close()

    mdb = MemoryDB(db_path=db_file)
    try:
        facts = mdb.get_all_facts()
        assert len(facts) == 1
        assert facts[0]["fact"] == "Пользователь предпочитает тёмную тему"

        # Новые таблицы созданы и работают
        rid = mdb.add_reminder("Проверить бэкап", "2020-01-01T00:00:00")
        assert rid > 0
        due = mdb.get_due_reminders()
        assert len(due) == 1
        assert due[0]["text"] == "Проверить бэкап"
    finally:
        mdb.close()


def test_memory_db_migrates_missing_columns_in_legacy_reminders_table(tmp_path):
    """
    Проверяет сценарий обновления схемы существующей таблицы reminders:
    если старая таблица reminders создана без колонки status, MemoryDB должен
    добавить колонку через ALTER TABLE, сохранить старые строки и работать с get_due_reminders().
    """
    db_file = tmp_path / "old_reminders_schema.db"
    conn = sqlite3.connect(str(db_file))
    try:
        conn.execute(
            """
            CREATE TABLE reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT NOT NULL,
                remind_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            "INSERT INTO reminders (text, remind_at, created_at) VALUES (?, ?, ?)",
            ("Старое напоминание", "2020-01-01T00:00:00", "2020-01-01T00:00:00"),
        )
        conn.commit()
    finally:
        conn.close()

    mdb = MemoryDB(db_path=db_file)
    try:
        with mdb._get_connection() as check_conn:
            cols = [r["name"] for r in check_conn.execute("PRAGMA table_info(reminders);").fetchall()]
        assert "status" in cols

        due = mdb.get_due_reminders()
        assert any(r["text"] == "Старое напоминание" for r in due)
    finally:
        mdb.close()
