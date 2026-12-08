"""Local-only package intake. Publish a complete new directory; never execute or overwrite it."""
import ast
import asyncio
from io import BytesIO
import json
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZIP_STORED, ZIP_DEFLATED, ZipFile
import zlib

import httpx

ARCHIVE_LIMIT = 32 * 1024 * 1024
UNPACKED_LIMIT = 128 * 1024 * 1024


async def bounded_bytes(chunks):
    data = bytearray()
    async for chunk in chunks:
        if len(data) + len(chunk) > ARCHIVE_LIMIT: raise ValueError('ZIP 压缩包不能超过 32 MiB')
        data.extend(chunk)
    return bytes(data)


async def github_zip(url):
    match = re.fullmatch(r'https://github\.com/([\w-]+)/([\w.-]+)/?', url.strip(), flags=re.ASCII) if isinstance(url,str) else None
    if not match: raise ValueError('请输入完整的公开 GitHub 仓库链接，不含分支、参数或凭据')
    owner, repo = match[1], match[2].removesuffix('.git')
    if not repo or repo in ('.','..'): raise ValueError('无效的仓库名称')
    try:
        async with asyncio.timeout(75), httpx.AsyncClient(timeout=25, trust_env=False, follow_redirects=False) as client:
            response = await client.get(f'https://api.github.com/repos/{owner}/{repo}/zipball')
            target = response.headers.get('location',''); parts = urlsplit(target)
            if response.status_code != 302 or parts.scheme != 'https' or parts.netloc != 'codeload.github.com':
                raise ValueError('无法取得公开仓库压缩包，请检查地址或改用本地 ZIP')
            async with client.stream('GET', target) as archive:
                archive.raise_for_status()
                return await bounded_bytes(archive.aiter_bytes(65536))
    except (TimeoutError, httpx.HTTPError) as exc:
        raise ValueError('GitHub 下载失败，请稍后重试或上传 ZIP') from exc


def _parts(entry):
    path = entry.orig_filename.removesuffix('/')
    parts = path.split('/')
    if (len(path) > 240 or len(parts)>20 or any(not p or p in ('.','..') or p.endswith((' ','.')) or
            re.search(r'[<>:"\\|?*\x00-\x1f~]', p) or PureWindowsPath(p).is_reserved() for p in parts)):
        raise ValueError('压缩包包含不安全或不兼容的文件名')
    mode = stat.S_IFMT(entry.external_attr >> 16)
    if (mode not in (0,stat.S_IFREG,stat.S_IFDIR) or entry.external_attr & 0x400 or entry.flag_bits & 1 or
            entry.compress_type not in (ZIP_STORED,ZIP_DEFLATED)):
        raise ValueError('只接受普通文件和目录，不接受链接、加密或特殊压缩格式')
    return parts


def _identity(group, folder):
    manifest = folder/'plugin.json'; entry = folder/'__init__.py'
    if manifest.stat().st_size > 256*1024 or not entry.is_file() or entry.stat().st_size > 2*1024*1024:
        raise ValueError('需要有效的 plugin.json 和 __init__.py')
    info = json.loads(manifest.read_text(encoding='utf-8' if group=='models' else 'utf-8-sig'))
    key = info.get('key') if isinstance(info,dict) else None
    model = group=='models'; pattern = r'[a-z][a-z0-9_]{0,63}' if model else r'[a-z][a-z0-9_-]{0,63}'
    if not isinstance(key,str) or not re.fullmatch(pattern,key) or PureWindowsPath(key).is_reserved(): raise ValueError('包标识无效')
    version=info.get('api_version'); kind = info.get('kind')
    if type(version) is not int or version not in ((1,) if model else (1,2)) or kind not in (None, 'model' if model else 'extension'):
        raise ValueError('包类型或接口版本不符，请检查是否选对管理页')
    # Both systems historically used v1. Inspect exports without importing code. An
    # explicit kind also accommodates packages with dynamically supplied exports.
    try:
        tree = ast.parse(entry.read_bytes())
    except (SyntaxError, RecursionError) as exc:
        raise ValueError('Python 入口无法解析') from exc
    names = {target.id for node in tree.body if isinstance(node, ast.Assign)
             for target in node.targets if isinstance(target, ast.Name)}
    names.update(node.target.id for node in tree.body if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name))
    names.update(node.name for node in tree.body if isinstance(node, ast.FunctionDef))
    names.update(a.asname or a.name for node in tree.body if isinstance(node, ast.ImportFrom) for a in node.names)
    expected, other = ('PLUGIN','register') if model else ('register','PLUGIN')
    if expected not in names and (kind is None or other in names):
        raise ValueError('入口与此管理页不匹配；请确认包类型及入口声明')
    return dict(key=key,title=info.get('title') if isinstance(info.get('title'),str) and info['title'] else key,
                version=info.get('version') if isinstance(info.get('version'),str) else '',
                description=info.get('description') if isinstance(info.get('description'),str) else '',apiVersion=version)


def install_archive(group, base, data, known=()):
    if group not in ('models','extensions') or len(data)>ARCHIVE_LIMIT: raise ValueError('无效的安装请求或压缩包过大')
    base=Path(base);base.mkdir(parents=True,exist_ok=True)
    if base.resolve()!=base.parent.resolve()/base.name: raise ValueError('安装目录不能是链接')
    try:
        with ZipFile(BytesIO(data)) as archive, TemporaryDirectory(prefix='.install-',dir=base) as tmp:
            entries=archive.infolist()
            if len(entries)>2048 or sum(e.file_size for e in entries)>UNPACKED_LIMIT: raise ValueError('代码包超过 2048 个条目或 128 MiB')
            names=[(_parts(e),e) for e in entries]; roots=[p[:-1] for p,e in names if not e.is_dir() and p[-1]=='plugin.json']
            if len(roots)!=1 or len(roots[0])>1: raise ValueError('ZIP 应只含一个包：plugin.json 位于根目录或唯一的一层目录中')
            root=roots[0]; stage=Path(tmp)/'package';stage.mkdir();seen=set()
            for parts,e in names:
                if parts[:len(root)]!=root: raise ValueError('包目录之外不能包含其他文件')
                rel=parts[len(root):]; identity='/'.join(rel).casefold()
                if identity in seen: raise ValueError('压缩包内存在重名文件')
                seen.add(identity)
                if not rel: continue
                dest=stage.joinpath(*rel)
                if e.is_dir(): dest.mkdir(parents=True,exist_ok=True);continue
                dest.parent.mkdir(parents=True,exist_ok=True)
                with archive.open(e) as src, dest.open('xb') as out: shutil.copyfileobj(src,out,65536)
            info=_identity(group,stage); target=base/info['key']
            if info['key'] in known or target.exists() or target.is_symlink() or target.with_suffix('.py').exists(): raise FileExistsError('同名包或宿主文件已存在，不会覆盖；更新请使用热更新流程')
            stage.rename(target)
            return info
    except RecursionError as exc: raise ValueError('包清单结构过深') from exc
    except (BadZipFile, zlib.error, EOFError, UnicodeError) as exc: raise ValueError('不是有效的 ZIP 代码包或文本编码不受支持') from exc
