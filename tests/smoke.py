"""Prueba sin red ni micrófono: audios a salvo, Procesar, atajo y botones.
Se corre con: python tests/smoke.py"""
import os
import sys
import tempfile
import time
import wave

os.environ["APPDATA"] = tempfile.mkdtemp()
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from PyQt6.QtGui import QFontMetrics
from PyQt6.QtWidgets import QApplication, QPushButton

import config
import controller as C
import paths
import store as store_mod
import transcriber
from window import MainWindow

app = QApplication(sys.argv)
config.has_api_key = lambda: True
config.get_api_key = lambda: "test"


def wav():
    path = str(paths.audio_dir() / f"rec-{time.time_ns()}.wav")
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(b"\0\0" * 16000)
    return path


def wait(cond):
    end = time.time() + 10
    while not cond():
        app.processEvents(); time.sleep(0.02)
        assert time.time() < end, "tiempo agotado"


class Resp:
    status_code = 429
    text = '{"error":{"code":"insufficient_quota"}}'


# Sin saldo: un solo intento y un mensaje claro.
calls = []
transcriber.requests.post = lambda *a, **k: calls.append(1) or Resp()
store = store_mod.Store()
ctrl = C.Controller(store)
ctrl._beep = lambda f: None
ctrl._deliver = lambda text: None
win = MainWindow(store, ctrl, app.quit)

audio = wav()
ctrl.recorder.stop = lambda: audio
ctrl._recording_started = time.time()
ctrl._finish_and_transcribe()
wait(lambda: ctrl.state == C.ERROR)
item = store.items[0]
assert len(calls) == 1 and item.is_pending and os.path.exists(audio)
assert "no tiene saldo" in item.error, item.error
assert store_mod.Store().items[0].is_pending          # sobrevive a un reinicio

# Procesar usa el mismo audio y luego lo borra.
history = win.history
history.list.setCurrentRow(0); app.processEvents()
assert history.stack.currentWidget() is history.pending
C.transcribe = lambda p: "Hola, esto es una prueba."
C.ai.make_title = lambda t: None
history.pending.process_btn.click()
wait(lambda: not store.items[0].is_pending and history.stack.currentWidget() is history.editor)
assert store.items[0].text.startswith("Hola") and not os.path.exists(audio)

# Un audio huérfano reaparece, y borrarlo elimina el archivo.
orphan = wav()
again = store_mod.Store()
pending = next(i for i in again.items if i.is_pending)
again.delete(pending.id)
assert not os.path.exists(orphan)

# El atajo sin API key no abre la ventana.
asked = []
ctrl.need_key_signal.connect(lambda: asked.append(1))
config.has_api_key = lambda: False
ctrl.hotkey_toggle()
assert ctrl.state == C.NEEDS_KEY and not asked
ctrl.primary_tap()
assert asked

# Ningún botón queda más angosto que su texto, con la ventana al mínimo.
win.resize(1, 1); win.show()
for tab in range(win.count()):
    win.setCurrentIndex(tab); app.processEvents()
    for b in win.findChildren(QPushButton):
        if b.isVisible() and b.text():
            need = QFontMetrics(b.font()).horizontalAdvance(b.text())
            assert b.width() >= need, (b.text(), b.width(), need)
    if len(sys.argv) > 1:
        win.grab().save(os.path.join(sys.argv[1], f"tab{tab}.png"))

print("OK")
