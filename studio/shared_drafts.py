"""Validation for shared generation form data (never connection settings)."""
import math
import re

from .ai_services import MAX_REFERENCE_IMAGES

TEXT = frozenset("""prompt seed seedMode lora resize model feature parameter guidance role characterQuery
    characterTags featureTags characterDetailTags loraTags visionIntent visionResult visionAppliedPrefix
    visionAppliedResult visionOriginalPrompt visionResultFeature visionResultModel visionWrittenPrompt job""".split())
NUMBERS = frozenset('width height count strength denoise image'.split())
FLAGS = frozenset('extra media loraOpen loraAutoSelect charactersOpen visionOpen'.split())
ASSET = re.compile(r'[0-9a-f]{32}')


def _strings(obj, fields):
    return isinstance(obj, dict) and obj.keys() <= fields and all(
        value is None or isinstance(value, str) for value in obj.values())


def _asset(obj):
    return (isinstance(obj, dict) and obj.keys() <= {'id','name','width','height'}
            and isinstance(obj.get('id'), str) and ASSET.fullmatch(obj['id'])
            and ('name' not in obj or isinstance(obj['name'], str))
            and all(k not in obj or type(obj[k]) is int and 0 < obj[k] <= 100000 for k in ('width','height')))


def _number(value):
    return type(value) in (int, float) and abs(value) <= 2**53 and math.isfinite(value)


def safe_draft(patch):
    for key, value in patch.items():
        if key in TEXT:
            valid = (key in ('model', 'role', 'visionResultModel', 'visionResultFeature') and value is None
                     or isinstance(value, str) and len(value) <= 24000)
        elif key in NUMBERS:
            valid = _number(value)
        elif key in FLAGS:
            valid = type(value) is bool or value is None
        elif key in ('source', 'mask'):
            valid = value is None or _asset(value)
        elif key in ('refs', 'visionImages'):
            valid = isinstance(value, list) and len(value) <= (MAX_REFERENCE_IMAGES if key == 'visionImages' else 20) and all(_asset(item) for item in value)
        elif key == 'fields':
            # Historic model jobs may carry their structured layout inside options.
            valid = isinstance(value, dict) and all(isinstance(x,str) or k=='layout' and isinstance(x,list) for k,x in value.items())
        elif key == 'layout':
            valid = isinstance(value, list) and len(value) <= 20 and all(
                isinstance(x, dict) and x.get('kind') in ('text','object','character')
                and isinstance(x.get('bounds'), list) and len(x['bounds']) == 4
                and all(_number(n) for n in x['bounds'])
                and all(k not in x or isinstance(x[k], str) for k in ('text','description')) for x in value)
        elif key == 'filledPrompt':
            valid = value is None or (_strings(value, {'text','translationSource','model','feature','prefix','suffix'})
                and all(isinstance(value.get(k), str) for k in ('text','prefix','suffix')))
        elif key == 'loraSelection':
            valid = value is None or (isinstance(value, dict) and value.keys() <= {'text','texts','indices','loaded'}
                and isinstance(value.get('text'), str) and isinstance(value.get('texts'), list)
                and all(isinstance(x, str) for x in value['texts']) and isinstance(value.get('indices'), list)
                and all(type(x) is int and 0 <= x <= len(value['texts']) for x in value['indices'])
                and ('loaded' not in value or isinstance(value['loaded'], str)))
        else:
            valid = False
        if not valid:
            raise ValueError('共享草稿包含无效字段')
    return patch


class DraftConflict(ValueError):
    """Someone edited the draft after the caller read it."""


def current_input_mode(draft, target):
    """Resolve the model page's selection for a reader, never change it on its behalf."""
    presets = target['presets']
    preset = next((p for p in presets if p['name'] == draft.get('model')), None)
    if 'model' not in draft and len(presets) == 1:
        preset = presets[0]
    if not preset:
        return None, None
    features = preset['features']
    key = draft.get('feature', target['default'])
    mode = next((f for f in features if f['key'] == key), None)
    if not mode and 'feature' not in draft and len(features) == 1:
        mode = features[0]
    return preset['name'], mode


def _tool_mode(draft, patch, target, *, missing=ValueError):
    name, mode = current_input_mode(draft, target)
    if not mode or patch.get('model', name) != name or patch.get('feature', mode['key']) != mode['key']:
        raise missing('请先在模型模块选择底模和生成方式；素材插件不会切换它们')
    return mode


def _check_image_count(mode, count):
    limit = mode['imageLimit']
    if not limit:
        raise ValueError('此生成方式不接收原图，请选择支持图片的预设和生成方式')
    if count > limit:
        raise ValueError(f'此生成方式最多支持 {limit} 张图（含原图）')


def _place_materials(draft, placements, mode, check_asset, place_lora):
    """Operations run in order under the draft lock. Only return an entire valid patch."""
    if not isinstance(placements, list) or not 1 <= len(placements) <= 32:
        raise ValueError('一次需要指定 1～32 个写入位置')
    slots = {s['key']: s for s in (*mode['textSlots'], *mode['imageSlots'])}
    patch = {}
    for item in placements:
        if not isinstance(item, dict) or not isinstance(item.get('slot'), str):
            raise ValueError('素材位置无效')
        if (mode['declaredSlots'] or 'schema' in item) and item.get('schema') != mode['slotSchema']:
            raise DraftConflict('模型的素材位置已改变，请重新选择目标和位置')
        if item.get('kind') == 'lora':
            if (item.keys() != {'kind', 'slot', 'op', 'value', 'schema'} or item['slot'] != 'modelLoRA'
                    or item['schema'] != mode['slotSchema'] or not isinstance(item['op'], str) or place_lora is None):
                raise ValueError('模型的 LoRA 输入位置无效，请重新选择')
            patch.update(place_lora({**draft, **patch}, item['op'], item['value']))
            continue
        spec = slots.get(item['slot'])
        if not spec:
            raise ValueError('当前生成方式没有这个可写位置')
        slot, fixed = spec['bind'], spec.get('position')
        indexed = slot in ('refs', 'visionImages')
        required = {'slot', 'op', 'value'}
        if indexed and fixed is None:
            required.add('position')
        if item.keys() - {'schema'} != required:
            raise ValueError('请指定正确的素材位置、操作与内容')
        op, value = item['op'], item['value']
        if 'maxLength' in spec:
            if op not in ('append', 'replace') or not isinstance(value, str):
                raise ValueError('文字框只支持替换或追加文字')
            field = slot.startswith('fields.')
            if field:
                dest = patch.setdefault('fields', dict(draft.get('fields', {})))
                key = slot.removeprefix('fields.')
                old = dest.get(key, '')
            else:
                dest, key = patch, slot
                old = patch.get(key, draft.get(key, ''))
            if op == 'append' and not isinstance(old, str):
                raise ValueError('历史草稿中的该字段不是文字，不能追加')
            result = old + value if op == 'append' else value
            if len(result) > spec['maxLength']:
                raise ValueError(f"{spec['title']}最多 {spec['maxLength']} 字")
            dest[key] = result
            if slot == 'prompt':
                patch['filledPrompt'] = None
            continue
        if slot not in ('source', 'mask', 'refs', 'visionImages'):
            raise ValueError('当前生成方式没有这个可写位置')
        if op not in ('replace', 'insert') or not _asset(value):
            raise ValueError('图片位置只支持插入或替换已上传的图片')
        vision = slot == 'visionImages'
        if vision:
            images = patch.get(slot, draft.get(slot, []))
            if len(images) + (op == 'insert') > spec['limit']:
                raise ValueError(f"识图参考最多 {spec['limit']} 张")
        else:
            source = patch.get('source', draft.get('source'))
            if slot != 'source' and not source:
                raise ValueError('请先添加原图，再指定参考图或蒙版')
            images = patch.get('refs', draft.get('refs', []))
            _check_image_count(mode, 1 + len(images) + int(indexed and op == 'insert'))
        if indexed:
            position = item['position'] if fixed is None else fixed
            if fixed is not None and op == 'insert' and position != len(images) + 1:
                raise ValueError('固定用途图片不能插队；请选择空的下一位，或替换已有图片')
            if type(position) is not int or not 1 <= position <= len(images) + int(op == 'insert'):
                raise ValueError('参考图位置不存在；不能跳过空位或替换不存在的图片')
            updated = list(images)
            if op == 'insert':
                updated.insert(position - 1, value)
            else:
                updated[position - 1] = value
            patch[slot] = updated
        else:
            existing = patch.get(slot, draft.get(slot))
            if bool(existing) != (op == 'replace'):
                raise ValueError('该位置已有图片，请用替换' if existing else '该位置尚无图片，请用插入')
            patch[slot] = value
            if slot == 'source' and (not source or source['id'] != value['id']):
                patch['mask'] = None
        check_asset(value['id'])
        patch['visionOpen' if vision else 'media'] = True
    return patch


def edit_from_tool(draft, change, target, check_asset, place_lora=None):
    """Translate a tool handoff into a normal form patch. No generation side effects."""
    if isinstance(change, dict) and 'placements' in change:
        if not change.keys() <= {'model', 'feature', 'placements'}:
            raise ValueError('按位置写入不可与旧式草稿字段混用')
        patch = safe_draft({k: v for k, v in change.items() if k != 'placements'})
        placements = change['placements']
        # A previously published destination can disappear without a draft revision change.
        missing = DraftConflict if isinstance(placements, list) and any(
            isinstance(p, dict) and isinstance(p.get('schema'), str) for p in placements) else ValueError
        mode = _tool_mode(draft, patch, target, missing=missing)
        if mode.get('slotError'):
            raise missing(mode['slotError'])
        return safe_draft(_place_materials(draft, placements, mode, check_asset, place_lora))
    allowed = {'model', 'feature', 'prompt', 'source', 'mask', 'addImages'}
    if not isinstance(change, dict) or not change or not change.keys() <= allowed:
        raise ValueError('请提供有效的草稿修改字段')
    patch = safe_draft({k: v for k, v in change.items() if k != 'addImages'})
    if 'prompt' in patch:
        if len(patch['prompt']) > 8000:
            raise ValueError('提示词最多 8000 字')
        patch['filledPrompt'] = None  # Do not display the previous job’s composed prompt.
    images = change.get('addImages', [])
    if not isinstance(images, list) or len(images) > 20 or not all(_asset(a) for a in images):
        raise ValueError('请提供已上传的工作台图片')
    if 'source' in change:
        if change['source'] is None:
            patch['refs'] = []
        if not change['source'] or change['source']['id'] != (draft.get('source') or {}).get('id'):
            patch.setdefault('mask', None)
    source = patch.get('source', draft.get('source'))
    refs = list(patch.get('refs', draft.get('refs', [])))
    for asset in images:
        if source is None:
            source = patch['source'] = asset
        else:
            refs.append(asset)
            patch['refs'] = refs
    if change.get('mask') and not source:
        raise ValueError('请先添加原图，再添加蒙版')
    supplying_images = bool(images or change.get('source') or change.get('mask'))
    if target is not None and (supplying_images or 'model' in change or 'feature' in change or target['hasSlotDeclaration']):
        mode = _tool_mode(draft, patch, target)
        if (mode.get('slotError') or mode['declaredSlots']) and change.keys() - {'feature','model'}:
            raise ValueError(mode.get('slotError') or '此方式定义了专用素材位置，请通过位置选择器写入')
        if supplying_images:
            _check_image_count(mode, 1 + len(refs))
            patch['media'] = True
    for asset in [change.get('source'), change.get('mask'), *images]:
        if asset is not None:
            check_asset(asset['id'])
    # Older callers may identify the current form; these are guards, never edits.
    patch.pop('model', None)
    patch.pop('feature', None)
    return safe_draft(patch)
