#!/usr/bin/env python3
"""Compare signed interleaved int8 IQ level and headroom, streaming large files."""
import argparse
from pathlib import Path

import numpy as np

CHUNK_BYTES = 16 * 1024 * 1024
FULL_SCALE = 127.0


def analyze(path: Path) -> dict:
    sums = np.zeros(2, dtype=np.float64)
    sums_sq = np.zeros(2, dtype=np.float64)
    count = clipped_components = 0
    peak_component = peak_complex = 0.0
    peak_sample = (0, 0)

    with path.open("rb") as f:
        while chunk := f.read(CHUNK_BYTES):
            if len(chunk) % 2:
                raise ValueError(f"{path} has an odd byte count; expected interleaved I/Q.")
            iq = np.frombuffer(chunk, dtype=np.int8).reshape(-1, 2).astype(np.float64)
            sums += iq.sum(axis=0)
            sums_sq += np.square(iq).sum(axis=0)
            count += iq.shape[0]
            clipped_components += np.count_nonzero((iq == -128) | (iq == 127))
            absmax = np.max(np.abs(iq))
            if absmax > peak_component:
                peak_component = absmax
            magnitudes_sq = np.square(iq).sum(axis=1)
            idx = int(np.argmax(magnitudes_sq))
            local_peak = float(np.sqrt(magnitudes_sq[idx]))
            if local_peak > peak_complex:
                peak_complex = local_peak
                peak_sample = (int(iq[idx, 0]), int(iq[idx, 1]))

    if count == 0:
        raise ValueError(f"{path} is empty.")
    means = sums / count
    variances = np.maximum(sums_sq / count - np.square(means), 0)
    rms = np.sqrt(sums_sq / count)
    power = float(sums_sq.sum() / count)
    component_rms_dbfs = 20 * np.log10(np.maximum(rms, 1e-12) / FULL_SCALE)
    return {
        "path": path,
        "bytes": count * 2,
        "samples": count,
        "means": means,
        "rms": rms,
        "std": np.sqrt(variances),
        "power": power,
        "dbfs": component_rms_dbfs,
        "peak_component": peak_component,
        "peak_complex": peak_complex,
        "peak_sample": peak_sample,
        "clipped_components": clipped_components,
        "clip_pct": 100 * clipped_components / (2 * count),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path, help="Signed int8 interleaved IQ files")
    args = parser.parse_args()
    files = args.files or [
        Path("../IQFiles/gpssim.bin"),
        Path("../IQFiles/rtl_gps_l1_signed.bin"),
    ]

    results = [analyze(p) for p in files]
    for r in results:
        print(f"\n{r['path']}")
        print(f"  Size / complex samples: {r['bytes']:,} bytes / {r['samples']:,}")
        print(f"  Mean I/Q (DC):          {r['means'][0]:+.3f} / {r['means'][1]:+.3f} counts")
        print(f"  RMS I/Q:                {r['rms'][0]:.3f} / {r['rms'][1]:.3f} counts")
        print(f"  AC standard deviation:  {r['std'][0]:.3f} / {r['std'][1]:.3f} counts")
        print(f"  Avg I+Q power:          {r['power']:.3f} count^2 / complex sample")
        print(f"  RMS I/Q level:          {r['dbfs'][0]:.2f} / {r['dbfs'][1]:.2f} dBFS per component")
        print(f"  Peak |I+jQ|:            {r['peak_complex']:.1f} counts at {r['peak_sample']}")
        print(f"  Component rail samples: {r['clipped_components']:,} ({r['clip_pct']:.6f}%)")

    if len(results) == 2:
        a, b = results
        delta_db = 10 * np.log10(max(b["power"], 1e-30) / max(a["power"], 1e-30))
        print(f"\nReceived vs simulated total digital power: {delta_db:+.2f} dB")
        print("This is total ADC sample power, including RTL-SDR noise; it is not an absolute RF power measurement or satellite-only C/N0.")


if __name__ == "__main__":
    main()
