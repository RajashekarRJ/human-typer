"""Human-like keystroke timing model.

The engine turns text into a stream of keystrokes, each with a delay before
the key goes down and a hold time while it stays down. What makes it feel
human:

* Warm-up: a person starts a little slow and hesitant, then settles into
  their pace. The same happens, shorter, after a pause.
* Motor memory: very common words ("the", "what", "because") come out as a
  quick burst; long, rare or awkward words are slower and get a short
  planning pause before them.
* Keyboard geometry: alternating hands is quick, same-finger reaches are slow,
  common letter pairs roll off the fingers.
* Hard keys: everyday punctuation (. , ' -) costs almost nothing, shifted and
  rare symbols (@ # { } | ~ ...) and numbers make people look for the key.
  A symbol used again shortly after is found faster.
* Rhythm: log-normal jitter on every key, a slowly drifting speed, words come
  in bursts separated by micro-pauses, longer pauses after sentences and
  paragraphs, and occasional thinking pauses before hard words.
* Mistakes: neighbouring keys, swapped, doubled or skipped letters, Shift held
  too long ("THe"), Shift forgotten on symbols. They are more likely in hard
  words and are noticed a few characters later and fixed with Backspace.
* A personal fingerprint: each profile has its own consistent quick and slow
  letter pairs, the way a real person always types "th" a certain way.
* Word shape: the first letter of a word comes slower, long hard words get a
  small hesitation in the middle.
* Endurance: long texts slowly lose a little speed, with short breaks now and
  then at the end of a sentence.
* Key overlap: holds are independent of the gap to the next key, so at speed
  the next key goes down before the previous one is released (rollover).

The final output always matches the source text exactly.
"""
from __future__ import annotations

import math
import random
import zlib
from dataclasses import asdict, dataclass, fields
from typing import Iterator


@dataclass
class Profile:
    wpm: float = 65.0             # typing speed on ordinary text
    variability: float = 35.0     # 0-100: jitter between keystrokes
    rhythm_drift: float = 30.0    # 0-100: bursts, slow-downs and warm-up
    hard_slowdown: float = 50.0   # 0-100: how much symbols and hard words slow you
    key_hold: float = 85.0        # ms each key stays down
    word_pause: float = 70.0      # ms extra before a new word
    sentence_pause: float = 550.0 # ms extra after . ! ? (partly after , ; :)
    thinking_rate: float = 3.0    # % of words preceded by a thinking pause
    typo_rate: float = 1.5        # % of letters mistyped
    notice_delay: float = 1.5     # average characters typed before fixing

    @classmethod
    def from_dict(cls, data: dict) -> "Profile":
        names = {f.name for f in fields(cls)}
        return cls(**{k: float(v) for k, v in data.items() if k in names})

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class Keystroke:
    char: str | None  # None means Backspace
    gap: float        # seconds from the previous key going down to this one
    hold: float       # seconds the key stays down (may outlast the next gap:
                      # fast typists press the next key before releasing)
    progress: int     # source characters correctly typed once this lands


def normalize(text: str, trim_indent: bool = False) -> tuple[str, list[int]]:
    """Clean text for typing.

    Returns the text to type and, for every character in it, its offset in
    the original string (so the UI can highlight progress).
    """
    out: list[str] = []
    offsets: list[int] = []
    line_start = True
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "\r":
            if i + 1 < n and text[i + 1] == "\n":
                i += 1
                continue
            c = "\n"
        if trim_indent and line_start and c in " \t":
            i += 1
            continue
        if ord(c) < 32 and c not in "\n\t":
            i += 1
            continue
        out.append(c)
        offsets.append(i)
        line_start = c == "\n"
        i += 1
    return "".join(out), offsets


# --- keyboard geometry (US QWERTY, used only for timing and typo choice) ---

_ROWS = ("`1234567890-=", "qwertyuiop[]\\", "asdfghjkl;'", "zxcvbnm,./")
# finger per key: left pinky 0 .. left index 3, right index 6 .. right pinky 9
_FINGERS = (
    (0, 0, 1, 2, 3, 3, 6, 6, 7, 8, 9, 9, 9),
    (0, 1, 2, 3, 3, 6, 6, 7, 8, 9, 9, 9, 9),
    (0, 1, 2, 3, 3, 6, 6, 7, 8, 9, 9),
    (0, 1, 2, 3, 3, 6, 6, 7, 8, 9),
)
_FINGER = {ch: f for row, fs in zip(_ROWS, _FINGERS) for ch, f in zip(row, fs)}
_ROW = {ch: r for r, row in enumerate(_ROWS) for ch in row}
_SHIFTED = dict(zip('~!@#$%^&*()_+{}|:"<>?', "`1234567890-=[]\\;',./"))

_NEIGHBORS = {
    "q": "wa", "w": "qeas", "e": "wrsd", "r": "etdf", "t": "ryfg",
    "y": "tugh", "u": "yihj", "i": "uojk", "o": "ipkl", "p": "ol",
    "a": "qwsz", "s": "awedxz", "d": "serfcx", "f": "drtgvc", "g": "ftyhbv",
    "h": "gyujnb", "j": "huikmn", "k": "jiolm", "l": "kop",
    "z": "asx", "x": "zsdc", "c": "xdfv", "v": "cfgb", "b": "vghn",
    "n": "bhjm", "m": "njk",
}

_COMMON_BIGRAMS = frozenset(
    "th he in er an re on at en nd ti es or te of ed is it al ar st to nt ng "
    "se ha as ou io le ve co me de hi ri ro ic ne ea ra ce li ch ll be ma si "
    "om ur wh ow ho ly wa ut ay".split()
)

# Words people type from muscle memory, as one quick burst.
COMMON_WORDS = frozenset("""
a about after again all also always am an and any are around as ask at away back
be because been before being best better between both but by call came can come
could day did do does done don't down each even every few find first for from
get give go going good got great had has have he her here him his how i i'm if
in into is it it's its just keep know last let like little long look made make
many may me more most much must my need never new next no not now of off oh ok
okay old on once one only or other our out over own people please put really
right said same say see she should show so some something still such sure take
tell than thank thanks that that's the their them then there these they thing
think this those though thought through time to today too two up us use very
want was way we well were what when where which while who why will with work
would yeah year yes yet you your you're hello hi team let's
""".split())

_EASY_PUNCT = set(" .,'-")
_COMMON_SHIFT = set('!?"():')
_SENTENCE_END = ".!?"
_CLAUSE_END = ",;:"
_WORD_STRIP = "\"'()[]{}<>.,;:!?"


def _finger(ch: str) -> int | None:
    lc = ch.lower()
    return _FINGER.get(_SHIFTED.get(lc, lc))


def _needs_shift(ch: str | None) -> bool:
    return bool(ch) and (ch.isupper() or ch in _SHIFTED)


def _neighbor(ch: str, rng: random.Random) -> str | None:
    options = _NEIGHBORS.get(ch.lower())
    if not options:
        return None
    pick = rng.choice(options)
    return pick.upper() if ch.isupper() else pick


def word_difficulty(word: str) -> float:
    """1.0 is an ordinary word, below 1 familiar, above 1 harder to type."""
    w = word.strip(_WORD_STRIP)
    if not w:
        return 1.0
    lw = w.lower()
    if lw in COMMON_WORDS:
        return 0.78
    d = 1.0 + 0.035 * max(0, len(w) - 5)
    for a, b in zip(lw, lw[1:]):
        fa, fb = _finger(a), _finger(b)
        if a != b and fa is not None and fa == fb:
            d += 0.07  # same finger, different key
        elif (a + b) not in _COMMON_BIGRAMS and fa is not None and fb is not None \
                and (fa < 5) == (fb < 5) and abs(_ROW.get(a, 1) - _ROW.get(b, 1)) >= 2:
            d += 0.04  # awkward row jump on one hand
    if any(c.isdigit() for c in w) and any(c.isalpha() for c in w):
        d += 0.15
    inner_caps = sum(c.isupper() for c in w[1:])
    if inner_caps and not w.isupper():
        d += min(0.3, 0.12 * inner_caps)
    if not w.isascii():
        d += 0.2
    return min(d, 1.8)


class HumanTyper:
    """Generates a keystroke plan for one piece of text."""

    def __init__(self, profile: Profile, seed: int | None = None, persona: str = "default",
                 *, supports_character=None):
        self.profile = profile
        self.rng = random.Random(seed)
        self._persona = persona.encode("utf-8")
        self._pair_cache: dict[str, float] = {}
        self._hesitate_at = -1
        self._words = 0
        self._next_break = self._break_after()
        p = profile
        # Familiar words are fast and hard ones slow; 0.97 keeps the average
        # on everyday prose at the requested WPM.
        self._base = 12.0 / max(p.wpm, 1.0) / 0.97
        self._sigma = math.sqrt(math.log1p((p.variability / 100.0) ** 2))
        self._drift = p.rhythm_drift / 100.0
        self._hard = p.hard_slowdown / 50.0
        self._typo_p = p.typo_rate / 100.0
        self._supports_character = supports_character
        self._speed = 1.0
        self._warm = 1.0 if self._drift else 0.0
        self._word_mult = 1.0
        self._word_diff = 1.0
        self._burst_left = self._new_burst()
        self._p1: str | None = None  # last character typed ("\b" = backspace)
        self._p2: str | None = None  # the one before it
        self._pending = 0.0          # extra wait queued for the next key
        self._count = 0
        self._word_boundary = ""
        self._space_run = ""
        self._last_seen: dict[str, int] = {}  # symbol -> keystroke count

    # -- public ---------------------------------------------------------------

    def rewarm(self, level: float = 0.6) -> None:
        """Start slower again, e.g. after the typing was paused."""
        if self._drift:
            self._warm = max(self._warm, level)
            self._pending += self.rng.uniform(0.2, 0.5) * self._drift

    def plan(self, text: str) -> Iterator[Keystroke]:
        n = len(text)
        cooldown = 3  # no mistakes on the very first keys
        self._pending += self.rng.uniform(0.25, 0.6) * self._drift
        i = 0
        while i < n:
            c = text[i]
            if not c.isspace() and (i == 0 or text[i - 1].isspace()):
                self._new_word(text, i)
            elif i == self._hesitate_at:
                self._pending += self.rng.uniform(0.08, 0.25) * self._hard
            if cooldown == 0 and self._typo_p and self._typo_roll(c):
                strokes = self._mistake(text, i)
                if strokes:
                    yield from strokes
                    cooldown = 4
            yield self._stroke(c, i + 1, inner=i > 0 and not text[i - 1].isspace())
            cooldown = max(0, cooldown - 1)
            i += 1

    # -- timing ---------------------------------------------------------------

    def _new_burst(self) -> int:
        return 2 + min(10, int(self.rng.expovariate(1 / 3.5)))

    def _break_after(self) -> int:
        """Words until the next short break (stretch, re-read, sip of coffee)."""
        return int(self.rng.uniform(140, 320))

    def _pair_factor(self, a: str, b: str) -> float:
        """Stable per-profile speed of a letter pair: the typist's fingerprint."""
        pair = (a + b).lower()
        f = self._pair_cache.get(pair)
        if f is None:
            h = zlib.crc32(self._persona + pair.encode("utf-8")) / 0xFFFFFFFF
            f = self._pair_cache[pair] = 0.86 + 0.28 * h
        return f

    def _new_word(self, text: str, i: int) -> None:
        end = i
        while end < len(text) and not text[end].isspace():
            end += 1
        d = word_difficulty(text[i:end])
        d = 1.0 + (d - 1.0) * (self._hard if d > 1.0 else 1.0)
        self._word_diff = d
        spread = 0.1 * self._drift
        self._word_mult = d * self.rng.lognormvariate(0.0, spread)
        length = end - i
        self._hesitate_at = i + self.rng.randint(3, length - 3) if d > 1.25 and length >= 8 else -1

        if self._p1 is None:
            return
        rng = self.rng
        extra = 0.0
        if d > 1.1:  # planning a hard word
            extra += (d - 1.0) * rng.uniform(0.15, 0.45)
        self._words += 1
        if self._words >= self._next_break and self._p2 and self._p2 in _SENTENCE_END and self._drift > 0:
            self._words = 0
            self._next_break = self._break_after()
            extra += rng.uniform(1.5, 5.0) * (0.5 + self._drift)
        self._burst_left -= 1
        if self._burst_left <= 0:
            self._burst_left = self._new_burst()
            extra += rng.uniform(0.08, 0.3) * self._drift
        think = self.profile.thinking_rate / 100.0
        if rng.random() < think:
            extra += min(6.0, max(0.5, rng.lognormvariate(math.log(1.3), 0.5))) * (1.3 if d > 1.2 else 1.0)
        self._pending += extra

    def _drift_speed(self) -> None:
        d = self._drift
        if d <= 0:
            self._speed = 1.0
            return
        self._speed += self.rng.gauss(0.0, 0.035 * d) + (1.0 - self._speed) * 0.04
        self._speed = min(1.0 + 0.5 * d, max(1.0 - 0.4 * d, self._speed))

    def _symbol_cost(self, ch: str, prev: str) -> tuple[float, float]:
        """(interval factor, extra seconds) for non-letter keys."""
        rng, hard = self.rng, self._hard
        if ch.isdigit():
            if prev.isdigit():
                return 1.1, 0.0
            return 1.3, rng.uniform(0.03, 0.12) * hard
        if ch in _EASY_PUNCT or ch in "\n\t":
            return 1.05, 0.0
        seen = self._last_seen.get(ch)
        familiar = seen is not None and self._count - seen < 40
        self._last_seen[ch] = self._count
        if ch in _COMMON_SHIFT:
            return 1.2, (0.0 if familiar else rng.uniform(0.02, 0.12) * hard)
        # rare symbol: eyes go to the keyboard
        look = rng.uniform(0.12, 0.38) * hard
        return 1.4, look * (0.35 if familiar else 1.0)

    def _interval(self, ch: str, inner: bool) -> float:
        """Seconds from the previous key-down to this key-down."""
        p, rng, base = self.profile, self.rng, self._base
        prev, prev2 = self._p1, self._p2
        if prev is None:
            return base

        f, extra = 1.0, 0.0
        if prev == "\b":
            f *= 1.15  # a little careful right after a correction
        elif ch == prev:
            f *= 0.82  # double letters are quick
        elif (prev + ch).lower() in _COMMON_BIGRAMS:
            f *= 0.8
        else:
            fa, fb = _finger(prev), _finger(ch)
            if fa is not None and fb is not None:
                if fa == fb:
                    f *= 1.3
                elif (fa < 5) == (fb < 5):
                    f *= 1.05
                else:
                    f *= 0.88
        if prev != "\b" and prev.isalpha() and ch.isalpha():
            f *= self._pair_factor(prev, ch)

        if ch.isalpha():
            if inner:
                f *= self._word_mult
            elif prev.isspace():
                f *= 1.12  # the first letter of a word takes a moment longer
        elif not ch.isspace() or ch in "\n\t":
            sf, se = self._symbol_cost(ch, prev)
            f *= sf
            extra += se

        if _needs_shift(ch):
            if ch.isupper() and prev.isupper():
                f *= 0.95          # Shift already held (ALL CAPS)
            elif not _needs_shift(prev):
                f += 0.35 * (0.6 + 0.4 * self._hard)
        if ch == "\n":
            f *= 1.3

        sigma = self._sigma
        jitter = rng.lognormvariate(-sigma * sigma / 2.0, sigma)
        warm = 1.0 + self._warm * self._drift
        fatigue = 1.0 + 0.08 * self._drift * min(1.0, self._count / 8000)
        t = max(0.028, base * f * self._speed * warm * fatigue * jitter) + extra

        # pauses before starting a new word
        if prev != "\b" and prev.isspace() and not ch.isspace():
            t += p.word_pause / 1000.0 * rng.uniform(0.4, 1.6)
            boundary = self._word_boundary.rstrip('"\')]}')
            if "\n" in self._space_run or (boundary and boundary[-1] in _SENTENCE_END):
                pause = p.sentence_pause / 1000.0 * rng.lognormvariate(-0.35 ** 2 / 2, 0.35)
                if self._space_run.count("\n") >= 2:
                    pause *= 1.6
                elif "\n" in self._space_run:
                    pause *= 1.25
                t += pause
            elif boundary and boundary[-1] in _CLAUSE_END:
                t += 0.35 * p.sentence_pause / 1000.0 * rng.lognormvariate(-0.35 ** 2 / 2, 0.35)
        return t

    def _hold(self, ch: str) -> float:
        hold = self.profile.key_hold / 1000.0 * self.rng.lognormvariate(-0.18 ** 2 / 2, 0.18)
        if ch == " ":
            hold *= 0.85
        elif _needs_shift(ch):
            hold *= 1.1
        return min(max(0.005, hold), 0.3)

    def _stroke(self, ch: str, progress: int, inner: bool = True) -> Keystroke:
        self._drift_speed()
        gap = self._interval(ch, inner) + self._pending
        self._pending = 0.0
        if ch.isspace():
            self._space_run += ch
        else:
            self._word_boundary = ch if self._space_run else (self._word_boundary + ch)[-32:]
            self._space_run = ""
        self._p2, self._p1 = self._p1, ch
        self._count += 1
        self._warm *= 0.92
        return Keystroke(ch, gap, self._hold(ch), progress)

    def _backspace(self, gap: float, progress: int) -> Keystroke:
        hold = self._hold("\b")
        self._count += 1
        return Keystroke(None, gap, hold, progress)

    def navigation_stroke(self, progress: int) -> Keystroke:
        gap = self._interval("\t", inner=False)
        return Keystroke(None, gap, self._hold("\t"), progress)

    # -- mistakes ---------------------------------------------------------------

    def _typo_roll(self, c: str) -> bool:
        if c.isalpha():
            weight = 0.5 + 0.5 * self._word_diff
        elif c in _SHIFTED:
            weight = 0.5  # forgetting Shift on a symbol
        else:
            return False
        rush = 1.0 + max(0.0, 1.0 - self._speed)  # more slips when speeding up
        return self.rng.random() < self._typo_p * weight * rush

    def _mistake(self, text: str, i: int) -> list[Keystroke]:
        """Type something wrong at text[i], keep going a bit, then fix it."""
        rng = self.rng
        c = text[i]
        nxt = text[i + 1] if i + 1 < len(text) else ""
        roll = rng.random()
        if c in _SHIFTED:
            wrong, covered = _SHIFTED[c], 1               # forgot Shift: 1 instead of !
        elif c.isupper() and nxt.isalpha() and nxt.islower() and roll < 0.25:
            wrong, covered = c + nxt.upper(), 2           # Shift held too long: THe
        elif roll < 0.18 and nxt.isalpha() and nxt.lower() != c.lower():
            wrong, covered = nxt + c, 2                   # swapped letters
        elif roll < 0.28:
            wrong, covered = c + c, 1                     # key bounced twice
        elif roll < 0.36 and nxt.isalpha():
            wrong, covered = "", 1                        # skipped a letter
        else:
            wrong = _neighbor(c, rng) or ""               # hit the key next door
            covered = 1
            if not wrong:
                return []

        nd = self.profile.notice_delay
        k = round(rng.expovariate(1.0 / nd)) if nd > 0 else 0
        if not wrong and nd > 0:
            k = max(1, k)
        extra = text[i + covered:i + covered + k].split("\n", 1)[0]
        typed = wrong + extra
        if not typed:
            return []
        if self._supports_character and not all(self._supports_character(char) for char in wrong):
            return []

        boundary, spacing = self._word_boundary, self._space_run
        strokes = [self._stroke(ch, i) for ch in typed]
        realize = rng.lognormvariate(math.log(0.32), 0.35)
        repeat = min(0.14, max(0.06, self._base * 0.6))
        for n in range(len(typed)):
            gap = realize if n == 0 else repeat * rng.lognormvariate(0.0, 0.15)
            strokes.append(self._backspace(gap, i))
        self._p1, self._p2 = "\b", None
        self._word_boundary, self._space_run = boundary, spacing
        self._pending = rng.uniform(0.08, 0.25)
        return strokes


def playback_timeline(plan, *, overlap: bool = True):
    """Simulate the runner timeline, including holds and plain-key overlap."""
    now = last_down = 0.0
    held = {}
    for key in plan:
        ch = key.char
        plain = overlap and (ch is None or (len(ch) == 1 and (ch.islower() or ch.isdigit() or ch in " ,.;'-/=[]\\`")))
        due = last_down + key.gap
        if not plain and held:
            due = max(due, max(held.values()) + 0.008)
        elif plain and ch in held:
            due = max(due, held[ch] + 0.008)
        now = max(now, due)
        held = {k: end for k, end in held.items() if end > now}
        last_down = now
        if plain:
            held[ch] = now + key.hold
        else:
            held.clear()
            now += key.hold
        yield key, last_down, max(now, max(held.values(), default=0))


def estimate_plan_seconds(plan, *, overlap: bool = True) -> float:
    end = 0.0
    for _, _, end in playback_timeline(plan, overlap=overlap):
        pass
    return end


def estimate_seconds(text: str, profile: Profile, sample: int = 3000) -> float:
    """Estimated playback time, excluding countdown and external focus waits."""
    if not text:
        return 0.0
    chunk = text[:sample]
    total = estimate_plan_seconds(HumanTyper(profile, seed=7).plan(chunk))
    return total * len(text) / len(chunk)
