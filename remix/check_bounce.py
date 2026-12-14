# Checks a Logic bounce of the remix against what it should contain:
#  - kick onsets against the kick notes of the MIDI (timing of the instrument tracks)
#  - lag and level of the vocal stem inside the mix (vocal sync and vocal-over-band balance)
#  - energy per 30 s in three bands (silent sections, hum or click after the end)
# Usage: python3 check_bounce.py <bounce> <aligned vocal wav> <arrangement mid>
import sys
import numpy as np
import soundfile as sf
import librosa
import mido

mix, sr = sf.read(sys.argv[1], always_2d=True)
mono = mix.mean(1)
voc, vsr = sf.read(sys.argv[2], always_2d=True)
voc = voc.mean(1)
assert sr == vsr
print("len mix %.2fs vocal %.2fs sr %d peak %.3f" % (len(mono) / sr, len(voc) / sr, sr, np.abs(mix).max()))

m = mido.MidiFile(sys.argv[3])
d = mido.MidiFile(type=1, ticks_per_beat=m.ticks_per_beat)
d.tracks += [m.tracks[0], m.tracks[1]]  # tempo map + drums
t = 0
kicks = []
for msg in d:
    t += msg.time
    if msg.type == "note_on" and msg.velocity and msg.note == 36:
        kicks.append(t)
kicks = np.array(kicks)
print("kicks", len(kicks), "first %.3f last %.3f" % (kicks[0], kicks[-1]))

S = np.abs(librosa.stft(mono, n_fft=2048, hop_length=128))
f = librosa.fft_frequencies(sr=sr, n_fft=2048)
env = np.maximum(0, np.diff(np.log1p(S[f < 150].sum(0) * 10), prepend=0))
times = librosa.frames_to_time(np.arange(len(env)), sr=sr, hop_length=128)
offs = []
for k in kicks:
    w = (times > k - 0.06) & (times < k + 0.06)
    if w.any():
        offs.append(times[w][np.argmax(env[w])] - k)
offs = np.array(offs) * 1000
print("kick onset offset ms: median %.1f  p10 %.1f  p90 %.1f"
      % (np.median(offs), np.percentile(offs, 10), np.percentile(offs, 90)))

for start in range(50, int(len(voc) / sr) - 8, 50):
    a = mono[int(start * sr):int((start + 8) * sr)]
    b = voc[int(start * sr):int((start + 8) * sr)]
    if np.abs(b).max() < 1e-3:
        print(start, "vocal silent")
        continue
    c = np.correlate(a[2400:-2400], b, "valid")
    lag = (np.argmax(c) - 2400) / sr * 1000
    g = np.dot(a, b) / np.dot(b, b)
    res = a - g * b
    print("t=%3ds vocal lag %.2f ms gain %.3f  vocal rms %.1f dB  inst rms %.1f dB"
          % (start, lag, g, 20 * np.log10(np.std(g * b) + 1e-9), 20 * np.log10(np.std(res) + 1e-9)))

print("RMS dB per 30s (full, <150Hz, >5kHz):")
for s in range(0, int(len(mono) / sr), 30):
    seg = S[:, (times >= s) & (times < s + 30)]
    full = 10 * np.log10((seg ** 2).mean() + 1e-12)
    lo = 10 * np.log10((seg[f < 150] ** 2).mean() + 1e-12)
    hi = 10 * np.log10((seg[f > 5000] ** 2).mean() + 1e-12)
    print("  %3d-%3ds  %6.1f %6.1f %6.1f" % (s, s + 30, full, lo, hi))
