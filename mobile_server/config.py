"""
Configuration settings for NeonRoute Mobile Server Gateway.
"""

import logging
import os
import secrets
from pathlib import Path
from typing import List, Optional, Tuple

logger = logging.getLogger("NeonRoute.MobileServer.Config")

_CONFIG_TOKEN_KEY = "mobile_auth_token"


class MobileServerConfig:
    """Config for Mobile Server Gateway."""
    HOST: str = os.getenv("NEONROUTE_MOBILE_HOST", "0.0.0.0")
    PORT: int = int(os.getenv("NEONROUTE_MOBILE_PORT", "8000"))
    TIMEOUT: float = float(os.getenv("NEONROUTE_MOBILE_TIMEOUT", "180.0"))
    CORS_ORIGINS: List[str] = ["*"]
    SSL_CERTFILE: Optional[str] = os.getenv("NEONROUTE_MOBILE_SSL_CERT", "").strip() or None
    SSL_KEYFILE: Optional[str] = os.getenv("NEONROUTE_MOBILE_SSL_KEY", "").strip() or None
    AUTH_TOKEN: Optional[str] = os.getenv("NEONROUTE_MOBILE_TOKEN", "").strip() or None
    ALLOW_LOCALHOST_BYPASS: bool = (
        os.getenv("NEONROUTE_MOBILE_LOCALHOST_BYPASS", "1").strip().lower() not in ("0", "false", "no")
    )


settings = MobileServerConfig()


def get_mobile_auth_token(auto_create: bool = True) -> Optional[str]:
    """
    Resolves the Mobile Gateway access token in priority order:
    1. Environment variable NEONROUTE_MOBILE_TOKEN / settings.AUTH_TOKEN
    2. ConfigManager ('mobile_auth_token' in config.json)
    3. Auto-generates and persists a cryptographically random token (outside pytest)
       when auto_create=True.
    """
    env_token = os.getenv("NEONROUTE_MOBILE_TOKEN", "").strip()
    if env_token:
        return env_token
    if settings.AUTH_TOKEN:
        return str(settings.AUTH_TOKEN).strip() or None

    try:
        from utils.config_manager import ConfigManager
        cfg = ConfigManager.load_config() or {}
        cfg_token = str(cfg.get(_CONFIG_TOKEN_KEY) or "").strip()
        if cfg_token:
            return cfg_token
    except Exception as exc:
        logger.debug(f"[MobileConfig] Failed to read token from ConfigManager: {exc}")

    if not auto_create or os.environ.get("PYTEST_CURRENT_TEST"):
        return None

    new_token = secrets.token_urlsafe(24)
    try:
        from utils.config_manager import ConfigManager
        ConfigManager.update_setting(_CONFIG_TOKEN_KEY, new_token)
        logger.info("[MobileConfig] Сгенерирован и сохранён новый токен доступа Mobile Gateway.")
    except Exception as exc:
        logger.warning(f"[MobileConfig] Не удалось сохранить токен в ConfigManager: {exc}")
    return new_token


def regenerate_mobile_auth_token() -> str:
    """Generates a fresh Mobile Gateway token and persists it via ConfigManager."""
    new_token = secrets.token_urlsafe(24)
    settings.AUTH_TOKEN = None
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        from utils.config_manager import ConfigManager
        ConfigManager.update_setting(_CONFIG_TOKEN_KEY, new_token)
    else:
        settings.AUTH_TOKEN = new_token
    return new_token


def resolve_ssl_files(
    certfile: Optional[str] = None,
    keyfile: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """
    Resolves optional HTTPS certificate and private key paths from arguments,
    environment variables (NEONROUTE_MOBILE_SSL_CERT / NEONROUTE_MOBILE_SSL_KEY),
    or config.json (mobile_ssl_certfile / mobile_ssl_keyfile).
    Returns (cert_path, key_path, warning_message).
    """
    raw_cert = (certfile if certfile is not None else settings.SSL_CERTFILE) or ""
    raw_key = (keyfile if keyfile is not None else settings.SSL_KEYFILE) or ""
    raw_cert = str(raw_cert).strip()
    raw_key = str(raw_key).strip()

    if not raw_cert and not raw_key:
        try:
            from utils.config_manager import ConfigManager
            cfg = ConfigManager.load_config() or {}
            raw_cert = str(cfg.get("mobile_ssl_certfile") or "").strip()
            raw_key = str(cfg.get("mobile_ssl_keyfile") or "").strip()
        except Exception:
            pass

    if not raw_cert and not raw_key:
        return None, None, None

    if bool(raw_cert) != bool(raw_key):
        return (
            None,
            None,
            "Указан только один из файлов HTTPS (требуются оба: ssl_certfile и ssl_keyfile). Запуск по HTTP.",
        )

    try:
        import config as app_config
        base_dir = Path(getattr(app_config, "BASE_DIR", "."))
    except Exception:
        base_dir = Path(".")

    cert_p = Path(raw_cert)
    if not cert_p.is_absolute():
        cert_p = base_dir / cert_p
    key_p = Path(raw_key)
    if not key_p.is_absolute():
        key_p = base_dir / key_p

    if not cert_p.is_file() or not key_p.is_file():
        return (
            None,
            None,
            f"Файл сертификата или ключа HTTPS не найден (cert={cert_p}, key={key_p}). Запуск по HTTP.",
        )

    return str(cert_p.resolve()), str(key_p.resolve()), None


def is_https_enabled(
    certfile: Optional[str] = None,
    keyfile: Optional[str] = None,
) -> bool:
    cert_p, key_p, _ = resolve_ssl_files(certfile=certfile, keyfile=keyfile)
    return bool(cert_p and key_p)
