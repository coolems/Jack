
/**
 * voice-ui.js - Mic + Speaker toggles in the prompt footer (2026-11-26).
 *
 * Two buttons next to the Think chip, same grey style, .active when on:
 *
 *  MIC (🎙)  - 3-state cycle (off -> "Audio to prompt" -> "Directly to AI" -> off).
 *    Each click transitions IMMEDIATELY to the next state (no grayed-out
 *    intermediate) - a click while listening does NOTHING else: it stops the
 *    current recorder (the last buffer still flushes) and starts the next mode.
 *    Both listening modes run a loop: the mic is monitored for speech (RMS
 *    level, sustained 300 ms so coughs don't count). After a pause the buffer
 *    is transcribed and APPENDED to the prompt LIVE (text appears while you
 *    keep talking, no matter how many pauses you take):
 *      - "Audio to prompt": 2 s pause -> append only. NEVER sent to the AI.
 *      - "Directly to AI": 5 s pause -> append live AND send the prompt to
 *        the AI automatically (if idle).
 *
 *  SPEAKER (🔊) - toggle. While on, every turn that ends with a final answer is
 *    spoken via GET /api/addons/speech - tool calls in the turn do not matter.
 *    The answer's language comes from the model's [LANG:xx] tag (the system
 *    prompt makes every final answer open with it) - the TTS is FORCED to that
 *    language, never guessed from diacritics; the old fingerprint scan runs only
 *    when a tag is missing. The tag and the "Agentic AI: TASK DONE" marker are
 *    stripped before speaking. The answer is split into sentences and spoken one
 *    after another out of a rolling buffer that keeps the next STREAM_BUFFER_SENTENCES
 *    sentences synthesized ahead of the one playing (refilled until the last sentence
 *    was spoken), so the player never waits on the TTS between sentences. A new
 *    spoken answer stops the previous one.
 *    Turning the speaker OFF stops playback AND cancels the whole remaining
 *    queue (active sentence + prefetched next + everything left).
 *
 * Both honor the device pickers from Settings > Addons (addons.json mic/speaker).
 * If the matching addon is disabled the toggle turns itself off and says why.
 */

const VoiceUI = (() => {
    'use strict';

    const LIVE_FLUSH_MS = 2000;   // mode 1: pause that triggers a live transcribe+append
    const AUTO_SEND_MS = 5000;    // mode 2: pause after the last word -> auto-send to the AI
    const CHECK_MS = 500;         // silence-check interval
    const LEVEL_MS = 100;         // mic level sampling interval
    const VOICE_RMS = 0.012;      // level that counts as speech
    const VOICE_SUSTAIN_MS = 300; // level must hold this long (filters coughs)
    const MAX_REC_MS = 120000;    // hard cap: one voiced segment never exceeds 2 min
    const MAX_CHUNK = 300;        // TTS chunk cap: the model 500s above ~1000 chars and
                                  // its output stops at ~23 s, so no chunk may be long
    const FETCH_TIMEOUT_MS = 20000;  // one /api/addons/speech request must never hang forever
    const PLAY_TIMEOUT_MS = 60000;   // an <audio> that never fires ended/error must not hang the queue
    const PLAY_START_MS = 10000;     // an <audio>.play() promise that never settles must not hang it either

    let micBtn = null, micLabel = null, spkBtn = null;
    let micMode = 0;              // 0 = off, 1 = "Audio to prompt", 2 = "Directly to AI"
    let recorder = null, recStream = null;
    let recChunks = [];           // { blob, voiced } - one entry per 1 s timeslice
    let recHeader = null;         // the very first data chunk (carries the WebM header)
    let recActive = false, recTimer = null, levelTimer = null;
    let analyser = null, levelData = null;
    let lastVoiceAt = 0, voiceStartAt = null, recStartedAt = 0;
    let voicedSince = null;       // when the current buffer's first voiced slice arrived
    let recStarting = false;      // async start in flight (getUserMedia) - clicks are ignored
    let processing = false;       // a transcription is in flight
    let inflight = 0;             // transcriptions currently in flight

    let audio = null;             // one shared <audio> for TTS playback
    let speakQueue = Promise.resolve();
    let speakSeq = 0;             // generation counter: a new answer invalidates the old loop
    let playWaiter = null;        // resolves the current onended wait when playback is stopped
    let pending = null;           // prefetched NEXT sentence: { idx, promise } - idx is the
                                  // sentence it holds, so a slow prefetch can never be
                                  // consumed as a different one (see speak())
    const activeCtls = new Set(); // AbortControllers of the speech requests still in flight
    let ttsEnabled = null, sttEnabled = null;  // null = unknown, filled by /api/addons reads
    let ttsMinWords = 5;              // min words per speakable chunk (addons.json tts.min_words)
    let spkOn = false;
    let devMic = '', devSpk = ''; // device ids from addons.json ('' = system default)

    // Rolling jitter buffer for streamed speech: this many complete sentences are kept
    // synthesized AHEAD of the one being spoken, refilled continuously until the last
    // sentence of the answer has played. Playback opens only once the buffer holds this
    // many sentences, so a slow model / slow TTS round-trip is absorbed up front instead
    // of turning into a pause after every sentence.
    const STREAM_BUFFER_SENTENCES = 3;
    // A model that stops emitting before the buffer fills must not leave the speaker
    // silent: after this long without a new sentence the first one is spoken anyway.
    const STREAM_START_GRACE_MS = 1200;

    let stream = null;             // streaming speech state { convId, buf, lang, active, agentic, seq,
                                   //   sentences, ready, waiters, fetchIdx, playIdx, playing,
                                   //   playChain, lastSentenceAt, done }

    // ===== helpers =============================================================

    function _audioEl() {
        if (!audio) {
            audio = new Audio();
            audio.preload = 'auto';
        }
        return audio;
    }

    function _stopPlayback() {
        try { if (audio) { audio.pause(); audio.removeAttribute('src'); } } catch (e) {}
        if (playWaiter) { const w = playWaiter; playWaiter = null; w(); }  // wake the speaking loop
        if (pending) {
            // Drop the prefetched next sentence. A still-in-flight prefetch revokes
            // itself in its .then (its generation is dead by now).
            const p = pending;
            pending = null;
            if (p.url) { URL.revokeObjectURL(p.url); p.url = ''; }
        }
        // Cancel every synthesis request still in flight. The speak queue is SERIALIZED,
        // so a superseded loop that keeps awaiting a 20 s request would hold the NEXT
        // answer's first sentence for the same 20 s (the "new answer starts late" lag).
        for (const c of activeCtls) { try { c.abort(); } catch (e) {} }
        activeCtls.clear();
        // A dropped stream must not leave a play loop parked on a clip that will never
        // arrive: release every clip wait (they resolve null, the loop then sees a dead
        // generation and returns).
        _streamWakeAll(stream);
    }

    /** Apply TTS-enabled flag + the selected mic/speaker devices from one /api/addons
        payload. Cheap: that endpoint only reads config + registry state. */
    function applyAddonsState(d) {
        const tts = (d.addons || []).find(a => a.name === 'tts');
        const stt = (d.addons || []).find(a => a.name === 'stt');
        ttsEnabled = !!(tts && tts.enabled);
        sttEnabled = !!(stt && stt.enabled);
        devSpk = (tts && tts.speaker) || '';
        devMic = (stt && stt.mic) || '';
        const mw = tts && parseInt(tts.min_words, 10);
        ttsMinWords = (mw >= 1 && mw <= 50) ? mw : 5;
    }

    /** Refresh from the server (no engine load). Pass a payload to skip the fetch. */
    async function refreshTtsState(payload) {
        try {
            if (payload) { applyAddonsState(payload); return; }
            const r = await fetch('/api/addons');
            applyAddonsState(await r.json());
        } catch (e) { ttsEnabled = null; }
    }

    // ===== MIC =================================================================

    function _paintMic() {
        if (!micBtn) return;
        micBtn.classList.toggle('active', recActive);
        micBtn.classList.toggle('recording', recActive);
        const label = micMode === 1 ? 'Audio to prompt' : micMode === 2 ? 'Directly to AI' : '';
        if (micLabel) micLabel.textContent = label;
        micBtn.title = !recActive
            ? (micMode === 0 ? 'Voice input - click to start listening (Audio to prompt)'
                             : 'Click to cycle: ' + (micMode === 1 ? 'Directly to AI' : 'off'))
            : (micMode === 1 ? 'Listening - text appears live in the prompt; click to switch to Directly to AI'
                             : 'Listening - 5 s pause sends to the AI; click to switch to off');
    }

    async function _startRec(force) {
        if (recActive || recStarting) return;
        recStarting = true;
        if (sttEnabled === false) {
            recStarting = false;
            refreshTtsState().then(() => {
                if (sttEnabled === false) {
                    showNotification('STT is disabled - enable it in Settings > Addons.', 'warning');
                } else _startRec();
            });
            return;
        }
        if (typeof COOLEMS !== 'undefined' && COOLEMS.isStreaming) {
            recStarting = false;
            showNotification('Voice input pauses while a response is running.', 'info');
            return;
        }
        let stream;
        try {
            const dev = devMic;
            if (dev && navigator.mediaDevices) {
                try { stream = await navigator.mediaDevices.getUserMedia({ audio: { deviceId: { exact: dev } }, video: false }); }
                catch (e) { stream = null; }        // device gone -> fall through to default
            }
            if (!stream) stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
        } catch (e) {
            recStarting = false;
            showNotification('Microphone unavailable: ' + (e.name || e), 'error');
            return;
        }
        recStream = stream;
        recChunks = [];
        recHeader = null;
        voicedSince = null;
        lastVoiceAt = 0;
        voiceStartAt = null;

        // Level monitor: decides which timeslices are "voiced" so leading
        // silence never enters the buffer.
        try {
            const AC = window.AudioContext || window.webkitAudioContext;
            const ctx = new AC();
            analyser = ctx.createAnalyser();
            analyser.fftSize = 1024;
            levelData = new Uint8Array(analyser.fftSize);
            ctx.createMediaStreamSource(stream).connect(analyser);
            levelTimer = setInterval(_levelTick, LEVEL_MS);
        } catch (e) {
            analyser = null;                 // no level info -> treat every slice as voiced
        }

        let rec;
        try {
            rec = new MediaRecorder(stream, { mimeType: 'audio/webm' });
        } catch (e) {
            rec = new MediaRecorder(stream);
        }
        rec.ondataavailable = (e) => {
            if (!e.data || !e.data.size) return;
            if (!recHeader) recHeader = e.data;   // first chunk = WebM header, keep it forever
            const now = Date.now();
            const voiced = analyser ? (now - lastVoiceAt) < 1100 : true;
            recChunks.push({ blob: e.data, voiced });
            if (voiced && voicedSince === null) voicedSince = now;
        };
        rec.onstop = () => { _recCleanup(); _flushBuffer(); };
        rec.start(1000);                       // 1 s timeslices keep the silence timer honest
        recorder = rec;
        recActive = true;
        recStarting = false;
        recStartedAt = Date.now();
        recTimer = setInterval(_checkSilence, CHECK_MS);
        _paintMic();
    }

    /** Sample the mic level; track sustained speech so a cough doesn't arm the buffer. */
    function _levelTick() {
        if (!analyser) return;
        analyser.getByteTimeDomainData(levelData);
        let sum = 0;
        for (let i = 0; i < levelData.length; i++) {
            const v = (levelData[i] - 128) / 128;
            sum += v * v;
        }
        const rms = Math.sqrt(sum / levelData.length);
        const now = Date.now();
        if (rms > VOICE_RMS) {
            if (voiceStartAt === null) voiceStartAt = now;
            if (now - voiceStartAt >= VOICE_SUSTAIN_MS) lastVoiceAt = now;
        } else if (now - (lastVoiceAt || 0) > 400) {
            voiceStartAt = null;              // silence held long enough: speech ended
        }
    }

    function _checkSilence() {
        if (!recActive) return;
        const now = Date.now();
        const hasVoice = recChunks.some(c => c.voiced);
        if (hasVoice) {
            // A pause triggers a flush in BOTH modes: the transcript is appended
            // to the prompt LIVE while the user keeps talking. The pause length
            // differs per mode: mode 1 (Audio to prompt) flushes after 2 s;
            // mode 2 (Directly to AI) waits 5 s after the LAST word, then the
            // buffer is transcribed AND the prompt is sent to the AI.
            const pauseMs = micMode === 2 ? AUTO_SEND_MS : LIVE_FLUSH_MS;
            if (now - lastVoiceAt >= pauseMs) { _flushBuffer(); return; }
            if (voicedSince && now - voicedSince > MAX_REC_MS) { _flushBuffer(); return; }
        } else if (recChunks.length > 1 && now - recStartedAt > 5000) {
            // Only leading silence so far: discard, keep waiting.
            // KEEP slice 0 - it carries the WebM header; a blob without it
            // is unparseable by the STT engine.
            recChunks = [recChunks[0]];
        }
    }

    /** Cut the voiced segment out of the buffer (keeping one slice before the first
        voiced one so the opening syllable isn't clipped) and send it. The loop
        then keeps listening for the next utterance. */
    function _flushBuffer() {
        const mode = micMode;      // the mode this buffer was recorded in (a mode
        let first = recChunks.findIndex(c => c.voiced);   // switch mid-flight must not change it)
        if (first < 0) { recChunks = []; return; }
        if (first > 0) first -= 1;
        let blobs;
        if (first === 0 && recChunks[0] === recHeader) {
            blobs = recChunks.map(c => c.blob);      // buffer starts with the header chunk
        } else {
            // The voiced segment starts mid-stream (or the buffer was already
            // flushed once, so its first slice is NOT the header): a blob without
            // the WebM header is rejected by the decoder ("Invalid data found
            // when processing input"). Prepend the original first chunk.
            blobs = [(recHeader || recChunks[0])].concat(recChunks.slice(first).map(c => c.blob));
        }
        recChunks = [];
        voicedSince = null;
        lastVoiceAt = 0;
        voiceStartAt = null;
        recStartedAt = Date.now();
        if (blobs.length) _processBuffer(blobs, mode);
    }

    function _stopRec(send) {
        if (!recActive) return;
        recActive = false;
        if (recTimer) { clearInterval(recTimer); recTimer = null; }
        if (levelTimer) { clearInterval(levelTimer); levelTimer = null; }
        if (analyser) { try { analyser.context.close(); } catch (e) {} analyser = null; }
        _paintMic();
        if (send) {
            // A click while listening does NOTHING except switch the icon state:
            // the last buffer still flushes (its text lands in the prompt), but
            // nothing is sent - only a 5 s pause in "Directly to AI" auto-sends.
            // Let the recorder flush its last timeslice; onstop then processes the buffer.
            try { if (recorder && recorder.state !== 'inactive') recorder.stop(); }
            catch (e) { _recCleanup(); _flushBuffer(); }
        } else {
            _recCleanup();
            _flushBuffer();
        }
    }

    function _recCleanup() {
        if (recStream) { recStream.getTracks().forEach(t => t.stop()); recStream = null; }
        recorder = null;
    }

    async function _processBuffer(blobs, mode) {
        const blob = new Blob(blobs, { type: 'audio/webm' });
        if (blob.size < 2000) return;          // nothing recorded
        processing = true;
        inflight++;
        let text = '';
        try {
            const fd = new FormData();
            fd.append('file', blob, 'speech.webm');
            const r = await fetch('/api/addons/transcribe', { method: 'POST', body: fd });
            const d = await r.json().catch(() => ({}));
            if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
            text = (d.text || '').trim();
        } catch (e) {
            showNotification('Transcription failed: ' + e.message + ' (Settings > Addons > STT)', 'error');
            return;
        } finally {
            processing = false;
            inflight--;
        }
        if (!text) return;
        const input = document.getElementById('messageInput');
        if (!input) return;
        // Both modes append the transcript to the prompt LIVE. "Directly to AI"
        // (mode 2) then sends the prompt to the AI automatically - this is the
        // 5 s pause auto-send. "Audio to prompt" (mode 1) NEVER sends.
        input.value = input.value + (input.value.endsWith('\n') || !input.value ? '' : '\n') + text;
        if (typeof autoResize === 'function') autoResize(input);
        input.focus();
        if (mode === 2) _sendVoice();
    }

    /** "Directly to AI" auto-send: fires after a mode-2 buffer's transcript has
        landed in the prompt. If the AI is busy, the text stays in the prompt and
        the NEXT mode-2 buffer's landing retries the send. */
    function _sendVoice() {
        const input = document.getElementById('messageInput');
        if (!input || !input.value.trim()) return;
        if (typeof COOLEMS !== 'undefined' && COOLEMS.isStreaming) return;   // AI busy - retry on next landing
        showNotification('🎙 ' + input.value, 'info');
        sendMessage();
    }

    /** 3-state cycle: off -> "Audio to prompt" -> "Directly to AI" -> off.
        Each click immediately transitions to the next state (no grayed-out
        intermediate). While listening, a click stops the current recorder and
        starts the next mode (or stops if cycling back to off). */
    function toggleMic() {
        if (recActive) {
            _stopRec(true);
        }
        micMode = (micMode + 1) % 3;
        _paintMic();
        if (micMode === 0) return;          // cycled back to off
        _startRec(true);
    }

    // ===== SPEAKER ==============================================================

    function _paintSpk() {
        if (!spkBtn) return;
        spkBtn.classList.toggle('active', spkOn);
        spkBtn.title = spkOn
            ? 'Auto-speak on - the AI\u2019s last answer of every turn is spoken'
            : 'Auto-speak - click to hear the AI\u2019s final answers';
    }

    function toggleSpeaker() {
        spkOn = !spkOn;
        _paintSpk();
        if (!spkOn) {
            _stopPlayback();
            speakSeq++;   // invalidate the running loop: it must NOT continue to the next sentence
        }
        if (spkOn && ttsEnabled === false) {
            refreshTtsState().then(() => {
                if (ttsEnabled === false) {
                    spkOn = false;
                    _paintSpk();
                    showNotification('TTS is disabled - enable it in Settings > Addons.', 'warning');
                }
            });
        }
    }

    /** Split a final answer into speakable sentences: strip the
        "Agentic AI: TASK DONE" marker and the [LANG:xx] tag, terminate every
        bare line end, break on . ! ?, drop empty pieces, then merge chunks
        shorter than ttsMinWords words with the NEXT one (a trailing short chunk
        joins the previous) - the mirror of the server-side split_into_sentences,
        so the browser never sends 1-4 word fragments to the TTS. Finally every
        chunk is hard-capped at MAX_CHUNK chars (_capChunks): a table/code block/
        JSON dump has no sentence stops, so it would otherwise become one
        ~2000-char chunk that crashes the model (ONNX 500) or gets its tail cut
        at the ~23 s ceiling - and a 500 used to abort the WHOLE remaining answer. */
    function _splitSentences(text) {
        const clean = (text || '')
            .replace(/Agentic AI:\s*TASK DONE/gi, '')
            .replace(/\[LANG:\s*[a-z]{2}\]/i, '')
            .trim();
        if (!clean) return [];
        const parts = _terminateLines(_speakablePunct(clean))
            .split(/(?<=[.!?])\s+/).map(s => s.trim())
            // A piece with no letters/digits is pure markup residue (a table rule
            // '|---|---|', a code fence) - the model would voice it as a stutter.
            .filter(s => s && /[A-Za-z\u00C0-\u024F\u0400-\u04FF0-9]/.test(s));
        const minW = ttsMinWords;
        if (minW < 2) return _capChunks(parts);
        const out = [];
        for (const p of parts) {
            // Merge forward; a merged chunk still too short stays pending and
            // merges again next round until it reaches minW words.
            if (out && out.length && out[out.length - 1].split(/\s+/).length < minW) {
                out[out.length - 1] = out[out.length - 1] + ' ' + p;
            } else {
                out.push(p);
            }
        }
        // A trailing chunk still too short has no next: join the previous.
        if (out.length > 1 && out[out.length - 1].split(/\s+/).length < minW) {
            out[out.length - 2] = out[out.length - 2] + ' ' + out[out.length - 1];
            out.pop();
        }
        return _capChunks(out);
    }

    /** Rewrite the characters the model cannot voice, before any splitting - the
        mirror of speakable_punct() in app/addons/tts/supertonic/text_utils.py
        (the server applies it too, so a direct /api/addons/speech call behaves
        the same). ':' and ';' become a full stop (the model runs a clause break
        straight on with no pause), an em/en dash or an arrow becomes a comma (a
        short pause, not a stop), and markdown / path / emoji noise becomes a
        space. A colon BETWEEN TWO DIGITS is kept (12:30, 1:2, 127.0.0.1:8000) -
        there a period would be read as a decimal point. '://' is dropped before
        the colon rule so a URL never becomes 'https.  x'. */
    const PUNCT_MAP = [
        [';', '.'],
        ['|', ' '], ['[', ' '], [']', ' '], ['/', ' '], ['\\', ' '],
        ['\u2014', ','],   // em dash
        ['\u2013', ','],   // en dash
        ['\u2011', '-'],   // non-breaking hyphen -> plain hyphen
        ['\u00b7', ','],   // middle dot
        ['\u2192', ','],   // right arrow
        ['\u2190', ','],   // left arrow
        ['`', ' '], ['*', ' '], ['#', ' '], ['_', ' '], ['~', ' '],
        ['<', ' '], ['>', ' '], ['{', ' '], ['}', ' '],
        ['\u2500', ' '], ['\u2502', ' '], ['\u251c', ' '], ['\u2514', ' '],
        ['\u250c', ' '], ['\u2510', ' '], ['\u2518', ' '], ['\u2524', ' '],
        ['\u252c', ' '], ['\u2534', ' '], ['\u253c', ' '],
    ];
    // Emoji, pictographs and invisible joiners: no sound, and the model either
    // skips them mid-word or clicks. Our languages' ranges (Latin, Cyrillic,
    // typographic quotes/dashes) are deliberately untouched.
    const NOISE_RE = /[\u2300-\u23ff\u2600-\u27bf\u2b00-\u2bff\u200b-\u200f\ufeff\ufe0e\ufe0f]|[\u{1f000}-\u{1faff}]/gu;

    function _colonToStop(text) {
        let out = '';
        for (let i = 0; i < text.length; i++) {
            if (text[i] === ':' && i > 0 && i + 1 < text.length
                && /\d/.test(text[i - 1]) && /\d/.test(text[i + 1])) {
                out += ':';                      // 12:30, 1:2, host:8000 - keep
            } else {
                out += (text[i] === ':') ? '.' : text[i];
            }
        }
        return out;
    }

    function _speakablePunct(text) {
        if (!text) return '';
        let t = text.replace(/\u2028|\u2029/g, '\n').replace(/:\/\//g, ' ');
        t = _colonToStop(t);
        for (const [pat, rep] of PUNCT_MAP) t = t.split(pat).join(rep);
        t = t.replace(NOISE_RE, ' ');
        t = t.replace(/[ \t]{2,}/g, ' ');
        return t.replace(/ +([,.;!?)\]"'])/g, '$1');   // 'bug .' -> 'bug.'
    }

    /** Characters that already close a sentence, and the ones that mean "this line
        is still the same sentence" (a wrapped line, a list lead-in, an open
        bracket) - a period there would cut one sentence in half. Closing
        quotes/brackets are skipped to reach the real last character, so
        'He said stop."' counts as finished instead of getting a second period. */
    const SENT_END = '.!?';
    const CONT_END = ',:;([{\u201c\u2018';
    const CLOSERS = '"\'\u201d\u2019)]}';

    function _needsPeriod(line) {
        let s = line.replace(/\s+$/, '');
        while (s && CLOSERS.indexOf(s[s.length - 1]) >= 0) s = s.slice(0, -1);
        if (!s) return false;
        // Markup-only lines (``` fences, |---| rules, a lone '-' or '#') carry no
        // words to speak - a period there is pure noise.
        if (!/[A-Za-z\u00C0-\u024F\u0400-\u04FF0-9]/.test(s)) return false;
        const last = s[s.length - 1];
        return SENT_END.indexOf(last) < 0 && last !== '\u2026' && CONT_END.indexOf(last) < 0;
    }

    /** Give a sentence a period when it has no terminator at all. */
    function _terminate(sentence) {
        const s = sentence.replace(/\s+$/, '');
        return (s && _needsPeriod(s)) ? s + '.' : s;
    }

    /** Put a period at the end of every line that has no terminator of its own.
        An answer is laid out in LINES (headings, bullets, table rows, numbered
        steps) and most end bare: "- Fix the bug", "## What I did". The splitter
        can only cut on . ! ?, so a bare line end is invisible to it and the line
        glues itself onto the NEXT, totally separate sentence - one chunk, no
        pause, two thoughts read as one. Terminating each line makes every line
        end a real sentence boundary. Mirror of terminate_lines() in
        app/addons/tts/supertonic/text_utils.py (the server applies it too, so a
        direct /api/addons/speech call gets the same behaviour). */
    function _terminateLines(text) {
        return text.split('\n')
            .map(line => {
                const s = line.replace(/\s+$/, '');
                return (s && _needsPeriod(s)) ? s + '.' : s;
            })
            .join('\n');
    }

    /** Cut every chunk to MAX_CHUNK chars at a word boundary (a hard cut when the
        range holds no space). Keeps each request inside the model's safe size.
        A cut piece ends mid-sentence, so it gets a period too - every chunk the
        model receives is a finished sentence and never runs on into the next. */
    function _capChunks(chunks) {
        const capped = [];
        for (const c of chunks) {
            let rest = c;
            while (rest.length > MAX_CHUNK) {
                let cut = rest.lastIndexOf(' ', MAX_CHUNK);
                if (cut < MAX_CHUNK / 2) cut = MAX_CHUNK;   // no usable space: cut hard
                const piece = rest.slice(0, cut).trim();
                if (piece) capped.push(_terminate(piece));
                rest = rest.slice(cut).trim();
            }
            if (rest) capped.push(_terminate(rest));
        }
        return capped;
    }

    /** The answer's language, from the model's [LANG:xx] tag (the system prompt
        makes every final answer open with it). This is the AUTHORITATIVE source:
        the TTS is forced to that language instead of guessing. '' when the model
        omitted the tag - only then does the diacritic fallback below apply. */
    function _extractLangTag(text) {
        // The tag sits right below the "Agentic AI: TASK DONE" marker, so it is
        // within the first ~100 chars (not necessarily at position 0).
        const m = /\[LANG:\s*([a-z]{2})\]/i.exec((text || '').slice(0, 100));
        return m ? m[1].toLowerCase() : '';
    }

    /** Legacy fallback (kept ONLY for answers with no [LANG:xx] tag): mirror of
        the server fingerprint (app/addons/tts/supertonic/text_utils
        detect_language): RO diacritics -> 'ro', ß/umlauts -> 'de', Cyrillic -> 'ru',
        else '' (the server decides, and it falls back to English). Detected ONCE on
        the WHOLE answer and passed to every sentence: a German sentence without
        umlauts would be detected as English on its own and get the wrong voice. */
    function _detectAnswerLang(text) {
        if (/[ăâîșțĂÂÎȘȚ]/.test(text)) return 'ro';
        if (/[ßäöüÄÖÜ]/.test(text)) return 'de';
        if (/[а-яА-ЯёЁ]/.test(text)) return 'ru';
        return '';
    }

    /** One sentence -> an object URL. Aborts after FETCH_TIMEOUT_MS: a request that
        never settles would otherwise block the serialized speak queue FOREVER
        (only a page reload recovers - the "speaking stopped for good" bug). The
        controller is also tracked in activeCtls so _stopPlayback() can cancel the
        requests of a superseded answer instead of letting them hold the queue. */
    async function _fetchSpeech(sentence, lang) {
        let url = '/api/addons/speech?text=' + encodeURIComponent(sentence);
        if (lang) url += '&lang=' + lang;
        const ctl = new AbortController();
        activeCtls.add(ctl);
        const timer = setTimeout(() => ctl.abort(), FETCH_TIMEOUT_MS);
        try {
            const r = await fetch(url, { signal: ctl.signal });
            if (!r.ok) {
                // Read the FastAPI detail BEFORE the body is discarded, and never let
                // a non-JSON body turn into "Cannot read properties of undefined".
                let detail = '';
                try { detail = (await r.json()).detail || ''; } catch (e) {}
                throw new Error(detail || ('HTTP ' + r.status));
            }
            const buf = await r.arrayBuffer();
            return URL.createObjectURL(new Blob([buf], { type: 'audio/wav' }));
        } catch (e) {
            if (e.name === 'AbortError') throw new Error('TTS timeout (' + (FETCH_TIMEOUT_MS / 1000) + ' s)');
            throw e;
        } finally {
            clearTimeout(timer);
            activeCtls.delete(ctl);
        }
    }

    /** Queue one answer for playback. It is split into sentences and spoken one
        after another; while sentence N is playing, sentence N+1 is ALREADY being
        synthesized (prefetched), so there is no silence between sentences.
        A new answer stops the current one immediately. A sentence whose request
        fails (model 500 / 20 s timeout) is SKIPPED - the rest still plays. */
    function speak(text) {
        const sentences = _splitSentences(text);
        if (!sentences.length) return;
        // The model's [LANG:xx] tag decides; the diacritic fingerprint is only
        // the fallback for an answer that arrived without a tag.
        const lang = _extractLangTag(text) || _detectAnswerLang(text);
        const seq = ++speakSeq;
        _stopPlayback();   // stop the currently playing answer now (also wakes its loop)
        speakQueue = speakQueue.then(async () => {
            pending = null;      // a leftover slot belongs to a dead generation
            let failed = 0;    // notify only once per answer, but keep going
            for (let i = 0; i < sentences.length; i++) {
                if (seq !== speakSeq) return;              // superseded by a newer answer
                let url;
                try {
                    // The prefetched clip is usable only when the slot holds THIS index;
                    // a slow prefetch for another sentence is never consumed here.
                    if (pending && pending.idx === i) {
                        try {
                            url = await pending.promise;
                            if (seq === speakSeq) {
                                pending.claimed = true;   // the .then() must not revoke this clip
                                pending = null;
                            }
                        } catch (e) {
                            // A failed PREFETCH is no reason to skip the sentence -
                            // fetch it now, like a sentence that had no prefetch at all.
                            url = await _fetchSpeech(sentences[i], lang);
                        }
                    } else {
                        url = await _fetchSpeech(sentences[i], lang);
                    }
                } catch (e) {
                    if (seq !== speakSeq || !spkOn) return;   // superseded, or the user stopped
                    // ONE bad sentence (model 500 on an oversized chunk, or the
                    // 20 s timeout) must not drop the rest of the answer: report
                    // it once and skip to the next sentence.
                    if (failed++ === 0) showNotification('Speech failed: ' + e.message + ' (Settings > Addons > TTS)', 'error');
                    continue;
                }
                if (seq !== speakSeq || !spkOn) {
                    // A newer answer arrived (or the user stopped) while this clip was
                    // being fetched: drop it instead of playing a stale/unwanted sentence.
                    URL.revokeObjectURL(url);
                    return;
                }
                // Prepare the next sentence while this one is still playing.
                if (i + 1 < sentences.length && !(pending && pending.idx === i + 1)) {
                    // A stale slot (its sentence was skipped after a failed fetch) can
                    // never be consumed again - free its blob instead of leaking it.
                    const stale = pending;
                    if (stale && stale.url) URL.revokeObjectURL(stale.url);
                    const slot = { idx: i + 1, url: '', claimed: false,
                                   promise: _fetchSpeech(sentences[i + 1], lang) };
                    pending = slot;
                    slot.promise.then(u => {
                        slot.url = u;
                        // Superseded, stopped, or the slot was taken over: nothing will
                        // consume this clip, so free its blob here instead of leaking it.
                        if (seq !== speakSeq || !spkOn || pending !== slot || slot.claimed) {
                            URL.revokeObjectURL(u);
                        }
                    }).catch(() => {
                        // Failed prefetch: clear the slot so that sentence is simply
                        // fetched again on demand by its own iteration.
                        if (pending === slot) pending = null;
                    });
                }
                try {
                    const a = _audioEl();
                    try { if (devSpk && a.setSinkId) await a.setSinkId(devSpk); } catch (e) {}
                    a.src = url;
                    // play() can also never settle (device busy / suspended autoplay
                    // context), so it gets its own bounded wait like the others. The
                    // swallow keeps a late rejection (interrupted by the next answer)
                    // from becoming an unhandled promise rejection in the console.
                    const started = a.play();
                    started.catch(() => {});
                    let startWatch = null;
                    try {
                        await Promise.race([
                            started,
                            new Promise((_, rej) => {
                                startWatch = setTimeout(
                                    () => rej(new Error('playback did not start')), PLAY_START_MS);
                            }),
                        ]);
                    } finally {
                        if (startWatch) clearTimeout(startWatch);
                    }
                    await new Promise(res => {
                        const wd = setTimeout(res, PLAY_TIMEOUT_MS);   // a lost ended/error must not hang the queue
                        const done = () => { clearTimeout(wd); res(); };
                        a.onended = done;
                        a.onerror = done;
                        playWaiter = done;                       // _stopPlayback() can wake us
                    });
                    playWaiter = null;
                    if (seq === speakSeq) setTimeout(() => URL.revokeObjectURL(url), 5000);
                    else URL.revokeObjectURL(url);
                } catch (e) {
                    playWaiter = null;
                    URL.revokeObjectURL(url);
                    if (seq !== speakSeq) return;
                    if (failed++ === 0) showNotification('Speech failed: ' + e.message + ' (Settings > Addons > TTS)', 'error');
                }
            }
        }).catch(() => {});
    }

    // ===== STREAMING SPEECH (2026-12-12) =========================================
    // Speak the final answer AS IT STREAMS, instead of waiting for the whole turn.
    // The "Agentic AI: TASK DONE" marker OPENS the final answer, so the first
    // streamed chunk already says "this is the answer - start talking".
    //
    // (2026-12-29) JITTER BUFFER: the speaker no longer starts on the very first
    // sentence. Playback opens once STREAM_BUFFER_SENTENCES sentences are
    // synthesized, and the prefetch keeps refilling that depth until the LAST
    // sentence has been spoken - the same look-ahead the turn-end speak() path
    // always had, now maintained continuously instead of only once. A trailing
    // partial sentence is held back and flushed at turn end. Falls back to
    // speak() when the stream never engaged.

    /** Strip the completion marker + [LANG:xx] tag from the START of a streamed
        answer (they arrive as the answer's header). */
    function _stripStreamMeta(text) {
        return (text || '')
            .replace(/Agentic AI:\s*TASK DONE/gi, '')
            .replace(/\[LANG:\s*[a-z]{2}\]/i, '')
            .replace(/^\s+/, '');
    }

    /** Index just past the last sentence terminator (. ! ?) that is followed by
        whitespace or end-of-text; -1 when the buffer holds no complete sentence. */
    function _lastSentenceEnd(text) {
        let idx = -1;
        for (let i = 0; i < text.length; i++) {
            const c = text[i];
            if (c === '.' || c === '!' || c === '?') {
                const n = text[i + 1];
                if (n === undefined || /\s/.test(n)) idx = i + 1;
            }
        }
        return idx;
    }

    /** Store a synthesized clip and wake whoever is waiting on that index.
        url === null means the synthesis failed - the player skips that sentence. */
    function _streamReady(s, idx, url) {
        s.ready.set(idx, url);
        const waiters = s.waiters.get(idx);
        if (waiters) {
            s.waiters.delete(idx);
            for (const w of waiters) w(url);
        }
    }

    /** Resolve with the clip for idx once it is synthesized (a blob URL, or null for
        a failed sentence). null is also the answer when the stream is dropped, so a
        play loop can never hang on a clip that will never arrive. */
    function _streamWaitFor(s, idx) {
        if (s.ready.has(idx)) return Promise.resolve(s.ready.get(idx));
        return new Promise(res => {
            if (!s.waiters.has(idx)) s.waiters.set(idx, []);
            s.waiters.get(idx).push(res);
        });
    }

    /** Release every pending clip wait. Called whenever the stream is dropped
        (reset, new turn, speaker off) so no loop stays parked on a dead stream. */
    function _streamWakeAll(s) {
        if (!s || !s.waiters) return;
        for (const list of s.waiters.values()) for (const w of list) w(null);
        s.waiters.clear();
    }

    /** May the player open its mouth on sentence playIdx? The jitter buffer holds
        the first words until STREAM_BUFFER_SENTENCES sentences are queued; once the
        answer is being spoken the loop never re-gates (a hole in the middle of an
        answer is worse than a short lead). A model that goes quiet before filling
        the buffer is not waited on forever - the first sentence starts anyway. */
    function _streamCanPlay(s) {
        if (s.playIdx >= s.sentences.length) return false;    // nothing left to speak yet
        if (s.playIdx > 0 || s.done) return true;             // already talking / answer ended
        if (s.sentences.length >= STREAM_BUFFER_SENTENCES) return true;
        return (Date.now() - s.lastSentenceAt) >= STREAM_START_GRACE_MS;
    }

    /** Keep STREAM_BUFFER_SENTENCES sentences synthesized ahead of the speaker.
        Re-entrant by design: every completion and every new sentence calls it
        again, so the buffer is refilled continuously from the first sentence to
        the last one instead of only for the first batch. A failed request stores
        null so the player skips that sentence without stalling the rest. */
    function _pumpStreamPrefetch() {
        if (!stream || !stream.active || !spkOn) return;
        const s = stream;
        while (s.fetchIdx < s.sentences.length
               && s.fetchIdx - s.playIdx < STREAM_BUFFER_SENTENCES) {
            const idx = s.fetchIdx++;
            const gen = s.seq;
            _fetchSpeech(s.sentences[idx], s.lang).then(url => {
                if (stream !== s || s.seq !== gen || !spkOn) {
                    if (url) URL.revokeObjectURL(url);
                    return;
                }
                _streamReady(s, idx, url);
                _pumpStreamPrefetch();
                _pumpStreamPlay();
            }).catch(() => {
                if (stream !== s || s.seq !== gen || !spkOn) return;
                _streamReady(s, idx, null);      // failed sentence - skipped at play time
                _pumpStreamPrefetch();
                _pumpStreamPlay();
            });
        }
    }

    /** Speak the buffered sentences, in order, on one serialized chain.
        The clip for the next index is AWAITED instead of the loop bailing out and
        being restarted by a later event: a restart costs a full re-entry and was
        the per-sentence stutter. `playing` is always cleared in `finally` and the
        chain keeps a .catch(), so one bad clip can never freeze the speaker. */
    function _pumpStreamPlay() {
        if (!stream || !stream.active || !spkOn) return;
        const s = stream;
        if (s.playing) return;
        s.playing = true;
        s.playChain = s.playChain.then(async () => {
            try {
                while (stream === s && s.seq === speakSeq && spkOn) {
                    if (!_streamCanPlay(s)) break;      // buffer too shallow - wait for more text
                    const url = await _streamWaitFor(s, s.playIdx);
                    if (stream !== s || s.seq !== speakSeq || !spkOn) return;
                    s.ready.delete(s.playIdx);
                    s.playIdx++;
                    _pumpStreamPrefetch();               // window moved - refill at once
                    if (!url) continue;                  // failed sentence - skip it
                    const ok = await _playStreamClip(url, s.seq);
                    if (!ok) return;                     // superseded / stopped
                }
            } catch (e) {
                if (stream === s && s.seq === speakSeq && spkOn) {
                    showNotification('Speech failed: ' + e.message + ' (Settings > Addons > TTS)', 'error');
                }
            } finally {
                s.playing = false;
                // Text may have landed while we were deciding to stop.
                if (stream === s && s.seq === speakSeq && spkOn && _streamCanPlay(s)) {
                    _pumpStreamPlay();
                }
            }
        }).catch(() => { s.playing = false; });
    }

    /** Play one synthesized clip; resolves false when superseded/stopped. */
    async function _playStreamClip(url, seq) {
        try {
            const a = _audioEl();
            try { if (devSpk && a.setSinkId) await a.setSinkId(devSpk); } catch (e) {}
            a.src = url;
            const started = a.play();
            started.catch(() => {});
            let startWatch = null;
            try {
                await Promise.race([
                    started,
                    new Promise((_, rej) => { startWatch = setTimeout(() => rej(new Error('playback did not start')), PLAY_START_MS); }),
                ]);
            } finally {
                if (startWatch) clearTimeout(startWatch);
            }
            await new Promise(res => {
                const wd = setTimeout(res, PLAY_TIMEOUT_MS);
                const done = () => { clearTimeout(wd); res(); };
                a.onended = done;
                a.onerror = done;
                playWaiter = done;
            });
            playWaiter = null;
            if (seq === speakSeq) setTimeout(() => URL.revokeObjectURL(url), 5000);
            else URL.revokeObjectURL(url);
            return true;
        } catch (e) {
            playWaiter = null;
            URL.revokeObjectURL(url);
            if (seq === speakSeq && spkOn) showNotification('Speech failed: ' + e.message + ' (Settings > Addons > TTS)', 'error');
            return seq === speakSeq;
        }
    }

    /** Move every complete sentence of the stream buffer into the speak queue; keep
        the trailing partial (no terminator yet) for the next chunk / turn end. */
    function _feedStream() {
        if (!stream || !stream.active) return;
        const end = _lastSentenceEnd(stream.buf);
        let stable = stream.buf;
        let rest = '';
        if (end >= 0) {
            stable = stream.buf.slice(0, end);
            rest = stream.buf.slice(end);
        } else if (stream.buf.length < MAX_CHUNK) {
            return;   // no complete sentence yet - wait for more text
        }
        stream.buf = rest;
        const sentences = _splitSentences(stable);
        if (!sentences.length) return;
        for (const s of sentences) stream.sentences.push(s);
        stream.lastSentenceAt = Date.now();
        _pumpStreamPrefetch();
        _pumpStreamPlay();
    }

    /** Live answer chunk. isAgentic=true means intermediate loop text must be
        ignored until the marker is seen; false (normal turn) speaks immediately. */
    function onStreamChunk(convId, text, isAgentic) {
        if (!spkOn || !text) return;
        if (typeof COOLEMS === 'undefined') return;
        if (convId && COOLEMS.currentConversation && convId !== COOLEMS.currentConversation) return;
        if (!stream || stream.convId !== convId || stream.done) {
            _streamWakeAll(stream);      // the previous stream is dead - release its waits
            const seq = ++speakSeq;
            _stopPlayback();
            stream = { convId, buf: '', lang: '', active: false, agentic: !!isAgentic, seq,
                       sentences: [], ready: new Map(), waiters: new Map(),
                       fetchIdx: 0, playIdx: 0, playing: false, playChain: Promise.resolve(),
                       lastSentenceAt: Date.now(), done: false };
        } else if (isAgentic !== undefined) {
            stream.agentic = !!isAgentic;
        }
        stream.buf += text;
        if (!stream.active) {
            if (stream.agentic) {
                // The marker may be split across chunks, so test the accumulated header.
                if (!/Agentic AI:\s*TASK DONE/i.test(stream.buf.slice(0, 80))) return;
            }
            stream.active = true;
            stream.lang = _extractLangTag(stream.buf);
            stream.buf = _stripStreamMeta(stream.buf);
            stream.lastSentenceAt = Date.now();
        }
        _feedStream();
    }

    /** A tool call began (or a new turn started): any buffered text was
        intermediate loop text, not the final answer - drop it so the marker is
        detected on a fresh buffer. */
    function onStreamReset(convId) {
        if (!stream || stream.convId !== convId) return;
        _streamWakeAll(stream);
        _stopPlayback();
        ++speakSeq;
        stream = null;
    }


    // ===== TURN HOOKS (called from websocket.js) ================================

    /** done / cycle_end: if the speaker is on and this turn delivered a final
        answer, speak it. The presence of the final text IS the answer check.
        (2026-12-28) the old "no tool calls at all" rule was removed - with the
        speaker ON the user must hear the AI's last response, whether or not the
        turn ran tools. */
    function onTurnDone(convId, finalText) {
        if (!spkOn) return;
        if (typeof COOLEMS === 'undefined') return;
        if (convId && COOLEMS.currentConversation && convId !== COOLEMS.currentConversation) return;
        // Flush any trailing partial sentence the stream held back, then mark the stream
        // done so the next turn's onStreamChunk starts a fresh buffer. The stream object
        // stays alive until then so the prefetch/play pumps can finish the tail.
        if (stream && stream.convId === convId && stream.active) {
            const s = stream;
            // The stream usually catches the tag in the header, but re-derive from the
            // full final text as a fallback (a tiny first chunk may have split the tag).
            s.lang = s.lang || _extractLangTag(finalText) || _detectAnswerLang(finalText);
            const rest = (s.buf || '').trim();
            s.buf = '';
            s.done = true;
            if (rest && /[A-Za-z\u00C0-\u024F\u0400-\u04FF0-9]/.test(rest)) {
                for (const chunk of _splitSentences(rest)) s.sentences.push(chunk);
                s.lastSentenceAt = Date.now();
            }
            // `done` releases the jitter buffer: a tail shorter than
            // STREAM_BUFFER_SENTENCES is spoken instead of waiting for text that
            // will never arrive.
            _pumpStreamPrefetch();
            _pumpStreamPlay();
            return;
        }
        _streamWakeAll(stream);
        stream = null;
        const clean = (finalText || '').trim();
        if (!clean) return;
        speak(clean);
    }

    // ===== INIT =================================================================

    function init() {
        micBtn = document.getElementById('micToggle');
        micLabel = document.getElementById('micLabel');
        spkBtn = document.getElementById('spkToggle');
        if (micBtn) micBtn.addEventListener('click', toggleMic);
        if (spkBtn) spkBtn.addEventListener('click', toggleSpeaker);
        _paintMic(); _paintSpk();
        refreshTtsState();
        window.addEventListener('beforeunload', _stopPlayback);
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();

    return { onTurnDone, onStreamChunk, onStreamReset, refreshTtsState };
})();

window.VoiceUI = VoiceUI;
