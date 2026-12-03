"""Plays a 48 kHz 16-bit wav file into a Wasla call as the bot's audio track (aiortc 1.15 API)."""
import wave, time, fractions, numpy as np, av
from aiortc.mediastreams import AudioStreamTrack, MediaStreamError, AUDIO_PTIME

SR = 48000
SAMPLES = int(AUDIO_PTIME * SR)  # 960 samples = 20 ms

class VoiceTrack(AudioStreamTrack):
    def __init__(self, path, loop=False):
        super().__init__()
        w = wave.open(path, 'rb')
        sr, ch, n = w.getframerate(), w.getnchannels(), w.getnframes()
        if sr != SR: raise ValueError('need 48000 Hz, got %d' % sr)
        d = np.frombuffer(w.readframes(n), dtype=np.int16)
        if ch == 1: d = np.stack([d, d], axis=1).reshape(-1)
        elif ch != 2: raise ValueError('need 1 or 2 channels')
        self.data = d; self.total = len(d) // 2; self.pos = 0
        self.loop = loop; self.ended = False
    async def recv(self):
        if self.readyState != 'live': raise MediaStreamError
        if hasattr(self, '_timestamp'):
            self._timestamp += SAMPLES
            wait = self._start + (self._timestamp / SR) - time.time()
            await asyncio_sleep(wait)
        else:
            self._start = time.time(); self._timestamp = 0
        chunk = None
        if self.pos < self.total:
            end = min(self.pos + SAMPLES, self.total)
            chunk = self.data[self.pos * 2:end * 2]; self.pos = end
            if len(chunk) < SAMPLES * 2:
                chunk = np.concatenate([chunk, np.zeros(SAMPLES * 2 - len(chunk), np.int16)])
        elif self.loop:
            self.pos = 0
            chunk = self.data[:SAMPLES * 2]
            if len(chunk) < SAMPLES * 2:
                chunk = np.concatenate([chunk, np.zeros(SAMPLES * 2 - len(chunk), np.int16)])
        else:
            self.ended = True
            chunk = np.zeros(SAMPLES * 2, np.int16)
        f = av.AudioFrame.from_ndarray(chunk.reshape(1, -1), format='s16', layout='stereo')
        f.sample_rate = SR; f.pts = self._timestamp; f.time_base = fractions.Fraction(1, SR)
        return f

import asyncio
async def asyncio_sleep(w):
    if w > 0: await asyncio.sleep(w)
