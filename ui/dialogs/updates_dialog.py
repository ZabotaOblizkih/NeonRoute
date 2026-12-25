"""
ui/dialogs/updates_dialog.py
============================
Окно проверки и выборочного применения обновлений NeonRoute (FramelessDialog).
Поддерживает быструю проверку по aggregate_hash, 3-way анализ локальных правок
и безопасное применение выбранных файлов через временную директорию.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from typing import Dict, List, Optional

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QColor, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)
from ui.common.isolated_frameless_dialog import IsolatedFramelessDialog
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FluentIcon as FIF,
    FluentTitleBar,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    SmoothScrollDelegate,
    SubtitleLabel,
    SwitchButton,
)

from config import APP_VERSION, BASE_DIR
from services.integrity_service import (
    FileUpdateStatus,
    ThreeWayFileEntry,
    ThreeWayReport,
    UpdateApplyResult,
    get_last_integrity_report,
    get_rollback_snapshot_info,
    is_atomic_code_file,
    load_local_manifest,
    verify_local_integrity,
)
from ui.common.palette_utils import extract_adaptive_palette
from ui.common.toast_helper import show_toast
from ui.workers.integrity_worker import (
    RemoteUpdateCheckWorker,
    RollbackUpdateWorker,
    SelectiveUpdateApplyWorker,
)

logger = logging.getLogger("NeonRoute.UpdatesDialog")
_DETACHED_WORKERS: set = set()


class UpdatesDialog(IsolatedFramelessDialog):
    """Модальный диалог проверки и выборочного применения обновлений."""

    def __init__(
        self,
        parent=None,
        initial_report: Optional[ThreeWayReport] = None,
        initial_meta: Optional[dict] = None,
    ):
        super().__init__(parent=parent)
        self.window = parent
        self.setWindowTitle(f"Обновления — NeonRoute v{APP_VERSION}")
        self.resize(700, 560)
        self.setMinimumSize(580, 460)

        title_bar = FluentTitleBar(self)
        self.setTitleBar(title_bar)
        self.titleBar.setFixedHeight(46)
        if hasattr(self.titleBar, "minBtn") and self.titleBar.minBtn:
            self.titleBar.minBtn.hide()
        if hasattr(self.titleBar, "maxBtn") and self.titleBar.maxBtn:
            self.titleBar.maxBtn.hide()
        if hasattr(self.titleBar, "closeBtn") and self.titleBar.closeBtn:
            self.titleBar.closeBtn.setVisible(True)
            try:
                self.titleBar.closeBtn.clicked.disconnect()
            except Exception:
                pass
            self.titleBar.closeBtn.clicked.connect(self.close)

        self.setObjectName("UpdatesDialog")
        self._is_closing: bool = False
        self._check_worker: Optional[RemoteUpdateCheckWorker] = None
        self._apply_worker: Optional[SelectiveUpdateApplyWorker] = None
        self._rollback_worker: Optional[RollbackUpdateWorker] = None
        self._current_report: Optional[ThreeWayReport] = None
        self._current_meta: Optional[dict] = None
        self._entry_map: Dict[str, ThreeWayFileEntry] = {}
        self._details_expanded: bool = False

        self._setup_ui()
        self._apply_palette()
        self._populate_local_status()
        self._refresh_rollback_button()
        if initial_report is not None:
            self._on_check_finished(initial_report, initial_meta or {}, None)

    def _resolve_pixmap(self) -> Optional[QPixmap]:
        p = self.logical_parent()
        while p:
            if hasattr(p, "background_pixmap") and p.background_pixmap:
                return p.background_pixmap
            if hasattr(p, "window") and hasattr(p.window, "background_pixmap") and p.window.background_pixmap:
                return p.window.background_pixmap
            p = p.parent()
        return None

    def _apply_palette(self) -> None:
        palette = extract_adaptive_palette(self._resolve_pixmap())
        self.setStyleSheet(f"""
            UpdatesDialog#UpdatesDialog {{
                background-color: {palette['bg']};
                border: 1px solid {palette['border']};
                border-radius: 14px;
            }}
            FluentTitleBar {{
                background-color: {palette['bg']};
                border-top-left-radius: 14px;
                border-top-right-radius: 14px;
            }}
            FluentTitleBar QLabel {{
                color: #F8FAFC;
                font-family: 'Segoe UI', -apple-system, sans-serif;
                font-weight: 600;
                font-size: 13px;
            }}
            QWidget#UpdatesBody {{
                background-color: {palette['bg']};
                border-bottom-left-radius: 14px;
                border-bottom-right-radius: 14px;
            }}
            QWidget#UpdatesBody QLabel {{
                background-color: transparent;
            }}
            QFrame#InfoCard {{
                background-color: {palette['card']};
                border: 1px solid {palette['card_border']};
                border-radius: 10px;
                padding: 12px;
            }}
            QListWidget#FilesList {{
                background-color: rgba(15, 23, 42, 0.90);
                border: 1px solid rgba(148, 163, 184, 0.25);
                border-radius: 8px;
                color: #F8FAFC;
                padding: 6px;
                font-size: 12px;
                outline: none;
            }}
            QListWidget#FilesList::item {{
                background-color: rgba(30, 41, 59, 0.65);
                border: 1px solid rgba(148, 163, 184, 0.14);
                border-radius: 6px;
                padding: 0px;
                color: #F8FAFC;
            }}
            QListWidget#FilesList::item:hover {{
                background-color: rgba(0, 240, 255, 0.12);
                border-color: rgba(0, 240, 255, 0.35);
            }}
            QListWidget#FilesList::item:selected {{
                background-color: rgba(0, 240, 255, 0.16);
                border-color: rgba(0, 240, 255, 0.45);
            }}
            QTextBrowser#ChangelogBrowser {{
                background-color: rgba(15, 23, 42, 0.85);
                border: 1px solid rgba(148, 163, 184, 0.25);
                border-radius: 10px;
                color: #E2E8F0;
                padding: 12px;
                font-size: 13px;
            }}
        """)

    def _setup_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 46, 0, 0)

        body = QWidget(self)
        body.setObjectName("UpdatesBody")
        layout = QVBoxLayout(body)
        layout.setContentsMargins(20, 14, 20, 18)
        layout.setSpacing(12)

        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(12)

        header = SubtitleLabel("Обновления и целостность NeonRoute", body)
        header.setStyleSheet("color: #F8FAFC; font-weight: 700; font-size: 18px;")
        header_row.addWidget(header)
        header_row.addStretch(1)

        auto_check_lbl = CaptionLabel("Автопроверка обновлений", body)
        auto_check_lbl.setStyleSheet("color: #CBD5E1; font-size: 12px;")
        header_row.addWidget(auto_check_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        self.switch_auto_check = SwitchButton(body)
        self.switch_auto_check.setObjectName("AutoCheckUpdatesSwitch")
        self.switch_auto_check.setOnText("")
        self.switch_auto_check.setOffText("")
        self.switch_auto_check.setToolTip(
            "Проверять наличие обновлений в фоне при запуске и показывать плашку уведомления"
        )
        self.switch_auto_check.setChecked(self._load_auto_check_setting())
        self.switch_auto_check.checkedChanged.connect(self._on_auto_check_toggled)
        header_row.addWidget(self.switch_auto_check, 0, Qt.AlignmentFlag.AlignVCenter)

        layout.addLayout(header_row)

        info_card = QFrame(body)
        info_card.setObjectName("InfoCard")
        card_layout = QVBoxLayout(info_card)
        card_layout.setContentsMargins(12, 10, 12, 10)
        card_layout.setSpacing(4)

        self.lbl_version = BodyLabel(f"Текущая версия: v{APP_VERSION}", info_card)
        self.lbl_version.setStyleSheet("color: #E2E8F0; font-weight: 600;")
        card_layout.addWidget(self.lbl_version)

        self.lbl_local_integrity = CaptionLabel("", info_card)
        self.lbl_local_integrity.setStyleSheet("color: #94A3B8;")
        card_layout.addWidget(self.lbl_local_integrity)

        self.lbl_remote_status = CaptionLabel(
            "Нажмите «Проверить», чтобы сверить файлы с последним релизом GitHub.",
            info_card,
        )
        self.lbl_remote_status.setStyleSheet("color: #38BDF8;")
        self.lbl_remote_status.setWordWrap(True)
        card_layout.addWidget(self.lbl_remote_status)
        layout.addWidget(info_card)

        self.changelog_view = QTextBrowser(body)
        self.changelog_view.setObjectName("ChangelogBrowser")
        self.changelog_view.setOpenExternalLinks(True)
        self.changelog_view.setReadOnly(True)
        self.changelog_view.setPlaceholderText(
            "Нажмите «Проверить», чтобы загрузить описание изменений с GitHub Releases."
        )
        self._changelog_scroll_delegate = SmoothScrollDelegate(self.changelog_view)
        layout.addWidget(self.changelog_view, 1)

        details_row = QHBoxLayout()
        details_row.setSpacing(8)
        self.btn_toggle_details = PushButton("Показать детали (0 файлов)", body)
        self.btn_toggle_details.setVisible(False)
        self.btn_toggle_details.clicked.connect(self._toggle_details_list)
        details_row.addWidget(self.btn_toggle_details)
        details_row.addStretch(1)
        layout.addLayout(details_row)

        self.files_list = QListWidget(body)
        self.files_list.setObjectName("FilesList")
        self.files_list.setSpacing(4)
        self.files_list.setUniformItemSizes(False)
        self.files_list.setMaximumHeight(180)
        self.files_list.setVisible(False)
        self._files_scroll_delegate = SmoothScrollDelegate(self.files_list)
        layout.addWidget(self.files_list)

        self.progress_bar = ProgressBar(body)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        self.btn_check = PrimaryPushButton(FIF.SYNC, "Проверить", body)
        self.btn_check.clicked.connect(self._on_check_clicked)

        self.btn_apply = PrimaryPushButton(FIF.DOWNLOAD, "Обновить", body)
        self.btn_apply.setEnabled(False)
        self.btn_apply.clicked.connect(self._on_apply_clicked)

        self.btn_rollback = PushButton(FIF.HISTORY, "Возврат к предыдущей версии", body)
        self.btn_rollback.setEnabled(False)
        self.btn_rollback.clicked.connect(self._on_rollback_clicked)

        self.btn_close = PushButton("Закрыть", body)
        self.btn_close.clicked.connect(self.close)

        btn_row.addWidget(self.btn_check)
        btn_row.addWidget(self.btn_apply)
        btn_row.addWidget(self.btn_rollback)
        btn_row.addStretch(1)
        btn_row.addWidget(self.btn_close)
        layout.addLayout(btn_row)

        root_layout.addWidget(body)

    def _load_auto_check_setting(self) -> bool:
        p = self.logical_parent()
        if p is not None and isinstance(getattr(p, "app_config", None), dict):
            return bool(p.app_config.get("auto_check_updates", True))
        try:
            from utils.config_manager import ConfigManager
            return bool(ConfigManager.load_config().get("auto_check_updates", True))
        except Exception:
            return True

    def _on_auto_check_toggled(self, checked: bool) -> None:
        enabled = bool(checked)
        try:
            from utils.config_manager import ConfigManager
            ConfigManager.update_setting("auto_check_updates", enabled)
        except Exception as e:
            logger.warning(f"[UpdatesDialog] Не удалось сохранить auto_check_updates: {e}")
        p = self.logical_parent()
        if p is not None:
            if isinstance(getattr(p, "app_config", None), dict):
                p.app_config["auto_check_updates"] = enabled
            handler = getattr(p, "_on_auto_check_updates_changed", None)
            if callable(handler):
                handler(enabled)

    def _populate_local_status(self) -> None:
        report = get_last_integrity_report()
        if report is None:
            self.lbl_local_integrity.setText("Локальная проверка целостности: выполняется или не запускалась.")
        elif not report.manifest_present:
            self.lbl_local_integrity.setText(
                "Локальный release_manifest.json не найден (базовый эталон B недоступен)."
            )
        elif report.version_mismatch:
            code_v, manifest_v = report.version_mismatch
            self.lbl_local_integrity.setText(
                f"Локальная целостность: рассинхрон версий (код v{code_v} ≠ манифест v{manifest_v})! "
                "Рекомендуется полное обновление."
            )
            self.lbl_local_integrity.setStyleSheet("color: #F87171;")
        elif not report.mismatches:
            self.lbl_local_integrity.setText(
                f"Локальная целостность: OK ({report.checked_count} файлов проверено)."
            )
            self.lbl_local_integrity.setStyleSheet("color: #4ADE80;")
        else:
            self.lbl_local_integrity.setText(
                f"Локальная целостность: обнаружены расхождения ({len(report.mismatches)} из {report.checked_count})."
            )
            self.lbl_local_integrity.setStyleSheet("color: #FBBF24;")

    def _refresh_rollback_button(self) -> None:
        info = get_rollback_snapshot_info(BASE_DIR)
        if info:
            prev_ver = str(info.get("previous_version") or "?")
            created = str(info.get("created_at") or "").replace("T", " ")
            self.btn_rollback.setEnabled(True)
            self.btn_rollback.setToolTip(
                f"Откатить файлы к версии v{prev_ver} (снимок от {created})"
            )
        else:
            self.btn_rollback.setEnabled(False)
            self.btn_rollback.setToolTip("Снимок предыдущей версии появится после первого обновления.")

    def _toggle_details_list(self) -> None:
        self._details_expanded = not self._details_expanded
        self.files_list.setVisible(self._details_expanded)
        count = self.files_list.count()
        self.btn_toggle_details.setText(
            f"Скрыть детали ({count} файлов)" if self._details_expanded else f"Показать детали ({count} файлов)"
        )

    def _on_check_clicked(self) -> None:
        if self._check_worker and self._check_worker.isRunning():
            return
        self.btn_check.setEnabled(False)
        self.btn_apply.setEnabled(False)
        self.btn_rollback.setEnabled(False)
        self.files_list.clear()
        self.files_list.setVisible(False)
        self._details_expanded = False
        self.btn_toggle_details.setVisible(False)
        self.changelog_view.clear()
        self.lbl_remote_status.setStyleSheet("color: #38BDF8;")
        self.lbl_remote_status.setText("Запрос последнего релиза и проверка aggregate_hash...")

        self._check_worker = RemoteUpdateCheckWorker(BASE_DIR, APP_VERSION)
        self._check_worker.check_finished.connect(self._on_check_finished)
        self._check_worker.start()

    def _on_check_finished(self, report: Optional[ThreeWayReport], meta: Optional[dict], error: Optional[str]) -> None:
        if self._is_closing:
            return
        self.btn_check.setEnabled(True)
        self._refresh_rollback_button()
        if error or report is None:
            self.lbl_remote_status.setStyleSheet("color: #F87171;")
            self.lbl_remote_status.setText(error or "Не удалось проверить обновления.")
            return

        self._current_report = report
        self._current_meta = meta or {}
        self._entry_map = {e.rel_path: e for e in report.entries}
        self.files_list.clear()

        p = self.logical_parent()
        sync_fn = getattr(p, "_sync_update_state_from_dialog", None) if p is not None else None
        if callable(sync_fn):
            sync_fn(report, self._current_meta)

        release_body = str(self._current_meta.get("body") or "").strip()
        if release_body:
            self.changelog_view.setMarkdown(release_body)
        else:
            self.changelog_view.setPlainText("Описание изменений (changelog) в этом релизе на GitHub не указано.")

        if report.is_up_to_date:
            self.lbl_remote_status.setStyleSheet("color: #4ADE80;")
            self.lbl_remote_status.setText(
                f"Обновлений не найдено. Установлена актуальная версия v{report.remote_version or APP_VERSION}."
            )
            self.btn_toggle_details.setVisible(False)
            self.btn_apply.setEnabled(False)
            return

        total_bytes = sum(max(0, int(e.remote_size or 0)) for e in report.entries)
        total_kb = max(1, total_bytes // 1024)
        conflicts_cnt = sum(
            1 for e in report.entries
            if e.status in (FileUpdateStatus.CONFLICT_LOCAL, FileUpdateStatus.NO_BASE_DIFF)
        )
        conflict_note = f" (для {conflicts_cnt} локально изменённых файлов будут созданы .bak)" if conflicts_cnt else ""

        self.lbl_remote_status.setStyleSheet("color: #38BDF8;")
        self.lbl_remote_status.setText(
            f"Доступен релиз {report.remote_tag} • к обновлению {len(report.entries)} файлов (~{total_kb} КБ){conflict_note}."
        )

        for entry in report.entries:
            is_code = is_atomic_code_file(entry.rel_path)
            if entry.status == FileUpdateStatus.UPDATE_SAFE:
                tag_lbl = "Новый файл" if entry.local_sha is None else "Обновление"
                badge_color = "#4ADE80"
                badge_bg = "rgba(74, 222, 128, 0.14)"
            elif entry.status == FileUpdateStatus.CONFLICT_LOCAL:
                tag_lbl = "Изменён локально (.bak)"
                badge_color = "#FBBF24"
                badge_bg = "rgba(251, 191, 36, 0.14)"
            else:
                tag_lbl = "Нет эталона B (.bak)"
                badge_color = "#FDBA74"
                badge_bg = "rgba(253, 186, 116, 0.14)"

            if is_code:
                tag_lbl = f"Код • {tag_lbl}"

            size_kb = max(1, entry.remote_size // 1024) if entry.remote_size else 1

            row_widget = QWidget(self.files_list)
            row_widget.setStyleSheet("background: transparent;")
            row_layout = QHBoxLayout(row_widget)
            row_layout.setContentsMargins(10, 6, 10, 6)
            row_layout.setSpacing(10)

            path_lbl = QLabel(entry.rel_path, row_widget)
            path_lbl.setStyleSheet("color: #F8FAFC; font-weight: 600; font-size: 12px;")

            badge = QLabel(f"{tag_lbl} • ~{size_kb} КБ", row_widget)
            badge.setMinimumHeight(24)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setStyleSheet(
                f"color: {badge_color}; background-color: {badge_bg}; "
                f"border: 1px solid {badge_color}; border-radius: 5px; "
                "padding: 2px 8px; font-size: 11px; font-weight: 600;"
            )

            row_layout.addWidget(path_lbl, 1)
            row_layout.addWidget(badge, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            item = QListWidgetItem(self.files_list)
            item.setData(Qt.ItemDataRole.UserRole, entry.rel_path)
            row_hint = row_widget.sizeHint()
            item.setSizeHint(QSize(row_hint.width(), max(38, row_hint.height() + 4)))
            self.files_list.addItem(item)
            self.files_list.setItemWidget(item, row_widget)

        has_items = self.files_list.count() > 0
        self.btn_toggle_details.setVisible(has_items)
        self.btn_toggle_details.setText(f"Показать детали ({self.files_list.count()} файлов)")
        self.btn_apply.setEnabled(has_items and bool(self._current_meta.get("zip_url")))

    @staticmethod
    def _is_external_mobile_server_active() -> bool:
        """Detects a standalone run_mobile_server.py process that could lock files (WinError 32)."""
        try:
            from mobile_server.api import _is_port_listening, is_mobile_server_running
            from mobile_server.config import settings
            if is_mobile_server_running():
                return False
            return bool(_is_port_listening(int(settings.PORT)))
        except Exception:
            return False

    def _on_apply_clicked(self) -> None:
        if self._current_report is None or not self._current_report.entries:
            show_toast(self, "Обновление", "Нет доступных файлов для обновления.", kind="warning")
            return

        if self._is_external_mobile_server_active():
            show_toast(
                self,
                "Обновление заблокировано",
                "Обнаружен внешний процесс Mobile Server (run_mobile_server.py). "
                "Остановите его перед обновлением во избежание блокировки файлов (WinError 32).",
                kind="warning",
                duration=7000,
            )
            return

        selected = [e.rel_path for e in self._current_report.entries]
        zip_url = (self._current_meta or {}).get("zip_url")
        remote_manifest = (self._current_meta or {}).get("remote_manifest")
        if not zip_url or not remote_manifest:
            show_toast(self, "Обновление", "В релизе отсутствует ZIP-архив или манифест.", kind="error")
            return

        self.btn_check.setEnabled(False)
        self.btn_apply.setEnabled(False)
        self.btn_rollback.setEnabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.lbl_remote_status.setText(f"Загрузка и атомарное применение {len(selected)} файлов...")

        self._apply_worker = SelectiveUpdateApplyWorker(
            zip_url=zip_url,
            base_dir=BASE_DIR,
            selected_files=selected,
            remote_manifest=remote_manifest,
            entry_map=self._entry_map,
        )
        self._apply_worker.progress_updated.connect(self._on_apply_progress)
        self._apply_worker.apply_finished.connect(self._on_apply_finished)
        self._apply_worker.start()

    def _on_apply_progress(self, cur: int, tot: int, msg: str) -> None:
        if self._is_closing:
            return
        if tot > 0:
            pct = max(0, min(100, int((cur / tot) * 100)))
            self.progress_bar.setValue(pct)
        self.lbl_remote_status.setText(msg)

    def _launch_external_updater_and_restart(self, mode: str) -> bool:
        """Запускает внешний scripts/apply_staged_update.py и закрывает приложение для безопасной замены."""
        updater_script = BASE_DIR / "scripts" / "apply_staged_update.py"
        if not updater_script.is_file():
            logger.error(f"[Updater] Внешний скрипт обновления не найден: {updater_script}")
            return False

        main_script = BASE_DIR / "main.py"
        cmd = [
            sys.executable,
            str(updater_script),
            "--base-dir",
            str(BASE_DIR),
            "--mode",
            mode,
            "--wait-pid",
            str(os.getpid()),
            "--relaunch-exe",
            sys.executable,
            "--relaunch-script",
            str(main_script),
        ]
        creationflags = 0
        if os.name == "nt":
            creationflags = (
                getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            )
        try:
            subprocess.Popen(
                cmd,
                cwd=str(BASE_DIR),
                close_fds=True,
                creationflags=creationflags,
            )
            logger.info(f"[Updater] Запущен внешний апдейтер (mode={mode}, pid={os.getpid()}), выход из приложения...")
            app = QApplication.instance()
            if app is not None:
                app.quit()
            return True
        except Exception as e:
            logger.error(f"[Updater] Не удалось запустить внешний апдейтер: {e}")
            return False

    def _on_apply_finished(self, result: Optional[UpdateApplyResult], error: Optional[str]) -> None:
        if self._is_closing:
            return
        self.btn_check.setEnabled(True)
        self.progress_bar.setVisible(False)
        self._refresh_rollback_button()

        if error or result is None:
            self.btn_apply.setEnabled(True)
            self.lbl_remote_status.setStyleSheet("color: #F87171;")
            self.lbl_remote_status.setText(f"Ошибка обновления: {error}")
            show_toast(self, "Ошибка обновления", str(error), kind="error")
            return

        if result.staged:
            if result.errors or result.missing_in_archive:
                self.btn_apply.setEnabled(True)
                self.lbl_remote_status.setStyleSheet("color: #F87171;")
                self.lbl_remote_status.setText(
                    f"Не удалось подготовить пакет: {result.errors[:2] or result.missing_in_archive[:3]}"
                )
                show_toast(self, "Ошибка подготовки", self.lbl_remote_status.text(), kind="error")
                return

            self.lbl_remote_status.setStyleSheet("color: #4ADE80;")
            self.lbl_remote_status.setText(
                f"Пакет подготовлен ({len(result.applied_files)} файлов). Перезапуск для применения..."
            )
            if self._launch_external_updater_and_restart("update"):
                return
            show_toast(
                self,
                "Ошибка перезапуска",
                "Пакет подготовлен в data/update_staging/, но не удалось запустить внешний апдейтер.",
                kind="error",
            )
            return

        if result.rolled_back:
            self.btn_apply.setEnabled(True)
            self.lbl_remote_status.setStyleSheet("color: #F87171;")
            locked_preview = ", ".join(result.locked_files[:3])
            msg = (
                f"Обновление отменено (выполнен откат {len(result.rolled_back_files)} файлов). "
                f"Занятые/ошибочные файлы: {locked_preview or ', '.join(result.errors[:2])}"
            )
            self.lbl_remote_status.setText(msg)
            show_toast(
                self.window or self,
                "Обновление откачено",
                "Часть файлов была занята или повреждена; все изменения откачены для сохранения целостности.",
                kind="error",
                duration=6000,
            )
            return

        parts = [f"Обновлено файлов: {len(result.applied_files)}"]
        if result.backup_files:
            parts.append(f"резервных копий (.bak): {len(result.backup_files)}")
        if result.locked_files:
            parts.append(f"требуют перезапуска/заняты: {len(result.locked_files)}")
        if result.errors:
            parts.append(f"ошибок: {len(result.errors)}")

        summary = ", ".join(parts) + "."
        if result.locked_files or result.errors:
            self.lbl_remote_status.setStyleSheet("color: #FBBF24;")
            locked_preview = ", ".join(result.locked_files[:3])
            self.lbl_remote_status.setText(f"{summary} Занятые файлы: {locked_preview}")
        else:
            self.lbl_remote_status.setStyleSheet("color: #4ADE80;")
            self.lbl_remote_status.setText(summary)

        if result.manifest_updated:
            verify_local_integrity(BASE_DIR, log_warnings=False)
            self._populate_local_status()
            if not result.locked_files and not result.errors and not result.missing_in_archive:
                updated_manifest = load_local_manifest(BASE_DIR) or {}
                new_ver = str(updated_manifest.get("app_version") or "").strip()
                if new_ver:
                    self.setWindowTitle(f"Обновления — NeonRoute v{new_ver}")
                    suffix = " (требуется перезапуск)" if new_ver != APP_VERSION else ""
                    self.lbl_version.setText(f"Текущая версия: v{new_ver}{suffix}")

        if result.applied_files:
            show_toast(
                self.window or self,
                "Обновление завершено",
                f"{summary} Рекомендуется перезапустить NeonRoute для применения изменений.",
                kind="success" if not result.locked_files else "warning",
                duration=5500,
            )

    def _on_rollback_clicked(self) -> None:
        if self._rollback_worker and self._rollback_worker.isRunning():
            return
        info = get_rollback_snapshot_info(BASE_DIR)
        if not info:
            self._refresh_rollback_button()
            return

        self.btn_check.setEnabled(False)
        self.btn_apply.setEnabled(False)
        self.btn_rollback.setEnabled(False)
        prev_ver = str(info.get("previous_version") or "?")
        self.lbl_remote_status.setStyleSheet("color: #FBBF24;")
        self.lbl_remote_status.setText(f"Перезапуск для безопасного возврата к v{prev_ver}...")

        if self._launch_external_updater_and_restart("rollback"):
            return

        # Fallback: если внешний скрипт недоступен, выполняем через воркер
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 0)
        self._rollback_worker = RollbackUpdateWorker(BASE_DIR)
        self._rollback_worker.rollback_finished.connect(self._on_rollback_finished)
        self._rollback_worker.start()

    def _on_rollback_finished(self, result: Optional[UpdateApplyResult], error: Optional[str]) -> None:
        if self._is_closing:
            return
        self.btn_check.setEnabled(True)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setVisible(False)
        self._refresh_rollback_button()

        if error or result is None:
            self.lbl_remote_status.setStyleSheet("color: #F87171;")
            self.lbl_remote_status.setText(f"Ошибка возврата: {error}")
            show_toast(self, "Ошибка возврата", str(error), kind="error")
            return

        if result.rolled_back or result.locked_files or result.errors:
            self.lbl_remote_status.setStyleSheet("color: #F87171;")
            self.lbl_remote_status.setText(
                f"Возврат прерван (занятые файлы: {', '.join(result.locked_files[:3]) or result.errors[:2]})."
            )
            show_toast(self, "Возврат прерван", "Не удалось заменить занятые файлы; состояние сохранено.", kind="error")
            return

        verify_local_integrity(BASE_DIR, log_warnings=False)
        self._populate_local_status()
        restored_manifest = load_local_manifest(BASE_DIR) or {}
        restored_ver = str(restored_manifest.get("app_version") or "").strip()
        if restored_ver:
            self.setWindowTitle(f"Обновления — NeonRoute v{restored_ver}")
            suffix = " (требуется перезапуск)" if restored_ver != APP_VERSION else ""
            self.lbl_version.setText(f"Текущая версия: v{restored_ver}{suffix}")

        self.lbl_remote_status.setStyleSheet("color: #4ADE80;")
        self.lbl_remote_status.setText(
            f"Выполнен возврат к предыдущей версии ({len(result.applied_files)} файлов). Перезапустите NeonRoute."
        )
        show_toast(
            self.window or self,
            "Возврат выполнен",
            f"Восстановлено файлов: {len(result.applied_files)}. Перезапустите NeonRoute.",
            kind="success",
            duration=5500,
        )

    @staticmethod
    def _detach_worker_if_running(worker: Optional[object], wait_ms: int) -> None:
        if worker is None:
            return
        if hasattr(worker, "cancel"):
            worker.cancel()
        if worker.isRunning():
            worker.quit()
            worker.wait(wait_ms)
        if worker.isRunning():
            _DETACHED_WORKERS.add(worker)

            def _cleanup(_w=worker) -> None:
                _DETACHED_WORKERS.discard(_w)
                _w.deleteLater()

            worker.finished.connect(_cleanup)
            if not worker.isRunning():
                _DETACHED_WORKERS.discard(worker)

    def closeEvent(self, event) -> None:
        self._is_closing = True
        self._detach_worker_if_running(self._apply_worker, 1500)
        self._apply_worker = None
        self._detach_worker_if_running(self._rollback_worker, 1500)
        self._rollback_worker = None
        self._detach_worker_if_running(self._check_worker, 500)
        self._check_worker = None
        super().closeEvent(event)
