"""Read optional package documentation without executing code or serving package files."""
import json
from pathlib import Path


def _read(folder, name, limit):
    path = folder / name
    if (folder.resolve() != folder.parent.resolve() / folder.name or path.resolve() != folder.resolve() / name
            or not path.is_file()):
        return ''
    with path.open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f'{name} 超过 {limit // 1024} KiB')
    return data.decode('utf-8-sig')


def package_details(folder):
    result = dict(author='', version='', apiVersion=None, sections=[], shortcuts=[], readme='', warnings=[])
    try:
        info = json.loads(_read(Path(folder), 'plugin.json', 256 * 1024) or '{}')
        if not isinstance(info, dict): raise ValueError('清单格式无效')
        for field in ('author', 'version'):
            if isinstance(info.get(field), str): result[field] = info[field][:160]
        if type(info.get('api_version')) is int: result['apiVersion'] = info['api_version']
        detail = info.get('details', {})
        if not isinstance(detail, dict): raise ValueError('details 应为对象')
        for field, keys, limits in [('sections', ('title','text'), (120,8192)), ('shortcuts', ('label','page'), (100,64))]:
            values = detail.get(field, [])
            if not isinstance(values, list) or len(values) > 20: raise ValueError(f'{field} 应为不超过 20 项的列表')
            for entry in values:
                if not isinstance(entry, dict) or not all(isinstance(entry.get(k), str) and entry[k].strip() and len(entry[k]) <= n for k,n in zip(keys, limits)):
                    raise ValueError(f'{field} 中的条目无效')
                result[field].append({k:entry[k].strip() for k in keys})
    except (OSError, ValueError, RecursionError) as exc:
        result['warnings'].append('未能完整读取详情清单：'+str(exc))
    try: result['readme'] = _read(Path(folder), 'README.md', 128 * 1024)
    except (OSError, ValueError) as exc: result['warnings'].append('无法显示 README：'+str(exc))
    return result
