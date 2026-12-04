import json
from pathlib import Path
import sys
import unittest
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from dictation import config


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path.home()/'agent-files/trash/project-reviews/tools-dictation/.work/config-tests'/uuid.uuid4().hex
        self.folder.mkdir(parents=True)

    def test_settings_round_trip_contains_no_transient_or_secret_state(self):
        value = config.Settings(terms='T3 Code, fictional vocabulary', auto_insert=False, device_id=2,
                                model='gpt-4o-mini-transcribe', preview_timeout=120,
                                cleanup_enabled=True, cleanup_model='gpt-6.1-terra', cleanup_effort='medium')
        config.save(value,self.folder)
        self.assertEqual(config.load(self.folder),value)
        data=json.loads((self.folder/'settings.json').read_text())
        self.assertEqual(set(data), {'shortcut','terms','auto_insert','device_id','model','preview_timeout',
                                    'cleanup_enabled','cleanup_model','cleanup_effort','cleanup_prompt','recording_minutes',
                                    'backup_count','theme','cleanup_mode','post_model','post_effort','post_prompt'})

    def test_invalid_or_foreign_settings_do_not_inject_values(self):
        (self.folder/'settings.json').write_text('{"auto_insert":"false","device_id":true,"api_key":"ignored"}')
        self.assertEqual(config.load(self.folder),config.Settings())

    def test_invalid_models_and_unbounded_retention_are_rejected(self):
        for data in ({'model':'bad\nmodel'}, {'model':'../bad'}, {'preview_timeout':0}, {'preview_timeout':True},
                     {'cleanup_enabled':'yes'}, {'cleanup_model':'bad\nmodel'}, {'cleanup_effort':[]},
                     {'cleanup_effort':'unbounded'}, {'cleanup_prompt':'   '}):
            (self.folder/'settings.json').write_text(json.dumps(data))
            self.assertEqual(config.load(self.folder), config.Settings())

    def test_old_settings_gain_privacy_defaults(self):
        (self.folder/'settings.json').write_text('{"shortcut":"Ctrl+Shift+F9","auto_insert":false}')
        value=config.load(self.folder)
        self.assertEqual((value.shortcut,value.auto_insert,value.model,value.preview_timeout),
                         ('Ctrl+Shift+F9',False,'gpt-transcribe',60))
        self.assertFalse(value.cleanup_enabled)
        self.assertEqual((value.cleanup_model, value.cleanup_effort), ('gpt-6-luna', 'none'))
        self.assertEqual(value.recording_minutes, 120)
        (self.folder/'settings.json').write_text('{')
        self.assertEqual(config.load(self.folder),config.Settings())

    def test_persisted_limits_are_preserved(self):
        for minutes in config.RECORDING_LIMITS:
            with self.subTest(minutes=minutes):
                config.save(config.Settings(recording_minutes=minutes, backup_count=15), self.folder)
                settings = config.load(self.folder)
                self.assertEqual((settings.recording_minutes, settings.backup_count), (minutes, 15))

    def test_model_reasoning_options_match_presets_and_allow_custom_ids(self):
        self.assertNotIn('none', config.cleanup_efforts('gpt-6-astra'))
        self.assertNotIn('none', config.cleanup_efforts('gpt-6.1-sol'))
        self.assertIn('none', config.cleanup_efforts('gpt-6.1-terra'))
        self.assertIn('minimal', config.cleanup_efforts('custom-model'))
        self.assertTrue({'gpt-6-luna', 'gpt-6.1-terra', 'gpt-6-sol', 'gpt-6.1-sol', 'gpt-6-astra'}.issubset(config.CLEANUP_MODELS))
        (self.folder/'settings.json').write_text('{"cleanup_model":"gpt-6-astra","cleanup_effort":"none","recording_minutes":120}')
        value = config.load(self.folder)
        self.assertEqual((value.cleanup_effort, value.recording_minutes), ('low', 120))

    def test_rolling_backups_and_theme_defaults_and_validation(self):
        self.assertEqual((config.Settings().backup_count, config.Settings().theme), (10, 'system'))
        for count in config.BACKUP_COUNTS:
            value=config.Settings(backup_count=count,theme='dark')
            config.save(value,self.folder)
            self.assertEqual(config.load(self.folder),value)
        (self.folder/'settings.json').write_text('{"backup_count":true,"theme":"unknown","recording_minutes":999}')
        value=config.load(self.folder)
        self.assertEqual((value.backup_count,value.theme,value.recording_minutes),(10,'system',120))

    def test_cleanup_profiles_preserve_existing_light_settings_and_separate_post_defaults(self):
        (self.folder/'settings.json').write_text('{"cleanup_model":"gpt-6.1-terra","cleanup_effort":"low","cleanup_prompt":"My light instructions"}')
        value=config.load(self.folder)
        self.assertEqual((value.cleanup_mode,value.cleanup_model,value.cleanup_effort,value.cleanup_prompt),
                         ('light','gpt-6.1-terra','low','My light instructions'))
        self.assertEqual((value.post_model,value.post_effort),('gpt-6.1-sol','medium'))
        value.cleanup_mode='post'
        value.post_prompt='Shape my post without invented facts.'
        config.save(value,self.folder)
        restored=config.load(self.folder)
        self.assertEqual(restored,value)
        active=config.cleanup_options(restored)
        self.assertEqual((active.cleanup_mode,active.cleanup_model,active.cleanup_effort,active.cleanup_prompt),
                         ('post','gpt-6.1-sol','medium',value.post_prompt))
        self.assertEqual(config.cleanup_options(restored,'light').cleanup_prompt,'My light instructions')


if __name__=='__main__':
    unittest.main()
