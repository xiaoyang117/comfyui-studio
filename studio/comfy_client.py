"""ComfyUI HTTP client for the comfyui_studio plugin.

Talks to a ComfyUI server over its plain HTTP API:
- ``GET  /system_stats``          health check
- ``GET  /object_info[/{node}]``  node schemas (available checkpoints, samplers...)
- ``POST /prompt``                queue a prompt graph
- ``GET  /history/{prompt_id}``   poll execution results
- ``GET  /view``                  download generated images

Only the standard httpx async client is used; no websocket is needed since
history polling is fully adequate for one-shot generation jobs.
"""

from __future__ import annotations

import asyncio
import ipaddress
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlsplit

import httpx


@dataclass
class ComfyImageRef:
    """One output image reported by ComfyUI history."""

    filename: str
    subfolder: str = ""
    folder_type: str = "output"


@dataclass
class ComfyJobResult:
    """Outcome of waiting for a queued prompt."""

    ok: bool
    prompt_id: str = ""
    images: list[ComfyImageRef] = field(default_factory=list)
    error: str = ""

    @property
    def status(self) -> str:
        return "done" if self.ok else "failed"


class ComfyClientError(RuntimeError):
    """Raised when the ComfyUI server cannot be reached or misbehaves."""


class ComfyClient:
    """Small async wrapper around the ComfyUI REST API."""

    def __init__(self, base_url: str, timeout: float | None = 120.0):
        self.base_url = (base_url or "").rstrip("/")
        self.timeout = timeout

    _RETRY_DELAYS = (0.3, 1.0, 2.5)
    _CONNECT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout)
    _READ_ERRORS = _CONNECT_ERRORS + (httpx.ReadError, httpx.ReadTimeout, httpx.RemoteProtocolError)

    def _client(self) -> httpx.AsyncClient:
        host = urlsplit(self.base_url).hostname or ''
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = host.rstrip('.').lower() == 'localhost'
        # HTTP(S)_PROXY must not divert requests intended for this machine.
        return httpx.AsyncClient(timeout=None if self.timeout is None else httpx.Timeout(self.timeout, connect=min(5.0, self.timeout)),
                                 trust_env=not loopback)

    def _endpoint_label(self) -> str:
        # Errors are shown in QQ as well as the desktop. Don't expose URL
        # credentials, query strings, or an authenticated proxy path.
        try:
            url = urlsplit(self.base_url)
            host = url.hostname
            if host and url.scheme in ('http', 'https'):
                if ':' in host:
                    host = f'[{host}]'
                port = url.port
                return f'{url.scheme}://{host}' + (f':{port}' if port else '')
        except ValueError:
            pass
        return '已配置的地址'

    async def _request(self, method, path, **kwargs):
        retry_on = self._READ_ERRORS if method == 'GET' else self._CONNECT_ERRORS
        # A read can be replayed. A write may be replayed only if the socket
        # was never connected; a lost reply does not prove the write failed.
        async with asyncio.timeout(self.timeout):
            async with self._client() as client:
                for delay in (*self._RETRY_DELAYS, None):
                    try:
                        response = await client.request(method, f'{self.base_url}{path}', **kwargs)
                    except retry_on:
                        if delay is None:
                            raise
                        await asyncio.sleep(delay)
                    else:
                        response.raise_for_status()
                        return response

    async def _read_object(self, path, description):
        try:
            result = (await self._request('GET', path)).json()
            if not isinstance(result, dict):
                raise ValueError('expected a JSON object')
            return result
        except httpx.HTTPStatusError as exc:
            raise ComfyClientError(f'{description}被拒绝（HTTP {exc.response.status_code}）：{self._endpoint_label()}') from exc
        except self._READ_ERRORS + (TimeoutError,) as exc:
            raise ComfyClientError(f'{description}失败，无法稳定连接 ComfyUI：{self._endpoint_label()}。请确认服务仍在运行。') from exc
        except (httpx.RequestError, httpx.InvalidURL, ValueError) as exc:
            raise ComfyClientError(f'{description}失败，ComfyUI 地址或响应无效：{self._endpoint_label()}') from exc

    # -- server info -------------------------------------------------

    async def system_stats(self) -> dict:
        return await self._read_object('/system_stats', '检测 ComfyUI')

    async def object_info(self, node: Optional[str] = None) -> dict:
        return await self._read_object(f'/object_info/{node}' if node else '/object_info', '读取 ComfyUI 模型或节点列表')

    @staticmethod
    def _required_options(info: dict, node_class: str, input_key: str) -> list[str]:
        """Pull the static option list of one required combo input."""
        node = info.get(node_class, {})
        opts = node.get("input", {}).get("required", {}).get(input_key, [])
        if opts and isinstance(opts[0], list):
            return [str(x) for x in opts[0]]
        return []

    async def list_unets(self) -> list[str]:
        """List models available to UNETLoader (diffusion_models folder)."""
        info = await self.object_info("UNETLoader")
        return self._required_options(info, "UNETLoader", "unet_name")

    async def list_clips(self) -> list[str]:
        """List text encoders available to CLIPLoader."""
        info = await self.object_info("CLIPLoader")
        return self._required_options(info, "CLIPLoader", "clip_name")

    async def list_clip_types(self) -> list[str]:
        """List CLIPLoader type options (model architectures)."""
        info = await self.object_info("CLIPLoader")
        return self._required_options(info, "CLIPLoader", "type")

    async def list_vaes(self) -> list[str]:
        """List VAEs available to VAELoader."""
        info = await self.object_info("VAELoader")
        return self._required_options(info, "VAELoader", "vae_name")

    async def list_loras(self) -> list[str]:
        """List LoRAs available to LoraLoader."""
        info = await self.object_info("LoraLoader")
        return self._required_options(info, "LoraLoader", "lora_name")

    async def list_weight_dtypes(self) -> list[str]:
        """List UNETLoader weight_dtype options."""
        info = await self.object_info("UNETLoader")
        return self._required_options(info, "UNETLoader", "weight_dtype")

    async def list_sampler_names(self) -> list[str]:
        """List sampler names accepted by KSampler."""
        info = await self.object_info("KSampler")
        node = info.get("KSampler", {})
        opts = node.get("input", {}).get("required", {}).get("sampler_name", [])
        if opts and isinstance(opts[0], list):
            return [str(x) for x in opts[0]]
        return []

    async def list_scheduler_names(self) -> list[str]:
        """List scheduler names accepted by KSampler."""
        info = await self.object_info("KSampler")
        node = info.get("KSampler", {})
        opts = node.get("input", {}).get("required", {}).get("scheduler", [])
        if opts and isinstance(opts[0], list):
            return [str(x) for x in opts[0]]
        return []

    # -- generation --------------------------------------------------

    async def upload_input_image(self, data: bytes, filename: str) -> str:
        """Upload PNG input and return ComfyUI's input-relative image identifier."""
        try:
            response = await self._request(
                'POST', '/upload/image',
                data={'type': 'input', 'overwrite': 'false', 'subfolder': 'kira_studio'},
                files={'image': (filename, data, 'image/png')},
            )
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError('expected an image upload response')
            name = str(result.get("name") or "")
            folder = str(result.get("subfolder") or "").strip("/")
            if not name or "/" in name or "\\" in name or name in (".", ".."):
                raise ValueError("invalid image name")
            if ".." in folder.split("/") or "\\" in folder:
                raise ValueError("invalid input subfolder")
            return f"{folder}/{name}" if folder else name
        except Exception as exc:
            raise ComfyClientError("上传图生图原图到 ComfyUI 失败，请检查服务连接") from exc

    async def submit(self, graph: dict, client_id: str) -> str:
        """Queue a prompt graph; returns the prompt_id."""
        uncertain = 'ComfyUI 提交结果未确认，未自动重复提交。请先检查 ComfyUI 队列和历史记录。'
        try:
            response = await self._request('POST', '/prompt', json={'prompt': graph, 'client_id': client_id})
            data = response.json()
        except self._CONNECT_ERRORS as exc:
            raise ComfyClientError(f'无法连接 ComfyUI 提交工作流：{self._endpoint_label()}。请确认 ComfyUI 未退出或重启。') from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status >= 500 or status == 408:
                raise ComfyClientError(f'{uncertain}（HTTP {status}）') from exc
            detail = ''
            try:
                error = exc.response.json().get('error')
                if isinstance(error, dict):
                    detail = str(error.get('message') or error.get('type') or '')[:300]
            except (AttributeError, ValueError):
                pass
            raise ComfyClientError(f'ComfyUI 拒绝工作流（HTTP {status}）' + (f'：{detail}' if detail else '')) from exc
        except (httpx.RequestError, TimeoutError, ValueError) as exc:
            raise ComfyClientError(uncertain) from exc
        prompt_id = data.get('prompt_id') if isinstance(data, dict) else None
        if not isinstance(prompt_id, str) or not prompt_id.strip():
            raise ComfyClientError(f'{uncertain}（没有有效的任务编号）')
        return prompt_id

    async def wait_result(
        self,
        prompt_id: str,
        timeout: float | None,
        poll_interval: float = 1.5,
    ) -> ComfyJobResult:
        """Poll the same queued prompt, including after transient disconnects."""
        last_error = ''
        try:
            # Include in-flight HTTP calls and sleeps in the job deadline.
            async with asyncio.timeout(timeout):
                async with self._client() as client:
                    while True:
                        try:
                            response = await client.get(f'{self.base_url}/history/{prompt_id}')
                            response.raise_for_status()
                            history = response.json()
                            if not isinstance(history, dict):
                                raise ValueError('expected a history object')
                            entry = history.get(prompt_id)
                            if entry is not None and not isinstance(entry, dict):
                                raise ValueError('expected a job record')
                            last_error = ''
                        except httpx.HTTPStatusError as exc:
                            last_error = f'查询历史记录返回 HTTP {exc.response.status_code}'
                        except httpx.RequestError:
                            last_error = '查询历史记录时连接中断'
                        except ValueError:
                            last_error = '历史记录响应格式无效'
                        else:
                            if entry:
                                result = self._history_result(prompt_id, entry)
                                if result is not None:
                                    return result
                        await asyncio.sleep(poll_interval)
        except TimeoutError:
            if timeout is None:
                raise
            detail = f'，{last_error}' if last_error else ''
            return ComfyJobResult(False, prompt_id, error=f'等待 ComfyUI 结果超时（{timeout:g} 秒{detail}）；请检查队列，勿直接重复提交')

    @classmethod
    def _history_result(cls, prompt_id, entry):
        images = cls._extract_images(entry)
        status = entry.get('status')
        status = status if isinstance(status, dict) else {}
        failed = str(status.get('status_str', '')).lower() == 'error'
        if failed:
            detail = 'ComfyUI 执行出错'
            messages = status.get('messages')
            for msg in messages if isinstance(messages, list) else ():
                if (isinstance(msg, (list, tuple)) and len(msg) >= 2
                        and msg[0] == 'execution_error' and isinstance(msg[1], dict)):
                    detail = str(msg[1].get('exception_message') or detail)[:400]
                    break
            return ComfyJobResult(bool(images), prompt_id, images, detail)
        if images:
            return ComfyJobResult(True, prompt_id, images)
        if status.get('completed') is True:
            return ComfyJobResult(False, prompt_id, error='ComfyUI 已完成，但没有输出图片；请检查工作流的保存节点')
        return None

    @staticmethod
    def _extract_images(entry: dict) -> list[ComfyImageRef]:
        """Pull image refs out of a history entry's outputs."""
        refs: list[ComfyImageRef] = []
        outputs = entry.get("outputs")
        if not isinstance(outputs, dict):
            return refs
        for node_out in outputs.values():
            if not isinstance(node_out, dict):
                continue
            images = node_out.get("images")
            for img in images if isinstance(images, list) else ():
                if not isinstance(img, dict) or not img.get("filename"):
                    continue
                refs.append(
                    ComfyImageRef(
                        filename=str(img["filename"]),
                        subfolder=str(img.get("subfolder", "") or ""),
                        folder_type=str(img.get("type", "output") or "output"),
                    )
                )
        return refs

    async def download_image(self, ref: ComfyImageRef) -> bytes:
        """Download one generated image via /view."""
        params = {
            "filename": ref.filename,
            "subfolder": ref.subfolder,
            "type": ref.folder_type,
        }
        try:
            response = await self._request('GET', '/view', params=params)
            mime = response.headers.get('content-type', '').lower()
            if not response.content or mime.startswith(('text/', 'application/json')):
                raise ValueError('expected a binary image')
            return response.content
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            raise ComfyClientError(f'下载输出图片失败（{ref.filename}）') from exc

    # -- helpers -----------------------------------------------------

    async def resolve_unet(self, configured: str) -> str:
        """Return a valid unet model name, falling back to the first one."""
        unets = await self.list_unets()
        if not unets:
            raise ComfyClientError("ComfyUI 没有可用绘图模型（UNETLoader 列表为空）")
        if configured:
            if configured not in unets:
                raise ComfyClientError(f"配置的绘图模型不存在：{configured}，请刷新模型列表后重新选择")
            return configured
        return unets[0]

    async def queue_status(self) -> dict:
        """Return the raw /queue payload (for the sidebar page)."""
        return await self._read_object('/queue', '读取 ComfyUI 队列')
