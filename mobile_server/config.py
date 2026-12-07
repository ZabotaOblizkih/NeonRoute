"""
Configuration settings for NeonRoute Mobile Server Gateway.
"""

import logging
import os
from pathlib import Path
from typing import List, Optional, Tuple

logger = logging.getLogger("NeonRoute.MobileServer.Config")


class MobileServerConfig:
    """Config for Mobile Server Gateway."""
    HOST: str = os.getenv("NEONROUTE_MOBILE_HOST", "0.0.0.0")
    PORT: int = int(os.getenv("NEONROUTE_MOBILE_PORT", "8000"))
    TIMEOUT: float = float(os.getenv("NEONROUTE_MOBILE_TIMEOUT", "180.0"))
    CORS_ORIGINS: List[str] = ["*"]
    SSL_CERTFILE: Optional[str] = os.getenv("NEONROUTE_MOBILE_SSL_CERT", "").strip() or None
    SSL_KEYFILE: Optional[str] = os.getenv("NEONROUTE_MOBILE_SSL_KEY", "").strip() or None


settings = MobileServerConfig()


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
