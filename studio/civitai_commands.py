"""Civitai chat commands, with per-user cursors and administrator-only writes."""
import shlex
import time

from .civitai_client import CivitaiError, identifier, safe_files
from .civitai_library import status_text


HELP = ('C站 LoRA 指令（也可用 /civitai）：\n'
        '/c站 搜索 关键词、模型ID或C站链接 [--base "SDXL 1.0"]\n'
        '/c站 下一页\n'
        '/c站 版本 模型ID或C站链接 [--page 2]\n'
        '/c站 下载 版本ID --model 预设编号 [--file 文件ID]\n'
        '/c站 状态 [任务ID]\n'
        '/c站 刷新 任务ID：下载后重新检查 ComfyUI\n'
        '/c站 使用 任务ID：显示触发词与绘图指令\n'
        '/c站 取消 任务ID\n'
        '/c站 身份：查看自己的 OpenID\n'
        '下载、刷新和取消需要管理员权限；请在桌面 C站 LoRA 页配置。\n'
        '下载前请确认 LoRA 底模系列与所选预设匹配。')


def arguments(parts, allowed):
    positional, options = [], {}
    i = 0
    while i < len(parts):
        token = parts[i]
        if token.startswith('--'):
            if token not in allowed or token in options or i + 1 >= len(parts) or parts[i + 1].startswith('--'):
                raise CivitaiError('参数格式无效，请发送 /c站 帮助 查看用法')
            options[token] = parts[i + 1]
            i += 2
        else:
            positional.append(token)
            i += 1
    return positional, options


class CivitaiCommandsMixin:
    async def _handle_civitai(self, event, text):
        try:
            answer = await self._civitai_command(event, text)
        except (CivitaiError, ValueError) as exc:
            answer = str(exc) or 'C站指令参数无效，请发送 /c站 帮助'
        except Exception:
            answer = 'C站暂时无法响应，请检查网络后重试'
        await self._reply(event, answer)

    async def _civitai_command(self, event, text):
        try:
            parts = shlex.split(text)
        except ValueError:
            raise CivitaiError('引号没有闭合；底模系列含空格时请使用成对的英文双引号') from None
        action = parts.pop(0).casefold() if parts else '帮助'
        if action in ('帮助', 'help'):
            return HELP
        user = str(event.message.sender.user_id)
        owner = f'{event.session.adapter_name}:{user}'
        if action in ('身份', 'id'):
            return f'你的 OpenID：{user}\n在桌面「LoRA 超市 → 接入配置 → 下载管理员」中添加后保存。'
        library = getattr(self.ctx, 'civitai', None)
        if library is None:
            raise CivitaiError('当前运行环境没有启用 C站功能，请使用桌面版')
        config = library.settings()
        if not config['chat_enabled']:
            raise CivitaiError('LoRA 超市的 QQ 指令未启用；请使用桌面版')
        admin = user in config.get('admin_ids', [])
        if action in ('下载', 'download', '取消', 'cancel', '刷新', 'refresh') and not admin:
            raise CivitaiError('仅下载管理员可操作；发送 /c站 身份 查看 OpenID，由桌面管理员添加')
        if action in ('搜索', 'search', '下一页', 'next'):
            cache = getattr(self, '_civitai_searches', {})
            self._civitai_searches = {k: v for k, v in cache.items() if time.monotonic() - v['time'] < 600}
            key = (owner, event.session.sid)
            cursor = None
            if action in ('下一页', 'next'):
                if parts:
                    raise CivitaiError('下一页指令不需要额外参数')
                entry = self._civitai_searches.get(key)
                if not entry or not entry.get('cursor'):
                    raise CivitaiError('没有下一页或搜索已过期，请重新搜索')
                query, base, cursor = entry['query'], entry['base'], entry['cursor']
            else:
                args, options = arguments(parts, {'--base'})
                query, base = ' '.join(args), options.get('--base', '')
            result = await library.search(query, base, cursor)
            if len(self._civitai_searches) >= 128:
                self._civitai_searches.pop(next(iter(self._civitai_searches)))
            self._civitai_searches[key] = {'query': query, 'base': base, 'cursor': result['next_cursor'], 'time': time.monotonic()}
            lines = [f'C站 LoRA 搜索：{query}']
            for item in result['items']:
                families = '、'.join(dict.fromkeys(v['base_model'] for v in item['versions']))[:120]
                lines.append(f'模型 {item["id"]} · {item["name"]}\n底模系列：{families or "见版本详情"}')
            if not result['items']:
                lines.append('没有找到结果，可换英文关键词或移除底模筛选。')
            lines.append('/c站 版本 模型ID 查看版本和触发词')
            if result['next_cursor']:
                lines.append('/c站 下一页 继续查看')
            return '\n\n'.join(lines)
        if action in ('版本', 'versions'):
            args, options = arguments(parts, {'--page'})
            if len(args) != 1:
                raise CivitaiError('用法：/c站 版本 模型ID或C站链接 [--page 2]')
            page = identifier(options.get('--page', 1))
            model = await library.versions(args[0])
            total_pages = max(1, (len(model['versions']) + 3) // 4)
            if page > total_pages:
                raise CivitaiError(f'版本列表只有 {total_pages} 页，请使用有效页码')
            lines = [f'{model["name"]} · 第 {page}/{total_pages} 页']
            for version in model['versions'][(page - 1) * 4:page * 4]:
                files = '；'.join(f'{f["id"]} · {f["size_bytes"] / 1048576:.1f} MB' for f in safe_files(version)[:4])
                words = ', '.join(version['trigger_words'])[:250] or '无'
                lines.append(f'版本 {version["id"]} · {version["name"]}\n底模：{version["base_model"]}\n文件：{files or "暂无可下载 SafeTensor"}\n触发词：{words}')
            if page < total_pages:
                lines.append(f'/c站 版本 {model["id"]} --page {page + 1} 查看下一页')
            lines.append('/c站 下载 版本ID --model 预设编号（底模列表见 /model）')
            return '\n\n'.join(lines)
        if action in ('下载', 'download'):
            args, options = arguments(parts, {'--model', '--file'})
            if len(args) != 1 or '--model' not in options:
                raise CivitaiError('用法：/c站 下载 版本ID --model 预设编号 [--file 文件ID]')
            job = library.start(identifier(args[0]), options['--model'], options.get('--file'), owner)
            return f'已创建下载任务：{job["id"]}\n使用 /c站 状态 {job["id"]} 查看进度。下载完成后会检查 ComfyUI 并关联所选预设。'
        if action in ('状态', 'status') and not parts:
            jobs = [j for j in library.snapshot() if admin or j.get('owner') == owner][:5]
            return '\n\n'.join(status_text(j) for j in jobs) or '暂无下载任务'
        if action not in ('状态', 'status', '使用', 'use', '取消', 'cancel', '刷新', 'refresh'):
            return HELP
        if len(parts) != 1:
            raise CivitaiError('请在指令后提供任务 ID，例如：/c站 状态 任务ID')
        job = library.find(parts[0])
        if not admin and job.get('owner') != owner:
            raise CivitaiError('只能查看自己的下载任务')
        if action in ('取消', 'cancel'):
            job = await library.cancel(job['id'])
        elif action in ('刷新', 'refresh'):
            job = await library.refresh(job['id'])
        job = library.public_job(job)
        answer = status_text(job)
        if job['status'] == 'ready':
            answer += '\n\n绘图指令（可继续补充画面描述）：\n' + library.usage(job)
        return answer
