import os
import re
import time
import shutil
import threading
import logging
from pathlib import Path
from typing import Optional, Dict, Any, List

from PyQt6.QtCore import Qt, QPoint
from PyQt6.QtWidgets import (
    QApplication, QMessageBox, QInputDialog, QDialog, QFileDialog, QLabel
)
from PyQt6.QtGui import QPixmap, QCursor

from config import (
    EXPORTS_DIR, OUTPUTS_DIR, BACKGROUNDS_DIR
)
from utils.config_manager import ConfigManager
from services.session_manager import SessionManager
from services.workspace_launcher import WorkspaceLauncher

from ui.components.chat_bubble import ChatMessageWidget
from ui.log_console import LogConsoleDialog
from ui.common.image_utils import load_display_master_pixmap

logger = logging.getLogger("NeonRoute.DialogController")


class DialogControllerMixin:
    """Миксин для открытия диалоговых окон, настроек и экшенов меню."""

    def _open_user_settings_dialog(self, initial_tab: int = 0):
        try:
            from ui.dialogs.user_settings_dialog import UserSettingsDialog
            dlg = UserSettingsDialog(initial_tab=initial_tab, parent=self)
            dlg.settings_applied.connect(self._on_settings_applied)
            dlg.profiles_updated.connect(self._on_user_profiles_updated)
            dlg.exec()
        except Exception as e:
            logger.error(f"[NeonRoute] Ошибка открытия окна настроек Эларии: {e}", exc_info=True)
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.critical(self, "Ошибка настроек", f"Не удалось открыть настройки профиля:\n{e}")

    def _on_settings_applied(self, new_config: dict):
        self.app_config = new_config
        if hasattr(self, "chat_controller"):
            self.chat_controller.update_config(new_config)

        # Синхронизация модели через сигнал
        selected_model = new_config.get("active_model")
        if selected_model and hasattr(self, "lm_combo") and self.lm_combo:
            idx = self.lm_combo.findText(selected_model)
            if idx >= 0:
                self.lm_combo.setCurrentIndex(idx)
            else:
                self.lm_combo.addItem(selected_model)
                self.lm_combo.setCurrentIndex(self.lm_combo.count() - 1)

    def _on_user_profiles_updated(self):
        self.app_config = ConfigManager.load_config()
        self._update_header_for_current_state()

        # 1. Мгновенно обновляем аватар пользователя во всех баблах активного чата
        new_user_avatar = self._get_user_avatar_path()
        for w in self._get_chat_message_widgets():
            if getattr(w, "is_user", False):
                w.update_avatar(new_user_avatar)

        # 2. Если ролевой чат на стадии завязки (нет ходов игрока) — реактивно обновляем {{user}} в приветствии
        if (
            self.current_mode == "roleplay"
            and self.active_character
            and self.current_session
            and len(self.current_session.get("messages", [])) == 1
            and not self.current_session["messages"][0].get("is_user")
        ):
            from services.macro_engine import MacroEngine
            u_name = self._get_active_user_name(is_roleplay=True)
            pool = self.active_character.get_greetings_pool()
            idx = self.current_session.get("active_greeting_idx", 0)
            if pool and 0 <= idx < len(pool):
                raw_eff = pool[idx]["effective"]
                raw_ru = pool[idx]["ru"]
            else:
                raw_eff = self.active_character.first_mes_ru or self.active_character.first_mes or ""
                raw_ru = self.active_character.first_mes_ru or ""

            if raw_eff:
                updated_greeting = MacroEngine.process(raw_eff, user_name=u_name, char_name=self.active_character.name)
                updated_ru = MacroEngine.process(raw_ru, user_name=u_name, char_name=self.active_character.name) if raw_ru else None
                widgets = self._get_chat_message_widgets()
                if widgets:
                    widgets[0].set_text(updated_greeting)
                    if updated_ru:
                        widgets[0].translated_text = updated_ru
                        if widgets[0].is_showing_translation:
                            widgets[0]._update_rendered_text()
                if self.chat_history:
                    self.chat_history[0]["content"] = updated_greeting
                self.current_session["messages"][0]["text"] = updated_greeting
                if updated_ru:
                    self.current_session["messages"][0]["translated_text"] = updated_ru
                self._save_current_session()

        self.statusBar().showMessage("Личные настройки профиля обновлены и применены к чату.", 3000)

    def _on_action_export_clicked(self):
        """Action for Export button: exports active session to exports folder and opens explorer."""
        try:
            self._save_current_session()
            if self.current_session and self.current_session.get("chat_history"):
                import json
                s_id = str(self.current_session.get("id", "session"))
                title = self.current_session.get("title", "chat")
                safe_title = re.sub(r'[\\/*?:"<>|]', "", title).strip() or "session"
                exp_json = EXPORTS_DIR / f"{safe_title}_{s_id[:8]}_{int(time.time())}.json"
                with open(exp_json, "w", encoding="utf-8") as f:
                    json.dump(self.current_session, f, ensure_ascii=False, indent=2)
                self.statusBar().showMessage(f"Сессия экспортирована: {exp_json.name}", 3000)
            os.startfile(str(EXPORTS_DIR))
        except Exception as e:
            logger.error(f"Error on export action: {e}")
            try:
                os.startfile(str(EXPORTS_DIR))
            except Exception:
                pass

    def _on_action_audio_clicked(self):
        """Action for Audio (TTS) button in chat header: triggers TTS for last assistant message."""
        try:
            target_widget = None
            target_text = ""
            for i in reversed(range(self.chat_layout.count())):
                item = self.chat_layout.itemAt(i)
                w = item.widget() if item else None
                if w and isinstance(w, ChatMessageWidget) and not getattr(w, "is_user", True):
                    target_widget = w
                    target_text = getattr(w, "translated_text", None) or getattr(w, "raw_text", "")
                    break
            if target_widget and target_text:
                self._enqueue_tts_task(target_text, target_widget)
            elif hasattr(self, "statusBar") and callable(self.statusBar) and self.statusBar():
                self.statusBar().showMessage("Нет сообщения ассистента для озвучки.", 3000)
        except Exception as e:
            logger.error(f"Error on audio action: {e}")

    def _open_clean_cache_dialog(self):
        """Opens cache cleanup dialog."""
        from ui.dialogs.clean_cache_dialog import CleanCacheDialog
        dialog = CleanCacheDialog(self)
        dialog.exec()

    def _open_background_settings_dialog(self):
        """Opens compact background and dimming customization dialog."""
        from ui.dialogs.background_dialog import BackgroundSettingsDialog
        dialog = BackgroundSettingsDialog(
            current_path=self.background_path,
            current_dim_alpha=self.background_dim_opacity,
            parent=self
        )
        dialog.background_changed.connect(self._on_background_changed)
        dialog.dimming_changed.connect(self._on_background_dimming_changed)
        dialog.background_reset.connect(self._on_background_reset)
        dialog.exec()

    def _on_background_changed(self, file_path: str):
        src_path = Path(file_path)
        if not src_path.exists():
            return

        BACKGROUNDS_DIR.mkdir(parents=True, exist_ok=True)
        dest_filename = f"bg_{src_path.name}"
        dest_path = BACKGROUNDS_DIR / dest_filename
        try:
            if src_path.resolve() != dest_path.resolve():
                shutil.copy2(src_path, dest_path)
        except Exception as e:
            logger.error(f"Failed to copy background image: {e}")
            dest_path = src_path

        self.background_path = str(dest_path)
        self.background_pixmap = load_display_master_pixmap(str(dest_path))
        self.app_config["background_path"] = self.background_path
        ConfigManager.save_config(self.app_config)

        if self.current_session:
            self.current_session["background_path"] = self.background_path
            self._save_current_session()

        self._update_background_cache()
        if hasattr(self, "_apply_chat_background"):
            self._apply_chat_background()
        elif hasattr(self, "chat_viewport") and self.chat_viewport:
            self.chat_viewport.set_background(None)
        self.update()
        self.statusBar().showMessage("Фон окна успешно обновлен.", 3000)

    def _on_background_dimming_changed(self, alpha: int):
        self.background_dim_opacity = max(0, min(240, alpha))
        self.app_config["background_dim_opacity"] = self.background_dim_opacity
        ConfigManager.save_config(self.app_config)

        if self.current_session:
            self.current_session["bg_dim_alpha"] = self.background_dim_opacity
            self._save_current_session()

        self._update_background_cache()
        if hasattr(self, "_apply_chat_background"):
            self._apply_chat_background()
        elif hasattr(self, "chat_viewport") and self.chat_viewport:
            self.chat_viewport.set_background(None)
        self.update()

    def _on_background_reset(self):
        """Resets background to default NeonRoute theme."""
        from config import DEFAULT_BACKGROUND_PATH, BACKGROUNDS_DIR, CANONICAL_BACKGROUND_NAME
        self.background_path = None
        self.app_config["background_path"] = ""
        ConfigManager.save_config(self.app_config)

        if self.current_session:
            self.current_session["background_path"] = None
            self._save_current_session()

        default_bg = DEFAULT_BACKGROUND_PATH if DEFAULT_BACKGROUND_PATH.exists() else (BACKGROUNDS_DIR / CANONICAL_BACKGROUND_NAME)
        if default_bg.exists():
            self.background_pixmap = load_display_master_pixmap(str(default_bg))
        else:
            self.background_pixmap = None

        self._update_background_cache()
        if hasattr(self, "_apply_chat_background"):
            self._apply_chat_background()
        elif hasattr(self, "chat_viewport") and self.chat_viewport:
            self.chat_viewport.set_background(None)
        self.update()
        self.statusBar().showMessage("Фон окна сброшен к стандартному.", 3000)

    def _open_log_console_dialog(self, parent=None):
        """Opens live log viewer dialog."""
        from PyQt6.QtWidgets import QApplication
        active_modal = parent or QApplication.activeModalWidget()
        if active_modal and active_modal is not self:
            from ui.log_console import LogConsoleDialog
            dialog = LogConsoleDialog(active_modal)
            dialog.exec()
            return

        if self._log_console_dialog is None:
            self._log_console_dialog = LogConsoleDialog(self)
        if self._log_console_dialog.isMinimized():
            self._log_console_dialog.showNormal()
        self._log_console_dialog.show()
        self._log_console_dialog.raise_()
        self._log_console_dialog.activateWindow()

    def _open_help_dialog(self):
        """Opens Help / User Guide dialog."""
        from ui.dialogs.help_dialog import HelpDialog
        dialog = HelpDialog(self)
        dialog.exec()

    def _open_about_dialog(self):
        """Opens About dialog."""
        from ui.dialogs.about_dialog import AboutDialog
        dialog = AboutDialog(self)
        dialog.exec()

    def _open_updates_dialog(self):
        """Opens Updates & Integrity dialog."""
        from ui.dialogs.updates_dialog import UpdatesDialog
        dialog = UpdatesDialog(self)
        dialog.exec()

    def _open_knowledge_manager_dialog(self):
        """Открывает диалоговое окно базы знаний Эларии."""
        try:
            from ui.dialogs.knowledge_manager_dialog import KnowledgeManagerDialog
            dlg = KnowledgeManagerDialog(parent=self)
            dlg.exec()
        except Exception as e:
            logger.error(f"[NeonRoute] Ошибка открытия окна базы знаний Эларии: {e}", exc_info=True)
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.critical(self, "Ошибка базы знаний", f"Не удалось открыть базу знаний:\n{e}")

    def _open_engineer_skills_dialog(self):
        """Открывает центр управления знаниями инженера."""
        try:
            from ui.engineer_skills_dialog import EngineerSkillsDialog
            dlg = EngineerSkillsDialog(parent=self)
            dlg.exec()
        except Exception as e:
            logger.error(f"[NeonRoute] Ошибка открытия окна Знания инженера: {e}", exc_info=True)

    def _resolve_model_for_sampling_dialog(self, active_mode: str) -> str:
        """Определяет имя GGUF-модели для активного режима / сессии."""
        cfg = getattr(self, "app_config", None) or {}
        if not cfg:
            try:
                from utils.config_manager import ConfigManager
                cfg = ConfigManager.load_config()
            except Exception:
                cfg = {}

        from utils.config_manager import resolve_global_cloud_active_model_ref
        global_cloud_ref = resolve_global_cloud_active_model_ref(cfg)
        if global_cloud_ref:
            return global_cloud_ref

        sess = getattr(self, "current_session", None)
        if active_mode == "engineer":
            m = cfg.get("engineer_model_name") or cfg.get("engineer_model")
        elif active_mode == "roleplay":
            char_data = (sess.get("character_data") or {}) if isinstance(sess, dict) else {}
            m = char_data.get("character_model") or cfg.get("rp_model_name") or cfg.get("roleplay_model_name") or (sess.get("model_id") if isinstance(sess, dict) else None) or cfg.get("active_model")
        else:
            m = cfg.get("assistant_model_name") or (sess.get("model_id") if isinstance(sess, dict) else None) or cfg.get("active_model")

        m_str = str(m or "").strip()
        if not m_str or m_str.lower().startswith("default"):
            m_str = str(getattr(getattr(self, "lm_client", None), "_last_loaded_model_id", "") or getattr(self, "active_lms_model", "") or "").strip()
        return "" if m_str.lower().startswith("default") else m_str

    def _invalidate_session_context(self, session_id: Optional[str], reason: str) -> None:
        """Drop stale context for one session after its override changed."""
        sid = str(session_id or "").strip()
        if not sid:
            return
        store = getattr(self, "telemetry_store", None)
        if store is None or not hasattr(store, "invalidate_context"):
            return
        try:
            store.invalidate_context(reason, session_id=sid)
        except Exception as exc:
            logger.debug("[DialogController] Context invalidation failed for %s: %s", sid, exc)

    def _invalidate_contexts_for_model(self, model_id: str, reason: str) -> None:
        """Drop stale context for every session that uses the affected model."""
        target = str(model_id or "").strip()
        if not target:
            return
        store = getattr(self, "telemetry_store", None)
        if store is None or not hasattr(store, "invalidate_context"):
            return
        affected = set()
        try:
            affected.update(
                SessionManager.find_session_ids_for_model(
                    target,
                    cfg=getattr(self, "app_config", None),
                )
            )
        except Exception as exc:
            logger.debug("[DialogController] Model session lookup failed: %s", exc)
        current = getattr(self, "current_session", None)
        if isinstance(current, dict):
            sid = str(current.get("id") or "").strip()
            if sid:
                try:
                    from utils.config_manager import resolve_session_model
                    from services.telemetry import model_ids_match
                    raw_mode = str(current.get("mode") or "assistant").strip().lower()
                    raw_type = str(current.get("type") or "").strip().lower()
                    mode = (
                        "engineer"
                        if raw_type == "engineering" or raw_mode in ("engineer", "engineering")
                        else ("roleplay" if raw_mode in ("rp", "roleplay") else "assistant")
                    )
                    effective = str(
                        resolve_session_model(
                            current,
                            mode=mode,
                            cfg=getattr(self, "app_config", None) or {},
                            fallback_model=current.get("model_id") or "",
                        )
                        or ""
                    ).strip()
                    if model_ids_match(effective or current.get("model_id"), target):
                        affected.add(sid)
                except Exception:
                    pass
        for sid in affected:
            self._invalidate_session_context(sid, reason)

    def _open_global_model_sampling_dialog(self, parent=None):
        """Opens ModelSamplingDialog for setting persistent defaults in config.json."""
        from services.session_manager import get_effective_sampling_params
        from utils.config_manager import ConfigManager

        is_eng = self.is_engineer_mode_active()
        active_mode = "engineer" if is_eng else self.current_mode
        target_model = self._resolve_model_for_sampling_dialog(active_mode)
        current_defaults = get_effective_sampling_params(active_mode, model_name=target_model)

        from ui.dialogs.model_sampling_dialog import ModelSamplingDialog
        active_modal = parent or QApplication.activeModalWidget()
        parent_widget = active_modal if active_modal else self
        dlg = ModelSamplingDialog(
            current_params=current_defaults,
            mode=self.current_mode,
            is_engineer_mode=is_eng,
            is_global_defaults=True,
            model_name=target_model,
            parent=parent_widget
        )
        if dlg.exec():
            new_params = dlg.get_sampling_params()
            cfg_key = f"default_sampling_{active_mode}"
            was_reset = bool(getattr(dlg, "was_reset_to_defaults", False))

            if target_model:
                if was_reset:
                    ConfigManager.remove_model_sampling_override(active_mode, target_model)
                else:
                    ConfigManager.set_model_sampling_override(active_mode, target_model, new_params)
            else:
                ConfigManager.update_setting(cfg_key, new_params)

            if getattr(dlg, "context_changed", False) and target_model:
                from pathlib import Path
                tp = Path(target_model)
                with ConfigManager._lock:
                    fresh_cfg = ConfigManager.load_config()
                    overrides = dict(fresh_cfg.get("model_context_overrides") or {})
                    for k_rem in list(overrides.keys()):
                        if k_rem in (target_model, tp.name, tp.stem) or str(k_rem).lower() in (target_model.lower(), tp.name.lower(), tp.stem.lower()):
                            overrides.pop(k_rem, None)
                    ctx_override = dlg.get_context_override()
                    if ctx_override is not None:
                        overrides[tp.name] = int(ctx_override)
                    ConfigManager.update_setting("model_context_overrides", overrides)

                pm = getattr(self, "process_manager", None)
                if pm and hasattr(pm, "clear_kv_slot_cache_async"):
                    pm.clear_kv_slot_cache_async()
                elif pm and hasattr(pm, "clear_kv_slot_cache"):
                    threading.Thread(
                        target=pm.clear_kv_slot_cache,
                        daemon=True,
                        name="KVCacheCleanupWorker",
                    ).start()
                if pm and hasattr(pm, "is_lm_studio_running") and pm.is_lm_studio_running():
                    if hasattr(pm, "restart_llama_server_async"):
                        pm.restart_llama_server_async()

            self.app_config = ConfigManager.load_config()
            if hasattr(self, "chat_controller"):
                self.chat_controller.update_config(self.app_config)
            logger.info(
                f"[ConfigManager] [GLOBAL-DEFAULT] Обновлены дефолты для '{cfg_key}' (model='{target_model}') в config.json: "
                f"temp={new_params.get('temperature')}, min_p={new_params.get('min_p')}, max_tok={new_params.get('max_tokens')}"
            )

            # Если у текущей открытой сессии того же режима is_custom_sampling равен False, сразу обновляем
            if self.current_session and not self.current_session.get("is_custom_sampling", False):
                sess_mode = self.current_session.get("mode", "assistant")
                sess_effective_mode = "engineer" if (sess_mode == "assistant" and is_eng) else sess_mode
                if sess_effective_mode == active_mode:
                    self.current_session["sampling_params"] = dict(new_params)
                    if "is_dm_mode" in new_params:
                        self.current_session["is_dm_mode"] = new_params["is_dm_mode"]
                    self._save_current_session()
                    logger.info(f"[SessionManager] Текущая сессия {self.current_session.get('id')} синхронизирована с новыми дефолтами {active_mode}.")

            if getattr(dlg, "context_changed", False) and target_model:
                self._invalidate_contexts_for_model(target_model, "model_override_changed")

            self.statusBar().showMessage(
                f"Глобальные параметры для режима '{active_mode}' сохранены в config.json (MaxTok: {new_params['max_tokens']}).",
                4000
            )

    def _open_model_sampling_dialog(self, parent=None):
        """Opens ModelSamplingDialog to adjust sampling strictly for the active session."""
        if not self.current_session:
            return
        current_params = dict(self.current_session.get("sampling_params") or {})
        if "is_dm_mode" in self.current_session:
            current_params["is_dm_mode"] = self.current_session.get("is_dm_mode", False)
        is_eng = self.is_engineer_mode_active()
        active_mode = "engineer" if is_eng else self.current_mode
        target_model = self._resolve_model_for_sampling_dialog(active_mode)
        from ui.dialogs.model_sampling_dialog import ModelSamplingDialog
        active_modal = parent or QApplication.activeModalWidget()
        parent_widget = active_modal if active_modal else self
        dlg = ModelSamplingDialog(
            current_params=current_params,
            mode=self.current_mode,
            is_engineer_mode=is_eng,
            is_global_defaults=False,
            model_name=target_model,
            parent=parent_widget
        )
        if dlg.exec():
            new_params = dlg.get_sampling_params()
            if self.current_session:
                self.current_session["sampling_params"] = new_params
                self.current_session["is_custom_sampling"] = not getattr(dlg, "was_reset_to_defaults", False)
                if "is_dm_mode" in new_params:
                    self.current_session["is_dm_mode"] = new_params["is_dm_mode"]
                self._save_current_session()
                logger.info(
                    f"[SessionManager] [CHAT-OVERRIDE] Установлены индивидуальные параметры для сессии "
                    f"'{self.current_session.get('id')}': temp={new_params.get('temperature')}, "
                    f"min_p={new_params.get('min_p')}, max_tok={new_params.get('max_tokens')} (is_custom={self.current_session['is_custom_sampling']})"
                )

            if getattr(dlg, "context_changed", False) or getattr(dlg, "was_reset_to_defaults", False):
                pm = getattr(self, "process_manager", None)
                if pm and hasattr(pm, "clear_kv_slot_cache_async"):
                    pm.clear_kv_slot_cache_async()
                elif pm and hasattr(pm, "clear_kv_slot_cache"):
                    threading.Thread(
                        target=pm.clear_kv_slot_cache,
                        daemon=True,
                        name="KVCacheCleanupWorker",
                    ).start()
                if pm and hasattr(pm, "is_lm_studio_running") and pm.is_lm_studio_running():
                    if hasattr(pm, "restart_llama_server_async"):
                        pm.restart_llama_server_async()
                if self.current_session:
                    self._invalidate_session_context(
                        self.current_session.get("id"),
                        "chat_override_changed",
                    )

            self.statusBar().showMessage(
                f"Параметры сессии сохранены (MaxTok: {new_params['max_tokens']}).",
                4000
            )

    def _on_open_chat_files_clicked(self):
        sess_id = self.current_session.get("id") if self.current_session else None
        WorkspaceLauncher.open_chat_folder(sess_id, mode=self.current_mode)

    def _on_media_clicked(self):
        try:
            self._open_chat_media_gallery()
        except Exception as e:
            logger.error(f"Error in _on_media_clicked: {e}", exc_info=True)

    def _on_rename_clicked(self):
        try:
            self._rename_character_or_dialog()
        except Exception as e:
            logger.error(f"Error in _on_rename_clicked: {e}", exc_info=True)

    def _rename_character_or_dialog(self):
        current_name = ""
        if self.current_mode == "roleplay" and self.active_character:
            current_name = self.active_character.name
        elif self.current_session:
            current_name = self.current_session.get("title", "")

        new_name, ok = QInputDialog.getText(
            self, "Переименовать", "Новое имя:", text=current_name
        )
        if ok and new_name.strip():
            new_name = new_name.strip()
            if self.current_mode == "roleplay" and self.active_character:
                self.active_character.name = new_name
                self.char_name_lbl.setText(new_name)
                if self.current_session and "character_data" in self.current_session and self.current_session["character_data"]:
                    self.current_session["character_data"]["name"] = new_name

            if self.current_session:
                self.current_session["title"] = new_name
                self._save_current_session()
                sess_id = self.current_session["id"]
                if sess_id in self._session_items:
                    _, w = self._session_items[sess_id]
                    w.title_lbl.setText(new_name)

            self._update_header_for_current_state()
            self.statusBar().showMessage(f"Имя изменено на '{new_name}'.", 4000)

    def _open_chat_media_gallery(self, parent=None):
        # Агрегация всех сгенерированных артов из всех чатов
        all_images = []
        sessions_dir = OUTPUTS_DIR / "sessions"
        if sessions_dir.exists():
            for img_p in sessions_dir.rglob("*"):
                if img_p.is_file() and img_p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                    all_images.append(img_p)
        for img_p in OUTPUTS_DIR.glob("*"):
            if img_p.is_file() and img_p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                all_images.append(img_p)

        active_modal = parent or QApplication.activeModalWidget()
        target_parent = active_modal or self

        from ui.dialogs.media_gallery_dialog import ChatMediaGalleryDialog
        dlg = ChatMediaGalleryDialog(
            session_id="all_sessions",
            session_title="Общая галерея",
            image_paths=all_images,
            parent=target_parent
        )
        dlg.exec()



    def show_new_chat_dialog(self):
        """Displays the popup dialog to create a new chat in the selected mode."""
        from ui.dialogs.new_chat_dialog import NewChatDialog
        dlg = NewChatDialog(parent=self)
        btn = self.sidebar.btn_new_chat
        pos = btn.mapToGlobal(QPoint(0, btn.height() + 4))
        dlg.move(pos)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selected_mode:
            self.create_chat(mode=dlg.selected_mode)

    def open_dependency_dialog(self):
        """Открывает диалог проверки и фоновой установки компонентов окружения."""
        try:
            from ui.dialogs.dependency_dialog import DependencyDialog
            dlg = DependencyDialog(parent=self)
            dlg.exec()
        except Exception as e:
            logger.error(f"Не удалось открыть диалог компонентов: {e}")

    def _open_settings_dialog(self, initial_route: str = "system"):
        """Открывает главное окно параметров и настроек Fluent Design."""
        dialog = None
        open_gallery_after = False
        open_bug_report_after = False
        try:
            from ui.dialogs.settings_dialog import SettingsDialog
            dialog = SettingsDialog(self)
            self._active_settings_dialog = dialog
            if initial_route:
                route_map = {
                    "system": 0,
                    "appearance": 1,
                    "dialogs": 2,
                    "help": 3,
                    "cloud": 4,
                    "cloud_image": 5,
                }
                idx = route_map.get(initial_route, 0)
                dialog.switch_to_page(idx)
            dialog.exec()
            open_gallery_after = getattr(dialog, "_requested_open_gallery", False)
            open_bug_report_after = getattr(dialog, "_requested_open_bug_report", False)
        except Exception as e:
            logger.error(f"Не удалось открыть окно настроек: {e}", exc_info=True)
        finally:
            self._active_settings_dialog = None
            if dialog:
                dialog.deleteLater()
            header = getattr(self, "chat_header_bar", None)
            if header is not None and hasattr(header, "refresh_web_search_state"):
                try:
                    header.refresh_web_search_state()
                except Exception:
                    pass
            from PyQt6.QtWidgets import QApplication
            while QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()
            if hasattr(self, "unsetCursor"):
                self.unsetCursor()

        if open_gallery_after and hasattr(self, "_open_characters_gallery_dialog"):
            self._open_characters_gallery_dialog()
        elif open_bug_report_after:
            self.open_bug_report_dialog(source="settings")

    def open_bug_report_dialog(
        self,
        error_summary: str = "",
        traceback_text: str = "",
        source: str = "manual",
    ):
        """Открывает диалог предпросмотра и отправки отчёта об ошибке без дублей и вложенной модальности."""
        from PyQt6.QtCore import QTimer
        from PyQt6.QtWidgets import QApplication

        existing = getattr(self, "_active_bug_report_dialog", None)
        if existing is not None:
            try:
                if existing.isMinimized():
                    existing.showNormal()
                existing.show()
                existing.raise_()
                existing.activateWindow()
                return
            except RuntimeError:
                self._active_bug_report_dialog = None

        active_modal = QApplication.activeModalWidget()
        if active_modal is not None and active_modal is not self:
            try:
                active_modal.close()
            except Exception:
                pass
            QTimer.singleShot(
                0,
                lambda: self.open_bug_report_dialog(
                    error_summary=error_summary,
                    traceback_text=traceback_text,
                    source=source,
                ),
            )
            return

        dialog = None
        try:
            from ui.dialogs.bug_report_dialog import BugReportDialog

            dialog = BugReportDialog(
                parent=self,
                error_summary=error_summary,
                traceback_text=traceback_text,
                source=source,
            )
            self._active_bug_report_dialog = dialog
            dialog.exec()
        except Exception as e:
            logger.error(f"Не удалось открыть диалог отчёта об ошибке: {e}", exc_info=True)
        finally:
            self._active_bug_report_dialog = None
            if dialog is not None:
                dialog.deleteLater()

__all__ = ["DialogControllerMixin"]
