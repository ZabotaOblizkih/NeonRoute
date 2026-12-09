import lancedb
from services.memory_db import _open_or_recover_lance_table


def test_open_or_recover_lance_table_recovers_broken_table_without_manifest(tmp_path):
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
