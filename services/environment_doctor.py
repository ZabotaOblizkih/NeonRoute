import sys
import time
import shutil
import logging
import subprocess
import importlib.util
from pathlib import Path
from typing import List, Dict, Any, Optional
from PyQt6.QtCore import QThread, pyqtSignal
from utils.file_utils import get_python_cli_executable

logger = logging.getLogger("NeonRoute.EnvironmentDoctor")

DEPENDENCY_CATALOG: Dict[str, Dict[str, Any]] = {
    "git": {
        "type": "binary",
        "name": "Git (Система версионирования)",
        "description": "Позволяет делать мгновенные бэкапы проекта, откатывать ошибки генерации за миллисекунды и сохранять историю правок.",
        "consequence": "Без Git система будет использовать стандартные ZIP-архивы.",
        "install_guide": "Установите Git с git-scm.com либо скопируйте папку MinGit в NeonRoute/tools/git",
        "is_critical": False,
    },
    "pygame": {
        "type": "python",
        "package": "pygame",
        "name": "Pygame (Игровой 2D-движок)",
        "description": "Необходим Инженеру для создания 2D-игр, физических симуляций и интерактивных анимаций.",
        "consequence": "Инженер не сможет запускать и тестировать созданные 2D-игры.",
        "is_critical": False,
    },
    "customtkinter": {
        "type": "python",
        "package": "customtkinter",
        "name": "CustomTkinter (Современный графический интерфейс)",
        "description": "Используется Инженером для создания современных оконных программ, панелей управления и интерфейсов для баз данных SQLite в стиле NeonRoute.",
        "consequence": "Оконные приложения будут создаваться на стандартном базовом интерфейсе Tkinter.",
        "is_critical": False,
    },
    "openpyxl": {
        "type": "python",
        "package": "openpyxl",
        "name": "OpenPyXL (Работа с таблицами Excel)",
        "description": "Требуется для создания и модификации таблиц .xlsx, автоматических смет и отчётов с формулами.",
        "consequence": "Генерация Excel-документов будет недоступна.",
        "is_critical": False,
    },
    "docx": {
        "type": "python",
        "package": "python-docx",
        "name": "Python-Docx (Работа с документами Word)",
        "description": "Используется для генерации текстовых документов .docx, приказов и договоров с форматированием.",
        "consequence": "Генерация Word-документов будет недоступна.",
        "is_critical": False,
    },
}

VOICE_DEPENDENCY_CATALOG: Dict[str, Dict[str, Any]] = {
    "torch": {
        "type": "python",
        "package": "torch",
        "extra_pip_args": ["--index-url", "https://download.pytorch.org/whl/cpu"],
        "name": "PyTorch (CPU-only)",
        "description": "Необходим для локального синтеза речи Silero TTS v5 на CPU.",
        "consequence": "Локальная озвучка Silero TTS v5 будет недоступна.",
        "is_critical": False,
    },
    "onnxruntime": {
        "type": "python",
        "package": "onnxruntime",
        "name": "ONNX Runtime (CPU)",
        "description": "Необходим для быстрого распознавания речи GigaAM на CPU.",
        "consequence": "Основной движок распознавания речи GigaAM будет недоступен.",
        "is_critical": False,
    },
    "faster_whisper": {
        "type": "python",
        "package": "faster-whisper",
        "name": "Faster-Whisper (CPU int8)",
        "description": "Резервный движок распознавания речи на CPU.",
        "consequence": "Резервный голосовой ввод будет недоступен.",
        "is_critical": False,
    },
    "sounddevice": {
        "type": "python",
        "package": "sounddevice",
        "name": "SoundDevice (Захват микрофона)",
        "description": "Необходим для записи речи с микрофона на ПК.",
        "consequence": "Голосовой ввод на ПК будет недоступен.",
        "is_critical": False,
    },
    "scipy": {
        "type": "python",
        "package": "scipy",
        "name": "SciPy (Обработка сигнала Silero TTS)",
        "description": "Требуется для внутреннего модуля package_utils внутри весов Silero TTS v5.",
        "consequence": "Озвучка Silero TTS v5 завершится ошибкой импорта scipy.",
        "is_critical": False,
    },
}


class PipInstallWorker(QThread):
    progress = pyqtSignal(str)
    finished = pyqtSignal(bool, str)

    def __init__(
        self,
        packages: List[str],
        *,
        package_extra_args: Optional[Dict[str, List[str]]] = None,
        download_voice_models: bool = False,
    ):
        super().__init__()
        self.packages = packages
        self.package_extra_args = package_extra_args or {}
        self.download_voice_models = download_voice_models

    def run(self):
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
        py_exe = get_python_cli_executable()
        for pkg in self.packages:
            logger.info(f"[EnvironmentDoctor] Запуск установки pip: {pkg}...")
            self.progress.emit(f"Установка {pkg}...")
            extra = list(self.package_extra_args.get(pkg, []))
            cmd = [py_exe, "-m", "pip", "install", "--default-timeout", "60", "--retries", "3", *extra, pkg]
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=flags
                )
                out, _ = proc.communicate()
                if proc.returncode != 0:
                    err_msg = f"Ошибка установки {pkg}:\n{out}"
                    logger.error(f"[EnvironmentDoctor] {err_msg}")
                    self.finished.emit(False, err_msg)
                    return
                logger.info(f"[EnvironmentDoctor] ✅ Пакет {pkg} успешно установлен.")
            except Exception as e:
                err_msg = f"Сбой запуска процесса pip: {e}"
                logger.error(f"[EnvironmentDoctor] {err_msg}")
                self.finished.emit(False, err_msg)
                return

        if self.download_voice_models:
            dl_script = Path(__file__).resolve().parent.parent / "scripts" / "download_voice_models.py"
            if dl_script.is_file():
                self.progress.emit("Проверка и загрузка весов голосового контура...")
                try:
                    subprocess.run(
                        [py_exe, str(dl_script), "--if-missing", "--with-ffmpeg"],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        creationflags=flags,
                        timeout=300,
                    )
                except Exception as dl_err:
                    logger.warning(f"[EnvironmentDoctor] Предупреждение загрузки голосовых моделей: {dl_err}")

        EnvironmentDoctor.reset_cache()
        self.finished.emit(True, "Все выбранные компоненты успешно установлены!")

class EnvironmentDoctor:
    _cached_missing: Optional[List[Dict[str, Any]]] = None

    @classmethod
    def reset_cache(cls) -> None:
        """Сброс кэша аудита окружения."""
        cls._cached_missing = None

    @classmethod
    def check_missing(cls, verbose: bool = True, force_refresh: bool = False) -> List[Dict[str, Any]]:
        if not force_refresh and cls._cached_missing is not None:
            return list(cls._cached_missing)

        t_start = time.perf_counter()
        missing = []

        for key, meta in DEPENDENCY_CATALOG.items():
            if meta["type"] == "binary":
                bundled_git = Path("tools/git/cmd/git.exe").resolve()
                bundled_git_bin = Path("tools/git/bin/git.exe").resolve()
                if not bundled_git.is_file() and not bundled_git_bin.is_file() and not shutil.which("git"):
                    missing.append({**meta, "key": key})
            elif meta["type"] == "python":
                spec = importlib.util.find_spec(key)
                if spec is None:
                    missing.append({**meta, "key": key})

        elapsed_ms = (time.perf_counter() - t_start) * 1000.0

        if verbose:
            if not missing:
                logger.info(
                    f"[EnvironmentDoctor] ✅ Все компоненты окружения в наличии "
                    f"({len(DEPENDENCY_CATALOG)} проверено за {elapsed_ms:.2f} мс)."
                )
            else:
                git_missing = [m for m in missing if m.get("key") == "git"]
                other_missing = [m for m in missing if m.get("key") != "git"]

                if git_missing:
                    logger.info(
                        f"[EnvironmentDoctor] ℹ️ Git не обнаружен в системе (опциональный компонент для режима Инженера)."
                    )
                if other_missing:
                    names = [f"{m['name']} ({m['key']})" for m in other_missing]
                    logger.warning(
                        f"[EnvironmentDoctor] ⚠️ Обнаружено отсутствие {len(other_missing)} компонентов "
                        f"(сканирование заняло {elapsed_ms:.2f} мс): {', '.join(names)}"
                    )

        cls._cached_missing = list(missing)
        return missing

    @classmethod
    def check_missing_voice(cls) -> List[Dict[str, Any]]:
        """Checks optional CPU voice dependencies without blocking app startup."""
        missing: List[Dict[str, Any]] = []
        for key, meta in VOICE_DEPENDENCY_CATALOG.items():
            if importlib.util.find_spec(key) is None:
                missing.append({**meta, "key": key})
        return missing

    @classmethod
    def create_voice_install_worker(cls) -> Optional[PipInstallWorker]:
        """Creates a PipInstallWorker for missing CPU voice packages + on-demand weights."""
        missing = cls.check_missing_voice()
        packages = [m["package"] for m in missing]
        extra_args = {
            m["package"]: m["extra_pip_args"]
            for m in missing
            if m.get("extra_pip_args")
        }
        return PipInstallWorker(
            packages,
            package_extra_args=extra_args,
            download_voice_models=True,
        )
