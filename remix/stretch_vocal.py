# Time-stretch the padded, aligned vocal for a new remix tempo, keeping pitch (Rubber Band via pedalboard).
# Uses Rubber Band's R2 engine (high_quality=False): on a click train its time map is exact apart from a
# constant latency, which is measured here and trimmed. The R3 engine (high_quality=True) drifted 18 ms
# per minute at 1.2406x and stayed ~50 ms off even with a calibrated factor, so it would lose sync.
# Usage: python3 stretch_vocal.py <aligned raw vocal wav> <VOCAL_SPEED from the generator> <out wav>
import sys
import numpy as np
import soundfile as sf
import librosa
from pedalboard import time_stretch

src, speed, out = sys.argv[1], float(sys.argv[2]), sys.argv[3]
x, sr = sf.read(src, dtype="float32", always_2d=True)
OPTS = dict(stretch_factor=speed, high_quality=False, preserve_formants=True)

# latency of the stretcher, from clicks every 0.5 s over 60 s
clicks = np.zeros((2, 60 * sr), np.float32)
pos = np.arange(sr, 58 * sr, sr // 2)
for p in pos:
    clicks[:, p:p + 48] = np.hanning(48)
cy = np.abs(time_stretch(clicks, sr, **OPTS)[0])
offs = []
for p in pos:
    e = int(round(p / speed))
    offs.append(e - 2400 + np.argmax(cy[e - 2400:e + 2400]) - p / speed)
offs = np.array(offs)
latency = int(round(np.median(offs)))
print("stretcher latency %d samples (spread %.1f..%.1f)" % (latency, offs.min(), offs.max()))

y = time_stretch(x.T, sr, **OPTS).T[latency:]
print("length %.3fs (ideal %.3fs)" % (len(y) / sr, len(x) / sr / speed))

# check against the ideal timeline: onset envelope of the result vs the original squeezed in time
HOP = 128
eo = librosa.onset.onset_strength(y=x.mean(1), sr=sr, hop_length=HOP)
es = librosa.onset.onset_strength(y=y.mean(1), sr=sr, hop_length=HOP)
ref = np.interp(np.arange(len(es)) * HOP / sr, np.arange(len(eo)) * HOP / sr / speed, eo)
lags = []
for start in range(40, int(len(y) / sr) - 15, 20):
    a = es[int(start * sr / HOP):int((start + 10) * sr / HOP)]
    b = ref[int(start * sr / HOP):int((start + 10) * sr / HOP)]
    c = [np.dot(a[60:-60], b[60 + L:len(b) - 60 + L]) for L in range(-60, 61)]
    lags.append((np.argmax(c) - 60) * HOP / sr * 1000)
print("vocal lag vs ideal, ms per 20 s window:", " ".join("%.1f" % v for v in lags))
sf.write(out, y, sr, subtype="FLOAT")
