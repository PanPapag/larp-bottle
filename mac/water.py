"""Makes water.wav: three drops falling into water. A drop's "bloop" is a bubble ringing at a rising pitch."""

import math
import struct
import wave

RATE = 44100
DROPS = ((0.00, 620, 0.75), (0.17, 880, 0.5), (0.40, 520, 1.0))  # start in s, pitch in Hz, loudness

out = [0.0] * int(RATE * 1.1)
for start, pitch, loud in DROPS:
    for echo, soft in ((0, 1), (0.09, 0.22), (0.19, 0.09)):
        phase, first = 0.0, int((start + echo) * RATE)
        for n in range(min(int(0.3 * RATE), len(out) - first)):
            t = n / RATE
            phase += 2 * math.pi * pitch * (1 + 5 * t) / RATE
            out[first + n] += loud * soft * min(1, t / 0.004) * math.exp(-t * 17) * math.sin(phase)
peak = max(map(abs, out))
fade = int(0.05 * RATE)
out = [x * min(1, (len(out) - i) / fade) for i, x in enumerate(out)]
with wave.open("water.wav", "wb") as f:
    f.setparams((1, 2, RATE, 0, "NONE", ""))
    f.writeframes(b"".join(struct.pack("<h", round(x / peak * 0.6 * 32767)) for x in out))
