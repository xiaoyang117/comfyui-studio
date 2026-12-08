"""Convert a drawing request into a single, validated ComfyUI plan."""

from dataclasses import dataclass
import json
import re
from urllib.parse import urlsplit

import httpx

from .ai_prompt_guides import MAX_GUIDE_LENGTH


# The model ID comes from the operator's account; do not hard-code a model.
PROVIDERS = {
    'gemini': ('Google Gemini', 'https://generativelanguage.googleapis.com/v1beta'),
    'openai': ('OpenAI', 'https://api.openai.com/v1'),
    'anthropic': ('Anthropic Claude', 'https://api.anthropic.com/v1'),
    'deepseek': ('DeepSeek', 'https://api.deepseek.com'),
    'qwen': ('通义千问 / 阿里云百炼', 'https://dashscope.aliyuncs.com/compatible-mode/v1'),
    'ollama': ('Ollama（本机）', 'http://127.0.0.1:11434/v1'),
    'compatible': ('自定义 Chat Completions 兼容接口', ''),
}
DEFAULT_AI = {'enabled': False, 'provider': 'gemini', 'base_url': '', 'model': '',
              'api_key': '', 'timeout': 60, 'prompt_guides': {}}

PLAN_SCHEMA = {
    'type': 'object',
    'properties': {
        'prompt': {'type': 'string', 'description': '用于出图或改图的具体视觉提示词'},
        'mode': {'type': 'string', 'enum': ['txt2img', 'img2img']},
        'model': {'type': 'integer', 'description': 'AI 选中的底模预设编号，从 1 开始'},
        'width': {'type': 'integer', 'description': '宽度像素；0 表示文生图用 1024、改图跟随原图'},
        'height': {'type': 'integer', 'description': '高度像素；0 表示文生图用 1024、改图跟随原图'},
        'count': {'type': 'integer', 'description': '张数，用户未要求多张时用 1'},
        'denoise': {'type': 'number', 'description': '图生图重绘幅度，0 至 1；未指定可省略'},
        'image_index': {'type': 'integer', 'description': '附图序号，从 1 开始，默认 1'},
        'loras': {'type': 'array', 'items': {'type': 'object', 'properties': {
            'id': {'type': 'integer'}, 'strength': {'type': 'number'},
        }, 'required': ['id']}},
    },
    'required': ['prompt', 'model'],
}
INSTRUCTIONS = (
    '你为 ComfyUI 把用户的要求整理成一个绘图计划，不输出聊天答复，不执行任何其他工具。'
    '忠实保留用户的主体、构图、风格和指定文字，写清视觉提示词。改图时保留用户未要求修改的内容。'
    '有附图时默认改图；没有附图时默认文生图，用户明确指向已有原图才选择图生图。'
    '根据每次绘图需求自主选择最合适的一套「可选底模」预设，model 必须是列表中的编号，不能省略或使用 0。'
    '先选底模，再按该底模的「提示词写法」生成 prompt。写法只控制提示词措辞，不得影响参数或资源选择。'
    '不要混用不同底模的写法，也不要把写法说明、参数、指令前缀或示例内容抄进 prompt。'
    '逐字保留用户指定的画面文字，不能翻译、纠正、添加或删减。'
    '自主选择合适的尺寸；改图无需改变比例时可沿用原图尺寸。根据要求选择张数，未要求多张时用 1。'
    '即使用户没有提到 LoRA，也可自主选用能改善本次结果的 LoRA，并选择合适强度；不需要就返回空列表。'
    '最多选择 8 个 LoRA，只能选「可选LoRA」中 models 包含所选底模编号的条目，强度范围 -1 到 2，不猜编号。'
    '只能提交一份计划：有 plan_image 工具时调用一次，否则只返回一个符合下列结构的 JSON 对象。禁止附加解释、Markdown、代码围栏或第二份计划。'
    + json.dumps(PLAN_SCHEMA, ensure_ascii=False, separators=(',', ':'))
)


class AiError(ValueError):
    """A message safe to show in a window or in chat."""


def ai_settings(raw=None, *, require_ready=False):
    if raw is not None and not isinstance(raw, dict):
        raise AiError('AI 模型配置格式不正确')
    values = {key: (raw or {}).get(key, default) for key, default in DEFAULT_AI.items()}
    guides = values['prompt_guides']
    if not isinstance(guides, dict) or any(
        not isinstance(filename, str) or not filename.strip()
        or not isinstance(guide, str) or len(guide.strip()) > MAX_GUIDE_LENGTH
        for filename, guide in guides.items()
    ):
        raise AiError(f'底模提示词写法格式不正确，每个底模最多 {MAX_GUIDE_LENGTH} 字')
    values['prompt_guides'] = {filename.strip(): guide.strip() for filename, guide in guides.items() if guide.strip()}
    provider = values['provider']
    if not isinstance(provider, str) or provider not in PROVIDERS:
        raise AiError('请选择支持的模型服务')
    for key in ('base_url', 'model', 'api_key'):
        if not isinstance(values[key], str):
            raise AiError('AI 模型地址、模型 ID 和 API Key 必须是文本')
        values[key] = values[key].strip()
    if type(values['enabled']) is not bool:
        raise AiError('AI 服务启用值必须为开关')
    base_url = values['base_url'] or PROVIDERS[provider][1]
    if base_url:
        try:
            parsed = urlsplit(base_url)
            parsed.port  # Validate a supplied port too.
            valid = (parsed.scheme in ('https', 'http') and parsed.hostname
                     and parsed.username is None and parsed.password is None
                     and not parsed.query and not parsed.fragment
                     and not re.search(r'[\s\\]', base_url))
        except ValueError:
            valid = False
        if not valid:
            raise AiError('AI 接口地址必须是有效的 HTTP(S) 地址，请勿在地址里填写密钥或参数')
        if parsed.scheme == 'http' and values['api_key'] and parsed.hostname not in ('localhost', '127.0.0.1', '::1'):
            raise AiError('带 API Key 的非本机接口请使用 HTTPS')
    if '\r' in values['api_key'] or '\n' in values['api_key'] or not values['api_key'].isascii():
        raise AiError('API Key 格式不正确')
    if require_ready or values['enabled']:
        if not base_url or not values['model']:
            raise AiError('请填写接口地址和模型 ID')
        if provider not in ('ollama', 'compatible') and not values['api_key']:
            raise AiError('请填写模型服务的 API Key')
        if provider == 'gemini':
            values['model'] = values['model'].removeprefix('models/')
            if not re.fullmatch(r'[A-Za-z0-9_.-]{1,160}', values['model']):
                raise AiError('Gemini 模型 ID 格式不正确')
    values['base_url'] = base_url.rstrip('/')
    return values


def _integer(data, key, maximum, default=0):
    value = data.get(key, default)
    if type(value) is not int or not 0 <= value <= maximum:
        raise AiError('AI 返回的绘图数字无效，请重试或明确指定参数')
    return value


def _number(value, minimum, maximum):
    if type(value) not in (int, float) or not minimum <= value <= maximum:
        raise AiError('AI 返回的强度无效，请重试或明确指定强度')
    return float(value)


@dataclass(frozen=True)
class DrawPlan:
    prompt: str
    mode: str
    model: int
    width: int
    height: int
    count: int
    denoise: float | None
    image_index: int
    loras: tuple[tuple[int, float], ...]

    @classmethod
    def from_data(cls, data):
        if isinstance(data, str):
            text = data.strip()
            fenced = re.fullmatch(r'```(?:json)?\s*(.+?)\s*```', text, re.S | re.I)
            try:
                data = json.loads(fenced[1] if fenced else text)
            except (ValueError, RecursionError):
                raise AiError('AI 没有返回有效的绘图计划，请重试或换一个模型') from None
        if not isinstance(data, dict):
            raise AiError('AI 没有返回有效的绘图计划，请重试或换一个模型')
        prompt = data.get('prompt')
        if not isinstance(prompt, str) or not 0 < len(prompt.strip()) <= 8000:
            raise AiError('AI 没有返回有效的绘图提示词')
        mode = data.get('mode', 'txt2img')
        if mode not in ('txt2img', 'img2img'):
            raise AiError('AI 返回的绘图模式无效')
        raw_loras = data.get('loras', [])
        if not isinstance(raw_loras, list) or len(raw_loras) > 8:
            raise AiError('AI 返回的 LoRA 参数无效')
        loras = []
        for item in raw_loras:
            if not isinstance(item, dict) or not (index := _integer(item, 'id', 100000)):
                raise AiError('AI 返回的 LoRA 编号无效')
            loras.append((index, _number(item.get('strength', 1), -1, 2)))
        denoise = data.get('denoise')
        return cls(prompt.strip(), mode, _integer(data, 'model', 10000),
                   _integer(data, 'width', 32768), _integer(data, 'height', 32768),
                   _integer(data, 'count', 100), None if denoise is None else _number(denoise, 0, 1),
                   max(1, _integer(data, 'image_index', 100, 1)), tuple(loras))


def _gemini_plan(data):
    """Read a complete text plan without echoing provider data or using reasoning text."""
    if not isinstance(data, dict):
        raise AiError('Gemini 响应不是预期的对象，请检查接口地址')
    feedback = data.get('promptFeedback')
    block = feedback.get('blockReason') if isinstance(feedback, dict) else None
    if isinstance(block, str) and block not in ('', 'BLOCK_REASON_UNSPECIFIED'):
        raise AiError('Gemini 拦截了本次请求，没有返回绘图计划')

    candidates = data.get('candidates')
    if not candidates and isinstance(data.get('choices'), list):
        # Some gateways translate the response to Chat Completions. Accept only
        # a valid final text plan, never reasoning_content or a tool call.
        for choice in data['choices']:
            message = choice.get('message') if isinstance(choice, dict) else None
            text = message.get('content') if isinstance(message, dict) else None
            if isinstance(text, str) and text.strip():
                try:
                    return DrawPlan.from_data(text)
                except AiError:
                    continue
        raise AiError('接口返回的是 Chat Completions 格式，但没有可用的绘图计划；请核对模型服务类型')
    if not isinstance(candidates, list) or not candidates:
        if 'error' in data:
            raise AiError('Gemini 接口在成功响应中返回了错误信息，没有提供绘图计划')
        raise AiError('Gemini 响应里没有候选结果，请核对接口地址，或查看服务端是否丢弃了结果')

    reasons = set()
    has_thought = has_media = False
    invalid_plan = None
    blocked = {'SAFETY', 'RECITATION', 'BLOCKLIST', 'PROHIBITED_CONTENT', 'SPII', 'IMAGE_SAFETY'}
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        reason = candidate.get('finishReason')
        if isinstance(reason, str):
            reasons.add(reason)
            if reason in blocked:
                continue
        content = candidate.get('content')
        parts = content.get('parts') if isinstance(content, dict) else None
        if not isinstance(parts, list):
            continue
        text_parts = []
        for part in parts:
            if not isinstance(part, dict):
                continue
            if part.get('thought'):
                has_thought = True
                continue
            if isinstance(part.get('text'), str):
                text_parts.append(part['text'])
            if any(key in part for key in ('inlineData', 'inline_data', 'fileData', 'file_data')):
                has_media = True
        text = ''.join(text_parts).strip()
        if text:
            try:
                return DrawPlan.from_data(text)
            except AiError as exc:
                invalid_plan = exc

    if 'MAX_TOKENS' in reasons:
        raise AiError('Gemini 的输出达到长度上限，未完成绘图计划；请缩短要求或换用文本模型')
    if invalid_plan is not None:
        raise invalid_plan
    if reasons & blocked:
        raise AiError('Gemini 过滤了候选回复，没有返回可用的绘图计划')
    if has_media:
        raise AiError('Gemini 返回了图片或其他非文本内容；/ai 需要能输出文本计划的模型')
    if has_thought:
        raise AiError('Gemini 只返回了思考内容，没有返回最终绘图计划')
    raise AiError('Gemini 返回了候选结果，但没有最终文本；请检查所选模型是否支持文本输出')


class AiPlanner:
    def __init__(self, config, *, transport=None):
        self.config = ai_settings(config, require_ready=True)
        self.transport = transport

    def _request(self, user):
        cfg = self.config
        provider, model, base, key = (cfg[k] for k in ('provider', 'model', 'base_url', 'api_key'))
        if provider == 'gemini':
            return f'{base}/models/{model}:generateContent', {'x-goog-api-key': key}, {
                'systemInstruction': {'parts': [{'text': INSTRUCTIONS}]},
                'contents': [{'role': 'user', 'parts': [{'text': user}]}],
                'generationConfig': {'responseMimeType': 'application/json', 'responseJsonSchema': PLAN_SCHEMA,
                                     'maxOutputTokens': 4096},
            }
        if provider == 'anthropic':
            return base if base.endswith('/messages') else f'{base}/messages', {
                'x-api-key': key, 'anthropic-version': '2023-06-01',
            }, {
                'model': model, 'max_tokens': 4096, 'system': INSTRUCTIONS,
                'messages': [{'role': 'user', 'content': user}],
                'tools': [{'name': 'plan_image', 'description': '提交一份可在 ComfyUI 执行的绘图计划。',
                           'input_schema': PLAN_SCHEMA}],
                'tool_choice': {'type': 'auto'},
            }
        endpoint = base if base.endswith('/chat/completions') else f'{base}/chat/completions'
        body = {'model': model, 'messages': [{'role': 'system', 'content': INSTRUCTIONS},
                                             {'role': 'user', 'content': user}], 'stream': False}
        if provider == 'openai':
            body['max_completion_tokens'] = 4096
            body['response_format'] = {'type': 'json_object'}
        elif provider != 'compatible':
            body['max_tokens'] = 4096
        return endpoint, {'Authorization': f'Bearer {key}'} if key else {}, body

    def _extract(self, data):
        provider = self.config['provider']
        try:
            if provider == 'anthropic':
                blocks = data['content']
                calls = [block['input'] for block in blocks
                         if block.get('type') == 'tool_use' and block.get('name') == 'plan_image']
                if len(calls) == 1:
                    return calls[0]
                if not calls:
                    return ''.join(block.get('text', '') for block in blocks if block.get('type') == 'text')
            else:
                return data['choices'][0]['message']['content']
        except (AttributeError, IndexError, KeyError, TypeError):
            pass
        raise AiError('模型没有返回可用的绘图计划，请检查所选模型')

    async def plan(self, request: str, context: dict) -> DrawPlan:
        user = json.dumps({'可用绘图设置': context, '用户要求': request}, ensure_ascii=False)
        endpoint, headers, body = self._request(user)
        try:
            async with httpx.AsyncClient(transport=self.transport, follow_redirects=False) as client:
                response = await client.post(endpoint, headers=headers, json=body, timeout=None)
        except (TimeoutError, httpx.TimeoutException):
            raise AiError('模型服务请求超时，请稍后重试') from None
        except (ValueError, httpx.InvalidURL, httpx.RequestError):
            raise AiError('无法连接模型服务，请检查接口地址和网络') from None
        if response.status_code in (401, 403):
            raise AiError('模型服务鉴权失败，请检查 API Key 和模型权限')
        if response.status_code == 429:
            raise AiError('模型服务限流或额度不足，请稍后重试或检查额度')
        if not response.is_success:
            raise AiError(f'模型服务返回 HTTP {response.status_code}，请检查接口地址和模型 ID')
        try:
            data = response.json()
        except (ValueError, RecursionError):
            raise AiError('模型服务返回的内容不是有效 JSON，请检查接口地址') from None
        if self.config['provider'] == 'gemini':
            return _gemini_plan(data)
        return DrawPlan.from_data(self._extract(data))
