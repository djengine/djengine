# Vocal chain for the remix: high-pass, de-mud, presence, compression, gain to a target loudness, limiter.
# Keeps length and alignment (checked: 0 samples of lag against the raw stem).
# A target of -23.5 dBFS RMS over the sung parts put the vocal 3-7 dB over the band; the listener asked
# for it further forward, so it is 3 dB hotter. A target rather than a fixed gain, since a time-stretched
# stem comes out ~2 dB quieter.
# Usage: python3 process_vocal.py <raw vocal wav> <out wav>
import sys
import numpy as np
import soundfile as sf
from pedalboard import Pedalboard, HighpassFilter, PeakFilter, HighShelfFilter, Compressor, Limiter

TARGET_RMS_DB = -20.5


def rms(a):
    return 20 * np.log10(np.sqrt(np.mean(a[np.abs(a).max(1) > 1e-4] ** 2)) + 1e-12)


x, sr = sf.read(sys.argv[1], dtype="float32", always_2d=True)
shaped = Pedalboard([
    HighpassFilter(cutoff_frequency_hz=110),
    PeakFilter(cutoff_frequency_hz=300, gain_db=-2.5, q=1.0),
    PeakFilter(cutoff_frequency_hz=3200, gain_db=2.5, q=0.9),
    HighShelfFilter(cutoff_frequency_hz=10000, gain_db=2.0),
    Compressor(threshold_db=-24, ratio=4, attack_ms=5, release_ms=120),
])(x.T, sr).T
gain = TARGET_RMS_DB - rms(shaped)
for _ in range(3):  # the limiter shaves a little off, so settle the gain in a few passes
    y = Limiter(threshold_db=-1.5, release_ms=80)((shaped * 10 ** (gain / 20)).T, sr).T
    gain += TARGET_RMS_DB - rms(y)
print("rms before %.1f dB after %.1f dB, peak after %.3f" % (rms(x), rms(y), np.abs(y).max()))
sf.write(sys.argv[2], y, sr, subtype="PCM_24")
