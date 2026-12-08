"""QQ official Gateway/OpenAPI transport, independent of KiraAI and botpy."""
import asyncio
from collections import OrderedDict
from contextvars import ContextVar
import hashlib
import logging
import mimetypes
from pathlib import Path
import random
import re
import time
from types import SimpleNamespace
import aiohttp
import httpx
from .domain import Event, Text, Image, Keyboard

log = logging.getLogger('studio.qq')
reply_context = ContextVar('reply_context', default=None)

class QQError(RuntimeError):
    def __init__(self, status, code):
        self.status, self.code = status, str(code)
        super().__init__(f'QQ 接口返回 HTTP {status}，错误码 {code}')

class QQAdapter:
    def __init__(self, config, handler, status=lambda value: None):
        self.config, self.handler, self.status = dict(config), handler, status
        self.base = 'https://sandbox.api.sgroup.qq.com' if config.get('sandbox') else 'https://api.sgroup.qq.com'
        self.http = httpx.AsyncClient(timeout=25, trust_env=False)
        self.token, self.token_expiry = '', 0
        self.token_lock = asyncio.Lock()
        self.session_id, self.sequence = '', None
        self.seen, self.history = OrderedDict(), OrderedDict()
        self.tasks = set()
        self.send_locks = {}
        self.ws = None
        self.closing = False
        self.probe_only = False

    async def access_token(self):
        async with self.token_lock:
            if time.monotonic() < self.token_expiry:
                return self.token
            if not self.config.get('app_id') or not self.config.get('app_secret'):
                raise ValueError('请先填写官 Bot 的 AppID 和 AppSecret')
            response = await self.http.post('https://bots.qq.com/app/getAppAccessToken', json={
                'appId': str(self.config['app_id']), 'clientSecret': self.config['app_secret']})
            if response.status_code != 200:
                raise QQError(response.status_code, '鉴权失败')
            body = response.json()
            if not body.get('access_token'):
                raise QQError(response.status_code, body.get('code', '鉴权失败'))
            self.token = body['access_token']
            self.token_expiry = time.monotonic() + max(1, int(body.get('expires_in', 7200)) - 120)
            return self.token

    async def request(self, method, path, payload=None, *, timeout=25):
        for attempt in range(2):
            token = await self.access_token()
            response = await self.http.request(method, self.base + path, json=payload, timeout=timeout,
                headers={'Authorization': 'QQBot '+token, 'X-Union-Appid': str(self.config['app_id'])})
            if response.status_code == 401 and attempt == 0:
                self.token_expiry = 0
                continue
            try:
                body = response.json() if response.content else {}
            except ValueError:
                body = {}
            if response.is_error or body.get('code') not in (None, 0):
                raise QQError(response.status_code, body.get('code', '未知'))
            return body

    async def probe(self):
        await self.access_token()
        gateway = await self.request('GET', '/gateway/bot')
        if not gateway.get('url'):
            raise ValueError('平台没有返回网关地址')
        return '凭据有效，官 Bot 网关可连接'

    def allowed(self, group, target, user):
        mode = self.config.get('permission_mode', 'deny_list')
        scope = 'group' if group else 'user'
        identity = target if group else user
        if mode == 'allow_list':
            return identity in self.config.get(scope+'_allow_list', [])
        if mode != 'deny_list':
            return False
        return identity not in self.config.get(scope+'_deny_list', []) and user not in self.config.get('user_deny_list', [])

    async def dispatch(self, event_type, data, envelope_id=''):
        if self.closing or self.probe_only:
            return
        interaction = event_type == 'INTERACTION_CREATE'
        if interaction:
            interaction_data = data.get('data') or {}
            outer_type = int(data.get('type') or 0)
            # The official command envelope carries the button type in data.type.
            if outer_type not in (11, 12) and not (
                    outer_type == 2 and int(interaction_data.get('type') or 0) in (11, 12)):
                return
            identity = str(data.get('id') or '')
            if identity:
                try:
                    await self.request('PUT', '/interactions/'+identity, {'code': 0}, timeout=2.5)
                except Exception as exc:
                    log.warning('按钮回执失败：%s',safe_error(exc))
            resolved = interaction_data.get('resolved') or {}
            text = str(resolved.get('button_data') or '').strip()
            group = bool(data.get('group_openid'))
            user = str(data.get('group_member_openid') or data.get('user_openid') or resolved.get('user_id') or '')
            target = str(data.get('group_openid') or data.get('user_openid') or user)
            message_id, event_id, images, nickname = '', envelope_id, [], ''
        elif event_type in ('GROUP_AT_MESSAGE_CREATE', 'GROUP_MESSAGE_CREATE', 'C2C_MESSAGE_CREATE'):
            author = data.get('author') or {}
            group = event_type != 'C2C_MESSAGE_CREATE'
            user = str(author.get('member_openid') or author.get('user_openid') or author.get('id') or '')
            target = str(data.get('group_openid') or user)
            text = re.sub(r'<@!?\d+>', '', str(data.get('content') or '')).strip()
            identity = message_id = str(data.get('id') or '')
            event_id = ''
            images = []
            for attachment in data.get('attachments') or []:
                url = str(attachment.get('url') or '')
                if url and (str(attachment.get('content_type') or '').startswith('image/') or re.search(r'\.(png|jpg|jpeg|webp|gif)(?:\?|$)', url, re.I)):
                    images.append(url if url.startswith('http') else 'https://'+url.lstrip('/'))
            nickname = str(author.get('username') or author.get('nickname') or '')
        else:
            return
        if not target or not user or not self.allowed(group, target, user):
            return
        key = ('interaction' if interaction else 'message', target, identity)
        if identity and key in self.seen:
            return
        self.seen[key] = time.monotonic()
        while len(self.seen) > 4096:
            self.seen.popitem(last=False)
        reply = None
        quoted_id = str((data.get('message_reference') or {}).get('message_id') or '')
        if quoted_id:
            chain = self.history.get((target, quoted_id), [])
            reply = SimpleNamespace(type=SimpleNamespace(value='reply'), chain=chain, message_id=quoted_id)
        event = Event(str(self.config.get('adapter_id') or 'qq'), target, user, text, group=group,
                      nickname=nickname, images=images, message_id=message_id, event_id=event_id, reply=reply)
        if message_id:
            self.history[(target, message_id)] = [Image(x) for x in images]
            while len(self.history) > 500:
                self.history.popitem(last=False)
        # The same mutable anchor is inherited by background generation tasks.
        anchor = {'sid': event.session.sid, 'msg_id': message_id, 'event_id': event_id, 'seq': 0, 'received_at':time.monotonic()}
        reset = reply_context.set(anchor)
        try:
            await self.handler(event)
        finally:
            reply_context.reset(reset)

    def schedule(self, event_type, data, envelope_id):
        async def guarded():
            try:
                await self.dispatch(event_type, data, envelope_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.error('消息处理失败：%s', safe_error(exc))
        task = asyncio.create_task(guarded())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def run(self):
        delay = 1
        while not self.closing:
            heart = None
            try:
                self.status('正在连接')
                gateway = await self.request('GET', '/gateway/bot')
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=20)) as session:
                    async with session.ws_connect(gateway['url'], max_msg_size=8*1024*1024) as ws:
                        self.ws = ws
                        ack = [True]
                        async def heartbeat(interval):
                            while True:
                                await asyncio.sleep(interval)
                                if not ack[0]:
                                    await ws.close()
                                    return
                                ack[0] = False
                                await ws.send_json({'op': 1, 'd': self.sequence})
                        async for item in ws:
                            if item.type != aiohttp.WSMsgType.TEXT:
                                if item.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR): break
                                continue
                            packet = item.json()
                            op, data = packet.get('op'), packet.get('d') or {}
                            if packet.get('s') is not None:
                                self.sequence = packet['s']
                            if op == 10:
                                token = 'QQBot '+await self.access_token()
                                if self.session_id:
                                    await ws.send_json({'op': 6, 'd': {'token':token, 'session_id': self.session_id, 'seq':self.sequence}})
                                else:
                                    await ws.send_json({'op':2, 'd':{'token':token, 'intents':int(self.config.get('intents', (1<<25)|(1<<26))), 'shard':[0,1]}})
                                heart = asyncio.create_task(heartbeat(max(1, data.get('heartbeat_interval',30000)/1000)))
                            elif op == 11:
                                ack[0] = True
                            elif op == 1:
                                await ws.send_json({'op':1, 'd':self.sequence})
                            elif op in (7, 9):
                                if op == 9:
                                    self.session_id, self.sequence = '', None
                                break
                            elif op == 0:
                                event_type = packet.get('t', '')
                                if event_type in ('READY', 'RESUMED'):
                                    if event_type == 'READY': self.session_id = data['session_id']
                                    self.status('已连接')
                                    delay = 1
                                else:
                                    self.schedule(event_type, data, packet.get('id', ''))
                        if ws.close_code in (4004, 4006, 4007, 4009):
                            self.session_id, self.sequence = '', None
                            self.token_expiry = 0
                        if ws.close_code in (4013, 4014):
                            raise ValueError('官 Bot 不允许当前事件权限，请检查后台权限和订阅项')
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning('连接暂时中断：%s', safe_error(exc))
                self.status('重连中：'+safe_error(exc))
            finally:
                self.ws = None
                if heart:
                    heart.cancel()
                    await asyncio.gather(heart, return_exceptions=True)
            if not self.closing:
                await asyncio.sleep(delay+random.random())
                delay = min(60, delay*2)

    async def close(self):
        self.closing = True
        if self.ws:
            await self.ws.close()
        for task in list(self.tasks): task.cancel()
        if self.tasks: await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.http.aclose()
        self.status('已停止')

    @staticmethod
    def validate_keyboard(keyboard):
        rows = keyboard.get('content', {}).get('rows', [])
        if len(rows) > 5 or any(len(row.get('buttons', [])) > 5 for row in rows):
            raise ValueError('按钮最多 5 行，每行最多 5 个')
        for row in rows:
            for button in row.get('buttons', []):
                if len(str(button.get('action', {}).get('data', ''))) > 100:
                    raise ValueError('按钮数据超过 100 字符')

    async def upload_image(self, target, group, path):
        data = await asyncio.to_thread(Path(path).read_bytes)
        prefix = '/v2/'+('groups/' if group else 'users/')+target
        digest = lambda value: hashlib.md5(value).hexdigest()
        prep = await self.request('POST', prefix+'/upload_prepare', {
            'file_type':1, 'file_size':str(len(data)), 'file_name':Path(path).name,
            'md5':digest(data), 'sha1':hashlib.sha1(data).hexdigest(), 'md5_10m':digest(data[:10002432])})
        upload_id = prep.get('upload_id')
        if not upload_id: raise ValueError('平台未返回图片上传编号')
        offset = 0
        mime = mimetypes.guess_type(path)[0] or 'image/png'
        for part in sorted(prep.get('parts') or [], key=lambda p:int(p['index'])):
            size = int(part.get('block_size') or len(data)-offset)
            chunk = data[offset:offset+size]
            if not chunk: raise ValueError('图片分片尺寸无效')
            for attempt in range(3):
                try:
                    response = await self.http.put(part['presigned_url'], content=chunk, headers={'Content-Type':mime}, timeout=60)
                    response.raise_for_status()
                    break
                except (httpx.HTTPError, OSError):
                    if attempt == 2: raise RuntimeError('图片分片上传失败') from None
                    await asyncio.sleep(2**attempt)
            for attempt in range(6):
                try:
                    await self.request('POST', prefix+'/upload_part_finish', {'upload_id':upload_id,
                        'part_index':int(part['index']), 'block_size':str(len(chunk)), 'md5':digest(chunk)})
                    break
                except QQError as exc:
                    if exc.code != '40093001' or attempt == 5: raise
                    await asyncio.sleep(min(8,2**attempt))
            offset += len(chunk)
        if offset != len(data): raise ValueError('图片分片不完整')
        return await self.request('POST', prefix+'/files', {'file_type':1, 'srv_send_msg':False,
            'file_name':Path(path).name, 'url':'', 'upload_id':upload_id})

    async def send_message_chain(self, sid, chain):
        _, kind, target = sid.split(':',2)
        group = kind == 'gm'
        lock = self.send_locks.setdefault(sid, asyncio.Lock())
        async with lock:
            text = '\n'.join(e.text for e in chain if isinstance(e, Text))
            keyboard = next((e.keyboard for e in chain if isinstance(e, Keyboard)), None)
            if keyboard: self.validate_keyboard(keyboard)
            images = [e.file for e in chain if isinstance(e, Image)]
            media_fallback = []
            for match in list(re.finditer(r'!\[([^\]]*)\]\(([^\n]+?)\)', text)):
                path = match.group(2)
                if not path.startswith(('http://','https://')):
                    uploaded = await self.upload_image(target, group, path)
                    if uploaded.get('raw_url'):
                        text = text.replace(match.group(0), f'![{match.group(1)}]({uploaded["raw_url"]})')
                    else:
                        media_fallback.append(uploaded['file_info'])
                        text = text.replace(match.group(0), '')
            for path in images:
                uploaded = await self.upload_image(target, group, path)
                media_fallback.append(uploaded['file_info'])
            if text.strip() or keyboard:
                payload = {'msg_type':2, 'markdown':{'content':text.strip() or '生成完成'}} if keyboard or '![' in text else {'msg_type':0,'content':text}
                if keyboard: payload['keyboard'] = keyboard
                try:
                    await self._send(sid, target, group, payload)
                except QQError as exc:
                    if exc.code not in {'304036','40034127','40034011','40034008','40034009','40034124','40034010','22006','340069'} or not keyboard or '![' in text: raise
                    # Retain actionable choices on accounts without custom Markdown permission.
                    lines = [text]
                    for row in keyboard.get('content',{}).get('rows',[]):
                        for b in row.get('buttons',[]):
                            lines.append(f"{b['render_data']['label']}：{b['action']['data']}")
                    await self._send(sid,target,group,{'msg_type':0,'content':'\n'.join(lines)})
            for info in media_fallback:
                await self._send(sid,target,group,{'msg_type':7,'media':{'file_info':info}})

    async def _send(self, sid, target, group, payload):
        anchor = reply_context.get()
        if anchor and anchor['sid'] == sid:
            max_age,max_replies=(300,5) if group else (3600,4)
            valid=time.monotonic()-anchor.get('received_at',time.monotonic())<max_age and anchor['seq']<max_replies
            if valid:
                anchor['seq'] += 1
                payload['msg_seq'] = anchor['seq']
                for key in ('msg_id','event_id'):
                    if anchor.get(key): payload[key] = anchor[key]
        if not payload.get('msg_id') and not payload.get('event_id') and not self.config.get('proactive_enabled',True):
            raise ValueError('被动回复已过期或额度不足，且当前未开启主动发送；图片已保存在本地')
        prefix = '/v2/'+('groups/' if group else 'users/')+target
        try:
            result = await self.request('POST',prefix+'/messages',payload)
        except QQError as exc:
            if exc.code not in {'304103','40034005','40034128'} or not self.config.get('proactive_enabled',True) or not (payload.get('msg_id') or payload.get('event_id')):
                raise
            for key in ('msg_id','event_id','msg_seq'):payload.pop(key,None)
            result=await self.request('POST',prefix+'/messages',payload)
        return result

def safe_error(exc):
    if isinstance(exc, (QQError, ValueError)):
        return str(exc)
    if isinstance(exc, httpx.HTTPError):
        return '网络请求失败（'+type(exc).__name__+'）'
    return type(exc).__name__
