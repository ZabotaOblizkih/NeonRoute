"""
Tavern / Chub Character Card Parser for NeonRoute
Supports TavernCard V1, TavernCard V2 (chara_card_v2), and Chub.ai JSON card formats.
Extracts persona data, greetings, examples, and formats roleplay system prompts.
"""

import json
import re
import threading
import uuid
import base64
import logging
from dataclasses import dataclass, field, asdict, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, Optional, Tuple, Union, List
from config import CHARACTERS_DIR, DATA_DIR

logger = logging.getLogger("NeonRoute.TavernParser")
CHARACTERS_TOMBSTONES_FILE = DATA_DIR / "characters_sync_tombstones.json"
_CHARACTER_SYNC_LOCK = threading.RLock()



# Facade Re-export (Zero-Breaking-Changes)
from services.tavern_models import LoreEntry, CharacterCard

def detect_card_archetype(card_data: dict) -> dict:
    """
    Определяет архетип карточки по явным флагам или эвристическому анализу полей.
    Возвращает словарь булевых признаков.
    """
    if not isinstance(card_data, dict):
        card_data = {}

    inner = card_data.get("data") if isinstance(card_data.get("data"), dict) else {}

    # 1. Сначала проверяем явные флаги автора (если есть)
    explicit_sys = card_data.get("is_system") is True or inner.get("is_system") is True
    explicit_dm = card_data.get("is_dm") is True or inner.get("is_dm") is True
    explicit_detective = card_data.get("is_detective") is True or inner.get("is_detective") is True
    explicit_horror = card_data.get("is_horror") is True or inner.get("is_horror") is True
    explicit_dating = card_data.get("is_dating") is True or inner.get("is_dating") is True
    explicit_cyoa = card_data.get("is_cyoa") is True or inner.get("is_cyoa") is True
    explicit_scen = (card_data.get("is_scenario") is True or card_data.get("is_survival") is True or
                     inner.get("is_scenario") is True or inner.get("is_survival") is True)
    explicit_grp = (card_data.get("is_group") is True or card_data.get("group_only") is True or
                    inner.get("is_group") is True or inner.get("group_only") is True)

    # 2. Если ни один флаг не выставлен, запускаем контекстный классификатор
    has_explicit = any([
        explicit_sys, explicit_dm, explicit_detective, explicit_horror,
        explicit_dating, explicit_cyoa, explicit_scen, explicit_grp
    ])

    if not has_explicit:
        name = str(card_data.get("name") or inner.get("name") or "").lower()
        tags_raw = card_data.get("tags") or inner.get("tags") or []
        if isinstance(tags_raw, list):
            tags = [str(t).lower() for t in tags_raw]
        elif isinstance(tags_raw, str):
            tags = [t.lower().strip() for t in tags_raw.split(",")]
        else:
            tags = []
        scenario = str(card_data.get("scenario") or inner.get("scenario") or "").lower()
        desc = str(card_data.get("description") or inner.get("description") or "").lower()
        corpus = f"{name} {' '.join(tags)} {scenario[:500]} {desc[:500]}"

        # Приоритет 1: Система / ЛитРПГ / Исекай
        if any(w in corpus for w in ["isekai", "litrpg", "rpg", "система", "stats", "мудрец", "окно статуса"]):
            explicit_sys = True
        # Приоритет 2: DM / Гейммастер / Настолка
        elif any(w in corpus for w in ["мастер подземелий", "гейммастер", "dungeon master", "d&d", "dnd", "гм"]):
            explicit_dm = True
        # Приоритет 3: Детектив / Расследование
        elif any(w in corpus for w in ["детектив", "лестрейд", "расследование", "улики", "подозреваемый", "допрос", "mystery", "noir"]):
            explicit_detective = True
        # Приоритет 4: Хоррор / Психологический ужас / Зона
        elif any(w in corpus for w in ["хоррор", "нечто", "horror", "рассудок", "безумие", "монстр"]):
            explicit_horror = True
        # Приоритет 5: Выживание / Сценарий открытого мира
        elif any(w in corpus for w in ["зона отчуждения", "выживание", "сталкер", "апокалипсис", "радиация"]):
            explicit_scen = True
        # Приоритет 6: Группа / Отряд
        elif any(w in corpus for w in ["отряд", "группа", "наёмниц", "спутники", "party", "girls"]):
            explicit_grp = True
        # Приоритет 7: Интерактивная новелла (CYOA)
        elif any(w in corpus for w in ["cyoa", "новелла", "выбор пути", "ветвление"]):
            explicit_cyoa = True

    # is_environment активен, если это бесплотный мир, сценарий, система или DM
    is_environment = explicit_sys or explicit_dm or explicit_scen or explicit_horror

    return {
        "is_system": explicit_sys,
        "is_dm": explicit_dm,
        "is_detective": explicit_detective,
        "is_horror": explicit_horror,
        "is_dating": explicit_dating,
        "is_cyoa": explicit_cyoa,
        "is_scenario": explicit_scen,
        "is_group": explicit_grp,
        "is_environment": is_environment,
    }

__all__ = [
    "TavernParser",
    "LoreEntry",
    "CharacterCard",
    "detect_card_archetype",
]


class TavernParser:
    detect_card_archetype = staticmethod(detect_card_archetype)
    """Parses Tavern and Chub.ai character JSON cards."""

    @staticmethod
    def extract_lore_entries(data: dict) -> list[LoreEntry]:
        """
        Унифицированно извлекает статьи из character_book.entries, world_info.entries или корневого entries
        (поддерживая как list, так и dict.values()). Фильтрует пустые записи, заполняет keys, content, comment, enabled, constant.
        """
        if not isinstance(data, dict):
            return []

        target = data
        if isinstance(target.get("data"), dict):
            target = target["data"]
        if isinstance(target.get("character"), dict):
            target = target["character"]
        elif isinstance(target.get("definition"), dict):
            target = target["definition"]

        candidate_dicts = [target]
        if isinstance(data.get("data"), dict):
            candidate_dicts.append(data["data"])
        if isinstance(data.get("character"), dict):
            candidate_dicts.append(data["character"])
        if isinstance(data.get("definition"), dict):
            candidate_dicts.append(data["definition"])
        candidate_dicts.append(data)

        cb = None
        for d in candidate_dicts:
            if not isinstance(d, dict):
                continue
            for k in ("character_book", "lorebook", "world_info"):
                container = d.get(k)
                if isinstance(container, dict) and "entries" in container:
                    cb = container
                    break
            if cb:
                break
            if "entries" in d and isinstance(d["entries"], (dict, list)):
                cb = d
                break

        if not cb:
            return []

        raw_entries = cb.get("entries")
        if not raw_entries:
            return []

        if isinstance(raw_entries, dict):
            items = list(raw_entries.values())
        elif isinstance(raw_entries, list):
            items = raw_entries
        else:
            return []

        entries: list[LoreEntry] = []
        for item in items:
            if not isinstance(item, dict):
                continue

            raw_keys = item.get("keys") or item.get("key") or []
            if isinstance(raw_keys, list):
                keys = [str(k).strip() for k in raw_keys if str(k).strip()]
            elif isinstance(raw_keys, str):
                keys = [k.strip() for k in raw_keys.split(",") if k.strip()]
            else:
                keys = []

            content = str(item.get("content") or item.get("text") or "").strip()
            comment = str(item.get("comment") or item.get("name") or "").strip()
            enabled = bool(item.get("enabled", True))
            constant = bool(item.get("constant", False) or item.get("always_active", False))

            if not content:
                continue

            entries.append(LoreEntry(
                keys=keys,
                content=content,
                comment=comment,
                enabled=enabled,
                constant=constant,
                raw=item
            ))

        return entries

    @staticmethod
    def extract_physical_dna_regex(text: str) -> str:
        if not text:
            return ""
        patterns = [
            r'\[(?:Appearance|Face|Eyes|Hair|Body|Build)\s*[:=]\s*([^\]]+)\]',
            r'(?:Appearance|Looks)\s*\(([^)]+)\)'
        ]
        clothing_stop = {"armor", "plate", "dress", "cloak", "robe", "boots", "skirt", "suit", "jacket", "доспех", "броня", "платье", "плащ"}
        tokens = []
        for p in patterns:
            for m in re.finditer(p, text, re.IGNORECASE):
                for t in m.group(1).replace('"', '').replace("'", "").split(','):
                    c = t.strip()
                    if c and not any(s in c.lower() for s in clothing_stop):
                        tokens.append(c)
        seen, clean = set(), []
        for t in tokens:
            if t.lower() not in seen:
                seen.add(t.lower())
                clean.append(t)
        return ", ".join(clean)

    @staticmethod
    def extract_scenery_dna_regex(text: str) -> str:
        if not text:
            return ""
        # Поиск явных тегов локации [Location: ...] или Setting (...)
        patterns = [
            r'\[(?:Location|Setting|Environment|Place|Scene)\s*[:=]\s*([^\]]+)\]',
            r'(?:Setting|Location)\s*\(([^)]+)\)'
        ]
        # Стоп-слова времени суток и освещения (они должны определяться световым слоем, а не фоном)
        lighting_time_stops = {
            "night", "day", "dark", "bright", "sunset", "sunrise", "noon", "morning", "evening",
            "midnight", "dim", "light", "lighting", "shadow", "ночь", "день", "утро", "вечер", "свет", "тьма"
        }
        tokens = []
        for p in patterns:
            for m in re.finditer(p, text, re.IGNORECASE):
                for t in m.group(1).replace('"', '').replace("'", "").split(','):
                    c = t.strip()
                    if c and not any(s in c.lower() for s in lighting_time_stops):
                        tokens.append(c)
        seen, clean = set(), []
        for t in tokens:
            if t.lower() not in seen:
                seen.add(t.lower())
                clean.append(t)
        return ", ".join(clean)

    @classmethod
    def parse_json_file(cls, filepath: Union[str, Path]) -> Optional[CharacterCard]:
        filepath = Path(filepath)
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                data = json.load(f)
            return cls.parse_dict(data, source_path=str(filepath.resolve()))
        except Exception as e:
            logger.error(f"[TavernParser] Ошибка парсинга JSON '{filepath}': {e}")
            return None

    @classmethod
    def parse_image_file(cls, filepath: Union[str, Path]) -> Optional[CharacterCard]:
        filepath = Path(filepath)
        try:
            from PIL import Image
            with Image.open(filepath) as img:
                meta = getattr(img, "text", {}) or {}
                raw_meta = meta.get("chara") or meta.get("ccv3")
                if not raw_meta and hasattr(img, "info"):
                    raw_meta = img.info.get("chara") or img.info.get("ccv3")
                if not raw_meta:
                    logger.error(f"[TavernParser] Метаданные персонажа ('chara') не найдены в изображении: {filepath.name}")
                    return None
                if isinstance(raw_meta, bytes):
                    raw_meta = raw_meta.decode("utf-8")
                try:
                    decoded_json = base64.b64decode(raw_meta).decode("utf-8")
                    data = json.loads(decoded_json)
                except Exception:
                    data = json.loads(raw_meta)
            avatar_path = str(filepath.resolve())
            return cls.parse_dict(data, avatar_path=avatar_path, source_path=str(filepath.resolve()))
        except Exception as e:
            logger.error(f"[TavernParser] Ошибка чтения изображения карточки персонажа '{filepath}': {e}")
            return None

    @classmethod
    def parse_file(cls, filepath: Union[str, Path]) -> Optional[CharacterCard]:
        filepath = Path(filepath)
        if not filepath.exists():
            logger.error(f"[TavernParser] Файл карточки не найден: {filepath}")
            return None

        resolved_path = str(filepath.resolve())
        logger.info(f"[TavernParser] Чтение карточки персонажа: '{resolved_path}'")
        suffix = filepath.suffix.lower()
        if suffix == ".json":
            return cls.parse_json_file(filepath)
        elif suffix in [".png", ".webp"]:
            return cls.parse_image_file(filepath)
        else:
            logger.warning(f"[TavernParser] Неподдерживаемый формат карточки: {suffix}")
            return None

    @classmethod
    def parse_dict(
        cls,
        data: Dict[str, Any],
        source_path: Optional[Union[str, Path]] = None,
        avatar_path: Optional[Union[str, Path]] = None
    ) -> CharacterCard:
        """Extracts character metadata across V1, V2, Chub, and Pygmalion schemas."""
        src_path = Path(source_path) if source_path else None
        raw_data = data if isinstance(data, dict) else {}

        # 1. Многоуровневый поиск целевого словаря (Каскад):
        # Разворачиваем возможные обёртки Chub / Venus / V2
        target = raw_data
        candidate_dicts = [raw_data]
        if isinstance(target.get("data"), dict):
            target = target["data"]
            candidate_dicts.append(target)
        if isinstance(target.get("character"), dict):
            target = target["character"]
            candidate_dicts.append(target)
        elif isinstance(target.get("definition"), dict):
            target = target["definition"]
            candidate_dicts.append(target)

        # Поддержка вложенного definition внутри character (формат Chub API)
        if isinstance(target.get("definition"), dict) and target["definition"] not in candidate_dicts:
            target = target["definition"]
            candidate_dicts.append(target)

        # Вспомогательный поиск с фоллбэком на промежуточные узлы и корень raw_data
        def get_field(*keys, default=""):
            for key in keys:
                # Сначала ищем в распакованном target
                if isinstance(target, dict):
                    val = target.get(key)
                    if val and isinstance(val, str) and val.strip():
                        return val.strip()
                # Проверяем промежуточные словари каскада (от глубоких к корню)
                for d in reversed(candidate_dicts):
                    if isinstance(d, dict):
                        v = d.get(key)
                        if v and isinstance(v, str) and v.strip():
                            return v.strip()
                # Если не нашли, проверяем корень raw_data
                if isinstance(raw_data, dict):
                    val_root = raw_data.get(key)
                    if val_root and isinstance(val_root, str) and val_root.strip():
                        return val_root.strip()
            return default

        def get_list_field(*keys):
            for key in keys:
                if isinstance(target, dict):
                    v = target.get(key)
                    if isinstance(v, list) and v:
                        return list(v)
                for d in reversed(candidate_dicts):
                    if isinstance(d, dict):
                        v = d.get(key)
                        if isinstance(v, list) and v:
                            return list(v)
                if isinstance(raw_data, dict):
                    v = raw_data.get(key)
                    if isinstance(v, list) and v:
                        return list(v)
            return []

        # Companions extraction (data.extensions.neonroute.companions or target.extensions...)
        ext_comps = None
        for d in (target, *reversed(candidate_dicts), raw_data):
            if isinstance(d, dict) and isinstance(d.get("extensions"), dict):
                ext_comps = d.get("extensions", {}).get("neonroute", {}).get("companions")
                if ext_comps:
                    break
        if not ext_comps:
            for d in (target, *reversed(candidate_dicts), raw_data):
                if isinstance(d, dict) and isinstance(d.get("companions"), list) and d.get("companions"):
                    ext_comps = d.get("companions")
                    break
        if not isinstance(ext_comps, list):
            ext_comps = []

        # Group Card Detection
        raw_card_tags = get_list_field("tags")
        tags = [str(t).lower() for t in raw_card_tags]
        group_keywords = {"multiple characters", "duo", "group", "party", "trio", "twins", "группа", "дуэт"}
        is_group = (
            bool(group_keywords.intersection(tags))
            or any(isinstance(d, dict) and (d.get("group_only") is True or d.get("is_group") is True) for d in candidate_dicts)
            or (len(ext_comps) > 1)
        )

        # Standalone World Info / Lorebook Detection
        raw_entries = None
        for d in (target, *reversed(candidate_dicts), raw_data):
            if isinstance(d, dict) and "entries" in d:
                raw_entries = d.get("entries")
                break
        has_entries = isinstance(raw_entries, (dict, list)) and len(raw_entries) > 0
        has_char_identity = bool(
            get_field("first_mes", "greeting", "first_message", "char_greeting") or
            get_field("personality", "char_persona", "persona")
        )
        is_lorebook = has_entries and not has_char_identity

        if not is_lorebook and src_path:
            p_lower = src_path.stem.lower()
            if ("world_info" in p_lower or "lorebook" in p_lower) and (has_entries or not has_char_identity):
                is_lorebook = True

        if is_lorebook:
            is_group = False

        # Asset Parsing (CCv3 & Expression Packs)
        backgrounds = []
        expressions = {}
        assets = get_list_field("assets")
        for asset in assets:
            if isinstance(asset, dict):
                a_type = str(asset.get("type", "")).lower()
                a_uri = asset.get("uri") or asset.get("path")
                a_name = str(asset.get("name", "")).lower()
                if a_type in ("background", "scene", "bg") and a_uri:
                    backgrounds.append(str(a_uri))
                elif a_type in ("emotion", "expression", "sprite") and a_uri:
                    expressions[a_name] = str(a_uri)

        # Also check Chub alt_expressions
        alt_expr = None
        for d in (target, *reversed(candidate_dicts), raw_data):
            if isinstance(d, dict) and isinstance(d.get("alt_expressions"), dict):
                alt_expr = d.get("alt_expressions")
                break
        if isinstance(alt_expr, dict):
            for expr_name, expr_url in alt_expr.items():
                if expr_name not in expressions:
                    expressions[str(expr_name).lower()] = str(expr_url)

        # Имя персонажа
        raw_name = get_field("name", "char_name")
        if raw_name:
            name = raw_name
        elif src_path and src_path.stem.lower() not in ("exported", "character_exported", "card", "exported.json", "character"):
            name = src_path.stem.replace("_", " ").title()
        else:
            name = "Персонаж"

        # Извлечение основных атрибутов через get_field с алиасами (макросы {{char}}, {{user}}, <START> не модифицируются)
        description = get_field("description", "char_persona", "persona")
        personality = get_field("personality", "char_persona", "persona")
        scenario = get_field("scenario", "world_scenario", "situation", "context")

        # Эвристическая детекция архетипов (Задача 1)
        archetypes = detect_card_archetype({
            "name": name,
            "tags": tags,
            "scenario": scenario,
            "description": description,
            "is_system": any(isinstance(d, dict) and d.get("is_system") is True for d in candidate_dicts),
            "is_dm": any(isinstance(d, dict) and d.get("is_dm") is True for d in candidate_dicts),
            "is_detective": any(isinstance(d, dict) and d.get("is_detective") is True for d in candidate_dicts),
            "is_horror": any(isinstance(d, dict) and d.get("is_horror") is True for d in candidate_dicts),
            "is_dating": any(isinstance(d, dict) and d.get("is_dating") is True for d in candidate_dicts),
            "is_cyoa": any(isinstance(d, dict) and d.get("is_cyoa") is True for d in candidate_dicts),
            "is_scenario": any(isinstance(d, dict) and (d.get("is_scenario") is True or d.get("is_survival") is True) for d in candidate_dicts),
            "is_group": is_group or any(isinstance(d, dict) and (d.get("is_group") is True or d.get("group_only") is True) for d in candidate_dicts),
        })

        is_system = archetypes["is_system"]
        is_dm = archetypes["is_dm"]
        is_detective = archetypes["is_detective"]
        is_horror = archetypes["is_horror"]
        is_dating = archetypes["is_dating"]
        is_cyoa = archetypes["is_cyoa"]
        is_scenario = archetypes["is_scenario"]
        is_group = archetypes["is_group"]
        is_environment = archetypes["is_environment"]

        name_lower = str(name).lower()
        tags_set = set(tags)

        # Fallback for dating if not set by detect_card_archetype
        if not any([is_system, is_dm, is_detective, is_horror, is_dating, is_cyoa, is_scenario, is_group]):
            dating_tags = {"dating-sim", "dating sim", "romance", "yandere", "tsundere", "affection", "waifu", "love", "романтика", "дейт-сим"}
            if bool(dating_tags.intersection(tags_set)) or "dating sim" in name_lower or "дейт-сим" in name_lower:
                is_dating = True

        # Reverse Roleplay / Interrogation / Mentorship Detection
        reverse_tags = {"reverse roleplay", "interrogation", "captive", "prisoner", "submissive", "student", "допрос", "пленник", "ученик", "подсудимый"}
        is_reverse_rp = (
            bool(reverse_tags.intersection(tags_set))
            or "interrogation" in name_lower
            or "допрос" in name_lower
            or any(isinstance(d, dict) and d.get("is_reverse_rp") is True for d in candidate_dicts)
        )

        if is_lorebook:
            is_group = False
            is_dm = False
            is_scenario = False
            is_system = False
            is_dating = False
            is_horror = False
            is_cyoa = False
            is_reverse_rp = False
            is_detective = False
            is_environment = True
        first_mes = get_field("first_mes", "greeting", "first_message", "char_greeting", "initial_message")
        mes_example = get_field("mes_example", "example_dialogue", "examples", "mes_examples")
        system_prompt = get_field("system_prompt", "post_history_instructions")
        post_history_instructions = get_field("post_history_instructions")

        # RU локализации
        first_mes_ru = get_field("first_mes_ru")
        description_ru = get_field("description_ru")
        personality_ru = get_field("personality_ru")
        scenario_ru = get_field("scenario_ru")
        mes_example_ru = get_field("mes_example_ru")

        # Заметки
        creator_notes = get_field("creator_notes", "creatorcomment")
        card_tags = list(tags)

        # Альтернативные приветствия
        alternate_greetings = get_list_field("alternate_greetings", "alt_greetings")
        alternate_greetings_ru = get_list_field("alternate_greetings_ru")

        if not first_mes and alternate_greetings:
            first_mes = str(alternate_greetings[0] or "").strip()

        depth_prompt = (
            get_field("depth_prompt")
            or (target.get("extensions") or {}).get("depth_prompt", {}).get("prompt", "")
            or (data.get("extensions") or {}).get("depth_prompt", {}).get("prompt", "")
            or get_field("character_note")
            or ""
        )

        if not avatar_path and src_path:
            parent_dir = src_path.parent
            safe_clean_name = "".join(c for c in name if c.isalnum() or c in (' ', '_', '-')).strip()
            candidate_stems = [
                src_path.stem, name, safe_clean_name,
                f"{safe_clean_name}_avatar", f"{src_path.stem}_avatar"
            ]
            for stem in candidate_stems:
                if not stem:
                    continue
                for ext in [".png", ".jpg", ".jpeg", ".webp", ".PNG", ".JPG", ".JPEG", ".WEBP"]:
                    candidate = parent_dir / f"{stem}{ext}"
                    if candidate.exists() and candidate.is_file():
                        avatar_path = candidate
                        break
                if avatar_path:
                    break

        if not avatar_path:
            avatar_b64 = None
            for d in (target, *reversed(candidate_dicts), raw_data):
                if isinstance(d, dict):
                    b = d.get("avatar") or d.get("image")
                    if b and isinstance(b, str) and len(b) > 100:
                        avatar_b64 = b
                        break
            if avatar_b64 and isinstance(avatar_b64, str) and len(avatar_b64) > 100:
                try:
                    if "," in avatar_b64:
                        avatar_b64 = avatar_b64.split(",", 1)[1]
                    img_data = base64.b64decode(avatar_b64)
                    CHARACTERS_DIR.mkdir(parents=True, exist_ok=True)
                    safe_name = "".join(c for c in name if c.isalnum() or c in (' ', '_', '-')).strip() or "character"
                    extracted_path = CHARACTERS_DIR / f"{safe_name}_avatar.png"
                    with open(extracted_path, "wb") as f_img:
                        f_img.write(img_data)
                    avatar_path = extracted_path
                except Exception as e:
                    logger.warning(f"Could not extract embedded avatar: {e}")

        created_at = (
            get_field("created_at", "create_date")
            or datetime.now().isoformat()
        )

        # Full Ingestion of Embedded Lorebook (character_book / world_info / lorebook)
        entries = cls.extract_lore_entries(data)

        # Сохранение исходной структуры character_book / lorebook
        raw_char_book = None
        for d in (target, *reversed(candidate_dicts), raw_data):
            if isinstance(d, dict):
                for k in ("character_book", "lorebook", "world_info"):
                    b = d.get(k)
                    if isinstance(b, dict) and b:
                        raw_char_book = b
                        break
            if raw_char_book:
                break

        extra_rpg_blocks = []
        rpg_keys = (
            'character_creation', 'core_mechanics', 'system_info', 'rules', 'dm_role',
            'mechanics', 'reputation_system', 'classes', 'races', 'skills', 'archetypes',
            'inventory_system', 'spells', 'threat_levels', 'progression'
        )
        for key in rpg_keys:
            val = None
            for d in (target, *reversed(candidate_dicts), raw_data):
                if isinstance(d, dict) and d.get(key):
                    val = d.get(key)
                    break
            if val and isinstance(val, (dict, list)):
                extra_rpg_blocks.append(f"\n### ПРАВИЛА И МЕХАНИКА [{key.upper()}]:\n" + json.dumps(val, ensure_ascii=False, indent=2))

        rpg_mechanics_str = "\n".join(extra_rpg_blocks).strip() if extra_rpg_blocks else ""
        if extra_rpg_blocks:
            scenario = (scenario or "") + "\n" + "\n".join(extra_rpg_blocks)

        visual_dna = get_field("visual_dna")
        if not visual_dna:
            visual_dna = TavernParser.extract_physical_dna_regex(description)

        scenery_dna = get_field("scenery_dna")
        if not scenery_dna:
            scenery_dna = TavernParser.extract_scenery_dna_regex(scenario or description)

        if is_lorebook and not description:
            entries_cnt = len(entries) if entries else (len(raw_entries) if isinstance(raw_entries, (dict, list)) else 0)
            description = (
                f"Модуль правил и энциклопедия мира (Лорбук).\n"
                f"Содержит {entries_cnt} статей/записей.\n\n"
                f"Подключается к активным диалогам через окно «📜 Правила мира и Лор»."
            )

        resolved_source_path = str(src_path.resolve()) if src_path else (str(source_path) if source_path else None)
        avatar_path_val = str(avatar_path.resolve()) if isinstance(avatar_path, Path) else (str(avatar_path) if avatar_path else None)

        explicit_is_male = None
        for d in (target, raw_data):
            if isinstance(d, dict):
                nr_ext = (d.get("extensions") or {}).get("neonroute")
                if isinstance(nr_ext, dict) and nr_ext.get("is_male") is not None:
                    explicit_is_male = bool(nr_ext.get("is_male"))
                    break
                if d.get("is_male") is not None:
                    explicit_is_male = bool(d.get("is_male"))
                    break

        card = CharacterCard(
            name=name,
            description=description,
            personality=personality,
            scenario=scenario,
            first_mes=first_mes,
            first_mes_ru=first_mes_ru,
            description_ru=description_ru,
            personality_ru=personality_ru,
            scenario_ru=scenario_ru,
            mes_example_ru=mes_example_ru,
            mes_example=mes_example,
            creator_notes=creator_notes,
            tags=card_tags,
            alternate_greetings=alternate_greetings,
            alternate_greetings_ru=alternate_greetings_ru,
            avatar_path=avatar_path_val,
            raw_data=data,
            created_at=created_at,
            source_path=resolved_source_path,
            visual_dna=visual_dna,
            scenery_dna=scenery_dna,
            system_prompt=system_prompt,
            post_history_instructions=post_history_instructions,
            depth_prompt=depth_prompt,
            rpg_mechanics_block=rpg_mechanics_str,
            is_group=is_group,
            is_lorebook=is_lorebook,
            is_dm=is_dm,
            is_scenario=is_scenario,
            is_system=is_system,
            is_dating=is_dating,
            is_horror=is_horror,
            is_cyoa=is_cyoa,
            is_reverse_rp=is_reverse_rp,
            is_detective=is_detective,
            is_environment=is_environment,
            backgrounds=backgrounds,
            expressions=expressions,
            lore_entries=entries,
            companions=ext_comps,
            is_male=explicit_is_male,
            character_book=raw_char_book
        )

        from services.minor_safety import MinorSafetyDetector

        # Определение статуса для основной карточки
        full_text = f"{card.name} {card.description} {card.personality} {card.scenario}"
        card.is_minor = MinorSafetyDetector.is_minor(full_text)

        # Определение статуса для каждого спутника в companions
        if card.companions:
            for comp in card.companions:
                if isinstance(comp, dict):
                    c_text = f"{comp.get('name', '')} {comp.get('description', '')} {comp.get('visual_dna', '')} {comp.get('facts', '')}"
                    comp["is_minor"] = MinorSafetyDetector.is_minor(c_text)
                    if comp.get("is_minor"):
                        card.is_minor = True

        return card

    @staticmethod
    def save_card_companions(card: CharacterCard, json_path: Union[Path, str]) -> bool:
        """Сохраняет сопартийцев карточки по стандарту Tavern в data -> extensions -> neonroute -> companions."""
        try:
            p = Path(json_path)
            if not p.exists():
                logger.warning(f"[TavernParser] Файл карточки для сохранения спутников не найден: {p}")
                return False
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)

            target = data.get("data") if ("spec" in data or "data" in data) and isinstance(data.get("data"), dict) else data

            if "extensions" not in target or not isinstance(target["extensions"], dict):
                target["extensions"] = {}
            if "neonroute" not in target["extensions"] or not isinstance(target["extensions"]["neonroute"], dict):
                target["extensions"]["neonroute"] = {}

            target["extensions"]["neonroute"]["companions"] = getattr(card, "companions", [])

            from utils.file_utils import atomic_write_json
            if not atomic_write_json(p, data):
                return False

            if hasattr(card, "raw_data") and isinstance(card.raw_data, dict):
                card.raw_data = data
            return True
        except Exception as e:
            logger.error(f"[TavernParser] Ошибка сохранения сопартийцев в '{json_path}': {e}")
            return False

    @staticmethod
    def save_card_scenery_dna(card: CharacterCard, json_path: Union[Path, str]) -> bool:
        """Сохраняет card.scenery_dna в JSON файл карточки на диске."""
        try:
            p = Path(json_path)
            if not p.exists():
                return False
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            target = data.get("data", data) if ("spec" in data or "data" in data) else data
            target["scenery_dna"] = getattr(card, "scenery_dna", "")
            if "scenery_dna" in data and data is not target:
                data["scenery_dna"] = getattr(card, "scenery_dna", "")
            from utils.file_utils import atomic_write_json
            return atomic_write_json(p, data)
        except Exception as e:
            logger.warning(f"Could not persist scenery_dna to {json_path}: {e}")
            return False

    @staticmethod
    def _save_card_visual_dna(card: CharacterCard, json_path: Union[Path, str]) -> bool:
        """Сохраняет card.visual_dna в JSON файл карточки на диске."""
        try:
            p = Path(json_path)
            if not p.exists():
                return False
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            target = data.get("data", data) if ("spec" in data or "data" in data) else data
            target["visual_dna"] = getattr(card, "visual_dna", "")
            if "visual_dna" in data and data is not target:
                data["visual_dna"] = getattr(card, "visual_dna", "")
            from utils.file_utils import atomic_write_json
            return atomic_write_json(p, data)
        except Exception as e:
            logger.warning(f"Could not persist visual_dna to {json_path}: {e}")
            return False

    save_card_visual_dna = _save_card_visual_dna

    @staticmethod
    def save_card_translations(card: CharacterCard, file_path: Optional[Path | str] = None) -> bool:
        if file_path:
            p = Path(file_path)
        elif getattr(card, "source_path", None):
            src_p = Path(card.source_path)
            p = src_p if src_p.suffix.lower() == ".json" else (CHARACTERS_DIR / f"{src_p.stem}.json")
        else:
            safe_name = "".join(c for c in card.name if c.isalnum() or c in (' ', '_', '-')).strip() or "character"
            p = CHARACTERS_DIR / f"{safe_name}.json"

        try:
            data = dict(card.raw_data) if isinstance(card.raw_data, dict) and card.raw_data else {}
            if not data and p.exists():
                try:
                    with open(p, "r", encoding="utf-8") as f:
                        data = json.load(f)
                except Exception:
                    data = {}

            if not data or not any(k in data for k in ("name", "data")):
                data = {
                    "spec": "chara_card_v2",
                    "spec_version": "2.0",
                    "data": {
                        "name": card.name,
                        "description": card.description,
                        "personality": card.personality,
                        "scenario": card.scenario,
                        "first_mes": card.first_mes,
                        "mes_example": card.mes_example,
                        "alternate_greetings": list(getattr(card, "alternate_greetings", []) or []),
                        "system_prompt": getattr(card, "system_prompt", ""),
                        "post_history_instructions": getattr(card, "post_history_instructions", ""),
                        "scenery_dna": getattr(card, "scenery_dna", "")
                    }
                }
            target = data.get("data", data) if ("spec" in data or "data" in data) else data

            target["name"] = card.name
            target["description"] = card.description
            target["personality"] = card.personality
            target["scenario"] = card.scenario
            target["first_mes"] = card.first_mes
            target["mes_example"] = card.mes_example
            target["alternate_greetings"] = list(getattr(card, "alternate_greetings", []) or [])
            target["system_prompt"] = getattr(card, "system_prompt", "")

            # Защита и синхронизация полей _ru: если на диске уже есть перевод, а в объекте пусто — не затирать
            for fld in ("description_ru", "personality_ru", "scenario_ru", "mes_example_ru", "first_mes_ru"):
                val = getattr(card, fld, None)
                if not val and target.get(fld):
                    setattr(card, fld, target[fld])

            alts_ru_val = getattr(card, "alternate_greetings_ru", None)
            if not alts_ru_val and target.get("alternate_greetings_ru"):
                card.alternate_greetings_ru = list(target["alternate_greetings_ru"])

            target["description_ru"] = card.description_ru
            target["personality_ru"] = card.personality_ru
            target["scenario_ru"] = card.scenario_ru
            target["mes_example_ru"] = card.mes_example_ru
            target["first_mes_ru"] = card.first_mes_ru
            target["alternate_greetings_ru"] = list(getattr(card, "alternate_greetings_ru", []) or [])
            target["visual_dna"] = getattr(card, "visual_dna", "")
            target["scenery_dna"] = getattr(card, "scenery_dna", "")
            if "scenery_dna" in data and data is not target:
                data["scenery_dna"] = getattr(card, "scenery_dna", "")
            if getattr(card, "companions", None):
                if "extensions" not in target or not isinstance(target["extensions"], dict):
                    target["extensions"] = {}
                if "neonroute" not in target["extensions"] or not isinstance(target["extensions"]["neonroute"], dict):
                    target["extensions"]["neonroute"] = {}
                target["extensions"]["neonroute"]["companions"] = list(card.companions)

            from utils.file_utils import atomic_write_json
            ok = atomic_write_json(p, data)
            if ok:
                card.source_path = str(p.resolve())
                card.raw_data = data
            return ok
        except Exception as e:
            logger.error(f"Failed to save card translations: {e}")
        return False

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    @staticmethod
    def _parse_iso_epoch(raw_ts: Optional[str]) -> float:
        val = str(raw_ts or "").strip()
        if not val:
            return 0.0
        try:
            clean = val[:-1] + "+00:00" if val.endswith("Z") else val
            dt = datetime.fromisoformat(clean)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except Exception:
            return 0.0

    @staticmethod
    def get_card_updated_at(card: Optional[CharacterCard], json_path: Path) -> str:
        raw = card.raw_data if (card and isinstance(card.raw_data, dict)) else {}
        target = raw.get("data") if isinstance(raw.get("data"), dict) else raw
        for src in (target, raw):
            if isinstance(src, dict):
                ext_ts = ((src.get("extensions") or {}).get("neonroute") or {}).get("updated_at")
                if ext_ts and str(ext_ts).strip():
                    return str(ext_ts).strip()
                top_ts = src.get("updated_at")
                if top_ts and str(top_ts).strip():
                    return str(top_ts).strip()
        try:
            if json_path.exists():
                return datetime.fromtimestamp(json_path.stat().st_mtime, tz=timezone.utc).isoformat(timespec="seconds")
        except Exception:
            pass
        return ""

    @staticmethod
    def load_character_tombstones() -> Dict[str, Dict[str, Any]]:
        with _CHARACTER_SYNC_LOCK:
            if CHARACTERS_TOMBSTONES_FILE.exists():
                try:
                    data = json.loads(CHARACTERS_TOMBSTONES_FILE.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        return data
                except Exception as exc:
                    logger.warning(f"[TavernParser] Failed to read tombstones: {exc}")
            return {}

    @staticmethod
    def save_character_tombstones(tombstones: Dict[str, Dict[str, Any]]) -> bool:
        with _CHARACTER_SYNC_LOCK:
            from utils.file_utils import atomic_write_json
            return atomic_write_json(CHARACTERS_TOMBSTONES_FILE, tombstones)

    @staticmethod
    def _resolve_card_in_dir(char_id: str, characters_dir: Path) -> Optional[Path]:
        clean = (char_id or "").strip()
        if not clean or "/" in clean or "\\" in clean or ".." in clean:
            return None
        direct = characters_dir / f"{clean}.json"
        if direct.exists() and direct.is_file():
            return direct
        low = clean.lower()
        for p in characters_dir.glob("*.json"):
            if p.stem.lower() == low:
                return p
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                target = raw.get("data", raw) if ("spec" in raw or "data" in raw) else raw
                if str(target.get("id") or raw.get("id") or "").strip().lower() == low:
                    return p
            except Exception:
                continue
        return None

    @staticmethod
    def save_character_avatar(
        char_id: str,
        raw_b64: str,
        filename_hint: Optional[str] = None,
        characters_dir: Optional[Path] = None,
    ) -> Optional[Path]:
        data_str = str(raw_b64 or "").strip()
        if not data_str:
            return None
        ext = ".png"
        if data_str.startswith("data:") and ";base64," in data_str:
            header, data_str = data_str.split(";base64,", 1)
            low_hdr = header.lower()
            if "jpeg" in low_hdr or "jpg" in low_hdr:
                ext = ".jpg"
            elif "webp" in low_hdr:
                ext = ".webp"
        try:
            raw_bytes = base64.b64decode(data_str.strip(), validate=False)
        except Exception:
            return None
        if not raw_bytes or len(raw_bytes) < 16 or len(raw_bytes) > 10 * 1024 * 1024:
            return None

        if raw_bytes.startswith(b"\xff\xd8\xff"):
            ext = ".jpg"
        elif raw_bytes.startswith(b"RIFF") and b"WEBP" in raw_bytes[:16]:
            ext = ".webp"
        elif raw_bytes.startswith(b"\x89PNG"):
            ext = ".png"

        hint_suf = Path(str(filename_hint or "").strip()).suffix.lower()
        if hint_suf in (".png", ".jpg", ".jpeg", ".webp") and not raw_bytes.startswith((b"\xff\xd8\xff", b"\x89PNG")):
            ext = ".jpg" if hint_suf == ".jpeg" else hint_suf

        target_dir = Path(characters_dir or CHARACTERS_DIR)
        target_dir.mkdir(parents=True, exist_ok=True)
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "_", (char_id or "char").strip())[:64] or "char"
        dest = target_dir / f"{safe_id}_avatar{ext}"
        tmp = target_dir / f".{dest.name}.tmp"
        with open(tmp, "wb") as fh:
            fh.write(raw_bytes)
        tmp.replace(dest)
        return dest

    @staticmethod
    def upsert_character_card(
        char_id: Optional[str],
        fields: Dict[str, Any],
        characters_dir: Optional[Path] = None,
        stamp_updated_at: Optional[str] = None,
    ) -> Tuple[CharacterCard, Path, bool]:
        """
        Создаёт или частично обновляет JSON-карточку chara_card_v2 в CHARACTERS_DIR,
        сохраняя нетронутыми переводы *_ru, lorebook/character_book, companions и прочие поля.
        Возвращает (CharacterCard, json_path, is_created).
        """
        with _CHARACTER_SYNC_LOCK:
            target_dir = Path(characters_dir or CHARACTERS_DIR)
            target_dir.mkdir(parents=True, exist_ok=True)

            raw_id = str(char_id or "").strip()
            safe_id = re.sub(r"[^a-zA-Z0-9_-]", "_", raw_id) if raw_id else f"char_{uuid.uuid4().hex[:8]}"
            existing_path = TavernParser._resolve_card_in_dir(safe_id, target_dir) if raw_id else None
            is_created = existing_path is None
            json_path = existing_path or (target_dir / f"{safe_id}.json")

            raw: Dict[str, Any] = {}
            if existing_path and existing_path.exists():
                try:
                    loaded = json.loads(existing_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        raw = loaded
                except Exception:
                    raw = {}

            if not raw or not any(k in raw for k in ("name", "data")):
                raw = {
                    "spec": "chara_card_v2",
                    "spec_version": "2.0",
                    "data": {
                        "id": safe_id,
                        "name": "Новый персонаж",
                        "description": "",
                        "personality": "",
                        "scenario": "",
                        "first_mes": "",
                        "mes_example": "",
                        "visual_dna": "",
                        "scenery_dna": "",
                        "system_prompt": "",
                        "alternate_greetings": [],
                        "creator_notes": "",
                        "tags": [],
                    },
                }

            is_v2 = raw.get("spec") == "chara_card_v2" or isinstance(raw.get("data"), dict)
            target = raw.setdefault("data", {}) if is_v2 else raw
            if not target.get("id"):
                target["id"] = safe_id

            def _has_cyrillic(s: str) -> bool:
                return bool(s and re.search(r"[а-яА-ЯёЁ]{3,}", s))

            if fields.get("name") is not None:
                clean_name = str(fields.get("name") or "").strip() or "Новый персонаж"
                target["name"] = clean_name
                if raw is not target and "name" in raw:
                    raw["name"] = clean_name

            bilingual_fields = ("description", "personality", "scenario", "first_mes", "mes_example")
            for fld in bilingual_fields:
                if fields.get(fld) is None:
                    continue
                val = str(fields.get(fld) or "").strip()
                ru_key = f"{fld}_ru"
                if _has_cyrillic(val):
                    # Сохраняем английский оригинал, если он уже есть на ПК, и обновляем _ru;
                    # для новой/пустой карточки заполняем также базовое поле.
                    if not str(target.get(fld) or "").strip() or _has_cyrillic(str(target.get(fld) or "")):
                        target[fld] = val
                    target[ru_key] = val
                else:
                    target[fld] = val
                    if target.get(ru_key) and not val:
                        target[ru_key] = ""

            for fld in ("visual_dna", "scenery_dna", "system_prompt"):
                if fields.get(fld) is not None:
                    val = str(fields.get(fld) or "").strip()
                    target[fld] = val
                    if raw is not target and fld in raw:
                        raw[fld] = val

            if fields.get("author") is not None:
                target["creator_notes"] = str(fields.get("author") or "").strip()

            if fields.get("tags") is not None:
                raw_tags = fields.get("tags")
                if isinstance(raw_tags, (list, tuple)):
                    target["tags"] = [str(t).strip() for t in raw_tags if str(t).strip()]

            ext = target.setdefault("extensions", {})
            if not isinstance(ext, dict):
                ext = {}
                target["extensions"] = ext
            nr_ext = ext.setdefault("neonroute", {})
            if not isinstance(nr_ext, dict):
                nr_ext = {}
                ext["neonroute"] = nr_ext

            if fields.get("is_male") is not None:
                nr_ext["is_male"] = bool(fields.get("is_male"))
                target["is_male"] = bool(fields.get("is_male"))

            if fields.get("avatar_base64"):
                saved_av = TavernParser.save_character_avatar(
                    char_id=safe_id,
                    raw_b64=str(fields.get("avatar_base64")),
                    filename_hint=fields.get("avatar_filename"),
                    characters_dir=target_dir,
                )
                if saved_av is not None:
                    target["avatar_path"] = str(saved_av)

            now_iso = stamp_updated_at or TavernParser._now_iso()
            nr_ext["updated_at"] = now_iso
            target["updated_at"] = now_iso

            from utils.file_utils import atomic_write_json
            if not atomic_write_json(json_path, raw):
                raise IOError(f"Failed to write character card: {json_path}")

            tombstones = TavernParser.load_character_tombstones()
            if safe_id in tombstones:
                tombstones.pop(safe_id, None)
                TavernParser.save_character_tombstones(tombstones)

            card = TavernParser.parse_file(json_path)
            if card is None:
                raise IOError(f"Failed to reload character card: {json_path}")
            return card, json_path, is_created

    @staticmethod
    def delete_character_card(
        char_id: str,
        characters_dir: Optional[Path] = None,
    ) -> Tuple[bool, str]:
        """Удаляет JSON-карточку и локальный аватар из CHARACTERS_DIR и фиксирует tombstone."""
        with _CHARACTER_SYNC_LOCK:
            target_dir = Path(characters_dir or CHARACTERS_DIR)
            card_path = TavernParser._resolve_card_in_dir(char_id, target_dir)
            if not card_path or not card_path.exists():
                return False, ""

            card = TavernParser.parse_file(card_path)
            card_name = card.name if card else char_id
            stem = card_path.stem

            card_path.unlink(missing_ok=True)
            for ext in (".png", ".jpg", ".jpeg", ".webp"):
                av = target_dir / f"{stem}_avatar{ext}"
                if av.exists() and av.is_file():
                    av.unlink(missing_ok=True)

            tombstones = TavernParser.load_character_tombstones()
            tombstones[stem] = {
                "deleted_at": TavernParser._now_iso(),
                "name": card_name,
            }
            TavernParser.save_character_tombstones(tombstones)
            return True, card_name

    @staticmethod
    def _card_compare_snapshot(card: CharacterCard) -> Dict[str, Any]:
        return {
            "name": (card.name or "").strip(),
            "description": ((card.description_ru or card.description or "").strip()),
            "personality": ((card.personality_ru or card.personality or "").strip()),
            "scenario": ((card.scenario_ru or card.scenario or "").strip()),
            "first_mes": ((card.first_mes_ru or card.first_mes or "").strip()),
            "mes_example": ((card.mes_example_ru or card.mes_example or "").strip()),
            "visual_dna": (getattr(card, "visual_dna", "") or "").strip(),
            "scenery_dna": (getattr(card, "scenery_dna", "") or "").strip(),
            "system_prompt": (getattr(card, "system_prompt", "") or "").strip(),
            "is_male": bool(getattr(card, "is_male", False)),
            "tags": [str(t).strip() for t in (getattr(card, "tags", None) or []) if str(t).strip()],
        }

    @staticmethod
    def sync_characters_batch(
        incoming_items: List[Dict[str, Any]],
        characters_dir: Optional[Path] = None,
        resolution: str = "manual",
    ) -> Dict[str, Any]:
        """
        Двусторонняя синхронизация РП-персонажей с проверкой updated_at и конфликтов имён/полей.
        Возвращает {"added_count", "updated_count", "deleted_count", "conflicts", "cards", "deleted_ids"}.
        """
        with _CHARACTER_SYNC_LOCK:
            target_dir = Path(characters_dir or CHARACTERS_DIR)
            target_dir.mkdir(parents=True, exist_ok=True)

            def _scan_map() -> Dict[str, Tuple[CharacterCard, Path, str]]:
                out: Dict[str, Tuple[CharacterCard, Path, str]] = {}
                for p in sorted(target_dir.glob("*.json"), key=lambda f: f.name.lower()):
                    c = TavernParser.parse_file(p)
                    if not c or not c.name:
                        continue
                    cid = p.stem
                    upd = TavernParser.get_card_updated_at(c, p)
                    out[cid] = (c, p, upd)
                return out

            srv_map = _scan_map()
            tombstones = TavernParser.load_character_tombstones()
            res_mode = (resolution or "manual").strip().lower()

            added_count = 0
            updated_count = 0
            deleted_count = 0
            conflicts: List[Dict[str, Any]] = []

            def _versions_match(base_ts: Optional[str], srv_ts: Optional[str]) -> bool:
                b = str(base_ts or "").strip()
                s = str(srv_ts or "").strip()
                if not s:
                    return True
                if not b:
                    return False
                if b == s:
                    return True
                b_ep = TavernParser._parse_iso_epoch(b)
                s_ep = TavernParser._parse_iso_epoch(s)
                return b_ep > 0.0 and abs(b_ep - s_ep) < 1e-6

            for raw_item in incoming_items:
                if not isinstance(raw_item, dict):
                    continue
                cid = str(raw_item.get("id") or "").strip()
                if not cid or "/" in cid or "\\" in cid or ".." in cid:
                    continue

                is_deleted = bool(raw_item.get("deleted", False))
                cli_ts = str(raw_item.get("updated_at") or "").strip()
                base_ts = raw_item.get("base_updated_at")
                force = res_mode == "prefer_client" or bool(raw_item.get("force_overwrite", False))

                if is_deleted:
                    if cid in srv_map:
                        srv_card, _, srv_ts = srv_map[cid]
                        if res_mode == "prefer_server":
                            continue
                        if force or _versions_match(base_ts, srv_ts):
                            ok, _ = TavernParser.delete_character_card(cid, characters_dir=target_dir)
                            if ok:
                                deleted_count += 1
                                srv_map.pop(cid, None)
                                tombstones = TavernParser.load_character_tombstones()
                        else:
                            conflicts.append({
                                "entity_type": "character",
                                "entity_id": cid,
                                "field": "deleted",
                                "item_name": f"Персонаж: {srv_card.name}",
                                "old_value": srv_card.name,
                                "new_value": "(удалить)",
                                "server_updated_at": srv_ts or None,
                                "client_updated_at": cli_ts or None,
                            })
                    continue

                inc_name = str(raw_item.get("name") or "").strip() or "Новый персонаж"
                if cid not in srv_map:
                    tomb = tombstones.get(cid)
                    if tomb and not force and res_mode != "prefer_server":
                        del_ep = TavernParser._parse_iso_epoch(tomb.get("deleted_at"))
                        cli_ep = TavernParser._parse_iso_epoch(cli_ts)
                        if del_ep > cli_ep:
                            conflicts.append({
                                "entity_type": "character",
                                "entity_id": cid,
                                "field": "character",
                                "item_name": f"Персонаж: {inc_name}",
                                "old_value": "(удалён на ПК)",
                                "new_value": inc_name,
                                "server_updated_at": tomb.get("deleted_at"),
                                "client_updated_at": cli_ts or None,
                            })
                            continue

                    # Check name collision with an existing card on PC
                    colliding_cid = None
                    colliding_card = None
                    colliding_ts = ""
                    for ex_cid, (ex_card, _, ex_ts) in srv_map.items():
                        if ex_cid != cid and ex_card.name.strip().lower() == inc_name.lower():
                            colliding_cid = ex_cid
                            colliding_card = ex_card
                            colliding_ts = ex_ts
                            break

                    if colliding_card is not None and not force:
                        if res_mode == "prefer_server":
                            continue
                        conflicts.append({
                            "entity_type": "character",
                            "entity_id": cid,
                            "field": "name",
                            "item_name": f"Персонаж: {inc_name}",
                            "old_value": colliding_card.name,
                            "new_value": inc_name,
                            "server_updated_at": colliding_ts or None,
                            "client_updated_at": cli_ts or None,
                        })
                        continue

                    target_cid = colliding_cid if (colliding_cid and force) else cid
                    card, jpath, created = TavernParser.upsert_character_card(
                        target_cid,
                        raw_item,
                        characters_dir=target_dir,
                    )
                    srv_map[jpath.stem] = (card, jpath, TavernParser.get_card_updated_at(card, jpath))
                    if created:
                        added_count += 1
                    else:
                        updated_count += 1
                    continue

                # Existing card on PC
                srv_card, srv_path, srv_ts = srv_map[cid]
                srv_snap = TavernParser._card_compare_snapshot(srv_card)

                changed_fields: Dict[str, Any] = {}
                for fld in ("name", "description", "personality", "scenario", "first_mes", "mes_example", "visual_dna", "scenery_dna", "system_prompt"):
                    if raw_item.get(fld) is not None:
                        val = str(raw_item.get(fld) or "").strip()
                        if val != srv_snap[fld]:
                            changed_fields[fld] = val
                if raw_item.get("is_male") is not None and bool(raw_item.get("is_male")) != srv_snap["is_male"]:
                    changed_fields["is_male"] = bool(raw_item.get("is_male"))
                if raw_item.get("tags") is not None:
                    inc_tags = [str(t).strip() for t in (raw_item.get("tags") or []) if str(t).strip()]
                    if inc_tags != srv_snap["tags"]:
                        changed_fields["tags"] = inc_tags
                if raw_item.get("avatar_base64"):
                    changed_fields["avatar_base64"] = raw_item.get("avatar_base64")
                    changed_fields["avatar_filename"] = raw_item.get("avatar_filename")

                if not changed_fields:
                    continue
                if res_mode == "prefer_server":
                    continue

                if force or _versions_match(base_ts, srv_ts):
                    card, jpath, _ = TavernParser.upsert_character_card(
                        cid,
                        changed_fields,
                        characters_dir=target_dir,
                    )
                    srv_map[cid] = (card, jpath, TavernParser.get_card_updated_at(card, jpath))
                    updated_count += 1
                else:
                    # Only emit conflicts for fields where both sides hold differing non-empty values;
                    # fill empty server fields cleanly without losing user data.
                    safe_fill: Dict[str, Any] = {}
                    for fld, cli_val in changed_fields.items():
                        if fld in ("avatar_base64", "avatar_filename"):
                            conflicts.append({
                                "entity_type": "character",
                                "entity_id": cid,
                                "field": "avatar",
                                "item_name": f"Персонаж ({srv_card.name}): аватар",
                                "old_value": "(аватар на ПК)",
                                "new_value": "(новый аватар с телефона)",
                                "server_updated_at": srv_ts or None,
                                "client_updated_at": cli_ts or None,
                            })
                            continue
                        srv_val = srv_snap.get(fld)
                        if (isinstance(srv_val, str) and not srv_val) or (isinstance(srv_val, list) and not srv_val):
                            safe_fill[fld] = cli_val
                        elif isinstance(cli_val, str) and not cli_val:
                            continue
                        else:
                            conflicts.append({
                                "entity_type": "character",
                                "entity_id": cid,
                                "field": fld,
                                "item_name": f"Персонаж ({srv_card.name}): {fld}",
                                "old_value": ", ".join(srv_val) if isinstance(srv_val, list) else str(srv_val),
                                "new_value": ", ".join(cli_val) if isinstance(cli_val, list) else str(cli_val),
                                "server_updated_at": srv_ts or None,
                                "client_updated_at": cli_ts or None,
                            })
                    if safe_fill:
                        card, jpath, _ = TavernParser.upsert_character_card(
                            cid,
                            safe_fill,
                            characters_dir=target_dir,
                        )
                        srv_map[cid] = (card, jpath, TavernParser.get_card_updated_at(card, jpath))
                        updated_count += 1

            final_map = _scan_map()
            final_tombstones = TavernParser.load_character_tombstones()
            return {
                "added_count": added_count,
                "updated_count": updated_count,
                "deleted_count": deleted_count,
                "conflicts": conflicts,
                "cards": [(c, p, ts) for c, p, ts in final_map.values()],
                "deleted_ids": sorted(final_tombstones.keys()),
            }


save_card_companions = TavernParser.save_card_companions
save_card_scenery_dna = TavernParser.save_card_scenery_dna
