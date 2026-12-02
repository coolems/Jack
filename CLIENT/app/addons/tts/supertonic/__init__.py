"""Supertonic local TTS engine (relocated from static/voice, 2026-07).

One model (supertonic-2/3) speaks its shipped language set (supertonic-3: 31
languages; the list is read from the library, never hardcoded); the lang code
is passed through to the model, with 'en' as the single fallback for a code the
model lacks. The voice is the configured gender's voice (voice_male/voice_female)
for EVERY language. Synthesis is blocking, so it runs in an executor. Text goes
through the per-language sanitizer first (the German voice rejects raw ss-umlauts
and curly quotes - discovered by testing).
"""
