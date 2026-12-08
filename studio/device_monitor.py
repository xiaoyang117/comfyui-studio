"""On-demand device telemetry without subprocesses, model scans or polling workers.

Win32 counters are cumulative, so CPU sampling never sleeps. NVIDIA data comes
from the driver's optional NVML library; ComfyUI contributes only its two small
status endpoints. All consumers share bounded, five-second caches.
"""
import asyncio
import copy
import ctypes
from datetime import datetime, timezone
import inspect
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlsplit

import httpx

INTERVAL_SECONDS = 5
MAX_DEVICES = 16
MAX_RESPONSE_BYTES = 256 * 1024
REQUEST_TIMEOUT = 1.5
LOCAL_TIMEOUT = 2


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _bytes(value):
    return int(value) if _number(value) and 0 <= value <= 2 ** 60 else None


def _percent(value):
    return round(float(value), 1) if _number(value) and 0 <= value <= 100 else None


def memory_status(total, free, *, physical=False):
    total, free = _bytes(total), _bytes(free)
    if total is None or free is None or total <= 0 or free > total:
        return None
    return {'total_bytes': total, 'used_bytes': total - free,
            'available_bytes' if physical else 'free_bytes': free,
            'percent': round((total - free) * 100 / total, 1)}


def cpu_percent(previous, current):
    """GetSystemTimes kernel includes idle; each tuple is idle, kernel, user."""
    if previous is None or current is None:
        return None
    idle, kernel, user = (now - before for before, now in zip(previous, current))
    total = kernel + user
    if total <= 0 or min(idle, kernel, user) < 0 or idle > total:
        return None
    return round((total - idle) * 100 / total, 1)


def process_cpu_percent(previous, current, elapsed, processors):
    if previous is None or current is None or elapsed <= 0 or current < previous:
        return None
    # FILETIME uses 100 ns ticks. Normalize to whole-machine Task Manager scale.
    return round(min(100, (current - previous) / 10_000_000 / elapsed / max(1, processors) * 100), 1)


class _FileTime(ctypes.Structure):
    _fields_ = [('low', ctypes.c_uint32), ('high', ctypes.c_uint32)]

    @property
    def ticks(self):
        return (self.high << 32) | self.low


class _MemoryStatus(ctypes.Structure):
    _fields_ = [('length', ctypes.c_uint32), ('load', ctypes.c_uint32),
                *[(name, ctypes.c_uint64) for name in
                  ('total', 'available', 'page_total', 'page_available', 'virtual_total',
                   'virtual_available', 'extended_available')]]


class _ProcessMemory(ctypes.Structure):
    _fields_ = [('size', ctypes.c_uint32), ('faults', ctypes.c_uint32),
                *[(name, ctypes.c_size_t) for name in
                  ('peak_working', 'working', 'peak_paged', 'paged', 'peak_nonpaged',
                   'nonpaged', 'pagefile', 'peak_pagefile', 'private')]]


class _NvmlMemory(ctypes.Structure):
    _fields_ = [('total', ctypes.c_uint64), ('free', ctypes.c_uint64), ('used', ctypes.c_uint64)]


class _NvmlUtilization(ctypes.Structure):
    _fields_ = [('gpu', ctypes.c_uint), ('memory', ctypes.c_uint)]


class NvidiaSampler:
    """Lazy NVML access. Missing drivers are discovered once, without a process."""
    def __init__(self):
        self.library = None
        self.attempted = False
        self.note = ''

    def _load(self):
        if self.attempted:
            return self.library
        self.attempted = True
        if os.name != 'nt':
            self.note = '当前系统未提供本机显卡监控'
            return None
        candidates = [Path(os.environ.get('WINDIR', 'C:/Windows')) / 'System32/nvml.dll',
                      Path(os.environ.get('ProgramFiles', 'C:/Program Files')) /
                      'NVIDIA Corporation/NVSMI/nvml.dll']
        for path in candidates:
            if not path.is_file():
                continue
            try:
                lib = ctypes.CDLL(str(path))
                init = getattr(lib, 'nvmlInit_v2', None) or lib.nvmlInit
                init.argtypes, init.restype = [], ctypes.c_int
                if init() != 0:
                    continue
                self.library = lib
                return lib
            except (AttributeError, OSError):
                continue
        self.note = '本机显卡详细指标不可用；可查看下方 ComfyUI 报告的显存'
        return None

    @staticmethod
    def _function(lib, name, types):
        function = getattr(lib, name)
        function.argtypes, function.restype = types, ctypes.c_int
        return function

    def sample(self):
        lib = self._load()
        if lib is None:
            return [], self.note
        try:
            count = ctypes.c_uint()
            count_function = 'nvmlDeviceGetCount_v2' if hasattr(lib, 'nvmlDeviceGetCount_v2') else 'nvmlDeviceGetCount'
            if self._function(lib, count_function, [ctypes.POINTER(ctypes.c_uint)])(ctypes.byref(count)):
                return [], '暂时无法读取本机显卡状态'
            handle_function = 'nvmlDeviceGetHandleByIndex_v2' if hasattr(lib, 'nvmlDeviceGetHandleByIndex_v2') else 'nvmlDeviceGetHandleByIndex'
            get_handle = self._function(lib, handle_function, [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)])
        except (AttributeError, OSError):
            return [], '显卡驱动未提供所需监控接口'
        devices = []
        for index in range(min(count.value, MAX_DEVICES)):
            try:
                handle = ctypes.c_void_p()
                if get_handle(index, ctypes.byref(handle)):
                    continue
                name = ctypes.create_string_buffer(96)
                get_name = self._function(lib, 'nvmlDeviceGetName', [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint])
                label = name.value.decode('utf-8', errors='replace') if get_name(handle, name, len(name)) == 0 else f'GPU {index + 1}'
                memory, utilization, temperature = None, None, None
                try:
                    record = _NvmlMemory()
                    read = self._function(lib, 'nvmlDeviceGetMemoryInfo', [ctypes.c_void_p, ctypes.POINTER(_NvmlMemory)])
                    if read(handle, ctypes.byref(record)) == 0:
                        memory = memory_status(record.total, record.free)
                except (AttributeError, OSError):
                    pass
                try:
                    record = _NvmlUtilization()
                    read = self._function(lib, 'nvmlDeviceGetUtilizationRates', [ctypes.c_void_p, ctypes.POINTER(_NvmlUtilization)])
                    if read(handle, ctypes.byref(record)) == 0:
                        utilization = _percent(record.gpu)
                except (AttributeError, OSError):
                    pass
                try:
                    record = ctypes.c_uint()
                    read = self._function(lib, 'nvmlDeviceGetTemperature', [ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_uint)])
                    if read(handle, 0, ctypes.byref(record)) == 0 and 0 <= record.value <= 150:
                        temperature = record.value
                except (AttributeError, OSError):
                    pass
                devices.append({'index': index, 'name': label[:160], 'memory': memory,
                                'utilization_percent': utilization, 'temperature_c': temperature})
            except (AttributeError, OSError, ValueError):
                continue
        return devices, '' if devices else '暂时无法读取本机显卡状态'

    def close(self):
        if self.library is not None:
            try:
                self._function(self.library, 'nvmlShutdown', [])()
            except (AttributeError, OSError):
                pass
            self.library = None


class NativeSampler:
    def __init__(self, *, monotonic=time.monotonic, gpu_sampler=None):
        self._clock = monotonic
        self._cpu_before = None
        self._process_before = None
        self._time_before = None
        self._gpus = gpu_sampler or NvidiaSampler()
        self._lock = threading.Lock()
        self._closing = False
        self._closed = False
        self._kernel = self._psapi = None
        if os.name == 'nt':
            try:
                self._kernel = ctypes.WinDLL('kernel32', use_last_error=True)
                self._psapi = ctypes.WinDLL('psapi', use_last_error=True)
                self._kernel.GetCurrentProcess.restype = ctypes.c_void_p
                self._kernel.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_MemoryStatus)]
                self._kernel.GetSystemTimes.argtypes = [ctypes.POINTER(_FileTime)] * 3
                self._kernel.GetProcessTimes.argtypes = [ctypes.c_void_p, *([ctypes.POINTER(_FileTime)] * 4)]
                self._psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ProcessMemory), ctypes.c_uint32]
            except (AttributeError, OSError):
                self._kernel = self._psapi = None

    def sample(self):
        with self._lock:
            if self._closing:
                return _safe_local({'gpu_note': '本机监控已停止'})
            try:
                return self._sample()
            finally:
                if self._closing and not self._closed:
                    self._gpus.close()
                    self._closed = True

    def _sample(self):
        local = {'cpu_percent': None, 'memory': None,
                 'studio': {'memory_bytes': None, 'cpu_percent': None}, 'gpus': [], 'gpu_note': ''}
        now = self._clock()
        if self._kernel is not None:
            try:
                memory = _MemoryStatus()
                memory.length = ctypes.sizeof(memory)
                if self._kernel.GlobalMemoryStatusEx(ctypes.byref(memory)):
                    local['memory'] = memory_status(memory.total, memory.available, physical=True)
                idle, kernel, user = _FileTime(), _FileTime(), _FileTime()
                if self._kernel.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                    current = (idle.ticks, kernel.ticks, user.ticks)
                    local['cpu_percent'] = cpu_percent(self._cpu_before, current)
                    self._cpu_before = current
            except (OSError, ValueError):
                pass
            try:
                process = self._kernel.GetCurrentProcess()
                memory = _ProcessMemory()
                memory.size = ctypes.sizeof(memory)
                if self._psapi.GetProcessMemoryInfo(process, ctypes.byref(memory), memory.size):
                    local['studio']['memory_bytes'] = memory.working
                created, exited, kernel, user = (_FileTime() for _ in range(4))
                if self._kernel.GetProcessTimes(process, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)):
                    current = kernel.ticks + user.ticks
                    elapsed = now - self._time_before if self._time_before is not None else 0
                    local['studio']['cpu_percent'] = process_cpu_percent(self._process_before, current, elapsed, os.cpu_count() or 1)
                    self._process_before, self._time_before = current, now
            except (OSError, ValueError):
                pass
        local['gpus'], local['gpu_note'] = self._gpus.sample()
        return local

    def close(self):
        # Native driver calls cannot be interrupted. If a sample is still in
        # progress, it releases NVML itself when it finishes; shutdown never
        # races a driver read or holds up application exit.
        self._closing = True
        if self._lock.acquire(blocking=False):
            try:
                if not self._closed:
                    self._gpus.close()
                    self._closed = True
            finally:
                self._lock.release()


def _safe_device(raw, index):
    if not isinstance(raw, dict):
        return None
    reported_index = raw.get('index')
    if type(reported_index) is int and 0 <= reported_index < 65536:
        index = reported_index
    name = raw.get('name')
    name = re.sub(r'[\x00-\x1f\x7f]', '', name)[:160] if isinstance(name, str) else f'GPU {index + 1}'
    memory = raw.get('memory')
    if isinstance(memory, dict):
        total, free = memory.get('total_bytes'), memory.get('free_bytes')
        if free is None and _bytes(total) is not None and _bytes(memory.get('used_bytes')) is not None:
            free = total - memory['used_bytes']
        memory = memory_status(total, free)
    else:
        memory = memory_status(raw.get('vram_total'), raw.get('vram_free'))
    item = {'name': name or f'GPU {index + 1}', 'index': index, 'memory': memory,
            'utilization_percent': _percent(raw.get('utilization_percent')),
            'temperature_c': float(raw['temperature_c']) if _number(raw.get('temperature_c')) and 0 <= raw['temperature_c'] <= 150 else None}
    total, free = _bytes(raw.get('torch_vram_total')), _bytes(raw.get('torch_vram_free'))
    if total is not None and free is not None and free <= total:
        item['torch_used_bytes'] = total - free
    elif _bytes(raw.get('torch_used_bytes')) is not None:
        item['torch_used_bytes'] = _bytes(raw['torch_used_bytes'])
    return item


def _safe_local(raw):
    raw = raw if isinstance(raw, dict) else {}
    memory = raw.get('memory') or {}
    if not isinstance(memory, dict):
        memory = {}
    total, available = memory.get('total_bytes'), memory.get('available_bytes')
    if available is None and _bytes(total) is not None and _bytes(memory.get('used_bytes')) is not None:
        available = total - memory['used_bytes']
    studio = raw.get('studio') if isinstance(raw.get('studio'), dict) else {}
    gpus = raw.get('gpus') if isinstance(raw.get('gpus'), list) else []
    return {'cpu_percent': _percent(raw.get('cpu_percent')),
            'memory': memory_status(total, available, physical=True),
            'studio': {'memory_bytes': _bytes(studio.get('memory_bytes')), 'cpu_percent': _percent(studio.get('cpu_percent'))},
            'gpus': [device for i, item in enumerate(gpus[:MAX_DEVICES]) if (device := _safe_device(item, i))],
            'gpu_note': str(raw.get('gpu_note') or '')[:200]}


def _offline_comfy(error='暂时无法连接 ComfyUI，设备指标稍后重试'):
    return {'connected': False, 'devices': [], 'memory': None, 'queue': None, 'error': error}


def _safe_comfy(raw):
    if not isinstance(raw, dict):
        return _offline_comfy()
    devices = raw.get('devices') if isinstance(raw.get('devices'), list) else []
    memory = raw.get('memory') if isinstance(raw.get('memory'), dict) else {}
    queue = raw.get('queue') if isinstance(raw.get('queue'), dict) else None
    if queue:
        running, pending = _bytes(queue.get('running')), _bytes(queue.get('pending'))
        queue = {'running': running, 'pending': pending} if running is not None and pending is not None else None
    else:
        queue = None
    return {'connected': raw.get('connected') is True,
            'devices': [device for i, item in enumerate(devices[:MAX_DEVICES]) if (device := _safe_device(item, i))],
            'memory': memory_status(memory.get('total_bytes'), memory.get('available_bytes'), physical=True),
            'queue': queue, 'error': '部分 ComfyUI 状态暂时不可用' if raw.get('error') else ''}


def _valid_url(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        parsed.port
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.query or parsed.fragment or re.search(r'[\s\\]', value)):
            return None
    except ValueError:
        return None
    return value.rstrip('/')


def _loopback_url(base):
    host = urlsplit(base).hostname
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.rstrip('.').lower() == 'localhost'


def _comfy_client(base, transport=None):
    return httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(REQUEST_TIMEOUT, connect=.75),
                            trust_env=not _loopback_url(base), follow_redirects=False,
                            limits=httpx.Limits(max_connections=4, max_keepalive_connections=2, keepalive_expiry=30))


async def sample_comfy(base_url, *, transport=None, client=None):
    """Read only telemetry; an injected client remains owned by its caller."""
    base = _valid_url(base_url)
    if base is None:
        return _offline_comfy('请先设置有效的 ComfyUI 地址')
    owned = client is None
    client = _comfy_client(base, transport) if owned else client
    try:
        async def read(path):
            try:
                async with asyncio.timeout(REQUEST_TIMEOUT):
                    async with client.stream('GET', base + path) as response:
                        response.raise_for_status()
                        body = bytearray()
                        async for chunk in response.aiter_bytes(chunk_size=65536):
                            if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                                return None
                            body.extend(chunk)
                result = json.loads(body)
                return result if isinstance(result, dict) else None
            except (httpx.HTTPError, TimeoutError, ValueError, RecursionError):
                return None

        stats, queue = await asyncio.gather(read('/system_stats'), read('/queue'))
    finally:
        if owned:
            await client.aclose()
    if stats is None:
        result = _offline_comfy()
    else:
        system = stats.get('system') if isinstance(stats.get('system'), dict) else {}
        devices = stats.get('devices') if isinstance(stats.get('devices'), list) else []
        result = {'connected': True, 'devices': devices[:MAX_DEVICES],
                  'memory': {'total_bytes': system.get('ram_total'), 'available_bytes': system.get('ram_free')},
                  'error': '', 'queue': None}
    if queue is not None and all(isinstance(queue.get(key), list) for key in ('queue_running', 'queue_pending')):
        result['queue'] = {'running': len(queue['queue_running']), 'pending': len(queue['queue_pending'])}
    else:
        result['error'] = '队列状态暂时不可用'
    return _safe_comfy(result)


async def _call_sampler(sampler, *args):
    if inspect.iscoroutinefunction(sampler):
        return await sampler(*args)
    result = await asyncio.to_thread(sampler, *args)
    return await result if inspect.isawaitable(result) else result


class DeviceMonitor:
    def __init__(self, *, local_sampler=None, comfy_sampler=None, monotonic=time.monotonic, transport=None):
        self._native = NativeSampler(monotonic=monotonic) if local_sampler is None else None
        self._local_sampler = local_sampler or self._native.sample
        self._comfy_sampler = comfy_sampler or self._sample_comfy
        self._transport = transport
        self._clients = {}
        self._clock = monotonic
        self._cache = {}
        self._inflight = {}
        self._waiters = {}
        self._local_cache = None
        self._local_at = -math.inf
        self._local_job = None
        self._closed = False

    async def _sample_comfy(self, base):
        if _valid_url(base) is None:
            return _offline_comfy('请先设置有效的 ComfyUI 地址')
        # Keep one client per proxy policy, so certificate loading and transport
        # setup happen once rather than on every five-second refresh. URLs still
        # use separate pools/caches; HTTPS certificate checks stay enabled.
        group = _loopback_url(base)
        if group not in self._clients:
            self._clients[group] = _comfy_client(base, self._transport)
        return await sample_comfy(base, client=self._clients[group])

    async def _local(self):
        if self._local_cache is not None and self._clock() - self._local_at < INTERVAL_SECONDS:
            return copy.deepcopy(self._local_cache)
        if self._local_job is None or self._local_job.done():
            async def sample():
                try:
                    value = _safe_local(await _call_sampler(self._local_sampler))
                except Exception:
                    value = _safe_local({'gpu_note': '本机设备指标暂时不可用'})
                self._local_cache, self._local_at = value, self._clock()
                return value
            self._local_job = asyncio.create_task(sample())
        try:
            return await asyncio.wait_for(asyncio.shield(self._local_job), LOCAL_TIMEOUT)
        except TimeoutError:
            return _safe_local({'gpu_note': '本机设备指标读取较慢，稍后重试'})

    async def _collect(self, key):
        async def comfy():
            try:
                return _safe_comfy(await _call_sampler(self._comfy_sampler, key))
            except Exception:
                return _offline_comfy()
        local, remote = await asyncio.gather(self._local(), comfy())
        value = {'sampled_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                 'interval_seconds': INTERVAL_SECONDS, 'local': local, 'comfy': remote}
        self._cache[key] = (self._clock(), value)
        if len(self._cache) > 4:
            oldest = min(self._cache, key=lambda item: self._cache[item][0])
            self._cache.pop(oldest, None)
        return value

    async def snapshot(self, comfy_url):
        if self._closed:
            raise RuntimeError('设备监控已关闭')
        key = _valid_url(comfy_url) or ''
        cached = self._cache.get(key)
        if cached and self._clock() - cached[0] < INTERVAL_SECONDS:
            return copy.deepcopy(cached[1])
        task = self._inflight.get(key)
        if task is None or task.done():
            task = self._inflight[key] = asyncio.create_task(self._collect(key))
        self._waiters[key] = self._waiters.get(key, 0) + 1
        try:
            return copy.deepcopy(await asyncio.shield(task))
        finally:
            self._waiters[key] -= 1
            if self._waiters[key] == 0:
                self._waiters.pop(key, None)
                if self._inflight.get(key) is task:
                    self._inflight.pop(key, None)
                cancelled = not task.done()
                if cancelled:
                    task.cancel()
                # Keep the sole local future until its native work actually
                # finishes. Cancelling to_thread only cancels its wrapper,
                # which would let repeated requests accumulate driver threads.

    async def close(self):
        self._closed = True
        tasks = list(self._inflight.values())
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._local_job is not None and not self._local_job.done():
            if inspect.iscoroutinefunction(self._local_sampler):
                self._local_job.cancel()
                await asyncio.gather(self._local_job, return_exceptions=True)
            else:
                try:
                    await asyncio.wait_for(asyncio.shield(self._local_job), LOCAL_TIMEOUT)
                except TimeoutError:
                    pass
        self._inflight.clear()
        self._cache.clear()
        clients, self._clients = list(self._clients.values()), {}
        if clients:
            await asyncio.gather(*(client.aclose() for client in clients))
        if self._native is not None:
            await asyncio.to_thread(self._native.close)
