"""Makes water.wav: one drop falling into water. The "bloop" is a bubble ringing at a rising pitch."""

import math
import struct
import wave

RATE, SECONDS, PITCH = 44100, 0.35, 560

out, phase = [], 0.0
for n in range(int(RATE * SECONDS)):
    t = n / RATE
    phase += 2 * math.pi * PITCH * (1 + 5 * t) / RATE
    out.append(min(1, t / 0.004, (SECONDS - t) / 0.05) * math.exp(-t * 17) * math.sin(phase))
peak = max(map(abs, out))
with wave.open("water.wav", "wb") as f:
    f.setparams((1, 2, RATE, 0, "NONE", ""))
    f.writeframes(b"".join(struct.pack("<h", round(x / peak * 0.6 * 32767)) for x in out))
