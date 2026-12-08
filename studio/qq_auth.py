"""Native client for QQ's official QR binding protocol (connector 1.2.0)."""
import asyncio
import base64
from dataclasses import dataclass, field
import secrets
from urllib.parse import urlencode

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class QrAuthError(ValueError):
    pass


@dataclass(frozen=True)
class BotCredentials:
    app_id: str
    app_secret: str = field(repr=False)


def decode_credentials(data, key):
    try:
        app_id = str(data['bot_appid'])
        if not app_id.isascii() or not app_id.isdigit() or len(app_id) > 32:
            raise ValueError()
        encoded = data['bot_encrypt_secret']
        if not isinstance(encoded, str) or len(encoded) > 8192:
            raise ValueError()
        encrypted = base64.b64decode(encoded, validate=True)
        if len(encrypted) < 29 or len(key) != 32:
            raise ValueError()
        secret = AESGCM(key).decrypt(encrypted[:12], encrypted[12:], None).decode('utf-8')
        if not secret.strip() or len(secret) > 4096:
            raise ValueError()
        return BotCredentials(app_id, secret)
    except Exception:
        raise QrAuthError('授权结果校验失败，请刷新二维码重新授权') from None


class QrConnector:
    def __init__(self, *, transport=None, interval=2, timeout=900):
        self.transport, self.interval, self.timeout = transport, interval, timeout

    async def _post(self, client, path, body):
        response = await client.post('https://q.qq.com/lite/' + path, json=body)
        response.raise_for_status()
        if len(response.content) > 65536:
            raise QrAuthError('授权服务返回异常，请稍后重试')
        try:
            value = response.json()
            if not isinstance(value, dict) or value.get('retcode') != 0:
                raise ValueError()
            if not isinstance(value.get('data'), dict):
                raise ValueError()
            return value['data']
        except (ValueError, TypeError):
            raise QrAuthError('授权服务暂时不可用，请刷新二维码重试') from None

    async def connect(self, on_qr, on_status=lambda text: None):
        try:
            async with asyncio.timeout(self.timeout):
                async with httpx.AsyncClient(timeout=12, trust_env=False, transport=self.transport) as client:
                    while True:
                        key = secrets.token_bytes(32)
                        created = await self._post(client, 'create_bind_task', {
                            'key': base64.b64encode(key).decode('ascii')})
                        task = created.get('task_id')
                        if not isinstance(task, str) or not task or len(task) > 512:
                            raise QrAuthError('未取得有效二维码，请稍后重试')
                        # An empty source uses the official generic third-party label.
                        query = urlencode({'task_id': task, 'source': '', '_wv': '2'})
                        on_qr('https://q.qq.com/qqbot/openclaw/connect.html?' + query)
                        failures = 0
                        while True:
                            await asyncio.sleep(self.interval)
                            try:
                                result = await self._post(client, 'poll_bind_result', {'task_id': task})
                            except httpx.HTTPError:
                                failures += 1
                                if failures >= 5:
                                    raise QrAuthError('授权连接中断，请检查网络后刷新二维码') from None
                                on_status('连接暂时中断，正在重试…')
                                continue
                            failures = 0
                            status = result.get('status', 0)
                            if status == 2:
                                return decode_credentials(result, key)
                            if status == 3:
                                on_status('二维码已过期，正在自动刷新…')
                                break
                            if status not in (0, 1):
                                raise QrAuthError('授权状态异常，请刷新二维码重试')
                            on_status('请用手机 QQ 扫码，选择机器人并确认授权')
        except TimeoutError:
            raise QrAuthError('等待授权超时，请刷新二维码重试') from None
        except httpx.HTTPError:
            raise QrAuthError('无法连接 QQ 官方授权服务，请检查网络后重试') from None
