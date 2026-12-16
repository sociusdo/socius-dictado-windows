"""Dictation state machine. Record -> transcribe -> (AI mode) -> paste at cursor.

Background work runs on threads; UI updates are delivered through Qt signals so
the orb/window always update on the main thread.
"""
from __future__ import annotations
import logging
import threading
import time

log = logging.getLogger("controller")

from PyQt6.QtCore import QObject, pyqtSignal

import ai
import config
import paster
import store as store_mod
from recorder import Recorder
from transcriber import transcribe, TranscribeError

# States
IDLE = "idle"
RECORDING = "recording"
TRANSCRIBING = "transcribing"
DONE = "done"            # pasted -> green
COPIED_ONLY = "copied"   # amber
ERROR = "error"
NEEDS_KEY = "needs_key"


class Controller(QObject):
    state_changed = pyqtSignal(str)
    level_changed = pyqtSignal(float)
    history_changed = pyqtSignal()
    # emitted from the hotkey thread; connected queued -> runs on main thread
    trigger_primary = pyqtSignal()
    trigger_toggle_window = pyqtSignal()
    trigger_hotkey = pyqtSignal()
    processed = pyqtSignal(str)          # terminó un "Procesar" desde la ventana
    need_key_signal = pyqtSignal()

    def __init__(self, store: store_mod.Store) -> None:
        super().__init__()
        self.store = store
        self._state = IDLE
        self.last_transcript = ""
        self._run = 0                    # descarta resultados de intentos cancelados
        self.processing: set[str] = set()
        self._current_id = ""
        self._recording_started = 0.0
        self.open_window = None   # set by main: callable to open the window
        self.recorder = Recorder(on_level=lambda lv: self.level_changed.emit(lv))
        self.trigger_primary.connect(self.primary_tap)
        self.trigger_hotkey.connect(self.hotkey_toggle)

    @property
    def state(self) -> str:
        return self._state

    def _set_state(self, s: str) -> None:
        self._state = s
        self.state_changed.emit(s)

    # ---- primary action (orb click) ----
    def primary_tap(self) -> None:
        if self._state in (IDLE, DONE, COPIED_ONLY, ERROR, NEEDS_KEY):
            self._begin()
        elif self._state == RECORDING:
            self._finish_and_transcribe()

    # ---- dictate hotkey: empieza, termina o cancela. Nunca abre la ventana. ----
    def hotkey_toggle(self) -> None:
        if self._state == TRANSCRIBING:
            self.cancel()
        elif self._state == RECORDING:
            self._finish_and_transcribe()
        elif not config.has_api_key():
            self._set_state(NEEDS_KEY)
            self._flash_back(2.5)
        else:
            self._begin()

    def _begin(self) -> None:
        if not config.has_api_key():
            self._set_state(NEEDS_KEY)
            self.need_key_signal.emit()
            return
        try:
            self.recorder.start()
            self._recording_started = time.time()
            self._beep(880)
            self._set_state(RECORDING)
        except Exception as e:
            log.exception("recorder start failed")
            self.last_error = str(e)
            self._set_state(ERROR)
            self._flash_back()

    def _finish_and_transcribe(self) -> None:
        wav = self.recorder.stop()
        duration = time.time() - self._recording_started
        log.info("recording stopped: %.1fs wav=%s", duration, wav)
        self._beep(660)
        if not wav:
            self._set_state(IDLE)
            return
        # Primero queda en el historial; solo después se intenta transcribir.
        item_id = self.store.add_pending(wav, duration, config.get("model"))
        self.history_changed.emit()
        self._run += 1
        self._current_id = item_id
        self.processing.add(item_id)     # "Procesar" queda bloqueado mientras tanto
        self._set_state(TRANSCRIBING)
        threading.Thread(target=self._worker, args=(item_id, wav, self._run), daemon=True).start()

    def _worker(self, item_id: str, wav: str, run: int) -> None:
        try:
            text = self._transcribe_and_save(item_id, wav, lambda: run != self._run)
        except Exception as e:
            if run == self._run:
                self.last_error = str(e)
                self._set_state(ERROR)
                self._flash_back()
            return
        finally:
            self.processing.discard(item_id)
            self.processed.emit(item_id)
        if text is not None:
            self._deliver(text)

    def _transcribe_and_save(self, item_id: str, wav: str, cancelled) -> str | None:
        try:
            raw = transcribe(wav)
            if cancelled():
                return None
            text = ai.apply_mode(config.get("ai_mode") or "none", raw)
            if cancelled():
                return None
        except Exception as e:
            if isinstance(e, TranscribeError):
                log.error("transcribe failed: %s", e)
            else:
                log.exception("worker failed")
            if not cancelled():
                self.store.fail(item_id, str(e))
                self.history_changed.emit()
            raise
        self.last_transcript = text
        self.store.complete(item_id, text)
        self.history_changed.emit()
        threading.Thread(target=self._title_worker, args=(item_id, text), daemon=True).start()
        return text

    def process(self, item_id: str) -> None:
        """Botón "Procesar": reintenta con el audio guardado, sin pegar."""
        item = self.store.get(item_id)
        if item is None or not item.is_pending or item_id in self.processing:
            return
        self.processing.add(item_id)

        def go():
            try:
                self._transcribe_and_save(item_id, item.audio_path, lambda: False)
                if self._state == ERROR:
                    self._set_state(IDLE)
            except Exception:
                pass      # el motivo ya quedó guardado en el item
            finally:
                self.processing.discard(item_id)
                self.processed.emit(item_id)

        threading.Thread(target=go, daemon=True).start()

    def _title_worker(self, item_id: str, text: str) -> None:
        t = ai.make_title(text)
        if t:
            self.store.set_title(item_id, t)
            self.history_changed.emit()

    def _deliver(self, text: str) -> None:
        ok = paster.paste_at_cursor(text)   # Windows: no permission needed
        log.info("delivered %d chars, pasted=%s", len(text), ok)
        self._set_state(DONE if ok else COPIED_ONLY)
        self._flash_back()

    def _flash_back(self, seconds: float = 1.0) -> None:
        def go():
            time.sleep(seconds)
            if self._state in (DONE, COPIED_ONLY, ERROR, NEEDS_KEY):
                self._set_state(IDLE)
        threading.Thread(target=go, daemon=True).start()

    # ---- menu actions ----
    def menu_action(self) -> None:
        if self._state in (RECORDING, TRANSCRIBING):
            self.cancel()
        elif self.open_window:
            self.open_window()

    def cancel(self) -> None:
        if self.recorder.is_recording:
            self.recorder.cancel()
        elif self._state == TRANSCRIBING:
            self._run += 1
            self.processing.discard(self._current_id)
            self.store.fail(self._current_id, "Cancelaste la transcripción.")
            self.history_changed.emit()
        self._set_state(IDLE)

    # ---- helpers ----
    def _beep(self, freq: int) -> None:
        if not config.get("sound"):
            return
        def go():
            try:
                import winsound
                winsound.Beep(freq, 90)
            except Exception:
                pass
        threading.Thread(target=go, daemon=True).start()
