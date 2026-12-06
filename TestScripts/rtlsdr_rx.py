
import subprocess
from pathlib import Path

import numpy as np

# -----------------------------
# Capture configuration
# -----------------------------
CENTER_FREQ = 1_575_420_000  # GPS L1 (Hz)
SAMPLE_RATE = 2_500_000      # 2.5 MS/s
DURATION = 100                # seconds 
GAIN = 20                    # dB; adjust to supported tuner gain
FREQ_CORRECTION = 1          # PPM
OUTPUT_FILE = Path("./../IQFiles/rtl_gps_l1_txoff.bin")
SIGNED_OUTPUT_FILE = OUTPUT_FILE.with_name("rtl_gps_l1_signed.bin")
CONVERSION_CHUNK_BYTES = 16 * 1024 * 1024


def convert_to_signed_iq(input_file: Path, output_file: Path) -> int:
    """Convert interleaved unsigned 8-bit IQ samples to signed 8-bit IQ."""
    bytes_converted = 0
    with input_file.open("rb") as source, output_file.open("wb") as destination:
        while chunk := source.read(CONVERSION_CHUNK_BYTES):
            # Subtracting 128 in uint8 arithmetic is equivalent to XOR 0x80.
            # This preserves the signed two's-complement byte representation.
            signed_bytes = np.frombuffer(chunk, dtype=np.uint8) ^ 0x80
            destination.write(signed_bytes.tobytes())
            bytes_converted += len(chunk)
    return bytes_converted


def main():
    total_samples = SAMPLE_RATE * DURATION

    command = [
        "rtl_sdr",
        "-f", str(CENTER_FREQ),
        "-s", str(SAMPLE_RATE),
        "-g", str(GAIN),
        "-p", str(FREQ_CORRECTION),
        "-n", str(total_samples),
        str(OUTPUT_FILE),
    ]

    print("Starting RTL-SDR capture...")
    print(f"Frequency:   {CENTER_FREQ / 1e6:.3f} MHz")
    print(f"Sample rate: {SAMPLE_RATE / 1e6:.2f} MS/s")
    print(f"Duration:    {DURATION} seconds")
    print(f"Output:      {OUTPUT_FILE}")

    try:
        subprocess.run(command, check=True)

    except FileNotFoundError:
        raise RuntimeError(
            "rtl_sdr was not found. Install it with: brew install librtlsdr"
        )

    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            f"RTL-SDR capture failed: exit code {exc.returncode}"
        ) from exc

    print("\nCapture complete.")
    print(f"File size: {OUTPUT_FILE.stat().st_size:,} bytes")
    print(f"Expected size: {2 * total_samples:,} bytes")

    bytes_converted = convert_to_signed_iq(OUTPUT_FILE, SIGNED_OUTPUT_FILE)
    print("\nSigned IQ conversion complete.")
    print(f"Converted: {bytes_converted:,} bytes")
    print(f"Output:    {SIGNED_OUTPUT_FILE}")


if __name__ == "__main__":
    main()
