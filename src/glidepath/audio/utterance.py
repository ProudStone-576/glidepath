"""What a push-to-talk recording asks for, before anything is planned.

  heard_speech(pcm, rate)   False for silence: nothing is transcribed (or sent
                            to a cloud speech service) for a recording without
                            a single loud enough moment
  clean_transcript(text)    drops the non-speech tags speech-to-text writes for
                            noise ("[BLANK_AUDIO]", "(coughing)", "[gunshot]", "♪")
  spoken(text)              the words said, without case, punctuation or politeness
  is_stop(text)             True when the whole utterance is a stop word
                            ("stop", "arrête", "توقف" ...): the session stops
                            the running task instead of starting a new one
  cut_off(text)             what shows the transcript ends mid-thought ("send
                            the report to", "open Notepad and"): nothing is
                            started from it

Stop words are whole utterances only, so "stop the timer" stays a task.
"""

from __future__ import annotations

import re
import unicodedata

from .vad import rms_dbfs

# Quieter than this in every 30 ms window: digital or near silence. Far below
# speech from any microphone (about -40 to -15 dBFS), so a quiet speaker
# still gets through; a noisy room does too and is left to the transcript check.
SILENCE_DBFS = -55.0
_WINDOW_S = 0.03


def heard_speech(pcm: bytes, rate: int) -> bool:
    step = max(2, int(rate * _WINDOW_S) * 2)
    return any(rms_dbfs(pcm[i : i + step]) > SILENCE_DBFS for i in range(0, len(pcm), step))


# [BLANK_AUDIO], [ Silence ], (coughs), (music), *laughs*, ♪ ... ♪
_TAGS = re.compile(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*|[♪♫]+")


def clean_transcript(text: str) -> str:
    """The spoken words only; "" when the transcript holds nothing but noise tags."""
    words = _TAGS.sub(" ", text or "")
    if not any(unicodedata.category(ch)[0] in "LN" for ch in words):
        return ""
    return " ".join(words.split())


def plain(text: str) -> str:
    """Lower case, no punctuation except ' and -, no combining marks (Arabic
    short vowels, decomposed accents), single spaces."""
    s = unicodedata.normalize("NFD", text.replace("’", "'").lower())
    s = "".join(
        " " if unicodedata.category(ch)[0] == "P" and ch not in "'-" else ch
        for ch in s
        if unicodedata.category(ch) != "Mn"
    )
    return " ".join(s.split()).strip(" '-")


_STOP_WORDS = {
    # English
    "stop",
    "stop it",
    "stop now",
    "stop that",
    "stop stop",
    "cancel",
    "cancel that",
    "cancel it",
    "abort",
    "halt",
    "never mind",
    "nevermind",
    "freeze",
    # French
    "arrête",
    "arrete",
    "arrêtez",
    "arretez",
    "arrête-toi",
    "arrête toi",
    "arrête ça",
    "stoppe",
    "annule",
    "annuler",
    # Spanish, Portuguese
    "para",
    "pare",
    "detente",
    "alto",
    "cancela",
    "basta",
    "parar",
    # German
    "stopp",
    "abbrechen",
    "aufhören",
    "hör auf",
    # Arabic (with and without the article and hamza forms)
    "توقف",
    "وقف",
    "قف",
    "أوقف",
    "اوقف",
    "كفى",
    "إلغاء",
    "الغاء",
    "ألغ",
    "الغ",
    # Hindi, Chinese, Japanese, Korean, Russian
    "रुको",
    "बंद करो",
    "रुक जाओ",
    "停",
    "停止",
    "停下",
    "别动",
    "取消",
    "止めて",
    "やめて",
    "ストップ",
    "止まれ",
    "멈춰",
    "그만",
    "정지",
    "стоп",
    "остановись",
    "хватит",
    "отмена",
}
_STOP_WORDS = {plain(w) for w in _STOP_WORDS}
_POLITE = r"hey|ok|okay|please|glidepath|s'il te plait|por favor|bitte|من فضلك"
_LEAD = re.compile(rf"^(?:(?:{_POLITE})\s+)+")
_TRAIL = re.compile(rf"(?:\s+(?:{_POLITE}))+$")


def spoken(text: str) -> str:
    """ "Please, STOP!" -> "stop"."""
    return _TRAIL.sub("", _LEAD.sub("", plain(clean_transcript(text)))).strip()


def is_stop(text: str) -> bool:
    s = spoken(text)
    if s in _STOP_WORDS:
        return True
    # "stop, stop" / "arrête arrête"
    parts = s.split()
    return len(parts) in (2, 3) and len(set(parts)) == 1 and parts[0] in _STOP_WORDS


# A spoken request cannot end on these: a pause ended the utterance, or the
# talk keys came up, before the rest was said ("send the report to", "open
# Notepad and"). Particles that do end requests (up, down, on, off, in, out,
# it, this, that) are not here: "turn the volume up", "copy that".
_DANGLING = frozenset(
    {
        # English
        *"and or but nor to the a an my your his her their our its with for from of at into onto about than "
        "because if then by as via plus".split(),
        # Spanish
        *"y o pero ni al de del el la los las un una unos unas con para por que mi mis tu tus su sus".split(),
        # French
        *"et ou mais à au aux le les une du des avec pour par mon ma mes ton ta tes son sa ses".split(),
    }
)
# Said alone, these ask what to act on. Measured with whisper:small: "delete
# the", cut off there, comes back as "Delete".
_NEEDS_MORE = frozenset("delete remove open rename move replace type write".split())
_CUT_MARKS = ("...", "…", ",", ":", ";", "-", "–", "—")


def cut_off(text: str) -> str | None:
    """The word or mark that shows the transcript ends mid-thought, else None."""
    s = clean_transcript(text).rstrip()
    if not s:
        return None
    for mark in _CUT_MARKS:
        if s.endswith(mark):
            return mark
    words = plain(s).split()
    if spoken(s) in _NEEDS_MORE:
        return spoken(s)
    return words[-1] if words and words[-1] in _DANGLING else None
