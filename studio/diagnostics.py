"""Read-only setup diagnostics, shared by the desktop and command line."""
import asyncio
from dataclasses import asdict, dataclass
import importlib.util
from pathlib import Path
import sys

from .comfy_client import ComfyClient
from .config import ConfigStore
from .domain import ROOT
from .settings import effective_config, validate_config
from .model_profiles import model_profile, sampling_parameters, text_workflow_nodes


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    detail: str


def config_checks(config):
    try:
        config = validate_config(config)
    except (ValueError, TypeError) as exc:
        return [Check('配置格式', 'error', str(exc))]
    checks = [Check('配置格式', 'ok', '参数校验通过')]
    g, bot = config['generation'], config['bot']
    checks.append(Check('绘图开关', 'ok' if g['enabled'] else 'warning',
                        '已开启' if g['enabled'] else '请在「绘图配置」开启绘图功能'))
    checks.append(Check('模型预设', 'ok' if g['model_presets'] else 'warning',
                        f'已配置 {len(g["model_presets"])} 套预设' if g['model_presets']
                        else '可使用默认模型本地绘图；使用 /ai 前请添加至少一套模型预设'))
    checks.append(Check('QQ 接入（可选）', 'ok' if bot.get('app_id') and bot.get('app_secret') else 'warning',
                        '已填写凭据，连接状态请在「官 Bot」查看' if bot.get('app_id') and bot.get('app_secret')
                        else '尚未填写凭据，可先使用「本地绘图」；接入 QQ 时到「官 Bot」扫码授权'))
    checks.append(Check('AI 规划（可选）', 'ok' if config['ai']['enabled'] else 'info',
                        '已开启；网络连通性可在「AI 模式」单独测试' if config['ai']['enabled']
                        else '未开启，不影响手动提示词绘图'))
    civitai = config['civitai']
    if civitai['enabled']:
        folder = civitai['download_dir']
        valid = not folder or Path(folder).expanduser().is_dir()
        checks.append(Check('LoRA 超市下载目录', 'ok' if valid else 'warning',
                            ('使用便携库 data/lora-library' if not folder else '自定义目录存在') if valid else
                            '自定义目录不存在，请在「LoRA 超市 → 接入配置」重新选择或留空'))
        checks.append(Check('LoRA 超市 QQ 接入', 'ok' if civitai['chat_enabled'] else 'info',
                            f'聊天指令已启用，已设置 {len(civitai["admin_ids"])} 位下载管理员'
                            if civitai['chat_enabled'] else '未开启，不影响桌面使用'))
    else:
        checks.append(Check('LoRA 超市（可选）', 'info', '尚未启用，可在 LoRA 超市页配置'))
    return checks


async def comfy_checks(config):
    g = effective_config(config)['generation']
    try:
        client = ComfyClient(g['comfy_url'], timeout=8)
        info = await client.object_info()
    except Exception:
        return [Check('ComfyUI 连接', 'error', '无法读取节点列表。请先启动 ComfyUI，并检查「绘图配置」中的地址和网络连接。')]
    checks = [Check('ComfyUI 连接', 'ok', '已读取节点与模型列表')]
    required = {'UNETLoader', 'CLIPLoader', 'VAELoader', 'CLIPTextEncode', 'EmptyLatentImage',
                'KSampler', 'VAEDecode', 'SaveImage'}
    missing = sorted(required - info.keys())
    checks.append(Check('文生图节点', 'error' if missing else 'ok',
                        '缺少：' + '、'.join(missing) if missing else '基础节点齐全'))
    models = [('默认模型', {'unet': g['unet_name'], 'clip': g['clip_name'], 'vae': g['vae_name']})]
    models.extend((p['name'], p) for p in g['model_presets'])
    for title, model in models:
        missing_files = []
        for key, node, param, fallback in (
            ('unet', 'UNETLoader', 'unet_name', 'unet_name'),
            ('clip', 'CLIPLoader', 'clip_name', 'clip_name'),
            ('vae', 'VAELoader', 'vae_name', 'vae_name'),
        ):
            name = model.get(key) or g[fallback]
            options = client._required_options(info, node, param)
            # An empty default UNET is deliberately resolved to the first available one.
            if key == 'unet' and not name and options:
                continue
            if name not in options:
                missing_files.append(f'{key}: {name or "尚未选择"}')
        checks.append(Check(f'模型 · {title}', 'warning' if missing_files else 'ok',
                            '请重新选择文件：' + '；'.join(missing_files) if missing_files else '底模、编码器和 VAE 文件均存在'))
        profile_preset = {'model_family': g.get('model_family', 'auto')} if title == '默认模型' else model
        profile = model_profile(model.get('unet') or g['unet_name'], profile_preset)
        if profile.key != 'generic':
            missing_nodes = sorted(text_workflow_nodes(profile).difference(info))
            clip_types = client._required_options(info, 'CLIPLoader', 'type')
            detail = '缺少专用节点：' + '、'.join(missing_nodes) if missing_nodes else profile.label + ' 专用文生图节点齐全'
            missing_type = bool(clip_types) and profile.clip_type not in clip_types
            if missing_type:
                detail += f'；编码器类型列表缺少 {profile.clip_type}'
            checks.append(Check(f'模型适配 · {title}', 'error' if missing_nodes or missing_type else 'ok', detail))
            sampling = sampling_parameters(profile, model, g)
            checks.append(Check(f'模型用途 · {title}', 'info', profile.description +
                                f' 当前策略：{sampling["steps"]} 步，CFG {sampling["cfg_scale"]:g}。'))
    return checks


def report_text(checks):
    labels = {'ok': '通过', 'warning': '待配置', 'error': '失败', 'info': '说明'}
    return '\n'.join(f'[{labels[c.status]}] {c.name}：{c.detail}' for c in checks)


async def inspect_environment(root=ROOT, *, connect=False):
    checks = [Check('Python', 'ok' if sys.version_info[:2] >= (3, 12) else 'error',
                    '.'.join(map(str, sys.version_info[:3])) + '（要求 3.12 或以上）')]
    missing = [name for name in ('httpx', 'aiohttp', 'PIL', 'win32crypt', 'cryptography', 'qrcode')
               if importlib.util.find_spec(name) is None]
    checks.append(Check('依赖', 'error' if missing else 'ok',
                        '缺少：' + '、'.join(missing) if missing else '运行依赖齐全'))
    try:
        config = ConfigStore(root).load_effective()
        checks.extend(config_checks(config))
    except (ValueError, OSError) as exc:
        checks.append(Check('配置读取', 'error', str(exc)))
        return checks
    if connect and not any(c.status == 'error' for c in checks):
        checks.extend(await comfy_checks(config))
    return checks


def run_checks(*, connect=False, as_json=False, root=ROOT, report=None):
    import json
    checks = asyncio.run(inspect_environment(root, connect=connect))
    output = json.dumps([asdict(c) for c in checks], ensure_ascii=False, indent=2) if as_json else report_text(checks)
    if report:
        path = Path(report)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(output + '\n', encoding='utf-8')
    if sys.stdout:
        print(output)
    return int(any(c.status == 'error' for c in checks))
