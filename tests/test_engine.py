import ctypes
import random
import statistics
import unittest

from humantyper.engine import HumanTyper, Keystroke, Profile, estimate_plan_seconds, estimate_seconds, normalize, word_difficulty
from humantyper.profiles import BUILTIN_PROFILES

SAMPLE = (
    "The quick brown fox jumps over the lazy dog. Pack my box with five dozen liquor jugs!\n"
    "Email me at someone@example.com, or call (555) 010-2030; thanks.\n\n"
    "    def greet(name):\n        return f\"Hello, {name}!\"  # done\n"
    "Unicode: café, naïve, 你好, ✓ and emoji 🎉."
)


def replay(plan) -> str:
    out: list[str] = []
    for ks in plan:
        if ks.char is None:
            out.pop()
        else:
            out.append(ks.char)
    return "".join(out)


class EngineTests(unittest.TestCase):
    def test_simulated_mistake_skips_characters_unavailable_on_the_target_layout(self):
        source = "q" * 200
        profile = Profile(typo_rate=10)
        ordinary = list(HumanTyper(profile, seed=5).plan(source))
        restricted = list(HumanTyper(profile, seed=5, supports_character=lambda ch: ch == "q").plan(source))
        self.assertTrue(any(key.char in ("w", "a") for key in ordinary))
        self.assertTrue(all(key.char in ("q", None) for key in restricted))
        self.assertEqual(replay(restricted), source)

    def test_output_always_matches_source(self):
        for name, profile in BUILTIN_PROFILES.items():
            for seed in range(40):
                heavy = Profile(**{**profile.to_dict(), "typo_rate": 10, "notice_delay": 6})
                for p in (profile, heavy):
                    with self.subTest(profile=name, seed=seed):
                        self.assertEqual(replay(HumanTyper(p, seed).plan(SAMPLE)), SAMPLE)

    def test_random_text_round_trips(self):
        rng = random.Random(1)
        alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJ   \n\t.,!?;:'\"()-_0123456789éü"
        p = Profile(typo_rate=8, notice_delay=4)
        for seed in range(200):
            text = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 120)))
            self.assertEqual(replay(HumanTyper(p, seed).plan(text)), text)

    def test_progress_is_monotonic_and_complete(self):
        plan = list(HumanTyper(Profile(typo_rate=6), 3).plan(SAMPLE))
        progress = [k.progress for k in plan]
        self.assertEqual(progress, sorted(progress))
        self.assertEqual(progress[-1], len(SAMPLE))

    def test_timings_are_sane(self):
        plan = list(HumanTyper(Profile(wpm=200, typo_rate=5), 5).plan(SAMPLE * 3))
        self.assertTrue(all(k.gap >= 0.028 and 0.005 <= k.hold <= 0.3 for k in plan))

    def test_mistakes_happen_at_configured_rate(self):
        text = "the quick brown fox jumps over the lazy dog " * 60
        plan = list(HumanTyper(Profile(typo_rate=4), 9).plan(text))
        letters = sum(c.isalpha() for c in text)
        fixes = sum(1 for a, b in zip(plan, plan[1:]) if a.char is not None and b.char is None)
        self.assertAlmostEqual(fixes / letters, 0.04, delta=0.015)

    def test_no_mistakes_when_disabled(self):
        plan = HumanTyper(Profile(typo_rate=0), 1).plan(SAMPLE)
        self.assertFalse(any(k.char is None for k in plan))

    def test_keystroke_speed_tracks_wpm(self):
        text = ("Thanks for getting back to me so quickly. I looked at the proposal this morning and I think "
                "the overall direction is good, but we should talk about the budget before Friday. ") * 8
        for wpm in (30, 65, 120):
            p = Profile(wpm=wpm, word_pause=0, sentence_pause=0, thinking_rate=0, typo_rate=0)
            plan = list(HumanTyper(p, 2).plan(text))
            seconds = sum(k.gap for k in plan)
            measured = len(text) / 5 / (seconds / 60)
            with self.subTest(wpm=wpm):
                self.assertAlmostEqual(measured / wpm, 1.0, delta=0.15)

    def test_rhythm_is_human_not_constant(self):
        text = "the quick brown fox jumps over the lazy dog " * 20
        p = Profile(typo_rate=0)
        gaps = [k.gap for k in HumanTyper(p, 4).plan(text)]
        cv = statistics.pstdev(gaps) / statistics.mean(gaps)
        self.assertGreater(cv, 0.3)

    def test_sentence_pauses_are_longer(self):
        p = Profile(typo_rate=0, thinking_rate=0, sentence_pause=800, word_pause=50)
        text = "Short words here. Next one starts. " * 40
        plan = list(HumanTyper(p, 6).plan(text))
        after_sentence, after_word = [], []
        for i, k in enumerate(plan[2:], start=2):
            if text[i - 1] == " " and text[i - 2] == ".":
                after_sentence.append(k.gap)
            elif text[i - 1] == " ":
                after_word.append(k.gap)
        self.assertGreater(statistics.mean(after_sentence), statistics.mean(after_word) + 0.4)

    def test_common_words_fast_hard_words_slow(self):
        self.assertLess(word_difficulty("what"), 1.0)
        self.assertLess(word_difficulty("Because,"), 1.0)
        self.assertGreater(word_difficulty("pseudopolymorphism"), 1.2)
        self.assertGreater(word_difficulty("getUserName2"), 1.2)

    def test_symbols_slower_than_letters(self):
        p = Profile(typo_rate=0, word_pause=0, sentence_pause=0, thinking_rate=0)
        def seconds(text):
            return statistics.mean(sum(k.gap for k in HumanTyper(p, s).plan(text)) for s in range(8))
        letters = "the cat sat on the mat and the dog ran " * 5
        symbols = "a@b #c {d} [e] ~f |g ^h &i *j +k =l " * 5
        self.assertGreater(seconds(symbols) / len(symbols), 1.4 * seconds(letters) / len(letters))
        relaxed = Profile(typo_rate=0, word_pause=0, sentence_pause=0, thinking_rate=0, hard_slowdown=0)
        fast = statistics.mean(sum(k.gap for k in HumanTyper(relaxed, s).plan(symbols)) for s in range(8))
        self.assertLess(fast, seconds(symbols))

    def test_warm_up_start_is_slower(self):
        p = Profile(typo_rate=0, word_pause=0, sentence_pause=0, thinking_rate=0, rhythm_drift=50)
        text = "the quick brown fox jumps over the lazy dog " * 6
        firsts, laters = [], []
        for seed in range(30):
            plan = list(HumanTyper(p, seed).plan(text))
            firsts.append(statistics.mean(k.gap for k in plan[1:12]))
            laters.append(statistics.mean(k.gap for k in plan[150:250]))
        self.assertGreater(statistics.mean(firsts), 1.15 * statistics.mean(laters))

    def test_personal_rhythm_is_consistent(self):
        p = Profile()
        pairs = ["th", "he", "er", "qu", "zx", "mn"]
        alice = [HumanTyper(p, 1, persona="Alice")._pair_factor(*pair) for pair in pairs]
        again = [HumanTyper(p, 99, persona="Alice")._pair_factor(*pair) for pair in pairs]
        bob = [HumanTyper(p, 1, persona="Bob")._pair_factor(*pair) for pair in pairs]
        self.assertEqual(alice, again)
        self.assertNotEqual(alice, bob)
        self.assertTrue(all(0.86 <= f <= 1.14 for f in alice + bob))

    def test_fast_typists_overlap_keys(self):
        text = "the quick brown fox jumps over the lazy dog " * 10
        def overlap_share(wpm):
            plan = list(HumanTyper(Profile(wpm=wpm, typo_rate=0), 3).plan(text))
            return sum(a.hold > b.gap for a, b in zip(plan, plan[1:])) / len(plan)
        self.assertGreater(overlap_share(110), 0.15)
        self.assertLess(overlap_share(30), 0.05)

    def test_estimate(self):
        self.assertEqual(estimate_seconds("", Profile()), 0)
        self.assertGreater(estimate_seconds(SAMPLE, Profile(wpm=30)), estimate_seconds(SAMPLE, Profile(wpm=90)))


class ProfileAccuracyTests(unittest.TestCase):
    def test_twenty_ms_hold_has_twenty_ms_mean_without_floor_bias(self):
        typer = HumanTyper(Profile(key_hold=20), 17)
        holds = [typer._hold("a") for _ in range(10000)]
        self.assertAlmostEqual(statistics.mean(holds), .020, delta=.00015)
        self.assertTrue(any(h < .020 for h in holds))
        self.assertTrue(any(h > .020 for h in holds))

    def test_zero_drift_disables_rewarm(self):
        profile = Profile(rhythm_drift=0, typo_rate=0)
        ordinary = HumanTyper(profile, 31)
        resumed = HumanTyper(profile, 31)
        resumed.rewarm()
        text = "the same words are typed here " * 5
        self.assertEqual(list(ordinary.plan(text)), list(resumed.plan(text)))

    def test_zero_variability_has_no_random_gap_jitter(self):
        profile = Profile(wpm=100, variability=0, rhythm_drift=0, hard_slowdown=0,
                          word_pause=0, sentence_pause=0, thinking_rate=0, typo_rate=0)
        gaps = [k.gap for k in HumanTyper(profile, 9).plan("a" * 50)][1:]
        self.assertLess(statistics.pstdev(gaps), 1e-12)

    def test_variability_percentage_matches_random_gap_variation(self):
        profile = Profile(wpm=50, variability=33, rhythm_drift=0, hard_slowdown=0,
                          word_pause=0, sentence_pause=0, thinking_rate=0, typo_rate=0)
        gaps = [k.gap for k in HumanTyper(profile, 12).plan("a" * 20000)][1:]
        self.assertAlmostEqual(statistics.pstdev(gaps) / statistics.mean(gaps), .33, delta=.015)

    def test_sentence_setting_survives_quotes_and_leading_indent(self):
        for previous, spacing, factor in (('ready."', ' ', 1), ('ready', '\n    ', 1.25),
                                           ('ready', '\n\n    ', 1.6)):
            differences = []
            for seed in range(400):
                values = []
                for pause in (0, 250):
                    typer = HumanTyper(Profile(sentence_pause=pause, typo_rate=0), seed)
                    typer._p1 = ' '
                    typer._p2 = ' '
                    typer._word_boundary = previous
                    typer._space_run = spacing
                    values.append(typer._interval('n', inner=False))
                differences.append(values[1] - values[0])
            self.assertAlmostEqual(statistics.mean(differences), .250 * factor, delta=.025)

    def test_thinking_percentage_is_the_configured_chance_per_word(self):
        for roll, expected in ((.019, True), (.021, False)):
            typer = HumanTyper(Profile(thinking_rate=2, rhythm_drift=0, hard_slowdown=0), 1)
            typer._p1 = ' '
            typer.rng.random = lambda: roll
            typer.rng.lognormvariate = lambda *args: 1.0
            typer._new_word('hello', 0)
            self.assertEqual(typer._pending > 0, expected)

    def test_notice_delay_six_is_not_silently_capped_at_eight(self):
        delays = []
        for seed in range(2000):
            typer = HumanTyper(Profile(notice_delay=6), seed)
            strokes = typer._mistake('a' + 'b' * 200, 0)
            typed = ''.join(k.char for k in strokes if k.char is not None)
            wrong = 2 if typed.startswith(('ba', 'aa')) else 0 if typed.startswith('b') else 1
            delays.append(len(typed) - wrong)
        self.assertAlmostEqual(statistics.mean(delays), 6, delta=.4)

    def test_zero_notice_delay_does_not_type_extra_source_characters(self):
        for seed in range(100):
            typer = HumanTyper(Profile(notice_delay=0), seed)
            strokes = typer._mistake('a' + 'b' * 100, 0)
            typed = ''.join(k.char for k in strokes if k.char is not None)
            self.assertNotEqual(typed, 'b', 'Skipped letters must not force an extra character at delay zero')

    def test_estimate_accounts_for_key_holds_and_overlap(self):
        same = [Keystroke('a', .01, .2, 1), Keystroke('a', .01, .2, 2)]
        alternating = [Keystroke('a', .01, .2, 1), Keystroke('b', .01, .2, 2)]
        special = [Keystroke('A', .01, .2, 1), Keystroke('B', .01, .2, 2)]
        self.assertAlmostEqual(estimate_plan_seconds(same), .418)
        self.assertAlmostEqual(estimate_plan_seconds(alternating), .220)
        self.assertAlmostEqual(estimate_plan_seconds(special), .410)
        self.assertAlmostEqual(estimate_plan_seconds(alternating, overlap=False), .410)

    def test_navigation_keys_follow_speed_and_hold_settings(self):
        def average(wpm, hold):
            typer = HumanTyper(Profile(wpm=wpm, key_hold=hold, rhythm_drift=0), 1)
            strokes = [typer.navigation_stroke(1) for _ in range(1000)]
            return statistics.mean(k.gap for k in strokes), statistics.mean(k.hold for k in strokes)
        fast, hold20 = average(200, 20)
        slow, hold100 = average(20, 100)
        self.assertGreater(slow, fast * 8)
        self.assertAlmostEqual(hold20, .020, delta=.001)
        self.assertAlmostEqual(hold100, .100, delta=.003)


class NormalizeTests(unittest.TestCase):
    def test_line_endings_and_control_chars(self):
        text, offsets = normalize("a\r\nb\rc\x07d")
        self.assertEqual(text, "a\nb\ncd")
        self.assertEqual(offsets, [0, 2, 3, 4, 5, 7])

    def test_trim_indent(self):
        text, offsets = normalize("if x:\n    y\n\tz", trim_indent=True)
        self.assertEqual(text, "if x:\ny\nz")
        self.assertEqual(offsets[6], 10)


class KeyboardStructTests(unittest.TestCase):
    def test_input_struct_matches_win32(self):
        from humantyper.keyboard import INPUT
        self.assertEqual(ctypes.sizeof(INPUT), 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)


if __name__ == "__main__":
    unittest.main()
