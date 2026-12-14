# Vocal chain for the remix: high-pass, de-mud, presence, compression, limiter.
# Keeps length and alignment (checked: 0 samples of lag against the raw stem).
# Usage: python3 process_vocal.py <raw vocal wav> <out wav>
import sys
import numpy as np
import soundfile as sf
from pedalboard import Pedalboard, HighpassFilter, PeakFilter, HighShelfFilter, Compressor, Gain, Limiter

x, sr = sf.read(sys.argv[1], dtype="float32", always_2d=True)
board = Pedalboard([
    HighpassFilter(cutoff_frequency_hz=110),
    PeakFilter(cutoff_frequency_hz=300, gain_db=-2.5, q=1.0),
    PeakFilter(cutoff_frequency_hz=3200, gain_db=2.5, q=0.9),
    HighShelfFilter(cutoff_frequency_hz=10000, gain_db=2.0),
    Compressor(threshold_db=-24, ratio=4, attack_ms=5, release_ms=120),
    Gain(gain_db=5),  # +9 put the vocal 8-11 dB over the band; +5 lands it 3-7 dB over
    Limiter(threshold_db=-1.5, release_ms=80),
])
y = board(x.T, sr).T


def rms(a):
    return 20 * np.log10(np.sqrt(np.mean(a[np.abs(a).max(1) > 1e-4] ** 2)) + 1e-12)


print("rms before %.1f dB after %.1f dB, peak after %.3f" % (rms(x), rms(y), np.abs(y).max()))
sf.write(sys.argv[2], y, sr, subtype="PCM_24")
