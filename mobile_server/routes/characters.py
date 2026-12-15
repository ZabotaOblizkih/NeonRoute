"""
Character card gallery and bidirectional sync routes for Roleplay mode.
"""

import asyncio
import logging
from pathlib import Path
from typing import List
from fastapi import APIRouter, HTTPException, Query

from config import CHARACTERS_DIR
from services.tavern_parser import CharacterCard, TavernParser
from mobile_server.schemas import (
    CharacterCreateRequest,
    CharacterMutationResponse,
    CharacterSummary,
    CharacterSyncRequest,
    CharacterSyncResponse,
    CharacterUpdateRequest,
)

logger = logging.getLogger("NeonRoute.MobileServer.Characters")
router = APIRouter()


def _card_to_summary(card: CharacterCard, json_path: Path, updated_at: str = "") -> CharacterSummary:
    cid = json_path.stem
    archetype = getattr(card, "archetype_label", "Персонаж")

    desc = (card.description_ru or card.description or "").strip()
    personality = (card.personality_ru or card.personality or "").strip() or None
    scenario = (card.scenario_ru or card.scenario or "").strip() or None
    first_mes = (card.first_mes_ru or card.first_mes or "").strip() or None
    mes_example = (card.mes_example_ru or card.mes_example or "").strip() or None
    visual_dna = (getattr(card, "visual_dna", "") or "").strip() or None
    scenery_dna = (getattr(card, "scenery_dna", "") or "").strip() or None
    system_prompt = (getattr(card, "system_prompt", "") or "").strip() or None
    tags = [str(t) for t in card.tags] if isinstance(card.tags, (list, tuple)) else []
    eff_updated = updated_at or TavernParser.get_card_updated_at(card, json_path)

    return CharacterSummary(
        id=cid,
        name=card.name,
        avatar_url=f"/media/character-avatar/{cid}",
        archetype=archetype,
        author=getattr(card, "creator_notes", None) or "Авторский канон",
        description=desc or "Персонаж для ролевого диалога",
        personality=personality,
        scenario=scenario,
        first_mes=first_mes,
        mes_example=mes_example,
        visual_dna=visual_dna,
        scenery_dna=scenery_dna,
        system_prompt=system_prompt,
        is_male=bool(getattr(card, "is_male", False)),
        tags=tags,
        updated_at=eff_updated or None,
    )


def _scan_characters_sync() -> List[CharacterSummary]:
    """Scans CHARACTERS_DIR and parses valid character cards."""
    results: List[CharacterSummary] = []
    if not CHARACTERS_DIR.exists():
        return results

    for p in sorted(CHARACTERS_DIR.glob("*.json"), key=lambda f: f.name.lower()):
        try:
            card = TavernParser.parse_file(p)
            if not card or not card.name:
                continue
            results.append(_card_to_summary(card, p))
        except Exception:
            continue

    return results


@router.get("", response_model=List[CharacterSummary])
async def list_characters() -> List[CharacterSummary]:
    """Returns list of character cards for the mobile gallery."""
    return await asyncio.to_thread(_scan_characters_sync)


@router.get("/{character_id}", response_model=CharacterSummary)
async def get_character(character_id: str) -> CharacterSummary:
    """Returns detailed character card metadata by ID."""
    def _load_one():
        p = TavernParser._resolve_card_in_dir(character_id, CHARACTERS_DIR)
        if not p or not p.exists():
            return None
        card = TavernParser.parse_file(p)
        if not card:
            return None
        return _card_to_summary(card, p)

    res = await asyncio.to_thread(_load_one)
    if res is None:
        raise HTTPException(status_code=404, detail="Character not found")
    return res


@router.post("", response_model=CharacterMutationResponse)
async def create_character(req: CharacterCreateRequest) -> CharacterMutationResponse:
    """Creates a new chara_card_v2 JSON card in CHARACTERS_DIR."""
    clean_name = (req.name or "").strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Character name must not be empty")

    def _create():
        if req.id:
            existing = TavernParser._resolve_card_in_dir(req.id, CHARACTERS_DIR)
            if existing is not None:
                raise HTTPException(status_code=409, detail=f"Character '{req.id}' already exists")
        card, jpath, _ = TavernParser.upsert_character_card(
            req.id,
            req.model_dump(exclude_none=True),
            characters_dir=CHARACTERS_DIR,
        )
        return _card_to_summary(card, jpath)

    summary = await asyncio.to_thread(_create)
    return CharacterMutationResponse(
        success=True,
        character_id=summary.id,
        message="Персонаж создан",
        character=summary,
    )


@router.put("/{character_id}", response_model=CharacterMutationResponse)
async def update_character(character_id: str, req: CharacterUpdateRequest) -> CharacterMutationResponse:
    """Updates an existing character card preserving desktop fields (translations, lore, companions) and checking conflicts."""
    def _update():
        existing_path = TavernParser._resolve_card_in_dir(character_id, CHARACTERS_DIR)
        if existing_path is None or not existing_path.exists():
            raise HTTPException(status_code=404, detail="Character not found")
        payload = req.model_dump(exclude_unset=True)
        payload["id"] = existing_path.stem
        res = TavernParser.sync_characters_batch(
            [payload],
            characters_dir=CHARACTERS_DIR,
            resolution="prefer_client" if req.force_overwrite else "manual",
        )
        summary = next(
            (_card_to_summary(c, p, ts) for c, p, ts in res["cards"] if p.stem == existing_path.stem),
            None,
        )
        return CharacterMutationResponse(
            success=(len(res["conflicts"]) == 0),
            character_id=existing_path.stem,
            message="Конфликт изменений" if res["conflicts"] else "Персонаж обновлён",
            character=summary,
            conflicts=res["conflicts"],
        )

    return await asyncio.to_thread(_update)


@router.delete("/{character_id}", response_model=CharacterMutationResponse)
async def delete_character(
    character_id: str,
    base_updated_at: str = Query(default=""),
    force_overwrite: bool = Query(default=False),
) -> CharacterMutationResponse:
    """Deletes a character card from CHARACTERS_DIR with conflict check and tombstone recording."""
    def _delete():
        existing_path = TavernParser._resolve_card_in_dir(character_id, CHARACTERS_DIR)
        if existing_path is None or not existing_path.exists():
            raise HTTPException(status_code=404, detail="Character not found")
        res = TavernParser.sync_characters_batch(
            [
                {
                    "id": existing_path.stem,
                    "deleted": True,
                    "base_updated_at": base_updated_at or None,
                    "force_overwrite": force_overwrite,
                }
            ],
            characters_dir=CHARACTERS_DIR,
            resolution="prefer_client" if force_overwrite else "manual",
        )
        if res["conflicts"]:
            return CharacterMutationResponse(
                success=False,
                character_id=existing_path.stem,
                message="Конфликт удаления персонажа",
                conflicts=res["conflicts"],
            )
        return CharacterMutationResponse(
            success=True,
            character_id=existing_path.stem,
            message="Персонаж удалён",
        )

    return await asyncio.to_thread(_delete)


@router.post("/sync", response_model=CharacterSyncResponse)
async def sync_characters(req: CharacterSyncRequest) -> CharacterSyncResponse:
    """
    Двусторонняя синхронизация РП-персонажей между APK и ПК (CHARACTERS_DIR)
    с проверкой updated_at, сохранением десктопных полей и возвратом конфликтов.
    """
    def _sync():
        items = [item.model_dump(exclude_unset=True) for item in req.characters]
        res = TavernParser.sync_characters_batch(
            items,
            characters_dir=CHARACTERS_DIR,
            resolution=req.resolution,
        )
        summaries = [_card_to_summary(c, p, ts) for c, p, ts in res["cards"]]
        return CharacterSyncResponse(
            success=(len(res["conflicts"]) == 0),
            added_count=res["added_count"],
            updated_count=res["updated_count"],
            deleted_count=res["deleted_count"],
            conflicts=res["conflicts"],
            characters=summaries,
            deleted_ids=res["deleted_ids"],
        )

    return await asyncio.to_thread(_sync)

