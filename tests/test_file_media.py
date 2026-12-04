import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import wave

from dictate import main
from dictation.api import validate_wav
from dictation.file_media import wav_for_transcription


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is required for file-media integration")
class FileMedia(unittest.TestCase):
    def setUp(self):
        self.workspace = tempfile.TemporaryDirectory()
        self.addCleanup(self.workspace.cleanup)
        self.video = Path(self.workspace.name) / "synthetic clip.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:s=96x96:r=10",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                        "-t", "2", "-c:v", "mpeg4", "-c:a", "aac", str(self.video)], check=True)

    def test_cli_passes_only_normalized_audio_to_existing_api(self):
        stdout = io.StringIO()
        with patch("dictation.native.credential_read", return_value="test-key"), \
             patch("dictation.api.Transcriber") as api, contextlib.redirect_stdout(stdout):
            api.return_value.transcribe.return_value = "Croatian test: \u010cestitka"
            code = main(["--transcribe-file", str(self.video), "--start", "0.5", "--duration", "1",
                         "--model", "gpt-transcribe", "--terms", "Example"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue()), {"status": "transcribed", "text": "Croatian test: \u010cestitka"})
        (data, key), options = api.return_value.transcribe.call_args
        self.assertEqual((key, options), ("test-key", {"terms": "Example", "model": "gpt-transcribe"}))
        validate_wav(data)
        with wave.open(io.BytesIO(data), "rb") as reader:
            self.assertEqual((reader.getnchannels(), reader.getframerate(), reader.getnframes()), (1, 16000, 16000))

    def test_rejects_oversize_decoded_audio(self):
        with patch("dictation.file_media.MAX_FRAMES", 16000):
            with self.assertRaisesRegex(ValueError, "exceeds one API request"):
                wav_for_transcription(self.video)

    def test_missing_audio_fails_before_api_call(self):
        silent = self.video.with_name("no-audio.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.video), "-map", "0:v:0", "-c", "copy", str(silent)], check=True)
        stdout = io.StringIO()
        with patch("dictation.native.credential_read", return_value="test-key"), \
             patch("dictation.api.Transcriber") as api, contextlib.redirect_stdout(stdout):
            code = main(["--transcribe-file", str(silent), "--model", "gpt-transcribe"])
        self.assertEqual(code, 1)
        self.assertIn("could not extract an audio track", json.loads(stdout.getvalue())["error"])
        api.assert_not_called()
