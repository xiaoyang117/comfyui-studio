"""In-memory job records shared by the service, the desktop window and the runtime."""
import asyncio
import time
import uuid

_JOBS: list[dict] = []
_TASKS: set[asyncio.Task] = set()
_JOBS_MAX = 50
UPSCALE_BUTTON = '/__comfy_upscale'


def _now_str() -> str:
    return time.strftime('%Y%m%d_%H%M%S')


def _new_job(source: str, session: str, prompt: str, width: int, height: int, count: int) -> dict:
    job = {'id': uuid.uuid4().hex[:12], 'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'source': source, 'session': session, 'prompt': prompt, 'width': width, 'height': height, 'count': count, 'status': 'pending', 'urls': [], 'files': [], 'loras': [], 'error': '', 'delivered': False, 'deliver_directly': False, 'done': asyncio.Event()}
    _JOBS.append(job)
    while len(_JOBS) > _JOBS_MAX:
        _JOBS.pop(0)
    return job


def _job_public(job: dict) -> dict:
    """Serializable view of a job record (for the sidebar page)."""
    return {k: v for k, v in job.items() if k != 'done' and (not k.startswith('_'))}
