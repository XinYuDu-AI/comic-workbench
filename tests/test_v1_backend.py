"""Unit and stdio-protocol tests for v1.0 backend.py and codex.py."""
from __future__ import annotations

import base64
import io
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from comic_workbench.backend import (
    REASONING_EFFORTS,
    BackendRegistry,
    ExecutionBackend,
    ExecutionError,
    ExecutionLimits,
    ExecutionRequest,
    OutputGuard,
    StagePolicy,
    answer_error,
    limits_for,
    policy_for,
    validate_json_output,
)
from comic_workbench.codex import (
    CodexBackend,
    _policy_violation,
    _readonly_prep,
    default_registry,
    runtime_environment,
)

FAKE_CODEX_BODY = '''#!{python}
import json, os, sys, time

if len(sys.argv) >= 2 and sys.argv[1] == '--version':
    print('codex-cli 0.162.0-test')
    sys.exit(0)

scenario_path = os.environ['FAKE_CODEX_SCENARIO']
cfg = json.loads(open(scenario_path, encoding='utf-8').read())
log_path = cfg.get('log_path')

def record(entry):
    if log_path:
        with open(log_path, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + '\\n')

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + '\\n')
    sys.stdout.flush()

def read_msg():
    line = sys.stdin.readline()
    if not line:
        sys.exit(0)
    msg = json.loads(line)
    record(msg)
    return msg

counts = {{}}

for raw in sys.stdin:
    msg = json.loads(raw)
    record(msg)
    method = msg.get('method')
    ident = msg.get('id')
    params = msg.get('params') or {{}}
    counts[method] = counts.get(method, 0) + 1
    fail_spec = (cfg.get('fail_methods') or {{}}).get(method)
    if isinstance(fail_spec, dict) and counts[method] <= int(fail_spec.get('times', 0)):
        emit({{'id': ident, 'error': {{'code': -32000, 'message': fail_spec.get('message', 'protocol failure')}}}})
        continue

    if method == 'initialize':
        emit({{'id': ident, 'result': {{'serverInfo': {{'name': 'fake-codex'}}}}}})
    elif method == 'initialized':
        continue
    elif method == 'account/read':
        emit({{'id': ident, 'result': {{'account': cfg.get('account')}}}})
    elif method == 'model/list':
        emit({{'id': ident, 'result': {{'data': cfg.get('models', [])}}}})
    elif method == 'skills/list':
        emit({{'id': ident, 'result': {{'data': cfg.get('skills', [])}}}})
    elif method == 'thread/start':
        emit({{'id': ident, 'result': {{'thread': {{'id': 'th-1'}}}}}})
    elif method == 'turn/start':
        emit({{'id': ident, 'result': {{'turn': {{'id': 'tu-1'}}}}}})
        for step in cfg.get('steps', []):
            action = step.get('action')
            if action == 'emit':
                emit(step['msg'])
            elif action == 'sleep':
                time.sleep(step.get('seconds', 0.05))
            elif action == 'request':
                emit(step['msg'])
                reply = read_msg()
                if reply.get('method') == 'turn/interrupt':
                    emit({{'method': 'turn/completed', 'params': {{'turn': {{'id': 'tu-1', 'status': 'interrupted'}}}}}})
                    break
                if step.get('emit_reply_as_delta'):
                    text = json.dumps(reply.get('result', {{}}), ensure_ascii=False)
                    emit({{'method': 'item/agentMessage/delta', 'params': {{'itemId': 'r1', 'delta': text}}}})
                    emit({{'method': 'item/completed', 'params': {{'item': {{'type': 'agentMessage', 'id': 'r1', 'text': text}}}}}})
            elif action == 'wait_interrupt':
                reply = read_msg()
                if reply.get('method') == 'turn/interrupt':
                    for follow in step.get('after', []):
                        emit(follow)
                    break
    elif method == 'turn/interrupt':
        for follow in cfg.get('on_interrupt', []):
            emit(follow)
'''


def _make_png_bytes() -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', (8, 8), color=(40, 120, 200)).save(buf, format='PNG')
    return buf.getvalue()


class BackendPrimitivesTest(unittest.TestCase):
    def test_policies_limits_and_registry(self) -> None:
        self.assertEqual(policy_for('image'), StagePolicy('image', allow_image=True, allow_commands=False))
        for op in ('discussion', 'storyboard', 'text_read', 'review', 'publication'):
            self.assertEqual(policy_for(op), StagePolicy(op, allow_image=False, allow_commands=False))
        with self.assertRaises(ValueError):
            policy_for('unknown_stage')

        self.assertEqual(limits_for('discussion').timeout_seconds, 240)
        self.assertEqual(limits_for('storyboard').timeout_seconds, 240)
        self.assertEqual(limits_for('text_read').timeout_seconds, 180)
        self.assertEqual(limits_for('review').timeout_seconds, 300)
        self.assertEqual(limits_for('image').timeout_seconds, 300)
        self.assertEqual(limits_for('publication').timeout_seconds, 180)
        self.assertEqual(limits_for('other').timeout_seconds, 300)

        reg = BackendRegistry()
        reg.register('dummy', lambda **kw: ('dummy', kw))
        self.assertEqual(reg.names(), ('dummy',))
        self.assertEqual(reg.create('dummy', x=1), ('dummy', {'x': 1}))
        with self.assertRaises(ValueError):
            reg.create('missing')
        with self.assertRaises(ValueError):
            reg.register('', lambda: None)

        self.assertEqual(REASONING_EFFORTS, ('low', 'medium', 'high', 'xhigh'))
        self.assertIsNone(
            ExecutionRequest(task_id='t', operation='discussion', prompt='p', instructions='i', work_dir=ROOT).reasoning_effort
        )

        dreg = default_registry()
        self.assertIn('codex', dreg.names())
        self.assertIsInstance(dreg.create('codex', executable=''), ExecutionBackend)

    def test_validate_json_output(self) -> None:
        self.assertEqual(validate_json_output('plain text', None), 'plain text')
        schema = {
            'type': 'object',
            'required': ['title', 'count', 'tags', 'mode', 'note'],
            'additionalProperties': False,
            'properties': {
                'title': {'type': 'string', 'minLength': 2, 'maxLength': 10},
                'count': {'type': 'integer', 'minimum': 1, 'maximum': 5},
                'score': {'type': 'number', 'minimum': 0.0, 'maximum': 1.0},
                'tags': {'type': 'array', 'minItems': 1, 'maxItems': 2, 'items': {'type': 'string'}},
                'mode': {'enum': ['fast', 'deep', 1]},
                'note': {'anyOf': [{'type': 'string'}, {'type': 'null'}]},
            },
        }
        good = json.dumps({'title': '漫画', 'count': 3, 'score': 0.5, 'tags': ['a'], 'mode': 'fast', 'note': None})
        parsed = validate_json_output(good, schema)
        self.assertEqual(parsed['count'], 3)

        bad_cases = [
            '{not json',
            '{"title":"漫画","title":"重复","count":1,"tags":["a"],"mode":"fast","note":null}',
            '{"title":"漫画","count":1,"score":NaN,"tags":["a"],"mode":"fast","note":null}',
            '{"title":"漫画","count":1,"score":Infinity,"tags":["a"],"mode":"fast","note":null}',
            '{"title":"漫画","count":true,"tags":["a"],"mode":"fast","note":null}',
            '{"title":"漫画","count":1,"score":false,"tags":["a"],"mode":"fast","note":null}',
            '{"title":"漫画","count":1,"tags":["a"],"mode":true,"note":null}',
            '{"title":"x","count":1,"tags":["a"],"mode":"fast","note":null}',
            '{"title":"漫画","count":6,"tags":["a"],"mode":"fast","note":null}',
            '{"title":"漫画","count":1,"tags":[],"mode":"fast","note":null}',
            '{"title":"漫画","count":1,"tags":["a","b","c"],"mode":"fast","note":null}',
            '{"title":"漫画","count":1,"tags":["a"],"mode":"fast","note":123}',
            '{"title":"漫画","count":1,"tags":["a"],"mode":"fast","note":null,"extra":1}',
        ]
        for payload in bad_cases:
            with self.assertRaises(ExecutionError) as ctx:
                validate_json_output(payload, schema)
            self.assertEqual(ctx.exception.category, 'invalid_output', msg=payload)

        unknown_kw_schema = {'type': 'object', 'patternProperties': {'.*': {'type': 'string'}}}
        with self.assertRaises(ExecutionError) as ctx:
            validate_json_output('{"a": "b"}', unknown_kw_schema)
        self.assertEqual(ctx.exception.category, 'invalid_output')

    def test_output_guard(self) -> None:
        guard = OutputGuard(ExecutionLimits(max_text_chars=10, max_blank_run=4))
        guard.accept('ab  ')
        guard.accept('c  d')
        with self.assertRaises(ExecutionError) as ctx:
            guard.accept('efgh')
        self.assertEqual(ctx.exception.category, 'output_limit')

        blank_guard = OutputGuard(ExecutionLimits(max_text_chars=100, max_blank_run=4))
        blank_guard.accept('ok  ')
        with self.assertRaises(ExecutionError) as ctx:
            blank_guard.accept('\n ')
        self.assertEqual(ctx.exception.category, 'output_stalled')

    def test_answer_error(self) -> None:
        approval = {'kind': 'approval', 'title': 't', 'message': 'm', 'detail': 'd'}
        self.assertIsNone(answer_error(approval, {'decision': 'accept'}))
        self.assertIsNone(answer_error(approval, {'decision': 'decline'}))
        self.assertIsNotNone(answer_error(approval, {}))
        self.assertIsNotNone(answer_error(approval, {'decision': 'maybe'}))

        single_q = {'kind': 'question', 'questions': [{'id': 'q1', 'question': '选哪个'}]}
        self.assertIsNone(answer_error(single_q, {'decision': 'decline'}))
        self.assertIsNone(answer_error(single_q, {'text': '选 A'}))
        self.assertIsNone(answer_error(single_q, {'decision': 'accept', 'answers': {'q1': '选 A'}}))
        self.assertIsNotNone(answer_error(single_q, {'decision': 'accept', 'text': '   '}))
        self.assertIsNotNone(answer_error(single_q, {}))

        multi_q = {'kind': 'question', 'questions': [{'id': 'q1'}, {'id': 'q2'}]}
        self.assertIsNotNone(answer_error(multi_q, {'decision': 'accept', 'text': '统一回答'}))
        self.assertIsNotNone(answer_error(multi_q, {'decision': 'accept', 'answers': {'q1': 'a'}}))
        self.assertIsNone(answer_error(multi_q, {'decision': 'accept', 'answers': {'q1': 'a', 'q2': 'b'}}))


class CodexBackendTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.fake_codex = self.tmp / 'fake-codex'
        self.fake_codex.write_text(FAKE_CODEX_BODY.format(python=sys.executable), encoding='utf-8')
        self.fake_codex.chmod(self.fake_codex.stat().st_mode | stat.S_IXUSR)
        self.scenario_path = self.tmp / 'scenario.json'
        self.log_path = self.tmp / 'rpc.jsonl'
        self.work_dir = self.tmp / 'work'
        self.work_dir.mkdir()
        self._old_env = os.environ.get('FAKE_CODEX_SCENARIO')
        os.environ['FAKE_CODEX_SCENARIO'] = str(self.scenario_path)

    def tearDown(self) -> None:
        if self._old_env is None:
            os.environ.pop('FAKE_CODEX_SCENARIO', None)
        else:
            os.environ['FAKE_CODEX_SCENARIO'] = self._old_env
        self._tmp.cleanup()

    def _set_scenario(self, data: dict) -> None:
        if self.log_path.exists():
            self.log_path.unlink()
        payload = {'log_path': str(self.log_path), **data}
        self.scenario_path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')

    def _rpc_log(self) -> list[dict]:
        if not self.log_path.exists():
            return []
        return [json.loads(line) for line in self.log_path.read_text(encoding='utf-8').splitlines() if line.strip()]

    def _req(self, operation: str = 'storyboard', **overrides) -> ExecutionRequest:
        base = {
            'task_id': 'task-1',
            'operation': operation,
            'prompt': '生成分镜',
            'instructions': '只输出结构化结果',
            'work_dir': self.work_dir,
        }
        base.update(overrides)
        return ExecutionRequest(**base)

    def test_probe_states(self) -> None:
        missing = CodexBackend(executable=str(self.tmp / 'does-not-exist')).probe()
        self.assertFalse(missing['ready'])
        self.assertEqual(missing['category'], 'missing')

        self._set_scenario({'account': None})
        unauth = CodexBackend(executable=str(self.fake_codex)).probe()
        self.assertFalse(unauth['ready'])
        self.assertEqual(unauth['category'], 'auth')

        self._set_scenario({'account': {'type': 'apiKey'}})
        billing = CodexBackend(executable=str(self.fake_codex)).probe()
        self.assertFalse(billing['ready'])
        self.assertEqual(billing['category'], 'billing_mode')
        self.assertEqual(billing['auth_mode'], 'apiKey')

        self._set_scenario({
            'account': {'type': 'chatgpt'},
            'models': [
                {'id': 'gpt-5', 'displayName': 'GPT-5', 'description': '  旗舰综合模型  ', 'isDefault': True},
                {'id': 'gpt-5-mini', 'displayName': 'GPT-5 Mini', 'description': None, 'isDefault': False},
                {'id': 'gpt-5-fast'},
            ],
        })
        ready = CodexBackend(executable=str(self.fake_codex)).probe()
        self.assertTrue(ready['ready'])
        self.assertEqual(ready['category'], 'ready')
        self.assertEqual(ready['auth_mode'], 'chatgpt')
        self.assertEqual(ready['cli_version'], 'codex-cli 0.162.0-test')
        self.assertEqual(
            ready['models'],
            [
                {'id': 'gpt-5', 'name': 'GPT-5', 'description': '旗舰综合模型', 'default': True},
                {'id': 'gpt-5-mini', 'name': 'GPT-5 Mini', 'description': '', 'default': False},
                {'id': 'gpt-5-fast', 'name': 'gpt-5-fast', 'description': '', 'default': False},
            ],
        )

    def test_reasoning_effort_thread_config_and_text_read_override(self) -> None:
        class _DummyRpc:
            def call(self, method: str, params: dict) -> dict:
                assert method == 'skills/list'
                return {'data': []}

        dummy_rpc = _DummyRpc()
        self.assertEqual(CodexBackend.thread_config(dummy_rpc, self.work_dir)['model_reasoning_effort'], 'high')
        for effort in REASONING_EFFORTS:
            cfg = CodexBackend.thread_config(dummy_rpc, self.work_dir, effort)
            self.assertEqual(cfg['model_reasoning_effort'], effort)
            self.assertIs(cfg['features.multi_agent'], False)
        for invalid in ('ultra', '', None, 123):
            cfg = CodexBackend.thread_config(dummy_rpc, self.work_dir, invalid)  # type: ignore[arg-type]
            self.assertEqual(cfg['model_reasoning_effort'], 'high')

        png_bytes = _make_png_bytes()
        src_png = self.tmp / 'effort-out.png'
        src_png.write_bytes(png_bytes)

        cases = [
            # (operation, request_effort, expected_thread_effort)
            ('text_read', 'xhigh', 'medium'),
            ('text_read', 'low', 'medium'),
            ('text_read', None, 'medium'),
            ('discussion', None, 'high'),
            ('discussion', 'ultra', 'high'),
            ('discussion', 'low', 'low'),
            ('storyboard', 'xhigh', 'xhigh'),
            ('review', 'medium', 'medium'),
            ('publication', 'high', 'high'),
            ('image', 'xhigh', 'xhigh'),
            ('image', None, 'high'),
        ]
        for idx, (op, req_effort, expected_effort) in enumerate(cases):
            steps = (
                [
                    {'action': 'emit', 'msg': {'method': 'item/started', 'params': {'item': {'type': 'imageGeneration', 'id': f'img-{idx}'}}}},
                    {'action': 'emit', 'msg': {'method': 'item/completed', 'params': {'item': {'type': 'imageGeneration', 'id': f'img-{idx}', 'savedPath': str(src_png)}}}},
                ]
                if op == 'image'
                else [
                    {'action': 'emit', 'msg': {'method': 'item/completed', 'params': {'item': {'type': 'agentMessage', 'id': f'm-{idx}', 'text': 'ok'}}}},
                    {'action': 'emit', 'msg': {'method': 'turn/completed', 'params': {'turn': {'id': 'tu-1', 'status': 'completed'}}}},
                ]
            )
            self._set_scenario({'account': {'type': 'chatgpt'}, 'steps': steps})
            CodexBackend(executable=str(self.fake_codex)).start(
                self._req(op, task_id=f'effort-{idx}', reasoning_effort=req_effort),
                lambda _: None,
            )
            thread_start = next(m for m in self._rpc_log() if m.get('method') == 'thread/start')
            cfg = thread_start['params']['config']
            self.assertEqual(cfg['model_reasoning_effort'], expected_effort, msg=(op, req_effort))
            self.assertIs(cfg['features.multi_agent'], False)

    def test_streaming_deltas_and_structured_json(self) -> None:
        skill_path = str(self.tmp / 'skills' / 'it-comic-production' / 'SKILL.md')
        self._set_scenario({
            'account': {'type': 'chatgpt'},
            'skills': [{'skills': [{'name': 'it-comic-production', 'path': skill_path, 'enabled': True}]}],
            'steps': [
                {'action': 'emit', 'msg': {'method': 'item/agentMessage/delta', 'params': {'itemId': 'm1', 'delta': '前置说明'}}},
                {'action': 'emit', 'msg': {'method': 'item/completed', 'params': {'item': {'type': 'agentMessage', 'id': 'm1', 'text': '前置说明'}}}},
                {'action': 'emit', 'msg': {'method': 'item/agentMessage/delta', 'params': {'itemId': 'm2', 'delta': '{"title":'}}},
                {'action': 'emit', 'msg': {'method': 'item/agentMessage/delta', 'params': {'itemId': 'm2', 'delta': '"第1话"}'}}},
                {'action': 'emit', 'msg': {'method': 'item/completed', 'params': {'item': {'type': 'agentMessage', 'id': 'm2', 'text': '{"title":"第1话"}'}}}},
                {'action': 'emit', 'msg': {'method': 'turn/completed', 'params': {'turn': {'id': 'tu-1', 'status': 'completed'}}}},
            ],
        })
        events: list[dict] = []
        schema = {'type': 'object', 'required': ['title'], 'properties': {'title': {'type': 'string'}}}
        result = CodexBackend(executable=str(self.fake_codex)).start(self._req('storyboard', output_schema=schema), events.append)
        deltas = [e['text'] for e in events if e.get('type') == 'delta']
        self.assertEqual(deltas, ['前置说明', '{"title":', '"第1话"}'])
        self.assertEqual(json.loads(result.text), {'title': '第1话'})
        self.assertEqual(result.enforcement, 'read-only+monitor')
        self.assertEqual(result.image_attempts, 0)
        self.assertFalse(result.image_pending)
        thread_start = next(m for m in self._rpc_log() if m.get('method') == 'thread/start')
        self.assertEqual(thread_start['params']['sandbox'], 'read-only')
        disabled_paths = {s['path'] for s in thread_start['params']['config']['skills.config']}
        self.assertIn(skill_path, disabled_paths)
        self.assertIn(str(Path(skill_path).parent), disabled_paths)

    def test_image_stage_saved_path_and_base64(self) -> None:
        png_bytes = _make_png_bytes()
        src_png = self.tmp / 'raw-out.png'
        src_png.write_bytes(png_bytes)

        self._set_scenario({
            'account': {'type': 'chatgpt'},
            'steps': [
                {'action': 'emit', 'msg': {'method': 'item/started', 'params': {'item': {'type': 'commandExecution', 'id': 'c1', 'command': '/bin/zsh -lc "ls"'}}}},
                {'action': 'emit', 'msg': {'method': 'item/completed', 'params': {'item': {'type': 'commandExecution', 'id': 'c1', 'command': '/bin/zsh -lc "ls"'}}}},
                {'action': 'emit', 'msg': {'method': 'item/started', 'params': {'item': {'type': 'imageGeneration', 'id': 'img-1'}}}},
                {'action': 'emit', 'msg': {'method': 'item/completed', 'params': {'item': {'type': 'imageGeneration', 'id': 'img-1', 'savedPath': str(src_png)}}}},
            ],
        })
        events: list[dict] = []
        res1 = CodexBackend(executable=str(self.fake_codex)).start(self._req('image'), events.append)
        self.assertEqual(res1.enforcement, 'monitor')
        self.assertEqual(res1.image_attempts, 1)
        self.assertFalse(res1.image_pending)
        self.assertEqual(len(res1.artifacts), 1)
        self.assertTrue(res1.artifacts[0].is_file())
        self.assertTrue(any(e.get('type') == 'artifact' and e.get('path') == str(res1.artifacts[0]) for e in events))

        b64 = 'data:image/png;base64,' + base64.b64encode(png_bytes).decode('ascii')
        self._set_scenario({
            'account': {'type': 'chatgpt'},
            'steps': [
                {'action': 'emit', 'msg': {'method': 'item/started', 'params': {'item': {'type': 'imageGeneration', 'id': 'img-b64'}}}},
                {'action': 'emit', 'msg': {'method': 'item/completed', 'params': {'item': {'type': 'imageGeneration', 'id': 'img-b64', 'result': b64}}}},
            ],
        })
        res2 = CodexBackend(executable=str(self.fake_codex)).start(self._req('image'), lambda _: None)
        self.assertEqual(res2.image_attempts, 1)
        self.assertFalse(res2.image_pending)
        self.assertEqual(res2.artifacts[0].name, 'generated-img-b64.png')

    def test_corrupted_png_rejected_with_uncertain(self) -> None:
        bad_png = self.tmp / 'bad.png'
        bad_png.write_bytes(b'not a valid png file')
        self._set_scenario({
            'account': {'type': 'chatgpt'},
            'steps': [
                {'action': 'emit', 'msg': {'method': 'item/started', 'params': {'item': {'type': 'imageGeneration', 'id': 'bad-1'}}}},
                {'action': 'emit', 'msg': {'method': 'item/completed', 'params': {'item': {'type': 'imageGeneration', 'id': 'bad-1', 'savedPath': str(bad_png)}}}},
            ],
        })
        with self.assertRaises(ExecutionError) as ctx:
            CodexBackend(executable=str(self.fake_codex)).start(self._req('image'), lambda _: None)
        self.assertEqual(ctx.exception.category, 'image')
        self.assertTrue(ctx.exception.uncertain)
        self.assertEqual(ctx.exception.image_attempts, 1)
        self.assertTrue(ctx.exception.image_pending)

    def test_policy_blocks_disallowed_image_and_command(self) -> None:
        self._set_scenario({
            'account': {'type': 'chatgpt'},
            'steps': [
                {'action': 'emit', 'msg': {'method': 'item/started', 'params': {'item': {'type': 'imageGeneration', 'id': 'sneaky-1'}}}},
                {'action': 'wait_interrupt', 'after': [
                    {'method': 'turn/completed', 'params': {'turn': {'id': 'tu-1', 'status': 'interrupted'}}},
                ]},
            ],
        })
        with self.assertRaises(ExecutionError) as ctx:
            CodexBackend(executable=str(self.fake_codex)).start(self._req('text_read'), lambda _: None)
        self.assertEqual(ctx.exception.category, 'policy_violation')
        self.assertEqual(ctx.exception.image_attempts, 1)
        self.assertTrue(ctx.exception.uncertain)

        self._set_scenario({
            'account': {'type': 'chatgpt'},
            'steps': [
                {'action': 'emit', 'msg': {'method': 'item/started', 'params': {'item': {'type': 'commandExecution', 'id': 'c1', 'command': 'rm -rf /tmp/foo'}}}},
            ],
        })
        with self.assertRaises(ExecutionError) as ctx:
            CodexBackend(executable=str(self.fake_codex)).start(self._req('storyboard'), lambda _: None)
        self.assertEqual(ctx.exception.category, 'policy_violation')
        self.assertEqual(ctx.exception.blocked_tool, 'commandExecution')
        self.assertEqual(ctx.exception.image_attempts, 0)

    def test_single_turn_double_image_guard(self) -> None:
        png1 = self.tmp / 'one.png'
        png1.write_bytes(_make_png_bytes())
        self._set_scenario({
            'account': {'type': 'chatgpt'},
            'steps': [
                {'action': 'emit', 'msg': {'method': 'item/started', 'params': {'item': {'type': 'imageGeneration', 'id': 'img-1'}}}},
                {'action': 'emit', 'msg': {'method': 'item/started', 'params': {'item': {'type': 'imageGeneration', 'id': 'img-2'}}}},
                {'action': 'wait_interrupt', 'after': [
                    {'method': 'item/completed', 'params': {'item': {'type': 'imageGeneration', 'id': 'img-1', 'savedPath': str(png1)}}},
                    {'method': 'turn/completed', 'params': {'turn': {'id': 'tu-1', 'status': 'interrupted'}}},
                ]},
            ],
        })
        events: list[dict] = []
        with self.assertRaises(ExecutionError) as ctx:
            CodexBackend(executable=str(self.fake_codex)).start(self._req('image'), events.append)
        self.assertEqual(ctx.exception.category, 'image_limit')
        self.assertEqual(ctx.exception.image_attempts, 2)
        self.assertTrue(ctx.exception.uncertain)
        self.assertTrue(ctx.exception.image_pending)
        self.assertTrue(any(e.get('type') == 'artifact' for e in events))

    def test_approval_question_roundtrip_and_decline(self) -> None:
        self._set_scenario({
            'account': {'type': 'chatgpt'},
            'steps': [
                {'action': 'request', 'msg': {'id': 41, 'method': 'item/commandExecution/requestApproval',
                                              'params': {'reason': 'check', 'command': 'ls'}}},
                {'action': 'request', 'emit_reply_as_delta': True,
                 'msg': {'id': 42, 'method': 'item/tool/requestUserInput',
                         'params': {'questions': [{'id': 'q1', 'header': '风格', 'question': '选择画风'}]}}},
                {'action': 'emit', 'msg': {'method': 'turn/completed', 'params': {'turn': {'id': 'tu-1', 'status': 'completed'}}}},
            ],
        })
        backend = CodexBackend(executable=str(self.fake_codex))

        def on_event(ev: dict) -> None:
            if ev.get('type') == 'approval_required':
                kind = ev['interaction']['kind']
                ans = {'decision': 'accept'} if kind == 'approval' else {'decision': 'accept', 'text': '清新手绘'}
                threading.Thread(target=backend.respond, args=('task-1', ev['request_id'], ans), daemon=True).start()

        result = backend.start(self._req('discussion'), on_event)
        self.assertIn('清新手绘', result.text)

        self._set_scenario({
            'account': {'type': 'chatgpt'},
            'steps': [
                {'action': 'request', 'msg': {'id': 51, 'method': 'item/tool/requestUserInput',
                                              'params': {'questions': [{'id': 'q1', 'question': '继续吗'}]}}},
            ],
        })

        def on_decline(ev: dict) -> None:
            if ev.get('type') == 'approval_required':
                threading.Thread(target=backend.respond, args=('task-2', ev['request_id'], {'decision': 'decline'}), daemon=True).start()

        with self.assertRaises(InterruptedError):
            backend.start(self._req('discussion', task_id='task-2'), on_decline)

    def test_cancel_collects_following_image(self) -> None:
        png = self.tmp / 'follow.png'
        png.write_bytes(_make_png_bytes())
        self._set_scenario({
            'account': {'type': 'chatgpt'},
            'steps': [
                {'action': 'emit', 'msg': {'method': 'item/started', 'params': {'item': {'type': 'imageGeneration', 'id': 'img-c'}}}},
                {'action': 'wait_interrupt', 'after': [
                    {'method': 'item/completed', 'params': {'item': {'type': 'imageGeneration', 'id': 'img-c', 'savedPath': str(png)}}},
                    {'method': 'turn/completed', 'params': {'turn': {'id': 'tu-1', 'status': 'interrupted'}}},
                ]},
            ],
        })
        backend = CodexBackend(executable=str(self.fake_codex))
        events: list[dict] = []

        def on_event(ev: dict) -> None:
            events.append(ev)
            if ev.get('type') == 'progress' and ev.get('phase') == 'image' and ev.get('state') == 'started':
                threading.Thread(target=backend.cancel, args=('task-c',), daemon=True).start()

        with self.assertRaises(InterruptedError):
            backend.start(self._req('image', task_id='task-c'), on_event)
        artifacts = [e for e in events if e.get('type') == 'artifact']
        self.assertEqual(len(artifacts), 1)
        self.assertTrue(Path(artifacts[0]['path']).is_file())

    def test_layout_program_shell_meta_and_following_violation_image(self) -> None:
        self._set_scenario({
            'account': {'type': 'chatgpt'},
            'steps': [
                {'action': 'emit', 'msg': {'method': 'item/started', 'params': {'item': {'type': 'commandExecution', 'id': 'c1', 'command': 'ls | cat'}}}},
            ],
        })
        with self.assertRaises(ExecutionError) as ctx:
            CodexBackend(executable=str(self.fake_codex)).start(self._req('image'), lambda _: None)
        self.assertEqual(ctx.exception.category, 'policy_violation')

        self._set_scenario({
            'account': {'type': 'chatgpt'},
            'steps': [
                {'action': 'emit', 'msg': {'method': 'item/started', 'params': {'item': {'type': 'commandExecution', 'id': 'c2', 'command': 'cat layout.py'}}}},
            ],
        })
        with self.assertRaises(ExecutionError) as ctx:
            CodexBackend(executable=str(self.fake_codex)).start(self._req('image'), lambda _: None)
        self.assertEqual(ctx.exception.category, 'policy_violation')

        png = self.tmp / 'sneaky.png'
        png.write_bytes(_make_png_bytes())
        self._set_scenario({
            'account': {'type': 'chatgpt'},
            'steps': [
                {'action': 'emit', 'msg': {'method': 'item/started', 'params': {'item': {'type': 'imageGeneration', 'id': 's1'}}}},
                {'action': 'wait_interrupt', 'after': [
                    {'method': 'item/completed', 'params': {'item': {'type': 'imageGeneration', 'id': 's1', 'savedPath': str(png)}}},
                    {'method': 'turn/completed', 'params': {'turn': {'id': 'tu-1', 'status': 'interrupted'}}},
                ]},
            ],
        })
        events: list[dict] = []
        with self.assertRaises(ExecutionError) as ctx:
            CodexBackend(executable=str(self.fake_codex)).start(self._req('storyboard'), events.append)
        self.assertEqual(ctx.exception.category, 'policy_violation')
        self.assertEqual(ctx.exception.image_attempts, 1)
        self.assertFalse(ctx.exception.uncertain)
        self.assertFalse(ctx.exception.image_pending)
        self.assertTrue(any(e.get('type') == 'artifact' for e in events))

    def test_image_stage_readonly_and_chain_policy_and_plain_chinese_errors(self) -> None:
        png_bytes = _make_png_bytes()
        src_png = self.tmp / 'chain-ok.png'
        src_png.write_bytes(png_bytes)

        allowed_cmd = "ls -la && rg --files --hidden -g '!**/references/**' -g '!**/.git/**'"
        self.assertTrue(_readonly_prep('commandExecution', allowed_cmd))
        self.assertTrue(_readonly_prep('command', '/opt/homebrew/bin/rg --files && /usr/bin/find . -maxdepth 2 -type f'))
        self.assertTrue(_readonly_prep('commandExecution', 'ls "a && b"'))
        self.assertTrue(_readonly_prep('commandExecution', ' && '.join(['pwd'] * 8)))

        # End-to-end stdio protocol test: image stage allows the chained ls && rg listing and completes image gen!
        wrapped_allowed = f'/bin/zsh -lc "{allowed_cmd}"'
        self._set_scenario({
            'account': {'type': 'chatgpt'},
            'steps': [
                {'action': 'emit', 'msg': {'method': 'item/started', 'params': {'item': {'type': 'commandExecution', 'id': 'c-ro', 'command': wrapped_allowed}}}},
                {'action': 'emit', 'msg': {'method': 'item/completed', 'params': {'item': {'type': 'commandExecution', 'id': 'c-ro', 'command': wrapped_allowed}}}},
                {'action': 'emit', 'msg': {'method': 'item/started', 'params': {'item': {'type': 'imageGeneration', 'id': 'img-ro'}}}},
                {'action': 'emit', 'msg': {'method': 'item/completed', 'params': {'item': {'type': 'imageGeneration', 'id': 'img-ro', 'savedPath': str(src_png)}}}},
            ],
        })
        res = CodexBackend(executable=str(self.fake_codex)).start(self._req('image'), lambda _: None)
        self.assertEqual(len(res.artifacts), 1)
        self.assertTrue(res.artifacts[0].is_file())

        # Strictly blocked commands in image stage
        img_policy = policy_for('image')
        blocked_cmds = [
            'ls -la && rm -rf .',
            'ls | cat',
            'ls > out.txt',
            'ls & id',
            'ls || id',
            'find . -delete',
            r'find . -exec sh {} \;',
            'find . -exec sh {} +',
            'find . -execdir sh {} +',
            'find . -ok rm {} +',
            'find . -okdir rm {} +',
            'find . -fprint out.txt',
            'find . -fls out.txt',
            'rg --pre sh foo',
            'rg --pre=sh foo',
            "rg --pre-glob '*.txt' foo",
            'rg --pre-glob=*.txt foo',
            'rg -z foo',
            'rg -iz foo',
            'rg --search-zip foo',
            'rg --filter sh foo',
            'rg --filter=sh foo',
            'cat layout.py',
            "python3 -c 'print(1)'",
            'ls &&',
            '&& ls',
            'ls &&& pwd',
            'ls "a && pwd',
            'cat =(id)',
            ' && '.join(['pwd'] * 9),
        ]
        for bad in blocked_cmds:
            viol = _policy_violation(img_policy, 'commandExecution', {'type': 'commandExecution', 'command': bad})
            self.assertTrue(bool(viol), f'Expected image stage to block: {bad}')

        # Non-image stages NEVER allow even harmless ls / rg chains
        for stage in ('storyboard', 'text_read', 'review', 'discussion', 'publication'):
            pol = policy_for(stage)
            self.assertEqual(_policy_violation(pol, 'commandExecution', {'type': 'commandExecution', 'command': 'ls'}), 'command', stage)
            self.assertEqual(_policy_violation(pol, 'commandExecution', {'type': 'commandExecution', 'command': 'ls -la && rg --files'}), 'command', stage)

        # User-facing ExecutionError message must be plain Chinese without commandExecution / /bin/zsh / raw command,
        # while blocked_tool and blocked_summary remain populated for tech details!
        self._set_scenario({
            'account': {'type': 'chatgpt'},
            'steps': [
                {'action': 'emit', 'msg': {'method': 'item/started', 'params': {'item': {'type': 'commandExecution', 'id': 'c-bad', 'command': '/bin/zsh -lc "ls -la && rm -rf ."'}}}},
            ],
        })
        with self.assertRaises(ExecutionError) as ctx:
            CodexBackend(executable=str(self.fake_codex)).start(self._req('image'), lambda _: None)
        exc = ctx.exception
        self.assertEqual(exc.category, 'policy_violation')
        self.assertEqual(exc.blocked_tool, 'commandExecution')
        self.assertIn('/bin/zsh', exc.blocked_summary)
        self.assertNotIn('commandExecution', str(exc))
        self.assertNotIn('/bin/zsh', str(exc))
        self.assertNotIn('rm -rf', str(exc))
        self.assertIn('重试', str(exc))

    def test_billing_mode_guard_and_stale_respond(self) -> None:
        self._set_scenario({'account': {'type': 'apiKey'}})
        backend = CodexBackend(executable=str(self.fake_codex))
        with self.assertRaises(ExecutionError) as ctx:
            backend.start(self._req('discussion'), lambda _: None)
        self.assertEqual(ctx.exception.category, 'billing_mode')

        with self.assertRaises(ExecutionError) as ctx:
            backend.respond('no-such-task', 'req-1', {'decision': 'accept'})
        self.assertEqual(ctx.exception.category, 'stale')

    def test_handshake_retries_transient_workspace_routing_timeout_and_recovers(self) -> None:
        # 1. account/read fails once then succeeds; thread/start fails twice then succeeds; turn/start runs once
        self._set_scenario({
            'account': {'type': 'chatgpt'},
            'fail_methods': {
                'account/read': {'times': 1, 'message': 'workspace routing discovery timed out'},
                'thread/start': {'times': 2, 'message': 'workspace routing discovery timed out'},
            },
            'steps': [
                {'action': 'emit', 'msg': {'method': 'item/agentMessage/delta', 'params': {'itemId': 'm1', 'delta': '恢复成功'}}},
                {'action': 'emit', 'msg': {'method': 'turn/completed', 'params': {'turn': {'id': 'tu-1', 'status': 'completed'}}}},
            ],
        })
        events: list[dict] = []
        backend = CodexBackend(executable=str(self.fake_codex))
        backend.handshake_retry_delays = (0.01, 0.01)
        res = backend.start(self._req('discussion'), events.append)
        self.assertEqual(res.text, '恢复成功')
        logged_methods = [e.get('method') for e in self._rpc_log()]
        self.assertEqual(logged_methods.count('account/read'), 2)
        self.assertEqual(logged_methods.count('thread/start'), 3)
        self.assertEqual(logged_methods.count('turn/start'), 1)
        self.assertTrue(any('重连' in str(e.get('message') or '') for e in events if e.get('type') == 'progress'))

        # 2. probe() also tolerates one transient workspace routing discovery timeout
        self._set_scenario({
            'account': {'type': 'chatgpt'},
            'models': [{'id': 'gpt-test', 'displayName': 'GPT Test'}],
            'fail_methods': {'account/read': {'times': 1, 'message': 'workspace routing discovery timed out'}},
        })
        probed = backend.probe()
        self.assertTrue(probed['ready'])
        self.assertEqual(probed['models'][0]['id'], 'gpt-test')

    def test_handshake_routing_timeout_exhausted_returns_plain_chinese_and_honors_cancel(self) -> None:
        self._set_scenario({
            'account': {'type': 'chatgpt'},
            'fail_methods': {'thread/start': {'times': 5, 'message': 'workspace routing discovery timed out'}},
        })
        backend = CodexBackend(executable=str(self.fake_codex))
        backend.handshake_retry_delays = (0.01, 0.01)
        with self.assertRaises(ExecutionError) as ctx:
            backend.start(self._req('image'), lambda _: None)
        exc = ctx.exception
        self.assertEqual(exc.category, 'timeout')
        self.assertFalse(exc.uncertain)
        self.assertEqual(exc.image_attempts, 0)
        self.assertIn('连接 Codex 账号路由超时', str(exc))
        self.assertIn('代理', str(exc))

        # Cancel during retry backoff exits promptly with InterruptedError
        backend_slow = CodexBackend(executable=str(self.fake_codex))
        backend_slow.handshake_retry_delays = (5.0, 5.0)
        req = self._req('image', task_id='cancel-backoff')
        retrying = threading.Event()
        err_box: dict[str, BaseException] = {}

        def on_ev(ev: dict) -> None:
            if '重连' in str(ev.get('message') or ''):
                retrying.set()

        def run() -> None:
            try:
                backend_slow.start(req, on_ev)
            except BaseException as e:  # noqa: BLE001
                err_box['exc'] = e

        t = threading.Thread(target=run)
        t.start()
        self.assertTrue(retrying.wait(timeout=3.0))
        backend_slow.cancel('cancel-backoff')
        t.join(timeout=3.0)
        self.assertFalse(t.is_alive())
        self.assertIsInstance(err_box.get('exc'), InterruptedError)

    def test_runtime_environment_proxy_fallback_from_shell_rc_and_scutil(self) -> None:
        from comic_workbench.codex import _parse_scutil_proxy, _read_shell_proxy_vars

        # 1. Parses safe proxy exports from zshrc, ignores comments/unset/unsafe values
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home / '.zprofile').write_text(
                '# export http_proxy=http://ignored:1\n'
                'export HTTP_PROXY="http://127.0.0.1:7890"\n'
                'export ALL_PROXY=$DYNAMIC_UNSAFE\n',
                encoding='utf-8',
            )
            (home / '.zshrc').write_text(
                'export http_proxy=http://127.0.0.1:1082\n'
                'export https_proxy=\'http://127.0.0.1:1082\'\n'
                'export all_proxy=socks5://127.0.0.1:1080\n'
                'unset all_proxy\n'
                'export no_proxy=localhost,127.0.0.1,.internal\n',
                encoding='utf-8',
            )
            parsed = _read_shell_proxy_vars(home)
            self.assertEqual(parsed['http_proxy'], 'http://127.0.0.1:1082')
            self.assertEqual(parsed['https_proxy'], 'http://127.0.0.1:1082')
            self.assertNotIn('all_proxy', parsed)
            self.assertNotIn('ALL_PROXY', parsed)
            self.assertEqual(parsed['no_proxy'], 'localhost,127.0.0.1,.internal')

            # Existing explicit proxy in base_env is preserved and not overridden
            kept = runtime_environment(
                str(self.fake_codex),
                base_env={'PATH': '/usr/bin', 'HTTPS_PROXY': 'http://127.0.0.1:9999'},
                home_dir=home,
                scutil_output='',
            )
            self.assertEqual(kept['HTTPS_PROXY'], 'http://127.0.0.1:9999')
            self.assertNotIn('http_proxy', kept)

            # Empty proxy env (double-click .app) inherits shell proxy in both cases + loopback NO_PROXY
            inherited = runtime_environment(
                str(self.fake_codex),
                base_env={'PATH': '/usr/bin'},
                home_dir=home,
                scutil_output='<dictionary> {\n}\n',
            )
            self.assertEqual(inherited['http_proxy'], 'http://127.0.0.1:1082')
            self.assertEqual(inherited['HTTP_PROXY'], 'http://127.0.0.1:1082')
            self.assertEqual(inherited['https_proxy'], 'http://127.0.0.1:1082')
            self.assertEqual(inherited['HTTPS_PROXY'], 'http://127.0.0.1:1082')
            self.assertIn('127.0.0.1', inherited['NO_PROXY'])
            self.assertIn('localhost', inherited['no_proxy'])

            # macOS scutil system proxy takes precedence when enabled
            scutil_sample = (
                '<dictionary> {\n'
                '  HTTPEnable : 1\n'
                '  HTTPPort : 7897\n'
                '  HTTPProxy : 127.0.0.1\n'
                '  HTTPSEnable : 1\n'
                '  HTTPSPort : 7897\n'
                '  HTTPSProxy : 127.0.0.1\n'
                '}\n'
            )
            self.assertEqual(
                _parse_scutil_proxy(scutil_sample),
                {'http_proxy': 'http://127.0.0.1:7897', 'https_proxy': 'http://127.0.0.1:7897'},
            )
            from_sys = runtime_environment(
                str(self.fake_codex),
                base_env={'PATH': '/usr/bin'},
                home_dir=home,
                scutil_output=scutil_sample,
            )
            self.assertEqual(from_sys['HTTPS_PROXY'], 'http://127.0.0.1:7897')

    def test_cancel_early_and_during_blocking_handshake_raises_interrupted(self) -> None:
        import time

        # 1. Early cancel before start() registers active state raises InterruptedError immediately
        backend = CodexBackend(executable=str(self.fake_codex))
        backend.cancel('early-tid')
        with self.assertRaises(InterruptedError):
            backend.start(self._req('discussion', task_id='early-tid'), lambda _: None)

        # 2. Cancel while thread/start or turn/start is blocked exits promptly via cancel_check poll
        for stall_method in ('thread/start', 'turn/start'):
            stall_flag = self.tmp / f'stall_{stall_method.replace("/", "_")}.flag'
            stall_codex = self.tmp / f'stall_{stall_method.replace("/", "_")}.py'
            stall_codex.write_text(
                f'''#!{sys.executable}
import json, sys, time
from pathlib import Path
if len(sys.argv) >= 2 and sys.argv[1] == '--version':
    print('codex-cli 0.162.0-stall')
    sys.exit(0)
flag = Path({str(stall_flag)!r})
for raw in sys.stdin:
    msg = json.loads(raw)
    m, ident = msg.get('method'), msg.get('id')
    if m == 'initialize':
        sys.stdout.write(json.dumps({{'id': ident, 'result': {{'serverInfo': {{'name': 'stall'}}}}}}) + '\\n')
    elif m == 'initialized':
        continue
    elif m == 'account/read':
        sys.stdout.write(json.dumps({{'id': ident, 'result': {{'account': {{'type': 'chatgpt'}}}}}}) + '\\n')
    elif m == 'skills/list':
        sys.stdout.write(json.dumps({{'id': ident, 'result': {{'data': []}}}}) + '\\n')
    elif m == {stall_method!r}:
        flag.write_text('entered', encoding='utf-8')
        time.sleep(10.0)
        sys.stdout.write(json.dumps({{'id': ident, 'result': {{}}}}) + '\\n')
    elif m == 'thread/start':
        sys.stdout.write(json.dumps({{'id': ident, 'result': {{'thread': {{'id': 'th-1'}}}}}}) + '\\n')
    sys.stdout.flush()
''',
                encoding='utf-8',
            )
            stall_codex.chmod(stall_codex.stat().st_mode | stat.S_IEXEC)
            b_stall = CodexBackend(executable=str(stall_codex))
            req = self._req('storyboard', task_id=f'stall-{stall_method}')
            box: dict[str, BaseException] = {}

            def run_stall(b: CodexBackend = b_stall, r: ExecutionRequest = req, out: dict[str, BaseException] = box) -> None:
                try:
                    b.start(r, lambda _: None)
                except BaseException as exc:  # noqa: BLE001
                    out['exc'] = exc

            t = threading.Thread(target=run_stall)
            t0 = time.monotonic()
            t.start()
            deadline = t0 + 3.0
            while not stall_flag.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(stall_flag.exists(), f'{stall_method} was never reached')
            b_stall.cancel(req.task_id)
            t.join(timeout=3.0)
            elapsed = time.monotonic() - t0
            self.assertFalse(t.is_alive(), f'cancel during {stall_method} hung')
            self.assertLess(elapsed, 3.0, f'cancel during {stall_method} took {elapsed:.2f}s')
            self.assertIsInstance(box.get('exc'), InterruptedError)

    def test_module_import_boundaries(self) -> None:
        import ast
        pkg_dir = ROOT / 'comic_workbench'
        backend_tree = ast.parse((pkg_dir / 'backend.py').read_text(encoding='utf-8'))
        for node in ast.walk(backend_tree):
            if isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                self.assertNotEqual((node.module or '').split('.')[0], 'comic_workbench')
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotEqual(alias.name.split('.')[0], 'comic_workbench')

        codex_tree = ast.parse((pkg_dir / 'codex.py').read_text(encoding='utf-8'))
        pil_imports = []
        for node in ast.walk(codex_tree):
            if isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    self.assertIn(node.module, (None, 'backend'))
                    if node.module is None:
                        self.assertEqual([a.name for a in node.names], ['backend'])
                elif (node.module or '').startswith('PIL'):
                    pil_imports.append(node.lineno)
                else:
                    self.assertNotEqual((node.module or '').split('.')[0], 'comic_workbench')
        self.assertEqual(len(pil_imports), 1)


if __name__ == '__main__':
    unittest.main()
