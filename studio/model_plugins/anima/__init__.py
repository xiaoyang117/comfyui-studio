"""Self-contained anima model plugin."""
from dataclasses import replace
import json
import math
import re
from ...plugin_api import ModelProfile, Backend, PromptGuide, compact_name, preserved_prompt, background_prompt

from ...plugin_api import ORDINARY_LORA_DRAFT, Feature, Field, Plugin, PromptOutputPolicy

ANIMA_ENGLISH = (
    'Write the entire visual prompt in English only: use lowercase English tags and English sentences. '
    'Translate Chinese descriptions rather than repeating them. The only exception is exact on-image '
    'text explicitly quoted by the user: preserve it verbatim inside quotation marks. '
    'Return only the prompt, with no headings, explanations, or analysis.'
)
_QUOTED_TEXT = re.compile(r'“([^”\n]+)”|「([^」\n]+)」|『([^』\n]+)』|"([^"\n]+)"')
_HAN = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]')


def _anima_english(prompt, original):
    literals = {next(value for value in match.groups() if value is not None)
                for match in _QUOTED_TEXT.finditer(original)}
    description = _QUOTED_TEXT.sub(lambda match: '' if any(value in literals for value in match.groups() if value is not None)
                                   else match[0], prompt)
    return not _HAN.search(description) and bool(re.search(r'[A-Za-z]', description))


PLUGIN = Plugin('anima', 'Anima', 'anima', '用结构化描述生成单人或双角色立绘。', (
    Feature('anima_character', (
        Field('subject', '主体 / 数量', '1girl, solo；双角色时分别写清两人的特征'),
        Field('appearance', '外观 / 服装', '黑色短发、红色雨衣；标签或完整描述均可'),
        Field('action', '动作 / 构图', '动作、表情、镜头；双角色说明谁在左、谁在右'),
        Field('scene', '场景 / 画风', '背景、光线与插画风格'),
    ), '可补充完整场景关系；多角色分别描述外貌，英文标签用小写与空格'),
), 'anima_character')

def detect(name):
    text = str(name).casefold()
    compact = compact_name(text)
    if re.search(r'(^|[^a-z])anima(?=base|aesthetic|turbo|\d|[^a-z]|$)', text) or compact.startswith('animabase'):
        return 'anima_turbo' if 'turbo' in compact else ('anima_aesthetic' if 'aesthetic' in compact else 'anima_base')

def adjust_sampling(profile, policy, loras, feature, values):
    if policy != 'saved' and any('animaturbo' in compact_name(l['name']) and float(l.get('strength_model',0)) > 0 for l in loras):
        values.update(steps=8, cfg_scale=1)

def build_graph(ctx):
    return ctx.finish()


def prepare_prompt(prompt, options):
    details = [options.get(key,'').strip() for key in ('subject','appearance','action','scene') if options.get(key,'').strip()]
    if options['feature'] == 'anima_character' and details:
        return ', '.join(details) + ('. ' + prompt.strip() if prompt.strip() else '')
    return preserved_prompt(prompt, options)


FEATURE_RULES = {
    'anima_character': dict(title='角色立绘 / 双角色描述', source_allowed=False, single_prompt=True, legacy_prompt_fields=('subject','appearance','action','scene'), prompt_required=True, prompt_hint='例如：两个角色走在雨后的街上，左侧是黑发红雨衣的女孩，右侧是撑伞的金发少年，暖色路灯，水彩插画')
}

PLUGIN = replace(
    PLUGIN,
    features=tuple(replace(f, **FEATURE_RULES.get(f.key, {})) for f in PLUGIN.features),
    profiles=(ModelProfile(
        'anima_base', 'Anima Base', 'anima', '角色、立绘和插画；可混写英文标签与完整场景描述。',
        clip_patterns=('qwen306b', 'qwen3b06b', 'animabasetxt', 'animabasev10txt'),
        vae_patterns=('qwenimagevae',)), ModelProfile(
        'anima_aesthetic', 'Anima Aesthetic', 'anima', '默认画风更稳定；通常不需要 score_* 质量标签。',
        clip_patterns=('qwen306b', 'animabasetxt', 'animabasev10txt'), vae_patterns=('qwenimagevae',)), ModelProfile(
        'anima_turbo', 'Anima Turbo', 'anima', '快速试稿，蒸馏版使用 CFG 1；不要套用 Base 的步数。',
        steps=8, cfg=1, quality_steps=12, quality_cfg=1,
        clip_patterns=('qwen306b', 'animabasetxt', 'animabasev10txt'), vae_patterns=('qwenimagevae',)),),
    detect=detect,
    assets=('page.js',),
    page_asset='page.js', lora_draft=ORDINARY_LORA_DRAFT,
    order=10,
    detect_priority=50,
    prompt_guide=PromptGuide(
        'Anima',
        '主体提示词必须用英文，即使用户用中文提需求。简单立绘用英文视觉标签；复杂动作、物体关系和多角色用完整英文句子说明。'
        '标签用小写、用空格替代下划线。依次交代主体数量、外观与服饰、动作、构图、背景和画风；多角色分别写出特征与位置。'
        '禁止擅加角色、画师、LoRA 名称或质量词。指定画面文字除外：放在引号里，逐字保留原文。',
        '1girl, solo, short black hair, red raincoat, holding an umbrella, medium shot, '
        'rainy street, wet pavement, soft rim lighting, anime illustration',
    ),
    prompt_output_policy=PromptOutputPolicy(
        ANIMA_ENGLISH, _anima_english,
        'Rewrite from the original request in English. Do not output any Chinese description.',
        'Anima 的 AI 优化仍然返回了非英文描述，未提交生图。请重试或关闭优化后手动填写。',
    ),
    combined_character_tags=True,
    lora_open_by_default=True,
    adjust_sampling=adjust_sampling,
    prepare_prompt=prepare_prompt,
    build_graph=build_graph,
)
