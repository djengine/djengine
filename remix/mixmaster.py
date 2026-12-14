#!/usr/bin/env python3
"""Mix and master the Mucize 110 BPM Afro remix from its Logic stems.

Usage: mixmaster.py <stems_dir> <arrangement.mid> <vocal_raw.wav> <reference_mix.wav> <reference_vocal.wav>
                    <out_dir> [target_lufs]

stems_dir       Logic's File > Export > All Tracks as Audio Files (WAV, 48 kHz, Normalize Off), every file from bar 1.
arrangement.mid the MIDI the stems were played from (tempo map, kick times, bar times).
vocal_raw.wav   the stretched, padded vocal before process_vocal.py, aligned to bar 1.
reference_*     a released club remix and its separated vocal: the vocal chain is EQ-matched toward the reference
                vocal, the master toward the reference mix, and the vocal is set as far under the mix as the
                reference vocal sits (3 s short-term loudness, median).
Writes out_dir/master.wav (24-bit), vocal_bus.wav and music_bus.wav (float, pre-master) and prints the checks.
FabFilter Pro-C 2, Pro-DS, Pro-R 2 and Pro-L 2 (VST3) do the compression, de-essing, reverb and limiting.
"""
import os
import sys

import mido
import numpy as np
import pyloudnorm as pyln
import soundfile as sf
from pedalboard import load_plugin
from scipy.signal import butter, fftconvolve, firwin2, resample_poly, sosfilt, sosfiltfilt, welch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mucize_afro_arrangement import SECTIONS  # noqa: E402

SR = 48000
FR = 48  # samples per 1 ms control frame
TAIL = 6.0  # seconds of room after the last note for reverb and delay tails
VST = "/Library/Audio/Plug-Ins/VST3/"
STEMS = {"drums": "Deep Bass House.wav", "bass": "Solid Soul Electric Bass.wav", "keys": "Deluxe Classic.wav",
         "guitar": "Simple Short Pluck.wav", "lead": "Mini Marimba.wav", "pad": "Lush Electro Pad.wav"}
# loudness of each instrument where it plays, relative to the drums (LU). The reference remix's separated stems
# sit at bass -4.4 and everything else together -3.0 against its drums; keys+guitar+lead+pad here sum to -3.1.
BALANCE = {"drums": 0.0, "bass": -4.0, "keys": -9.0, "guitar": -10.0, "lead": -7.5, "pad": -10.5}
# section loudness of the instrumental relative to the full-drum sections (LU), and the most a section moves
SECTION_TARGET = {"full": 0.0, "groove": -3.0, "break": -5.5}
SECTION_MAX_UP, SECTION_MAX_DOWN = 4.0, 3.0
VOCAL_UNDER_MIX = None  # measured from the reference when None
METER = pyln.Meter(SR)


# ---------------------------------------------------------------- basics
def db(x):
    return 20 * np.log10(np.maximum(np.abs(x), 1e-12))


def undb(d):
    return 10 ** (np.asarray(d) / 20)


def load(path):
    x, sr = sf.read(path, dtype="float64", always_2d=True)
    if sr != SR:
        x = resample_poly(x, SR, sr, axis=0)
    if x.shape[1] == 1:
        x = np.repeat(x, 2, 1)
    return x


def fit(x, n):
    return x[:n] if len(x) >= n else np.concatenate([x, np.zeros((n - len(x),) + x.shape[1:])])


def lufs(x):
    x = x if x.ndim == 2 else np.stack([x, x], 1)
    v = METER.integrated_loudness(x)
    return v if np.isfinite(v) else -120.0


def zp(x, kind, f, order=2):
    """Zero-phase Butterworth (magnitude squared, so twice the slope); keeps every bus in time."""
    return sosfiltfilt(butter(order, f, kind, fs=SR, output="sos"), x, axis=0)


def biquad(kind, f, gain_db, q):
    """RBJ peaking / shelf biquad as one SOS row."""
    a = 10 ** (gain_db / 40)
    w = 2 * np.pi * f / SR
    cw, sw = np.cos(w), np.sin(w)
    if kind == "peak":
        al = sw / (2 * q)
        b = [1 + al * a, -2 * cw, 1 - al * a]
        den = [1 + al / a, -2 * cw, 1 - al / a]
    else:
        al = sw / 2 * np.sqrt(2)
        s = 1 if kind == "high" else -1
        b = [a * ((a + 1) + s * (a - 1) * cw + 2 * np.sqrt(a) * al), -2 * s * a * ((a - 1) + s * (a + 1) * cw),
             a * ((a + 1) + s * (a - 1) * cw - 2 * np.sqrt(a) * al)]
        den = [(a + 1) - s * (a - 1) * cw + 2 * np.sqrt(a) * al, 2 * s * ((a - 1) - s * (a + 1) * cw),
               (a + 1) - s * (a - 1) * cw - 2 * np.sqrt(a) * al]
    return np.array([b[0] / den[0], b[1] / den[0], b[2] / den[0], 1.0, den[1] / den[0], den[2] / den[0]])


def eq(x, *bands):
    """Zero-phase EQ: each band ('peak'|'low'|'high', f, gain_db, q) is run forward and back at half gain."""
    for kind, f, g, q in bands:
        x = sosfiltfilt(biquad(kind, f, g / 2, q)[None, :], x, axis=0)
    return x


def frame_power(m):
    n = len(m) // FR
    return (m[: n * FR].reshape(n, FR) ** 2).mean(1)


def mavg(p, w):
    return np.convolve(p, np.ones(int(w)) / int(w), mode="same")


def to_samples(frames, n):
    return np.interp(np.arange(n), (np.arange(len(frames)) + 0.5) * FR, frames)


def ballistics(x, down_ms, up_ms):
    """One-pole smoothing of a 1 ms control signal, separate times for falling and rising values."""
    a_dn, a_up = np.exp(-1.0 / down_ms), np.exp(-1.0 / up_ms)
    y = np.empty_like(x)
    g = x[0]
    for i, t in enumerate(x):
        a = a_dn if t < g else a_up
        g = a * g + (1 - a) * t
        y[i] = g
    return y


def ltas(x, sr=SR):
    m = x.mean(1) if x.ndim == 2 else x
    f, p = welch(m, sr, nperseg=8192)
    return f, p


def third_octave(f, p):
    out = np.empty_like(p)
    for i, fc in enumerate(f):
        sel = (f >= fc * 2 ** (-1 / 6)) & (f <= fc * 2 ** (1 / 6)) if fc > 0 else (f == fc)
        out[i] = p[sel].mean()
    return out


def match_eq(x, ref_f, ref_p, lo, hi, amount, limit, active=None):
    """Linear-phase FIR that moves x's long-term spectrum part of the way toward the reference's."""
    f, p = ltas(x[active] if active is not None else x)
    ref = np.interp(f, ref_f, third_octave(ref_f, ref_p))
    d = 10 * np.log10(ref / third_octave(f, p))
    band = (f >= 200) & (f <= 5000)
    d -= np.average(d[band], weights=1 / f[band])
    d = np.clip(d, -limit, limit) * amount
    d[f < lo] = d[np.searchsorted(f, lo)]
    d[f > hi] = d[np.searchsorted(f, hi)]
    taps = 8191
    h = firwin2(taps, f / (SR / 2), undb(d))
    y = fftconvolve(x, h[:, None] if x.ndim == 2 else h)[(taps - 1) // 2:(taps - 1) // 2 + len(x)]
    return y, f, d


def saturate(x, drive, mix, bias=0.0):
    """Parallel tanh at 2x oversampling; bias adds even harmonics."""
    up = resample_poly(x, 2, 1, axis=0)
    s = (np.tanh(drive * (up + bias)) - np.tanh(drive * bias)) / drive
    s = resample_poly(s, 1, 2, axis=0)[: len(x)]
    return (1 - mix) * x + mix * s


def widen(x, side_db):
    m, s = (x[:, 0] + x[:, 1]) / 2, (x[:, 0] - x[:, 1]) / 2 * undb(side_db)
    return np.stack([m + s, m - s], 1)


# ---------------------------------------------------------------- plugins
def plug(name, **params):
    p = load_plugin(VST + name + ".vst3")
    for k, v in params.items():
        if k == "ratio":
            vals = p.parameters["ratio"].valid_values
            v = min(vals, key=lambda s: abs(float(str(s).split(":")[0]) - v))
        setattr(p, k, v)
    return p


def run(p, x, measure=True):
    """Run an (N,2) or mono buffer through a plugin; a click tells the latency it adds, which is removed."""
    mono = x.ndim == 1
    st = np.stack([x, x], 1) if mono else x
    lag = 0
    if measure:
        test = np.zeros((2, SR), np.float32)
        test[:, SR // 4] = 0.1
        p.reset()
        lag = int(np.argmax(np.abs(p(test, SR)[0]))) - SR // 4
        lag = max(lag, 0)
    p.reset()
    y = p(np.ascontiguousarray(st.T, dtype=np.float32), SR).T.astype(np.float64)
    if lag:
        y = np.concatenate([y[lag:], np.zeros((lag, 2))])
    return (y.mean(1) if mono else y), lag


# ---------------------------------------------------------------- timeline
def timeline(mid_path):
    mf = mido.MidiFile(mid_path)
    tpb = mf.ticks_per_beat
    tempos, kicks = [], []
    for tr in mf.tracks:
        t = 0
        for m in tr:
            t += m.time
            if m.type == "set_tempo":
                tempos.append((t, m.tempo))
            elif m.type == "note_on" and m.velocity > 0 and m.channel == 9 and m.note == 36:
                kicks.append((t, m.velocity))
    tempos.sort()
    tt = np.array([t for t, _ in tempos], float)
    uu = np.array([u for _, u in tempos], float)
    cum = np.concatenate([[0], np.cumsum(np.diff(tt) * uu[:-1] / 1e6 / tpb)])

    def sec(tick):
        i = np.searchsorted(tt, tick, side="right") - 1
        return cum[i] + (tick - tt[i]) * uu[i] / 1e6 / tpb

    nbars = max(e for _, e, _ in SECTIONS) - min(a for a, _, _ in SECTIONS) + 1
    bars = np.array([sec(k * 4 * tpb) for k in range(nbars + 1)])
    return bars, [(sec(t), v) for t, v in sorted(kicks)]


def kind(layers):
    return "full" if "drums" in layers else ("groove" if "drums_light" in layers else "break")


def sections(bars):
    off = -min(a for a, _, _ in SECTIONS)
    return [dict(a=a + off, e=e + off + 1, t0=bars[a + off], t1=bars[e + off + 1], kind=kind(L), layers=L)
            for a, e, L in SECTIONS]


def drops(secs):
    """(section index, big) where the beat comes in: full drums after none, or light drums after a break."""
    out = []
    for i in range(1, len(secs)):
        p, c = secs[i - 1]["kind"], secs[i]["kind"]
        if c == "full" and p != "full":
            out.append((i, True))
        elif c == "groove" and p == "break":
            out.append((i, False))
    return out


# ---------------------------------------------------------------- generators
def kick_duck_db(n, kicks, depth, release, attack=0.003, hold=0.012):
    L = int((attack + hold + release) * SR)
    t = np.arange(L) / SR
    c = np.where(t < attack, t / attack,
                 np.where(t < attack + hold, 1.0,
                          0.5 * (1 + np.cos(np.pi * np.clip((t - attack - hold) / release, 0, 1)))))
    g = np.zeros(n)
    for tk, vel in kicks:
        s = int((tk - 0.002) * SR)
        if s >= n:
            continue
        skip = max(0, -s)  # a kick on the very first sample starts its curve 2 ms in
        s += skip
        e = min(n, s + L - skip)
        g[s:e] = np.minimum(g[s:e], -depth * (vel / 118.0) ** 2 * c[skip:skip + e - s])
    return g


def noise_sweep(dur, f0, f1, rng, width=0.6, curve=1.5):
    """Stereo noise through a band-pass whose centre glides f0 -> f1 (log), built by overlap-add."""
    n = int(dur * SR)
    L, H = 2048, 512
    out = np.zeros((n + L, 2))
    win = np.hanning(L)
    fr = np.maximum(np.fft.rfftfreq(L, 1 / SR), 1.0)
    for s in range(0, n, H):
        fc = f0 * (f1 / f0) ** ((s / n) ** curve)
        mask = np.exp(-0.5 * (np.log2(fr / fc) / width) ** 2)
        for ch in range(2):
            out[s:s + L, ch] += np.fft.irfft(np.fft.rfft(rng.standard_normal(L) * win) * mask, L) * win
    return out[:n]


def riser(dur, rng):
    y = noise_sweep(dur, 250, 9000, rng)
    n = len(y)
    y *= ((np.arange(n) / n) ** 2.2)[:, None]
    y /= np.sqrt((y[int(0.8 * n):] ** 2).mean()) + 1e-12
    y[-int(0.01 * SR):] *= np.linspace(1, 0, int(0.01 * SR))[:, None]
    return y


def downlifter(dur, rng):
    y = noise_sweep(dur, 7000, 200, rng, curve=0.6)
    n = len(y)
    y *= np.exp(-np.arange(n) / (0.35 * n))[:, None] * np.minimum(1, np.arange(n) / (0.004 * SR))[:, None]
    return y / (np.sqrt((y[: n // 4] ** 2).mean()) + 1e-12)


def boom(dur, rng):
    t = np.arange(int(dur * SR)) / SR
    f = 52 + (130 - 52) * np.exp(-t / 0.05)
    a = np.exp(-t / 0.45) * np.minimum(1, t / 0.002)
    y = np.tanh(1.6 * np.sin(2 * np.pi * np.cumsum(f) / SR) * a) / np.tanh(1.6)
    hit = zp(rng.standard_normal(len(t)) * np.exp(-t / 0.025), "low", 3000) * 0.25
    y = np.stack([y + hit, y + hit], 1)
    return y / (np.sqrt((y[: int(0.3 * SR)] ** 2).mean()) + 1e-12)


def echoes(src, delay_s, fb, repeats, lp=5000, spread=0.35):
    """Ping-pong echoes of a mono source, each repeat darker than the one before."""
    n = len(src)
    d = int(round(delay_s * SR))
    y = np.zeros((n, 2))
    cur = src.copy()
    lp1 = butter(1, lp, "low", fs=SR, output="sos")
    for k in range(repeats):
        sh = (k + 1) * d
        if sh >= n:
            break
        ch = k % 2
        y[sh:, ch] += fb ** k * cur[: n - sh]
        y[sh:, 1 - ch] += spread * fb ** k * cur[: n - sh]
        cur = sosfilt(lp1, cur)
    return y


# ---------------------------------------------------------------- vocal
def vocal_chain(raw, ref_vocal, log):
    v = raw.mean(1)
    n = len(v)
    p = frame_power(v)
    lvl10 = 10 * np.log10(mavg(p, 10) + 1e-15)
    loud = np.percentile(lvl10[lvl10 > -80], 80)
    v *= undb(-20 - loud)  # the singing sits near -20 dBFS (10 ms RMS, 80th percentile) from here on
    lvl10 += -20 - loud
    gate_thr = -20 - 18
    # 1. downward expander for separation bleed and breath noise between phrases
    is_open = lvl10 > gate_thr
    hold = np.convolve(is_open.astype(float), np.ones(80), mode="full")[: len(is_open)] > 0
    target = np.where(hold, 0.0, np.clip((lvl10 - gate_thr) * 2.0, -15, 0))
    gexp = ballistics(target, down_ms=120, up_ms=2)
    v *= undb(to_samples(gexp, n))
    log(f"vocal expander: threshold {gate_thr:.1f} dBFS, closed {100 * np.mean(gexp < -6):.0f}% of the time")
    # 2. cleanup EQ: rumble out, then part of the way toward the reference vocal's tone
    v = zp(v, "high", 95)
    active = to_samples(lvl10 > gate_thr + 6, n) > 0.5
    rf, rp = ref_vocal
    v, f, d = match_eq(v, rf, rp, 150, 12000, amount=0.6, limit=6.0, active=active)
    pts = [100, 200, 400, 800, 1600, 3200, 6400, 10000]
    log("vocal match EQ (dB): " + " ".join(f"{q}:{d[np.searchsorted(f, q)]:+.1f}" for q in pts))
    # 3. two compressors: fast peak control, then slow levelling
    v, lag1 = run(plug("FabFilter Pro-C 2", style="Vocal", threshold=-26.0, ratio=3.0, knee=12.0, attack=3.0,
                       release=60.0, auto_gain=False, lookahead=0.0), v)
    v, lag2 = run(plug("FabFilter Pro-C 2", style="Opto", threshold=-24.0, ratio=2.0, knee=18.0, attack=25.0,
                       release=250.0, auto_gain=False), v)
    # 4. rider: even out phrase level (300 ms) at 70% strength, within +-5 dB
    p = frame_power(v)
    act = (10 * np.log10(mavg(p, 10) + 1e-15) > gate_thr + 4).astype(float)
    e, a = mavg(p * act, 300), mavg(act, 300)
    lvl = np.where(a > 0.1, 10 * np.log10(e / np.maximum(a, 1e-9) + 1e-15), np.nan)
    idx = np.where(~np.isnan(lvl), np.arange(len(lvl)), 0)
    lvl = lvl[np.maximum.accumulate(idx)]
    lvl = np.nan_to_num(lvl, nan=np.nanmedian(lvl))
    ride = np.clip(0.7 * (np.median(lvl[act > 0]) - lvl), -5, 5)
    ride = ballistics(ride, down_ms=60, up_ms=150)
    v *= undb(to_samples(ride, n))
    log(f"vocal rider: p10 {np.percentile(ride[act > 0], 10):+.1f} dB, p90 {np.percentile(ride[act > 0], 90):+.1f} dB")
    # 5. de-esser: the lightest Pro-DS threshold that takes >= 4 dB off the loudest sibilant frames
    hf = lambda s: 10 * np.log10(mavg(frame_power(zp(s, "high", 5500)), 5) + 1e-15)  # noqa: E731
    before = hf(v)
    sib = before > np.percentile(before[act > 0], 98)
    for thr in (-26.0, -32.0, -38.0, -44.0, -50.0):
        out, lag3 = run(plug("FabFilter Pro-DS", mode="Single Vocal", threshold=thr, range=10.0,
                             band_processing="Split Band", high_pass_frequency=5000.0, low_pass_frequency=16000.0,
                             lookahead_enabled=True, lookahead=10.0), v)
        red = np.mean(before[sib] - hf(out)[sib])
        if red >= 4.0:
            break
    log(f"de-esser: threshold {thr} dB, sibilant peaks -{red:.1f} dB, overall "
        f"{10 * np.log10((out ** 2).sum() / (v ** 2).sum()):+.2f} dB")
    v = out
    # 6. density and air
    pk = np.percentile(np.abs(v), 99.9)
    v = saturate(v / pk, drive=2.0, mix=0.25) * pk
    v = eq(v, ("peak", 3200, 1.0, 1.0), ("high", 10000, 2.0, 0.7), ("peak", 280, -1.5, 1.2))
    log(f"plugin latencies removed: Pro-C 2 {lag1}/{lag2} samples, Pro-DS {lag3} samples")
    return v, gate_thr


# ---------------------------------------------------------------- main
def main(stems_dir, mid, vocal_raw, ref_mix_path, ref_vocal_path, out_dir, target_lufs=-8.5):
    os.makedirs(out_dir, exist_ok=True)
    rng = np.random.default_rng(11)
    lines = []

    def log(s):
        print(s, flush=True)
        lines.append(s)

    bars, kicks = timeline(mid)
    secs = sections(bars)
    beat = 60 / 110
    n = int((bars[-1] + TAIL) * SR)
    st = {k: fit(load(os.path.join(stems_dir, f)), n) for k, f in STEMS.items()}
    raw = fit(load(vocal_raw), n)

    ref_mix = load(ref_mix_path)
    ref_voc = load(ref_vocal_path)
    rv_lvl = 10 * np.log10(mavg(frame_power(ref_voc.mean(1)), 10) + 1e-15)
    rv_act = to_samples(rv_lvl > np.percentile(rv_lvl[rv_lvl > -80], 80) - 12, len(ref_voc)) > 0.5
    ref_vocal_spec = ltas(ref_voc[rv_act])
    ref_mix_spec = ltas(ref_mix)
    if VOCAL_UNDER_MIX is None:
        w = int(3 * SR)
        diffs = [lufs(ref_voc[i:i + w]) - lufs(ref_mix[i:i + w]) for i in range(0, len(ref_mix) - w, w)
                 if lufs(ref_voc[i:i + w]) > -40]
        under = float(np.median(diffs))
    else:
        under = VOCAL_UNDER_MIX
    log(f"reference: {lufs(ref_mix):.1f} LUFS, vocal sits {under:+.1f} LU against the mix")

    # ---- vocal
    v, gate_thr = vocal_chain(raw, ref_vocal_spec, log)
    vp = frame_power(v)
    venv = 10 * np.log10(mavg(vp, 30) + 1e-15)
    vref = np.percentile(venv[venv > gate_thr], 90)
    vact = np.clip((venv - (vref - 20)) / 12, 0, 1)  # 0 = silent, 1 = singing

    def vocal_duck(depth, down=15, up=250):
        return to_samples(ballistics(-depth * vact, down_ms=down, up_ms=up), n)

    # ---- instruments
    d = zp(st["drums"], "high", 28)
    lo = zp(d, "low", 120)
    harm = zp(saturate(lo / (np.abs(lo).max() + 1e-12), drive=3.0, mix=1.0, bias=0.25), "high", 80)
    d = d + harm * np.abs(lo).max() * 0.55  # kick harmonics (104/156 Hz) so it reads on small speakers
    d = eq(d, ("peak", 95, 2.5, 1.0), ("peak", 380, -2.0, 1.4), ("high", 9000, 1.0, 0.7))
    d, _ = run(plug("FabFilter Pro-C 2", style="Punch", threshold=-24.0, ratio=4.0, knee=12.0, attack=12.0,
                    release=60.0, auto_gain=False, mix=60.0), d / max(1e-9, undb(lufs(d) + 18)))
    b = zp(st["bass"], "high", 32)
    blo = np.abs(b).max() + 1e-12
    b = b + zp(saturate(b / blo, drive=2.5, mix=1.0, bias=0.2), "high", 140) * blo * 0.35
    b = eq(b, ("peak", 85, 1.5, 0.9), ("peak", 250, -2.5, 1.2))
    b, _ = run(plug("FabFilter Pro-C 2", style="Clean", threshold=-26.0, ratio=4.0, knee=12.0, attack=15.0,
                    release=90.0, auto_gain=False), b / max(1e-9, undb(lufs(b) + 18)))
    b = b.mean(1, keepdims=True).repeat(2, 1)  # bass in mono
    b *= undb(kick_duck_db(n, kicks, 9.0, 0.13))[:, None]
    k = eq(zp(st["keys"], "high", 190), ("peak", 450, -2.0, 1.0))
    k *= undb(kick_duck_db(n, kicks, 3.0, 0.15) + vocal_duck(3.0))[:, None]
    g = widen(eq(zp(st["guitar"], "high", 280), ("peak", 2500, -1.5, 1.0)), 3.0)
    g *= undb(kick_duck_db(n, kicks, 2.0, 0.12) + vocal_duck(2.5))[:, None]
    ld = zp(st["lead"], "high", 250)
    ld *= undb(vocal_duck(5.0))[:, None]
    pd = widen(zp(zp(st["pad"], "high", 180), "low", 10000), 4.0)
    pd *= undb(kick_duck_db(n, kicks, 6.0, 0.25) + vocal_duck(2.0))[:, None]
    inst = {"drums": d, "bass": b, "keys": k, "guitar": g, "lead": ld, "pad": pd}
    ref_l = lufs(inst["drums"])
    for name, x in inst.items():
        inst[name] = x * undb(ref_l + BALANCE[name] - lufs(x))
    log("stem balance (LUFS where playing): " + " ".join(f"{k}:{lufs(x):.1f}" for k, x in inst.items()))
    rev_in = 0.5 * inst["keys"] + 0.5 * inst["guitar"] + 0.7 * inst["lead"] + 0.25 * inst["pad"]
    room, _ = run(plug("FabFilter Pro-R 2", style="Modern", space=1.2, distance=35.0, brightness=-20.0,
                       stereo_width=100.0, predelay=12.0, mix=100.0), zp(rev_in, "high", 300), measure=False)
    room = zp(room, "low", 9000)
    music = sum(inst.values())
    room *= undb(lufs(music) - 20 - lufs(room))
    music = zp(music + room, "high", 20)  # the compressors leave a little DC on asymmetric kick and bass waves

    # ---- section levels: keep the arrangement's shape but pull the quiet parts up toward the drops
    ls = [lufs(music[int(s["t0"] * SR):int(s["t1"] * SR)]) for s in secs]
    full = np.median([l for l, s in zip(ls, secs) if s["kind"] == "full"])
    gains = [float(np.clip(full + SECTION_TARGET[s["kind"]] - l, -SECTION_MAX_DOWN, SECTION_MAX_UP))
             for l, s in zip(ls, secs)]
    gains = [min(gdb, 0.0) if s["e"] - s["a"] == 1 else gdb for gdb, s in zip(gains, secs)]  # 1-bar gaps stay low
    gcurve = np.zeros(n)
    for s, gdb in zip(secs, gains):
        gcurve[int(s["t0"] * SR):int(s["t1"] * SR)] = gdb
    gcurve[int(secs[-1]["t1"] * SR):] = gains[-1]
    ramp = int(0.03 * SR)
    gcurve = np.convolve(gcurve, np.ones(ramp) / ramp, mode="same")
    music *= undb(gcurve)[:, None]
    log("section gains (dB): " + " ".join(f"{s['a'] - 16}:{gdb:+.1f}" for s, gdb in zip(secs, gains)))

    # ---- room for the vocal: 1.2-4.5 kHz of the band dips up to 3 dB while she sings
    band = zp(zp(music, "high", 1200), "low", 4500)
    music = music - band + band * undb(vocal_duck(3.0, down=20, up=300))[:, None]

    # ---- transitions: risers into the drops, low end out of the bar before a big drop, impacts on the one
    fx = np.zeros((n, 2))
    in_full = np.zeros(n, bool)
    for s in secs:
        if s["kind"] == "full":
            in_full[int(s["t0"] * SR):int(s["t1"] * SR)] = True
    full_rms = np.sqrt((music[in_full] ** 2).mean())
    for i, big in drops(secs):
        t = secs[i]["t0"]
        j = i - 1
        while j > 0 and secs[j - 1]["kind"] != "full":  # the riser may run back through the quiet stretch only
            j -= 1
        nb = int(min(4 if big else 2, np.floor((t - secs[j]["t0"]) / (4 * beat) + 0.01)))
        if nb < 1:
            continue
        r = riser(t - bars[int(np.searchsorted(bars, t - 0.01)) - nb], rng)
        s0 = int(t * SR) - len(r)
        fx[s0:s0 + len(r)] += r * full_rms * undb(-16 if big else -20)
        if big:  # the bar before: low end fades out, the last two beats pull back 2 dB, so the one lands
            pre = int(t * SR) - int(4 * beat * SR)
            m = int(t * SR)
            lowb = zp(music[pre:m], "low", 300)
            fade = undb(np.linspace(0, -24, m - pre))[:, None]
            music[pre:m] = music[pre:m] - lowb + lowb * fade
            half = m - int(2 * beat * SR)
            music[half:m] *= undb(np.linspace(0, -2, m - half))[:, None]
            bm = boom(1.6, rng)
            dl = downlifter(4 * beat, rng)
            e = min(n, m + len(bm))
            fx[m:e] += bm[: e - m] * full_rms * undb(-9)
            fx[m:m + len(dl)] += dl * full_rms * undb(-20)
    fx *= undb(kick_duck_db(n, kicks, 5.0, 0.15))[:, None]
    music = music + zp(fx, "high", 35)
    log(f"drops: {[(secs[i]['a'] - 16, 'big' if big else 'small') for i, big in drops(secs)]}")

    # ---- vocal level against the music: overall offset from the reference, then bar by bar (+-3 dB, 60%)
    vst = np.stack([v, v], 1)
    w = int(3 * SR)
    for _ in range(2):
        diffs = []
        for i in range(0, n - w, w):
            lv = lufs(vst[i:i + w])
            if lv > -45:
                diffs.append(lv - lufs(vst[i:i + w] + music[i:i + w]))
        vst *= undb(under - np.median(diffs))
    corr = []
    for kb in range(len(bars) - 1):
        a, e = int(bars[kb] * SR), int(bars[kb + 1] * SR)
        lv = lufs(vst[a:e])
        if lv > -45 and np.mean(vact[a // FR:e // FR] > 0.5) > 0.25:
            corr.append(((bars[kb] + bars[kb + 1]) / 2, np.clip(0.6 * (under - (lv - lufs(vst[a:e] + music[a:e]))), -3, 3)))
    if corr:
        ct, cv = zip(*corr)
        vst *= undb(np.interp(np.arange(n) / SR, ct, cv))[:, None]

    # ---- vocal space: plate (ducked by the dry voice), dotted-eighth echoes in the gaps, throws into drops
    vm = vst.mean(1)
    plate_in = zp(np.stack([vm, vm], 1), "high", 300)
    plate, _ = run(plug("FabFilter Pro-R 2", style="Plate", space=1.8, decay_rate=100.0, distance=55.0,
                        brightness=-30.0, character=30.0, stereo_width=100.0, predelay=30.0, ducking=6.0,
                        mix=100.0), plate_in, measure=False)
    plate = zp(zp(plate, "high", 250), "low", 7500)
    dly = echoes(zp(zp(vm, "high", 400), "low", 5000), 0.75 * beat, fb=0.32, repeats=6)
    dly *= undb(vocal_duck(9.0, down=10, up=350))[:, None]
    throw_src = np.zeros(n)
    for i, big in drops(secs):
        if not big:
            continue
        m = int(secs[i]["t0"] * SR)
        a = m - int(4 * beat * SR)
        win = np.ones(m - a)
        f = int(0.03 * SR)
        win[:f] = np.linspace(0, 1, f)
        win[-f:] = np.linspace(1, 0, f)
        throw_src[a:m] += vm[a:m] * win
    throws = echoes(zp(zp(throw_src, "high", 500), "low", 4500), beat, fb=0.5, repeats=8)
    throws *= undb(vocal_duck(4.0, down=10, up=300))[:, None]
    nz = np.where(np.abs(vm) > 1e-6)[0]
    span = slice(nz[0], nz[-1])  # levels of the returns are set over the sung part only

    def rms(x):
        return np.sqrt((x[span] ** 2).mean()) + 1e-12

    vr = rms(vm)
    plate *= undb(-15) * vr / rms(plate)
    dly *= undb(-19) * vr / rms(dly)
    tr = np.sqrt((throw_src[np.abs(throw_src) > 0] ** 2).mean()) if np.any(throw_src) else 1.0
    throws *= undb(-9) * tr / (np.sqrt((throws[np.abs(throws).sum(1) > 0] ** 2).mean()) + 1e-12)
    vocal_bus = vst + plate + dly + throws

    # ---- check the vocal against the mix before the master
    mix = music + vocal_bus
    diffs = []
    for i in range(0, n - w, w):
        lv = lufs(vocal_bus[i:i + w])
        if lv > -45:
            diffs.append(lv - lufs(mix[i:i + w]))
    log(f"vocal vs mix (3 s, LU): p10 {np.percentile(diffs, 10):+.1f} p50 {np.median(diffs):+.1f} "
        f"p90 {np.percentile(diffs, 90):+.1f}  (reference p50 {under:+.1f})")

    # ---- master
    pre_gain = undb(-16 - lufs(mix))
    mix, music, vocal_bus = mix * pre_gain, music * pre_gain, vocal_bus * pre_gain
    sf.write(os.path.join(out_dir, "music_bus.wav"), music.astype(np.float32), SR, subtype="FLOAT")
    sf.write(os.path.join(out_dir, "vocal_bus.wav"), vocal_bus.astype(np.float32), SR, subtype="FLOAT")
    mid_, side = (mix[:, 0] + mix[:, 1]) / 2, (mix[:, 0] - mix[:, 1]) / 2
    side = zp(side, "high", 120)  # everything under 120 Hz in mono
    mix = np.stack([mid_ + side, mid_ - side], 1)
    # the kick's 52 Hz body runs 2 dB over the reference under 60 Hz and only feeds the limiter
    mix = eq(zp(mix, "high", 20), ("low", 45, -2.0, 0.7))
    mix, f, dd = match_eq(mix, *ref_mix_spec, 30, 16000, amount=0.6, limit=4.0)
    pts = [40, 80, 160, 315, 630, 1250, 2500, 5000, 10000]
    log("master match EQ (dB): " + " ".join(f"{q}:{dd[np.searchsorted(f, q)]:+.1f}" for q in pts))
    l_in = lufs(mix)
    for thr in (-14.0, -17.0, -20.0, -23.0):
        glued, _ = run(plug("FabFilter Pro-C 2", style="Bus", threshold=thr, ratio=2.0, knee=12.0, attack=30.0,
                            release=150.0, auto_gain=False), mix)
        if l_in - lufs(glued) >= 1.5:
            break
    log(f"glue compressor: threshold {thr} dB, {l_in - lufs(glued):.1f} LU of gain reduction")
    mix = glued * undb(l_in - lufs(glued))
    # soft clip the highest peaks (about 1.5 dB) at 4x before the limiter
    up = resample_poly(mix, 4, 1, axis=0)
    ceil = np.percentile(np.abs(up), 99.99) * undb(-1.5)
    knee = 0.7 * ceil
    a = np.abs(up)
    up = np.where(a <= knee, up, np.sign(up) * (knee + (ceil - knee) * np.tanh((a - knee) / (ceil - knee))))
    clipped = np.mean(a > knee) * 100
    mix = resample_poly(up, 1, 4, axis=0)[: len(mix)]
    log(f"soft clip: ceiling {db(ceil):.1f} dBFS, {clipped:.3f}% of samples past the knee")
    gain = target_lufs - lufs(mix)
    for _ in range(6):
        lim = plug("FabFilter Pro-L 2", style="Modern", lookahead=3.0, oversampling="4x", true_peak_limiting=True,
                   output_level=-1.0, gain=float(np.clip(gain, 0, 30)), unity_gain=False)
        out, lag = run(lim, mix)
        err = target_lufs - lufs(out)
        if abs(err) < 0.1:
            break
        gain += 1.2 * err
    log(f"limiter: Pro-L 2 gain {gain:.1f} dB, latency removed {lag} samples")
    # trim the silence after the tail, short fade
    env = np.abs(out).max(1)
    last = np.where(env > undb(-70))[0][-1] + int(0.5 * SR)
    out = out[: min(len(out), last)]
    fo = int(1.0 * SR)
    out[-fo:] *= np.linspace(1, 0, fo)[:, None]
    sf.write(os.path.join(out_dir, "master.wav"), out.astype(np.float32), SR, subtype="PCM_24")

    # ---- checks
    tp = db(np.abs(resample_poly(out, 4, 1, axis=0)).max())
    win = int(3 * SR)
    stl = np.array([lufs(out[i:i + win]) for i in range(0, len(out) - win, win)])
    stl = stl[stl > -50]
    log(f"MASTER: {len(out) / SR:.1f} s, {lufs(out):.2f} LUFS, true peak {tp:.2f} dBTP, "
        f"short-term p10/p50/p95 {np.percentile(stl, 10):.1f}/{np.percentile(stl, 50):.1f}/{np.percentile(stl, 95):.1f}")
    edges = [20, 60, 120, 250, 500, 1000, 2000, 4000, 8000, 16000]

    def bands(x):
        f, p = ltas(x)
        tot = p.sum()
        return [10 * np.log10(p[(f >= a) & (f < e)].sum() / tot) for a, e in zip(edges, edges[1:])]

    for name, x in (("master", out), ("reference", ref_mix)):
        log(f"  {name:9s} bands: " + " ".join(f"{a}-{e}:{v:.1f}" for (a, e), v in zip(zip(edges, edges[1:]), bands(x))))
    m_, s_ = (out[:, 0] + out[:, 1]) / 2, (out[:, 0] - out[:, 1]) / 2
    log(f"  side/mid {10 * np.log10((s_ ** 2).mean() / (m_ ** 2).mean()):.1f} dB")

    def low(x):
        return 10 * np.log10((zp(x, "low", 150) ** 2).mean() + 1e-15)

    for i, big in drops(secs):
        t = secs[i]["t0"]
        a, m, c = int((t - 4 * beat) * SR), int(t * SR), int((t + 4 * beat) * SR)
        log(f"  drop at song bar {secs[i]['a'] - 16:3d}: bar before {lufs(out[a:m]):.1f} LUFS, bar after "
            f"{lufs(out[m:c]):.1f} LUFS, low end before vs after {low(out[a:m]) - low(out[m:c]):+.1f} dB")
    with open(os.path.join(out_dir, "mixmaster_log.txt"), "w") as fh:
        fh.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    a = sys.argv[1:]
    main(*a[:6], *(float(x) for x in a[6:7]))
