"""Prepare an explicitly selected local media file for one API request."""
from pathlib import Path
import shutil
import subprocess

from .api import MAX_UPLOAD_BYTES
from .audio import CHANNELS, SAMPLE_RATE, SAMPLE_WIDTH, pcm_to_wav

FRAME_BYTES = CHANNELS * SAMPLE_WIDTH
MAX_FRAMES = (MAX_UPLOAD_BYTES - 44) // FRAME_BYTES


def wav_for_transcription(path: Path, *, start: float = 0, duration: float | None = None) -> bytes:
    path = path.resolve()
    if not path.is_file():
        raise ValueError("Choose an existing local media file.")
    if path.suffix.lower() == ".wav" and not start and duration is None:
        # Preserve the direct PCM WAV route, bounding reads even if the file grows.
        with path.open("rb") as source:
            wav = source.read(MAX_UPLOAD_BYTES + 1)
        if len(wav) > MAX_UPLOAD_BYTES:
            raise ValueError("The WAV exceeds the 25 MB upload limit. Use --duration to select a shorter segment.")
        return wav

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ValueError("FFmpeg on PATH is required to extract audio from video or other media.")
    limit = (MAX_FRAMES + 1) / SAMPLE_RATE
    args = [ffmpeg, "-v", "error", "-nostdin", "-protocol_whitelist", "file,pipe"]
    if start:
        args += ["-ss", str(start)]
    args += ["-i", str(path), "-map", "0:a:0", "-vn", "-sn", "-dn",
             "-ac", str(CHANNELS), "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le",
             "-t", str(limit if duration is None else min(duration, limit)), "-f", "s16le", "pipe:1"]
    try:
        result = subprocess.run(args, timeout=180, capture_output=True)
    except subprocess.TimeoutExpired:
        raise ValueError("FFmpeg took too long to read the selected media. Try a shorter segment.") from None
    if result.returncode or not result.stdout:
        raise ValueError("FFmpeg could not extract an audio track from the selected file or range.")
    if len(result.stdout) > MAX_FRAMES * FRAME_BYTES:
        raise ValueError("Decoded audio exceeds one API request (about 13 minutes). Select a segment with --start and --duration.")
    return pcm_to_wav(result.stdout)
