r"""
Local Long-Term User Memory Service for NeonRoute.
Backed by SQLite (C:\\NeonRoute\data\memory.db) and LanceDB vector store.
Runs strictly on CPU via FastEmbed ONNX to preserve 8GB VRAM for LLM & Forge.
Features semantic and exact deduplication and pronoun normalization.
"""

import os
import re
import json
import sqlite3
import logging
import time
import threading
from datetime import datetime, timedelta
import atexit
import contextlib
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple
import numpy as np

from config import MEMORY_DB_PATH, DATA_DIR

logger = logging.getLogger("NeonRoute.MemoryDB")

_EMBED_INIT_LOCK = threading.Lock()
_LANCE_LOCK = threading.RLock()
_EMBED_MODEL = None
_LANCE_TABLE = None
_RP_LANCE_TABLE = None

ALLOWED_MEMORY_SLOTS = frozenset({
    "user_name",
    "os",
    "cpu",
    "gpu",
    "vram_ram",
    "primary_language",
    "gui_framework",
    "ide_editor",
    "current_project",
    "communication_style",
})

DOSSIER_SECTION_LABELS: Tuple[Tuple[str, str], ...] = (
    ("profile_context", "Профиль и среда"),
    ("goals_plans", "Дела и планы"),
    ("interests_preferences", "Интересы и предпочтения"),
    ("manual_summary", "Дополнительно"),
)

LEGACY_DOSSIER_KEY_MAP: Dict[str, str] = {
    "stack_hardware": "profile_context",
    "projects_goals": "goals_plans",
    "preferences_taboos": "interests_preferences",
}


def _extract_dossier_text(raw_val: Any) -> str:
    if isinstance(raw_val, dict):
        return str(raw_val.get("text") or "").strip()
    if isinstance(raw_val, str):
        return raw_val.strip()
    return ""


def extract_canonical_dossier_sections(entries: Dict[str, Any]) -> Dict[str, str]:
    """Извлекает значения 4 канонических секций досье с прозрачным маппингом legacy-ключей."""
    result: Dict[str, str] = {}
    for canonical_key, _ in DOSSIER_SECTION_LABELS:
        text_val = _extract_dossier_text((entries.get(canonical_key) or {}).get("value"))
        if not text_val:
            for legacy_key, mapped_key in LEGACY_DOSSIER_KEY_MAP.items():
                if mapped_key == canonical_key:
                    text_val = _extract_dossier_text((entries.get(legacy_key) or {}).get("value"))
                    if text_val:
                        break
        if text_val:
            result[canonical_key] = text_val
    return result


def normalize_memory_slot(slot_key: Optional[str]) -> Optional[str]:
    """Нормализует slot_key: 'none', пустые и неизвестные значения приводятся к None."""
    if slot_key is None:
        return None
    norm = str(slot_key).strip().lower()
    if not norm or norm in ("none", "null", "n/a"):
        return None
    return norm if norm in ALLOWED_MEMORY_SLOTS else None

def _normalize_l2(vector: List[float]) -> List[float]:
    """Выполняет L2-нормализацию вектора (приведение к единичной евклидовой норме)."""
    try:
        arr = np.array(vector, dtype=np.float32)
        norm = np.linalg.norm(arr)
        if norm > 0:
            arr = arr / norm
        return arr.tolist()
    except Exception:
        return vector

def _get_embedding_engine():
    global _EMBED_MODEL, _LANCE_TABLE, _RP_LANCE_TABLE
    with _EMBED_INIT_LOCK:
        # 1. Инициализация FastEmbed (если еще не создана и не отключена)
        if _EMBED_MODEL is None:
            try:
                from fastembed import TextEmbedding
                import inspect
                from utils.concurrency import get_embed_threads

                embed_threads = get_embed_threads()
                model_name = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
                try:
                    sig = inspect.signature(TextEmbedding.__init__)
                    if "threads" in sig.parameters:
                        _EMBED_MODEL = TextEmbedding(model_name=model_name, threads=embed_threads)
                    else:
                        _EMBED_MODEL = TextEmbedding(model_name=model_name)
                except TypeError:
                    _EMBED_MODEL = TextEmbedding(model_name=model_name)
            except Exception as e:
                logger.warning(f"FastEmbed initialization error: {e}")
                _EMBED_MODEL = False

        # 2. Инициализация LanceDB таблиц (независимо от того, откуда пришел _EMBED_MODEL)
        if (_LANCE_TABLE is None or _RP_LANCE_TABLE is None) and _LANCE_TABLE is not False and _RP_LANCE_TABLE is not False:
            try:
                import lancedb
                lance_path = DATA_DIR / "vector_memory"
                lance_path.mkdir(parents=True, exist_ok=True)
                db = lancedb.connect(str(lance_path))
                
                with _LANCE_LOCK:
                    raw_tables = db.list_tables() if hasattr(db, "list_tables") else db.table_names()
                    tables_iter = getattr(raw_tables, "tables", raw_tables)
                    table_names = set(tables_iter) if isinstance(tables_iter, (list, tuple, set)) else set()

                    facts_recovered = False
                    rp_recovered = False

                    # 1. Глобальная память ассистента
                    if _LANCE_TABLE is None:
                        _LANCE_TABLE, facts_recovered = _open_or_recover_lance_table(
                            db=db,
                            lance_path=lance_path,
                            table_name="facts",
                            table_names=table_names,
                            sample_row_factory=lambda vec: {"id": "init_id", "text": "init", "vector": vec},
                            return_status=True,
                        )

                    # 2. Изолированная сессионная память для ролевых чатов
                    if _RP_LANCE_TABLE is None:
                        _RP_LANCE_TABLE, rp_recovered = _open_or_recover_lance_table(
                            db=db,
                            lance_path=lance_path,
                            table_name="rp_memories",
                            table_names=table_names,
                            sample_row_factory=lambda vec: {
                                "id": "init_id",
                                "session_id": "init_sess",
                                "text": "init",
                                "vector": vec,
                                "timestamp": "0",
                            },
                            return_status=True,
                        )

                if (facts_recovered or rp_recovered) and not os.environ.get("PYTEST_CURRENT_TEST"):
                    threading.Thread(
                        target=reconcile_lancedb_from_sqlite,
                        kwargs={"recover_facts": facts_recovered, "recover_rp": rp_recovered},
                        daemon=True,
                        name="LanceReconcileWorker",
                    ).start()

                logger.info("FastEmbed CPU ONNX and LanceDB (facts + rp_memories) ready.")
            except Exception as e:
                logger.warning(f"LanceDB initialization fallback: {e}")
                _LANCE_TABLE = False
                _RP_LANCE_TABLE = False
    return _EMBED_MODEL, _LANCE_TABLE, _RP_LANCE_TABLE


def _open_or_recover_lance_table(
    db: Any,
    lance_path: Path,
    table_name: str,
    table_names: set,
    sample_row_factory: Any,
    return_status: bool = False,
) -> Any:
    """
    Открывает таблицу LanceDB или автоматически восстанавливает её при повреждении
    (например, при отсутствии .manifest после некорректного сохранения или очистки кэша).
    """
    def _ret(tbl: Any, recovered: bool) -> Any:
        return (tbl, recovered) if return_status else tbl

    def _dummy_vec() -> List[float]:
        if _EMBED_MODEL and hasattr(_EMBED_MODEL, "embed"):
            try:
                return _normalize_l2(list(_EMBED_MODEL.embed(["init"]))[0].tolist())
            except Exception:
                pass
        return [0.0] * 384

    if table_name in table_names:
        try:
            return _ret(db.open_table(table_name), False)
        except Exception as e_open:
            logger.warning(
                f"[MemoryDB] Обнаружена битая таблица LanceDB '{table_name}' (этап: open_table): {e_open}. Запускаю автовосстановление..."
            )
            try:
                db.drop_table(table_name)
            except Exception as e_drop:
                logger.debug(f"[MemoryDB] Этап drop_table для '{table_name}' пропущен: {e_drop}")
            broken_dir = lance_path / f"{table_name}.lance"
            if broken_dir.exists():
                import shutil
                shutil.rmtree(broken_dir, ignore_errors=True)
                if broken_dir.exists():
                    logger.warning(
                        f"[MemoryDB] Этап rmtree: каталог '{broken_dir}' не удалён полностью (возможна блокировка файлов), пробую overwrite..."
                    )
            try:
                recovered_tbl = db.create_table(table_name, data=[sample_row_factory(_dummy_vec())], mode="overwrite")
                logger.info(f"[MemoryDB] Таблица LanceDB '{table_name}' успешно восстановлена (пересоздана на диске).")
                return _ret(recovered_tbl, True)
            except Exception as e_rec:
                logger.error(
                    f"[MemoryDB] Не удалось восстановить таблицу LanceDB '{table_name}' (этап: create_table_overwrite): {e_rec}",
                    exc_info=True,
                )
                return _ret(False, False)

    try:
        return _ret(db.create_table(table_name, data=[sample_row_factory(_dummy_vec())]), True)
    except Exception as e_create:
        logger.warning(f"[MemoryDB] Создание таблицы '{table_name}' не удалось (этап: create_table): {e_create}, пробую overwrite...")
        try:
            recovered_tbl = db.create_table(table_name, data=[sample_row_factory(_dummy_vec())], mode="overwrite")
            logger.info(f"[MemoryDB] Таблица '{table_name}' создана через overwrite.")
            return _ret(recovered_tbl, True)
        except Exception as e_ow:
            logger.warning(f"[MemoryDB] Overwrite таблицы '{table_name}' не удался (этап: create_table_overwrite): {e_ow}, пробую open_table...")
            try:
                return _ret(db.open_table(table_name), False)
            except Exception as e_fb:
                logger.error(
                    f"[MemoryDB] Критический сбой инициализации таблицы '{table_name}' (этап: open_table_fallback): {e_fb}",
                    exc_info=True,
                )
                return _ret(False, False)


def reconcile_lancedb_from_sqlite(
    *,
    recover_facts: bool = False,
    recover_rp: bool = False,
    batch_size: int = 32,
    db_instance: Optional["MemoryDB"] = None,
    embed_model: Optional[Any] = None,
    facts_table: Optional[Any] = None,
    rp_table: Optional[Any] = None,
) -> Dict[str, int]:
    """
    Восстанавливает векторный индекс LanceDB из канонических таблиц SQLite (user_memory / rp_memory)
    батчами. Эмбеддинги считаются вне _LANCE_LOCK, а запись в LanceDB дедуплицируется по id.
    """
    restored = {"facts": 0, "rp_memories": 0}
    if not (recover_facts or recover_rp):
        return restored

    target_db = db_instance or globals().get("memory_db")
    model = embed_model or _EMBED_MODEL
    if not target_db or not model or not hasattr(model, "embed"):
        logger.warning(
            f"[MemoryDB] Реиндексация LanceDB из SQLite невозможна (этап: preflight, db={bool(target_db)}, embed_model={bool(model and hasattr(model, 'embed'))})."
        )
        return restored

    def _existing_ids(tbl: Any) -> set:
        try:
            rows = tbl.to_arrow().select(["id"]).to_pydict().get("id", [])
            return {str(x) for x in rows}
        except Exception:
            return set()

    if recover_facts:
        f_tbl = facts_table if facts_table is not None else _LANCE_TABLE
        if f_tbl and f_tbl is not False:
            stage = "sqlite_read"
            try:
                with target_db._get_connection() as conn:
                    rows = conn.execute(
                        "SELECT id, fact FROM user_memory WHERE COALESCE(status, 'active') = 'active' AND TRIM(COALESCE(fact, '')) != ''"
                    ).fetchall()
                stage = "lancedb_scan_ids"
                with _LANCE_LOCK:
                    seen = _existing_ids(f_tbl)
                pending = [{"id": str(r["id"]), "text": str(r["fact"]).strip()} for r in rows if str(r["id"]) not in seen]
                if pending:
                    logger.info(f"[MemoryDB] Старт реиндексации 'facts' из SQLite: {len(pending)} записей...")
                for i in range(0, len(pending), max(1, batch_size)):
                    batch = pending[i : i + max(1, batch_size)]
                    stage = "embed"
                    vecs = [_normalize_l2(v.tolist()) for v in model.embed([b["text"] for b in batch])]
                    payload = [{"id": b["id"], "text": b["text"], "vector": vec} for b, vec in zip(batch, vecs)]
                    stage = "lancedb_add"
                    with _LANCE_LOCK:
                        cur_seen = _existing_ids(f_tbl)
                        to_add = [p for p in payload if p["id"] not in cur_seen]
                        if to_add:
                            f_tbl.add(to_add)
                            restored["facts"] += len(to_add)
            except Exception as e_rf:
                logger.error(f"[MemoryDB] Не удалось восстановить 'facts' из SQLite (этап: {stage}): {e_rf}", exc_info=True)
        else:
            logger.warning("[MemoryDB] Реиндексация 'facts' пропущена (этап: preflight, таблица LanceDB недоступна).")

    if recover_rp:
        r_tbl = rp_table if rp_table is not None else _RP_LANCE_TABLE
        if r_tbl and r_tbl is not False:
            stage = "sqlite_read"
            try:
                with target_db._get_connection() as conn:
                    rows = conn.execute(
                        "SELECT id, session_id, fact, created_at FROM rp_memory WHERE TRIM(COALESCE(fact, '')) != '' AND TRIM(COALESCE(session_id, '')) != ''"
                    ).fetchall()
                stage = "lancedb_scan_ids"
                with _LANCE_LOCK:
                    seen = _existing_ids(r_tbl)
                pending = [
                    {
                        "id": str(r["id"]),
                        "session_id": str(r["session_id"]),
                        "text": str(r["fact"]).strip(),
                        "timestamp": str(r["created_at"] or "0"),
                    }
                    for r in rows
                    if str(r["id"]) not in seen
                ]
                if pending:
                    logger.info(f"[MemoryDB] Старт реиндексации 'rp_memories' из SQLite: {len(pending)} записей...")
                for i in range(0, len(pending), max(1, batch_size)):
                    batch = pending[i : i + max(1, batch_size)]
                    stage = "embed"
                    vecs = [_normalize_l2(v.tolist()) for v in model.embed([b["text"] for b in batch])]
                    payload = [
                        {
                            "id": b["id"],
                            "session_id": b["session_id"],
                            "text": b["text"],
                            "vector": vec,
                            "timestamp": b["timestamp"],
                        }
                        for b, vec in zip(batch, vecs)
                    ]
                    stage = "lancedb_add"
                    with _LANCE_LOCK:
                        cur_seen = _existing_ids(r_tbl)
                        to_add = [p for p in payload if p["id"] not in cur_seen]
                        if to_add:
                            r_tbl.add(to_add)
                            restored["rp_memories"] += len(to_add)
            except Exception as e_rr:
                logger.error(f"[MemoryDB] Не удалось восстановить 'rp_memories' из SQLite (этап: {stage}): {e_rr}", exc_info=True)
        else:
            logger.warning("[MemoryDB] Реиндексация 'rp_memories' пропущена (этап: preflight, таблица LanceDB недоступна).")

    if restored["facts"] or restored["rp_memories"]:
        logger.info(f"[MemoryDB] Реиндексация LanceDB из SQLite завершена успешно: {restored}")
    return restored

_LAST_LANCE_CLEANUP = 0.0
_WRITE_OP_COUNT = 0
_CLEANUP_EVERY_N_WRITES = 20

def _maybe_cleanup_lance_tables(force: bool = False):
    """
    Периодическая очистка старых версий и фрагментов LanceDB.
    Срабатывает раз в 300 секунд или каждые N операций записи, не блокируя запуск.
    """
    global _LAST_LANCE_CLEANUP, _WRITE_OP_COUNT
    _WRITE_OP_COUNT += 1
    now = time.time()
    if not force and (_WRITE_OP_COUNT < _CLEANUP_EVERY_N_WRITES) and (now - _LAST_LANCE_CLEANUP < 300):
        return
    _LAST_LANCE_CLEANUP = now
    _WRITE_OP_COUNT = 0
    try:
        if "memory_db" in globals() and globals()["memory_db"] is not None:
            globals()["memory_db"].optimize_tables()
        else:
            _, facts_t, rp_t = _get_embedding_engine()
            for tbl_name, tbl in [("facts", facts_t), ("rp_memories", rp_t)]:
                if not tbl:
                    continue
                with _LANCE_LOCK:
                    try:
                        optimized = False
                        if hasattr(tbl, "optimize"):
                            try:
                                tbl.optimize(cleanup_older_than=timedelta(0), delete_unverified=True)
                                optimized = True
                            except Exception as e_opt:
                                logger.debug(f"[MemoryDB] optimize fallback for '{tbl_name}': {e_opt}")
                        if not optimized:
                            if hasattr(tbl, "compact_files"):
                                try:
                                    tbl.compact_files()
                                except Exception as e_compact:
                                    logger.debug(f"[MemoryDB] compact_files fallback for '{tbl_name}': {e_compact}")
                            if hasattr(tbl, "cleanup_old_versions"):
                                try:
                                    tbl.cleanup_old_versions(older_than=timedelta(0), delete_unverified=True)
                                except Exception:
                                    try:
                                        tbl.cleanup_old_versions()
                                    except Exception as e_clean:
                                        logger.debug(f"[MemoryDB] cleanup_old_versions fallback for '{tbl_name}': {e_clean}")
                        logger.info(f"Таблица LanceDB '{tbl_name}' успешно оптимизирована.")
                    except Exception as e:
                        logger.warning(f"Ошибка при компактизации таблицы LanceDB '{tbl_name}': {e}")
    except Exception as e:
        logger.debug(f"[MemoryDB] LanceDB cleanup error: {e}")

SAVE_TRIGGERS = [
    "занеси в память", "сохрани факт", "save fact", "запомни", "запиши", "remember"
]
VIEW_TRIGGERS = [
    "что ты обо мне знаешь", "покажи память", "список памяти", "мои факты", "show memory",
    "память", "моя память", "список фактов", "все факты"
]
CLEAR_TRIGGERS = [
    "забудь всё", "забудь все", "очисти память", "clear memory", "forget all"
]

_SAVE_PATTERN_STR = (
    r"^\s*(?:" + "|".join(re.escape(t) for t in sorted(SAVE_TRIGGERS, key=len, reverse=True)) + r")"
    r"(?:[:,\s\-–—]+|\s+что\s+|\s+то,\s*что\s*|\s+)+(.*)$"
)
_SAVE_REGEX = re.compile(_SAVE_PATTERN_STR, re.IGNORECASE | re.DOTALL)
_STANDALONE_SAVE_REGEX = re.compile(
    r"^\s*(?:" + "|".join(re.escape(t) for t in sorted(SAVE_TRIGGERS, key=len, reverse=True)) + r")\s*[:,\-–—]?\s*$",
    re.IGNORECASE
)
_VIEW_PATTERN_STR = r"^\s*(?:" + "|".join(re.escape(t) for t in sorted(VIEW_TRIGGERS, key=len, reverse=True)) + r")[\s?!.]*$"
_VIEW_REGEX = re.compile(_VIEW_PATTERN_STR, re.IGNORECASE)
_CLEAR_PATTERN_STR = r"^\s*(?:" + "|".join(re.escape(t) for t in sorted(CLEAR_TRIGGERS, key=len, reverse=True)) + r")[\s.!]*(.*)$"
_CLEAR_REGEX = re.compile(_CLEAR_PATTERN_STR, re.IGNORECASE)
_DELETE_ID_REGEX = re.compile(
    r"^\s*(?:забудь(?:\s+факт)?|удали(?:\s+из\s+памяти)?|удали(?:\s+факт)?|сотри(?:\s+из\s+памяти)?|стереть(?:\s+из\s+памяти)?|forget(?:\s+fact)?|delete(?:\s+fact)?)\s*#?(\d+)[\s.]*$",
    re.IGNORECASE
)
_DELETE_KEYWORD_REGEX = re.compile(
    r"^\s*(?:забудь(?:\s+факт)?|удали(?:\s+из\s+памяти)?|удали(?:\s+факт)?|сотри(?:\s+из\s+памяти)?|стереть(?:\s+из\s+памяти)?|forget(?:\s+fact)?|delete(?:\s+fact)?)\s+(.+)$",
    re.IGNORECASE | re.DOTALL
)
_NON_MEMORY_DELETE_TARGET_RE = re.compile(
    r"\b(?:напоминан\w*|файл\w*|папк\w*|директори\w*|документ\w*|reminder\w*|file\w*|folder\w*)\b",
    re.IGNORECASE,
)
_EXPLICIT_MEMORY_TARGET_RE = re.compile(
    r"\b(?:память|памяти|факт\w*|memory)\b",
    re.IGNORECASE,
)
_ANAPHORA_ONLY_DELETE_RE = re.compile(
    r"^(?:его|ее|её|их|это|эту|этот|эти|тот|ту|те|то|it|them|this|that|those|these)[.!?]*$",
    re.IGNORECASE,
)

def clean_forget_query(raw_query: str) -> str:
    """
    Очищает запрос на удаление из памяти от речевых связок и нормализует буквы 'ё' -> 'е'.
    Примеры:
    - 'о том, что я пью черный кофе' -> 'пью черный кофе'
    - 'про чёрный кофе' -> 'черный кофе'
    - 'удали из памяти о том, что я люблю джаз' -> 'люблю джаз'
    - 'что я живу в Москве' -> 'живу в Москве'
    """
    if not raw_query:
        return ""
    q = raw_query.replace("ё", "е").replace("Ё", "Е").strip()

    prefixes = [
        r"^(?:удали|забудь|сотри|стереть)\s+из\s+памяти(?:[,\s]+|$)",
        r"^(?:удали|забудь|сотри|стереть)(?:[,\s]+|$)",
        r"^(?:из\s+памяти)(?:[,\s]+|$)",
        r"^(?:факт(?:\s+о\s+том,?\s*что\s+я|\s+о\s+том,?\s*что|\s+то,?\s*что\s+я|\s+то,?\s*что|\s+что,?\s*я|\s+что|\s+про|\s+о|\s+об)?)(?:[,\s]+|$)",
        r"^(?:о\s+том,?\s*что\s+я|о\s+том,?\s*что|то,?\s*что\s+я|то,?\s*что|про\s+то,?\s*что\s+я|про\s+то,?\s*что)(?:[,\s]+|$)",
        r"^(?:что\s+я|что|про|обо?|об|about)(?:[,\s]+|$)",
        r"^(?:я\s+)",
    ]
    changed = True
    while changed:
        changed = False
        q = q.strip(" ,.:;!?-–—\"'«»")
        for pat in prefixes:
            m = re.match(pat, q, flags=re.IGNORECASE)
            if m:
                q = q[m.end():].strip(" ,.:;!?-–—\"'«»")
                changed = True
                break

    return q.strip(" ,.:;!?-–—\"'«»")

def normalize_fact_text(text: str) -> str:
    """Normalizes 1st person pronouns into 3rd person to prevent model identity confusion."""
    cleaned = text.strip()
    cleaned = re.sub(r'^(?:я\s+|мне\s+|меня\s+)', 'Пользователь ', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'^(?:мой\s+|мое\s+|моё\s+)', 'Проект/предпочтение пользователя: ', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\s+я\s+', ' пользователь ', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\s+мне\s+', ' пользователю ', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\s+мой\s+', ' пользователя ', cleaned, flags=re.IGNORECASE)
    return cleaned.strip()

def parse_memory_trigger(text: str) -> Tuple[bool, Optional[str]]:
    if not text:
        return False, None
    cleaned = text.strip()
    match = _SAVE_REGEX.match(cleaned)
    if match:
        fact = match.group(1).strip()
        fact = re.sub(r"^(?:что|то,\s*что)\s+", "", fact, flags=re.IGNORECASE).strip()
        if (fact.startswith('"') and fact.endswith('"')) or (fact.startswith("'") and fact.endswith("'")):
            fact = fact[1:-1].strip()
        return True, fact
    if _STANDALONE_SAVE_REGEX.match(cleaned):
        return True, ""
    return False, None

class MemoryDB:
    _fallback_init_lock = threading.RLock()

    def __init__(self, db_path: Optional[Path | str] = None):
        self.db_path = Path(db_path) if db_path else MEMORY_DB_PATH
        self._db_initialized = False
        self._initializing_db = False
        self._initialized_db_path: Optional[Path] = None
        self._init_lock = threading.RLock()
        self._sync_checked = False
        self._bm25_index = None
        self._bm25_doc_ids: List[int] = []
        self._bm25_lock = threading.Lock()

    def _ensure_initialized(self) -> None:
        target_path = Path(self.db_path)
        if getattr(self, "_db_initialized", False) and getattr(self, "_initialized_db_path", None) == target_path:
            return
        lock = getattr(self, "_init_lock", None) or MemoryDB._fallback_init_lock
        with lock:
            target_path = Path(self.db_path)
            if (getattr(self, "_db_initialized", False) and getattr(self, "_initialized_db_path", None) == target_path) or getattr(self, "_initializing_db", False):
                return
            self._initializing_db = True
            try:
                self._init_db()
                self._db_initialized = True
                self._initialized_db_path = target_path
            finally:
                self._initializing_db = False

    @contextlib.contextmanager
    def _get_connection(self):
        self._ensure_initialized()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 30000;")
        conn.execute("PRAGMA journal_mode = WAL;")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_db(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self._get_connection() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS user_memory (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        fact TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        category TEXT DEFAULT 'general',
                        slot_key TEXT DEFAULT NULL,
                        status TEXT DEFAULT 'active',
                        superseded_by INTEGER DEFAULT NULL,
                        updated_at TEXT DEFAULT NULL,
                        confidence REAL DEFAULT 1.0
                    );
                    """
                )
                um_cols = {row["name"] for row in conn.execute("PRAGMA table_info(user_memory);").fetchall()}
                um_migrations = [
                    ("category", "TEXT DEFAULT 'general'"),
                    ("slot_key", "TEXT DEFAULT NULL"),
                    ("status", "TEXT DEFAULT 'active'"),
                    ("superseded_by", "INTEGER DEFAULT NULL"),
                    ("updated_at", "TEXT DEFAULT NULL"),
                    ("confidence", "REAL DEFAULT 1.0"),
                ]
                for col_name, col_def in um_migrations:
                    if col_name not in um_cols:
                        conn.execute(f"ALTER TABLE user_memory ADD COLUMN {col_name} {col_def};")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_user_memory_status_cat ON user_memory(status, category);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_user_memory_slot ON user_memory(slot_key, status);")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS user_dossier (
                        key TEXT PRIMARY KEY,
                        value_json TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS reminders (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        text TEXT NOT NULL,
                        remind_at TEXT NOT NULL,
                        status TEXT DEFAULT 'pending',
                        created_at TEXT NOT NULL
                    );
                    """
                )
                rem_cols = {row["name"] for row in conn.execute("PRAGMA table_info(reminders);").fetchall()}
                if "status" not in rem_cols:
                    conn.execute("ALTER TABLE reminders ADD COLUMN status TEXT DEFAULT 'pending';")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_reminders_status_time ON reminders(status, remind_at);")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS rp_memory (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        session_id TEXT NOT NULL,
                        fact TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        category TEXT DEFAULT 'general'
                    );
                    """
                )
                rp_cols = {row["name"] for row in conn.execute("PRAGMA table_info(rp_memory);").fetchall()}
                if "category" not in rp_cols:
                    conn.execute("ALTER TABLE rp_memory ADD COLUMN category TEXT DEFAULT 'general';")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_rp_memory_sess ON rp_memory(session_id);")
                conn.execute("CREATE VIEW IF NOT EXISTS memories AS SELECT id, fact, created_at FROM user_memory;")
                conn.commit()
        except Exception as e:
            logger.error(f"Failed to initialize MemoryDB schema: {e}")

    @property
    def table(self):
        """Возвращает дескриптор таблицы 'facts' LanceDB с идемпотентной синхронизацией."""
        _, facts_t, _ = _get_embedding_engine()
        if facts_t and not getattr(self, "_sync_checked", False):
            self._sync_checked = True
            try:
                self.sync_and_reindex_facts()
            except Exception as e_sync:
                logger.warning(f"[MemoryDB] Фоновая синхронизация фактов не удалась: {e_sync}")
        return facts_t if facts_t else None

    def sync_and_reindex_facts(self) -> int:
        """
        Идемпотентная синхронизация LanceDB ↔ SQLite:
        1. Удаляет осиротевшие записи LanceDB, отсутствующие в SQLite `user_memory`.
        2. Переиндексирует живые записи из SQLite L2-нормализованными векторами,
           устраняя рассинхрон и смесь сырых/нормализованных векторов.
        Возвращает количество синхронизированных фактов.
        """
        try:
            embed_model, _, _ = _get_embedding_engine()
            if not embed_model:
                return 0

            with self._get_connection() as conn:
                cursor = conn.execute(
                    "SELECT id, fact FROM user_memory WHERE COALESCE(status, 'active') = 'active' ORDER BY id ASC;"
                )
                sqlite_facts = cursor.fetchall()

            _, facts_t, _ = _get_embedding_engine()
            if not facts_t:
                return 0

            with _LANCE_LOCK:
                try:
                    rows = facts_t.to_arrow().to_pylist()
                except Exception as e_arrow:
                    logger.debug(f"[MemoryDB.Sync] Не удалось прочитать таблицу LanceDB: {e_arrow}")
                    rows = []

                sqlite_ids = {str(r["id"]) for r in sqlite_facts}
                non_init_lance = [r for r in rows if r.get("id") != "init_id"]
                lance_ids = {str(r.get("id")) for r in non_init_lance}

                # Проверяем, нужна ли миграция:
                # 1) Есть ли записи в LanceDB, которых нет в SQLite (осиротевшие)
                # 2) Есть ли записи из SQLite, которых нет в LanceDB
                # 3) Имеют ли векторы ненормализованную длину (> 1.05)
                needs_sync = False
                if lance_ids != sqlite_ids:
                    needs_sync = True
                else:
                    for r in non_init_lance:
                        v = r.get("vector")
                        if v:
                            arr_v = np.array(v, dtype=np.float32)
                            norm_v = np.linalg.norm(arr_v)
                            if abs(norm_v - 1.0) > 0.05:
                                needs_sync = True
                                break

                if not needs_sync:
                    return len(sqlite_facts)

                logger.info(
                    f"[MemoryDB.Sync] Обнаружен рассинхрон или ненормализованные векторы: "
                    f"LanceDB={len(non_init_lance)}, SQLite={len(sqlite_facts)}. Выполняется синхронизация..."
                )

                # Очищаем таблицу LanceDB безопасным синтаксисом (одинарные кавычки)
                try:
                    facts_t.delete("id != 'init_id'")
                except Exception as e_del:
                    logger.warning(f"[MemoryDB.Sync] Предупреждение при очистке LanceDB: {e_del}")

                # Перевставляем все живые факты из SQLite с L2-нормализацией
                reindexed_items = []
                for row in sqlite_facts:
                    f_id = str(row["id"])
                    f_text = str(row["fact"]).strip()
                    if not f_text:
                        continue
                    raw_v = list(embed_model.embed([f_text]))[0]
                    norm_v = _normalize_l2(raw_v.tolist() if hasattr(raw_v, "tolist") else raw_v)
                    reindexed_items.append({"id": f_id, "text": f_text, "vector": norm_v})

                if reindexed_items:
                    facts_t.add(reindexed_items)

                try:
                    if hasattr(facts_t, "optimize"):
                        facts_t.optimize(cleanup_older_than=timedelta(0), delete_unverified=True)
                except Exception as e_opt:
                    logger.debug(f"[MemoryDB.Sync] Оптимизация LanceDB после синхронизации: {e_opt}")

                logger.info(
                    f"[MemoryDB.Sync] Синхронизация успешно завершена: {len(reindexed_items)} "
                    f"фактов переиндексировано с L2-нормализацией."
                )
                return len(reindexed_items)
        except Exception as e:
            logger.warning(f"[MemoryDB.Sync] Ошибка синхронизации LanceDB ↔ SQLite: {e}")
            return 0

    @property
    def rp_table(self):
        """Возвращает дескриптор таблицы 'rp_memories' LanceDB."""
        _, _, rp_t = _get_embedding_engine()
        return rp_t if rp_t else None

    def optimize_tables(self):
        """Выполняет объединение мелких фрагментов и очистку устаревших версий."""
        _, facts_t, rp_t = _get_embedding_engine()
        for table_name, table in [("facts", facts_t), ("rp_memories", rp_t)]:
            if table is None:
                continue
            try:
                with _LANCE_LOCK:
                    optimized = False
                    if hasattr(table, "optimize"):
                        try:
                            table.optimize(cleanup_older_than=timedelta(0), delete_unverified=True)
                            optimized = True
                        except Exception as e_opt:
                            logger.debug(f"[LanceDB] table.optimize fallback for '{table_name}': {e_opt}")
                    if not optimized:
                        if hasattr(table, "compact_files"):
                            try:
                                table.compact_files()
                            except Exception as e_compact:
                                logger.debug(f"[LanceDB] compact_files fallback for '{table_name}': {e_compact}")
                        if hasattr(table, "cleanup_old_versions"):
                            try:
                                table.cleanup_old_versions(older_than=timedelta(0), delete_unverified=True)
                            except Exception:
                                try:
                                    table.cleanup_old_versions()
                                except Exception as e_clean:
                                    logger.debug(f"[LanceDB] cleanup_old_versions fallback for '{table_name}': {e_clean}")

                logger.info(f"Таблица LanceDB '{table_name}' успешно оптимизирована.")
            except Exception as e:
                # Логируем, но не прерываем работу приложения
                logger.warning(f"Ошибка при компактизации таблицы LanceDB '{table_name}': {e}")

    def cleanup(self):
        """Штатная очистка и оптимизация ресурсов памяти."""
        self.optimize_tables()

    def close(self):
        """Штатное закрытие MemoryDB с оптимизацией таблиц."""
        self.cleanup()

    _RP_PRIORITY_CATEGORIES = frozenset({"story_milestone", "relationship_shift"})

    def add_rp_memory(
        self,
        session_id: str,
        text: str,
        category: str = "general",
        max_per_session: int = 100,
    ) -> int:
        """
        Сохраняет сюжетную веху в векторную память конкретной сессии.
        Проверяет дедупликацию (L2-нормализация + cosine) и удерживает лимит до max_per_session
        с приоритетным сохранением story_milestone / relationship_shift.
        """
        if not session_id or not text or not text.strip():
            return -1

        clean_text = text.strip()
        clean_lower = clean_text.lower()
        norm_cat = (str(category).strip().lower() if category else "general") or "general"

        # 1. Проверка дубликатов и приоритетное вытеснение в SQLite для этой сессии
        try:
            with self._get_connection() as conn:
                cursor = conn.execute(
                    "SELECT id, fact, COALESCE(category, 'general') AS category FROM rp_memory "
                    "WHERE session_id = ? ORDER BY id DESC;",
                    (session_id,)
                )
                existing = cursor.fetchall()
                for ef in existing:
                    f_low = ef["fact"].lower()
                    if clean_lower in f_low or f_low in clean_lower:
                        return ef["id"]

                # Приоритетное вытеснение при достижении лимита записей на сессию
                if len(existing) >= max(1, int(max_per_session)):
                    evict_row = None
                    for row in reversed(existing):
                        if (row["category"] or "general") not in self._RP_PRIORITY_CATEGORIES:
                            evict_row = row
                            break
                    if evict_row is None:
                        evict_row = existing[-1]
                    oldest_id = evict_row["id"]
                    conn.execute("DELETE FROM rp_memory WHERE id = ?;", (oldest_id,))
                    _, _, rp_table = _get_embedding_engine()
                    if rp_table:
                        try:
                            safe_oldest = str(oldest_id).replace("'", "''")
                            with _LANCE_LOCK:
                                rp_table.delete(f"id = '{safe_oldest}'")
                        except Exception as e_old:
                            logger.warning(f"[RPMemory] Ошибка удаления устаревшего воспоминания: {e_old}")
        except Exception as e:
            logger.error(f"[RPMemory] Ошибка проверки дубликатов: {e}")

        # 2. Семантическая проверка в LanceDB (L2-нормализация + cosine)
        try:
            embed_model, _, rp_table = _get_embedding_engine()
            if embed_model and rp_table:
                safe_sid = str(session_id).replace("'", "''")
                with _LANCE_LOCK:
                    raw_v = list(embed_model.embed([clean_text]))[0]
                    vec = _normalize_l2(raw_v.tolist() if hasattr(raw_v, "tolist") else raw_v)
                    sim_res = rp_table.search(vec).metric("cosine").where(f"session_id = '{safe_sid}'").limit(1).to_list()
                if sim_res:
                    top_m = sim_res[0]
                    dist = float(top_m.get("_distance", 1.0))
                    if top_m.get("id") != "init_id" and dist < 0.20:
                        return int(top_m.get("id")) if str(top_m.get("id", "")).isdigit() else -1
        except Exception:
            pass

        # 3. Сохранение в SQLite
        row_id = -1
        date_str = datetime.now().strftime("%d.%m.%Y %H:%M")
        try:
            with self._get_connection() as conn:
                cur = conn.execute(
                    "INSERT INTO rp_memory (session_id, fact, created_at, category) VALUES (?, ?, ?, ?);",
                    (session_id, clean_text, date_str, norm_cat)
                )
                conn.commit()
                row_id = cur.lastrowid
                logger.info(
                    f"[NeonRoute.RPMemory] Сохранена сюжетная веха [Сессия {session_id[:8]} | ID {row_id} | {norm_cat}]: «{clean_text}»"
                )
        except Exception as e:
            logger.error(f"[RPMemory] Ошибка сохранения в SQLite: {e}")
            return -1

        # 4. Сохранение в LanceDB с L2-нормализацией
        try:
            embed_model, _, rp_table = _get_embedding_engine()
            if embed_model and rp_table:
                with _LANCE_LOCK:
                    raw_v = list(embed_model.embed([clean_text]))[0]
                    vec = _normalize_l2(raw_v.tolist() if hasattr(raw_v, "tolist") else raw_v)
                    rp_table.add([{
                        "id": str(row_id),
                        "session_id": str(session_id),
                        "text": clean_text,
                        "vector": vec,
                        "timestamp": str(time.time())
                    }])
        except Exception as e:
            logger.debug(f"[RPMemory] LanceDB insert error: {e}")

        _maybe_cleanup_lance_tables()
        return row_id

    def search_rp_memories(
        self,
        session_id: str,
        query: str,
        top_k: int = 4,
        max_distance: float = 0.42,
        use_hybrid: bool = True,
    ) -> List[str]:
        """
        Ищет релевантные воспоминания строго внутри активной сессии:
        объединяет LanceDB (metric='cosine', _normalize_l2) и BM25Index
        через Weighted Normalized RRF (k=60, w_dense=0.6, w_bm25=0.4)
        с обязательной пост-фильтрацией по SQLite rp_memory.
        """
        if not session_id or not query or not query.strip():
            return []

        active_rows: Dict[int, str] = {}
        ordered_ids: List[int] = []
        ordered_texts: List[str] = []
        try:
            with self._get_connection() as conn:
                rows = conn.execute(
                    "SELECT id, fact FROM rp_memory WHERE session_id = ? ORDER BY id ASC;",
                    (session_id,),
                ).fetchall()
            for r in rows:
                if r["fact"] and str(r["fact"]).strip():
                    fid = int(r["id"])
                    txt = str(r["fact"]).strip()
                    active_rows[fid] = txt
                    ordered_ids.append(fid)
                    ordered_texts.append(txt)
        except Exception as e_sql:
            logger.debug(f"[RPMemory] Ошибка чтения SQLite rp_memory: {e_sql}")
            return []

        if not active_rows:
            return []

        dense_ranks: Dict[int, int] = {}
        dense_dists: Dict[int, float] = {}
        try:
            embed_model, _, rp_table = _get_embedding_engine()
            if embed_model and rp_table:
                safe_sid = str(session_id).replace("'", "''")
                with _LANCE_LOCK:
                    raw_v = list(embed_model.embed([query.strip()]))[0]
                    query_vec = _normalize_l2(raw_v.tolist() if hasattr(raw_v, "tolist") else raw_v)
                    res = (
                        rp_table.search(query_vec)
                        .metric("cosine")
                        .where(f"session_id = '{safe_sid}'")
                        .limit(max(top_k * 3, 12))
                        .to_list()
                    )
                valid_dense = []
                for r in res:
                    if r.get("id") == "init_id":
                        continue
                    rid_str = str(r.get("id", ""))
                    if not rid_str.isdigit():
                        continue
                    fid = int(rid_str)
                    if fid not in active_rows:
                        continue
                    dist = float(r.get("_distance", 1.0))
                    if dist <= max_distance:
                        valid_dense.append((fid, dist))
                valid_dense.sort(key=lambda x: x[1])
                for rank, (fid, dist) in enumerate(valid_dense, start=1):
                    dense_ranks[fid] = rank
                    dense_dists[fid] = dist
        except Exception as e:
            logger.debug(f"[RPMemory] Ошибка поиска в LanceDB: {e}")

        bm25_ranks: Dict[int, int] = {}
        if use_hybrid:
            try:
                from services.hybrid_search import BM25Index
                bm25 = BM25Index()
                bm25.index(ordered_texts)
                bm25_hits = bm25.search(query.strip(), top_k=max(top_k * 3, 12))
                for rank, (doc_idx, sc) in enumerate(bm25_hits, start=1):
                    if sc > 0.0 and 0 <= doc_idx < len(ordered_ids):
                        bm25_ranks[ordered_ids[doc_idx]] = rank
            except Exception as e_bm25:
                logger.debug(f"[RPMemory] Ошибка BM25 поиска: {e_bm25}")

        candidate_ids = list(set(dense_ranks.keys()) | set(bm25_ranks.keys()))
        if not candidate_ids:
            logger.debug(f"[NeonRoute.RPMemory] Сессия [{session_id[:8]}]: воспоминаний не найдено (порог <= {max_distance}).")
            return []

        if not use_hybrid:
            ordered = sorted(candidate_ids, key=lambda fid: dense_ranks.get(fid, 10**9))
            top_ids = ordered[:top_k]
        else:
            rrf_k = 60.0
            w_dense = 0.6
            w_bm25 = 0.4
            norm_factor = rrf_k + 1.0
            scored: List[Tuple[float, int]] = []
            for fid in candidate_ids:
                r_d = dense_ranks.get(fid)
                r_b = bm25_ranks.get(fid)
                rrf_score = (
                    (w_dense / (rrf_k + r_d) if r_d is not None else 0.0)
                    + (w_bm25 / (rrf_k + r_b) if r_b is not None else 0.0)
                ) * norm_factor
                scored.append((rrf_score, fid))
            scored.sort(key=lambda item: (item[0], -item[1]), reverse=True)
            top_ids = [fid for _, fid in scored[:top_k]]

        top_texts = [active_rows[fid] for fid in top_ids if fid in active_rows]
        if top_texts:
            log_hits = "\n".join(
                f"  • (dist={dense_dists.get(fid, -1.0):.3f}, bm25_rank={bm25_ranks.get(fid, '-')}): «{active_rows[fid]}»"
                for fid in top_ids if fid in active_rows
            )
            logger.info(
                f"[NeonRoute.RPMemory] [Recall-Hit] Сессия [{session_id[:8]}]: "
                f"найдено {len(top_texts)} воспоминаний по запросу «{query[:40]}...»:\n{log_hits}"
            )
        return top_texts

    def clear_rp_session_memory(self, session_id: str):
        """Очищает всю память сессии при удалении диалога."""
        if not session_id:
            return
        try:
            with self._get_connection() as conn:
                conn.execute("DELETE FROM rp_memory WHERE session_id = ?;", (session_id,))
                conn.commit()
            _, _, rp_table = _get_embedding_engine()
            if rp_table:
                safe_sid = str(session_id).replace("'", "''")
                with _LANCE_LOCK:
                    rp_table.delete(f"session_id = '{safe_sid}'")
            logger.info(f"[NeonRoute.RPMemory] Очищена память сессии [{session_id[:8]}].")
            _maybe_cleanup_lance_tables()
        except Exception as e:
            logger.debug(f"[RPMemory] Ошибка очистки сессии: {e}")

    def _delete_ids_from_lance(self, fact_ids: List[int]) -> None:
        """Удаляет указанные ID фактов из таблицы LanceDB 'facts'."""
        if not fact_ids:
            return
        try:
            _, table, _ = _get_embedding_engine()
            if table:
                with _LANCE_LOCK:
                    for fid in fact_ids:
                        safe_id = str(fid).replace("'", "''")
                        table.delete(f"id = '{safe_id}'")
        except Exception as e_del:
            logger.warning(f"Error deleting facts {fact_ids} from LanceDB: {e_del}")

    @staticmethod
    def _set_dossier_dirty_conn(conn: sqlite3.Connection, dirty: bool = True) -> None:
        """Устанавливает флаг __meta_dirty__ внутри открытой SQLite-транзакции."""
        now_iso = datetime.now().isoformat(timespec="seconds")
        payload = json.dumps({"dirty": bool(dirty)}, ensure_ascii=False)
        conn.execute(
            """
            INSERT INTO user_dossier (key, value_json, updated_at)
            VALUES ('__meta_dirty__', ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at;
            """,
            (payload, now_iso),
        )

    def get_dossier_entries(self) -> Dict[str, Any]:
        """Возвращает все сохранённые секции user_dossier (кроме служебного флага __meta_dirty__)."""
        result: Dict[str, Any] = {}
        try:
            with self._get_connection() as conn:
                rows = conn.execute(
                    "SELECT key, value_json, updated_at FROM user_dossier "
                    "WHERE key NOT IN ('__meta_dirty__', 'dossier_dirty');"
                ).fetchall()
                for row in rows:
                    try:
                        parsed = json.loads(row["value_json"])
                    except Exception:
                        parsed = row["value_json"]
                    result[row["key"]] = {
                        "value": parsed,
                        "updated_at": row["updated_at"],
                    }
        except Exception as e:
            logger.error(f"Error fetching user_dossier entries: {e}")
        return result

    def upsert_dossier_entry(self, key: str, value: Dict[str, Any]) -> None:
        """Создаёт или обновляет запись в таблице user_dossier."""
        if not key or not str(key).strip():
            return
        now_iso = datetime.now().isoformat(timespec="seconds")
        payload = json.dumps(value, ensure_ascii=False)
        try:
            with self._get_connection() as conn:
                conn.execute(
                    """
                    INSERT INTO user_dossier (key, value_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value_json = excluded.value_json,
                        updated_at = excluded.updated_at;
                    """,
                    (str(key).strip(), payload, now_iso),
                )
        except Exception as e:
            logger.error(f"Error upserting user_dossier '{key}': {e}")

    def is_dossier_dirty(self) -> bool:
        """Проверяет, требуется ли пересборка агрегированного портрета пользователя."""
        try:
            with self._get_connection() as conn:
                row = conn.execute(
                    "SELECT value_json FROM user_dossier WHERE key IN ('__meta_dirty__', 'dossier_dirty') LIMIT 1;"
                ).fetchone()
                if not row:
                    return False
                data = json.loads(row["value_json"])
                return bool(data.get("dirty", False)) if isinstance(data, dict) else bool(data)
        except Exception as e:
            logger.debug(f"Error reading dossier_dirty: {e}")
            return False

    def clear_dossier_dirty(self) -> None:
        """Сбрасывает флаг необходимости пересборки досье."""
        try:
            with self._get_connection() as conn:
                self._set_dossier_dirty_conn(conn, dirty=False)
        except Exception as e:
            logger.debug(f"Error clearing dossier_dirty: {e}")

    def reset_dossier(self) -> None:
        """Полностью очищает таблицу user_dossier (при сбросе памяти)."""
        try:
            with self._get_connection() as conn:
                conn.execute("DELETE FROM user_dossier;")
        except Exception as e:
            logger.error(f"Error resetting user_dossier: {e}")

    def delete_dossier_keys(self, keys: Tuple[str, ...]) -> None:
        """Удаляет указанные ключи из таблицы user_dossier."""
        if not keys:
            return
        try:
            with self._get_connection() as conn:
                placeholders = ",".join("?" for _ in keys)
                conn.execute(f"DELETE FROM user_dossier WHERE key IN ({placeholders});", keys)
                conn.commit()
        except Exception as e:
            logger.debug(f"Error deleting user_dossier keys {keys}: {e}")

    def get_editable_knowledge_summary(self) -> str:
        """
        Формирует читаемый, структурированный срез знаний о пользователе для редактирования в UI:
        - Собирает канонические секции user_dossier (с поддержкой legacy-ключей).
        - Всегда добавляет активные факты из user_memory, не покрытые уже выведенным текстом.
        - Иначе возвращает ''.
        """
        entries = self.get_dossier_entries()
        sections = extract_canonical_dossier_sections(entries)
        lines: List[str] = []
        for key, label in DOSSIER_SECTION_LABELS:
            text_val = sections.get(key, "")
            if text_val:
                lines.append(f"{label}: {text_val}")

        if lines:
            existing_lower = "\n".join(lines).lower()
            active_facts = self.get_all_facts()
            for f in active_facts[-20:]:
                fact_text = str(f.get("fact") or "").strip()
                if fact_text and fact_text.lower() not in existing_lower:
                    lines.append(f"- {fact_text}")
            return "\n".join(lines)

        active_facts = self.get_all_facts()
        if active_facts:
            return "\n".join(f"- {f['fact']}" for f in active_facts[-20:] if f.get("fact"))

        return ""

    def save_manual_knowledge_summary(self, raw_text: str) -> None:
        """
        Сохраняет отредактированный пользователем срез знаний в user_dossier,
        синхронно удаляет убранные пользователем факты из user_memory/LanceDB/BM25
        и сбрасывает dossier_dirty, чтобы фоновый консолидатор не затёр ручную правку.
        """
        cleaned = (raw_text or "").strip()
        if not cleaned:
            self.clear_all()
            self.clear_dossier_dirty()
            return

        editable_keys = tuple(k for k, _ in DOSSIER_SECTION_LABELS) + tuple(LEGACY_DOSSIER_KEY_MAP.keys())
        consolidated_keys = ("profile_context", "goals_plans", "interests_preferences")
        now_iso = datetime.now().isoformat(timespec="seconds")

        prev_entries = self.get_dossier_entries()
        prev_sections = extract_canonical_dossier_sections(prev_entries)
        prev_consolidated_lower = "\n".join(
            prev_sections[k] for k in consolidated_keys if prev_sections.get(k)
        ).lower()

        active_facts = self.get_all_facts()
        displayed_facts = active_facts[-20:] if active_facts else []

        prefix_map = {
            "профиль и среда:": "profile_context",
            "дела и планы:": "goals_plans",
            "интересы и предпочтения:": "interests_preferences",
            "дополнительно:": "manual_summary",
            # Legacy prefixes for backward compatibility
            "стек и железо:": "profile_context",
            "проекты и цели:": "goals_plans",
            "предпочтения:": "interests_preferences",
        }
        sections: Dict[str, List[str]] = {}
        manual_lines: List[str] = []

        for raw_line in cleaned.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            low = line.lower()
            matched_key = None
            for pfx, target_key in prefix_map.items():
                if low.startswith(pfx):
                    val = line[len(pfx):].strip()
                    if val:
                        sections.setdefault(target_key, []).append(val)
                    matched_key = target_key
                    break
            if matched_key is None:
                norm_manual = line.lstrip("-• ").strip()
                if norm_manual:
                    manual_lines.append(norm_manual)

        kept_manual_lower = {ml.lower() for ml in manual_lines}
        deleted_ids: List[int] = []
        remaining_fact_texts_lower: set[str] = set()
        for f in displayed_facts:
            f_text = str(f.get("fact") or "").strip()
            if not f_text:
                continue
            f_low = f_text.lower()
            if f_low in prev_consolidated_lower:
                remaining_fact_texts_lower.add(f_low)
                continue
            if f_low not in kept_manual_lower:
                deleted_ids.append(int(f["id"]))
            else:
                remaining_fact_texts_lower.add(f_low)

        new_manual_lines = [ml for ml in manual_lines if ml.lower() not in remaining_fact_texts_lower]
        if new_manual_lines:
            joined_manual = "; ".join(new_manual_lines)
            if joined_manual:
                sections.setdefault("manual_summary", []).append(joined_manual)

        try:
            with self._get_connection() as conn:
                placeholders = ",".join("?" for _ in editable_keys)
                conn.execute(
                    f"DELETE FROM user_dossier WHERE key IN ({placeholders});",
                    editable_keys,
                )

                for key, parts in sections.items():
                    limit = 400 if key == "manual_summary" else 240
                    text_val = "; ".join(parts).strip()[:limit]
                    if text_val:
                        payload = json.dumps({"text": text_val}, ensure_ascii=False)
                        conn.execute(
                            """
                            INSERT INTO user_dossier (key, value_json, updated_at)
                            VALUES (?, ?, ?)
                            ON CONFLICT(key) DO UPDATE SET
                                value_json = excluded.value_json,
                                updated_at = excluded.updated_at;
                            """,
                            (key, payload, now_iso),
                        )

                if deleted_ids:
                    del_ph = ",".join("?" for _ in deleted_ids)
                    conn.execute(
                        f"DELETE FROM user_memory WHERE id IN ({del_ph});",
                        deleted_ids,
                    )

                self._set_dossier_dirty_conn(conn, dirty=False)
                conn.commit()
        except Exception as e:
            logger.error(f"Error saving manual knowledge summary: {e}")
            return

        if deleted_ids:
            self._delete_ids_from_lance(deleted_ids)
            self._invalidate_bm25_index()

    def add_fact(
        self,
        text: str,
        category: str = "general",
        slot_key: Optional[str] = None,
        confidence: float = 1.0,
    ) -> Optional[int]:
        """
        Adds a fact with automatic 3rd person normalization,
        slot-based conflict resolution, exact duplicate check, and semantic similarity check.
        """
        raw_fact = text.strip() if text else ""
        if not raw_fact:
            return -1

        clean_fact = normalize_fact_text(raw_fact)
        clean_fact_lower = clean_fact.lower()
        norm_category = (str(category).strip().lower() if category else "general") or "general"
        norm_slot = normalize_memory_slot(slot_key)
        try:
            norm_conf = float(confidence)
        except (TypeError, ValueError):
            norm_conf = 1.0

        now_iso = datetime.now().isoformat(timespec="seconds")
        superseded_ids: List[int] = []

        # 1. Slot-based versioning (строгий приоритет над общим поиском дублей)
        if norm_slot is not None:
            try:
                candidate_rows: List[Tuple[int, str]] = []
                with self._get_connection() as conn:
                    slot_rows = conn.execute(
                        "SELECT id, fact FROM user_memory "
                        "WHERE COALESCE(status, 'active') = 'active' AND slot_key = ?;",
                        (norm_slot,),
                    ).fetchall()
                    for sr in slot_rows:
                        sr_fact = str(sr["fact"]).strip()
                        if sr_fact.lower() == clean_fact_lower:
                            conn.execute(
                                "UPDATE user_memory SET updated_at = ?, confidence = ? WHERE id = ?;",
                                (now_iso, norm_conf, sr["id"]),
                            )
                            return sr["id"]
                        candidate_rows.append((int(sr["id"]), sr_fact))

                if candidate_rows:
                    slot_compatible = True
                    try:
                        embed_model, _, _ = _get_embedding_engine()
                        if embed_model is not None and hasattr(embed_model, "embed"):
                            texts = [clean_fact] + [row_fact for _, row_fact in candidate_rows]
                            vecs = [
                                np.array(
                                    _normalize_l2(v.tolist() if hasattr(v, "tolist") else v),
                                    dtype=np.float32,
                                )
                                for v in embed_model.embed(texts)
                            ]
                            new_vec = vecs[0]
                            for idx, (cand_id, cand_fact) in enumerate(candidate_rows, start=1):
                                cos_dist = float(1.0 - np.dot(new_vec, vecs[idx]))
                                if cos_dist > 0.65:
                                    logger.warning(
                                        f"[MemoryDB] Слот '{norm_slot}' отклонён для несовместимого факта "
                                        f"(cosine dist={cos_dist:.3f}): '{clean_fact}' vs '{cand_fact}'"
                                    )
                                    slot_compatible = False
                                    break
                    except Exception as e_sem:
                        logger.debug(f"[MemoryDB] Slot semantic check skipped: {e_sem}")

                    if slot_compatible:
                        superseded_ids.extend(cand_id for cand_id, _ in candidate_rows)
                    else:
                        norm_slot = None
            except Exception as e:
                logger.warning(f"[MemoryDB] Slot lookup error for '{norm_slot}': {e}")

        if norm_slot is None:
            # 2. Exact duplicate check in SQLite (strictly active facts)
            existing_facts = self.get_all_facts()
            for ef in existing_facts:
                ef_lower = ef["fact"].strip().lower()
                if ef_lower == clean_fact_lower or clean_fact_lower in ef_lower or ef_lower in clean_fact_lower:
                    logger.info(f"Duplicate fact ignored (exact/substring match): '{clean_fact}' matches #{ef['id']}")
                    return ef["id"]

            # 3. Semantic similarity check via LanceDB
            try:
                embed_model, table, _ = _get_embedding_engine()
                if embed_model and table:
                    with _LANCE_LOCK:
                        raw_v = list(embed_model.embed([clean_fact]))[0]
                        vec = _normalize_l2(raw_v.tolist() if hasattr(raw_v, "tolist") else raw_v)
                        sim_res = table.search(vec).metric("cosine").limit(3).to_list()
                    active_by_id = {int(ef["id"]): ef for ef in existing_facts}
                    for top_match in sim_res:
                        if top_match.get("id") == "init_id":
                            continue
                        m_id_str = str(top_match.get("id", ""))
                        if not m_id_str.isdigit():
                            continue
                        m_id = int(m_id_str)
                        active_row = active_by_id.get(m_id)
                        if not active_row:
                            continue
                        dist = float(top_match.get("_distance", 1.0))
                        if dist < 0.15:
                            logger.info(
                                f"Semantic duplicate ignored (cosine dist={dist:.3f}): "
                                f"'{clean_fact}' ~ '{top_match.get('text')}'"
                            )
                            return m_id
                        if 0.15 <= dist <= 0.36 and norm_category != "general":
                            if (active_row.get("category") or "general") == norm_category:
                                superseded_ids.append(m_id)
            except Exception as e:
                logger.debug(f"Semantic deduplication skipped: {e}")

        # 4. Insert new active fact into SQLite and supersede outdated ones atomically
        date_str = datetime.now().strftime("%d.%m.%Y")
        row_id = -1
        try:
            with self._get_connection() as conn:
                cursor = conn.execute(
                    "INSERT INTO user_memory (fact, created_at, category, slot_key, status, superseded_by, updated_at, confidence) "
                    "VALUES (?, ?, ?, ?, 'active', NULL, ?, ?);",
                    (clean_fact, date_str, norm_category, norm_slot, now_iso, norm_conf),
                )
                row_id = cursor.lastrowid
                if superseded_ids:
                    placeholders = ",".join("?" for _ in superseded_ids)
                    conn.execute(
                        f"UPDATE user_memory SET status = 'superseded', superseded_by = ?, updated_at = ? "
                        f"WHERE id IN ({placeholders});",
                        [row_id, now_iso, *superseded_ids],
                    )
                self._set_dossier_dirty_conn(conn, dirty=True)
                conn.commit()
                logger.info(
                    f"Saved new unique fact [ID: {row_id}, cat={norm_category}, slot={norm_slot}]: '{clean_fact}'"
                    + (f" (superseded={superseded_ids})" if superseded_ids else "")
                )
        except Exception as e:
            logger.error(f"Error saving fact to SQLite: {e}")
            return -1

        # 5. Update LanceDB (remove superseded IDs, insert new vector)
        if superseded_ids:
            self._delete_ids_from_lance(superseded_ids)
        try:
            embed_model, table, _ = _get_embedding_engine()
            if embed_model and table:
                with _LANCE_LOCK:
                    raw_v = list(embed_model.embed([clean_fact]))[0]
                    vec = _normalize_l2(raw_v.tolist() if hasattr(raw_v, "tolist") else raw_v)
                    table.add([{"id": str(row_id), "text": clean_fact, "vector": vec}])
            _maybe_cleanup_lance_tables()
        except Exception as e:
            logger.warning(f"LanceDB insert error: {e}")

        self._invalidate_bm25_index()
        return row_id

    def _invalidate_bm25_index(self) -> None:
        """Сбрасывает кэшированный BM25 индекс для ленивого перестроения."""
        with self._bm25_lock:
            self._bm25_index = None
            self._bm25_doc_ids = []

    def _get_or_build_bm25_index(self):
        """Потокобезопасно возвращает ленивый BM25Index по всем активным фактам."""
        with self._bm25_lock:
            if self._bm25_index is not None:
                return self._bm25_index, self._bm25_doc_ids
            from services.hybrid_search import BM25Index

            idx = BM25Index()
            doc_ids: List[int] = []
            texts: List[str] = []
            try:
                with self._get_connection() as conn:
                    rows = conn.execute(
                        "SELECT id, fact FROM user_memory "
                        "WHERE COALESCE(status, 'active') = 'active' ORDER BY id ASC;"
                    ).fetchall()
                for r in rows:
                    if r["fact"] and str(r["fact"]).strip():
                        doc_ids.append(int(r["id"]))
                        texts.append(str(r["fact"]).strip())
            except Exception as e:
                logger.warning(f"[MemoryDB] Ошибка чтения фактов для BM25: {e}")
            idx.index(texts)
            self._bm25_index = idx
            self._bm25_doc_ids = doc_ids
            return self._bm25_index, self._bm25_doc_ids

    @staticmethod
    def _is_recent_fact(updated_at: Optional[str], created_at: Optional[str], days: int = 7) -> bool:
        """Проверяет, является ли факт свежим (моложе `days` дней)."""
        now = datetime.now()
        for raw, fmt in ((updated_at, None), (created_at, "%d.%m.%Y")):
            if not raw:
                continue
            try:
                dt = datetime.fromisoformat(str(raw).strip()) if fmt is None else datetime.strptime(str(raw).strip(), fmt)
                if (now - dt).total_seconds() <= days * 86400:
                    return True
            except Exception:
                continue
        return False

    def get_active_facts_for_consolidation(self, limit: int = 30) -> List[Dict[str, Any]]:
        """Возвращает активные факты (свежие сверху) для фоновой консолидации портрета."""
        try:
            with self._get_connection() as conn:
                rows = conn.execute(
                    "SELECT id, fact, category, slot_key, updated_at, created_at "
                    "FROM user_memory WHERE COALESCE(status, 'active') = 'active' "
                    "ORDER BY COALESCE(updated_at, created_at) DESC, id DESC LIMIT ?;",
                    (max(1, int(limit)),),
                ).fetchall()
                return [
                    {
                        "id": int(r["id"]),
                        "fact": r["fact"],
                        "category": r["category"] or "general",
                        "slot_key": r["slot_key"],
                        "updated_at": r["updated_at"] or r["created_at"],
                    }
                    for r in rows
                    if r["fact"]
                ]
        except Exception as e:
            logger.error(f"[MemoryDB] Ошибка выборки фактов для консолидации: {e}")
            return []

    def search_relevant_facts(
        self,
        query: str,
        top_k: int = 5,
        max_distance: float = 0.64,
        use_hybrid: bool = True,
    ) -> List[str]:
        """
        Возвращает релевантные и активные (status='active') факты.
        При use_hybrid=True объединяет LanceDB (cosine <= max_distance) и BM25Index
        через Weighted Normalized RRF (k=60, w_dense=0.6, w_bm25=0.4) с бонусом свежести +0.08.
        """
        if not query or not query.strip():
            return []

        dense_ranks: Dict[int, int] = {}
        best_dist = 1.0
        try:
            embed_model, table, _ = _get_embedding_engine()
            if embed_model and table:
                with _LANCE_LOCK:
                    raw_v = list(embed_model.embed([query.strip()]))[0]
                    query_vec = _normalize_l2(raw_v.tolist() if hasattr(raw_v, "tolist") else raw_v)
                    res = table.search(query_vec).metric("cosine").limit(max(top_k * 3, 15)).to_list()
                valid_res = [r for r in res if r.get("id") != "init_id"]
                best_dist = min((float(r.get("_distance", 1.0)) for r in valid_res), default=1.0)
                dense_candidates = [
                    r for r in valid_res
                    if float(r.get("_distance", 1.0)) <= max_distance and str(r.get("id", "")).isdigit()
                ]
                dense_candidates.sort(key=lambda r: float(r.get("_distance", 1.0)))
                for rank, r in enumerate(dense_candidates, start=1):
                    dense_ranks[int(str(r["id"]))] = rank
            elif not use_hybrid:
                logger.warning(
                    f"[MemoryDB] Движок памяти недоступен для поиска: embed_model={bool(embed_model)}, table={bool(table)}"
                )
        except Exception as e:
            logger.warning(f"Search error in LanceDB: {e}")

        bm25_ranks: Dict[int, int] = {}
        if use_hybrid:
            try:
                from services.hybrid_search import is_conversational_query
                bm25_idx, doc_ids = self._get_or_build_bm25_index()
                if is_conversational_query(query, bm25_index=bm25_idx):
                    return []
                bm25_hits = bm25_idx.search(query, top_k=max(top_k * 3, 15))
                for rank, (doc_idx, sc) in enumerate(bm25_hits, start=1):
                    if sc > 0.0 and 0 <= doc_idx < len(doc_ids):
                        bm25_ranks[doc_ids[doc_idx]] = rank
            except Exception as e_bm25:
                logger.debug(f"[MemoryDB] BM25 search skipped: {e_bm25}")

        candidate_ids = list(set(dense_ranks.keys()) | set(bm25_ranks.keys()))
        if not candidate_ids:
            logger.info(
                f"[MemoryDB] Поиск: найдено 0 факт(ов), best_dist={best_dist:.3f} (порог {max_distance}) по запросу «{query[:40]}...»"
            )
            return []

        # Пост-фильтрация по SQLite status='active' (гарантия против рассинхрона LanceDB)
        active_rows: Dict[int, Dict[str, Any]] = {}
        try:
            with self._get_connection() as conn:
                placeholders = ",".join("?" for _ in candidate_ids)
                rows = conn.execute(
                    f"SELECT id, fact, updated_at, created_at FROM user_memory "
                    f"WHERE id IN ({placeholders}) AND COALESCE(status, 'active') = 'active';",
                    candidate_ids,
                ).fetchall()
                for row in rows:
                    active_rows[int(row["id"])] = {
                        "fact": row["fact"],
                        "updated_at": row["updated_at"],
                        "created_at": row["created_at"],
                    }
        except Exception as e_sql:
            logger.warning(f"[MemoryDB] Ошибка SQLite пост-фильтрации: {e_sql}")
            return []

        if not active_rows:
            logger.info(
                f"[MemoryDB] Поиск: найдено 0 активных факт(ов), best_dist={best_dist:.3f} (порог {max_distance}) по запросу «{query[:40]}...»"
            )
            return []

        if not use_hybrid:
            ordered = sorted(
                active_rows.keys(),
                key=lambda fid: dense_ranks.get(fid, 10**9),
            )
            relevant = [active_rows[fid]["fact"] for fid in ordered[:top_k]]
        else:
            rrf_k = 60.0
            w_dense = 0.6
            w_bm25 = 0.4
            norm_factor = rrf_k + 1.0
            scored: List[Tuple[float, int, str]] = []
            for fid, info in active_rows.items():
                r_d = dense_ranks.get(fid)
                r_b = bm25_ranks.get(fid)
                rrf_score = (
                    (w_dense / (rrf_k + r_d) if r_d is not None else 0.0)
                    + (w_bm25 / (rrf_k + r_b) if r_b is not None else 0.0)
                ) * norm_factor
                if self._is_recent_fact(info.get("updated_at"), info.get("created_at"), days=7):
                    rrf_score += 0.08
                scored.append((rrf_score, -fid, info["fact"]))
            scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
            relevant = [item[2] for item in scored[:top_k]]

        logger.info(
            f"[MemoryDB] Поиск (hybrid={use_hybrid}): найдено {len(relevant)} факт(ов), "
            f"best_dist={best_dist:.3f}, bm25_hits={len(bm25_ranks)} по запросу «{query[:40]}...»"
        )
        return relevant

    def get_all_facts(self) -> List[Dict[str, Any]]:
        try:
            with self._get_connection() as conn:
                cursor = conn.execute(
                    "SELECT id, fact, created_at, category, slot_key, updated_at, confidence "
                    "FROM user_memory WHERE COALESCE(status, 'active') = 'active' ORDER BY id ASC;"
                )
                return [
                    {
                        "id": r["id"],
                        "fact": r["fact"],
                        "date": r["created_at"],
                        "category": r["category"] or "general",
                        "slot_key": r["slot_key"],
                        "updated_at": r["updated_at"],
                        "confidence": r["confidence"] if r["confidence"] is not None else 1.0,
                    }
                    for r in cursor.fetchall()
                    if r["fact"]
                ]
        except Exception as e:
            logger.error(f"Error fetching facts: {e}")
            return []

    def get_all_records(self) -> List[Dict[str, Any]]:
        return self.get_all_facts()

    def get_all_memories_formatted(self) -> str:
        """
        Форматирование вывода списка активных фактов строго от 1 по порядку
        без вывода технических ID базы.
        """
        try:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT id, fact FROM user_memory WHERE COALESCE(status, 'active') = 'active' ORDER BY id ASC;"
                )
                rows = cursor.fetchall()
                lines = [f"{idx}. {row['fact']}" for idx, row in enumerate(rows, start=1)]
                return "\n".join(lines) if lines else "Я пока ничего о вас не знаю."
        except Exception as e:
            logger.error(f"Error fetching formatted memories: {e}")
            return "Я пока ничего о вас не знаю."

    def delete_fact_by_number(self, n: int | str) -> str:
        """
        Детерминированное удаление активного факта по порядковому номеру через OFFSET
        с fallback-поиском по id.
        """
        try:
            n_int = int(n)
        except (ValueError, TypeError):
            return f"Факт под номером {n} не найден."

        try:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                row = None

                # 1. Сначала ищем активную запись по порядковому номеру (OFFSET N-1)
                if n_int >= 1:
                    cursor.execute(
                        "SELECT id, fact FROM user_memory WHERE COALESCE(status, 'active') = 'active' "
                        "ORDER BY id ASC LIMIT 1 OFFSET ?",
                        (n_int - 1,)
                    )
                    row = cursor.fetchone()

                # 2. Если запись по смещению не найдена, пробуем прямой поиск по id (fallback)
                if not row:
                    cursor.execute(
                        "SELECT id, fact FROM user_memory WHERE id = ? AND COALESCE(status, 'active') = 'active'",
                        (n_int,)
                    )
                    row = cursor.fetchone()

                if row:
                    target_id = row["id"]
                    deleted_fact = row["fact"]
                    self.delete_fact_by_id(target_id)
                    return f"Забыла: «{deleted_fact}»."
                else:
                    return f"Факт под номером {n} не найден."
        except Exception as e:
            logger.error(f"Error deleting fact by number {n}: {e}")
            return f"Факт под номером {n} не найден."

    def delete_fact_by_id(self, fact_id: int) -> bool:
        deleted = False
        try:
            with self._get_connection() as conn:
                cursor = conn.execute("DELETE FROM user_memory WHERE id = ?;", (fact_id,))
                deleted = cursor.rowcount > 0
                if deleted:
                    self._set_dossier_dirty_conn(conn, dirty=True)
                conn.commit()
        except Exception as e:
            logger.error(f"Error deleting fact #{fact_id}: {e}")

        self._delete_ids_from_lance([fact_id])
        if deleted:
            self._invalidate_bm25_index()
        return deleted

    def delete_fact(self, fact_id: int) -> bool:
        return self.delete_fact_by_id(fact_id)

    def delete_facts_smart(self, raw_query: str) -> List[str]:
        """
        Умный поиск и удаление фактов:
        1. Очистка речевых связок («о том, что», «что», «про», «что я», «удали из памяти»)
           и нормализация буквы 'ё' -> 'е'.
        2. Точный поиск по подстроке в SQLite (с нормализацией 'ё' -> 'е' и регистра).
        3. Если по подстроке ничего не найдено — семантический фоллбэк через
           LanceDB search_relevant_facts(clean_kw, max_distance=0.45).
        4. Удаление найденных совпадений из SQLite и LanceDB.
        Возвращает список исходных текстов удаленных фактов.
        """
        clean_kw = clean_forget_query(raw_query)
        if not clean_kw:
            return []

        all_facts = self.get_all_facts()
        if not all_facts:
            return []

        clean_kw_norm = clean_kw.lower().replace("ё", "е")

        # 1. Поиск по точной подстроке (с нормализацией регистра и буквы 'ё')
        matched_facts: List[Dict[str, Any]] = []
        for ef in all_facts:
            f_norm = ef["fact"].lower().replace("ё", "е")
            if clean_kw_norm in f_norm:
                matched_facts.append(ef)

        # 2. Семантический фоллбэк, если по подстроке совпадений не обнаружено
        if not matched_facts:
            semantic_texts = self.search_relevant_facts(clean_kw, top_k=5, max_distance=0.45)
            if semantic_texts:
                semantic_set = set(semantic_texts)
                for ef in all_facts:
                    if ef["fact"] in semantic_set:
                        matched_facts.append(ef)

        # 3. Удаление найденных записей из SQLite и LanceDB
        deleted_texts: List[str] = []
        for ef in matched_facts:
            f_id = ef["id"]
            txt = ef["fact"]
            if self.delete_fact_by_id(f_id):
                deleted_texts.append(txt)

        if deleted_texts:
            _maybe_cleanup_lance_tables()

        return deleted_texts

    def delete_fact_by_keyword(self, keyword: str) -> int:
        deleted = self.delete_facts_smart(keyword)
        return len(deleted)

    def clear_all(self) -> bool:
        try:
            with self._get_connection() as conn:
                conn.execute("DELETE FROM user_memory;")
                conn.execute("DELETE FROM user_dossier;")
                try:
                    conn.execute("DELETE FROM sqlite_sequence WHERE name = 'user_memory';")
                except Exception:
                    pass
                conn.commit()

            _, table, _ = _get_embedding_engine()
            if table:
                with _LANCE_LOCK:
                    table.delete("id != 'init_id'")
            _maybe_cleanup_lance_tables()
            self._invalidate_bm25_index()
            return True
        except Exception as e:
            logger.error(f"Error clearing memory: {e}")
            return False

    def clear_all_facts(self) -> bool:
        return self.clear_all()

    def add_reminder(self, text: str, remind_at_iso: str) -> int:
        """Добавляет напоминание в очередь планировщика (идемпотентно в окне ±60 сек)."""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        clean_text = text.strip()
        clean_remind_at = remind_at_iso.strip()
        try:
            with self._get_connection() as conn:
                existing = conn.execute(
                    "SELECT id FROM reminders "
                    "WHERE status = 'pending' AND text = ? "
                    "AND ABS((julianday(remind_at) - julianday(?)) * 86400.0) <= 60 "
                    "ORDER BY id DESC LIMIT 1;",
                    (clean_text, clean_remind_at)
                ).fetchone()
                if existing is not None:
                    existing_id = int(existing["id"])
                    logger.info(f"[Reminder] Дубль отклонён (идемпотентность), возвращён существующий id={existing_id}")
                    return existing_id
                cursor = conn.execute(
                    "INSERT INTO reminders (text, remind_at, status, created_at) VALUES (?, ?, 'pending', ?);",
                    (clean_text, clean_remind_at, now_str)
                )
                conn.commit()
                r_id = cursor.lastrowid
                logger.info(f"[Reminder] Записано в SQLite: id={r_id}, remind_at={clean_remind_at}")
                return r_id
        except Exception as e:
            logger.error(f"Error adding reminder: {e}")
            return -1

    def get_due_reminders(self) -> List[Dict[str, Any]]:
        """Возвращает список напоминаний, срок которых наступил."""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            with self._get_connection() as conn:
                cursor = conn.execute(
                    "SELECT id, text, remind_at FROM reminders WHERE status = 'pending' AND remind_at <= ? ORDER BY remind_at ASC;",
                    (now_str,)
                )
                rows = cursor.fetchall()
                return [{"id": r["id"], "text": r["text"], "remind_at": r["remind_at"]} for r in rows]
        except Exception as e:
            logger.error(f"Error getting due reminders: {e}")
            return []

    def mark_reminder_done(self, reminder_id: int) -> bool:
        """Помечает напоминание как выполненное."""
        try:
            with self._get_connection() as conn:
                cursor = conn.execute("UPDATE reminders SET status = 'done' WHERE id = ?;", (reminder_id,))
                conn.commit()
                return cursor.rowcount > 0
        except Exception as e:
            logger.error(f"Error marking reminder done #{reminder_id}: {e}")
            return False

    def delete_reminder(self, reminder_id: int) -> bool:
        """Удаляет напоминание по идентификатору."""
        try:
            with self._get_connection() as conn:
                cursor = conn.execute("DELETE FROM reminders WHERE id = ?;", (reminder_id,))
                conn.commit()
                return cursor.rowcount > 0
        except Exception as e:
            logger.error(f"Error deleting reminder #{reminder_id}: {e}")
            return False

    def get_all_reminders(self, limit: int = 20, include_done: bool = True) -> List[Dict[str, Any]]:
        """Возвращает последние напоминания."""
        try:
            with self._get_connection() as conn:
                if include_done:
                    cursor = conn.execute(
                        "SELECT id, text, remind_at, status, created_at FROM reminders ORDER BY id DESC LIMIT ?;",
                        (limit,)
                    )
                else:
                    cursor = conn.execute(
                        "SELECT id, text, remind_at, status, created_at FROM reminders WHERE status = 'pending' ORDER BY id DESC LIMIT ?;",
                        (limit,)
                    )
                return [{"id": r["id"], "text": r["text"], "remind_at": r["remind_at"], "status": r["status"]} for r in cursor.fetchall()]
        except Exception as e:
            logger.error(f"Error getting all reminders: {e}")
            return []

memory_db = MemoryDB()

# Автоматическая оптимизация таблиц памяти при штатном завершении процесса
try:
    atexit.register(memory_db.close)
except Exception:
    pass

def optimize_tables(db: Optional[MemoryDB] = None):
    """Выполняет оптимизацию таблиц для указанного или глобального экземпляра MemoryDB."""
    active_db = db or memory_db
    active_db.optimize_tables()

def get_all_memories_formatted(db: Optional[MemoryDB] = None) -> str:
    active_db = db or memory_db
    return active_db.get_all_memories_formatted()

def delete_fact_by_number(n: int | str, db: Optional[MemoryDB] = None) -> str:
    active_db = db or memory_db
    return active_db.delete_fact_by_number(n)

def handle_memory_command(text: str, db: Optional[MemoryDB] = None) -> Tuple[bool, Optional[str]]:
    if not text:
        return False, None
    active_db = db or memory_db
    cleaned = text.strip()

    if _VIEW_REGEX.match(cleaned):
        return True, active_db.get_all_memories_formatted()

    if _CLEAR_REGEX.match(cleaned):
        active_db.clear_all()
        return True, "Очистила всю память о тебе."

    id_match = _DELETE_ID_REGEX.match(cleaned)
    if id_match:
        n = id_match.group(1)
        reply = active_db.delete_fact_by_number(n)
        return True, reply

    kw_match = _DELETE_KEYWORD_REGEX.match(cleaned)
    if kw_match:
        raw_kw = kw_match.group(1).strip()
        if (
            _NON_MEMORY_DELETE_TARGET_RE.search(raw_kw)
            and not _EXPLICIT_MEMORY_TARGET_RE.search(cleaned)
        ):
            return False, None
        if not any(raw_kw.lower().startswith(t) for t in SAVE_TRIGGERS):
            clean_kw = clean_forget_query(raw_kw)
            if (
                clean_kw
                and _ANAPHORA_ONLY_DELETE_RE.match(clean_kw.strip())
                and not _EXPLICIT_MEMORY_TARGET_RE.search(cleaned)
            ):
                return False, None
            if not clean_kw:
                return True, "Пожалуйста, укажите, какой именно факт нужно забыть."
            deleted_facts = active_db.delete_facts_smart(raw_kw)
            if deleted_facts:
                if len(deleted_facts) == 1:
                    return True, f"Забыла: «{deleted_facts[0]}»."
                fact_list = "\n".join(f"• {f}" for f in deleted_facts)
                return True, f"Удалила из памяти {len(deleted_facts)} факт(ов):\n{fact_list}"
            return True, f"Не нашла в памяти записей, связанных с «{clean_kw}»."

    is_save, fact_text = parse_memory_trigger(cleaned)
    if is_save:
        if fact_text and fact_text.strip():
            clean_content = re.sub(r"^[\s.]+|[\s.]+$", "", fact_text)
            if not clean_content:
                return True, "Пожалуйста, укажите факт. Например: «Запомни, меня зовут...»"
            row_id = active_db.add_fact(clean_content)
            if row_id == -1:
                return True, "Этот факт уже есть в моей памяти. Дубликат не сохранен."
            return True, "Записала в долговременную память. Буду учитывать в ответах."
        return True, "Пожалуйста, укажите факт. Например: «Запомни, меня зовут...»"

    return False, None

# Фоновый прогрев FastEmbed и LanceDB при запуске (устраняет микрофриз первого сообщения)
import threading

def _is_memory_engine_warmed() -> bool:
    """Проверяет, инициализированы ли уже эмбеддинги и таблицы LanceDB."""
    with _EMBED_INIT_LOCK:
        engine_ready = (
            _EMBED_MODEL is not None
            and _LANCE_TABLE is not None
            and _RP_LANCE_TABLE is not None
        )
    if not engine_ready:
        return False
    db = globals().get("memory_db")
    if db is not None and not getattr(db, "_sync_checked", False):
        return False
    return True


def warmup_memory_engine(delay: float = 6.0, on_finished=None):
    """
    Централизованный фоновый прогрев FastEmbed и LanceDB с отсрочкой (Deferred Warmup),
    чтобы исключить конкуренцию за CPU и шину памяти во время загрузки весов LLM.
    Идемпотентен: если подсистема уже лениво инициализирована до срабатывания таймера,
    пропускает повторную работу и переводит статус в READY через on_finished.
    """
    def _run():
        try:
            if delay > 0:
                time.sleep(delay)
            if _is_memory_engine_warmed():
                return
            try:
                _get_embedding_engine()
                db = globals().get("memory_db")
                if db is not None and not getattr(db, "_sync_checked", False):
                    db._sync_checked = True
                    db.sync_and_reindex_facts()
            except Exception as e:
                logger.debug(f"Async warmup exception: {e}")
        finally:
            if callable(on_finished):
                try:
                    on_finished()
                except Exception as cb_err:
                    logger.debug(f"warmup_memory_engine callback error: {cb_err}")

    threading.Thread(target=_run, daemon=True, name="FastEmbedWarmup").start()
