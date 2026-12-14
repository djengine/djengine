#!/usr/bin/env python3
"""Mucize - Afro Pop remix: multi-track MIDI that follows the song's own chords, sections and tempo.

Usage: mucize_afro_arrangement.py analysis.json out.mid [target_bpm]
analysis.json holds smoothed beat times, downbeat beat-indices and one (root_pc, quality) per half bar.
Extended mix: negative song bars are a DJ intro, bars past the song an outro. MIDI bar 1 is the first
intro bar; the vocal must be padded by PREROLL_PAD seconds (printed) to line up.
With target_bpm the whole tempo map is scaled so the song's main tempo becomes target_bpm; the vocal must
then be time-stretched by VOCAL_SPEED (printed, >1 is faster) before padding.
"""
import json
import random
import sys

from midiutil import MIDIFile

random.seed(7)
S = 0.25
SWING = 0.035  # late off-16ths, in beats

# (first song bar, last song bar, layers)
SECTIONS = [
    (-16, -9, {"drums_light", "shaker"}),
    (-8, -1, {"drums", "bass", "pad"}),
    (0, 3, {"pad", "guitar", "shaker"}),
    (4, 10, {"pad", "guitar", "drums_light", "bass", "lead"}),
    (11, 11, {"pad", "shaker"}),
    (12, 22, {"drums_light", "bass", "keys", "guitar"}),
    (23, 32, {"drums_light", "bass", "keys", "guitar", "pad"}),
    (33, 33, {"pad"}),
    (34, 36, {"drums", "bass", "keys", "guitar", "pad"}),
    (37, 38, {"pad", "keys", "shaker", "bass"}),
    (39, 48, {"drums", "bass", "keys", "guitar", "pad", "lead_fill"}),
    (49, 49, {"drums_light", "bass", "keys"}),
    (50, 55, {"drums_light", "bass", "guitar", "pad", "lead"}),
    (56, 61, {"drums", "bass", "keys", "guitar", "pad", "lead"}),
    (62, 62, {"pad"}),
    (63, 67, {"drums_light", "bass", "keys", "guitar"}),
    (68, 72, {"drums_light", "bass", "keys", "guitar", "pad"}),
    (73, 73, {"pad"}),
    (74, 76, {"drums", "bass", "keys", "guitar", "pad"}),
    (77, 78, {"pad", "keys", "shaker", "bass"}),
    (79, 87, {"drums", "bass", "keys", "guitar", "pad", "lead_fill"}),
    (88, 89, {"drums_light", "bass", "keys", "pad"}),
    (90, 100, {"drums", "bass", "keys", "guitar", "pad", "lead_fill"}),
    (101, 108, {"drums", "bass", "keys", "guitar", "pad", "lead"}),
    (109, 116, {"drums", "bass", "guitar"}),
    (117, 124, {"drums_light", "shaker"}),
    (125, 126, {"pad", "guitar"}),
]
CHORUS_LOOP = 34  # song bar where the 8-bar chorus progression starts; reused outside the song
# (song bar, half) where the singer holds the third the chord does not have (D over Bbm, Cb over Ab, ...),
# from scan_thirds.py. Keys, guitar and pad drop the clashing chord tones there and keep root and fifth.
OPEN_THIRDS = {(1, 1), (2, 0), (2, 1), (12, 0), (27, 0), (33, 0), (33, 1), (34, 0), (36, 1), (42, 1), (44, 0),
               (67, 1), (68, 1), (70, 0), (73, 1), (74, 0), (76, 1), (84, 0), (87, 1)}

TRACKS = ["Afro Drums", "Afro Bass", "Keys (Rhodes)", "Highlife Guitar", "Marimba Lead", "Pad"]
DR, BA, KE, GU, LE, PA = range(6)
# Pad notes of Logic's "Deep Bass House" Drum Machine Designer kit (installed, has congas and shakers).
# Bongo has no pad in that kit, so the woodblock pad plays that part.
KICK, RIM, CLAP, CHH, OHH, CRASH, HICONGA, LOCONGA, SHAKER, BONGO = 36, 37, 39, 42, 46, 49, 45, 43, 54, 56
PENTA = [63, 66, 68, 70, 73, 75, 78]  # Eb minor pentatonic: no C/Cb/D, safe over the song's mixed chords


def shape(root, qual):
    if qual == "m":
        return [root, root + 3, root + 7, root + 10]
    if root % 12 == 10:  # Bb major (V): keep plain, its D clashes with added colour notes
        return [root, root + 4, root + 7, root + 12]
    return [root, root + 4, root + 7, root + 14]


def voice(pcs_template, prev, lo=55, hi=74):
    pcs = sorted({p % 12 for p in pcs_template})
    best = None
    for first in pcs:
        order = sorted(pcs, key=lambda p: (p - first) % 12)
        for start in range(lo, lo + 12):
            if start % 12 != order[0]:
                continue
            notes = [start]
            for pc in order[1:]:
                n = notes[-1] + 1
                while n % 12 != pc:
                    n += 1
                notes.append(n)
            if len(notes) < 4:
                notes.append(notes[0] + 12)
            if notes[-1] > hi:
                continue
            cost = sum(abs(a - b) for a, b in zip(notes, prev)) if prev else abs(notes[0] - 60)
            if best is None or cost < best[0]:
                best = (cost, notes)
    return best[1]


def open_voicing(v, root, qual):
    """Move every note a semitone from the missing third (the singer's note) to the nearest root or fifth."""
    sung = (root + 4) % 12 if qual == "m" else (root + 3) % 12
    keep = {root % 12, (root + 7) % 12}
    out = []
    for n in v:
        if (n - sung) % 12 in (1, 11):
            n = min((p for p in range(n - 6, n + 7) if p % 12 in keep), key=lambda p: (abs(p - n), p))
        if n not in out:  # a moved note can land on one already there: play it once
            out.append(n)
    return sorted(out)


def hum(v, spread=6):
    return max(1, min(127, v + random.randint(-spread, spread)))


def swing(i):
    return SWING if i % 2 else 0.0


def build(analysis, out_path, target_bpm=None):
    beats, downs, chords = analysis["beats"], analysis["downbeats"], analysis["chords"]
    nbars_song = len(downs)
    first_bar = min(a for a, _, _ in SECTIONS)
    last_bar = max(e for _, e, _ in SECTIONS)
    offset = -first_bar
    beat0 = (beats[downs[1]] - beats[downs[0]]) / 4
    scale = target_bpm * beat0 / 60 if target_bpm else 1.0  # every tempo is multiplied by this
    pad = (4 * offset * beat0 - beats[downs[0]]) / scale

    m = MIDIFile(len(TRACKS), file_format=1, adjust_origin=False)
    for t, name in enumerate(TRACKS):
        m.addTrackName(t, 0, name)
    m.addTimeSignature(0, 0, 4, 2, 24)
    # starting mix: (track, channel, volume CC7, pan CC10). Levels were set from a bounce check:
    # at the first values the vocal sat 12-20 dB under the band, the bass and kick most of all.
    for trk, ch, vol, pan in [(DR, 9, 62, 64), (BA, 0, 49, 64), (KE, 1, 46, 82),
                              (GU, 2, 42, 42), (LE, 4, 44, 76), (PA, 3, 35, 64)]:
        m.addControllerEvent(trk, ch, 0, 7, vol)
        m.addControllerEvent(trk, ch, 0, 10, pan)

    # tempo map: intro at the song's tempo, then each song bar squeezed/stretched to exactly 4 MIDI beats
    m.addTempo(0, 0, 60 / beat0 * scale)
    last = 60 / beat0 * scale
    for k in range(0, last_bar + 1):
        if k + 1 < nbars_song:
            dur = beats[downs[k + 1]] - beats[downs[k]]
        else:
            dur = 4 * beat0
        bpm = 240 / dur * scale
        if abs(bpm - last) > 0.005:
            m.addTempo(0, 4 * (k + offset), bpm)
            last = bpm

    def chord_at(k, half):
        if k < 0 or 2 * k + half >= len(chords):
            k = CHORUS_LOOP + k % 8
        return chords[2 * k + half]

    def d(pitch, t, vel, dur=0.12):
        m.addNote(DR, 9, pitch, t, dur, hum(vel))

    prev_voicing = None
    layers_by_bar = {}
    for a, e, layers in SECTIONS:
        for k in range(a, e + 1):
            layers_by_bar[k] = layers

    for k in range(first_bar, last_bar + 1):
        L = layers_by_bar[k]
        b = 4 * (k + offset)
        full, light = "drums" in L, "drums_light" in L
        nxt = layers_by_bar.get(k + 1, set())
        starts_section = k == first_bar or layers_by_bar.get(k - 1) is not L

        if starts_section and (full or light) and k > first_bar:
            d(CRASH, b, 100, 1.0)
        if full or light:
            for pos, vel in [(0, 118), (1.75, 78), (2, 110), (2.75, 92)]:
                d(KICK, b + pos, vel)
            for pos in (1, 3):
                d(CLAP, b + pos, 106 if full else 86)
            for i in (3, 6, 10, 14):
                d(RIM, b + i * S + swing(i), 80)
            for i in (0, 3, 6, 8, 11, 14):
                d(HICONGA, b + i * S + swing(i), 76 + (i % 3) * 6, 0.08)
            for i in (2, 10):
                d(LOCONGA, b + i * S, 86, 0.08)
        if full:
            for i in range(8):
                d(CHH, b + i * 0.5 + 0.25 + SWING, 68)
            d(OHH, b + 3.5 + SWING, 76, 0.3)
            for i in (5, 13):
                d(BONGO, b + i * S + swing(i), 72)
        if (full or light or "shaker" in L):
            for i in range(16):
                d(SHAKER, b + i * S + swing(i), 92 if i % 4 == 2 else (72 if i % 2 else 56), 0.05)
        if "drums" in nxt and not full and (light or "pad" in L):
            for i in range(8, 16):
                d(HICONGA if i % 2 else LOCONGA, b + i * S, 70 + i * 3, 0.08)

        for half in (0, 1):
            root, qual = chord_at(k, half)
            hb = b + 2 * half
            if "bass" in L:
                r = 31 + (root - 31) % 12  # G1..F#2
                pattern = [(0, r, 108, 0.6), (0.75, r, 80, 0.2), (1.5, r + 12, 88, 0.3)] if half == 0 else \
                          [(0, r, 100, 0.45), (0.75, r + 7, 86, 0.25), (1.5, r + 12, 82, 0.4)]
                for pos, note, vel, dur in pattern:
                    m.addNote(BA, 0, note, hb + pos, dur, hum(vel, 4))
            v = voice(shape(root, qual), prev_voicing)
            prev_voicing = v
            if (k, half) in OPEN_THIRDS:
                v = open_voicing(v, root, qual)
            if "keys" in L:
                for pos in ((0.5, 1.75) if half == 0 else (0.5, 1.25)):
                    for n in v:
                        m.addNote(KE, 1, n, hb + pos, 0.3, hum(80 if pos == 0.5 else 70, 4))
            if "guitar" in L:
                tones = [n + 12 for n in v]
                for i, ti in enumerate([0, 2, 1, 3]):
                    m.addNote(GU, 2, tones[ti % len(tones)],hb + i * 0.5 + 0.25 + SWING * 0.5, 0.2, hum(74 if i % 2 else 64))
            if "pad" in L:
                for n in v:
                    m.addNote(PA, 3, n - 12, hb, 1.95, 56)

        if "lead" in L or ("lead_fill" in L and k % 4 == 3):
            riff = [(0, 6, 0.5), (0.5, 5, 0.25), (0.75, 3, 0.5), (1.5, 2, 0.25), (1.75, 3, 0.75),
                    (2.75, 1, 0.25), (3, 0, 0.75)]
            start = 2 if "lead" not in L else 0
            for pos, idx, dur in riff:
                if pos >= start:
                    m.addNote(LE, 4, PENTA[idx], b + pos, dur, hum(84))

    with open(out_path, "wb") as f:
        m.writeFile(f)
    return pad, last_bar + offset + 1, scale


if __name__ == "__main__":
    analysis = json.load(open(sys.argv[1]))
    target = float(sys.argv[3]) if len(sys.argv) > 3 else None
    pad, bars, scale = build(analysis, sys.argv[2], target)
    print(f"{sys.argv[2]}: {bars} MIDI bars, PREROLL_PAD={pad:.4f}s, VOCAL_SPEED={scale:.6f}")
