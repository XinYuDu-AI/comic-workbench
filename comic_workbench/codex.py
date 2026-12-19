"""Streaming Codex App Server adapter over stdio (v1.0)."""
from __future__ import annotations

import base64
import json
import os
import queue
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from . import backend as bk

CLIENT_INFO = {'name': 'comic_workbench', 'title': '漫画工作台', 'version': '1.0.0'}
TOOL_NAMES = {'commandExecution': 'command', 'fileChange': 'file', 'mcpToolCall': 'tool'}
TOOL_KINDS = frozenset({'command', 'commandExecution', 'file', 'fileChange', 'tool', 'mcpToolCall', 'dynamicToolCall'})
LAYOUT_MARKERS = ('typeset', 'layout.swift', 'layout.py')
_LAYOUT_EXT = re.compile(r'\.(?:swift|py|m)(?![a-z0-9])')
_READ_ONLY = frozenset({'cat', 'ls', 'head', 'tail', 'wc', 'file', 'stat', 'pwd', 'which', 'rg', 'find'})
_READ_ONLY_PATHS = _READ_ONLY | {
    p + c for p in ('/bin/', '/usr/bin/', '/opt/homebrew/bin/', '/usr/local/bin/') for c in _READ_ONLY
}
_SHELL_META = ('>', '<', '|', ';', '`', '$', '\n', '\r')
_RG_BLOCKED_EXACT = frozenset({'--pre', '--pre-glob', '-z', '--search-zip', '--filter'})
_RG_BLOCKED_PREFIX = ('--pre=', '--pre-glob=', '--filter=')
_FIND_BLOCKED_PREFIX = ('-exec', '-ok', '-delete', '-fprint', '-fls')
_SHELLS = frozenset({'/bin/zsh', '/bin/bash', '/bin/sh', 'zsh', 'bash', 'sh'})
QUESTION_METHODS = ('item/tool/requestUserInput', 'tool/requestUserInput')
_POLICY_MSG = {
    'image': '这一阶段只做核对或整理，不能触发绘图；工作台已自动拦下，已有图片保留为待核对候选。',
    'layout_program': '助手尝试编写排版代码，已按原生整页规则拦下，已有图片保留。你可以直接点「重试」继续原生绘制。',
    'command': '助手在本阶段尝试执行终端命令或改动文件，工作台已自动拦下以保护你的文件。你可以直接点「重试」再试一次；若多次出现，建议换一个模型或补充更明确的画面要求。',
}
_APPROVAL_META = {
    'item/commandExecution/requestApproval': ('助手请求运行命令', '请核对将要执行的命令。', ('reason', 'command')),
    'item/fileChange/requestApproval': ('助手请求修改文件', '请核对将要修改的文件。', ('reason', ('changes', 'grantRoot'))),
    'item/permissions/requestApproval': ('助手请求本次权限', '允许只作用于这一轮，不会永久授权。', ('reason', 'permissions')),
}
_SKIP_FIELDS = frozenset({'output', 'stdout', 'stderr', 'aggregatedOutput', 'aggregated_output', 'content', 'result'})
_PROXY_KEYS = ('http_proxy', 'https_proxy', 'all_proxy')
_PROXY_SCHEME_RE = re.compile(r'^(?:https?|socks5h?)://[^\s\'";`$\\]+$', re.IGNORECASE)
_NO_PROXY_SAFE_RE = re.compile(r'^[A-Za-z0-9_.,:*\[\]-]+$')
_SHELL_EXPORT_RE = re.compile(r'^\s*(?:export\s+)?(http_proxy|https_proxy|all_proxy|no_proxy)\s*=\s*(.+?)\s*$', re.IGNORECASE)
_SHELL_UNSET_RE = re.compile(r'^\s*unset\s+(.+)$')
_ROUTING_DISCOVERY_MARKERS = (
    'workspace routing discovery timed out',
    'workspace routing discovery failed',
    'configuration changed during workspace routing discovery',
)
_ROUTING_TIMEOUT_MSG = (
    '连接 Codex 账号路由超时（workspace routing discovery timed out），尚未开始处理本次任务。'
    '请检查本机网络或代理设置后重试；批量绘制时也可在「创作设置」中将并行绘制页数暂时调低。'
)


def _strip_shell_value(raw: str) -> str:
    val = raw.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        return val[1:-1].strip()
    if ' #' in val:
        val = val.split(' #', 1)[0].strip()
    return val.rstrip(';').strip()


def _parse_scutil_proxy(raw: str) -> dict[str, str]:
    kv: dict[str, str] = {}
    for line in (raw or '').splitlines():
        if ':' not in line:
            continue
        k, v = line.split(':', 1)
        kv[k.strip()] = v.strip()
    out: dict[str, str] = {}
    for flag, host_k, port_k, target, scheme in (
        ('HTTPEnable', 'HTTPProxy', 'HTTPPort', 'http_proxy', 'http'),
        ('HTTPSEnable', 'HTTPSProxy', 'HTTPSPort', 'https_proxy', 'http'),
        ('SOCKSEnable', 'SOCKSProxy', 'SOCKSPort', 'all_proxy', 'socks5h'),
    ):
        host, port = kv.get(host_k, ''), kv.get(port_k, '')
        if kv.get(flag) == '1' and host and port.isdigit():
            url = f'{scheme}://{host}:{port}'
            if _PROXY_SCHEME_RE.fullmatch(url):
                out[target] = url
    return out


def _read_shell_proxy_vars(home_dir: Path | None = None) -> dict[str, str]:
    base = Path(home_dir) if home_dir is not None else Path(os.environ.get('ZDOTDIR') or Path.home())
    out: dict[str, str] = {}
    for name in ('.zshenv', '.zprofile', '.zshrc'):
        path = base / name
        try:
            if not path.is_file():
                continue
            text = path.read_text(encoding='utf-8', errors='ignore')[:65536]
        except OSError:
            continue
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith('#'):
                continue
            if um := _SHELL_UNSET_RE.match(stripped):
                for tok in um.group(1).split():
                    out.pop(tok.strip().lower(), None)
                continue
            if em := _SHELL_EXPORT_RE.match(stripped):
                key = em.group(1).lower()
                val = _strip_shell_value(em.group(2))
                if key == 'no_proxy':
                    if val and _NO_PROXY_SAFE_RE.fullmatch(val):
                        out[key] = val
                elif val and _PROXY_SCHEME_RE.fullmatch(val):
                    out[key] = val
    return out


def _has_proxy_env(env: dict[str, str]) -> bool:
    return any(str(env.get(k) or env.get(k.upper()) or '').strip() for k in _PROXY_KEYS)


def _merge_no_proxy(existing: str, extra: str) -> str:
    items = [p.strip() for raw in (existing, extra, 'localhost,127.0.0.1,::1') for p in raw.split(',') if p.strip()]
    return ','.join(dict.fromkeys(items))


def _is_routing_discovery_error(exc: bk.ExecutionError) -> bool:
    low = str(exc).lower()
    return exc.category in ('protocol', 'timeout') and any(m in low for m in _ROUTING_DISCOVERY_MARKERS)


def runtime_environment(
    executable: str,
    *,
    base_env: dict[str, str] | None = None,
    home_dir: Path | None = None,
    scutil_output: str | None = None,
) -> dict[str, str]:
    env = dict(base_env) if base_env is not None else os.environ.copy()
    dirs = [str(Path(executable).parent), '/opt/homebrew/bin', '/usr/local/bin',
            str(Path.home() / '.local/bin'), *env.get('PATH', '').split(os.pathsep), '/usr/bin', '/bin', '/usr/sbin', '/sbin']
    env['PATH'] = os.pathsep.join(dict.fromkeys(p for p in dirs if p))
    if not _has_proxy_env(env) and env.get('COMIC_NO_AUTO_PROXY') != '1':
        raw_scutil = scutil_output
        if raw_scutil is None and sys.platform == 'darwin':
            with suppress(OSError, subprocess.SubprocessError):
                proc = subprocess.run(['scutil', '--proxy'], capture_output=True, text=True, timeout=1.0, check=False)
                raw_scutil = proc.stdout if proc.returncode == 0 else ''
        proxies = _parse_scutil_proxy(raw_scutil or '')
        if not any(k in proxies for k in _PROXY_KEYS):
            proxies = _read_shell_proxy_vars(home_dir)
        if any(k in proxies for k in _PROXY_KEYS):
            for k in _PROXY_KEYS:
                if val := proxies.get(k):
                    env[k] = val
                    env[k.upper()] = val
            merged_np = _merge_no_proxy(env.get('no_proxy') or env.get('NO_PROXY') or '', proxies.get('no_proxy', ''))
            env['no_proxy'] = merged_np
            env['NO_PROXY'] = merged_np
    return env


def find_codex(configured: str = '') -> str:
    if configured:
        return str(Path(configured).expanduser())
    candidates = (
        shutil.which('codex'),
        '/opt/homebrew/bin/codex',
        '/usr/local/bin/codex',
        str(Path.home() / '.local/bin/codex'),
    )
    return next((c for c in candidates if c and Path(c).is_file()), '')


def _thread_sandbox(policy: bk.StagePolicy | None) -> tuple[str, str]:
    if policy and not policy.allow_image and not policy.allow_commands:
        return 'read-only', 'read-only+monitor'
    return ('workspace-write', 'monitor') if policy else ('workspace-write', '')


def _inner_command(item: dict) -> str:
    raw = item.get('command') or item.get('cmd') or ''
    cmd = raw.strip() if isinstance(raw, str) else ''
    with suppress(ValueError):
        argv = shlex.split(cmd)
        if len(argv) == 3 and argv[0] in _SHELLS and argv[1] in ('-lc', '-c'):
            return argv[2].strip()
    return cmd


def _split_and_chain(cmd: str) -> list[str] | None:
    segments: list[str] = []
    buf: list[str] = []
    in_single = in_double = escaped = False
    i, n = 0, len(cmd)
    while i < n:
        ch = cmd[i]
        if escaped:
            buf.append(ch)
            escaped = False
        elif in_single:
            buf.append(ch)
            if ch == "'":
                in_single = False
        elif in_double:
            buf.append(ch)
            if ch == '\\':
                escaped = True
            elif ch == '"':
                in_double = False
        elif ch == '\\':
            buf.append(ch)
            escaped = True
        elif ch == "'":
            buf.append(ch)
            in_single = True
        elif ch == '"':
            buf.append(ch)
            in_double = True
        elif ch == '&':
            if i + 1 < n and cmd[i + 1] == '&' and (i + 2 >= n or cmd[i + 2] != '&'):
                seg = ''.join(buf).strip()
                if not seg or len(segments) >= 8:
                    return None
                segments.append(seg)
                buf = []
                i += 2
                continue
            return None
        else:
            buf.append(ch)
        i += 1
    if in_single or in_double or escaped:
        return None
    tail = ''.join(buf).strip()
    if not tail or len(segments) >= 8:
        return None
    segments.append(tail)
    return segments


def _readonly_prep(kind: str, cmd: str) -> bool:
    if kind not in ('command', 'commandExecution') or not cmd or any(tok in cmd for tok in _SHELL_META) or '=(' in cmd:
        return False
    segments = _split_and_chain(cmd)
    if not segments:
        return False
    for seg in segments:
        try:
            argv = shlex.split(seg)
        except ValueError:
            return False
        if not argv or argv[0] not in _READ_ONLY_PATHS:
            return False
        base = Path(argv[0]).name
        if base == 'rg':
            for arg in argv[1:]:
                if arg in _RG_BLOCKED_EXACT or arg.startswith(_RG_BLOCKED_PREFIX):
                    return False
                if arg.startswith('-') and not arg.startswith('--') and len(arg) > 2 and 'z' in arg[1:] and arg[1] not in 'gefTtABCmMjdEr':
                    return False
        elif base == 'find':
            for arg in argv[1:]:
                if arg.lower().startswith(_FIND_BLOCKED_PREFIX):
                    return False
    return True


def _policy_violation(policy: bk.StagePolicy | None, kind: str, item: dict) -> str:
    if not policy:
        return ''
    if kind == 'imageGeneration' and not policy.allow_image:
        return 'image'
    if kind in TOOL_KINDS:
        cmd = _inner_command(item) if kind in ('command', 'commandExecution') else ''
        blob = (cmd.lower() if kind in ('command', 'commandExecution')
                else json.dumps({k: v for k, v in item.items() if k not in _SKIP_FIELDS}, ensure_ascii=False).lower())
        if blob and (any(m in blob for m in LAYOUT_MARKERS) or _LAYOUT_EXT.search(blob)):
            return 'layout_program'
        if not policy.allow_commands and not (policy.stage == 'image' and _readonly_prep(kind, cmd)):
            return 'command'
    return ''


def _blocked_operation(kind: str, item: dict) -> tuple[str, str]:
    raw, ch = item.get('command') or item.get('cmd') or '', item.get('changes')
    src = (raw.strip().split('\n', 1)[0] if isinstance(raw, str) else '') or (
        str(ch[0].get('path') or '') if isinstance(ch, list) and ch and isinstance(ch[0], dict) else '') or kind
    return kind or 'tool', re.sub(r'/Users/[^/\s]+', '~', src)[:180]


def _text(value: object) -> str:
    return '' if value is None else (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2))


def _interaction(method: str, params: dict) -> dict | None:
    if method in _APPROVAL_META:
        title, message, fields = _APPROVAL_META[method]
        parts = [_text(params.get(f[0]) or params.get(f[1])) if isinstance(f, tuple) else _text(params.get(f)) for f in fields]
        return {'kind': 'approval', 'title': title, 'message': message, 'detail': '\n'.join(p for p in parts if p)}
    if method in QUESTION_METHODS:
        questions = [{
            'id': _text(q.get('id')), 'header': _text(q.get('header')), 'question': _text(q.get('question')),
            'options': [{'label': _text(o.get('label')), 'description': _text(o.get('description'))}
                        for o in (q.get('options') or []) if isinstance(o, dict)],
        } for q in (params.get('questions') or []) if isinstance(q, dict)]
        return {'kind': 'question', 'title': '助手需要补充信息', 'message': '请补充本次创作所需的信息。', 'questions': questions}
    return None


class RpcClient:
    """Line-delimited JSON-RPC client for `codex app-server --stdio`."""
    def __init__(self, executable: str):
        self.process = subprocess.Popen(
            [executable, 'app-server', '--stdio'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding='utf-8', env=runtime_environment(executable), start_new_session=True,
        )
        self.inbox: queue.Queue[dict] = queue.Queue()
        self.counter, self.write_lock, self.errors = 0, threading.Lock(), []
        for fn in (self._read, self._stderr):
            threading.Thread(target=fn, daemon=True).start()
        try:
            self.call('initialize', {'clientInfo': CLIENT_INFO, 'capabilities': {'experimentalApi': True}}, timeout=20)
            self.send({'method': 'initialized'})
        except BaseException:
            self.close()
            raise

    def _read(self) -> None:
        try:
            with suppress(OSError, ValueError):
                for line in self.process.stdout or ():
                    with suppress(ValueError):
                        self.inbox.put(json.loads(line))
        finally:
            self.inbox.put({'_closed': True})

    def _stderr(self) -> None:
        with suppress(OSError, ValueError):
            for line in self.process.stderr or ():
                self.errors = (self.errors + [line.strip()])[-10:]

    def send(self, message: dict) -> None:
        with self.write_lock:
            if self.process.poll() is not None or self.process.stdin is None:
                raise bk.ExecutionError('Codex 进程已退出，请重新检查连接。', 'runtime', delivered=False)
            try:
                self.process.stdin.write(json.dumps(message, ensure_ascii=False) + '\n')
                self.process.stdin.flush()
            except OSError as exc:
                raise bk.ExecutionError('回答是否送达无法确认，本轮已停止。', 'runtime') from exc

    def next(self, timeout: float = 0.25) -> dict:
        msg = self.inbox.get(timeout=timeout)
        if msg.get('_closed'):
            raise bk.ExecutionError('Codex 进程已退出；已保存的内容保留。', 'runtime')
        return msg

    def call(
        self,
        method: str,
        params: dict,
        timeout: float = 30.0,
        *,
        cancel_check: Callable[[], bool] | None = None,
    ) -> dict:
        if cancel_check and cancel_check():
            raise InterruptedError()
        self.counter += 1
        ident, deferred, deadline = self.counter, [], time.monotonic() + timeout
        self.send({'id': ident, 'method': method, 'params': params})
        try:
            while time.monotonic() < deadline:
                if cancel_check and cancel_check():
                    raise InterruptedError()
                try:
                    msg = self.next(timeout=min(0.15, max(0.01, deadline - time.monotonic())))
                except queue.Empty:
                    continue
                if msg.get('id') == ident and 'method' not in msg:
                    if 'error' in msg:
                        raise bk.ExecutionError(msg['error'].get('message', 'Codex 协议请求失败。'), 'protocol')
                    return msg.get('result', {})
                deferred.append(msg)
            raise bk.ExecutionError('Codex 连接检查超时，请重试。', 'timeout')
        finally:
            for msg in deferred:
                self.inbox.put(msg)

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            if stream and not stream.closed:
                with suppress(OSError):
                    stream.close()


class CodexBackend:
    """ExecutionBackend backed by local Codex App Server (ChatGPT subscription only)."""
    def __init__(self, executable: str = '', timeout: int = 1800):
        self.executable, self.timeout = find_codex(executable), timeout
        self.active: dict[str, dict] = {}
        self._early_cancelled: set[str] = set()
        self.lock = threading.RLock()
        self.handshake_retry_delays: tuple[float, ...] = (1.5, 3.0)

    def _call_handshake(
        self,
        rpc: RpcClient,
        method: str,
        params: dict,
        *,
        timeout: float = 30.0,
        state: dict | None = None,
        on_event: Callable[[dict], None] | None = None,
        max_retries: int | None = None,
    ) -> dict:
        delays = self.handshake_retry_delays if max_retries is None else self.handshake_retry_delays[:max_retries]
        cancel_fn = (lambda: bool(state['cancelled'])) if state else None
        for attempt in range(len(delays) + 1):
            if state and state['cancelled']:
                raise InterruptedError()
            try:
                return rpc.call(method, params, timeout=timeout, cancel_check=cancel_fn)
            except bk.ExecutionError as exc:
                if not _is_routing_discovery_error(exc):
                    raise
                if attempt >= len(delays):
                    raise bk.ExecutionError(_ROUTING_TIMEOUT_MSG, 'timeout') from exc
                if on_event:
                    on_event({'type': 'progress', 'phase': 'connecting', 'message': f'连接账号路由超时，正在进行第 {attempt + 1} 次重连…'})
                base_wait = max(0.0, float(delays[attempt]))
                jitter = (secrets.randbelow(1000) / 1000.0) * min(0.4, base_wait * 0.25)
                until = time.monotonic() + base_wait + jitter
                while time.monotonic() < until:
                    if state and state['cancelled']:
                        raise InterruptedError()
                    time.sleep(min(0.05, max(0.0, until - time.monotonic())))
        raise bk.ExecutionError(_ROUTING_TIMEOUT_MSG, 'timeout')

    @staticmethod
    def thread_config(
        rpc: RpcClient,
        cwd: Path,
        reasoning_effort: str = 'high',
        *,
        cancel_check: Callable[[], bool] | None = None,
    ) -> dict:
        effort = reasoning_effort if isinstance(reasoning_effort, str) and reasoning_effort in bk.REASONING_EFFORTS else 'high'
        config: dict = {'project_doc_max_bytes': 0, 'web_search': 'live', 'model_reasoning_effort': effort, 'features.multi_agent': False}
        disabled = []
        rpc_kwargs = {'cancel_check': cancel_check} if cancel_check is not None else {}
        for group in rpc.call('skills/list', {'cwds': [str(cwd)], 'forceReload': True}, **rpc_kwargs).get('data', []):
            for skill in group.get('skills', []):
                path, name = skill.get('path'), skill.get('name')
                if path and (name == 'it-comic-production' or skill.get('enabled') is False):
                    disabled.append({'path': path, 'enabled': False})
                    if name == 'it-comic-production' and Path(path).name == 'SKILL.md':
                        disabled.append({'path': str(Path(path).parent), 'enabled': False})
        if disabled:
            config['skills.config'] = disabled
        return config

    def probe(self) -> dict:
        base = {'ready': False, 'runtime': 'codex', 'cli_version': 'unknown', 'auth_mode': None, 'category': 'missing', 'message': '', 'models': []}
        if not self.executable or not Path(self.executable).is_file():
            return {**base, 'message': '找不到本机 Codex，请安装后重新检查。'}
        env = runtime_environment(self.executable)
        with suppress(OSError, subprocess.SubprocessError):
            ver = subprocess.run([self.executable, '--version'], capture_output=True, text=True, timeout=10, env=env, check=False)
            if ver.returncode == 0:
                base['cli_version'] = ver.stdout.strip()[:120]
        if not shutil.which('node', path=env['PATH']) and Path(self.executable).read_bytes()[:40].startswith(b'#!/usr/bin/env node'):
            return {**base, 'category': 'dependency', 'message': 'Codex 依赖的 Node 未找到，请修复本机运行环境。'}
        rpc = None
        try:
            rpc = RpcClient(self.executable)
            account = self._call_handshake(rpc, 'account/read', {'refreshToken': False}, max_retries=1).get('account')
            if not account:
                return {**base, 'category': 'auth', 'message': '本机 Codex 尚未登录，请在 Codex 中登录后重新检查。'}
            if account.get('type') != 'chatgpt':
                return {**base, 'auth_mode': account.get('type'), 'category': 'billing_mode',
                        'message': '当前 Codex 使用非 ChatGPT 订阅认证。工作台已暂停调用，避免自动产生 API 费用。'}
            models = [
                {
                    'id': m.get('id'),
                    'name': m.get('displayName', m.get('id')),
                    'description': str(m.get('description') or '').strip(),
                    'default': bool(m.get('isDefault', False)),
                }
                for m in rpc.call('model/list', {}).get('data', [])
            ]
            return {**base, 'ready': True, 'auth_mode': 'chatgpt', 'category': 'ready',
                    'message': '已连接本机 Codex · ChatGPT 订阅；搜索与绘图以实际任务结果为准。', 'models': models}
        except (bk.ExecutionError, OSError, subprocess.TimeoutExpired) as exc:
            return {**base, 'category': getattr(exc, 'category', 'runtime'), 'message': f'Codex 检查失败：{exc}'}
        finally:
            if rpc:
                rpc.close()

    def start(self, request: bk.ExecutionRequest, on_event: Callable[[dict], None]) -> bk.ExecutionResult:
        if not self.executable or not Path(self.executable).is_file():
            raise bk.ExecutionError('找不到本机 Codex。', 'missing')
        with self.lock:
            if request.task_id in self._early_cancelled:
                self._early_cancelled.discard(request.task_id)
                raise InterruptedError()
        on_event({'type': 'progress', 'phase': 'connecting', 'message': '正在连接本机创作助手…'})
        try:
            rpc = RpcClient(self.executable)
        except BaseException:
            with self.lock:
                self._early_cancelled.discard(request.task_id)
            raise
        limits, result = request.limits or bk.limits_for(request.operation), bk.ExecutionResult()
        policy = request.stage_policy
        if policy is None:
            with suppress(ValueError):
                policy = bk.policy_for(request.operation)
        state: dict = {
            'rpc': rpc, 'request': request, 'on_event': on_event, 'result': result, 'limits': limits, 'guard': bk.OutputGuard(limits),
            'messages': {}, 'policy': policy, 'namespace': uuid.uuid4().hex, 'thread': None, 'turn': None, 'cancelled': False,
            'pending': {}, 'image_ids': set(), 'image_pending': set(), 'image_returned': set(), 'image_limit': False,
        }
        with self.lock:
            if request.task_id in self._early_cancelled:
                self._early_cancelled.discard(request.task_id)
                rpc.close()
                raise InterruptedError()
            self.active[request.task_id] = state
        cancel_fn = lambda: bool(state['cancelled'])
        try:
            account = self._call_handshake(rpc, 'account/read', {'refreshToken': False}, state=state, on_event=on_event).get('account')
            if not account:
                raise bk.ExecutionError('本机 Codex 尚未登录，请在 Codex 中登录后重试。', 'auth')
            if account.get('type') != 'chatgpt':
                raise bk.ExecutionError('当前 Codex 使用非 ChatGPT 订阅认证；工作台已暂停调用，避免自动产生 API 费用。', 'billing_mode')
            sandbox, enforcement = _thread_sandbox(policy)
            cwd = request.work_dir.resolve()
            effective_effort = 'medium' if request.operation == 'text_read' else (
                request.reasoning_effort if isinstance(request.reasoning_effort, str) and request.reasoning_effort in bk.REASONING_EFFORTS else 'high'
            )
            state['thread'] = self._call_handshake(
                rpc,
                'thread/start',
                {
                    'cwd': str(cwd), 'ephemeral': True, 'sandbox': sandbox, 'approvalPolicy': 'on-request',
                    'developerInstructions': request.instructions, 'model': request.model,
                    'config': self.thread_config(rpc, cwd, effective_effort, cancel_check=cancel_fn),
                },
                state=state,
                on_event=on_event,
            )['thread']['id']
            result.enforcement, result.thread_id = enforcement, state['thread'] or ''
            if state['cancelled']:
                raise InterruptedError()
            inputs = [{'type': 'text', 'text': request.prompt}, *({'type': 'localImage', 'path': str(p.resolve())} for p in request.images)]
            turn_params = {'threadId': state['thread'], 'input': inputs, **({'outputSchema': request.output_schema} if request.output_schema else {})}
            state['turn'] = rpc.call('turn/start', turn_params, timeout=60, cancel_check=cancel_fn)['turn']['id']
            result.turn_id = state['turn'] or ''
            on_event({'type': 'progress', 'phase': 'thinking', 'message': '正在分析要求并规划步骤…', 'enforcement': enforcement})
            return self._event_loop(state, time.monotonic() + min(self.timeout, limits.timeout_seconds))
        except bk.ExecutionError as exc:
            if exc.category in ('output_stalled', 'output_limit', 'timeout'):
                self._interrupt(state)
            exc.image_attempts, exc.image_pending = max(exc.image_attempts, len(state['image_ids'])), bool(state['image_pending'])
            exc.uncertain = exc.uncertain or exc.image_pending
            exc.thread_id, exc.turn_id, exc.enforcement = exc.thread_id or (state.get('thread') or ''), exc.turn_id or (state.get('turn') or ''), exc.enforcement or result.enforcement
            raise
        except Exception as exc:
            if isinstance(exc, InterruptedError) or not state['image_ids']:
                raise
            raise bk.ExecutionError('绘图过程中断，结果尚未确认。', 'image', True, thread_id=state.get('thread') or '',
                                    turn_id=state.get('turn') or '', enforcement=result.enforcement,
                                    image_attempts=len(state['image_ids']), image_pending=bool(state['image_pending'])) from exc
        finally:
            with self.lock:
                self.active.pop(request.task_id, None)
                self._early_cancelled.discard(request.task_id)
            rpc.close()

    def _event_loop(self, state: dict, deadline: float) -> bk.ExecutionResult:
        rpc, on_event, activity_at = state['rpc'], state['on_event'], 0.0
        while time.monotonic() < deadline:
            if state['cancelled']:
                if state['image_pending']:
                    self._collect_following_image(state)
                raise InterruptedError()
            try:
                msg = rpc.next(timeout=0.25)
            except queue.Empty:
                continue
            method, params = msg.get('method', ''), msg.get('params') if isinstance(msg.get('params'), dict) else {}
            if method and time.monotonic() - activity_at >= 2.0:
                on_event({'type': 'activity'})
                activity_at = time.monotonic()
            if 'id' in msg and method:
                self._receive_request(state, msg['id'], method, params)
            elif method == 'item/agentMessage/delta' and (delta := params.get('delta', '')):
                state['guard'].accept(delta)
                key = params.get('itemId', 'reply')
                state['messages'][key] = state['messages'].get(key, '') + delta
                on_event({'type': 'delta', 'text': delta})
            elif method in ('item/started', 'item/completed'):
                if self._handle_item(state, params.get('item') or {}, method == 'item/completed'):
                    return state['result']
            elif method == 'error':
                err = params.get('error') or {}
                on_event({'type': 'error', 'message': err.get('message', '执行失败'), 'category': str(err.get('codexErrorInfo', 'execution'))})
            elif method == 'turn/completed':
                return self._finish_turn(state, params)
        raise bk.ExecutionError('本轮处理超时，已有内容保留。', 'timeout', uncertain=bool(state['image_pending']))

    def _handle_item(self, state: dict, item: dict, completed: bool) -> bool:
        kind = item.get('type', '')
        if violation := _policy_violation(state['policy'], kind, item):
            self._handle_violation(state, violation, kind, item, completed)
        if kind == 'webSearch':
            self._search(state, item, completed)
        elif kind == 'imageGeneration':
            finished = self._image_item(state, item, completed)
            if state['image_limit']:
                self._collect_following_image(state)
                r = state['result']
                raise bk.ExecutionError('同一次调用启动了多次绘图，已请求停止。候选保留，没有继续制作。', 'image_limit',
                                        uncertain=bool(state['image_pending']), thread_id=r.thread_id, turn_id=r.turn_id,
                                        enforcement=r.enforcement, image_attempts=len(state['image_ids']), image_pending=bool(state['image_pending']))
            return finished
        elif kind == 'agentMessage' and completed and isinstance(item.get('text'), str):
            key, text = item.get('id', 'reply'), item['text']
            if key not in state['messages']:
                state['guard'].accept(text)
            state['messages'][key] = text
        elif kind in TOOL_NAMES:
            state['on_event']({'type': 'progress', 'phase': 'tool', 'tool': TOOL_NAMES[kind], 'state': 'completed' if completed else 'started',
                               'message': '工具步骤已结束，正在整理结果…' if completed else '正在调用工具处理资料…'})
        return False

    def _finish_turn(self, state: dict, params: dict) -> bk.ExecutionResult:
        finished = params.get('turn') or {}
        if finished.get('status') == 'interrupted':
            raise InterruptedError()
        if finished.get('status') != 'completed':
            err = finished.get('error') or {}
            raise bk.ExecutionError(err.get('message', 'Codex 本轮未完成；内容已保留。'), str(err.get('codexErrorInfo', 'execution')),
                                    uncertain=bool(state['image_pending']))
        result, messages = state['result'], state['messages']
        result.text = '\n'.join(messages.values())
        bk.OutputGuard(state['limits']).accept(result.text)
        if state['request'].output_schema:
            for value in reversed(list(messages.values())):
                with suppress(ValueError):
                    json.loads(value)
                    result.text = value
                    break
        result.image_attempts, result.image_pending = len(state['image_ids']), bool(state['image_pending'])
        if state['request'].operation == 'image' and state['image_ids'] and 'image' not in result.capabilities:
            raise bk.ExecutionError('绘图已经开始，但没有交回可核验的图片。', 'image_unavailable', True)
        state['on_event']({'type': 'completed'})
        return result

    def _handle_violation(self, state: dict, violation: str, kind: str, item: dict, completed: bool) -> None:
        self._interrupt(state)
        if kind == 'imageGeneration':
            with suppress(bk.ExecutionError):
                self._image_item(state, item, completed, finish=False)
            if not completed and state['image_pending']:
                self._collect_following_image(state)
        blocked_kind, blocked_summary = _blocked_operation(kind, item)
        self._interrupt(state)
        r = state['result']
        raise bk.ExecutionError(_POLICY_MSG[violation], 'policy_violation', uncertain=bool(state['image_pending']), thread_id=r.thread_id, turn_id=r.turn_id,
                                enforcement=r.enforcement, blocked_tool=blocked_kind, blocked_summary=blocked_summary,
                                image_attempts=len(state['image_ids']), image_pending=bool(state['image_pending']))

    def _receive_request(self, state: dict, ident, method: str, params: dict) -> None:
        if (interaction := _interaction(method, params)) is None:
            with suppress(bk.ExecutionError):
                state['rpc'].send({'id': ident, 'error': {'code': -32601, 'message': '工作台暂不支持此交互'}})
            state['pending'].clear()
            raise bk.ExecutionError('这个请求工作台无法完整表达，本轮已停止。输入和已有结果保留。', 'unsupported_interaction')
        token = secrets.token_hex(16)
        state['pending'][token] = (ident, method, params)
        state['on_event']({'type': 'approval_required', 'request_id': token, 'interaction': interaction})

    @staticmethod
    def _search(state: dict, item: dict, completed: bool) -> None:
        action = item.get('action') or {}
        reading = action.get('type', 'search') in ('openPage', 'findInPage')
        detail = action.get('url') if reading else (action.get('query') or item.get('query'))
        if not detail and isinstance(action.get('queries'), list):
            detail = '；'.join(q for q in action['queries'] if isinstance(q, str))
        event = {'type': 'progress', 'phase': 'reading' if reading else 'search', 'detail': str(detail or '')[:240],
                 'message': '资料查阅完成，正在整理内容…' if completed else ('正在读取资料页面…' if reading else '正在联网检索资料…'),
                 'capability': 'search', 'state': 'completed' if completed else 'started'}
        if (native := item.get('id')) not in (None, ''):
            event['item_id'] = f"{state['namespace']}:{native}"
            if completed:
                state['result'].capabilities.add('search')
        state['on_event'](event)

    def _image_item(self, state: dict, item: dict, completed: bool, *, finish: bool = True) -> bool:
        seen, pending, returned = state['image_ids'], state['image_pending'], state['image_returned']
        on_event, result, native = state['on_event'], state['result'], item.get('id')
        item_id = f"{state['namespace']}:{native}" if native not in (None, '') else f"{state['namespace']}:unknown-{len(seen) + 1}"
        if item_id not in seen:
            seen.add(item_id)
            pending.add(item_id)
            on_event({'type': 'progress', 'phase': 'image', 'message': '正在生成画面…', 'capability': 'image', 'state': 'started', 'item_id': item_id})
            if len(seen) > 1 and not state['image_limit']:
                state['image_limit'] = True
                self._interrupt(state)
        if not completed or item_id in returned:
            return False
        on_event({'type': 'progress', 'phase': 'image', 'message': '画面已返回，正在检查文件…', 'capability': 'image', 'state': 'completed', 'item_id': item_id})
        artifact = self._verified_image(item, state['request'].work_dir)
        result.artifacts.append(artifact)
        result.capabilities.add('image')
        pending.discard(item_id)
        returned.add(item_id)
        on_event({'type': 'artifact', 'path': str(artifact), 'capability': 'image', 'item_id': item_id})
        if state['request'].operation != 'image' or not finish or state['image_limit'] or state['cancelled']:
            return False
        self._interrupt(state)
        result.text, result.image_attempts, result.image_pending = '内置绘图结果已保存。', len(seen), bool(pending)
        on_event({'type': 'completed'})
        return True

    def _collect_following_image(self, state: dict) -> None:
        for _ in range(8):
            try:
                msg = state['rpc'].next(timeout=0.5)
            except queue.Empty:
                continue
            except bk.ExecutionError:
                return
            if (method := msg.get('method', '')) == 'turn/completed':
                return
            item = (msg.get('params') or {}).get('item') or {} if isinstance(msg.get('params'), dict) else {}
            if method in ('item/started', 'item/completed') and item.get('type') == 'imageGeneration':
                with suppress(bk.ExecutionError):
                    self._image_item(state, item, method == 'item/completed', finish=False)
                if not state['image_pending']:
                    return

    @staticmethod
    def _interrupt(state: dict) -> None:
        if state.get('thread') and state.get('turn'):
            with suppress(bk.ExecutionError, OSError):
                state['rpc'].send({'id': 900001, 'method': 'turn/interrupt', 'params': {'threadId': state['thread'], 'turnId': state['turn']}})

    @staticmethod
    def _verified_image(item: dict, work_dir: Path) -> Path:
        from PIL import Image
        work_dir.mkdir(parents=True, exist_ok=True)
        safe = ''.join(ch if ch.isalnum() or ch in '-_' else '-' for ch in str(item.get('id') or 'image'))[:80]
        target, path = work_dir / f'generated-{safe}.png', item.get('savedPath')
        try:
            if path:
                source = Path(path)
                if not source.is_file():
                    raise bk.ExecutionError('绘图结果文件不存在，不能当作已返回图片。', 'image', True)
                if source.resolve() != target.resolve():
                    shutil.copy2(source, target)
            elif isinstance(raw := item.get('result', ''), str) and raw:
                target.write_bytes(base64.b64decode(raw.split(',')[-1], validate=True))
            else:
                raise bk.ExecutionError('绘图完成事件没有可读取的图片。', 'image', True)
        except (ValueError, TypeError) as exc:
            raise bk.ExecutionError('绘图结果无法解码，不能当作已返回图片。', 'image', True) from exc
        except OSError as exc:
            raise bk.ExecutionError('无法保存绘图结果，不能当作已返回图片。', 'image', True) from exc
        try:
            with Image.open(target) as img:
                img.verify()
            with Image.open(target) as img:
                img.load()
        except Exception as exc:
            raise bk.ExecutionError('绘图结果已损坏，不能当作已返回图片。', 'image', True) from exc
        return target

    def _reply_payload(self, method: str, params: dict, answer: dict) -> dict:
        interaction = _interaction(method, params)
        if problem := bk.answer_error(interaction or {}, answer):
            raise ValueError(problem)
        decision = 'accept' if interaction and interaction['kind'] == 'question' and answer.get('decision') is None and isinstance(answer.get('text'), str) else answer.get('decision')
        if method in ('item/commandExecution/requestApproval', 'item/fileChange/requestApproval'):
            return {'decision': 'accept' if decision == 'accept' else 'decline'}
        if method == 'item/permissions/requestApproval':
            return {'permissions': params.get('permissions', {}) if decision == 'accept' else {}, 'scope': 'turn'}
        questions, text, answers = params.get('questions') or [], answer.get('text'), answer.get('answers') if isinstance(answer.get('answers'), dict) else {}
        return {'answers': {q.get('id'): {'answers': [text if answers.get(q.get('id')) is None and len(questions) == 1 and isinstance(text, str) else answers.get(q.get('id'))]} for q in questions}}

    def respond(self, task_id: str, request_id: str, answer: dict) -> None:
        with self.lock:
            state = self.active.get(task_id)
            if not state or state.get('cancelled') or request_id not in state['pending']:
                raise bk.ExecutionError('这个请求已经结束，请刷新任务。', 'stale')
            ident, method, params = state['pending'][request_id]
            if (_interaction(method, params) or {}).get('kind') == 'question' and answer.get('decision') == 'decline':
                state['cancelled'] = True
                state['pending'].pop(request_id, None)
                return self._interrupt(state)
            try:
                state['rpc'].send({'id': ident, 'result': self._reply_payload(method, params, answer)})
            except bk.ExecutionError as exc:
                if exc.delivered is not False:
                    state['cancelled'], _ = True, state['pending'].clear()
                raise
            state['pending'].pop(request_id, None)

    def cancel(self, task_id: str) -> None:
        with self.lock:
            if state := self.active.get(task_id):
                state['cancelled'] = True
                state['pending'].clear()
                self._interrupt(state)
            elif task_id:
                if len(self._early_cancelled) >= 256:
                    self._early_cancelled.clear()
                self._early_cancelled.add(task_id)


def default_registry() -> bk.BackendRegistry:
    registry = bk.BackendRegistry()
    registry.register('codex', CodexBackend)
    return registry
