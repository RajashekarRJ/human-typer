"""Human Typer desktop app: an HTML interface (pywebview + WebView2) over the
typing engine.

The UI only renders. All typing state lives in Controller, which the page
talks to through Api (window.pywebview.api.* in JavaScript); the controller
pushes events back with HT.receive([...]).
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import queue
import subprocess
import tempfile
import threading
import time
from dataclasses import replace
from ctypes import wintypes
from pathlib import Path
from collections.abc import Callable

import webview

from . import __version__, logo
from .engine import HumanTyper, Profile, normalize, playback_timeline
from .desktop import DesktopFeedback
from .hotkeys import HotkeyListener, validate as validate_hotkey
from .keyboard import KeyboardSink, own_window_is_foreground
from .ldplayer import LDPlayerBackgroundSink, ldplayer_console
from .profiles import BUILTIN_PROFILES, ProfileStore
from .remote_draft import DraftReceiver, send_draft
from .runner import PreviewSink, TypingSession, estimate_session_seconds
from .targeting import (
    ANYDESK_BACKGROUND_ISSUE, BackgroundInputUnavailable, BackgroundSink, ChromiumBackgroundSink, JumpDesktopBackgroundSink,
    TelegramBackgroundSink, WindowTarget, capture_jump_input, is_anydesk_window, is_chromium,
    is_jump_desktop, is_telegram, list_targets,
)
from .tray import TrayIcon

WEB_DIR = Path(__file__).with_name("web")
startup_log = logging.getLogger("humantyper.startup")
TITLE = "Human Typer"
FEEDBACK_USERNAME = "Akira_Saito"
ACTIVE = {"countdown", "waiting", "typing", "paused"}
THEME_BG = {"dark": "#202020", "light": "#F3F3F3"}  # Windows 11 window backgrounds
RHYTHM_SAMPLE = "Hi Sam, thanks for the update! What time works on Friday? I'll send the #budget file (v2) tonight."
HOTKEY_ACTIONS = ("hotkey_toggle", "hotkey_stop", "hotkey_visibility")


def _clock(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def rhythm_bars(profile: Profile, count: int = 64, *, overlap: bool = True) -> list[list]:
    """Keystroke intervals for a fixed sample: [[seconds, is_backspace], ...]."""
    result = []
    previous = 0.0
    for index, (key, down, _) in enumerate(playback_timeline(
            HumanTyper(profile, seed=42).plan(RHYTHM_SAMPLE), overlap=overlap)):
        if index:
            result.append([round(down - previous, 4), key.char is None])
        previous = down
        if len(result) >= count:
            break
    return result


# -- small Win32 helpers ----------------------------------------------------------

def _clipboard_text() -> str:
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = (wintypes.HGLOBAL,)
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = (wintypes.HGLOBAL,)
    if not user32.OpenClipboard(None):
        return ""
    try:
        handle = user32.GetClipboardData(13)  # CF_UNICODETEXT
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(handle)
        try:
            return ctypes.wstring_at(ptr) if ptr else ""
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _own_main_window() -> int | None:
    user32 = ctypes.windll.user32
    found: list[int] = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def check(hwnd, _):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == os.getpid() and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(64)
            user32.GetWindowTextW(hwnd, buf, 64)
            if buf.value == TITLE:
                found.append(hwnd)
        return True

    user32.EnumWindows(proc(check), 0)
    return found[0] if found else None


_DEFAULT_PALETTE = ["#99EBFF", "#4CC2FF", "#0091F8", "#0078D4", "#005FB8", "#004275", "#002642"]


def system_appearance() -> dict:
    """Windows light/dark mode and the user's accent colour palette.

    The palette is Light3, Light2, Light1, Base, Dark1, Dark2, Dark3: WinUI uses
    Light2 for accent fills in dark mode and Dark1 in light mode.
    """
    import winreg

    dark, palette = True, list(_DEFAULT_PALETTE)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            dark = winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        pass
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Accent") as key:
            raw = winreg.QueryValueEx(key, "AccentPalette")[0]
        if len(raw) >= 28:
            palette = [f"#{raw[i]:02X}{raw[i + 1]:02X}{raw[i + 2]:02X}" for i in range(0, 28, 4)]
    except OSError:
        pass
    return {"dark": dark, "palette": palette}


def _resolve_theme(theme: str) -> str:
    if theme in ("light", "dark"):
        return theme
    return "dark" if system_appearance()["dark"] else "light"


def _style_title_bar(theme: str) -> None:
    """Dark or light Windows title bar in the page's background colour."""
    hwnd = _own_main_window()
    if not hwnd:
        return
    theme = _resolve_theme(theme)
    dwm = ctypes.windll.dwmapi
    dark = ctypes.c_int(1 if theme == "dark" else 0)
    dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), 20, ctypes.byref(dark), 4)
    rgb = THEME_BG[theme].lstrip("#")
    colorref = wintypes.DWORD(int(rgb[4:6] + rgb[2:4] + rgb[0:2], 16))
    dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), 35, ctypes.byref(colorref), 4)


# -- controller -------------------------------------------------------------------

class Controller:
    def __init__(self) -> None:
        self.store = ProfileStore()
        self.window: webview.Window | None = None
        self.lock = threading.RLock()
        self.session: TypingSession | None = None
        self.preview: TypingSession | None = None
        self.target: WindowTarget | None = None
        self._jump_target: WindowTarget | None = None
        self._jump_input: WindowTarget | None = None
        self.session_mode = "background"
        self.session_focus_target: WindowTarget | None = None
        self.state = "idle"
        self.status = {"state": "idle", "title": "Ready", "detail": self.ready_detail(), "tone": "idle"}
        self.doc_text = self.store.text
        self.doc_values = self.store.draft or self.store.get(self.store.active).to_dict()
        self.offsets: list[int] = []
        self.progress = (0, 0, 0.0, 0)
        self._last_progress = 0.0
        self.outbox: list[dict] = []
        self.ready = False
        self.running = True
        self.hotkey_q: queue.Queue = queue.Queue()
        self.hotkeys: HotkeyListener | None = None
        self.hotkeys_failed: list[str] = []
        self.feedback = DesktopFeedback()
        self.tray_actions: queue.Queue = queue.Queue()
        self.tray = TrayIcon(self.tray_actions.put)
        self._exit_requested = False
        self._hidden_to_tray = False
        self._window_minimized = False
        self._tray_hint_shown = False
        self._shutdown_done = False
        self._draft_receiver: DraftReceiver | None = None

    # -- events to the page -----------------------------------------------------

    def push(self, **event) -> None:
        with self.lock:
            self.outbox.append(event)

    def set_status(self, state: str, title: str, detail: str = "", tone: str = "idle",
                   *, focus_target: str | None = None) -> None:
        self.state = state
        self.status = {"state": state, "title": title, "detail": detail, "tone": tone}
        if state in ACTIVE and self.session_focus_target is not None:
            focus_target = self.session_focus_target.token
        if focus_target is not None:
            self.status["focusTarget"] = focus_target
        self.push(kind="status", **self.status)
        self.feedback.update(state, self.progress[0], self.progress[1])

    def flush(self) -> None:
        with self.lock:
            events, self.outbox = self.outbox, []
        if events and self.ready and self.window:
            try:
                self.window.evaluate_js(f"window.HT && HT.receive({json.dumps(events)})")
            except Exception:
                pass

    # -- state for the page ---------------------------------------------------------

    def snapshot(self) -> dict:
        s = self.store
        return {
            "profiles": {k: v.to_dict() for k, v in s.profiles.items()},
            "builtins": list(BUILTIN_PROFILES),
            "active": s.active,
            "values": self.doc_values,
            "settings": s.settings,
            "text": self.doc_text,
            "status": self.status,
            "system": system_appearance(),
            "hotkeysFailed": self.hotkeys_failed,
            "target": self.target.describe() if self.target else None,
        }

    def _trim_indent(self) -> bool:
        return self.store.settings["input_mode"] != "code" and bool(self.store.settings["trim_indent"])

    def effective_profile(self, values: dict, mode: str) -> Profile:
        return Profile.from_dict(values)

    def sync(self, text: str, values: dict) -> dict:
        """The page reports its text and slider values; answer with an estimate."""
        self.doc_text, self.doc_values = text, values
        saved = self.store.get(self.store.active).to_dict()
        self.store.draft = values if values != saved else None
        self.store.text = text
        clean, _ = normalize(text, self._trim_indent())
        mode = self.store.settings["delivery_mode"]
        code_mode = self.store.settings["input_mode"] == "code" and mode == "foreground"
        seconds = estimate_session_seconds(clean, self.effective_profile(values, mode),
                                           code_mode=code_mode,
                                           persona=self.store.active,
                                           overlap=mode != "background")
        effective = len(clean) / 5 / (seconds / 60) if seconds else 0
        return {
            "chars": len(clean),
            "words": len(clean.split()),
            "time": _clock(seconds),
            "wpm": round(effective),
        }

    def save(self) -> None:
        try:
            self.store.save()
        except OSError:
            pass

    # -- hotkeys ----------------------------------------------------------------------

    def key(self, action: str) -> str:
        """Display label of a hotkey: key('toggle') -> 'F9'."""
        return self.store.settings[f"hotkey_{action}"]["label"]

    def ready_detail(self) -> str:
        if self.store.settings["delivery_mode"] == "foreground":
            return f"Press Start or {self.key('toggle')}, then focus the destination during the countdown."
        return f"Select one target window, then press Start or {self.key('toggle')}."

    def select_target(self, token: str) -> dict:
        with self.lock:
            if self.session:
                return {"ok": False, "message": "Stop typing before changing the target."}
            self.stop_receiving_drafts()
            self._jump_target = self._jump_input = None
            if not token:
                self.target = None
                return {"ok": True, "target": None}
            target = next((t for t in list_targets() if t.token == token), None)
            if not target:
                self.target = None
                return {"ok": False, "message": "That window closed. Choose another target; the window list updates automatically."}
            self.target = target
            description = target.describe()
            if description.get("jumpDesktop"):
                self._jump_target = target
            return {"ok": True, "target": description}

    def receiver_state(self) -> dict:
        with self.lock:
            receiver = self._draft_receiver
            return {"code": receiver.code if receiver and receiver.active else ""}

    def stop_receiving_drafts(self) -> None:
        with self.lock:
            receiver, self._draft_receiver = self._draft_receiver, None
            if receiver:
                receiver.close()

    def start_receiving_drafts(self) -> dict:
        with self.lock:
            if existing := self.receiver_state()["code"]:
                return {"ok": True, "code": existing}
            if (not self.running or self.session or self.store.settings["delivery_mode"] != "background"
                    or not self.target or self.target.background_issue()):
                return {"ok": False, "message": "Select a local text editor in Background mode before receiving."}
            try:
                sink = BackgroundSink(self.target, native_only=True)
                sink.acquire()
            except (OSError, RuntimeError) as exc:
                return {"ok": False, "message": str(exc)}

            def accept(text: str) -> str:
                with self.lock:
                    if self._draft_receiver is not receiver or not receiver.active or not self.running:
                        return "Receiving has ended on the remote PC."
                    if self.session or self.preview:
                        return "Human Typer is busy on the remote PC."
                    try:
                        sink.acquire()
                    except (OSError, RuntimeError) as exc:
                        return str(exc)
                    result = self.start(text, pinned_sink=sink)
                    if result["ok"]:
                        self.push(kind="remoteDraft", text=text)
                        return ""
                    return result.get("message", "There is no text to type.")

            try:
                receiver = DraftReceiver(accept)
            except OSError:
                return {"ok": False, "message": "Could not listen on TCP port 47762 on this PC."}
            self._draft_receiver = receiver
            return {"ok": True, "code": receiver.code}

    def _remember_jump_input(self) -> None:
        with self.lock:
            if self._jump_target is not None and not self.session:
                recipient = capture_jump_input(self._jump_target)
                if recipient is not None:
                    self._jump_input = recipient

    def start_hotkeys(self, config: dict | None = None) -> list[str]:
        """(Re)register the global hotkeys; return labels Windows refused."""
        config = config or {a: self.store.settings[a] for a in HOTKEY_ACTIONS}
        if self.hotkeys:
            self.hotkeys.stop()
        callbacks = {"hotkey_toggle": lambda: self.hotkey_q.put("toggle"),
                     "hotkey_stop": lambda: self.hotkey_q.put("stop"),
                     "hotkey_visibility": lambda: self.hotkey_q.put("visibility")}
        listener = HotkeyListener([(config[a]["mods"], config[a]["vk"], callbacks[a]) for a in HOTKEY_ACTIONS])
        listener.start()
        listener.ready.wait(2)
        self.hotkeys = listener
        self.hotkeys_failed = [config[HOTKEY_ACTIONS[i]]["label"] for i in listener.failed]
        return self.hotkeys_failed

    def suspend_hotkeys(self, suspended: bool) -> None:
        """Release the hotkeys while the user records a new one."""
        if suspended:
            if self.hotkeys:
                self.hotkeys.stop()
                self.hotkeys = None
        elif not self.hotkeys:
            self.start_hotkeys()

    def set_hotkey(self, action: str, combo: dict) -> dict:
        if action not in HOTKEY_ACTIONS:
            return {"ok": False, "message": "Unknown shortcut."}
        try:
            combo = {"mods": int(combo["mods"]) & 0xF, "vk": int(combo["vk"]), "label": str(combo["label"])[:40]}
        except (KeyError, TypeError, ValueError):
            return {"ok": False, "message": "That key combination can't be used."}
        problem = validate_hotkey(combo["mods"], combo["vk"])
        if problem:
            return {"ok": False, "message": problem}
        for other_action in HOTKEY_ACTIONS:
            if other_action == action:
                continue
            other = self.store.settings[other_action]
            if (other["mods"], other["vk"]) == (combo["mods"], combo["vk"]):
                return {"ok": False, "message": f"{combo['label']} is already used for another shortcut."}
        old = {a: self.store.settings[a] for a in HOTKEY_ACTIONS}
        if self.start_hotkeys({**old, action: combo}):
            self.start_hotkeys(old)
            return {"ok": False, "message": f"{combo['label']} is already used by Windows or another app. Try another."}
        self.store.settings[action] = combo
        self.save()
        self._refresh_idle_status()
        return {"ok": True, "settings": self.store.settings}

    def reset_hotkeys(self) -> dict:
        from .profiles import DEFAULT_SETTINGS
        for action in HOTKEY_ACTIONS:
            self.store.settings[action] = dict(DEFAULT_SETTINGS[action])
        failed = self.start_hotkeys()
        self.save()
        self._refresh_idle_status()
        message = f"{' and '.join(failed)} is used by another app." if failed else ""
        return {"ok": not failed, "message": message, "settings": self.store.settings}

    def _refresh_idle_status(self) -> None:
        if self.state == "idle" and self.status["title"] == "Ready":
            self.set_status("idle", "Ready", self.ready_detail(), "idle")

    # -- typing ---------------------------------------------------------------------

    def _launch(self, via_hotkey: bool) -> tuple[float, bool]:
        """(delay, minimize). From a hotkey in another app we can go right away."""
        if via_hotkey and not own_window_is_foreground():
            return 0.35, False
        st = self.store.settings
        return float(st["start_delay"]), bool(st["minimize_on_start"])

    def start(self, text: str | None = None, values: dict | None = None, via_hotkey: bool = False,
              *, focus_target_id: str | None = None, pinned_sink: BackgroundSink | None = None) -> dict:
        with self.lock:
            if self.session:
                return {"ok": False}
            st = self.store.settings
            mode = st["delivery_mode"]
            if pinned_sink is not None and (mode != "background" or self.target != pinned_sink.target):
                return {"ok": False, "message": "The destination changed on the remote PC. Start receiving again."}
            if text is not None:
                self.doc_text = text
            if values is not None:
                self.doc_values = values
            focus_target = None
            if focus_target_id is not None:
                if (mode != "background" or not self.target or self.target.token != focus_target_id
                        or not self.target.valid()):
                    return {"ok": False, "message": "Select the destination window again before using Focus mode."}
                focus_target = self.target
                mode = "foreground"
            clean, offsets = normalize(self.doc_text, pinned_sink is None and self._trim_indent())
            if not clean.strip() and (mode != "background" or "\n" not in clean):
                self.set_status("idle", "Nothing to type", "Paste or write some text first.", "wait")
                return {"ok": False}
            if mode == "background":
                if not self.target or not self.target.valid():
                    message = "Select an open target window before starting."
                    self.set_status("idle", "Choose a target", message, "wait")
                    return {"ok": False, "message": message}
                if issue := self.target.background_issue():
                    title = "Background typing unavailable"
                    focus = None if issue == ANYDESK_BACKGROUND_ISSUE else self.target.token
                    self.progress = (0, len(clean), 0.0, 0)
                    self.set_status("idle", title, issue, "wait", focus_target=focus)
                    self._push_progress()
                    if via_hotkey:
                        self.push(kind="toast", title=title, text=issue, tone="warning")
                    return {"ok": False, "message": issue, **({"focusTarget": focus} if focus else {})}
            profile = self.effective_profile(self.doc_values, mode)
            # Focus-mode code adapts indentation with Tab/Shift+Tab for editors
            # that auto-indent. Background delivery cannot safely manipulate
            # that keyboard state, so it sends the source text literally.
            code_mode = st["input_mode"] == "code" and mode == "foreground"
            if pinned_sink is not None:
                sink = pinned_sink
                delay, minimize = float(st["start_delay"]), False
            elif mode == "background":
                jump = is_jump_desktop(self.target)
                chromium = not jump and is_chromium(self.target)
                telegram = not jump and not chromium and is_telegram(self.target)
                console = None if jump or chromium or telegram else ldplayer_console(self.target)
                if telegram and ("\t" in clean or any(ord(ch) > 0xFFFF for ch in clean)):
                    return {"ok": False, "message": "Telegram Background mode cannot enter tabs or characters such as 🎉. "
                            "Remove them before starting or choose Focus mode."}
                if st["shift_enter"] and "\n" in clean:
                    return {"ok": False, "message": "Shift+Enter requires Focus mode. "
                            "Turn it off to send ordinary Enter in Background mode."}
                try:
                    if jump:
                        recipient = capture_jump_input(self.target) or self._jump_input
                        sink = JumpDesktopBackgroundSink(self.target, recipient, text=clean)
                    elif chromium:
                        sink = ChromiumBackgroundSink(self.target, text=clean)
                    elif telegram:
                        sink = TelegramBackgroundSink(self.target)
                    elif console:
                        sink = LDPlayerBackgroundSink(self.target, console, needs_enter="\n" in clean)
                    else:
                        sink = BackgroundSink(self.target)
                except BackgroundInputUnavailable as exc:
                    self.set_status("idle", "No background input field", str(exc), "wait",
                                    focus_target=self.target.token)
                    if via_hotkey:
                        self.push(kind="toast", title="Background typing unavailable", text=str(exc), tone="warning")
                    return {"ok": False, "message": str(exc), "focusTarget": self.target.token}
                except (RuntimeError, OSError) as exc:
                    self.set_status("idle", "Cannot use this target", str(exc), "error")
                    return {"ok": False, "message": str(exc)}
                delay, minimize = float(st["start_delay"]), False
            elif mode == "foreground":
                options = {"target": focus_target} if focus_target is not None else {}
                sink = KeyboardSink(shift_enter=bool(st["shift_enter"]), scan_code_window=is_anydesk_window,
                                    **options)
                delay, minimize = self._launch(via_hotkey)
            else:
                return {"ok": False, "message": "Choose a valid delivery mode."}
            self.session_mode = mode
            self.session_focus_target = focus_target
            self.offsets = offsets
            self.progress = (0, len(clean), 0.0, 0)
            self.session = TypingSession(
                clean, profile, sink,
                start_delay=delay, guard_focus=True, persona=self.store.active, code_mode=code_mode,
            )
            self.session.start()
            self.push(kind="started", text=self.doc_text)
        if minimize and self.window:
            threading.Timer(0.12, self.window.minimize).start()
        return {"ok": True}

    def toggle(self, via_hotkey: bool = False) -> None:
        with self.lock:
            session = self.session
            if not session:
                self.start(via_hotkey=via_hotkey)
                return
            if self.state != "paused":
                session.pause()
                return
            delay, minimize = (0.0, False) if self.session_mode == "background" else self._launch(via_hotkey)
            session.resume(delay)
        if minimize and self.window:
            threading.Timer(0.12, self.window.minimize).start()

    def stop(self) -> None:
        with self.lock:
            if self.session:
                self.session.stop()

    def _session_destination(self) -> str:
        if self.session_mode == "foreground":
            sink = getattr(self.session, "sink", None)
            title = getattr(sink, "target_title", None)
            return title if isinstance(title, str) and title else "Focused window"
        return self.target.title if self.target else "Selected application"

    def _on_session(self, ev) -> None:
        if ev[0] == "progress":
            _, done, total, elapsed, fixes = ev
            self.progress = (done, total, elapsed, fixes)
            now = time.monotonic()
            if now - self._last_progress >= 0.1 or done == total:
                self._last_progress = now
                self._push_progress()
            return
        _, name, info = ev
        focus_detail = (f"Click the destination text field in {self.session_focus_target.title}."
                        if self.session_focus_target is not None else None)
        if name == "countdown":
            verb = "Starting" if info["phase"] == "start" else "Resuming"
            detail = ("You can work in other apps." if self.session_mode == "background"
                      else focus_detail or "Click into the window where the text should go.")
            self.set_status("countdown", f"{verb} in {info['seconds']}…",
                            detail, "wait")
        elif name == "waiting":
            self.set_status("waiting", "Waiting for the destination",
                            info.get("detail") or focus_detail
                            or "Focus a text field in another app. Typing starts on its own.", "wait")
        elif name == "typing":
            background = self.session_mode == "background"
            label = self._session_destination()
            detail = f"{label} · You can work in other apps." if background else f"{label} · Keep this window focused."
            self.set_status("typing", "Sending text" if background else "Typing",
                            f"{detail} {self.key('toggle')} pauses, {self.key('stop')} stops.", "active")
        elif name == "paused":
            if self.session_mode == "background":
                detail = f"Press {self.key('toggle')} or click Resume to continue."
            elif info.get("reason") == "focus":
                detail = f"Focus left the target window. Click back into it and press {self.key('toggle')}."
            else:
                detail = f"Press {self.key('toggle')} in the target window, or Resume, to continue."
            self.set_status("paused", "Paused", detail, "wait")
        else:
            self._finish(name, info)

    def _push_progress(self) -> None:
        done, total, elapsed, fixes = self.progress
        mark = self.offsets[min(done, len(self.offsets)) - 1] + 1 if done and self.offsets else 0
        wpm = round(done / 5 / (elapsed / 60)) if elapsed > 2 and done else None
        left = _clock((total - done) * elapsed / done) if elapsed > 2 and done else None
        self.push(kind="progress", done=done, total=total, mark=mark, wpm=wpm, left=left, fixes=fixes,
                  pct=done / total if total else 0)
        self.feedback.update(self.state, done, total)

    def _finish(self, outcome: str, info: dict) -> None:
        done, total, elapsed, fixes = self.progress
        destination = self._session_destination()[:80]
        self.session = None
        self._push_progress()
        if outcome == "done":
            if self.session_mode == "background":
                title = "Background input sent"
                detail = "Check the selected app for the result."
                self.set_status("idle", title, detail, "idle")
                if self.running:
                    message = f"{destination}\nSent {total:,} characters in {_clock(elapsed)}. {detail}"
                    self.feedback.complete(title, message)
                    self.push(kind="toast", title=title, text=message, tone="info")
                return
            wpm = f" at {total / 5 / (elapsed / 60):.0f} WPM" if elapsed > 1 else ""
            self.set_status("idle", "Done", f"Typed {total:,} characters in {_clock(elapsed)}{wpm}.", "success")
            if self.running:
                message = f"{destination}\nTyped {total:,} characters in {_clock(elapsed)}{wpm}."
                self.feedback.complete("Typing finished", message)
                self.push(kind="toast", title="Typing finished", text=message, tone="success")
        elif outcome == "error":
            self.set_status("idle", "Something went wrong", info.get("message", ""), "error")
            if self.running:
                self.push(kind="toast", title="Typing interrupted", tone="error",
                          text=f"{destination}\n{done:,} of {total:,} characters sent.\n{info.get('message') or 'Check the destination before restarting.'}")
        else:
            detail = f"Typed {done:,} of {total:,} characters." if done else "Nothing was typed."
            self.set_status("idle", "Stopped", detail, "idle")

    # -- preview --------------------------------------------------------------------

    def start_preview(self, text: str, values: dict) -> dict:
        self.stop_preview()
        clean, _ = normalize(text, self._trim_indent())
        if not clean.strip():
            return {"ok": False}
        mode = self.store.settings["delivery_mode"]
        profile = self.effective_profile(values, mode)
        session = TypingSession(clean, profile, PreviewSink(overlap=mode != "background"), start_delay=0.5, guard_focus=False,
                                persona=self.store.active)
        with self.lock:
            self.preview = session
        session.start()
        return {"ok": True, "total": len(clean)}

    def stop_preview(self) -> None:
        with self.lock:
            if self.preview:
                self.preview.stop()
                self.preview = None

    def _drain_preview(self) -> None:
        session = self.preview
        if not session:
            return
        ops, progress = [], None
        try:
            while True:
                ev = session.events.get_nowait()
                if ev[0] == "type":
                    ops.append([ev[1], ev[2]])
                elif ev[0] == "back":
                    ops.append([None, ev[1]])
                elif ev[0] == "progress":
                    progress = ev
                elif ev[0] == "state" and ev[1] in ("done", "stopped", "error"):
                    with self.lock:
                        if self.preview is session:
                            self.preview = None
                    if ops:
                        self.push(kind="pv", ops=ops)
                        ops = []
                    self.push(kind="pvdone", outcome=ev[1])
                    break
        except queue.Empty:
            pass
        if ops:
            self.push(kind="pv", ops=ops)
        if progress:
            _, done, total, elapsed, fixes = progress
            wpm = round(done / 5 / (elapsed / 60)) if elapsed > 1 else None
            self.push(kind="pvprogress", done=done, total=total, wpm=wpm, fixes=fixes)

    # -- background pump --------------------------------------------------------------

    def pump(self, show_requested: Callable[[], bool] | None = None) -> None:
        if self.hotkeys_failed:
            keys = " and ".join(self.hotkeys_failed)
            self.push(kind="toast", text=f"{keys} is used by another app. Choose another shortcut in Settings.")
        last_save = time.monotonic()
        while self.running:
            if self.ready and show_requested is not None and show_requested():
                self.show_window()
            self._drain_tray()
            if not self.running:
                break
            self._remember_jump_input()
            try:
                while True:
                    action = self.hotkey_q.get_nowait()
                    if action == "toggle":
                        self.toggle(via_hotkey=True)
                    elif action == "visibility":
                        self.toggle_window()
                    else:
                        self.stop()
            except queue.Empty:
                pass
            session = self.session
            if session:
                try:
                    while self.session is session:
                        self._on_session(session.events.get_nowait())
                except queue.Empty:
                    pass
            self._drain_preview()
            self.flush()
            if time.monotonic() - last_save > 5:
                last_save = time.monotonic()
                self.save()
            time.sleep(0.03)

    def on_shown(self) -> None:
        if not self.running:
            return
        startup_log.info("Native window shown")
        _style_title_bar(self.store.settings["theme"])
        tray_ready = self.tray.start()
        if not self.running:
            self.tray.close()
            return
        self.feedback.start(_own_main_window(), notify=self.tray.notify if tray_ready else None)
        self.feedback.update(self.state, self.progress[0], self.progress[1])

    def _drain_tray(self) -> None:
        try:
            while self.running:
                action = self.tray_actions.get_nowait()
                if action == "show":
                    self.show_window()
                elif action == "exit":
                    self.request_exit()
        except queue.Empty:
            pass

    def show_window(self) -> None:
        if self.window and self.running:
            self.window.restore()
            self.window.show()
            self._hidden_to_tray = False
            self._window_minimized = False

    def toggle_window(self) -> None:
        if self._hidden_to_tray or self._window_minimized:
            self.show_window()
        else:
            self.hide_window()

    def on_minimized(self) -> None:
        self._window_minimized = True

    def on_restored(self) -> None:
        self._window_minimized = False

    def request_exit(self) -> None:
        self._exit_requested = True
        if self.window:
            self.window.destroy()
        else:
            self._shutdown()

    def hide_window(self) -> bool:
        if not self.ready or not self.window or not self.tray.start():
            return False
        self.window.hide()
        self._hidden_to_tray = True
        self.save()
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            self.tray.notify("Human Typer is still running",
                             f"Press {self.key('visibility')} or click the tray icon to reopen. Right-click → Exit to quit. Typing and shortcuts remain active.")
        return True

    def on_closing(self) -> bool:
        if not self._exit_requested and self.hide_window():
            return False
        self._shutdown()
        return True

    def _shutdown(self) -> None:
        if self._shutdown_done:
            return
        self._shutdown_done = True
        self.running = False
        self.stop_receiving_drafts()
        session, preview = self.session, self.preview
        self.stop()
        self.stop_preview()
        for worker in (session, preview):
            if worker and worker is not threading.current_thread():
                worker.join(2)
        if self.hotkeys:
            self.hotkeys.stop()
        self.feedback.close()
        self.tray.close()
        self.save()



class Api:
    """Methods the page calls as window.pywebview.api.<name>(...)."""

    def __init__(self, controller: Controller, startup_finished: threading.Event | None = None):
        self._c = controller
        self._startup_finished = startup_finished

    def init(self) -> dict:
        return self._c.snapshot()

    def ui_ready(self) -> None:
        self._c.ready = True
        if self._startup_finished is not None and not self._startup_finished.is_set():
            startup_log.info("Interface ready")
            self._startup_finished.set()

    def open_feedback(self) -> dict:
        url = f"tg://resolve?domain={FEEDBACK_USERNAME}"
        appdata = os.environ.get("APPDATA")
        telegram = Path(appdata) / "Telegram Desktop" / "Telegram.exe" if appdata else None
        if telegram and telegram.is_file():
            try:
                subprocess.Popen([str(telegram), "--", url], cwd=telegram.parent)
                return {"ok": True}
            except OSError:
                pass  # let the registered handler try a different installation
        try:
            os.startfile(url)
        except OSError:
            return {"ok": False, "message": f"Open Telegram Desktop and search for @{FEEDBACK_USERNAME}."}
        return {"ok": True}

    def targets(self) -> list[dict]:
        return [target.describe() for target in list_targets()]

    def select_target(self, token: str) -> dict:
        return self._c.select_target(token)

    def sync(self, text: str, values: dict) -> dict:
        return self._c.sync(text, values)

    def update_values(self, values: dict) -> None:
        """Store slider edits immediately so a global Start uses current values."""
        c = self._c
        with c.lock:
            c.doc_values = Profile.from_dict(values).to_dict()
            saved = c.store.get(c.store.active).to_dict()
            c.store.draft = dict(c.doc_values) if c.doc_values != saved else None

    def rhythm(self, values: dict) -> list:
        mode = self._c.store.settings["delivery_mode"]
        return rhythm_bars(self._c.effective_profile(values, mode), overlap=mode != "background")

    def save_profile(self, name: str, values: dict) -> dict:
        c = self._c
        name = name.strip()[:40]
        if not name:
            return c.snapshot()
        c.store.put(name, Profile.from_dict(values))
        c.store.active = name
        c.store.draft = None
        c.doc_values = c.store.get(name).to_dict()
        c.save()
        return c.snapshot()

    def rename_profile(self, old: str, new: str) -> dict:
        c = self._c
        new = new.strip()[:40]
        if new and old in c.store.profiles and new not in c.store.profiles:
            c.store.rename(old, new)
            c.save()
        return c.snapshot()

    def delete_profile(self, name: str) -> dict:
        c = self._c
        was_active = name == c.store.active
        c.store.delete(name)
        if was_active:
            c.store.draft = None
            c.doc_values = c.store.get(c.store.active).to_dict()
        c.save()
        return c.snapshot()

    def set_active(self, name: str) -> dict:
        c = self._c
        if name in c.store.profiles:
            c.store.active = name
            c.store.draft = None
            c.doc_values = c.store.get(name).to_dict()
            c.save()
        return c.snapshot()

    def set_setting(self, key: str, value) -> None:
        c = self._c
        if key == "input_mode" and value not in ("text", "code"):
            return
        if key == "delivery_mode" and value not in ("background", "foreground"):
            return
        if key in c.store.settings:
            c.store.settings[key] = value
            c.save()
            if key == "theme":
                _style_title_bar(value)
            elif key == "delivery_mode":
                c._refresh_idle_status()

    def set_hotkey(self, action: str, combo: dict) -> dict:
        return self._c.set_hotkey(action, combo)

    def reset_hotkeys(self) -> dict:
        return self._c.reset_hotkeys()

    def suspend_hotkeys(self, suspended: bool) -> None:
        self._c.suspend_hotkeys(bool(suspended))

    def start(self, text: str, values: dict) -> dict:
        return self._c.start(text, values)

    def start_focus_target(self, target_id: str, text: str, values: dict) -> dict:
        return self._c.start(text, values, focus_target_id=target_id)

    def draft_receiver_state(self) -> dict:
        return self._c.receiver_state()

    def receive_drafts(self) -> dict:
        return self._c.start_receiving_drafts()

    def stop_receiving_drafts(self) -> dict:
        self._c.stop_receiving_drafts()
        return self._c.receiver_state()

    def send_remote_draft(self, target_id: str, code: str, text: str) -> dict:
        with self._c.lock:
            target = self._c.target
            if (not target or target.token != target_id or not target.valid() or self._c.session
                    or self._c.store.settings["delivery_mode"] != "background"
                    or not is_anydesk_window(target.hwnd, target.pid, target.title)):
                return {"ok": False, "message": "Select the AnyDesk session in Background mode."}
        try:
            send_draft(code, text)
        except (OSError, ValueError) as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True}

    def toggle(self) -> None:
        self._c.toggle()

    def stop(self) -> None:
        self._c.stop()

    def preview(self, text: str, values: dict) -> dict:
        return self._c.start_preview(text, values)

    def preview_stop(self) -> None:
        self._c.stop_preview()

    def paste(self) -> str:
        return _clipboard_text()

    def open_file(self) -> dict | None:
        window = self._c.window
        if not window:
            return None
        picked = window.create_file_dialog(
            webview.OPEN_DIALOG, file_types=("Text files (*.txt;*.md;*.csv;*.html)", "All files (*.*)"))
        if not picked:
            return None
        path = Path(picked[0])
        raw = path.read_bytes()
        for encoding in ("utf-8-sig", "utf-16", "cp1252"):
            try:
                return {"name": path.name, "text": raw.decode(encoding)}
            except UnicodeDecodeError:
                continue
        return {"name": path.name, "text": raw.decode("utf-8", "replace")}


def run(startup_finished: threading.Event, show_requested: Callable[[], bool]) -> None:
    from webview.guilib import initialize

    startup_log.info("Initializing Windows web renderer")
    if initialize("edgechromium").renderer != "edgechromium":
        raise RuntimeError("The Microsoft Edge WebView2 Runtime is required. Install or repair "
                           "the runtime and then reopen Human Typer.")

    controller = Controller()
    html = (WEB_DIR / "index.html").read_text("utf-8").replace("<!--LOGO-->", logo.svg())
    html = html.replace("<!--VERSION-->", __version__)
    theme = controller.store.settings["theme"]
    window = webview.create_window(
        TITLE, html=html, js_api=Api(controller, startup_finished), width=1380, height=880, min_size=(1120, 720),
        background_color=THEME_BG[_resolve_theme(theme)], text_select=True,
    )
    controller.window = window
    window.events.shown += controller.on_shown
    window.events.closing += controller.on_closing
    window.events.minimized += controller.on_minimized
    window.events.restored += controller.on_restored
    controller.start_hotkeys()
    pump = threading.Thread(target=controller.pump, args=(show_requested,), daemon=True, name="pump")
    pump.start()
    try:
        with tempfile.TemporaryDirectory(prefix="HumanTyper-WebView2-", ignore_cleanup_errors=True) as storage:
            webview.start(gui="edgechromium", debug=False, storage_path=storage)
        if not controller.ready and not controller._shutdown_done:
            raise RuntimeError("The window closed before the interface finished loading. "
                               "Check the Microsoft Edge WebView2 Runtime and reopen Human Typer.")
    finally:
        startup_finished.set()
        controller._shutdown()
        pump.join(1)
