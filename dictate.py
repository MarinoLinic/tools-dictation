"""Desktop launcher and bounded maintenance commands. Never prints credentials."""
import argparse
import json
import math
import os
from pathlib import Path
import sys
from dictation import __version__


def main(argv=None):
    # Normal shell and double-click entry points use the isolated GUI runtime.
    runtime = Path(__file__).resolve().parent/'.venv/Scripts/python.exe'
    if runtime.exists() and Path(sys.prefix).resolve() != runtime.parent.parent.resolve():
        os.execv(str(runtime), [str(runtime), str(Path(__file__).resolve()), *(sys.argv[1:] if argv is None else argv)])
    parser = argparse.ArgumentParser(description='Push-to-talk dictation for Windows text fields.')
    parser.add_argument('--version', action='version', version='Dictation '+__version__)
    parser.add_argument('--check', action='store_true', help='check runtime, credential presence and microphones without recording')
    parser.add_argument('--import-key-file', type=Path, help='save a privately delivered key in Windows Credential Manager')
    parser.add_argument('--transcribe-file', type=Path, help='transcribe an explicitly selected local video or audio file (OpenAI API)')
    parser.add_argument('--start', type=float, default=0, metavar='SECONDS', help='start offset for file transcription')
    parser.add_argument('--duration', type=float, metavar='SECONDS', help='duration of the file segment to transcribe')
    parser.add_argument('--terms', default='')
    parser.add_argument('--model', help='OpenAI file transcription model ID; otherwise use saved Settings')
    parser.add_argument('--quit', action='store_true', help='close this helper only')
    parser.add_argument('--background', action='store_true', help='start with controls hidden in the tray')
    parser.add_argument('--config-dir', type=Path)
    parser.add_argument('--recovery-dir', type=Path, help='explicit recovery root; GUI backups otherwise use the local profile')
    parser.add_argument('--credential-target', default='Marino.ToolsDictation.OpenAI')
    parser.add_argument('--instance-name', default='Marino.ToolsDictation')
    args = parser.parse_args(argv)
    if sys.platform != 'win32':
        parser.error('Dictation requires Windows.')
    from dictation import native
    from dictation import config
    if args.model and not config.valid_model(args.model):
        parser.error('Enter a valid transcription model ID.')
    if args.import_key_file:
        try:
            key = args.import_key_file.read_text(encoding='utf-8-sig').strip()
            if not key or any(c.isspace() for c in key):
                raise ValueError('Invalid key file')
            native.credential_write(key, args.credential_target)
            print('API key saved in Windows Credential Manager.')
            return 0
        except Exception:
            print('Could not import the API key. Its value has not been logged.', file=sys.stderr)
            return 1
    if args.check:
        from dictation.audio import enumerate_devices
        import importlib.util
        settings = config.load(args.config_dir)
        cleanup = config.cleanup_options(settings)
        from dictation.recovery import RecoveryStore
        recovery = RecoveryStore(args.recovery_dir or (args.config_dir/'recovery' if args.config_dir else None))
        print(json.dumps({'version':__version__, 'python':sys.version.split()[0],
                          'credential_present':native.credential_exists(args.credential_target),
                          'model':settings.model, 'cleanup_enabled':settings.cleanup_enabled,
                          'auto_insert':settings.auto_insert,
                          'cleanup_mode':cleanup.cleanup_mode,
                          'cleanup_model':cleanup.cleanup_model, 'cleanup_effort':cleanup.cleanup_effort,
                          'recording_minutes':settings.recording_minutes,
                          'backup_count':settings.backup_count, 'theme':settings.theme,
                          'recovery_root':str(recovery.root), 'recovery':recovery.usage(),
                          'field_identity_runtime_present':importlib.util.find_spec('comtypes') is not None,
                          'microphones':enumerate_devices()}, ensure_ascii=False))
        return 0
    if (args.start or args.duration is not None) and not args.transcribe_file:
        parser.error('--start and --duration require --transcribe-file.')
    if not math.isfinite(args.start) or args.start < 0:
        parser.error('--start must be a finite number of seconds at or above zero.')
    if args.duration is not None and (not math.isfinite(args.duration) or args.duration <= 0):
        parser.error('--duration must be a finite number of seconds greater than zero.')
    if args.transcribe_file:
        from dictation.api import Transcriber
        from dictation.file_media import wav_for_transcription
        if hasattr(sys.stdout, 'reconfigure'):
            sys.stdout.reconfigure(encoding='utf-8')
        try:
            key = native.credential_read(args.credential_target)
            if not key:
                raise ValueError('Add an API key before transcribing.')
            wav = wav_for_transcription(args.transcribe_file, start=args.start, duration=args.duration)
            result = Transcriber(timeout=180).transcribe(wav, key, terms=args.terms,
                model=args.model or config.load(args.config_dir).model)
            print(json.dumps({'status':'transcribed', 'text':result}, ensure_ascii=False))
            return 0
        except Exception as exc:
            print(json.dumps({'status':'failed','error':str(exc)}, ensure_ascii=False))
            return 1
    instance = native.SingleInstance(args.instance_name)
    if args.quit:
        instance.signal_quit()
        instance.close()
        return 0
    if not instance.acquire():
        if not args.background:
            instance.signal_show()
        instance.close()
        return 0
    from PySide6.QtWidgets import QApplication
    from dictation.app import DictationApp
    from dictation.shell import set_process_identity
    set_process_identity()
    application = QApplication(sys.argv[:1])
    application.setQuitOnLastWindowClosed(False)
    application.setApplicationName('Dictation')
    try:
        app = DictationApp(folder=args.config_dir, credential_target=args.credential_target, instance=instance,
                           recovery_root=args.recovery_dir)
        if not args.background:
            app.show()
        application.exec()
    finally:
        instance.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
