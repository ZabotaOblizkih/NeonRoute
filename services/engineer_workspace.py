"""Общая рабочая папка режима «Инженер».

Папка принадлежит режиму, а не отдельному диалогу: новые диалоги сразу
продолжают работу с текущим проектом. Пользователь может выбрать другую
существующую папку; выбор сохраняется в config.json.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import config
from utils.config_manager import ConfigManager

logger = logging.getLogger("NeonRoute.EngineerWorkspace")


class EngineerWorkspaceError(RuntimeError):
    """Рабочая папка инженера недоступна или не прошла проверку."""


class EngineerWorkspace:
    CONFIG_KEY = "engineer_workspace_dir"
    DEFAULT_PROJECT_NAME = "default"

    @classmethod
    def default_dir(cls) -> Path:
        """Стандартная папка проекта относительно расположения программы."""
        return (Path(config.WORKSPACE_DIR) / "projects" / cls.DEFAULT_PROJECT_NAME).resolve()

    @classmethod
    def _saved_value(cls) -> str:
        try:
            cfg = ConfigManager.load_config()
        except Exception as exc:
            logger.warning("[EngineerWorkspace] Не удалось прочитать config.json: %s", exc)
            return ""
        return str(cfg.get(cls.CONFIG_KEY) or "").strip()

    @classmethod
    def _resolve_saved_path(cls, raw: str) -> Path:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = Path(config.BASE_DIR) / path
        return path.resolve()

    @classmethod
    def get_workspace_dir(cls, create: bool = False) -> Path:
        """Вернуть текущую рабочую папку.

        Отсутствующая пользовательская папка не подменяется стандартной:
        иначе агент может начать работу не с тем проектом. Для стандартной
        папки допускается ленивое создание при ``create=True``.
        """
        raw = cls._saved_value()
        if raw:
            path = cls._resolve_saved_path(raw)
            if not path.is_dir():
                raise EngineerWorkspaceError(f"Рабочая папка недоступна: {path}")
            return path

        path = cls.default_dir()
        if create:
            if not path.exists():
                cls._migrate_single_legacy_project(path)
            try:
                path.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise EngineerWorkspaceError(
                    f"Не удалось создать рабочую папку {path}: {exc}"
                ) from exc
        return path

    @classmethod
    def _migrate_single_legacy_project(cls, default_path: Path) -> bool:
        """Однократно перенести единственный старый проект в ``default``.

        Несколько старых папок не сливаются: пользователь выбирает нужную
        кнопкой. Переименование выполняется только при отсутствии целевой
        папки и в пределах одного каталога ``projects``.
        """
        projects_dir = default_path.parent
        if default_path.exists() or not projects_dir.is_dir():
            return False
        try:
            legacy_dirs = [
                item for item in projects_dir.iterdir()
                if item.is_dir() and item.name != cls.DEFAULT_PROJECT_NAME
            ]
        except OSError as exc:
            logger.warning("[EngineerWorkspace] Не удалось просканировать старые проекты: %s", exc)
            return False
        if len(legacy_dirs) != 1:
            return False
        try:
            legacy_dirs[0].rename(default_path)
        except OSError as exc:
            logger.warning(
                "[EngineerWorkspace] Не удалось перенести старый проект %s в default: %s",
                legacy_dirs[0],
                exc,
            )
            return False
        logger.info(
            "[EngineerWorkspace] Старый проект %s перенесён в общую папку %s",
            legacy_dirs[0],
            default_path,
        )
        return True

    @classmethod
    def validate_candidate(cls, path: str | Path) -> Path:
        """Проверить папку, выбранную пользователем для работы инженера."""
        raw = str(path or "").strip()
        if not raw:
            raise EngineerWorkspaceError("Рабочая папка не выбрана.")
        try:
            candidate = Path(raw).expanduser().resolve()
        except (OSError, RuntimeError) as exc:
            raise EngineerWorkspaceError(f"Некорректный путь к папке: {exc}") from exc
        if not candidate.exists():
            raise EngineerWorkspaceError(f"Папка не найдена: {candidate}")
        if not candidate.is_dir():
            raise EngineerWorkspaceError(f"Это не папка: {candidate}")
        if candidate.parent == candidate:
            raise EngineerWorkspaceError("Нельзя выбрать корень диска как рабочую папку.")
        if not os.access(candidate, os.W_OK):
            raise EngineerWorkspaceError(f"Папка недоступна для записи: {candidate}")

        denied_roots: list[Path] = []
        if os.name == "nt":
            for env_name in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
                env_value = os.environ.get(env_name)
                if env_value:
                    denied_roots.append(Path(env_value))
        for denied in denied_roots:
            try:
                denied_resolved = denied.resolve()
                candidate.relative_to(denied_resolved)
            except (OSError, ValueError):
                continue
            raise EngineerWorkspaceError(
                f"Системная папка не может быть рабочей папкой инженера: {candidate}"
            )
        return candidate

    @classmethod
    def _to_setting_value(cls, path: Path) -> str:
        candidate = path.resolve()
        if candidate == cls.default_dir():
            return ""
        try:
            relative = candidate.relative_to(Path(config.BASE_DIR).resolve())
        except ValueError:
            return str(candidate)
        return relative.as_posix()

    @classmethod
    def set_workspace_dir(cls, path: str | Path) -> Path:
        """Проверить, запомнить и вернуть новую рабочую папку."""
        candidate = cls.validate_candidate(path)
        ConfigManager.update_setting(cls.CONFIG_KEY, cls._to_setting_value(candidate))
        return candidate

    @classmethod
    def reset_to_default(cls) -> Path:
        """Вернуть стандартную папку и удалить пользовательский выбор."""
        ConfigManager.update_setting(cls.CONFIG_KEY, "")
        return cls.get_workspace_dir(create=True)

    @classmethod
    def is_default(cls) -> bool:
        return not cls._saved_value()


__all__ = ["EngineerWorkspace", "EngineerWorkspaceError"]
