"""Transcript history persisted to %APPDATA%\\SociusDictado\\history.json."""
from __future__ import annotations
import json
import uuid
import os
import wave
from dataclasses import dataclass, asdict
from datetime import datetime
from typing import Optional

import paths


@dataclass
class Item:
    id: str
    date: str          # ISO 8601
    duration: float    # seconds
    model: str
    text: str
    ai_title: Optional[str] = None
    versions: Optional[list] = None   # edit history: [{"id","date","text"}]; None for old items
    audio_file: Optional[str] = None   # nombre del audio; solo mientras no se procesa
    error: Optional[str] = None        # por qué falló el último intento

    @property
    def is_pending(self) -> bool:
        return self.audio_file is not None

    @property
    def audio_path(self) -> Optional[str]:
        return str(paths.audio_dir() / self.audio_file) if self.audio_file else None

    @property
    def words(self) -> int:
        return len(self.text.split())

    @property
    def title(self) -> str:
        if self.is_pending:
            return "Audio sin procesar"
        if self.ai_title and self.ai_title.strip():
            return self.ai_title.strip()
        return self.fallback_title

    @property
    def fallback_title(self) -> str:
        t = self.text.strip()
        if not t:
            return "(vacío)"
        clause = t.splitlines()[0]
        for i, ch in enumerate(clause):
            if ch in ".!?" and i >= 12:
                clause = clause[:i]
                break
        if len(clause) <= 46:
            return clause[:1].upper() + clause[1:]
        cut = clause[:46]
        if " " in cut:
            cut = cut[:cut.rfind(" ")]
        return (cut[:1].upper() + cut[1:]) + "…"

    def date_display(self) -> str:
        try:
            dt = datetime.fromisoformat(self.date)
            return dt.strftime("%m/%d/%y, %I:%M %p")
        except Exception:
            return self.date

    def duration_display(self) -> str:
        s = int(round(self.duration))
        return f"{s // 60}m {s % 60}s" if s >= 60 else f"{s}s"


class Store:
    def __init__(self) -> None:
        self.items: list[Item] = []
        self._load()
        self._recover_orphans()

    def _recover_orphans(self) -> None:
        """Un audio sin entrada en el historial (cierre o fallo a medias) reaparece."""
        known = {i.audio_file for i in self.items}
        for f in paths.audio_dir().glob("*.wav"):
            if f.name in known:
                continue
            try:
                with wave.open(str(f), "rb") as w:
                    seconds = w.getnframes() / float(w.getframerate())
            except Exception:
                seconds = 0.0
            date = datetime.fromtimestamp(f.stat().st_mtime).isoformat()
            self.add_pending(str(f), seconds, "gpt-4o-mini-transcribe", date)

    def add_pending(self, audio_path: str, duration: float, model: str,
                    date: Optional[str] = None) -> str:
        item = Item(id=str(uuid.uuid4()), date=date or datetime.now().isoformat(),
                    duration=duration, model=model, text="",
                    audio_file=os.path.basename(audio_path))
        self.items.insert(0, item)
        self.items.sort(key=lambda i: i.date, reverse=True)
        self._save()
        return item.id

    def get(self, item_id: str) -> Optional[Item]:
        return next((i for i in self.items if i.id == item_id), None)

    def complete(self, item_id: str, text: str) -> None:
        """Transcripción lograda: guarda el texto y borra el audio."""
        it = self.get(item_id)
        if it is None:
            return
        audio = it.audio_path
        it.text = text
        it.versions = [{"id": str(uuid.uuid4()), "date": datetime.now().isoformat(), "text": text}]
        it.audio_file = None
        it.error = None
        self._save()
        self._remove(audio)

    def fail(self, item_id: str, message: str) -> None:
        it = self.get(item_id)
        if it is not None:
            it.error = message
            self._save()

    @staticmethod
    def _remove(path: Optional[str]) -> None:
        if path:
            try:
                os.remove(path)
            except OSError:
                pass

    def _load(self) -> None:
        try:
            with open(paths.history_file(), "r", encoding="utf-8") as f:
                data = json.load(f)
            self.items = [Item(**d) for d in data]
        except Exception:
            self.items = []

    def _save(self) -> None:
        try:
            tmp = str(paths.history_file()) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump([asdict(i) for i in self.items], f, indent=2, ensure_ascii=False)
            os.replace(tmp, paths.history_file())
        except Exception:
            pass

    def add(self, text: str, duration: float, model: str) -> str:
        now = datetime.now().isoformat()
        item = Item(id=str(uuid.uuid4()), date=now,
                    duration=duration, model=model, text=text, ai_title=None,
                    versions=[{"id": str(uuid.uuid4()), "date": now, "text": text}])
        self.items.insert(0, item)
        self._save()
        return item.id

    def set_title(self, item_id: str, title: str) -> None:
        for it in self.items:
            if it.id == item_id:
                it.ai_title = title
                self._save()
                return

    # ---- editing + version history ----
    def versions_of(self, item_id: str) -> list:
        for it in self.items:
            if it.id == item_id:
                return it.versions if it.versions else [{"id": it.id, "date": it.date, "text": it.text}]
        return []

    def update_text(self, item_id: str, new_text: str) -> None:
        """Live edit: set current text, no new version."""
        for it in self.items:
            if it.id == item_id and it.text != new_text:
                it.text = new_text
                self._save()
                return

    def snapshot_version(self, item_id: str) -> None:
        """Record the current text as a new version if it changed."""
        for it in self.items:
            if it.id == item_id:
                vs = it.versions if it.versions else [{"id": it.id, "date": it.date, "text": it.text}]
                if not vs or vs[-1]["text"] != it.text:
                    vs = list(vs) + [{"id": str(uuid.uuid4()), "date": datetime.now().isoformat(), "text": it.text}]
                    it.versions = vs
                    self._save()
                elif it.versions is None:
                    it.versions = vs
                    self._save()
                return

    def restore(self, item_id: str, version: dict) -> None:
        for it in self.items:
            if it.id == item_id:
                vs = it.versions if it.versions else [{"id": it.id, "date": it.date, "text": it.text}]
                it.text = version["text"]
                if not vs or vs[-1]["text"] != version["text"]:
                    vs = list(vs) + [{"id": str(uuid.uuid4()), "date": datetime.now().isoformat(), "text": version["text"]}]
                it.versions = vs
                self._save()
                return

    def delete(self, item_id: str) -> None:
        self.delete_many({item_id})

    def delete_many(self, ids: set[str]) -> None:
        for i in self.items:
            if i.id in ids:
                self._remove(i.audio_path)
        self.items = [i for i in self.items if i.id not in ids]
        self._save()

    def clear(self) -> None:
        self.delete_many({i.id for i in self.items})
