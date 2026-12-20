"""Local BYOK secret storage for NeonRoute.

Secrets are stored outside of git in a small encrypted vault file under the
application data directory.  On Windows the payload is protected with the
current user's DPAPI credentials (``CryptProtectData``), so copying the file to
another account or machine does not reveal its contents.  The vault never
writes plaintext secrets, and empty values are ignored to protect an existing
key from accidental overwrites by settings forms.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import tempfile
import threading
from ctypes import POINTER, Structure, byref
from pathlib import Path
from typing import Any, Dict, Optional

from config import DATA_DIR


logger = logging.getLogger("NeonRoute.SecretVault")

# The path is intentionally a module-level constant so tests can redirect the
# vault to tmp_path without touching the real application data directory.
VAULT_FILE = DATA_DIR / "secrets" / "neonroute_vault.bin"

TAVILY_SECRET_NAME = "tavily_api_key"
TAVILY_ENV_VAR = "TAVILY_API_KEY"

_VAULT_LOCK = threading.RLock()


class VaultUnavailableError(RuntimeError):
    """Raised when no supported local encryption backend is available."""


if os.name == "nt":  # pragma: no cover - exercised on Windows CI/production
    from ctypes import wintypes

    class _DataBlob(Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", POINTER(ctypes.c_char)),
        ]

    _CRYPTPROTECT_UI_FORBIDDEN = 0x01

    def _protect_bytes(payload: bytes) -> bytes:
        """Encrypts bytes for the current Windows user via DPAPI."""
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        source = ctypes.create_string_buffer(payload)
        blob_in = _DataBlob(
            len(payload),
            ctypes.cast(source, POINTER(ctypes.c_char)),
        )
        blob_out = _DataBlob()
        result = crypt32.CryptProtectData(
            byref(blob_in),
            None,
            None,
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            byref(blob_out),
        )
        if not result:
            raise VaultUnavailableError("DPAPI encryption failed")
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            kernel32.LocalFree(blob_out.pbData)

    def _unprotect_bytes(payload: bytes) -> bytes:
        """Decrypts bytes previously protected by :func:`_protect_bytes`."""
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        source = ctypes.create_string_buffer(payload)
        blob_in = _DataBlob(
            len(payload),
            ctypes.cast(source, POINTER(ctypes.c_char)),
        )
        blob_out = _DataBlob()
        result = crypt32.CryptUnprotectData(
            byref(blob_in),
            None,
            None,
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            byref(blob_out),
        )
        if not result:
            raise VaultUnavailableError("DPAPI decryption failed")
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            kernel32.LocalFree(blob_out.pbData)

else:  # pragma: no cover - NeonRoute targets Windows; keep imports safe elsewhere
    def _protect_bytes(payload: bytes) -> bytes:
        raise VaultUnavailableError(
            "secure local vault requires Windows DPAPI; use TAVILY_API_KEY env on this platform"
        )

    def _unprotect_bytes(payload: bytes) -> bytes:
        raise VaultUnavailableError(
            "secure local vault requires Windows DPAPI; use TAVILY_API_KEY env on this platform"
        )


def get_vault_path() -> Path:
    """Returns the current vault file path (tests may monkeypatch ``VAULT_FILE``)."""
    return Path(VAULT_FILE)


def _vault_path_exists() -> bool:
    try:
        return get_vault_path().is_file()
    except OSError:
        return False


def _read_vault(path: Optional[Path] = None) -> Dict[str, str]:
    target = Path(path) if path is not None else get_vault_path()
    if not target.is_file():
        return {}
    try:
        encrypted = target.read_bytes()
    except OSError as exc:
        logger.warning("[SecretVault] vault file could not be read (%s)", type(exc).__name__)
        return {}
    if not encrypted:
        return {}
    try:
        decrypted = _unprotect_bytes(encrypted)
        raw = json.loads(decrypted.decode("utf-8"))
    except (VaultUnavailableError, ValueError, UnicodeDecodeError) as exc:
        logger.warning(
            "[SecretVault] vault could not be decrypted (%s); ignoring stored secrets",
            type(exc).__name__,
        )
        return {}
    if not isinstance(raw, dict):
        logger.warning("[SecretVault] vault payload is not an object; ignoring stored secrets")
        return {}
    clean: Dict[str, str] = {}
    for key, value in raw.items():
        name = str(key or "").strip()
        secret = str(value or "").strip()
        if name and secret:
            clean[name] = secret
    return clean


def _write_vault(data: Dict[str, str], path: Optional[Path] = None) -> None:
    target = Path(path) if path is not None else get_vault_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    clean = {
        str(key).strip(): str(value).strip()
        for key, value in data.items()
        if str(key).strip() and str(value).strip()
    }
    payload = json.dumps(clean, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    encrypted = _protect_bytes(payload)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encrypted)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(temp_name, target)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


class SecretVault:
    """Tiny encrypted key/value store used for BYOK credentials."""

    backend = "vault"

    def __init__(self, path: Optional[os.PathLike[str] | str] = None) -> None:
        self._path = Path(path) if path is not None else None

    def _target_path(self) -> Path:
        return self._path if self._path is not None else get_vault_path()

    def _read(self) -> Dict[str, str]:
        return _read_vault(self._path)

    def _write(self, data: Dict[str, str]) -> None:
        _write_vault(data, self._path)

    def get(self, name: str) -> str:
        key = str(name or "").strip()
        if not key:
            return ""
        with _VAULT_LOCK:
            return self._read().get(key, "")

    def set(self, name: str, value: str) -> bool:
        """Stores a secret. Empty values never overwrite an existing entry."""
        key = str(name or "").strip()
        secret = str(value or "").strip()
        if not key or not secret:
            return False
        with _VAULT_LOCK:
            data = self._read()
            data[key] = secret
            self._write(data)
        return True

    def delete(self, name: str) -> bool:
        key = str(name or "").strip()
        if not key:
            return False
        with _VAULT_LOCK:
            data = self._read()
            if key not in data:
                return False
            data.pop(key, None)
            if data:
                self._write(data)
            else:
                try:
                    path = self._target_path()
                    if path.exists():
                        path.unlink()
                except OSError as exc:
                    logger.warning(
                        "[SecretVault] could not remove empty vault (%s)",
                        type(exc).__name__,
                    )
                    return False
        return True

    def has(self, name: str) -> bool:
        return bool(self.get(name))


def mask_secret(secret: str) -> str:
    """Returns a UI/log-safe mask such as ``tvly-***...``."""
    value = str(secret or "").strip()
    if not value:
        return ""
    head = value.split("-", 1)[0].lower() if "-" in value[:12] else ""
    if head in ("tvly", "sk", "pk", "key", "api"):
        return f"{head}-***..."
    return "***..."


def _vault() -> SecretVault:
    return SecretVault()


def save_tavily_key(value: str) -> bool:
    """Saves a Tavily key to the encrypted vault; empty input is a no-op."""
    cleaned = str(value or "").strip()
    if not cleaned:
        return False
    return _vault().set(TAVILY_SECRET_NAME, cleaned)


def load_tavily_key() -> str:
    """Returns the vault-stored Tavily key (never logs its value)."""
    return _vault().get(TAVILY_SECRET_NAME)


def clear_tavily_key() -> bool:
    """Removes the vault-stored Tavily key."""
    return _vault().delete(TAVILY_SECRET_NAME)


def get_tavily_key() -> str:
    """Resolves the effective Tavily key: environment variable has priority."""
    env_key = str(os.environ.get(TAVILY_ENV_VAR, "") or "").strip()
    if env_key:
        return env_key
    return load_tavily_key()


def get_tavily_key_info() -> Dict[str, Any]:
    """Returns source metadata and a masked value for UI/status surfaces."""
    env_key = str(os.environ.get(TAVILY_ENV_VAR, "") or "").strip()
    vault_configured = bool(load_tavily_key())
    if env_key:
        return {
            "configured": True,
            "source": "env",
            "masked": mask_secret(env_key),
            "vault_configured": vault_configured,
            "env_override": True,
        }
    if vault_configured:
        return {
            "configured": True,
            "source": "vault",
            "masked": mask_secret(load_tavily_key()),
            "vault_configured": True,
            "env_override": False,
        }
    return {
        "configured": False,
        "source": "none",
        "masked": "",
        "vault_configured": False,
        "env_override": False,
    }


def vault_exists() -> bool:
    """True when the encrypted vault file currently exists."""
    return _vault_path_exists()


__all__ = [
    "VAULT_FILE",
    "TAVILY_SECRET_NAME",
    "TAVILY_ENV_VAR",
    "SecretVault",
    "VaultUnavailableError",
    "clear_tavily_key",
    "get_tavily_key",
    "get_tavily_key_info",
    "get_vault_path",
    "load_tavily_key",
    "mask_secret",
    "save_tavily_key",
    "vault_exists",
]
