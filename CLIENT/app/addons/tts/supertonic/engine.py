"""Supertonic local TTS engine (2026-07).

One model speaks the languages it ships with. The model loads once per process (lazy, in an executor -
the first load downloads the model to .temp/addons/models/ and takes a few seconds).
speak() returns one WAV per call; long texts are chunked per sentence so the first
bytes arrive fast.

Surface (used by app/addons/tts/__init__.make_engine):
  await load()
  await speak(text, voice="", lang="") -> WAV bytes
  close()
"""

import asyncio
import io
import logging
import os
from typing import Any, Optional

from app.addons.tts.supertonic.text_utils import (
    detect_language,
    sanitize_for_lang,
    split_into_sentences,
)

logger = logging.getLogger("COOLEMS")

#: How long a request may wait for the single synthesis lock. Must stay BELOW the
#: browser's own 20 s request timeout (voice-ui.js FETCH_TIMEOUT_MS) so the user
#: sees the actionable "engine busy" message instead of a bare browser timeout.
_LOCK_TIMEOUT_S = 15


class SupertonicEngine:
    """Thin async wrapper around the supertonic TTS model."""

    def __init__(self, cfg: Any):
        self._cfg = cfg
        self._model = None
        self._lock = asyncio.Lock()

    # -- model lifecycle ------------------------------------------------

    async def load(self) -> None:
        """Load the model (downloads it on first run). Blocks in an executor."""
        if self._model is not None:
            return

        def _load():
            from supertonic import TTS
            model = TTS(model=self._cfg.model)
            logger.info(
                "[TTS] supertonic %s loaded - voices: %s, sr: %s, multilingual: %s",
                self._cfg.model, model.voice_style_names, model.sample_rate,
                model.is_multilingual,
            )
            return model

        self._model = await asyncio.get_running_loop().run_in_executor(None, _load)

    def close(self) -> None:
        self._model = None

    # -- synthesis --------------------------------------------------------

    def _supported_langs(self) -> set:
        """The model's language set, read live from the supertonic package.

        supertonic-3 speaks 31 languages (en, ko, ja, ar, bg, cs, da, de, el,
        es, et, fi, fr, hi, hr, hu, id, it, lt, lv, nl, pl, pt, ro, ru, sk,
        sl, sv, tr, uk, vi); the list comes from the library, never hardcoded
        here, so a library update widens it automatically. Empty set = the
        import failed and every code passes through unvalidated."""
        try:
            from supertonic.config import AVAILABLE_LANGUAGES
            return set(AVAILABLE_LANGUAGES)
        except Exception:
            return set()

    def _model_lang(self, lang: str) -> str:
        """Map a language code to one the loaded model accepts.

        A code outside the model's set (e.g. 'zh' on supertonic-3) speaks
        English - the single fallback, never another language - so synthesis
        still works instead of raising 'Invalid language'."""
        supported = self._supported_langs()
        if not supported or lang in supported:
            return lang
        logger.info("[TTS] model %s has no '%s' language - speaking 'en'",
                    self._cfg.model, lang)
        return "en"

    def _pick_voice(self, voice: str, lang: str) -> str:
        """Explicit voice wins; otherwise the gender voice from addons.json.

        The voice does NOT depend on the language: the configured gender's
        voice (voice_male / voice_female) speaks every language."""
        if voice:
            return voice
        return (self._cfg.voice_female if self._cfg.gender == "female"
                else self._cfg.voice_male) or "M1"

    def _synth_sentence(self, text: str, voice: str, lang: str):
        """Blocking: one sentence -> (waveform, duration). Runs in an executor."""
        model = self._model
        style = model.get_voice_style(voice)
        return model.synthesize(
            text=text,
            voice_style=style,
            total_steps=self._cfg.total_steps,
            speed=self._cfg.speed,
            silence_duration=self._cfg.silence_duration,
            lang=lang,
        )

    def _to_wav(self, waveform, sample_rate: int) -> bytes:
        """Waveform tensor -> 16-bit PCM WAV bytes (soundfile, stdlib wave fallback).

        The subtype is stated explicitly rather than left to the library's default:
        _concat_wav() joins the chunks through the stdlib wave module, which only
        understands PCM and declares 2 bytes per sample, so both branches must
        produce byte-identical 16-bit PCM for any multi-sentence answer."""
        buffer = io.BytesIO()
        try:
            import soundfile as sf
            sf.write(buffer, waveform.squeeze(), sample_rate,
                     format="WAV", subtype="PCM_16")
        except ImportError:
            import wave as wave_mod
            with wave_mod.open(buffer, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sample_rate)
                data = (waveform.squeeze() * 32767).astype("int16")
                wf.writeframes(data.tobytes())
        return buffer.getvalue()

    async def speak(self, text: str, voice: str = "", lang: str = "") -> bytes:
        """Text -> WAV bytes. lang='' auto-detects the language from the text."""
        if not text or not text.strip():
            raise ValueError("no text to speak")
        if self._model is None:
            await self.load()

        # The language comes from the tag/explicit arg; detection is the only
        # other source and its single fallback is English - never another language.
        lang = lang or (
            detect_language(text, "en")
            if self._cfg.detect_language else "en"
        )
        # Codes the model does not ship (e.g. 'zh' on supertonic-3) go through
        # its 'na' token so synthesis still works with the configured voice.
        model_lang = self._model_lang(lang)
        voice = self._pick_voice(voice, lang)
        sentences = [
            sanitize_for_lang(s, lang, self._cfg.model)
            for s in split_into_sentences(text, self._cfg.min_words)
        ]
        sentences = [s for s in sentences if s]
        if not sentences:
            raise ValueError("text became empty after sanitization")

        model = self._model
        loop = asyncio.get_running_loop()
        wav_chunks = []
        # One synthesis at a time (the model is not thread-safe). The acquire is
        # BOUNDED: a call already stuck inside ONNX cannot be cancelled from
        # Python, so an unbounded wait queued every later request forever and the
        # browser went silent for the rest of the page session. Failing fast makes
        # the browser report it per sentence and keep speaking the next ones.
        #
        # The acquire runs in its OWN task, never in `wait_for(self._lock.acquire())`:
        # if the timeout fires in the same tick the lock is handed over, wait_for
        # raises TimeoutError while the lock is ALREADY ours, and a caller that then
        # walks away leaks the lock forever - the exact "silent until restart" bug
        # this is meant to prevent. On ANY early exit (timeout, or this request
        # itself being cancelled because the browser tab went away) the task is
        # inspected: if it completed we own the lock and hand it back, otherwise it
        # is cancelled, which cleanly removes its waiter from the lock's queue.
        acquire = loop.create_task(self._lock.acquire())
        try:
            await asyncio.wait_for(asyncio.shield(acquire), timeout=_LOCK_TIMEOUT_S)
        except BaseException as exc:
            got = acquire.done() and not acquire.cancelled() and not acquire.exception()
            if got and acquire.result():
                self._lock.release()      # the lock was handed to us: hand it back
            else:
                acquire.cancel()          # still queued: drop this waiter
            if isinstance(exc, asyncio.TimeoutError):
                raise RuntimeError(
                    "TTS engine busy - a previous synthesis is still running after "
                    f"{_LOCK_TIMEOUT_S} s (toggle the TTS addon off/on in Settings to recover)"
                ) from None
            raise
        try:
            for i, sentence in enumerate(sentences):
                waveform, _dur = await loop.run_in_executor(
                    None, self._synth_sentence, sentence, voice, model_lang)
                wav_chunks.append(self._to_wav(waveform, model.sample_rate))
                logger.debug("[TTS] %s/%d sentence(s) done (lang=%s voice=%s)",
                             i + 1, len(sentences), model_lang, voice)
        finally:
            self._lock.release()

        return _concat_wav(wav_chunks)


def _concat_wav(chunks: list) -> bytes:
    """Join WAV chunks (same sample rate) into one WAV.

    One chunk = the whole text is already a single WAV (just return it).
    """
    if len(chunks) == 1:
        return chunks[0]
    import wave as wave_mod
    frames = b""
    rate = None
    for chunk in chunks:
        with wave_mod.open(io.BytesIO(chunk), "rb") as wf:
            if rate is None:
                rate = wf.getframerate()
            frames += wf.readframes(wf.getnframes())
    out = io.BytesIO()
    with wave_mod.open(out, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(frames)
    return out.getvalue()
