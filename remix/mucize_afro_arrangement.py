#!/usr/bin/env python3
"""Mucize - Afro Pop remix arrangement (Eb minor, 89.1 BPM) as one multi-track MIDI file."""
import sys
from midiutil import MIDIFile

BPM = 89.1
S = 0.25

# i - iv - VI - v in Eb minor: Ebm9, Abm9, Bmaj7 (Cb), Bbm7
ROOTS = [39, 32, 35, 34]  # Eb2, Ab1, B1, Bb1
SEVENTHS = [10, 10, 11, 10]  # Bmaj7 needs a major 7th to stay in Eb minor
CHORDS = [
    [63, 66, 70, 65],  # Ebm9: Eb Gb Bb F
    [56, 59, 63, 58],  # Abm9: Ab Cb Eb Bb
    [59, 63, 66, 70],  # Bmaj7: B Eb Gb Bb
    [58, 61, 65, 68],  # Bbm7: Bb Db F Ab
]
PENTA = [63, 66, 68, 70, 73, 75, 78]  # Eb minor pentatonic

# (bars, name, layers); edited later to follow the vocal's sections
DEFAULT_SECTIONS = [
    (4,  "intro",  {"pad", "guitar", "shaker"}),
    (4,  "intro2", {"pad", "guitar", "drums_light", "bass", "lead"}),
    (16, "verse",  {"drums_light", "bass", "keys", "guitar"}),
    (8,  "build",  {"drums", "bass", "keys", "guitar", "pad"}),
    (16, "chorus", {"drums", "bass", "keys", "guitar", "pad", "lead_fill"}),
    (8,  "break",  {"pad", "keys", "shaker"}),
    (16, "verse2", {"drums_light", "bass", "keys", "guitar"}),
    (16, "chorus2", {"drums", "bass", "keys", "guitar", "pad", "lead_fill"}),
    (8,  "outro",  {"pad", "guitar", "shaker"}),
]

TRACKS = ["Afro Drums", "Afro Bass", "Keys (Rhodes)", "Highlife Guitar", "Marimba Lead", "Pad"]
DR, BA, KE, GU, LE, PA = range(6)
KICK, RIM, CLAP, CHH, OHH, CRASH, HICONGA, LOCONGA, SHAKER, BONGO = 36, 37, 39, 42, 46, 49, 63, 64, 70, 60


def drum(m, pitch, t, vel):
    m.addNote(DR, 9, pitch, t, 0.12, vel)


def bar_drums(m, b, full, light):
    if full or light:
        for pos, vel in [(0, 118), (1.75, 80), (2, 112), (2.75, 90)]:
            drum(m, KICK, b + pos, vel)
        for pos in (1, 3):
            drum(m, CLAP, b + pos, 105 if full else 85)
        for i in (3, 6, 10, 14):  # 3-3-2 rim
            drum(m, RIM, b + i * S, 82)
        for i in (0, 3, 6, 8, 11, 14):
            drum(m, HICONGA, b + i * S, 78 + (i % 3) * 6)
        for i in (2, 10):
            drum(m, LOCONGA, b + i * S, 84)
    if full:
        for i in range(8):
            drum(m, CHH, b + i * 0.5 + 0.25, 70)
        drum(m, OHH, b + 3.5, 78)
        for i in (5, 13):
            drum(m, BONGO, b + i * S, 72)


def bar_shaker(m, b):
    for i in range(16):
        drum(m, SHAKER, b + i * S, 92 if i % 4 == 2 else (74 if i % 2 else 58))


def bar_bass(m, b, ci):
    r = ROOTS[ci]
    for pos, note, vel, dur in [(0, r, 108, 0.6), (0.75, r, 80, 0.2), (1.5, r + 12, 88, 0.3),
                                (2.0, r, 100, 0.45), (2.75, r + 7, 86, 0.25), (3.5, r + SEVENTHS[ci], 82, 0.4)]:
        m.addNote(BA, 0, note, b + pos, dur, vel)


def bar_keys(m, b, ci):
    for pos in (0.5, 1.75, 2.5, 3.25):
        for n in CHORDS[ci]:
            m.addNote(KE, 1, n, b + pos, 0.3, 82 if pos == 0.5 else 72)


def bar_guitar(m, b, ci):
    tones = sorted(n + 12 for n in CHORDS[ci])
    order = [0, 2, 1, 3, 2, 1, 3, 2]
    for i, k in enumerate(order):
        m.addNote(GU, 2, tones[k], b + i * 0.5 + 0.25, 0.2, 76 if i % 2 else 66)


def bar_pad(m, b, ci):
    for n in CHORDS[ci]:
        m.addNote(PA, 3, n - 12, b, 3.95, 58)


LEAD_RIFF = [(0, 6, 0.5), (0.5, 5, 0.25), (0.75, 3, 0.5), (1.5, 2, 0.25), (1.75, 3, 0.75),
             (2.75, 1, 0.25), (3, 0, 0.75)]


def bar_lead(m, b, fill_only, bar_in_section):
    if fill_only and bar_in_section % 4 != 3:
        return
    start = 2 if fill_only else 0
    for pos, idx, dur in LEAD_RIFF:
        if pos >= start:
            m.addNote(LE, 4, PENTA[idx], b + pos, dur, 84)


def build(sections, out_path):
    m = MIDIFile(len(TRACKS), file_format=1)
    for t, name in enumerate(TRACKS):
        m.addTrackName(t, 0, name)
    m.addTempo(0, 0, BPM)
    m.addTimeSignature(0, 0, 4, 2, 24)
    for ch, prog in [(0, 33), (1, 4), (2, 24), (3, 88), (4, 12)]:
        m.addProgramChange([BA, KE, GU, PA, LE][ch], ch, 0, prog)

    bar = 0
    for nbars, name, layers in sections:
        if bar > 0 and {"drums", "drums_light"} & layers:
            drum(m, CRASH, bar * 4, 96)
        for k in range(nbars):
            b = (bar + k) * 4
            ci = (bar + k) % 4
            bar_drums(m, b, "drums" in layers, "drums_light" in layers)
            if "shaker" in layers or "drums" in layers or "drums_light" in layers:
                bar_shaker(m, b)
            if "bass" in layers:
                bar_bass(m, b, ci)
            if "keys" in layers:
                bar_keys(m, b, ci)
            if "guitar" in layers:
                bar_guitar(m, b, ci)
            if "pad" in layers:
                bar_pad(m, b, ci)
            if "lead" in layers or "lead_fill" in layers:
                bar_lead(m, b, "lead_fill" in layers, k)
        bar += nbars

    with open(out_path, "wb") as f:
        m.writeFile(f)
    return bar


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "Mucize_AfroPop_Arrangement.mid"
    total = build(DEFAULT_SECTIONS, out)
    print(f"{out}: {total} bars, {total * 4 * 60 / BPM:.1f} s at {BPM} BPM")
