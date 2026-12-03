"""Vibration Lab signal model: one accelerometer on a gearbox shaft with a rolling-element bearing.
All data is synthetic and deterministic (seeded by condition, speed and chunk).

51.2 kHz for 1,000 s = 51.2 M samples, built in 50 chunks of 20 s (1,024,000 samples):

  speed      run-up 0.5x to 1.0x over 0-250 s, steady 250-750 s (a slow +/-0.08 % wander), coast-down to 0.6x
  shaft      1x, 2x, 3x harmonics (imbalance raises 1x, misalignment raises 2x and 3x)
  gear       23-tooth pinion: mesh at 23x with 1x and 2x sidebands, and its 2nd harmonic
  bearing    6205-like geometry (9 balls, d 7.94 mm, D 39.04 mm, 0 deg): BPFO 3.585x, BPFI 5.415x, BSF 2.356x,
             FTF 0.398x shaft speed. A defect is an impulse each time the defect phase wraps (slip jitter,
             inner race amplitude-modulated at 1x), exciting a 6.4 kHz structural resonance.
  noise      broadband Gaussian

Component sizes are set as velocity amplitudes (mm/s) at nominal speed and scale with speed, so RMS velocity
(10-1000 Hz) lands in the ISO 10816/20816 zones a reader expects. Analysis runs in the same pass over the chunks,
on the 480 s steady window: Welch spectrum, envelope spectrum (band-pass 4.8-8 kHz, Hilbert), a spectrogram of
the whole run, and the moments behind the KPI cards.
"""
from __future__ import annotations

import datetime as dt
import os

import numpy as np

MODEL_VERSION = "m1"
FS = 51200
CHUNK = 1_024_000                                   # 20 s
NCHUNK = int(os.environ.get("VIB_CHUNKS", "50"))    # 50 = the full 51.2 M samples; a local run uses fewer
N = CHUNK * NCHUNK
CONDITIONS = ["healthy", "outer", "inner", "imbalance", "misalignment"]
SPEEDS = [1200, 1800, 2400, 3000]
DEFAULT_CONDITION, DEFAULT_RPM = "outer", 1800
BASE_EPOCH = dt.datetime(2026, 12, 3, 8, 0, 0, tzinfo=dt.timezone.utc).timestamp()


def _at(i: int) -> int:                             # a full-size chunk index (of 50) mapped to this run's length
    return int(round(i * NCHUNK / 50))


# chunk indices. At 50 chunks: steady window 260-740 s, resampler slice 400-480 s. A shorter run keeps the
# same shape (run-up, steady, coast-down) squeezed into fewer chunks.
STEADY = (13, 36) if NCHUNK == 50 else (max(0, _at(13)), max(_at(13), _at(37) - 1))
SLICE = (20, 23) if NCHUNK == 50 else (min(NCHUNK - 1, _at(20)), min(NCHUNK - 1, max(_at(20), _at(24) - 1)))
G = 9806.65                                         # mm/s2 per g

# bearing geometry
BALLS, D_BALL, D_PITCH = 9, 7.94, 39.04
_r = D_BALL / D_PITCH
BPFO = BALLS / 2 * (1 - _r)
BPFI = BALLS / 2 * (1 + _r)
BSF = D_PITCH / (2 * D_BALL) * (1 - _r ** 2)
FTF = 0.5 * (1 - _r)
TEETH = 23
RES_HZ, RES_TAU = 6400.0, 0.25e-3
BAND = (4800.0, 8000.0)

# velocity amplitude (mm/s peak) of shaft harmonics, by condition
SHAFT_V = {"healthy": (0.8, 0.3, 0.12), "outer": (0.8, 0.3, 0.12), "inner": (0.8, 0.3, 0.12),
           "imbalance": (5.0, 0.35, 0.12), "misalignment": (1.4, 4.2, 1.1)}
LABELS = {"healthy": "Healthy", "outer": "Outer-race fault", "inner": "Inner-race fault",
          "imbalance": "Imbalance", "misalignment": "Misalignment"}

_k = np.arange(128, dtype=np.float64)
KERNEL = (np.exp(-_k / (RES_TAU * FS)) * np.sin(2 * np.pi * RES_HZ * _k / FS)).astype(np.float64)

NP_WELCH, NP_WF = 16384, 8192
ENV_SEG, ENV_FMAX = 204_800, 1000.0


def speed_ratio(t: np.ndarray) -> np.ndarray:
    t = t * (50.0 / NCHUNK)                         # the profile is defined for 1,000 s; a shorter run is squeezed
    s_up = np.clip(t / 250.0, 0, 1)
    s_dn = np.clip((t - 750.0) / 250.0, 0, 1)
    up = 0.5 + 0.5 * (3 * s_up ** 2 - 2 * s_up ** 3)
    dn = 1 - 0.4 * (3 * s_dn ** 2 - 2 * s_dn ** 3)
    return np.where(t < 250, up, dn) * (1 + 0.0008 * np.sin(2 * np.pi * t / 180.0))


def _hann(n: int) -> np.ndarray:
    return np.hanning(n + 1)[:-1]


class Run:
    """Generates the chunks in order and accumulates the analysis."""

    def __init__(self, cond: str, rpm: int):
        self.cond, self.rpm = cond, rpm
        self.f0 = rpm / 60.0
        self.cyc_shaft = 0.0
        self.cyc_bear = 0.0
        self.tail = np.zeros(len(KERNEL) - 1)
        self.ci = 0
        self.psd = np.zeros(NP_WELCH // 2 + 1)
        self.psd_n = 0
        self.env = np.zeros(ENV_SEG // 2 + 1)
        self.env_n = 0
        self.wf = []
        self.s1 = self.s2 = self.s4 = 0.0
        self.count = 0
        self.peak = 0.0
        self.slice = []
        self.w_welch, self.w_env, self.w_wf = _hann(NP_WELCH), _hann(ENV_SEG), _hann(NP_WF)
        lo, hi = int(BAND[0] * CHUNK / FS), int(BAND[1] * CHUNK / FS)
        self.band = (lo, hi)

    # ------------------------------------------------------------------------------ signal --
    def next_chunk(self) -> np.ndarray:
        ci, n, f0 = self.ci, CHUNK, self.f0
        rng = np.random.default_rng([20261203, CONDITIONS.index(self.cond), self.rpm, ci])
        t = (ci * n + np.arange(n)) / FS
        ratio = speed_ratio(t)
        f = f0 * ratio
        cyc = self.cyc_shaft + np.cumsum(f / FS)
        self.cyc_shaft = float(cyc[-1])
        frac = (cyc % 1.0).astype(np.float32)
        rel = ratio.astype(np.float32)
        f32 = f.astype(np.float32)
        two_pi = np.float32(2 * np.pi)
        y = rng.standard_normal(n, dtype=np.float32) * np.float32(0.08)

        def add(order: float, vel: float, phase: float, speed_pow: float = 1.0):
            amp = np.float32(vel) * rel ** np.float32(speed_pow) * (two_pi * np.float32(order) * f32 / np.float32(G))
            k = int(round(order))
            y[:] += amp * np.sin(two_pi * (np.float32(k) * frac) + np.float32(phase))

        for k, (vel, ph) in enumerate(zip(SHAFT_V[self.cond], (0.3, 1.1, 2.0)), start=1):
            add(k, vel, ph)
        z = TEETH
        add(z, 0.25, 0.7)
        add(z - 1, 0.12, 1.9)
        add(z + 1, 0.12, 0.4)
        add(z - 2, 0.05, 2.6)
        add(z + 2, 0.05, 1.3)
        add(2 * z, 0.09, 0.2)

        if self.cond in ("outer", "inner"):
            r = BPFO if self.cond == "outer" else BPFI
            cb = self.cyc_bear + np.cumsum(f * r / FS)
            prev = np.concatenate(([self.cyc_bear], cb[:-1]))
            self.cyc_bear = float(cb[-1])
            idx = np.nonzero(np.floor(cb) > np.floor(prev))[0]
            period = FS / (f[idx] * r)
            pos = np.clip(idx + np.rint(rng.standard_normal(len(idx)) * 0.015 * period).astype(np.int64), 0, n - 1)
            amp = 1.3 * rel[idx] ** 1.5 * (1 + 0.15 * rng.standard_normal(len(idx)).astype(np.float32))
            if self.cond == "inner":
                amp = amp * (1 + 0.8 * np.cos(two_pi * frac[idx]))
            amp = np.maximum(amp, 0)
            kl = len(KERNEL)
            cols = pos[:, None] + np.arange(kl)[None, :]
            buf = np.bincount(cols.ravel(), weights=(amp[:, None] * KERNEL[None, :]).ravel(), minlength=n + kl)
            y += buf[:n].astype(np.float32)
            y[: kl - 1] += self.tail.astype(np.float32)
            self.tail = buf[n:n + kl - 1].copy()
        self._analyse(y, ci)
        self.ci += 1
        return y

    def time_axis(self, ci: int) -> np.ndarray:
        return BASE_EPOCH + (ci * CHUNK + np.arange(CHUNK)) / FS

    # ---------------------------------------------------------------------------- analysis --
    def _analyse(self, y: np.ndarray, ci: int) -> None:
        # spectrogram of the whole run: 4 columns of 5 s per chunk, 0-8 kHz in 256 bins of 31.25 Hz
        segs = y[: (CHUNK // NP_WF) * NP_WF].reshape(-1, NP_WF) * self.w_wf.astype(np.float32)
        p = np.abs(np.fft.rfft(segs, axis=1)) ** 2
        per = (p.shape[0] - 1) // 4
        for g in range(4):
            col = p[g * per:(g + 1) * per, :1280].mean(axis=0).reshape(256, 5).mean(axis=1)
            self.wf.append(10 * np.log10(col / (FS * np.sum(self.w_wf ** 2)) * 2 + 1e-18))
        if STEADY[0] <= ci <= STEADY[1]:
            y64 = y.astype(np.float64)
            self.s1 += float(y64.sum())
            self.s2 += float((y64 ** 2).sum())
            self.s4 += float((y64 ** 4).sum())
            self.count += len(y)
            self.peak = max(self.peak, float(np.abs(y).max()))
            segs = y[: (CHUNK // NP_WELCH) * NP_WELCH].reshape(-1, NP_WELCH) * self.w_welch.astype(np.float32)
            self.psd += (np.abs(np.fft.rfft(segs, axis=1)) ** 2).sum(axis=0)
            self.psd_n += segs.shape[0]
            Y = np.fft.fft(y64)
            Z = np.zeros(CHUNK, dtype=np.complex128)
            lo, hi = self.band
            Z[lo:hi] = 2 * Y[lo:hi]
            env = np.abs(np.fft.ifft(Z))
            env -= env.mean()
            es = env.reshape(-1, ENV_SEG) * self.w_env
            self.env += (np.abs(np.fft.rfft(es, axis=1)) ** 2).sum(axis=0)
            self.env_n += es.shape[0]
        if SLICE[0] <= ci <= SLICE[1]:
            self.slice.append(y.copy())

    def finish(self) -> dict:
        """Small results: arrays for the tiles and the numbers for the cards."""
        f0 = self.f0
        psd = self.psd / self.psd_n / (FS * np.sum(self.w_welch ** 2)) * 2          # g^2/Hz
        fp = np.arange(len(psd)) * FS / NP_WELCH
        env_amp = np.sqrt(self.env / self.env_n) * 2 / np.sum(self.w_env)           # g
        fe = np.arange(len(env_amp)) * FS / ENV_SEG
        keep_e = fe <= ENV_FMAX
        mean = self.s1 / self.count
        m2 = self.s2 / self.count - mean ** 2
        m4 = self.s4 / self.count  # the signal mean is ~0, so the fourth moment about zero is the central one
        rms = float(np.sqrt(m2))
        kurt = float(m4 / (m2 ** 2))
        df = FS / NP_WELCH
        vel = lambda lo, hi: float(np.sqrt(np.sum(psd[(fp >= lo) & (fp <= hi)] * (G / (2 * np.pi * np.maximum(fp[(fp >= lo) & (fp <= hi)], 1e-9))) ** 2) * df))  # noqa: E731
        v_rms = vel(10, 1000)
        v1, v2 = vel(0.9 * f0, 1.1 * f0), vel(1.9 * f0, 2.1 * f0)
        faults = {}
        for name, r in (("outer-race", BPFO), ("inner-race", BPFI), ("rolling-element", 2 * BSF), ("cage", FTF)):
            best = None
            hits = 0
            for h in (1, 2, 3):
                fc = h * r * f0
                if fc > ENV_FMAX - 5:
                    continue
                w = (fe >= fc * 0.995) & (fe <= fc * 1.005)
                floor = float(np.median(env_amp[(fe >= fc - 15) & (fe <= fc + 15)]))
                j = int(np.argmax(np.where(w, env_amp, -1)))
                snr = float(env_amp[j] / max(floor, 1e-12))
                if snr > 4:
                    hits += 1
                if best is None or snr > best[0]:
                    best = (snr, float(fe[j]), h)
            faults[name] = (best[0], best[1], best[2], hits)
        return {"psd_f": fp, "psd": psd, "env_f": fe[keep_e], "env": env_amp[keep_e],
                "wf": np.asarray(self.wf, dtype=np.float32),
                "kpi": {"v_rms": v_rms, "v1": v1, "v2": v2, "rms_g": rms, "peak_g": self.peak,
                        "crest": self.peak / rms, "kurtosis": kurt, "faults": faults,
                        "f0": f0, "rpm": self.rpm, "condition": self.cond}}


# ----------------------------------------------------------------------------------- reading --
def zone(v_rms: float) -> str:
    """ISO 10816-1 class II (15-75 kW, rigid or flexible): A < 1.12, B < 2.8, C < 7.1 mm/s RMS."""
    return "A" if v_rms < 1.12 else "B" if v_rms < 2.8 else "C" if v_rms < 7.1 else "D"


ZONE_TEXT = {"A": "newly commissioned machines", "B": "acceptable for long-term operation",
             "C": "unsatisfactory for long-term operation", "D": "damage likely"}


def diagnosis(k: dict) -> str:
    f0 = k["f0"]
    fault, (snr, f, h, hits) = max(((n, v) for n, v in k["faults"].items()), key=lambda it: it[1][0])
    if snr > 6 and hits >= 2 and fault in ("outer-race", "inner-race", "rolling-element"):
        base = {"outer-race": BPFO, "inner-race": BPFI, "rolling-element": 2 * BSF}[fault]
        sym = {"outer-race": "BPFO", "inner-race": "BPFI", "rolling-element": "2xBSF"}[fault]
        return (f"{fault.capitalize()} defect: envelope peak at {f:.1f} Hz, {f / f0:.2f}x shaft speed ({sym} {base:.3f}x), "
                f"{hits} of 3 harmonics present, the strongest {20 * np.log10(snr):.0f} dB above the floor. "
                f"Overall RMS velocity is {k['v_rms']:.1f} mm/s: the defect is found in the envelope, not in the overall level.")
    v1, v2 = k["v1"], k["v2"]
    if max(v1, v2) > 1.8:
        if v2 > 1.2 * v1:
            return (f"Misalignment: 2x shaft speed ({2 * f0:.1f} Hz) dominates at {v2:.1f} mm/s RMS, above 1x at {v1:.1f}. "
                    "No bearing defect frequency stands out in the envelope.")
        return (f"Imbalance: 1x shaft speed ({f0:.1f} Hz) dominates at {v1:.1f} mm/s RMS, with 2x at {v2:.1f}. "
                "No bearing defect frequency stands out in the envelope.")
    return (f"No dominant fault signature. 1x is {v1:.1f} mm/s RMS, 2x {v2:.1f}, and no bearing defect frequency "
            "stands out in the envelope spectrum.")
