"""Background thread that plays a keystroke plan into a sink.

A sink has acquire / target_state / press / backspace / release_all, and
optionally plain_key / down / up for keys that may overlap: KeyboardSink
presses real keys, PreviewSink only reports them.

Keys are scheduled on a timeline of key-downs and key-ups, so when a hold
outlasts the gap to the next key, the next key goes down first (rollover),
like a real fast typist. Only plain keys overlap; anything with Shift, Enter,
Tab, Unicode input, or the same key again waits until every key is up.

The session talks to the UI through `events`, a queue of tuples:

    ("state", name, info)      countdown | waiting | typing | paused |
                               done | stopped | error
    ("progress", done, total, active_seconds, fixes)
    ("type", ch, t) / ("back", t)   preview output only
"""
from __future__ import annotations

import math
import queue
import threading
import time
from dataclasses import replace

from .engine import HumanTyper, Keystroke, Profile, estimate_plan_seconds


class TargetUnavailable(RuntimeError):
    """The sink temporarily cannot dispatch this stroke and has sent none of it."""


class PreviewSink:
    """Reports keystrokes as events instead of pressing keys."""

    def __init__(self, overlap: bool = True):
        self.overlap = overlap

    def attach(self, events: queue.Queue) -> None:
        self.events = events

    def acquire(self) -> bool:
        return True

    def target_state(self) -> str:
        return "ok"

    def plain_key(self, ch: str | None):
        if not self.overlap:
            return None
        if ch is None or (len(ch) == 1 and (ch.islower() or ch.isdigit() or ch in " ,.;'-/=[]\\`")):
            return ("key", ch)
        return None

    def down(self, key) -> None:
        ch = key[1]
        self.events.put(("back", time.perf_counter()) if ch is None else ("type", ch, time.perf_counter()))

    def up(self, key) -> None:
        pass

    def press(self, ch: str, hold: float) -> None:
        self.events.put(("type", ch, time.perf_counter()))
        time.sleep(hold)

    def backspace(self, hold: float) -> None:
        self.events.put(("back", time.perf_counter()))
        time.sleep(hold)

    def release_all(self) -> None:
        pass


class TypingSession(threading.Thread):
    def __init__(self, text: str, profile: Profile, sink, start_delay: float = 3.0,
                 guard_focus: bool = True, seed: int | None = None, persona: str = "default",
                 code_mode: bool = False, code_tab_width: int = 2):
        super().__init__(daemon=True, name="typing-session")
        self.text = text
        self.sink = sink
        self.start_delay = start_delay
        self.guard_focus = guard_focus
        self.code_mode = code_mode
        self.code_tab_width = code_tab_width
        self.typer = HumanTyper(profile, seed, persona,
                                supports_character=getattr(sink, "supports_character", None))
        self._held: dict = {}  # key -> perf_counter time it should come up
        self.events: queue.Queue = queue.Queue()
        self._halt = threading.Event()
        self._go = threading.Event()
        self._go.set()
        self._pause_reason = "user"
        self._resume_delay = 0.0
        if hasattr(sink, "attach"):
            sink.attach(self.events)

    # -- control (safe from any thread) --------------------------------------

    def pause(self, reason: str = "user") -> None:
        if not self._halt.is_set():
            self._pause_reason = reason
            self._go.clear()

    def resume(self, delay: float = 0.0) -> None:
        self._resume_delay = delay
        self._go.set()

    def stop(self) -> None:
        self._halt.set()
        self._go.set()

    # -- internals ------------------------------------------------------------

    def _emit(self, *event) -> None:
        self.events.put(event)

    def _release_due(self, now: float) -> float | None:
        """Lift keys whose hold has ended; return when the next one is due."""
        for key, up_at in list(self._held.items()):
            if up_at <= now:
                self.sink.up(key)
                del self._held[key]
        return min(self._held.values(), default=None)

    def _release_held(self) -> None:
        for key in list(self._held):
            self.sink.up(key)
        self._held.clear()

    def _wait_until(self, deadline: float) -> bool:
        """Sleep until `deadline`, lifting held keys on time along the way."""
        # time.sleep is high resolution on Windows (3.11+); Event.wait is not.
        while not self._halt.is_set():
            now = time.perf_counter()
            next_up = self._release_due(now)
            if now >= deadline:
                return True
            if not self._go.is_set():
                # Return to the checkpoint immediately, including during long
                # thinking gaps. Keep control handling on the session thread.
                return True
            wake = deadline if next_up is None else min(deadline, next_up)
            time.sleep(max(0.0, min(wake - now, 0.05)))
        return False

    def _countdown(self, seconds: float, phase: str) -> bool:
        end = time.perf_counter() + seconds
        shown = None
        while not self._halt.is_set():
            remaining = end - time.perf_counter()
            if remaining <= 0:
                return True
            whole = math.ceil(remaining)
            if whole != shown:
                shown = whole
                self._emit("state", "countdown", {"seconds": whole, "phase": phase})
            time.sleep(min(remaining, 0.05))
        return False

    def _acquire(self) -> bool:
        waiting = False
        while not self._halt.is_set():
            if self.sink.acquire():
                return True
            if not waiting:
                waiting = True
                self._emit("state", "waiting", {})
            time.sleep(0.15)
        return False

    def _target_focused(self) -> bool:
        """Checked before every key: another window means stop right now.

        While Windows briefly reports no focused window, wait (sending
        nothing) for up to half a second for focus to come back.
        """
        deadline = time.perf_counter() + 0.5
        while not self._halt.is_set():
            state = self.sink.target_state()
            if state == "ok":
                return True
            self._release_held()  # never leave a key down while we wait
            if state == "other" or time.perf_counter() > deadline:
                return False
            time.sleep(0.01)
        return False

    def _checkpoint(self) -> bool:
        """Block while paused. False means the session should end."""
        if self.guard_focus and self._go.is_set() and not self._target_focused():
            self.pause("focus")
        if self._go.is_set():
            return not self._halt.is_set()
        self._release_held()
        self.sink.release_all()
        self._emit("state", "paused", {"reason": self._pause_reason})
        while not self._go.wait(0.1):
            pass
        if self._halt.is_set():
            return False
        if self._resume_delay > 0 and not self._countdown(self._resume_delay, "resume"):
            return False
        if not self._acquire():
            return False
        self.typer.rewarm()
        self._emit("state", "typing", {})
        return True

    def _wait_keys_released(self) -> bool:
        """Never type while the user holds Ctrl/Alt/Win/Shift."""
        held = getattr(self.sink, "modifiers_held", None)
        while held and held():
            self._release_held()
            if self._halt.is_set():
                return False
            time.sleep(0.02)
        return not self._halt.is_set()

    def _code_indent(self, whitespace, inherited, boundary):
        """Adjust the inherited prefix instead of adding source indent twice."""
        columns = []
        desired = 0
        for stroke in whitespace:
            desired += 4 - desired % 4 if stroke.char == "\t" else 1
            columns.append((desired, stroke))
        current = inherited
        progress = max(0, (whitespace[0].progress if whitespace else boundary.progress) - 1)
        while current > desired:
            current -= (current - 1) % self.code_tab_width + 1
            yield self.typer.navigation_stroke(progress), "dedent"
        index = 0
        while current < desired:
            next_stop = current + self.code_tab_width - current % self.code_tab_width
            char = "\t" if next_stop <= desired else " "
            current = next_stop if char == "\t" else current + 1
            while columns[index][0] < current:
                index += 1
            stroke = columns[index][1]
            yield replace(stroke, char=char, hold=self.typer._hold(char)), None

    def _plan(self):
        if not self.code_mode:
            for ks in self.typer.plan(self.text):
                yield ks, None
            return
        if self.code_tab_width not in (2, 4, 8):
            raise ValueError("Invalid code Tab width.")
        at_start = True
        inherited = 0
        whitespace = []
        for ks in self.typer.plan(self.text):
            if at_start and ks.char in (" ", "\t"):
                whitespace.append(ks)
                continue
            if at_start:
                if ks.char != "\n":
                    yield from self._code_indent(whitespace, inherited, ks)
                    inherited = len("".join(k.char for k in whitespace).expandtabs(4))
                # Press Enter through blank lines. The next statement alone
                # determines whether to indent or dedent the inherited prefix.
                whitespace.clear()
                at_start = False
            yield ks, None
            if ks.char == "\n":
                at_start = True

    def run(self) -> None:
        outcome, info = "stopped", {}
        try:
            if not self._countdown(self.start_delay, "start") or not self._acquire():
                return
            self._emit("state", "typing", {})
            started = time.perf_counter()
            paused = 0.0
            total = len(self.text)
            fixes = 0
            last_back = False
            plain_key = getattr(self.sink, "plain_key", lambda ch: None)
            last_down = time.perf_counter()
            for ks, action in self._plan():
                key = None if action else plain_key(ks.char)
                due = last_down + ks.gap
                if key is None and self._held:
                    due = max(due, max(self._held.values()) + 0.008)  # all keys up first
                elif key is not None and key in self._held:
                    due = max(due, self._held[key] + 0.008)           # same key: release it first
                if not self._wait_until(due):
                    return
                before = time.perf_counter()
                waiting = None
                while True:
                    if not self._go.is_set():
                        waiting = None
                    if not self._checkpoint() or not self._wait_keys_released():
                        return
                    # Focus and pause may change during the modifier wait.
                    # Recheck before dispatch; never reuse the earlier answer.
                    if not self._go.is_set():
                        continue
                    if self.guard_focus and not self._target_focused():
                        self.pause("focus")
                        continue
                    now = time.perf_counter()
                    if action == "dedent":
                        self._release_held()
                        self.sink.dedent(ks.hold)
                    elif key is not None:
                        self.sink.down(key)
                        self._held[key] = now + ks.hold
                    elif ks.char is None:
                        self._release_held()
                        self.sink.backspace(ks.hold)
                    else:
                        self._release_held()
                        try:
                            self.sink.press(ks.char, ks.hold)
                        except TargetUnavailable as exc:
                            reason = str(exc)
                            if reason != waiting:
                                waiting = reason
                                self._emit("state", "waiting", {"detail": reason})
                            if self._halt.wait(0.08):
                                return
                            continue
                    if waiting:
                        self._emit("state", "typing", {})
                    break
                paused += now - before
                last_down = now
                if not action:
                    if ks.char is None:
                        fixes += not last_back
                    last_back = ks.char is None
                self._emit("progress", ks.progress, total, now - started - paused, fixes)
            if not self._wait_until(max(self._held.values(), default=0.0)):
                return
            # Blank source whitespace can be consumed without a key.
            self._emit("progress", total, total, time.perf_counter() - started - paused, fixes)
            outcome = "done"
        except Exception as exc:  # surface anything (e.g. SendInput failure) to the UI
            outcome, info = "error", {"message": str(exc) or exc.__class__.__name__}
        finally:
            try:
                self._release_held()
                self.sink.release_all()
                close = getattr(self.sink, "close", None)
                if close:
                    close()
            finally:
                self._emit("state", outcome, info)


def estimate_session_seconds(text: str, profile: Profile, *, code_mode: bool = False,
                             persona: str = "default", sample: int = 3000, overlap: bool = True) -> float:
    """Estimate the same transformed keystrokes that the session will dispatch."""
    if not text:
        return 0.0
    chunk = text[:sample]
    session = TypingSession(chunk, profile, PreviewSink(), seed=7, start_delay=0,
                            guard_focus=False, code_mode=code_mode, persona=persona)
    plan = (replace(ks, char="\t") if action == "dedent" else ks
            for ks, action in session._plan())
    return estimate_plan_seconds(plan, overlap=overlap) * len(text) / len(chunk)
