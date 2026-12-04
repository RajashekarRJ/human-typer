import time
import threading
import unittest
from unittest.mock import patch

from humantyper.engine import Keystroke, Profile, estimate_plan_seconds
from humantyper.runner import TargetUnavailable, TypingSession

FAST = Profile(wpm=200, typo_rate=0, word_pause=0, sentence_pause=0, thinking_rate=0, key_hold=20)


class FakeSink:
    """Records keys; focus follows a scripted list of target_state answers."""

    def __init__(self, states=None):
        self.typed: list[str] = []
        self.states = list(states or [])
        self.pressed_while: list[str] = []
        self.current = "ok"

    def acquire(self):
        return True

    def target_state(self):
        if self.states:
            self.current = self.states.pop(0)
        return self.current

    def press(self, ch, hold):
        self.pressed_while.append(self.current)
        self.typed.append(ch)

    def backspace(self, hold):
        self.pressed_while.append(self.current)
        self.typed.pop()

    def release_all(self):
        pass


class OverlapSink(FakeSink):
    """Supports overlapping plain keys and checks the safety rules."""

    def __init__(self):
        super().__init__()
        self.down_keys: set = set()
        self.max_down = 0
        self.bad: list[str] = []

    def plain_key(self, ch):
        if ch is None or (ch.islower() or ch in " ,."):
            return ch or "BACK"
        return None

    def down(self, key):
        if key in self.down_keys:
            self.bad.append(f"{key!r} pressed while already down")
        self.down_keys.add(key)
        self.max_down = max(self.max_down, len(self.down_keys))
        if key == "BACK":
            self.typed.pop()
        else:
            self.typed.append(key)

    def up(self, key):
        self.down_keys.discard(key)

    def press(self, ch, hold):
        if self.down_keys:
            self.bad.append(f"{ch!r} (needs Shift or is special) pressed while {self.down_keys} down")
        super().press(ch, hold)

    def backspace(self, hold):
        if self.down_keys:
            self.bad.append("backspace pressed while keys down")
        super().backspace(hold)


def run(sink, text="hello world", **kw):
    session = TypingSession(text, FAST, sink, start_delay=0, seed=1, **kw)
    session.start()
    return session


class RunnerTests(unittest.TestCase):
    def test_temporary_target_unavailability_retries_same_character(self):
        sink = FakeSink()
        blocked = threading.Event()
        restored = threading.Event()
        original_press = sink.press

        def press(ch, hold):
            if ch == "e" and not restored.is_set():
                blocked.set()
                raise TargetUnavailable("Restore the destination.")
            original_press(ch, hold)

        sink.press = press
        session = run(sink, text="hello")
        try:
            self.assertTrue(blocked.wait(3))
            self.assertEqual(sink.typed, ["h"])
            restored.set()
            session.join(5)
            self.assertFalse(session.is_alive())
            self.assertEqual("".join(sink.typed), "hello")
            self.assertIn(("state", "waiting", {"detail": "Restore the destination."}), list(session.events.queue))
        finally:
            session.stop()
            session.join(2)

    def test_types_everything(self):
        sink = FakeSink()
        run(sink).join(10)
        self.assertEqual("".join(sink.typed), "hello world")

    def test_pauses_immediately_when_another_window_takes_focus(self):
        sink = FakeSink(["ok"] * 8 + ["other"] * 1000)
        session = run(sink)
        time.sleep(1.0)
        self.assertEqual("".join(sink.typed), "hell")
        self.assertNotIn("other", sink.pressed_while)
        session.stop()
        session.join(5)

    def test_rides_out_brief_no_focus_blips(self):
        sink = FakeSink(["ok"] * 6 + ["none"] * 5 + ["ok"] * 1000)
        run(sink).join(10)
        self.assertEqual("".join(sink.typed), "hello world")
        self.assertNotIn("none", sink.pressed_while)

    def test_resume_continues_where_it_stopped(self):
        sink = FakeSink(["ok"] * 8 + ["other"] * 3)
        session = run(sink)
        time.sleep(0.8)
        self.assertEqual("".join(sink.typed), "hell")
        sink.current, sink.states = "ok", []
        session.resume(0)
        session.join(10)
        self.assertEqual("".join(sink.typed), "hello world")

    def test_overlapping_keys_are_released_and_text_is_exact(self):
        sink = OverlapSink()
        profile = Profile(wpm=140, key_hold=150, typo_rate=6, word_pause=0, sentence_pause=0, thinking_rate=0)
        text = "Hello there, quick test. MORE text! done"
        TypingSession(text, profile, sink, start_delay=0, seed=4).run()
        self.assertEqual("".join(sink.typed), text)
        self.assertTrue(sink.max_down > 1, "fast typing should overlap some keys")
        self.assertFalse(sink.down_keys, "every key must be released at the end")
        self.assertFalse(sink.bad, sink.bad)

    def test_waits_while_user_holds_a_modifier(self):
        sink = FakeSink()
        held = [True] * 20
        sink.modifiers_held = lambda: bool(held) and held.pop()
        started = time.perf_counter()
        run(sink, text="hi").join(10)
        self.assertEqual("".join(sink.typed), "hi")
        self.assertGreater(time.perf_counter() - started, 0.3)

    def test_focus_change_during_modifier_wait_sends_nothing(self):
        sink = FakeSink()
        calls = []

        def held():
            calls.append(True)
            sink.current = "other"
            return len(calls) == 1

        sink.modifiers_held = held
        session = TypingSession("x", FAST, sink, start_delay=0)
        session.typer.plan = lambda text: iter([Keystroke("x", 0, 0, 1)])
        session.start()
        try:
            while session.events.get(timeout=2)[:2] != ("state", "paused"):
                pass
            self.assertEqual(sink.typed, [])
        finally:
            session.stop()
            session.join(2)

    def test_pause_interrupts_long_gap(self):
        sink = FakeSink()
        session = TypingSession("x", FAST, sink, start_delay=0)
        session.typer.plan = lambda text: iter([Keystroke("x", 5, 0, 1)])
        session.start()
        try:
            while session.events.get(timeout=2)[:2] != ("state", "typing"):
                pass
            session.pause()
            while session.events.get(timeout=1)[:2] != ("state", "paused"):
                pass
            self.assertEqual(sink.typed, [])
        finally:
            session.stop()
            session.join(2)

    def test_estimated_time_matches_runner_with_and_without_overlap(self):
        plan = [Keystroke('a', .03, .07, 1), Keystroke('b', .03, .2, 2),
                Keystroke('A', .04, .1, 3), Keystroke('c', .02, .05, 4),
                Keystroke('c', .03, .03, 5)]
        for overlap in (True, False):
            with self.subTest(overlap=overlap):
                clock = [0.0]
                sink = FakeSink()
                sink.plain_key = lambda ch: ch if overlap and ch.islower() else None
                sink.down = lambda ch: sink.typed.append(ch)
                sink.up = lambda ch: None
                def press(ch, hold):
                    sink.typed.append(ch)
                    clock[0] += hold
                sink.press = press
                def sleep(seconds):
                    clock[0] += seconds
                session = TypingSession('abAcc', FAST, sink, start_delay=0)
                session.typer.plan = lambda text: iter(plan)
                with patch('humantyper.runner.time.perf_counter', side_effect=lambda: clock[0]), \
                     patch('humantyper.runner.time.sleep', side_effect=sleep):
                    session.run()
                self.assertEqual(''.join(sink.typed), 'abAcc')
                self.assertEqual(list(session.events.queue)[-1][:2], ('state', 'done'))
                self.assertAlmostEqual(clock[0], estimate_plan_seconds(plan, overlap=overlap))


if __name__ == "__main__":
    unittest.main()
