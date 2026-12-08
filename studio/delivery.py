"""Sending progress notes, settings pages and finished images back to chat."""
import logging
from pathlib import Path
from typing import Optional

from .bed_uploader import upload_image
from .domain import Image, Text, Keyboard, Event, MessageChain
from .jobs import UPSCALE_BUTTON

logger = logging.getLogger("studio.generation")


class DeliveryMixin:
    def _image_dir(self) -> Path:
        path = self._data_dir / 'images'
        path.mkdir(parents=True, exist_ok=True)
        return path

    async def _upload_one(self, path: Path) -> tuple[Optional[str], str]:
        """Upload one local image to the bed; returns (url, error)."""
        return await upload_image(base_url=str(self.plugin_cfg.get('bed_base_url') or ''), upload_path=str(self.plugin_cfg.get('bed_upload_path') or '/upload'), file_field=str(self.plugin_cfg.get('bed_file_field') or 'files'), token=str(self.plugin_cfg.get('bed_token') or ''), file_bytes=path.read_bytes(), filename=path.name, timeout=self._float('request_timeout', 120.0))

    @staticmethod
    def _md_lines(urls: list[str], width: int, height: int) -> list[str]:
        return [f'![img #{width}px #{height}px]({url})' for url in urls]

    def _buttons_payload(self, job: dict) -> Optional[dict]:
        """Button bar: rerun, upscale, and insert source URLs for manual copying."""
        comfy_prefix = str(self.plugin_cfg.get('command_prefix') or '/comfy').strip()
        upscale_prefix = str(self.plugin_cfg.get('upscale_command_prefix') or '/upscale').strip()
        scale = min(2.0, max(1.1, self._float('upscale_scale', 1.5)))
        everyone = {'type': 2}
        job_id = job.get('id')
        upscale_action = f'{UPSCALE_BUTTON} {job_id} {scale:g}' if job_id else upscale_prefix
        row1 = [{'id': 'b_again', 'render_data': {'label': '再来一张', 'style': 1}, 'action': {'type': 1, 'data': f'{comfy_prefix} again', 'permission': everyone}}, {'id': 'b_upscale', 'render_data': {'label': f'{scale:g}倍放大', 'style': 1}, 'action': {'type': 1, 'data': upscale_action, 'permission': everyone}}]
        rows = [{'buttons': row1}]
        urls = job.get('urls') or []
        if urls:
            row2 = []
            for index, url in enumerate(urls[:4]):
                label = '复制链接' if len(urls) == 1 else f'复制链接 {index + 1}'
                row2.append({'id': f'b_link{index}',
                    'render_data': {'label': label, 'visited_label': '链接已填入', 'style': 0},
                    'action': {'type': 2, 'data': url, 'permission': everyone,
                               'enter': False, 'reply': False,
                               'unsupport_tips': '当前 QQ 版本不支持填入链接，请升级 QQ 后重试'}})
            for offset in range(0, len(row2), 2):
                rows.append({'buttons': row2[offset:offset + 2]})
        return {'content': {'rows': rows}}

    def _keyboard_marker(self, payload: dict):
        return Keyboard(payload)

    async def _deliver_job(self, job: dict):
        """Directly send a finished job's images to its session."""
        if job['delivered']:
            return
        async with self._deliver_lock:
            await self._deliver_job_locked(job)

    async def _deliver_job_locked(self, job: dict):
        if job['delivered']:
            return
        try:
            if job['status'] == 'failed':
                message = '放大失败' if job.get('upscale_scale') is not None else '绘图失败了'
                await self.ctx.send_message_chain(job['session'], MessageChain([Text(f'{message}：{job["error"]}')]))
                job['delivered'] = True
                return
            if job.get('source') != 'llm' and self._send_mode == 'markdown' and job['files']:
                local = [str(Path(p).resolve()) for p in job['files']]
                md = '\n'.join(self._md_lines(local, job['width'], job['height']))
                chain = [Text(md)]
                if self.plugin_cfg.get('buttons_enabled', True):
                    payload = self._buttons_payload(job)
                    marker = self._keyboard_marker(payload) if payload else None
                    if marker is not None:
                        chain.append(marker)
                await self.ctx.send_message_chain(job['session'], MessageChain(chain))
                job['sent_count'] = len(job['files'])
            else:
                first_error = None
                job['sent_count'] = 0
                for file_path in job['files']:
                    try:
                        await self.ctx.send_message_chain(job['session'], MessageChain([Image(image=str(file_path))]))
                    except Exception as exc:
                        # Don't retry an uncertain QQ send, but don't skip the rest.
                        if first_error is None:
                            first_error = exc
                    else:
                        job['sent_count'] += 1
                if first_error is not None:
                    raise first_error
            job['delivered'] = True
        except Exception as exc:
            job['delivery_error'] = str(exc)
            logger.error('[comfyui_studio] direct send failed: %s', exc)

    async def _reply(self, event: Event, text: str):
        await self.ctx.send_message_chain(event.session.sid, MessageChain([Text(text)]))

    async def _send_settings_page(self, event, text, payload, choices, draft):
        marker = self._keyboard_marker(payload)
        if marker is None:
            lines = []
            for label, action, value in choices:
                lines.append(f'{label}：/__comfy_settings {draft['token']} {draft['revision']} {action} {value}')
            text += '\n按钮不可用，可复制对应选项的指令：\n' + '\n'.join(lines)
        chain = [Text('# 生图设置\n' + text)]
        if marker is not None:
            chain.append(marker)
        await self.ctx.send_message_chain(self._event_owner(event)[0], MessageChain(chain))

    async def _notify_generation(self, event, job):
        preset = job.get('preset') or {}
        model = preset.get('name') or job.get('unet') or str(self.plugin_cfg.get('unet_name') or '自动选择可用底模')
        dimensions = f'{job['width']} × {job['height']}' if job['width'] and job['height'] else '跟随原图（受尺寸上限限制）'
        lora_note = '、'.join(job.get('loras') or []) or '不使用'
        mode = '图生图' if job.get('mode') == 'img2img' else '文生图'
        skipped = job.get('skipped_loras') or []
        skip_note = f'\n已跳过不适配或不可用的 LoRA：{'、'.join(skipped)}' if skipped else ''
        scale = job.get('upscale_scale')
        if scale is not None:
            header = f'正在放大 · 目标 {scale:g} 倍'
            original = f'{job["input_width"]} × {job["input_height"]}'
            size_info = f'原图：{original}\n输出尺寸：{dimensions}\n重绘幅度：{job["denoise"]:g}'
        else:
            header = f'正在生成 · {mode}'
            size_info = f'分辨率：{dimensions}\n张数：{job["count"]}'
        await self.ctx.send_message_chain(job['session'], MessageChain([Text(
            f'{header}\n底模：{model}\n{size_info}\nLoRA：{lora_note}{skip_note}\n完成后会发到当前会话。'
        )]))
