#!/usr/bin/env python3
"""deconv_virt.py — Laurie sweep deconvolution + MIMO virtualizer differential (stage 4).

Capture design: Laurie's endpoint (reference APO active) is loopback-recorded while
sweep_L16 / sweep_R16 play (L-only / R-only excitation), in two svirt states:
  ON  = output-mode-partial-surround-virtualizer-enable 1 (current)
  OFF = same key 0
Per excitation, the 2 output channels give Y_on / Y_off (2x2 per bin, row=out ch,
col=excitation). Virtualizer response:  V(f) = Y_on(f) . inv(X_off(f))  (2x2).
Upstream (GEQ/dialog/leveller) and downstream (limiter ~transparent at -12 dBFS)
cancel in the differential; what remains is the virtualizer stage.

Modes:
  sanity          ON captures vs sweep_ref16 -> stack-response stats
  diff            ON+OFF -> V(f) per bin -> 4 IRs -> RedDot_Virt_MIMO.irs (4ch f32)
  irstats <file>  inspect an IR wav (energy, peaks)
"""
import sys
import wave
from pathlib import Path

import numpy as np

FS = 48000
CAP = Path("/home/chad/reddot-port/out/capture")
OUTDIR = Path("/home/chad/reddot-port/out/pipewire-confd-personalize")
IR_PATH = OUTDIR / "RedDot_Virt_MIMO.irs"
N_IR = 8192          # taps kept in the MIMO IR (~171 ms).  4096 was too short:
                     # a 60 Hz-band-limited response rings ~2400 samples past the
                     # burst (ends @3072) and the band-edge sinc tails ran outside
                     # the window (46-89% spectral error vs V).
F0, F1 = 60.0, 20000.0   # sweep band (make_sweeps.py): V is only measurable in-band
REF = "sweep_ref2.wav"   # tap-aligned reference: sweep minus the 500 ms pre-roll
                         # (playrec v4+ starts playback 500 ms before the tap attaches)
# R-pair alignment (2026-12-18): xcorr lag onL/offL = +2048 (virtualizer latency),
# but onR/offR = -22528 -- the ON R run's tap attached ~0.512 s earlier relative
# to playback than the OFF R run's (playrec attach jitter).  Net misalignment vs
# the L pair = 24576 samples.  Uncorrected, both R-excited ON captures deconvolve
# to ~100% negative-time "chunk" (the 1/det kernel smears a 0.47 s-shifted sweep
# into a 10.9 s pre-ring) and both R-exc forward predictions collapse to 0 dB.
# Delaying onR by ALIGN_R aligns the pair: all four predictions -29.6..-35.7 dB,
# same-channel chunk 0.02-0.06%, burst 0.83 @2048.
ALIGN_R = 24576


def read_wav(path: Path):
    """Manual RIFF parse — wave module rejects IEEE-float (tag 3). Returns (data, fs)."""
    blob = path.read_bytes()
    pos, fmt, data = 12, None, None
    while pos + 8 <= len(blob):
        cid = blob[pos:pos + 4]
        csz = int.from_bytes(blob[pos + 4:pos + 8], "little")
        if cid == b"fmt ":
            fmt = blob[pos + 8:pos + 8 + csz]
        elif cid == b"data":
            data = blob[pos + 8:pos + 8 + csz]
        pos += 8 + csz + (csz & 1)
    tag = int.from_bytes(fmt[0:2], "little")
    nch = int.from_bytes(fmt[2:4], "little")
    fs = int.from_bytes(fmt[4:8], "little")
    sw = int.from_bytes(fmt[14:16], "little")
    if tag == 3 and sw == 32:
        arr = np.frombuffer(data, dtype="<f4")
    elif tag == 1 and sw == 16:
        arr = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
    elif tag == 1 and sw == 24:
        b = np.frombuffer(data, dtype=np.uint8).reshape(-1, 3)
        v = (b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8)
             | (b[:, 2].astype(np.int32) << 16))
        arr = np.where(v & 0x800000, v | ~0xFFFFFF, v).astype(np.float32) / 2**23
    else:
        raise SystemExit(f"{path}: fmt tag {tag} sw {sw} unsupported")
    arr = arr.reshape(-1, nch) if nch > 1 else arr.reshape(-1, 1)
    return arr, fs


def write_wav4(path: Path, ir: np.ndarray) -> None:
    """ir: (n, 4) float32 -> 4ch float WAV."""
    import struct
    ir = np.ascontiguousarray(ir, dtype=np.float32)
    n, nch = ir.shape
    data = ir.tobytes()
    with open(path, "wb") as fh:
        fh.write(b"RIFF")
        fh.write(struct.pack("<I", 36 + len(data)))
        fh.write(b"WAVE")
        fh.write(b"fmt ")
        fh.write(struct.pack("<IHHIIHH", 16, 3, nch, FS, FS * nch * 4, nch * 4, 32))
        fh.write(b"data")
        fh.write(struct.pack("<I", len(data)))
        fh.write(data)
    print(f"IR  : {path}  ({n} taps, {nch}ch)")


def onset_of(rec: np.ndarray, thresh: float = 0.01) -> int:
    mag = np.abs(rec).max(axis=1)
    idx = np.where(mag > thresh)[0]
    return int(idx[0]) if len(idx) else 0


def deconv_mimo(y: np.ndarray, x: np.ndarray, nfft: int):
    """Return rfft-domain H = Y * conj(X)/(|X|^2+eps) for each channel of y vs x (mono)."""
    Y = np.fft.rfft(y, nfft)
    X = np.fft.rfft(x, nfft)
    pxx = np.abs(X) ** 2
    eps = 1e-7 * pxx.mean() + 1e-30
    return Y * np.conj(X) / (pxx + eps)


def mode_sanity() -> None:
    ref, _fs = read_wav(CAP / REF)
    ref = ref[:, 0]
    for exc, tag in (("L", "cap_on_L.wav"), ("R", "cap_on_R.wav")):
        rec, _fs = read_wav(CAP / tag)
        # onset: moving RMS (50 ms) crosses 10% of its max
        win = 2400
        mono = np.abs(rec).max(axis=1)
        mov = np.convolve(mono, np.ones(win) / win, mode="valid")
        thr = 0.1 * mov.max()
        on = int(np.where(mov > thr)[0][0]) + win // 2
        nfft = 1 << (len(rec) + len(ref)).bit_length()
        print(f"[{tag}] samples={len(rec)} onset={on} ({on/FS*1000:.0f} ms) nfft={nfft}")
        print(f"  raw level: max|rec|={mono[on:on+576000].max():.4f}  max|movrms|={mov.max():.4f}")
        energies = []
        for outch, name in ((0, "same"), (1, "cross")):
            H = deconv_mimo(rec[:, outch], ref, nfft)
            h = np.fft.irfft(H, nfft)
            w0 = on - 1024
            seg = h[w0: w0 + 32768]
            e = np.sum(seg ** 2)
            energies.append(e)
            # top peaks (non-max-suppressed: 512-sample exclusion)
            a = np.abs(seg)
            peaks = []
            for _ in range(8):
                i = int(np.argmax(a))
                peaks.append((i, a[i]))
                lo, hi = max(0, i - 512), min(len(a), i + 513)
                a[lo:hi] = 0
            pk_txt = ", ".join(f"{i/FS*1000:+.1f}ms/{v:.4f}" for i, v in peaks)
            print(f"  out{'LR'[outch]}: energy={e:.5f} peaks: {pk_txt}")
        print(f"  cross/same: {energies[1]/max(energies[0],1e-12)*100:.1f}%")


def mode_diff() -> None:
    ref, _fs = read_wav(CAP / REF)
    ref = ref[:, 0]
    onL, _fs = read_wav(CAP / "cap_on_L.wav")
    onR, _fs = read_wav(CAP / "cap_on_R.wav")
    offL, _fs = read_wav(CAP / "cap_off_L.wav")
    offR, _fs = read_wav(CAP / "cap_off_R.wav")
    n = min(len(onL), len(onR), len(offL), len(offR))
    nfft = 1 << (n + len(ref)).bit_length()
    onL, onR, offL, offR = onL[:n], onR[:n], offL[:n], offR[:n]
    # R-pair alignment: delay onR by ALIGN_R samples (see constant docstring).
    # Prepend zeros, drop the (silent) tail -- the sweep ends ~12 s into a
    # 12.98 s capture, so nothing of substance is lost.
    onR_a = np.zeros_like(onR)
    onR_a[ALIGN_R:] = onR[:n - ALIGN_R]
    onR = onR_a
    print(f"R-pair alignment: onR delayed {ALIGN_R} samples ({ALIGN_R/FS*1000:.0f} ms)")
    # onset: play-first captures start MID-sweep (tap attaches 500 ms in), so
    # audio is present at sample 0. A rise-detector misreads this (the sweep
    # starts at 77 Hz, low amplitude) — check head energy directly instead.
    head = float(np.sqrt(np.mean(onL[:9600] ** 2)))
    if head > 1e-3:
        on = 0
    else:
        win = 2400
        mono = np.abs(onL).max(axis=1)
        mov = np.convolve(mono, np.ones(win) / win, mode="valid")
        on = int(np.where(mov > 0.1 * mov.max())[0][0]) + win // 2
    print(f"nfft={nfft} onset={on} ({on/FS*1000:.0f} ms) head_rms={head:.5f}")

    # Y[b, out, exc] — rfft along TIME (axis=0) of each excitation column,
    # stacked so einsum sees (bin, i, j). (v1 stacked (n,2) and let rfft pad
    # the channel axis -> 4.75 TiB allocation.)
    Y = np.stack([np.fft.rfft(np.stack([onL[:, 0], onR[:, 0]], axis=1), nfft, axis=0),
                  np.fft.rfft(np.stack([onL[:, 1], onR[:, 1]], axis=1), nfft, axis=0)], axis=1)
    X = np.stack([np.fft.rfft(np.stack([offL[:, 0], offR[:, 0]], axis=1), nfft, axis=0),
                  np.fft.rfft(np.stack([offL[:, 1], offR[:, 1]], axis=1), nfft, axis=0)], axis=1)
    # per-bin 2x2 inverse of X (rows=out ch, cols=excitation): Xinv = adj(X)/det
    a, b, c, d = X[:, 0, 0], X[:, 0, 1], X[:, 1, 0], X[:, 1, 1]
    det = a * d - b * c
    mag = np.abs(det)
    eps = 1e-7 * mag.mean() + 1e-30
    det_r = np.where(mag > 1e-6 * mag.max(), det, np.inf)  # guard near-zero det
    Xinv = np.stack([np.stack([d, -b], axis=-1), np.stack([-c, a], axis=-1)], axis=1) / det_r[:, None, None]
    # V = Y . Xinv  (2x2 matmul per bin)
    V = np.einsum("bij,bjk->bik", Y, Xinv)
    print(f"det guard: bins with |det|<1e-6*max: {(mag < 1e-6*mag.max()).sum()}/{len(mag)}")

    # ---- band mask: V is only measurable inside the sweep band [F0, F1].
    # Outside it |det| is small-but-not-zero (endpoint turn-on transient +
    # noise floor), so V = garbage * adj/det — measured rms|V| = 1.09 at
    # 0-60 Hz, in-band-sized!  The transient is slow (800-48k-sample periods)
    # and spreads over the whole window: the 4096-tap window can't hold it
    # (21% of h energy landed at [2^20, ...)), rfft(windowed IR) differed
    # from V by 0.66-1.6, and the time-domain forward check for R excitation
    # collapsed (t1 = -t2, pred ~ 0).  Zero out-of-band bins, small guard.
    b0 = max(1, int(F0 * nfft / FS) - 8)
    b1 = min(nfft // 2, int(F1 * nfft / FS) + 8)
    print(f"DBG pre-mask: Y rms in-band={np.sqrt(np.mean(np.abs(Y[b0:b1,0,0])**2)):.4f} "
          f"X rms={np.sqrt(np.mean(np.abs(X[b0:b1,0,0])**2)):.4f} "
          f"V rms={np.sqrt(np.mean(np.abs(V[b0:b1,0,0])**2)):.4f}")
    V[:b0, :, :] = 0.0      # bins are axis 0!  (V[:, :b0, :] would slice the size-2
    V[b1:, :, :] = 0.0      # axis and clamp to full -> wipe everything)
    # cosine ramps (+-128 bins) centered on each band edge: a hard step at 60 Hz
    # puts 1/t sinc tails (800-sample period) across the whole window -- measured
    # 46% of a 4096-windowed column's spectral energy lost to them.  Smooth edges
    # decay ~1/t^3 instead.
    R = 128
    m = np.ones(nfft // 2 + 1)
    lo, hi = max(1, b0 - R), min(nfft // 2 + 1, b0 + R)
    m[lo:hi] = 0.5 * (1 - np.cos(np.pi * (np.arange(hi - lo) + 1) / (hi - lo + 1)))
    lo, hi = max(1, b1 - R), min(nfft // 2 + 1, b1 + R)
    m[lo:hi] *= 0.5 * (1 + np.cos(np.pi * (np.arange(hi - lo) + 1) / (hi - lo + 1)))
    V *= m[:, None, None]
    print(f"band mask: kept bins [{b0}, {b1}) of {nfft//2+1}, ramp {R} bins")
    print(f"DBG V{V.shape} in-band rms|V00|={np.sqrt(np.mean(np.abs(V[b0:b1,0,0])**2)):.4f}")

    # IRs: V[out, exc] -> time domain
    cols = []
    for oi in (0, 1):
        for ei in (0, 1):
            h = np.fft.irfft(V[:, oi, ei], nfft)
            print(f"DBG h({oi},{ei}) rms[0:4096]={np.sqrt(np.mean(h[:4096]**2)):.6f} maxV={np.abs(V[b0:b1,oi,ei]).max():.4f}")
            w0 = max(0, on - 512)
            seg = h[w0: w0 + N_IR].copy()
            # tail fade (last 256 samples) + DC/gain check
            seg[-512:] *= np.linspace(1.0, 0.0, 512)
            cols.append(seg)
            # wide-window diagnostics: where does the response energy live?
            segw = h[w0: w0 + 32768]
            ew = np.sum(segw ** 2)
            b = [np.sum(segw[i:j] ** 2) for i, j in
                 ((0, 1024), (1024, 2048), (2048, 3072), (3072, 4096), (4096, 32768))]
            print(f"  wide {'LR'[oi]}{'LR'[ei]}: e32k={ew:.5f} in4096={sum(b[:4])/max(ew,1e-12)*100:.1f}% "
                  f"buckets=" + ",".join(f"{x/max(ew,1e-12)*100:.1f}%" for x in b))
    ir = np.stack(cols, axis=1)  # (N_IR, 4): [LL, LR(outL from R exc), RL, RR]
    # column meaning: ch0 = L->L, ch1 = R->L, ch2 = L->R, ch3 = R->R
    names = ["L->L", "R->L", "L->R", "R->R"]
    for i, nm in enumerate(names):
        col = ir[:, i]
        e = np.sum(col ** 2)
        pk = int(np.argmax(np.abs(col)))
        dc = col.sum()
        print(f"  {nm}: energy={e:.5f} peak@{pk} ({pk/FS*1000:+.2f} ms) dc_sum={dc:+.4f}")
    # cross ratio check
    e_ll = np.sum(ir[:, 0] ** 2) + np.sum(ir[:, 3] ** 2)
    e_lr = np.sum(ir[:, 1] ** 2) + np.sum(ir[:, 2] ** 2)
    print(f"  cross/same: {e_lr/max(e_ll,1e-12)*100:.1f}%")
    write_wav4(IR_PATH, ir)


def mode_irstats(path: str) -> None:
    ir, _fs = read_wav(Path(path))
    print(f"{path}: {ir.shape}")
    for i in range(ir.shape[1]):
        col = ir[:, i]
        e = np.sum(col ** 2)
        pk = int(np.argmax(np.abs(col)))
        print(f"  ch{i}: energy={e:.5f} peak@{pk} ({pk/FS*1000:+.2f} ms) dc={col.sum():+.4f}")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "sanity"
    if mode == "sanity":
        mode_sanity()
    elif mode == "diff":
        mode_diff()
    elif mode == "irstats":
        mode_irstats(sys.argv[2])
    else:
        raise SystemExit(f"unknown mode {mode}")