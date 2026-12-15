"""
User profile, RP player personas, and user knowledge routes for NeonRoute Mobile.
"""

import asyncio
import logging
from fastapi import APIRouter, HTTPException

from mobile_server.schemas import (
    ProfileResponse,
    ProfileSyncRequest,
    ProfileSyncResponse,
)
from services.user_profile_manager import UserProfileManager

logger = logging.getLogger("NeonRoute.MobileServer.Profile")
router = APIRouter()


@router.get("", response_model=ProfileResponse)
async def get_user_profile() -> ProfileResponse:
    """
    Возвращает текущий профиль пользователя (assistant_user), имя ассистента (read-only),
    РП-персон игрока (rp_settings) и накопленные сведения из MemoryDB (user_knowledge).
    """
    snapshot = await asyncio.to_thread(UserProfileManager.get_profile_snapshot, True)
    return ProfileResponse(**snapshot)


@router.put("", response_model=ProfileSyncResponse)
async def update_user_profile(req: ProfileSyncRequest) -> ProfileSyncResponse:
    """
    Обновляет профиль пользователя / РП-персоны через merge_profile_sync с проверкой конфликтов.
    """
    try:
        result = await asyncio.to_thread(
            UserProfileManager.merge_profile_sync,
            req.model_dump(exclude_unset=True),
        )
        return ProfileSyncResponse(
            success=(len(result["conflicts"]) == 0),
            applied_count=result["applied_count"],
            conflicts=result["conflicts"],
            profile=ProfileResponse(**result["profile"]),
        )
    except Exception as exc:
        logger.error(f"[MobileProfile] PUT /api/profile failed: {exc}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to update profile: {exc}")


@router.post("/sync", response_model=ProfileSyncResponse)
async def sync_user_profile(req: ProfileSyncRequest) -> ProfileSyncResponse:
    """
    Двусторонняя синхронизация профиля пользователя и РП-персон между ПК и APK
    с возвратом списка конфликтов (без молчаливой перезаписи).
    """
    try:
        result = await asyncio.to_thread(
            UserProfileManager.merge_profile_sync,
            req.model_dump(exclude_unset=True),
        )
        return ProfileSyncResponse(
            success=(len(result["conflicts"]) == 0),
            applied_count=result["applied_count"],
            conflicts=result["conflicts"],
            profile=ProfileResponse(**result["profile"]),
        )
    except Exception as exc:
        logger.error(f"[MobileProfile] POST /api/profile/sync failed: {exc}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to sync profile: {exc}")
