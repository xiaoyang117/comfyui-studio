"""Pure parsing helpers for chat commands (no I/O)."""
import re
from typing import Optional

from .image_inputs import ImageInputError

_CMD_RE = re.compile('^(?:#\\s*(?P<model>[^\\s\\[]+)\\s+)?(?P<width>\\d{2,5})\\s*[xX\\u00d7*]\\s*(?P<height>\\d{2,5})(?:\\s+(?P<count>\\d{1,2}))?(?:\\s+\\[(?P<loras>[^\\]]*:[^\\]]*)\\])?\\s+(?P<prompt>[\\s\\S]+)$')


class CommandParsingMixin:
    @staticmethod
    def _take_model_selector(text):
        models = []
        def model(match):
            models.append(next(value for value in match.groups() if value is not None))
            return ' '
        text = re.sub(r'''(?<!\S)--model(?:=|\s+)(?:"([^"]+)"|'([^']+)'|(\S+))(?=\s|$)''', model, text)
        if len(models) > 1 or re.search(r'(?<!\S)--model(?:\s|=|$)', text):
            raise ValueError('底模只指定一次，格式：--model 编号或名称')
        return text.strip(), models[0] if models else None

    @staticmethod
    def _take_generation_selectors(text):
        """Extract per-request LoRA IDs and an unambiguous model override."""
        text, requested_model = CommandParsingMixin._take_model_selector(text)
        loras = []
        def lora(match):
            token = match[0]
            parsed = re.fullmatch(r'#([0-9]+)(?::([-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)))?', token)
            if parsed is None:
                raise ValueError('LoRA 格式：#编号 或 #编号:强度，例如 #1 #3:0.8')
            index, strength = parsed[1], parsed[2] or '1'
            if int(index) < 1:
                raise ValueError('LoRA 编号从 1 开始，请用 /lora 查看')
            if not -1 <= float(strength) <= 2:
                raise ValueError('LoRA 强度须在 -1～2 之间')
            loras.append(index + ':' + strength)
            return ' '
        text = re.sub(r'(?<!\S)#[0-9][^\s]*', lora, text)
        if len(loras) > 8:
            raise ValueError('一次最多指定 8 个 LoRA')
        return text.strip(), requested_model, ','.join(loras)

    @staticmethod
    def _parse_img2img_command(text: str) -> dict:
        result = {'width': 0, 'height': 0, 'count': 1}
        remaining, requested_model, requested_loras = CommandParsingMixin._take_generation_selectors(text)
        if requested_model:
            result['model'] = requested_model
        option_names = {'d': 'denoise', 'denoise': 'denoise', 's': 'seed', 'seed': 'seed', 'i': 'image_index', 'image-index': 'image_index', 'fit': 'resize_mode', 'source': 'source_image', 'mask': 'mask_image', 'ref': 'reference_images'}
        option_names.update({'mask-index': 'mask_index', 'ref-index': 'reference_indices'})
        seen = set()
        while remaining:
            option = re.match('^--?([a-z-]+)(?:=|\\s+)("[^"]*"|\'[^\']*\'|\\S+)(?:\\s+|$)', remaining)
            if option:
                key = option_names.get(option[1])
                if not key:
                    raise ImageInputError(f'未知图生图参数：{option[1]}')
                value = option[2]
                if value[:1] in ("'", '"'):
                    value = value[1:-1]
                if key in ('seed', 'image_index', 'mask_index', 'reference_indices'):
                    value = int(value)
                elif key == 'denoise':
                    value = float(value)
                if key in ('reference_images', 'reference_indices'):
                    result.setdefault(key, []).append(value)
                else:
                    result[key] = value
                remaining = remaining[option.end():].lstrip()
                continue
            if remaining.startswith('-'):
                raise ImageInputError('参数格式不正确；示例：-d 0.6 --seed 123 --fit crop')
            model = re.match('^#([^\\s]+)(?:\\s+|$)', remaining)
            size = re.match('^(auto|\\d{2,5}[xX×*]\\d{2,5})(?:\\s+|$)', remaining)
            count = re.match('^(\\d{1,2})(?:\\s+|$)', remaining)
            loras = re.match('^\\[([^\\]]*:[^\\]]*)\\](?:\\s+|$)', remaining)
            if model and 'model' not in seen:
                result['model'] = model[1]
                seen.add('model')
                match = model
            elif size and 'size' not in seen:
                if size[1] != 'auto':
                    result['width'], result['height'] = map(int, re.split('[xX×*]', size[1]))
                seen.add('size')
                match = size
            elif count and 'count' not in seen:
                result['count'] = int(count[1])
                seen.add('count')
                match = count
            elif loras and 'loras' not in seen:
                result['lora_segment'] = loras[1]
                seen.add('loras')
                match = loras
            else:
                break
            remaining = remaining[match.end():].lstrip()
        if not remaining:
            raise ImageInputError('请在参数后写出希望怎样修改图片')
        result['prompt'] = remaining
        result['lora_segment'] = ','.join(x for x in (result.get('lora_segment'), requested_loras) if x)
        return result

    @staticmethod
    def _resolve_preset(query: str, presets: list[dict]) -> tuple[Optional[dict], list[str]]:
        """Match a preset by 1-based number or fuzzy name; (preset, candidates)."""
        q = query.strip().lstrip('#').strip()
        if not q or not presets:
            return (None, [])
        if q.isdigit():
            index = int(q)
            if 1 <= index <= len(presets):
                return (presets[index - 1], [])
            return (None, [])
        lowered = [(p, p['name'].lower()) for p in presets]
        for preset, name in lowered:
            if name == q.lower():
                return (preset, [])
        hits = [p for p, name in lowered if q.lower() in name]
        if len(hits) == 1:
            return (hits[0], [])
        return (None, [p['name'] for p in hits[:5]])

    @staticmethod
    def _match_lora_name(query: str, available: list[str]) -> tuple[Optional[str], list[str]]:
        """Fuzzy-match a LoRA name; returns (resolved, ambiguous_candidates)."""
        q = query.strip()
        if not q or not available:
            return (None, [])
        lowered = [(a, a.lower()) for a in available]
        for a, al in lowered:
            if al == q.lower():
                return (a, [])
        for a, al in lowered:
            if al == q.lower() + '.safetensors':
                return (a, [])
        hits = [a for a, al in lowered if q.lower() in al]
        if len(hits) == 1:
            return (hits[0], [])
        return (None, hits[:5])

    def _parse_lora_segment(self, segment: str, available: list[str]):
        """Parse ``名称或序号:强度,名称:强度``; returns (loras, errors).

        Entries are separated by comma (half/full width) or ``|``. A
        pure-number name refers to the 1-based index of the ``/lora``
        listing (i.e. the server's LoRA order).
        """
        loras, errors = ([], [])
        for part in re.split('[,，|]', segment):
            part = part.strip()
            if not part:
                continue
            if ':' not in part:
                errors.append(f'「{part}」缺少强度（格式 名称或序号:强度）')
                continue
            name, _, suffix = part.rpartition(':')
            name, suffix = (name.strip(), suffix.strip())
            try:
                strength = self._clamp_strength(suffix)
            except (TypeError, ValueError):
                errors.append(f'「{part}」强度无效')
                continue
            if name.isdigit():
                index = int(name)
                if not available:
                    errors.append('服务器上没有 LoRA')
                    continue
                if not 1 <= index <= len(available):
                    errors.append(f'序号 {index} 超出范围（1-{len(available)}）')
                    continue
                loras.append({'name': available[index - 1], 'strength_model': strength, 'strength_clip': strength})
                continue
            resolved, ambiguous = self._match_lora_name(name, available)
            if resolved:
                loras.append({'name': resolved, 'strength_model': strength, 'strength_clip': strength})
            elif ambiguous:
                errors.append(f'「{name}」匹配到多个：{'、'.join(ambiguous)}')
            else:
                errors.append(f'「{name}」没有匹配到任何 LoRA')
        return (loras, errors)

    @staticmethod
    def _clamp_strength(value) -> float:
        try:
            return max(-1.0, min(2.0, float(value)))
        except (TypeError, ValueError):
            return 1.0
