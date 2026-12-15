"""
User Profile and Persona Management for NeonRoute
Handles loading and persisting user profiles, active persona resolution,
and cached Russian greetings for character cards.
"""

import base64
import json
import logging
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config import CHARACTERS_DIR, DATA_DIR
from utils.file_utils import atomic_write_json

logger = logging.getLogger("NeonRoute.UserProfileManager")

USER_PROFILES_FILE = DATA_DIR / "user_profiles.json"
_PROFILE_SYNC_LOCK = threading.RLock()

_DEFAULT_USER_NAMES = {"", "пользователь", "user"}
_DEFAULT_PERSONA_NAMES = {"", "игрок", "персонаж"}

DEFAULT_USER_PROFILES: Dict[str, Any] = {
    "assistant_user": {
        "name": "Пользователь",
        "avatar_path": None,
        "bio": ""
    },
    "rp_settings": {
        "active_persona_id": "persona_default",
        "fallback_mode": "use_assistant",
        "personas": {
            "persona_default": {
                "name": "Игрок",
                "gender": "male",
                "avatar_path": None,
                "bio": "",
                "personality": "",
                "backstory": "",
                "inventory": "",
                "visual_dna": "",
                "outfit": ""
            }
        }
    }
}


class UserProfileManager:
    """Manages user profiles, personas, and greeting translations."""

    _greetings_cache: Dict[str, str] = {}

    @staticmethod
    def load_user_profiles() -> Dict[str, Any]:
        if USER_PROFILES_FILE.exists():
            try:
                with open(USER_PROFILES_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    if "assistant_user" not in data:
                        data["assistant_user"] = dict(DEFAULT_USER_PROFILES["assistant_user"])
                    if "rp_settings" not in data:
                        data["rp_settings"] = dict(DEFAULT_USER_PROFILES["rp_settings"])
                    return data
            except (json.JSONDecodeError, ValueError) as e:
                logger.warning(f"[UserProfileManager] Ошибка чтения {USER_PROFILES_FILE}: {e}")
            except Exception:
                pass
        try:
            return json.loads(json.dumps(DEFAULT_USER_PROFILES))
        except (json.JSONDecodeError, ValueError):
            return dict(DEFAULT_USER_PROFILES)

    @staticmethod
    def save_user_profiles(profiles: Dict[str, Any]) -> bool:
        """Атомарное сохранение профилей пользователя."""
        if not profiles or not isinstance(profiles, dict):
            return False
        with _PROFILE_SYNC_LOCK:
            now_iso = UserProfileManager._now_iso()
            asst = profiles.get("assistant_user")
            if isinstance(asst, dict) and not asst.get("updated_at"):
                asst["updated_at"] = now_iso
            rp = profiles.get("rp_settings")
            if isinstance(rp, dict):
                personas = rp.get("personas")
                if isinstance(personas, dict):
                    for pdata in personas.values():
                        if isinstance(pdata, dict) and not pdata.get("updated_at"):
                            pdata["updated_at"] = now_iso
            return atomic_write_json(USER_PROFILES_FILE, profiles)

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
    def _file_mtime_iso(path: Path) -> str:
        try:
            if path.exists():
                return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat(timespec="seconds")
        except Exception:
            pass
        return ""

    @staticmethod
    def save_profile_avatar(
        target_id: str,
        raw_b64: str,
        filename_hint: Optional[str] = None,
        is_assistant: bool = False,
        characters_dir: Optional[Path] = None,
    ) -> Optional[Path]:
        """Безопасно декодирует и сохраняет аватар профиля/персоны в CHARACTERS_DIR."""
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
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "_", (target_id or "default").strip())[:48] or "default"
        prefix = "user_asst" if is_assistant else f"user_rp_{safe_id}"
        dest = target_dir / f"{prefix}_avatar{ext}"
        tmp = target_dir / f".{dest.name}.tmp"
        with open(tmp, "wb") as fh:
            fh.write(raw_bytes)
        tmp.replace(dest)
        return dest

    @staticmethod
    def _build_user_knowledge_payload(memory_db_instance: Optional[Any] = None) -> Dict[str, Any]:
        from services.memory_db import (
            extract_canonical_dossier_sections,
            memory_db as global_memory_db,
        )

        target_db = memory_db_instance or global_memory_db
        editable_summary = ""
        dossier_sections: Dict[str, str] = {}
        facts_list: List[Dict[str, Any]] = []
        if target_db is not None:
            try:
                editable_summary = (target_db.get_editable_knowledge_summary() or "").strip()
            except Exception as exc:
                logger.debug(f"[UserProfileManager] Failed to load editable knowledge summary: {exc}")
            try:
                entries = target_db.get_dossier_entries() or {}
                dossier_sections = extract_canonical_dossier_sections(entries)
            except Exception as exc:
                logger.debug(f"[UserProfileManager] Failed to load dossier sections: {exc}")
            try:
                raw_facts = target_db.get_all_facts() or []
                for f in raw_facts[-30:]:
                    if isinstance(f, dict) and str(f.get("fact") or "").strip():
                        facts_list.append({
                            "id": f.get("id"),
                            "fact": str(f.get("fact") or "").strip(),
                            "category": str(f.get("category") or "general"),
                        })
            except Exception as exc:
                logger.debug(f"[UserProfileManager] Failed to load facts: {exc}")

        dossier_context = ""
        try:
            dossier_context = UserProfileManager.get_effective_dossier_context(
                is_roleplay=False,
                memory_db_instance=target_db,
            ) or ""
        except Exception as exc:
            logger.debug(f"[UserProfileManager] Failed to build effective dossier context: {exc}")

        return {
            "editable_summary": editable_summary,
            "dossier_context": dossier_context,
            "dossier_sections": dossier_sections,
            "facts": facts_list,
        }

    @staticmethod
    def get_profile_snapshot(
        include_knowledge: bool = True,
        memory_db_instance: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Возвращает нормализованный снимок профиля пользователя, РП-персон и сведений MemoryDB."""
        with _PROFILE_SYNC_LOCK:
            profiles = UserProfileManager.load_user_profiles()
            from utils.config_manager import ConfigManager

            app_cfg = ConfigManager.load_config() or {}
            fallback_ts = UserProfileManager._file_mtime_iso(USER_PROFILES_FILE)

            raw_asst = dict(profiles.get("assistant_user") or DEFAULT_USER_PROFILES["assistant_user"])
            cfg_name = str(app_cfg.get("user_name") or "").strip()
            asst_name = str(raw_asst.get("name") or "").strip()
            if asst_name.lower() in _DEFAULT_USER_NAMES and cfg_name:
                asst_name = cfg_name
            if not asst_name:
                asst_name = "Пользователь"

            asst_updated = str(raw_asst.get("updated_at") or fallback_ts or "").strip()
            asst_av = raw_asst.get("avatar_path")
            asst_avatar_url = "/media/user-avatar/assistant" if asst_av and Path(str(asst_av)).exists() else None

            rp = dict(profiles.get("rp_settings") or DEFAULT_USER_PROFILES["rp_settings"])
            raw_personas = rp.get("personas") if isinstance(rp.get("personas"), dict) else {}
            active_id = str(rp.get("active_persona_id") or "persona_default").strip() or "persona_default"
            if raw_personas and active_id not in raw_personas:
                active_id = next(iter(raw_personas.keys()))

            personas_list: List[Dict[str, Any]] = []
            for pid, pdata in raw_personas.items():
                if not isinstance(pdata, dict):
                    continue
                p_av = pdata.get("avatar_path")
                p_av_url = f"/media/user-avatar/{pid}" if p_av and Path(str(p_av)).exists() else None
                personas_list.append({
                    "id": str(pid),
                    "name": str(pdata.get("name") or "Игрок").strip() or "Игрок",
                    "gender": "female" if str(pdata.get("gender") or "male").lower() == "female" else "male",
                    "avatar_path": p_av,
                    "avatar_url": p_av_url,
                    "bio": str(pdata.get("bio") or ""),
                    "personality": str(pdata.get("personality") or ""),
                    "backstory": str(pdata.get("backstory") or ""),
                    "inventory": str(pdata.get("inventory") or ""),
                    "visual_dna": str(pdata.get("visual_dna") or ""),
                    "outfit": str(pdata.get("outfit") or ""),
                    "updated_at": str(pdata.get("updated_at") or fallback_ts or "").strip(),
                    "deleted": False,
                })

            raw_deleted = rp.get("deleted_personas") if isinstance(rp.get("deleted_personas"), dict) else {}
            deleted_ids = sorted(str(k) for k in raw_deleted.keys() if str(k).strip())

            knowledge = (
                UserProfileManager._build_user_knowledge_payload(memory_db_instance)
                if include_knowledge
                else {"editable_summary": "", "dossier_context": "", "dossier_sections": {}, "facts": []}
            )

            return {
                "assistant_user": {
                    "name": asst_name,
                    "bio": str(raw_asst.get("bio") or ""),
                    "avatar_path": asst_av,
                    "avatar_url": asst_avatar_url,
                    "updated_at": asst_updated,
                },
                "assistant_name": "Элария",
                "rp_settings": {
                    "active_persona_id": active_id,
                    "active_persona_updated_at": str(rp.get("active_persona_updated_at") or fallback_ts or "").strip(),
                    "personas": personas_list,
                    "deleted_persona_ids": deleted_ids,
                },
                "user_knowledge": knowledge,
            }

    @staticmethod
    def merge_profile_sync(
        payload: Dict[str, Any],
        memory_db_instance: Optional[Any] = None,
        characters_dir: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """
        Двусторонняя синхронизация профиля пользователя и РП-персон с обнаружением конфликтов.
        Возвращает {"applied_count", "conflicts", "profile"}.
        """
        with _PROFILE_SYNC_LOCK:
            from utils.config_manager import ConfigManager

            profiles = UserProfileManager.load_user_profiles()
            app_cfg = ConfigManager.load_config() or {}
            fallback_ts = UserProfileManager._file_mtime_iso(USER_PROFILES_FILE)
            now_iso = UserProfileManager._now_iso()

            asst = dict(profiles.get("assistant_user") or DEFAULT_USER_PROFILES["assistant_user"])
            cfg_name = str(app_cfg.get("user_name") or "").strip()
            if str(asst.get("name") or "").strip().lower() in _DEFAULT_USER_NAMES and cfg_name:
                asst["name"] = cfg_name
            if not asst.get("updated_at") and fallback_ts:
                asst["updated_at"] = fallback_ts

            rp = dict(profiles.get("rp_settings") or DEFAULT_USER_PROFILES["rp_settings"])
            personas: Dict[str, Dict[str, Any]] = {
                str(k): dict(v)
                for k, v in (rp.get("personas") or {}).items()
                if isinstance(v, dict)
            }
            for pdata in personas.values():
                if not pdata.get("updated_at") and fallback_ts:
                    pdata["updated_at"] = fallback_ts
            deleted_personas: Dict[str, Dict[str, Any]] = {
                str(k): dict(v)
                for k, v in (rp.get("deleted_personas") or {}).items()
                if isinstance(v, dict)
            }

            resolution = str(payload.get("resolution") or "manual").strip().lower()
            conflicts: List[Dict[str, Any]] = []
            applied_count = 0
            dirty_profiles = False
            user_name_changed = False

            def _should_force(item_dict: Dict[str, Any], field_name: Optional[str] = None) -> bool:
                if resolution == "prefer_client" or bool(item_dict.get("force_overwrite")):
                    return True
                ff = item_dict.get("force_fields")
                return bool(field_name and isinstance(ff, (list, tuple, set)) and field_name in ff)

            def _versions_match(base_ts: Optional[str], srv_ts: Optional[str]) -> bool:
                b = str(base_ts or "").strip()
                s = str(srv_ts or "").strip()
                if not s:
                    return True
                if not b:
                    return False
                if b == s:
                    return True
                b_ep = UserProfileManager._parse_iso_epoch(b)
                s_ep = UserProfileManager._parse_iso_epoch(s)
                return b_ep > 0.0 and abs(b_ep - s_ep) < 1e-6

            # 1. Assistant User (name, bio, avatar)
            inc_asst = payload.get("assistant_user")
            if isinstance(inc_asst, dict):
                srv_asst_ts = str(asst.get("updated_at") or "").strip()
                cli_asst_ts = str(inc_asst.get("updated_at") or "").strip()
                base_asst_ts = inc_asst.get("base_updated_at")
                asst_changed = False

                for fld, defaults, label in (
                    ("name", _DEFAULT_USER_NAMES, "Имя пользователя (Ассистент)"),
                    ("bio", {""}, "О себе (Ассистент)"),
                ):
                    if inc_asst.get(fld) is None:
                        continue
                    srv_val = str(asst.get(fld) or "").strip()
                    cli_val = str(inc_asst.get(fld) or "").strip()
                    if cli_val == srv_val:
                        continue

                    srv_is_def = srv_val.lower() in defaults
                    cli_is_def = cli_val.lower() in defaults
                    force = _should_force(inc_asst, fld)

                    if resolution == "prefer_server":
                        continue
                    if force:
                        asst[fld] = cli_val or ("Пользователь" if fld == "name" else "")
                        asst_changed = True
                        if fld == "name":
                            user_name_changed = True
                        continue
                    if srv_is_def and not cli_is_def:
                        asst[fld] = cli_val
                        asst_changed = True
                        if fld == "name":
                            user_name_changed = True
                        continue
                    if cli_is_def and not srv_is_def:
                        continue
                    if _versions_match(base_asst_ts, srv_asst_ts):
                        asst[fld] = cli_val
                        asst_changed = True
                        if fld == "name":
                            user_name_changed = True
                    elif cli_asst_ts and base_asst_ts == cli_asst_ts and UserProfileManager._parse_iso_epoch(cli_asst_ts) < UserProfileManager._parse_iso_epoch(srv_asst_ts):
                        continue
                    else:
                        conflicts.append({
                            "entity_type": "assistant_user",
                            "entity_id": "assistant_user",
                            "field": fld,
                            "item_name": label,
                            "old_value": srv_val,
                            "new_value": cli_val,
                            "server_updated_at": srv_asst_ts or None,
                            "client_updated_at": cli_asst_ts or None,
                        })

                if inc_asst.get("avatar_base64"):
                    saved_av = UserProfileManager.save_profile_avatar(
                        target_id="assistant",
                        raw_b64=str(inc_asst.get("avatar_base64")),
                        filename_hint=inc_asst.get("avatar_filename"),
                        is_assistant=True,
                        characters_dir=characters_dir,
                    )
                    if saved_av is not None:
                        asst["avatar_path"] = str(saved_av)
                        asst_changed = True

                if asst_changed:
                    asst["updated_at"] = now_iso
                    applied_count += 1
                    dirty_profiles = True

            # 2. RP Personas
            inc_rp = payload.get("rp_settings")
            if isinstance(inc_rp, dict):
                inc_personas = inc_rp.get("personas") or []
                if isinstance(inc_personas, dict):
                    inc_personas = [{"id": k, **v} for k, v in inc_personas.items() if isinstance(v, dict)]

                persona_text_fields = (
                    "name", "gender", "personality", "backstory", "bio", "inventory", "visual_dna", "outfit"
                )

                for raw_p in inc_personas:
                    if not isinstance(raw_p, dict):
                        continue
                    pid = str(raw_p.get("id") or "").strip()
                    if not pid:
                        continue
                    is_deleted = bool(raw_p.get("deleted", False))
                    cli_ts = str(raw_p.get("updated_at") or "").strip()
                    base_ts = raw_p.get("base_updated_at")
                    force = _should_force(raw_p)

                    if is_deleted:
                        if pid in personas:
                            srv_p = personas[pid]
                            srv_ts = str(srv_p.get("updated_at") or "").strip()
                            if resolution == "prefer_server":
                                continue
                            if force or _versions_match(base_ts, srv_ts):
                                deleted_personas[pid] = {
                                    "deleted_at": now_iso,
                                    "name": str(srv_p.get("name") or pid),
                                }
                                del personas[pid]
                                applied_count += 1
                                dirty_profiles = True
                            else:
                                conflicts.append({
                                    "entity_type": "rp_persona",
                                    "entity_id": pid,
                                    "field": "deleted",
                                    "item_name": f"РП-персона: {srv_p.get('name') or pid}",
                                    "old_value": str(srv_p.get("name") or pid),
                                    "new_value": "(удалить)",
                                    "server_updated_at": srv_ts or None,
                                    "client_updated_at": cli_ts or None,
                                })
                        elif pid not in deleted_personas:
                            deleted_personas[pid] = {"deleted_at": cli_ts or now_iso, "name": str(raw_p.get("name") or pid)}
                            dirty_profiles = True
                        continue

                    inc_name = str(raw_p.get("name") or "").strip() or "Игрок"
                    inc_gender = "female" if str(raw_p.get("gender") or "male").lower() == "female" else "male"
                    norm_inc = {
                        "name": inc_name,
                        "gender": inc_gender,
                        "personality": str(raw_p.get("personality") or "").strip(),
                        "backstory": str(raw_p.get("backstory") or "").strip(),
                        "bio": str(raw_p.get("bio") or "").strip(),
                        "inventory": str(raw_p.get("inventory") or "").strip(),
                        "visual_dna": str(raw_p.get("visual_dna") or "").strip(),
                        "outfit": str(raw_p.get("outfit") or "").strip(),
                    }
                    if not norm_inc["bio"] and (norm_inc["personality"] or norm_inc["backstory"]):
                        norm_inc["bio"] = f"{norm_inc['personality']}\n{norm_inc['backstory']}".strip()

                    if pid not in personas:
                        tomb = deleted_personas.get(pid)
                        if tomb and not force and resolution != "prefer_server":
                            del_epoch = UserProfileManager._parse_iso_epoch(tomb.get("deleted_at"))
                            cli_epoch = UserProfileManager._parse_iso_epoch(cli_ts)
                            if del_epoch > cli_epoch:
                                conflicts.append({
                                    "entity_type": "rp_persona",
                                    "entity_id": pid,
                                    "field": "persona",
                                    "item_name": f"РП-персона: {inc_name}",
                                    "old_value": "(удалена на ПК)",
                                    "new_value": inc_name,
                                    "server_updated_at": tomb.get("deleted_at"),
                                    "client_updated_at": cli_ts or None,
                                })
                                continue

                        # Name collision check with another existing persona on PC
                        colliding_entry = None
                        if inc_name.lower() not in _DEFAULT_PERSONA_NAMES:
                            for ex_id, ex_data in personas.items():
                                if ex_id != pid and str(ex_data.get("name") or "").strip().lower() == inc_name.lower():
                                    colliding_entry = (ex_id, ex_data)
                                    break

                        if colliding_entry is not None and not force:
                            if resolution == "prefer_server":
                                continue
                            ex_id, ex_data = colliding_entry
                            same_content = all(
                                str(ex_data.get(f) or "").strip() == norm_inc.get(f, "")
                                for f in persona_text_fields
                            )
                            if same_content:
                                continue
                            conflicts.append({
                                "entity_type": "rp_persona",
                                "entity_id": pid,
                                "field": "name",
                                "item_name": f"РП-персона: {inc_name}",
                                "old_value": str(ex_data.get("name") or ex_id),
                                "new_value": inc_name,
                                "server_updated_at": str(ex_data.get("updated_at") or "") or None,
                                "client_updated_at": cli_ts or None,
                            })
                            continue

                        if colliding_entry is not None and force:
                            del personas[colliding_entry[0]]

                        deleted_personas.pop(pid, None)
                        new_entry: Dict[str, Any] = {
                            **norm_inc,
                            "avatar_path": None,
                            "updated_at": now_iso,
                        }
                        if raw_p.get("avatar_base64"):
                            saved_av = UserProfileManager.save_profile_avatar(
                                target_id=pid,
                                raw_b64=str(raw_p.get("avatar_base64")),
                                filename_hint=raw_p.get("avatar_filename"),
                                is_assistant=False,
                                characters_dir=characters_dir,
                            )
                            if saved_av is not None:
                                new_entry["avatar_path"] = str(saved_av)
                        personas[pid] = new_entry
                        applied_count += 1
                        dirty_profiles = True
                        continue

                    # Existing persona
                    srv_p = personas[pid]
                    srv_ts = str(srv_p.get("updated_at") or "").strip()
                    srv_is_untouched_default = (
                        pid == "persona_default"
                        and str(srv_p.get("name") or "").strip().lower() in _DEFAULT_PERSONA_NAMES
                        and not any(str(srv_p.get(f) or "").strip() for f in ("personality", "backstory", "bio", "inventory", "visual_dna", "outfit"))
                    )
                    cli_is_untouched_default = (
                        inc_name.lower() in _DEFAULT_PERSONA_NAMES
                        and not any(norm_inc.get(f, "") for f in ("personality", "backstory", "bio", "inventory", "visual_dna", "outfit"))
                    )

                    if resolution == "prefer_server":
                        continue

                    persona_changed = False
                    if force or srv_is_untouched_default or _versions_match(base_ts, srv_ts):
                        for f in persona_text_fields:
                            if str(srv_p.get(f) or "").strip() != norm_inc[f]:
                                srv_p[f] = norm_inc[f]
                                persona_changed = True
                    elif not cli_is_untouched_default:
                        for f in persona_text_fields:
                            srv_val = str(srv_p.get(f) or "").strip()
                            cli_val = norm_inc[f]
                            if srv_val == cli_val:
                                continue
                            if f == "gender":
                                # Only flag conflict if persona actually differs meaningfully or base mismatch
                                if _should_force(raw_p, f):
                                    srv_p[f] = cli_val
                                    persona_changed = True
                                else:
                                    conflicts.append({
                                        "entity_type": "rp_persona",
                                        "entity_id": pid,
                                        "field": f,
                                        "item_name": f"РП-персона ({srv_p.get('name') or pid}): пол",
                                        "old_value": srv_val or "male",
                                        "new_value": cli_val,
                                        "server_updated_at": srv_ts or None,
                                        "client_updated_at": cli_ts or None,
                                    })
                                continue

                            srv_def = srv_val.lower() in _DEFAULT_PERSONA_NAMES if f == "name" else (srv_val == "")
                            cli_def = cli_val.lower() in _DEFAULT_PERSONA_NAMES if f == "name" else (cli_val == "")
                            if srv_def and not cli_def:
                                srv_p[f] = cli_val
                                persona_changed = True
                            elif cli_def and not srv_def:
                                continue
                            elif _should_force(raw_p, f):
                                srv_p[f] = cli_val
                                persona_changed = True
                            else:
                                conflicts.append({
                                    "entity_type": "rp_persona",
                                    "entity_id": pid,
                                    "field": f,
                                    "item_name": f"РП-персона ({srv_p.get('name') or pid}): {f}",
                                    "old_value": srv_val,
                                    "new_value": cli_val,
                                    "server_updated_at": srv_ts or None,
                                    "client_updated_at": cli_ts or None,
                                })

                    if raw_p.get("avatar_base64"):
                        saved_av = UserProfileManager.save_profile_avatar(
                            target_id=pid,
                            raw_b64=str(raw_p.get("avatar_base64")),
                            filename_hint=raw_p.get("avatar_filename"),
                            is_assistant=False,
                            characters_dir=characters_dir,
                        )
                        if saved_av is not None:
                            srv_p["avatar_path"] = str(saved_av)
                            persona_changed = True

                    if persona_changed:
                        srv_p["updated_at"] = now_iso
                        applied_count += 1
                        dirty_profiles = True

                if not personas:
                    personas["persona_default"] = {
                        **DEFAULT_USER_PROFILES["rp_settings"]["personas"]["persona_default"],
                        "updated_at": now_iso,
                    }
                    dirty_profiles = True

                req_active_id = str(inc_rp.get("active_persona_id") or "").strip()
                if req_active_id and req_active_id in personas and req_active_id != rp.get("active_persona_id"):
                    srv_act_ts = str(rp.get("active_persona_updated_at") or "").strip()
                    base_act_ts = inc_rp.get("active_persona_base_updated_at")
                    if resolution == "prefer_client" or _versions_match(base_act_ts, srv_act_ts):
                        rp["active_persona_id"] = req_active_id
                        rp["active_persona_updated_at"] = now_iso
                        applied_count += 1
                        dirty_profiles = True

                if rp.get("active_persona_id") not in personas:
                    rp["active_persona_id"] = next(iter(personas.keys()))
                    rp["active_persona_updated_at"] = now_iso
                    dirty_profiles = True

            # 3. Optional manual knowledge_summary update
            if payload.get("knowledge_summary") is not None and resolution != "prefer_server":
                inc_know = str(payload.get("knowledge_summary") or "").strip()
                srv_know = UserProfileManager.get_editable_knowledge_summary(memory_db_instance).strip()
                if inc_know != srv_know:
                    know_force = bool(payload.get("knowledge_force_overwrite")) or resolution == "prefer_client"
                    if know_force or not srv_know:
                        UserProfileManager.save_manual_knowledge_summary(inc_know, memory_db_instance)
                        applied_count += 1
                    else:
                        conflicts.append({
                            "entity_type": "user_knowledge",
                            "entity_id": "knowledge_summary",
                            "field": "editable_summary",
                            "item_name": "Срез знаний о пользователе",
                            "old_value": srv_know,
                            "new_value": inc_know,
                            "server_updated_at": None,
                            "client_updated_at": None,
                        })

            if dirty_profiles:
                rp["personas"] = personas
                if deleted_personas:
                    rp["deleted_personas"] = deleted_personas
                else:
                    rp.pop("deleted_personas", None)
                profiles["assistant_user"] = asst
                profiles["rp_settings"] = rp
                UserProfileManager.save_user_profiles(profiles)

                try:
                    personas_mirror = USER_PROFILES_FILE.parent / "user_personas.json"
                    atomic_write_json(personas_mirror, personas)
                except Exception as exc:
                    logger.debug(f"[UserProfileManager] Failed to mirror user_personas.json: {exc}")

                if user_name_changed:
                    try:
                        ConfigManager.update_setting("user_name", str(asst.get("name") or "Пользователь"))
                    except Exception as exc:
                        logger.warning(f"[UserProfileManager] Failed to sync user_name to config.json: {exc}")

            snapshot = UserProfileManager.get_profile_snapshot(
                include_knowledge=True,
                memory_db_instance=memory_db_instance,
            )
            return {
                "applied_count": applied_count,
                "conflicts": conflicts,
                "profile": snapshot,
            }

    @staticmethod
    def get_active_user_persona(is_roleplay: bool = False, session_persona_id: Optional[str] = None) -> Dict[str, Any]:
        profiles = UserProfileManager.load_user_profiles()
        from utils.config_manager import ConfigManager
        app_cfg = ConfigManager.load_config()

        # ДОМЕН 1: Рабочий ассистент (Элария)
        if not is_roleplay:
            asst_user = dict(profiles.get("assistant_user", {"name": "Пользователь", "avatar_path": None, "bio": ""}))
            cfg_name = str(app_cfg.get("user_name", "")).strip()
            # Если имя не дефолтное в конфиге или профиле — берем его
            if asst_user.get("name") in ("Пользователь", "User", "", None) and cfg_name:
                asst_user["name"] = cfg_name
            return asst_user

        # ДОМЕН 2: Ролевая игра (Игрок / Персонажи)
        rp = profiles.get("rp_settings") or {}
        personas = rp.get("personas") or {}
        if session_persona_id and session_persona_id in personas:
            return personas[session_persona_id]

        active_id = rp.get("active_persona_id")
        if active_id and active_id in personas:
            return personas[active_id]
        if personas:
            return next(iter(personas.values()))
        return {"name": "Игрок", "avatar_path": None, "bio": ""}

    @staticmethod
    def get_cached_greeting_ru(char_id: Optional[str], char_name: Optional[str] = None) -> Optional[str]:
        if not char_id and not char_name:
            return None

        # 1. Check in-memory session cache strictly
        if char_id and char_id in UserProfileManager._greetings_cache:
            return UserProfileManager._greetings_cache[char_id]
        if char_name and char_name in UserProfileManager._greetings_cache:
            return UserProfileManager._greetings_cache[char_name]

        CHARACTERS_DIR.mkdir(parents=True, exist_ok=True)
        c_id_lower = str(char_id or "").lower().strip()
        c_name_lower = str(char_name or "").lower().strip()

        # 2. Strict lookup on disk: only files whose identity matches char_id or char_name
        for p in CHARACTERS_DIR.glob("*.json"):
            if p.suffix == ".tmp":
                continue

            p_stem_lower = p.stem.lower()
            matches_filename = (c_id_lower and c_id_lower in p_stem_lower) or (c_name_lower and c_name_lower == p_stem_lower)

            try:
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)

                target = data.get("data", data) if ("spec" in data or "data" in data) else data
                disk_id = str(target.get("id") or data.get("id") or "").lower().strip()
                disk_name = str(target.get("name") or data.get("name") or "").lower().strip()

                matches_meta = (c_id_lower and c_id_lower == disk_id) or (c_name_lower and c_name_lower == disk_name)

                # STRICT GUARD: Read greeting strictly if filename or internal metadata matches the requested card
                if matches_filename or matches_meta:
                    val = target.get("first_mes_ru") or data.get("first_mes_ru")
                    if val and str(val).strip():
                        res = str(val).strip()
                        if char_id:
                            UserProfileManager._greetings_cache[char_id] = res
                        if char_name:
                            UserProfileManager._greetings_cache[char_name] = res
                        return res
            except Exception:
                continue

        return None

    @staticmethod
    def save_character_greeting_ru(char_id: str, ru_text: str, char_data: Optional[Dict[str, Any]] = None) -> bool:
        if not ru_text or (not char_id and not char_data):
            return False

        effective_id = char_id or (char_data.get("id") if char_data else "character")
        target_path = CHARACTERS_DIR / f"{effective_id}.json"
        CHARACTERS_DIR.mkdir(parents=True, exist_ok=True)

        card_obj = {}
        if target_path.exists():
            try:
                with open(target_path, "r", encoding="utf-8") as f:
                    card_obj = json.load(f)
            except Exception:
                card_obj = {}

        card_obj["first_mes_ru"] = ru_text
        if "data" in card_obj and isinstance(card_obj["data"], dict):
            card_obj["data"]["first_mes_ru"] = ru_text

        return atomic_write_json(target_path, card_obj)

    @staticmethod
    def get_effective_dossier_context(
        is_roleplay: bool = False,
        max_tokens: int = 180,
        memory_db_instance: Optional[Any] = None,
    ) -> Optional[str]:
        """
        Возвращает компактный портрет пользователя из user_dossier + 1 строку стиля общения
        (строго для режима Ассистента; для Roleplay всегда возвращает None).
        Исключает дублирование с заполненным вручную assistant_user.bio.
        """
        if is_roleplay:
            return None

        from services.memory_db import (
            DOSSIER_SECTION_LABELS,
            extract_canonical_dossier_sections,
            memory_db as global_memory_db,
        )
        from services.token_budget_manager import TokenBudgetManager

        target_db = memory_db_instance or global_memory_db
        if target_db is None:
            return None

        entries = target_db.get_dossier_entries()
        if not entries:
            return None

        persona = UserProfileManager.get_active_user_persona(is_roleplay=False)
        manual_bio_lower = str(persona.get("bio") or "").strip().lower()

        lines: list[str] = []
        sections = extract_canonical_dossier_sections(entries)
        for key, label in DOSSIER_SECTION_LABELS:
            text_val = sections.get(key, "")
            if not text_val:
                continue
            if manual_bio_lower and text_val.lower() in manual_bio_lower:
                continue
            lines.append(f"- {label}: {text_val}")

        style_val = (entries.get("style_metrics") or {}).get("value")
        if isinstance(style_val, dict) and int(style_val.get("sample_count", 0) or 0) >= 5:
            avg_chars = float(style_val.get("avg_chars", 0.0) or 0.0)
            code_ratio = float(style_val.get("code_ratio", 0.0) or 0.0)
            brevity = "короткие и ёмкие" if avg_chars < 90 else ("развёрнутые" if avg_chars > 260 else "сбалансированные")
            tech = ", высокая плотность кода/терминов" if code_ratio >= 0.45 else ""
            lines.append(f"- Стиль общения: предпочитает {brevity} ответы{tech}")

        if not lines:
            return None

        result_lines: list[str] = []
        for line in lines:
            candidate = "\n".join(result_lines + [line])
            if TokenBudgetManager.estimate_text_tokens(candidate) <= max_tokens:
                result_lines.append(line)
            else:
                break

        return "\n".join(result_lines) if result_lines else None

    @staticmethod
    def get_editable_knowledge_summary(memory_db_instance: Optional[Any] = None) -> str:
        """Прокси к MemoryDB.get_editable_knowledge_summary() для UI настроек."""
        from services.memory_db import memory_db as global_memory_db
        target_db = memory_db_instance or global_memory_db
        if target_db is None:
            return ""
        return target_db.get_editable_knowledge_summary()

    @staticmethod
    def save_manual_knowledge_summary(raw_text: str, memory_db_instance: Optional[Any] = None) -> None:
        """Прокси к MemoryDB.save_manual_knowledge_summary() для UI настроек."""
        from services.memory_db import memory_db as global_memory_db
        target_db = memory_db_instance or global_memory_db
        if target_db is None:
            return
        target_db.save_manual_knowledge_summary(raw_text)


__all__ = ["USER_PROFILES_FILE", "DEFAULT_USER_PROFILES", "UserProfileManager"]
