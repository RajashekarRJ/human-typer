"""Typing profiles and app settings, stored as JSON in %APPDATA%\\HumanTyper."""
from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

from .engine import Profile

APP_DIR = Path(os.environ.get("APPDATA") or Path.home()) / "HumanTyper"

BUILTIN_PROFILES: dict[str, Profile] = {
    "Natural": Profile(),
    "Fast & confident": Profile(
        wpm=95, variability=25, rhythm_drift=25, hard_slowdown=35, key_hold=70, word_pause=30,
        sentence_pause=300, thinking_rate=1, typo_rate=1.2, notice_delay=1,
    ),
    "Careful writer": Profile(
        wpm=45, variability=40, rhythm_drift=35, hard_slowdown=60, key_hold=95, word_pause=90,
        sentence_pause=900, thinking_rate=6, typo_rate=1, notice_delay=0.5,
    ),
    "Developer": Profile(
        wpm=75, variability=30, rhythm_drift=25, hard_slowdown=25, key_hold=75, word_pause=40,
        sentence_pause=250, thinking_rate=2, typo_rate=1.2, notice_delay=1,
    ),
    "Hunt & peck": Profile(
        wpm=25, variability=60, rhythm_drift=45, hard_slowdown=90, key_hold=120, word_pause=150,
        sentence_pause=1200, thinking_rate=8, typo_rate=3, notice_delay=0.5,
    ),
}

_FIRST_BUILTINS = ["Natural", "Fast & confident", "Careful writer", "Hunt & peck"]

DEFAULT_SETTINGS = {
    "input_mode": "text",
    "delivery_mode": "background",
    "start_delay": 3.0,
    "minimize_on_start": True,
    "pause_on_focus_change": True,
    "shift_enter": False,
    "trim_indent": False,
    "theme": "system",
    "editor_font": "sans",
    # Global shortcuts: modifiers (RegisterHotKey MOD_* flags), virtual key, display label
    "hotkey_toggle": {"mods": 0, "vk": 0x78, "label": "F9"},
    "hotkey_stop": {"mods": 0, "vk": 0x79, "label": "F10"},
    "hotkey_visibility": {"mods": 0, "vk": 0x77, "label": "F8"},
}


class ProfileStore:
    def __init__(self, path: Path | None = None):
        self.path = path or APP_DIR / "profiles.json"
        self.profiles: dict[str, Profile] = {}
        self.settings = dict(DEFAULT_SETTINGS)
        self.active = ""
        self.draft: dict | None = None  # unsaved slider values for the active profile
        self.text = ""                  # last text in the editor
        self.load()

    def load(self) -> None:
        try:
            data = json.loads(self.path.read_text("utf-8"))
        except (OSError, ValueError):
            data = {}
        for name, values in (data.get("profiles") or {}).items():
            try:
                self.profiles[str(name)] = Profile.from_dict(values)
            except (TypeError, ValueError):
                pass
        if not self.profiles:
            self.profiles = {k: replace(v) for k, v in BUILTIN_PROFILES.items()}
        # Offer presets added in later versions once, without restoring deleted ones.
        seen = data.get("seen_builtins", _FIRST_BUILTINS if data else list(BUILTIN_PROFILES))
        for name, profile in BUILTIN_PROFILES.items():
            if name not in seen and name not in self.profiles:
                self.profiles[name] = replace(profile)
        for key, value in (data.get("settings") or {}).items():
            if key in DEFAULT_SETTINGS and type(value) is type(DEFAULT_SETTINGS[key]) \
                    or (key == "start_delay" and type(value) is int):
                if isinstance(value, dict) and not (
                        isinstance(value.get("mods"), int) and isinstance(value.get("vk"), int)
                        and isinstance(value.get("label"), str)):
                    continue
                self.settings[key] = value
        active = data.get("active")
        self.active = active if active in self.profiles else self.names()[0]
        draft = data.get("draft")
        self.draft = draft if isinstance(draft, dict) else None
        text = data.get("text")
        self.text = text if isinstance(text, str) else ""

    def save(self) -> None:
        data = {
            "active": self.active,
            "settings": self.settings,
            "profiles": {k: v.to_dict() for k, v in self.profiles.items()},
            "draft": self.draft,
            "text": self.text,
            "seen_builtins": list(BUILTIN_PROFILES),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), "utf-8")
        os.replace(tmp, self.path)

    def names(self) -> list[str]:
        return list(self.profiles)

    def get(self, name: str) -> Profile:
        return replace(self.profiles[name])

    def put(self, name: str, profile: Profile) -> None:
        self.profiles[name] = replace(profile)

    def rename(self, old: str, new: str) -> None:
        self.profiles = {(new if k == old else k): v for k, v in self.profiles.items()}
        if self.active == old:
            self.active = new

    def delete(self, name: str) -> None:
        if len(self.profiles) > 1:
            self.profiles.pop(name, None)
            if self.active == name:
                self.active = self.names()[0]
