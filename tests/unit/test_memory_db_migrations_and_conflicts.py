import sqlite3
from unittest.mock import patch
import pytest

from services.memory_db import MemoryDB, ALLOWED_MEMORY_SLOTS


def test_legacy_db_migration_adds_columns_and_dossier_table(tmp_path):
    db_path = tmp_path / "legacy_memory.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE user_memory (id INTEGER PRIMARY KEY AUTOINCREMENT, fact TEXT NOT NULL, created_at TEXT NOT NULL);"
    )
    conn.execute(
        "INSERT INTO user_memory (fact, created_at) VALUES ('Пользователь пишет на Python', '01.01.2026');"
    )
    conn.commit()
    conn.close()

    mdb = MemoryDB(db_path=db_path)
    with mdb._get_connection() as c:
        cols = {r["name"] for r in c.execute("PRAGMA table_info(user_memory);").fetchall()}
        tables = {
            r["name"]
            for r in c.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
        }

    for expected_col in ("category", "slot_key", "status", "superseded_by", "updated_at", "confidence"):
        assert expected_col in cols
    assert "user_dossier" in tables

    facts = mdb.get_all_facts()
    assert len(facts) == 1
    assert facts[0]["fact"] == "Пользователь пишет на Python"


def test_unknown_slot_key_normalized_to_none(tmp_path):
    mdb = MemoryDB(db_path=tmp_path / "slot_norm.db")
    with patch("services.memory_db._get_embedding_engine", return_value=(None, None, None)):
        fid = mdb.add_fact("Пользователь любит зелёный чай", category="preference", slot_key="invented_llm_slot")

    assert fid is not None and fid > 0
    assert "invented_llm_slot" not in ALLOWED_MEMORY_SLOTS
    facts = mdb.get_all_facts()
    assert len(facts) == 1
    assert facts[0]["slot_key"] is None


def test_slot_conflict_supersedes_old_fact_and_filters_search(tmp_path):
    mdb = MemoryDB(db_path=tmp_path / "slot_conflict.db")

    with patch("services.memory_db._get_embedding_engine", return_value=(None, None, None)):
        id_pyqt5 = mdb.add_fact("Пользователь использует PyQt5", category="stack", slot_key="gui_framework")
        id_pyqt6 = mdb.add_fact("Пользователь перешел на PyQt6", category="stack", slot_key="gui_framework")

    assert id_pyqt5 > 0 and id_pyqt6 > id_pyqt5
    assert mdb.is_dossier_dirty() is True

    active_facts = mdb.get_all_facts()
    assert len(active_facts) == 1
    assert active_facts[0]["id"] == id_pyqt6
    assert "PyQt6" in active_facts[0]["fact"]

    with mdb._get_connection() as c:
        old_row = c.execute("SELECT status, superseded_by FROM user_memory WHERE id = ?;", (id_pyqt5,)).fetchone()
    assert old_row["status"] == "superseded"
    assert old_row["superseded_by"] == id_pyqt6

    # Даже если LanceDB по какой-то причине вернет старый id_pyqt5, пост-фильтр SQLite отсечет его
    class _FakeSearch:
        def metric(self, m):
            return self

        def limit(self, n):
            return self

        def to_list(self):
            return [
                {"id": str(id_pyqt5), "text": "Пользователь использует PyQt5", "_distance": 0.12},
                {"id": str(id_pyqt6), "text": "Пользователь перешел на PyQt6", "_distance": 0.18},
            ]

    class _FakeTable:
        def search(self, vec):
            return _FakeSearch()

    class _FakeEmbed:
        def embed(self, texts):
            return [[0.1] * 384]

    with patch("services.memory_db._get_embedding_engine", return_value=(_FakeEmbed(), _FakeTable(), None)):
        results = mdb.search_relevant_facts("какой GUI фреймворк?", top_k=5)

    assert results == ["Пользователь перешел на PyQt6"]


def test_lancedb_delete_uses_quoted_string_id_literal(tmp_path):
    mdb = MemoryDB(db_path=tmp_path / "lance_str_id.db")
    delete_calls = []

    class _FakeTable:
        def search(self, vec):
            class _S:
                def metric(self, m): return self
                def limit(self, n): return self
                def to_list(self): return []
            return _S()

        def add(self, items):
            pass

        def delete(self, expr):
            delete_calls.append(expr)

    class _FakeEmbed:
        def embed(self, texts):
            return [[0.1] * 384]

    with patch("services.memory_db._get_embedding_engine", return_value=(_FakeEmbed(), _FakeTable(), None)):
        id1 = mdb.add_fact("Пользователь использует PyQt5", category="stack", slot_key="gui_framework")
        mdb.add_fact("Пользователь перешел на PyQt6", category="stack", slot_key="gui_framework")

    assert f"id = '{id1}'" in delete_calls


def test_dossier_dirty_and_reset_on_clear_all(tmp_path):
    mdb = MemoryDB(db_path=tmp_path / "dossier_ops.db")
    mdb.upsert_dossier_entry("stack", {"primary": "Python"})
    entries = mdb.get_dossier_entries()
    assert entries["stack"]["value"] == {"primary": "Python"}

    with patch("services.memory_db._get_embedding_engine", return_value=(None, None, None)):
        mdb.add_fact("Пользователь работает в VS Code", category="stack", slot_key="ide_editor")
        assert mdb.is_dossier_dirty() is True
        mdb.clear_dossier_dirty()
        assert mdb.is_dossier_dirty() is False
        mdb.clear_all()

    assert mdb.get_all_facts() == []
    assert mdb.get_dossier_entries() == {}
