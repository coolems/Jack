"""Bounded, read-only Romanian duplex window ZIP format (no extraction)."""
import io
import json
import wave
import zipfile

FRAME = 3200
RATE = 24000


class Windows:
    def __init__(self, path):
        self.archive = zipfile.ZipFile(path)
        try:
            self.rows = [json.loads(line) for line in self.read('windows.jsonl', 16 << 20).decode('utf-8').splitlines() if line.strip()]
            if not self.rows:
                raise ValueError('Empty windows.jsonl')
            if len(set(self.archive.namelist())) != len(self.archive.namelist()):
                raise ValueError('Duplicate ZIP member')
        except Exception:
            self.close()
            raise

    def close(self):
        self.archive.close()

    def read(self, name, limit):
        info = self.archive.getinfo(name)
        if not 0 < info.file_size <= limit:
            raise ValueError(f'Invalid size for {name}')
        return self.archive.read(info)

    def window(self, index):
        row = self.rows[index]
        with wave.open(io.BytesIO(self.read(row['wav'], 4 << 20))) as wav:
            if (wav.getnchannels(), wav.getframerate(), wav.getsampwidth()) != (2, RATE, 2):
                raise ValueError('Expected stereo PCM16 WAV at 24000 Hz: user left, assistant right')
            length = wav.getnframes()
            if length % FRAME or not 2 <= length // FRAME <= 224:
                raise ValueError('Use 2..224 whole frames of 3200 samples per window')
            pcm = wav.readframes(length)
            if len(pcm) != length * 4:
                raise ValueError('Truncated WAV')
        return pcm, length // FRAME, row['turns']


def text_grid(frames, turns, tokenizer, pad, eop):
    """Place EOP before each assistant utterance and its text within its interval."""
    grid = [pad] * frames
    end = 0
    for turn in turns:
        a, b = turn['start'], turn['end']
        if not (type(a) is type(b) is int and end <= a < b <= frames and turn['text'].strip()):
            raise ValueError('Invalid assistant turn: start/end are ordered frame offsets')
        ids = tokenizer.encode(turn['text'], add_special_tokens=False).ids
        if not ids or len(ids) >= b - a or pad in ids or eop in ids:
            raise ValueError('Assistant transcript does not fit its frame interval; review alignment')
        grid[a] = eop
        for i, token in enumerate(ids):
            grid[a + 1 + i * (b - a - 1) // len(ids)] = token
        end = b
    return grid
