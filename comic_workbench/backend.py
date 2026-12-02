"""Thin execution boundary for Comic Workbench v1.0 (stdlib only)."""
from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

STAGE_OPERATIONS = frozenset({'discussion', 'storyboard', 'text_read', 'review', 'image', 'publication'})
REASONING_EFFORTS: tuple[str, ...] = ('low', 'medium', 'high', 'xhigh')
_TIMEOUTS = {'discussion': 240, 'storyboard': 240, 'text_read': 180, 'review': 300, 'image': 300, 'publication': 180}
_SCHEMA_KEYWORDS = frozenset({
    'type', 'properties', 'required', 'additionalProperties', 'items', 'minItems',
    'maxItems', 'enum', 'anyOf', 'description', 'title', 'minLength', 'maxLength', 'minimum', 'maximum',
})


@dataclass(frozen=True)
class StagePolicy:
    """Application-owned capability limit for a single stage invocation."""
    stage: str
    allow_image: bool
    allow_commands: bool


def policy_for(operation: str) -> StagePolicy:
    if operation == 'image':
        return StagePolicy('image', allow_image=True, allow_commands=False)
    if operation in STAGE_OPERATIONS:
        return StagePolicy(operation, allow_image=False, allow_commands=False)
    raise ValueError(f'未知阶段：{operation}')


@dataclass(frozen=True)
class ExecutionLimits:
    timeout_seconds: int = 300
    max_text_chars: int = 128000
    max_blank_run: int = 4096


def limits_for(operation: str) -> ExecutionLimits:
    return ExecutionLimits(timeout_seconds=_TIMEOUTS.get(operation, 300))


class ExecutionError(RuntimeError):
    def __init__(
        self, message: str, category: str = 'execution', uncertain: bool = False, delivered: bool | None = None,
        thread_id: str = '', turn_id: str = '', enforcement: str = '', blocked_tool: str = '',
        blocked_summary: str = '', image_attempts: int = 0, image_pending: bool = False,
    ):
        super().__init__(message)
        self.category, self.uncertain, self.delivered = category, uncertain, delivered
        self.thread_id, self.turn_id, self.enforcement = thread_id, turn_id, enforcement
        self.blocked_tool, self.blocked_summary = blocked_tool, blocked_summary
        self.image_attempts, self.image_pending = image_attempts, image_pending


class OutputGuard:
    """Bound streamed text length and consecutive whitespace runs."""
    def __init__(self, limits: ExecutionLimits):
        self.limits = limits
        self.chars = 0
        self.blanks = 0

    def accept(self, delta: str) -> None:
        self.chars += len(delta)
        for char in delta:
            self.blanks = self.blanks + 1 if char.isspace() else 0
            if self.blanks >= self.limits.max_blank_run:
                raise ExecutionError('后台持续返回空白，已停止本次调用；已有内容保留，没有自动重试。', 'output_stalled')
        if self.chars > self.limits.max_text_chars:
            raise ExecutionError('后台返回内容超过本轮上限，已停止；已有内容保留，没有自动重试。', 'output_limit')


@dataclass(frozen=True)
class ExecutionRequest:
    task_id: str
    operation: str
    prompt: str
    instructions: str
    work_dir: Path
    output_schema: dict | None = None
    images: tuple[Path, ...] = ()
    model: str | None = None
    reasoning_effort: str | None = None
    stage_policy: StagePolicy | None = None
    limits: ExecutionLimits | None = None


@dataclass
class ExecutionResult:
    text: str = ''
    artifacts: list[Path] = field(default_factory=list)
    capabilities: set[str] = field(default_factory=set)
    enforcement: str = ''
    thread_id: str = ''
    turn_id: str = ''
    image_attempts: int = 0
    image_pending: bool = False


@runtime_checkable
class ExecutionBackend(Protocol):
    def probe(self) -> dict: ...
    def start(self, request: ExecutionRequest, on_event: Callable[[dict], None]) -> ExecutionResult: ...
    def respond(self, task_id: str, request_id: str, answer: dict) -> None: ...
    def cancel(self, task_id: str) -> None: ...


class BackendRegistry:
    """Thin adapter registry for future execution backends."""
    def __init__(self) -> None:
        self._factories: dict[str, Callable[..., ExecutionBackend]] = {}

    def register(self, name: str, factory: Callable[..., ExecutionBackend]) -> None:
        if not isinstance(name, str) or not name.strip():
            raise ValueError('后台名称不能为空。')
        if not callable(factory):
            raise TypeError('后台工厂必须是可调用对象。')
        self._factories[name] = factory

    def create(self, name: str = 'codex', **kwargs) -> ExecutionBackend:
        if name not in self._factories:
            raise ValueError(f'未注册的执行后台：{name}')
        return self._factories[name](**kwargs)

    def names(self) -> tuple[str, ...]:
        return tuple(self._factories)


def answer_error(interaction: dict, answer: dict) -> str | None:
    """Return a plain Chinese error when an answer is invalid, or None if valid."""
    if not isinstance(interaction, dict) or not isinstance(answer, dict):
        return '无法处理这个请求。'
    kind, decision = interaction.get('kind'), answer.get('decision')
    if kind == 'question' and decision is None and isinstance(answer.get('text'), str):
        decision = 'accept'
    if kind == 'approval':
        return None if decision in ('accept', 'decline') else '请明确选择允许或拒绝，不能默认批准。'
    if kind != 'question':
        return '无法处理这个请求。'
    if decision == 'decline':
        return None
    if decision != 'accept':
        return '请提交回答，或选择停止并保留。'
    questions = interaction.get('questions') or []
    if not isinstance(questions, list) or not questions:
        return '没有可回答的问题。'
    answers = answer.get('answers') if isinstance(answer.get('answers'), dict) else {}
    text = answer.get('text')
    if len(questions) > 1 and isinstance(text, str) and text.strip() and not answers:
        return '请分别回答每个问题。'
    for question in questions:
        if not isinstance(question, dict) or not question.get('id'):
            return '问题不完整，无法提交。'
        value = answers.get(question['id'])
        if value is None and len(questions) == 1 and isinstance(text, str):
            value = text
        if not isinstance(value, str) or not value.strip():
            return '请完整回答后再提交。'
    return None


def _reject_constant(_value: str) -> None:
    raise ValueError('non-finite number')


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


_TYPE_CHECKS: dict[str, Callable[[object], bool]] = {
    'object': lambda x: isinstance(x, dict),
    'array': lambda x: isinstance(x, list),
    'string': lambda x: isinstance(x, str),
    'integer': lambda x: type(x) is int,
    'number': lambda x: type(x) in (int, float) and math.isfinite(x),
    'boolean': lambda x: type(x) is bool,
    'null': lambda x: x is None,
}


def _check_schema(item: object, rule: object) -> bool:
    if not isinstance(rule, dict) or (set(rule) - _SCHEMA_KEYWORDS):
        return False
    if 'anyOf' in rule:
        opts = rule['anyOf']
        if not isinstance(opts, list) or not any(_check_schema(item, opt) for opt in opts):
            return False
    kind = rule.get('type')
    if kind is not None and (kind not in _TYPE_CHECKS or not _TYPE_CHECKS[kind](item)):
        return False
    if 'enum' in rule:
        allowed = rule['enum']
        if not isinstance(allowed, list) or not any(type(item) is type(v) and item == v for v in allowed):
            return False
    if isinstance(item, dict):
        props, req = rule.get('properties', {}), rule.get('required', [])
        if not isinstance(props, dict) or not isinstance(req, list) or any(k not in item for k in req):
            return False
        extra_rule, extras = rule.get('additionalProperties'), set(item) - set(props)
        if extra_rule is False and extras:
            return False
        if isinstance(extra_rule, dict) and not all(_check_schema(item[k], extra_rule) for k in extras):
            return False
        if extra_rule is not None and not isinstance(extra_rule, (bool, dict)):
            return False
        return all(_check_schema(val, props[k]) for k, val in item.items() if k in props)
    if isinstance(item, list):
        item_rule = rule.get('items', {})
        return (
            rule.get('minItems', 0) <= len(item) <= rule.get('maxItems', float('inf'))
            and isinstance(item_rule, dict) and all(_check_schema(el, item_rule) for el in item)
        )
    if isinstance(item, str):
        return rule.get('minLength', 0) <= len(item) <= rule.get('maxLength', float('inf'))
    if type(item) in (int, float):
        return rule.get('minimum', -float('inf')) <= item <= rule.get('maximum', float('inf'))
    return True


def validate_json_output(text: str, schema: dict | None):
    """Strictly validate bounded JSON-schema output; unknown keywords fail closed."""
    if schema is None:
        return text
    try:
        value = json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_no_duplicate_keys)
    except (ValueError, TypeError) as exc:
        raise ExecutionError('后台返回的 JSON 不合法；候选已保留，请核对后重试。', 'invalid_output') from exc
    if not _check_schema(value, schema):
        raise ExecutionError('后台结果缺字段或不符合结构；候选已保留，没有补造内容。', 'invalid_output')
    return value
