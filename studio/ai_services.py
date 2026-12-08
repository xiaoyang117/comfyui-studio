"""Host-owned text/vision transport injected through the public plugin contract."""
import base64
import json
import re

import httpx

from .ai_planner import AiError, ai_settings
from .plugin_api import AiImage


DEFAULT_VLM = {
    'enabled': False, 'use_ai': True, 'provider': 'gemini', 'base_url': '',
    'model': '', 'api_key': '', 'timeout': 60,
}
MAX_REFERENCE_IMAGES = 4
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 12 * 1024 * 1024
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_AI_TEXT = 12000
MAX_PROMPT_LENGTH = 8000
IMAGE_TYPES = frozenset(('image/png', 'image/jpeg', 'image/webp'))


def _vlm_values(raw):
    if raw is not None and not isinstance(raw, dict):
        raise AiError('VLM 识图配置格式不正确')
    values = {key: (raw or {}).get(key, default) for key, default in DEFAULT_VLM.items()}
    if type(values['enabled']) is not bool or type(values['use_ai']) is not bool:
        raise AiError('VLM 识图启用与复用连接选项必须为开关值')
    # Validate dormant connection fields too, without requiring credentials.
    checked = ai_settings(dict(values, enabled=False))
    values.update({key: checked[key] for key in ('provider', 'base_url', 'model', 'api_key', 'timeout')})
    return values


def _effective_connection(values, ai, require_ready):
    if values['use_ai']:
        connection = dict(ai_settings(ai))
        if values['model']:
            connection['model'] = values['model']
    else:
        connection = dict(values)
    # The VLM switch is independent of the text planner's switch.
    connection['enabled'] = values['enabled']
    return ai_settings(connection, require_ready=require_ready)


def vlm_settings(raw=None, ai=None, *, require_ready=False):
    """Validate and return the persisted VLM section, without copying inherited keys."""
    values = _vlm_values(raw)
    _effective_connection(values, ai, require_ready or values['enabled'])
    return values


def resolve_vlm_settings(raw=None, ai=None):
    """Resolve a ready VLM connection while keeping the stored settings independent."""
    values = _vlm_values(raw)
    if not values['enabled']:
        raise AiError('尚未开启 VLM 识图，请先在设置中配置识图模型')
    return _effective_connection(values, ai, True)


def _prompt(text):
    if not isinstance(text, str):
        raise AiError('模型没有返回可用的提示词，请检查所选模型是否支持文本输出')
    text = text.strip()
    fenced = re.fullmatch(r'```(?:text|plaintext)?\s*([\s\S]*?)\s*```', text, re.I)
    if fenced:
        text = fenced[1].strip()
    if not text or len(text) > MAX_PROMPT_LENGTH:
        raise AiError(f'模型没有返回有效提示词，提示词须为 1～{MAX_PROMPT_LENGTH} 字')
    return text


def _chat_text(data):
    choices = data.get('choices') if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices:
        raise AiError('模型没有返回可用的最终文本，请检查模型和接口类型')
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        if choice.get('finish_reason') in ('length', 'content_filter'):
            continue
        message = choice.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        if isinstance(content, str) and content.strip():
            return content
        if isinstance(content, list):
            text = ''.join(part.get('text', '') for part in content
                           if isinstance(part, dict) and part.get('type') == 'text'
                           and isinstance(part.get('text'), str))
            if text.strip():
                return text
    if any(isinstance(choice, dict) and choice.get('finish_reason') == 'length' for choice in choices):
        raise AiError('模型输出达到长度上限，请缩短要求后重试')
    raise AiError('模型没有返回可用的最终文本，可能只返回了思考内容或过滤了结果')


def _gemini_text(data):
    if not isinstance(data, dict):
        raise AiError('Gemini 响应格式不正确，请检查接口地址')
    feedback = data.get('promptFeedback')
    block = feedback.get('blockReason') if isinstance(feedback, dict) else None
    if isinstance(block, str) and block not in ('', 'BLOCK_REASON_UNSPECIFIED'):
        raise AiError('Gemini 拦截了本次请求，没有返回提示词')
    if not data.get('candidates') and isinstance(data.get('choices'), list):
        return _chat_text(data)
    candidates = data.get('candidates')
    if not isinstance(candidates, list) or not candidates:
        raise AiError('Gemini 没有返回候选结果，请检查模型和接口地址')
    blocked = {'SAFETY', 'RECITATION', 'BLOCKLIST', 'PROHIBITED_CONTENT', 'SPII', 'IMAGE_SAFETY'}
    reasons = set()
    has_thought = has_media = False
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        reason = candidate.get('finishReason')
        if isinstance(reason, str):
            reasons.add(reason)
        if isinstance(reason, str) and (reason in blocked or reason == 'MAX_TOKENS'):
            continue
        content = candidate.get('content')
        parts = content.get('parts') if isinstance(content, dict) else None
        if not isinstance(parts, list):
            continue
        text = []
        for part in parts:
            if not isinstance(part, dict):
                continue
            if part.get('thought'):
                has_thought = True
                continue
            if isinstance(part.get('text'), str):
                text.append(part['text'])
            has_media |= any(key in part for key in ('inlineData', 'inline_data', 'fileData', 'file_data'))
        if ''.join(text).strip():
            return ''.join(text)
    if 'MAX_TOKENS' in reasons:
        raise AiError('Gemini 输出达到长度上限，请缩短要求后重试')
    if reasons & blocked:
        raise AiError('Gemini 过滤了候选回复，没有返回提示词')
    if has_media:
        raise AiError('Gemini 返回了非文本内容，请选择支持文本输出的识图模型')
    if has_thought:
        raise AiError('Gemini 只返回了思考内容，没有返回最终提示词')
    raise AiError('Gemini 没有返回最终文本，请检查所选模型')


class HostAiServices:
    """An AiServices implementation. Image preparation stays with the host."""

    def __init__(self, config, *, transport=None):
        self.config = ai_settings(config, require_ready=True)
        self.transport = transport

    def _request(self, instruction, user, images):
        for text in (instruction, user):
            if not isinstance(text, str) or len(text) > MAX_AI_TEXT:
                raise AiError(f'模型请求文本必须为文本，每项最多 {MAX_AI_TEXT} 字')
        if not user.strip():
            raise AiError('请填写模型请求内容')
        if not isinstance(images, (tuple, list)) or len(images) > MAX_REFERENCE_IMAGES:
            raise AiError(f'识图最多使用 {MAX_REFERENCE_IMAGES} 张参考图')
        size = 0
        for image in images:
            if (not isinstance(image, AiImage) or not isinstance(image.mime_type, str)
                    or image.mime_type not in IMAGE_TYPES
                    or not isinstance(image.data, bytes) or not 0 < len(image.data) <= MAX_IMAGE_BYTES):
                raise AiError('识图图片须为有效 PNG、JPEG 或 WebP，每张不超过 5 MB')
            size += len(image.data)
        if size > MAX_TOTAL_IMAGE_BYTES:
            raise AiError('识图图片合计不能超过 12 MB')
        cfg = self.config
        provider, model, base, key = (cfg[k] for k in ('provider', 'model', 'base_url', 'api_key'))
        encoded = [(image.mime_type, base64.b64encode(image.data).decode('ascii')) for image in images]
        if provider == 'gemini':
            parts = [{'text': user}] + [
                {'inlineData': {'mimeType': mime, 'data': data}} for mime, data in encoded]
            return f'{base}/models/{model}:generateContent', {'x-goog-api-key': key}, {
                'systemInstruction': {'parts': [{'text': instruction}]},
                'contents': [{'role': 'user', 'parts': parts}],
                'generationConfig': {'maxOutputTokens': 4096},
            }
        if provider == 'anthropic':
            content = [{'type': 'image', 'source': {'type': 'base64', 'media_type': mime, 'data': data}}
                       for mime, data in encoded] + [{'type': 'text', 'text': user}]
            return base if base.endswith('/messages') else f'{base}/messages', {
                'x-api-key': key, 'anthropic-version': '2023-06-01',
            }, {'model': model, 'max_tokens': 4096, 'system': instruction,
                'messages': [{'role': 'user', 'content': content}]}
        content = ([{'type': 'text', 'text': user}] + [
            {'type': 'image_url', 'image_url': {'url': f'data:{mime};base64,{data}'}}
            for mime, data in encoded]) if images else user
        body = {'model': model, 'messages': [{'role': 'system', 'content': instruction},
                                             {'role': 'user', 'content': content}], 'stream': False}
        if provider == 'openai':
            body['max_completion_tokens'] = 4096
        elif provider != 'compatible':
            body['max_tokens'] = 4096
        endpoint = base if base.endswith('/chat/completions') else f'{base}/chat/completions'
        return endpoint, {'Authorization': f'Bearer {key}'} if key else {}, body

    def _extract(self, data):
        if self.config['provider'] == 'gemini':
            return _prompt(_gemini_text(data))
        if self.config['provider'] == 'anthropic':
            if not isinstance(data, dict):
                raise AiError('模型没有返回有效响应，请检查接口地址')
            if data.get('stop_reason') == 'max_tokens':
                raise AiError('模型输出达到长度上限，请缩短要求后重试')
            if data.get('stop_reason') == 'refusal':
                raise AiError('模型拒绝了本次请求，没有返回可用提示词')
            content = data.get('content')
            if not isinstance(content, list):
                raise AiError('模型没有返回最终文本，请检查所选模型')
            return _prompt(''.join(block['text'] for block in content if isinstance(block, dict)
                                  and block.get('type') == 'text' and isinstance(block.get('text'), str)))
        return _prompt(_chat_text(data))

    async def complete(self, instruction: str, user: str,
                       images: tuple[AiImage, ...] = ()) -> str:
        endpoint, headers, body = self._request(instruction, user, images)
        try:
            async with httpx.AsyncClient(transport=self.transport, follow_redirects=False) as client:
                async with client.stream('POST', endpoint, headers=headers, json=body,
                                         timeout=None) as response:
                    if response.status_code in (401, 403):
                        raise AiError('模型服务鉴权失败，请检查 API Key 和模型权限')
                    if response.status_code == 429:
                        raise AiError('模型服务限流或额度不足，请稍后重试或检查额度')
                    if not response.is_success:
                        raise AiError(f'模型服务返回 HTTP {response.status_code}，请检查模型 ID、接口和图片输入支持')
                    raw = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(raw) + len(chunk) > MAX_RESPONSE_BYTES:
                            raise AiError('模型服务返回内容过大，请选择文本输出模型')
                        raw.extend(chunk)
        except (TimeoutError, httpx.TimeoutException):
            raise AiError('模型服务请求超时，请稍后重试') from None
        except AiError:
            raise
        except (ValueError, httpx.InvalidURL, httpx.RequestError):
            raise AiError('无法连接模型服务，请检查接口地址和网络') from None
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            raise AiError('模型服务返回的内容不是有效 JSON，请检查接口地址') from None
        return self._extract(data)
