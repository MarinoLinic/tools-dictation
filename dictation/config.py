from dataclasses import asdict, dataclass
import json
import os
import re
from pathlib import Path
from .audio import MAX_RECORDING_SECONDS
from .cleanup import DEFAULT_PROMPT, POST_PROMPT
from types import SimpleNamespace


MODELS = (
    ('gpt-transcribe', 'GPT Transcribe'),
    ('gpt-4o-mini-transcribe', 'GPT-4o mini · legacy'),
    ('gpt-4o-transcribe', 'GPT-4o · legacy'),
    ('whisper-1', 'Whisper · legacy'),
)
PREVIEW_TIMEOUTS = (30, 60, 120, 300)
CLEANUP_MODELS = ('gpt-6-luna', 'gpt-6.1-terra', 'gpt-6-sol', 'gpt-6.1-sol', 'gpt-6-astra')
CLEANUP_EFFORTS = ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'default')
RECORDING_LIMITS = (10, 30, 60, MAX_RECORDING_SECONDS // 60)
DEFAULT_BACKUP_COUNT = 10
BACKUP_COUNTS = (0, 10, 15, 20)
THEMES = ('system', 'light', 'dark')
CLEANUP_MODES = ('light', 'post')
DIRECT_INPUT_LIMIT = 1200


def cleanup_efforts(model):
    if model in ('gpt-6.1-sol', 'gpt-6-astra'):
        return ('low', 'medium', 'high', 'xhigh', 'max', 'default')
    if model in CLEANUP_MODELS:
        return ('none', 'low', 'medium', 'high', 'xhigh', 'max', 'default')
    return CLEANUP_EFFORTS


def valid_model(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[a-z0-9][a-z0-9._:-]{0,127}', value))


@dataclass
class Settings:
    shortcut: str = 'Ctrl+Alt+Space'
    terms: str = ''
    auto_insert: bool = True
    device_id: int = -1
    model: str = 'gpt-transcribe'
    preview_timeout: int = 60
    cleanup_enabled: bool = False
    cleanup_model: str = 'gpt-6-luna'
    cleanup_effort: str = 'none'
    cleanup_prompt: str = DEFAULT_PROMPT
    recording_minutes: int = RECORDING_LIMITS[-1]
    backup_count: int = DEFAULT_BACKUP_COUNT
    theme: str = 'system'
    cleanup_mode: str = 'light'
    post_model: str = 'gpt-6.1-sol'
    post_effort: str = 'medium'
    post_prompt: str = POST_PROMPT


def cleanup_options(settings, mode=None):
    selected = mode or getattr(settings, 'cleanup_mode', 'light')
    if selected not in CLEANUP_MODES:
        selected = 'light'
    model = settings.cleanup_model
    effort = settings.cleanup_effort
    prompt = settings.cleanup_prompt
    if selected == 'post':
        model = getattr(settings, 'post_model', model)
        effort = getattr(settings, 'post_effort', effort)
        prompt = getattr(settings, 'post_prompt', prompt)
    return SimpleNamespace(cleanup_enabled=settings.cleanup_enabled, cleanup_mode=selected,
                           cleanup_model=model, cleanup_effort=effort, cleanup_prompt=prompt)


def settings_dir():
    return Path(os.environ.get('LOCALAPPDATA', Path.home()/'AppData/Local'))/'Marino/Dictation'


def load(folder=None):
    file = Path(folder or settings_dir())/'settings.json'
    if not file.exists():
        return Settings()
    try:
        data = json.loads(file.read_text(encoding='utf-8'))
        settings = Settings()
        if isinstance(data.get('shortcut'), str):
            settings.shortcut = data['shortcut']
        if isinstance(data.get('terms'), str):
            settings.terms = data['terms'][:2000]
        if type(data.get('auto_insert')) is bool:
            settings.auto_insert = data['auto_insert']
        if type(data.get('device_id')) is int and data['device_id'] >= -1:
            settings.device_id = data['device_id']
        if valid_model(data.get('model')):
            settings.model = data['model']
        if type(data.get('preview_timeout')) is int and data['preview_timeout'] in PREVIEW_TIMEOUTS:
            settings.preview_timeout = data['preview_timeout']
        if type(data.get('cleanup_enabled')) is bool:
            settings.cleanup_enabled = data['cleanup_enabled']
        if valid_model(data.get('cleanup_model')):
            settings.cleanup_model = data['cleanup_model']
        if isinstance(data.get('cleanup_effort'), str) and data['cleanup_effort'] in CLEANUP_EFFORTS:
            settings.cleanup_effort = data['cleanup_effort']
        if isinstance(data.get('cleanup_prompt'), str) and data['cleanup_prompt'].strip():
            settings.cleanup_prompt = data['cleanup_prompt'][:6000]
        if type(data.get('recording_minutes')) is int and data['recording_minutes'] in RECORDING_LIMITS:
            settings.recording_minutes = data['recording_minutes']
        if type(data.get('backup_count')) is int and data['backup_count'] in BACKUP_COUNTS:
            settings.backup_count = data['backup_count']
        if isinstance(data.get('theme'), str) and data['theme'] in THEMES:
            settings.theme = data['theme']
        if isinstance(data.get('cleanup_mode'), str) and data['cleanup_mode'] in CLEANUP_MODES:
            settings.cleanup_mode = data['cleanup_mode']
        if valid_model(data.get('post_model')):
            settings.post_model = data['post_model']
        if isinstance(data.get('post_effort'), str) and data['post_effort'] in CLEANUP_EFFORTS:
            settings.post_effort = data['post_effort']
        if isinstance(data.get('post_prompt'), str) and data['post_prompt'].strip():
            settings.post_prompt = data['post_prompt'][:6000]
        if settings.cleanup_effort not in cleanup_efforts(settings.cleanup_model):
            settings.cleanup_effort = 'low'
        if settings.post_effort not in cleanup_efforts(settings.post_model):
            settings.post_effort = 'medium'
        return settings
    except (ValueError, OSError, AttributeError):
        return Settings()


def save(settings, folder=None):
    destination = Path(folder or settings_dir())
    destination.mkdir(parents=True, exist_ok=True)
    file = destination/'settings.json'
    temporary = destination/'settings.tmp'
    temporary.write_text(json.dumps(asdict(settings), ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    temporary.replace(file)
