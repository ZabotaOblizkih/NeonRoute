import lancedb
from services.memory_db import _open_or_recover_lance_table


def test_open_or_recover_lance_table_recovers_broken_table_without_manifest(tmp_path, caplog):
    import logging
    caplog.set_level(logging.INFO, logger="NeonRoute.MemoryDB")
    lance_dir = tmp_path / "vector_memory"
    broken_tbl_dir = lance_dir / "rp_memories.lance"
    (broken_tbl_dir / "data").mkdir(parents=True)
    (broken_tbl_dir / "_transactions").mkdir(parents=True)
    versions_dir = broken_tbl_dir / "_versions"
    versions_dir.mkdir(parents=True)
    (versions_dir / "latest_version_hint.json").write_text('{"version":1}', encoding="utf-8")

    db = lancedb.connect(str(lance_dir))
    raw_tables = db.list_tables() if hasattr(db, "list_tables") else db.table_names()
    tables_iter = getattr(raw_tables, "tables", raw_tables)
    table_names = set(tables_iter)
    assert "rp_memories" in table_names

    tbl = _open_or_recover_lance_table(
        db=db,
        lance_path=lance_dir,
        table_name="rp_memories",
        table_names=table_names,
        sample_row_factory=lambda vec: {
            "id": "init_id",
            "session_id": "init_sess",
            "text": "init",
            "vector": vec,
            "timestamp": "0",
        },
    )
    assert tbl is not False
    assert tbl.count_rows() == 1
    reopened = db.open_table("rp_memories")
    assert reopened.count_rows() == 1
    assert "Обнаружена битая таблица LanceDB 'rp_memories' (этап: open_table)" in caplog.text
    assert "успешно восстановлена" in caplog.text


def test_reconcile_lancedb_from_sqlite_restores_facts_and_rp_memories_idempotently(tmp_path):
    import numpy as np
    from services.memory_db import MemoryDB, reconcile_lancedb_from_sqlite

    sqlite_path = tmp_path / "memory.db"
    mdb = MemoryDB(db_path=sqlite_path)
    with mdb._get_connection() as conn:
        conn.execute("INSERT INTO user_memory (fact, created_at, status) VALUES (?, ?, ?)", ("User likes cyberpunk", "2026-12-09", "active"))
        conn.execute("INSERT INTO user_memory (fact, created_at, status) VALUES (?, ?, ?)", ("Old fact", "2026-12-09", "superseded"))
        conn.execute("INSERT INTO rp_memory (session_id, fact, created_at) VALUES (?, ?, ?)", ("rp_long", "Found ancient key in dungeon", "2026-12-09"))
        conn.execute("INSERT INTO rp_memory (session_id, fact, created_at) VALUES (?, ?, ?)", ("rp_long", "   ", "2026-12-09"))

    lance_dir = tmp_path / "vector_memory"
    db = lancedb.connect(str(lance_dir))
    zero_vec = [0.0] * 4
    facts_tbl = db.create_table("facts", data=[{"id": "init_id", "text": "init", "vector": zero_vec}])
    rp_tbl = db.create_table(
        "rp_memories",
        data=[{"id": "init_id", "session_id": "init_sess", "text": "init", "vector": zero_vec, "timestamp": "0"}],
    )

    class _FakeEmbed:
        def embed(self, texts):
            return [np.array([1.0, 0.0, 0.0, 0.0], dtype=float) for _ in texts]

    res1 = reconcile_lancedb_from_sqlite(
        recover_facts=True,
        recover_rp=True,
        batch_size=1,
        db_instance=mdb,
        embed_model=_FakeEmbed(),
        facts_table=facts_tbl,
        rp_table=rp_tbl,
    )
    assert res1 == {"facts": 1, "rp_memories": 1}
    assert facts_tbl.count_rows() == 2
    assert rp_tbl.count_rows() == 2

    # Idempotency: second run must not duplicate already indexed rows
    res2 = reconcile_lancedb_from_sqlite(
        recover_facts=True,
        recover_rp=True,
        db_instance=mdb,
        embed_model=_FakeEmbed(),
        facts_table=facts_tbl,
        rp_table=rp_tbl,
    )
    assert res2 == {"facts": 0, "rp_memories": 0}
    assert facts_tbl.count_rows() == 2
    assert rp_tbl.count_rows() == 2
    mdb.close()
