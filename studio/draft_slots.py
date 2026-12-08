"""Describe model form destinations to workbench tools without importing the model page."""
import hashlib
import json
import re

from .prompt_optimizer import TAG_LIMITS
from .ai_services import MAX_REFERENCE_IMAGES


class DraftSlotCatalog:
    def __init__(self, directories):
        self.directories = directories
        self._cache = {}

    def declaration(self, plugin):
        if plugin.key not in self._cache:
            try:
                manifest = json.loads((self.directories[plugin.key] / 'plugin.json').read_text(encoding='utf8'))
                if not isinstance(manifest, dict):
                    raise ValueError('模型清单必须是对象')
                rules = manifest.get('draft_slots', {})
                if not isinstance(rules, dict) or not rules.keys() <= {f.key for f in plugin.features}:
                    raise ValueError('draft_slots 必须按本模块已声明的生成方式列出')
                self._cache[plugin.key] = (rules, '')
            except (OSError, KeyError, ValueError):
                self._cache[plugin.key] = ({}, '无法解析模型清单中的 draft_slots，请检查生成方式标识与声明格式')
        return self._cache[plugin.key]


def _declared(entries, common):
    if not isinstance(entries, list) or len(entries) > 64:
        raise ValueError('每种方式须列出至多 64 个素材位置')
    result, keys, bindings = [], set(), set()
    for entry in entries:
        if not isinstance(entry, dict) or not {'key','title','bind'} <= entry.keys() <= {'key','title','bind','position'}:
            raise ValueError('素材位置须声明 key、title、bind')
        key, title, bind = entry['key'], entry['title'], entry['bind']
        if (not isinstance(key,str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,63}',key) or key in keys
                or not isinstance(title,str) or not 1 <= len(title.strip()) <= 160 or not isinstance(bind,str) or bind not in common):
            raise ValueError('位置标识重复、标题为空，或目标不属于此预设的当前生成方式')
        item = dict(common[bind], key=key, title=title.strip())
        pos = entry.get('position')
        if 'position' in entry:
            if bind != 'refs' or type(pos) is not int or not 1 <= pos <= item['limit']:
                raise ValueError('具名参考图位置超出此预设的额外参考图上限')
            item['position'] = pos
        if (bind,pos) in bindings:
            raise ValueError('多个素材位置绑定了同一输入')
        keys.add(key); bindings.add((bind,pos)); result.append(item)
    if ('refs',None) in bindings and any(b=='refs' and p is not None for b,p in bindings):
        raise ValueError('不能混用可插队的参考图列表与固定语义的参考图位置')
    return result


def declares_vision(entries):
    return isinstance(entries, list) and any(isinstance(e, dict) and e.get('bind') == 'visionImages' for e in entries)


def describe_mode(plugin, preset, f, rules, error):
    takes_image = f['source_allowed'] is not False and any(f.get(k) for k in ('native','native_edit','offers_source','min_images'))
    limit = f['limit'] if takes_image else 0
    mode = dict(key=f['key'], title=f['title'], imageLimit=limit, sourceLabel=f['source_label'] or '原图',
                declaredSlots=f['key'] in rules, textSlots=[], imageSlots=[])
    def text(key,title,length): return dict(key=key, bind=key, title=title, maxLength=length)
    slots = [text('prompt','主提示词',8000), text('loraTags','LoRA 激活词',TAG_LIMITS['lora_tags'])]
    tags = [('characterDetailTags','角色与特征标签','character_detail_tags')] if plugin.combined_character_tags else [
        ('characterTags','角色标签','character_tags'), ('featureTags','特征标签','feature_tags')]
    slots.extend(text(k,title,TAG_LIMITS[tag]) for k,title,tag in tags)
    if not f['single_prompt']:
        slots.extend(text('fields.'+field['key'],field['title'],4000) for field in f['fields'])
    if limit:
        slots.append(dict(key='source',bind='source',title=mode['sourceLabel']))
        if limit>1: slots.append(dict(key='refs',bind='refs',title='额外参考图',limit=limit-1))
        slots.append(dict(key='mask',bind='mask',title='局部蒙版'))
    # These are inputs to prompt analysis, not diffusion references. No original is required.
    if not takes_image or declares_vision(rules.get(f['key'])):
        slots.append(dict(key='visionImages',bind='visionImages',title='识图参考',limit=MAX_REFERENCE_IMAGES))
    if error: return dict(mode,slotError=error)
    if len({s['key'] for s in slots}) != len(slots):
        return dict(mode,slotError='模型声明了重复的表单字段，无法唯一定位素材')
    if mode['declaredSlots']:
        try: slots = _declared(rules[f['key']], {s['key']:s for s in slots})
        except ValueError as exc: return dict(mode,slotError=f'素材位置声明无效：{exc}')
    for slot in slots:
        mode['textSlots' if 'maxLength' in slot else 'imageSlots'].append(slot)
    # A stale picker may outlive a model update. Layout/order/translation do not identify a slot.
    signature = [plugin.key,preset,f['key'],limit,sorted(({k:v for k,v in s.items() if k!='title'} for s in slots),key=lambda s:s['key'])]
    mode['slotSchema'] = hashlib.sha256(json.dumps(signature,sort_keys=True).encode()).hexdigest()[:24]
    return mode
