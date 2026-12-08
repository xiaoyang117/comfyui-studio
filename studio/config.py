"""Atomic local settings, with credentials protected by Windows DPAPI."""
import base64
import copy
import json
from pathlib import Path
import win32crypt
from .domain import ROOT
from .persistence import atomic_json
from .settings import default_config, effective_config

SECRET_FIELDS = [('bot', 'app_secret'), ('generation', 'bed_token'), ('ai', 'api_key'),
                 ('vlm', 'api_key'), ('translation', 'api_key'), ('civitai', 'api_key')]

class ConfigStore:
    def __init__(self, root=ROOT, *, ignore_secrets=()):
        self.path = Path(root) / 'data/settings.json'
        self.backup_path = self.path.with_name('settings.previous.json')
        self.ignore_secrets = frozenset(ignore_secrets)

    def load(self, *, preserve_ignored=False):
        if not self.path.exists():
            return default_config()
        try:
            value = json.loads(self.path.read_text(encoding='utf-8-sig'))
            if not isinstance(value, dict):
                raise ValueError('expected an object')
            if any(section in value and not isinstance(value[section], dict) for section, _ in SECRET_FIELDS):
                raise ValueError('expected object sections')
        except (ValueError, UnicodeError):
            raise ValueError('settings.json 格式损坏，原文件已保留。可先备份 data，再用 settings.previous.json 恢复。') from None
        for section, key in SECRET_FIELDS:
            secret = value.get(section, {}).get(key, '')
            if (section, key) in self.ignore_secrets:
                if not preserve_ignored and section in value:
                    value[section][key] = ''
                continue
            if isinstance(secret, dict) and 'dpapi' in secret:
                try:
                    value[section][key] = win32crypt.CryptUnprotectData(base64.b64decode(secret['dpapi']), None, None, None, 0)[1].decode('utf-8')
                except Exception:
                    raise ValueError(f'无法解密 {section}.{key}，请使用保存凭据时的 Windows 账号，或备份后清空该字段并重新配置。') from None
        return value

    def load_effective(self):
        return effective_config(self.load())

    def save(self, value):
        value = copy.deepcopy(value)
        previous = self.load(preserve_ignored=True) if self.path.exists() else None
        if previous is not None:
            for section, key in self.ignore_secrets:
                if key in previous.get(section, {}):
                    value.setdefault(section, {})[key] = copy.deepcopy(previous[section][key])
        for section, key in SECRET_FIELDS:
            secret = value.get(section, {}).get(key, '')
            if isinstance(secret, str) and secret:
                encrypted = win32crypt.CryptProtectData(secret.encode('utf-8'), 'Comfy Studio', None, None, None, 0)
                value[section][key] = {'dpapi': base64.b64encode(encrypted).decode('ascii')}
        # Do not overwrite a damaged file (or the last readable backup).
        if self.path.exists():
            # Encrypt legacy plaintext credentials in the backup too.
            for section, key in SECRET_FIELDS:
                secret = previous.get(section, {}).get(key, '')
                if isinstance(secret, str) and secret:
                    encrypted = win32crypt.CryptProtectData(secret.encode('utf-8'), 'Comfy Studio', None, None, None, 0)
                    previous[section][key] = {'dpapi': base64.b64encode(encrypted).decode('ascii')}
            atomic_json(self.backup_path, previous)
        atomic_json(self.path, value)
