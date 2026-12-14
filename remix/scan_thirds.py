#!/usr/bin/env python3
"""Find the half bars where the singer's main note is the other third of the remix chord.

Usage: scan_thirds.py analysis.json vocals.wav
analysis.json is the song analysis mucize_afro_arrangement.py reads; vocals.wav is the separated vocal
at the song's own timing. Prints (song bar, half) pairs where the vocal spends at least 12% of its voiced
frames on the third the chord does not have (D over Bbm, Cb over Ab, ...) and more than on the chord's
own third. The remix keys, guitar and pad drop that third there (OPEN_THIRDS in the arrangement).
"""
import json
import sys

import librosa
import numpy as np
import soundfile as sf

MIN_SHARE = 0.12


def main(analysis_path, vocal_path):
    a = json.load(open(analysis_path))
    beats, downs, chords = a["beats"], a["downbeats"], a["chords"]
    y, sr = sf.read(vocal_path, dtype="float32", always_2d=True)
    y = librosa.resample(y.mean(1), orig_sr=sr, target_sr=16000)
    f0, voiced, _ = librosa.pyin(y, fmin=150, fmax=900, sr=16000, frame_length=1024, hop_length=160)
    t = np.arange(len(f0)) * 160 / 16000
    beat = beats[1] - beats[0]
    found = []
    for k in range(len(downs)):
        b0 = beats[downs[k]]
        b1 = beats[downs[k + 1]] if k + 1 < len(downs) else b0 + 4 * beat
        for half in (0, 1):
            lo, hi = b0 + (b1 - b0) * half / 2, b0 + (b1 - b0) * (half + 1) / 2
            m = (t >= lo) & (t < hi) & voiced
            if not m.any():
                continue
            pcs = np.round(librosa.hz_to_midi(f0[m])).astype(int) % 12
            share = np.bincount(pcs, minlength=12) / m.sum() * min(1.0, m.sum() / 40)
            root, qual = chords[2 * k + half]
            own, other = ((root + 3) % 12, (root + 4) % 12) if qual == "m" else ((root + 4) % 12, (root + 3) % 12)
            if share[other] >= MIN_SHARE and share[other] >= share[own]:
                found.append((k, half))
                print(f"bar {k}.{half}: chord root {root % 12} {qual or 'maj'}, vocal on other third {share[other]:.2f}, "
                      f"on chord third {share[own]:.2f}")
    print("OPEN_THIRDS =", found)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
