"""Stable plugin contract. This module must not import Studio services or plugins.

Plugins depend on this contract and their own files only. The host owns IO,
configuration, queues and delivery; plugins own all model-specific decisions.
"""
from dataclasses import dataclass, field
import re
from typing import Callable, Protocol

API_VERSION = 1


def compact_name(value):
    return re.sub(r'[^a-z0-9]', '', str(value).casefold())


@dataclass(frozen=True)
class ModelProfile:
    key: str
    label: str
    family: str
    description: str
    clip_type: str = 'stable_diffusion'
    alignment: int = 8
    steps: int = 30
    cfg: float = 4
    sampler: str = 'euler'
    scheduler: str = 'simple'
    quality_steps: int = 40
    quality_cfg: float = 4.5
    max_images: int = 1
    backend: str = 'standard'
    clip_patterns: tuple = ()
    vae_patterns: tuple = ()
    recommend_sampling: bool = True
    quality_sampler: str = ''
    text_nodes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Field:
    key: str
    title: str
    placeholder: str = ''


@dataclass(frozen=True)
class Feature:
    key: str
    fields: tuple[Field, ...] = ()
    prompt_hint: str = ''
    source_label: str = ''
    source_allowed: bool = True
    role_lora: bool = False
    layout: bool = False
    guidance_allowed: bool = True
    title: str = ''
    profile_keys: tuple[str, ...] = ()
    min_images: int = 0
    required_fields: tuple[tuple[str, str], ...] = ()
    backend: str = ''
    single_prompt: bool = False
    legacy_prompt_fields: tuple[str, ...] = ()
    prompt_required: bool = False

    def supports(self, profile):
        return not self.profile_keys or profile.key in self.profile_keys


@dataclass(frozen=True)
class Backend:
    key: str
    family: str = ''
    native: bool = False
    limit: int = 1
    alignment: int = 8
    preserve_alpha: bool = False
    requires_role: bool = False
    nodes: frozenset[str] = frozenset()
    probe_node: str = ''
    native_edit: bool = False
    hint: str = ''
    offers_source: bool = False


@dataclass(frozen=True)
class PromptGuide:
    label: str
    instruction: str
    example: str


@dataclass(frozen=True)
class AiImage:
    """A host-prepared image; plugins never need paths or credentials."""
    mime_type: str
    data: bytes


class AiServices(Protocol):
    """Injected, asynchronous text and vision service owned by the host."""

    async def complete(self, instruction: str, user: str,
                       images: tuple[AiImage, ...] = ()) -> str:
        ...


@dataclass(frozen=True)
class ReferencePromptContext:
    ai: AiServices
    images: tuple[AiImage, ...]
    intent: str
    guide: str
    model_file: str
    profile: ModelProfile
    feature: str
    options: dict


@dataclass
class WorkflowContext:
    graph: dict
    profile: ModelProfile
    backend: str
    positive: str
    negative: str
    width: int
    height: int
    batch: int
    input_image: str | None
    image_nodes: list[str]
    image_links: list
    preserve_alpha: bool = False
    guidance_end: float | None = None
    finalize: Callable[[dict], dict] | None = field(default=None, repr=False)

    def finish(self):
        """Finish shared sampling/LoRA wiring and return the workflow to the host."""
        return self.finalize(self.graph) if self.finalize else self.graph

    def add_node(self, class_type, inputs):
        node_id = str(max((int(k) for k in self.graph if str(k).isdigit()), default=0) + 1)
        self.graph[node_id] = {'class_type': class_type, 'inputs': inputs}
        return [node_id, 0]


@dataclass(frozen=True)
class PromptOutputPolicy:
    instruction: str
    accepts: Callable[[str, str], bool]
    retry_instruction: str
    error: str


@dataclass(frozen=True)
class LoraDraftInput:
    """A model module's LoRA choices and the form patch they produce."""
    actions: Callable[[dict], tuple[tuple[str, str], ...]]
    place: Callable[[dict, str, str], dict]


def _ordinary_lora_actions(draft):
    return (('replace', '替换 · 普通 LoRA（' + draft['lora'] + '）'),) if draft.get('lora') else (('add', '添加 · 普通 LoRA'),)


def _ordinary_lora_place(draft, operation, filename):
    # Modules opting in to the standard ordinary-LoRA control only change this field.
    return {'lora': filename, 'loraOpen': True}


ORDINARY_LORA_DRAFT = LoraDraftInput(_ordinary_lora_actions, _ordinary_lora_place)


@dataclass(frozen=True)
class Plugin:
    key: str
    title: str
    family: str
    summary: str
    features: tuple[Feature, ...]
    default: str
    native_sizes: str = ''
    guidance: str = ''
    layout_editor: Callable | None = field(default=None, repr=False)
    api_version: int = API_VERSION
    profiles: tuple[ModelProfile, ...] = ()
    backends: tuple[Backend, ...] = ()
    detect: Callable | None = field(default=None, repr=False)
    adjust_sampling: Callable | None = field(default=None, repr=False)
    validate_options: Callable | None = field(default=None, repr=False)
    prepare_prompt: Callable | None = field(default=None, repr=False)
    structured_prompt: Callable | None = field(default=None, repr=False)
    build_graph: Callable | None = field(default=None, repr=False)
    guidance_end: Callable | None = field(default=None, repr=False)
    upscale: Callable | None = field(default=None, repr=False)
    role_match: Callable | None = field(default=None, repr=False)
    prompt_guide: PromptGuide | None = None
    option_fields: tuple[str, ...] = ()
    guidance_option: str = ''
    tool_nodes: tuple[tuple[str, frozenset[str]], ...] = ()
    assets: tuple[str, ...] = ()
    layout_asset: str = ''
    order: int = 100
    detect_priority: int = 100
    alpha_features: tuple[str, ...] = ()
    ai_edit_feature: str = ''
    validate_layout: Callable | None = field(default=None, repr=False)
    compile_layout: Callable | None = field(default=None, repr=False)
    is_layout_prompt: Callable | None = field(default=None, repr=False)
    detect_backend: Callable | None = field(default=None, repr=False)
    guidance_info: Callable | None = field(default=None, repr=False)
    alpha_warning: str = '请检查配套 VAE，并补充透明背景要求'
    reference_prompt: Callable | None = field(default=None, repr=False)

    prompt_output_policy: PromptOutputPolicy | None = None
    combined_character_tags: bool = False
    lora_open_by_default: bool = False
    page_asset: str = ''
    lora_draft: LoraDraftInput | None = None

    def supports(self, profile):
        return profile.family == self.family

    def feature(self, key, profile=None):
        return next((f for f in self.features if f.key == key and
                     (profile is None or self.supports(profile) and f.supports(profile))), None)


PRESERVE = Field('preserve', '额外保留', '可选；产品字样、人物身份或其他不可修改的内容')
BACKGROUND = Field('background', '新背景', '例如：暖色摄影棚、浅灰渐变背景')
REPLACE_BACKGROUND = Feature('replace_background', (BACKGROUND, PRESERVE), '描述新背景与想保留的细节',
                            title='替换背景', min_images=1,
                            required_fields=(('background', '请描述要换成的背景'),))
MULTI_EDIT = Feature('multi_edit', (PRESERVE,), '说明每张参考图的用途，以及希望修改或保留的细节',
                     title='多图参考编辑', min_images=1)


def preserved_prompt(prompt, options):
    preserve = options.get('preserve', '').strip()
    return prompt.strip() + (' Preserve: ' + preserve if preserve else '')


def background_prompt(prompt, options):
    return ('Change only the background of <Picture 1> to ' + options['background'].strip()
            + '. Preserve the subject, face, clothes, pose and product details. '
            + preserved_prompt(prompt, options))
