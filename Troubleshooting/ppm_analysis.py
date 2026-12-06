#!/usr/bin/env python3
"""Capture a known CW tone with rtl_sdr and estimate combined TX/RX offset."""
import argparse
import subprocess
from pathlib import Path

import numpy as np

TONE_OFFSET_HZ = 100_000.0  # Must match TONE_OFFSET_HZ in tone_ppm.py
DEFAULT_CENTER_FREQ = 1_575_420_000
DEFAULT_SAMPLE_RATE = 2_500_000
DEFAULT_DURATION = 10
DEFAULT_GAIN = 1
DEFAULT_RTL_PPM = 0


def capture_iq(capture_file: Path, sample_rate: float, center_freq: float,
               duration: float, gain: float, rtl_ppm: float) -> None:
    """Use rtl_sdr to record a fresh capture before analysis."""
    total_samples = int(sample_rate * duration)
    command = [
        "rtl_sdr",
        "-f", str(int(center_freq)),
        "-s", str(int(sample_rate)),
        "-g", str(gain),
        "-p", str(rtl_ppm),
        "-n", str(total_samples),
        str(capture_file),
    ]
    print("Capturing the calibration tone with RTL-SDR...")
    print(f"Center: {center_freq / 1e6:.6f} MHz | Sample rate: {sample_rate / 1e6:.3f} MS/s")
    print(f"Duration: {duration:g} s | RTL PPM setting: {rtl_ppm:g}")
    try:
        subprocess.run(command, check=True)
    except FileNotFoundError as exc:
        raise RuntimeError("rtl_sdr was not found; install the RTL-SDR tools and retry.") from exc
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"RTL-SDR capture failed with exit code {exc.returncode}.") from exc


def analyze_capture(capture_file: Path, sample_rate: float, center_freq: float) -> None:
    raw = np.fromfile(capture_file, dtype=np.uint8)
    if len(raw) == 0:
        raise RuntimeError(f"Capture file is empty: {capture_file}")
    if len(raw) % 2:
        raise RuntimeError("Capture has an odd byte count; expected interleaved I/Q bytes.")

    # rtl_sdr writes unsigned 8-bit interleaved I/Q, centered near 127.5.
    iq = raw.astype(np.float32) - 127.5
    samples = iq[0::2] + 1j * iq[1::2]

    clipped = np.count_nonzero((raw == 0) | (raw == 255))
    clip_pct = 100 * clipped / len(raw)
    if clip_pct > 0.1:
        print(f"WARNING: {clip_pct:.2f}% of samples are at 0 or 255; the receiver may be clipping.")

    n = len(samples)
    window = np.hanning(n)
    spectrum = np.fft.fftshift(np.fft.fft(samples * window))
    freqs = np.fft.fftshift(np.fft.fftfreq(n, d=1 / sample_rate))

    search_mask = np.abs(freqs - TONE_OFFSET_HZ) < sample_rate * 0.05
    dc_exclude = np.abs(freqs) < 2_000
    search_spectrum = np.where(search_mask & ~dc_exclude, np.abs(spectrum), 0)
    peak_idx = np.argmax(search_spectrum)
    if search_spectrum[peak_idx] == 0:
        raise RuntimeError("Could not find the expected +100 kHz tone in the capture.")

    peak_freq_found = freqs[peak_idx]
    offset_hz = peak_freq_found - TONE_OFFSET_HZ
    peak_mag = np.abs(spectrum[peak_idx])
    noise_floor = np.median(np.abs(spectrum[~dc_exclude]))
    snr_db = 20 * np.log10((peak_mag + 1e-12) / (noise_floor + 1e-12))
    ppm_equivalent = (offset_hz / center_freq) * 1e6

    print(f"\nCapture: {capture_file} ({len(raw):,} bytes)")
    print(f"Tone expected at +{TONE_OFFSET_HZ / 1e3:.0f} kHz, found at {peak_freq_found / 1e3:+.3f} kHz")
    print(f"Residual frequency offset: {offset_hz:+.1f} Hz")
    print(f"Peak SNR above median noise floor: {snr_db:.1f} dB")
    print(f"Equivalent combined HackRF + RTL-SDR error: {ppm_equivalent:+.2f} ppm")
    print("This is the residual for the current RTL -p setting; adjust it and recapture to verify the direction.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Capture a +100 kHz calibration tone with rtl_sdr and estimate combined oscillator offset."
    )
    parser.add_argument("--capture-file", type=Path,
                        default=Path(__file__).resolve().parent / "ppm_capture.bin",
                        help="RTL-SDR output file (default: Troubleshooting/ppm_capture.bin)")
    parser.add_argument("--sample-rate", type=float, default=DEFAULT_SAMPLE_RATE)
    parser.add_argument("--center-freq", type=float, default=DEFAULT_CENTER_FREQ)
    parser.add_argument("--duration", type=float, default=DEFAULT_DURATION,
                        help="Capture length in seconds (default: 10)")
    parser.add_argument("--gain", type=float, default=DEFAULT_GAIN,
                        help="RTL-SDR gain in dB (default: 1)")
    parser.add_argument("--rtl-ppm", type=float, default=DEFAULT_RTL_PPM,
                        help="RTL-SDR -p correction used during this capture (default: -2)")
    args = parser.parse_args()

    args.capture_file.parent.mkdir(parents=True, exist_ok=True)
    capture_iq(args.capture_file, args.sample_rate, args.center_freq,
               args.duration, args.gain, args.rtl_ppm)
    analyze_capture(args.capture_file, args.sample_rate, args.center_freq)


if __name__ == "__main__":
    main()
