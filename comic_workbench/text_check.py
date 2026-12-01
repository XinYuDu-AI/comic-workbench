"""Blind text verification, programmatic manuscript diff, and visual review."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from difflib import SequenceMatcher
from typing import Any

from .backend import ExecutionError, validate_json_output

POLICIES = {'prose': 'prose_layout_breaks', 'screen': 'exact', 'code': 'exact', 'data': 'exact'}
STATUS_WORDS = ('已确认', '待确认', '建议')
_VALID_DECISIONS = frozenset({'pass', 'differ', 'uncertain', 'invalid'})
_SCREEN_REGIONS = frozenset({'screen', 'interface', 'diagram'})
_DECORATIVE_REGIONS = frozenset({'screen', 'interface', 'diagram', 'unknown'})
_PROSE_WRAP_REGIONS = frozenset({'title', 'subtitle', 'footer', 'dialogue'})
_ALL_REGIONS = ['title', 'subtitle', 'footer', 'page_mark', 'dialogue', 'screen', 'interface', 'diagram', 'unknown']
_ISSUE_FIELDS = ('id', 'requirement', 'location', 'observed', 'expected', 'instruction')
_STATIC_LOCATIONS = {'title': '主标题', 'subtitle': '副标题', 'footer': '页脚', 'page_mark': '页码'}
_PANEL_SOURCE_RE = re.compile(r'\Apanel_(\d+)(?:\.([a-z0-9_.-]+))?\Z')
_DIALOGUE_PART_RE = re.compile(r'\Adialogue_(\d+)\Z')
_QUOTE_PAIRS: tuple[tuple[str, str], ...] = (
    ('「', '」'), ('『', '』'), ('“', '”'), ('‘', '’'), ('"', '"'), ("'", "'"),
)
_OPEN_QUOTES = '「『“‘"\''
_SPEAKER_PREFIX_RE = re.compile(r'\A([^\s:：，。？！、；（）()\[\]【】「」『』“”"\'<>]{1,12})[:：]\s*(.+)\Z', re.DOTALL)
_BLIND_PROMPT = (
    '列出这张图里实际能看到的文字块，按阅读顺序编号。同一卡片、气泡或标签里的视觉换行留在同一 text，用换行分隔，不把相邻独立卡片合为一个块。object_id 标记实际同一个物理对象；不同卡片或气泡必须不同，无法确认留空。能看出是谁说的，就把名字写在 speaker；看不出留空字符串。'
    '清晰可辨的正常中文字体与常见中文标点（，。？！：）应标为 readable；仅当字迹模糊、残缺、被遮挡截断，或竖线/特殊符号在外观上确实无法区分全半角时才标为 uncertain，不要凭记忆猜字。'
    'panel 填实际所在的格序号（1 到 12），页眉页脚或无法定位填 0；region 填实际区域，不能确认填 unknown。不要给转录内容额外加引号，只有画面实际出现引号才记录。不要补写、不要翻译、不要绘图或排版。'
)
_BLIND_INSTRUCTIONS = '只转录图片中实际可见的文字。不要使用记忆、其他文件或你认为应该出现的文案，只返回 JSON。'
_STR: dict[str, Any] = {'type': 'string'}


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {'type': 'object', 'properties': props, 'required': list(props), 'additionalProperties': False}


def _enum(values: list[str]) -> dict[str, Any]:
    return {'type': 'string', 'enum': values}


BLIND_READ_SCHEMA: dict[str, Any] = _obj({
    'blocks': {'type': 'array', 'maxItems': 80, 'items': _obj({
        'id': _STR, 'text': _STR, 'order': {'type': 'integer'}, 'readable': _enum(['readable', 'uncertain']),
        'speaker': _STR, 'object_id': _STR,
        'panel': {'type': 'integer', 'minimum': 0, 'maximum': 12}, 'region': _enum(_ALL_REGIONS),
    })},
})

REVIEW_CRITERIA: dict[str, str] = {
    'copy': '准确文案：标题、对白、界面文字、代码和数据完整、清晰、准确。说明实际看到的内容。',
    'meaning': '事实与叙事：动作、发言归属、对白阅读顺序和机制符合分镜与事实边界；核查物理常识、器物结构透视（双屏/顶盖反面显示、接口错插掌托前缘、手指器物穿模）与跨格服饰道具的场景合理性（如深夜在家不背通勤双肩包）。',
    'reference': '人物与美术：有参考图时对照实际系列参考和角色设定（不继承参考中的旧剧情）；未附参考图时仅对照分镜角色与场景设定，不得仅因缺少参考图判为 uncertain。',
    'composition': '画面可读：文字与环境融合，气泡、界面、人物和关键手势没有不当遮挡。',
    'intent': '本篇要求与修订意图：满足明确要求；若有修改前图片，检查是否产生非目标改动。',
}

REVIEW_SCHEMA: dict[str, Any] = _obj({
    'summary': _STR,
    'checks': {'type': 'array', 'items': _obj({'requirement': _enum(list(REVIEW_CRITERIA)), 'status': _enum(['pass', 'change', 'uncertain']), 'evidence': _STR})},
    'issues': {'type': 'array', 'maxItems': 32, 'items': _obj({'id': _STR, 'requirement': _enum(list(REVIEW_CRITERIA)), 'location': _STR, 'observed': _STR, 'expected': _STR, 'instruction': _STR})},
    'previous_issues': {'type': 'array', 'maxItems': 32, 'items': _obj({'id': _STR, 'status': _enum(['resolved', 'remaining', 'uncertain']), 'evidence': _STR})},
})


def blind_read_request() -> tuple[str, str]:
    """Return image-only read prompt and instructions; never includes manuscript copy."""
    return _BLIND_PROMPT, _BLIND_INSTRUCTIONS


def parse_blind_read(raw: str) -> list[dict[str, Any]] | None:
    """Strictly parse and validate blind-read JSON; fail closed to None on any error."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = validate_json_output(raw, {'type': 'object'})
        if isinstance(parsed.get('blocks'), list):
            for block in parsed['blocks']:
                if isinstance(block, dict):
                    for key, default in (('panel', 0), ('region', 'unknown'), ('object_id', ''), ('speaker', '')):
                        block.setdefault(key, default)
        value = validate_json_output(json.dumps(parsed, ensure_ascii=False, allow_nan=False), BLIND_READ_SCHEMA)
    except (ValueError, TypeError, ExecutionError):
        return None
    blocks = value.get('blocks') if isinstance(value, dict) else None
    return blocks if isinstance(blocks, list) else None


def human_location(source: str) -> str:
    """Translate internal requirement source keys into plain Chinese location labels."""
    raw = (source or '').strip()
    if not raw:
        return ''
    if raw in _STATIC_LOCATIONS:
        return _STATIC_LOCATIONS[raw]
    m = _PANEL_SOURCE_RE.fullmatch(raw)
    if not m:
        return raw
    pnum, part = m.group(1), m.group(2) or ''
    if not part:
        return f'第 {pnum} 格'
    if dm := _DIALOGUE_PART_RE.fullmatch(part):
        return f'第 {pnum} 格 · 对白 {dm.group(1)}'
    if part == 'screen_text' or part.startswith('screen_text.'):
        return f'第 {pnum} 格 · 屏幕文字'
    if part == 'interface_label':
        return f'第 {pnum} 格 · 界面标签'
    if part == 'diagram' or part.startswith('diagram_'):
        return f'第 {pnum} 格 · 示意图'
    return f'第 {pnum} 格 · {part}'


def _normalize(kind: str, text: str) -> str:
    return text.replace('\r\n', '\n').replace('\r', '\n').replace('\n', '') if kind == 'prose' else text


def _valid_block(block: Any) -> bool:
    return isinstance(block, dict) and block.get('readable') in ('readable', 'uncertain') and isinstance(block.get('text'), str)


def _strip_outer_quotes(text: str) -> str:
    s = text.strip()
    while len(s) >= 2:
        stripped = False
        for lo, hi in _QUOTE_PAIRS:
            if s[0] != lo or s[-1] != hi:
                continue
            if lo == hi:
                if lo in s[1:-1]:
                    continue
            else:
                depth = 0
                closes_early = False
                for idx, ch in enumerate(s):
                    if ch == lo:
                        depth += 1
                    elif ch == hi:
                        depth -= 1
                        if depth == 0 and idx < len(s) - 1:
                            closes_early = True
                            break
                if closes_early or depth != 0:
                    continue
            inner = s[1:-1].strip()
            if not inner:
                break
            s = inner
            stripped = True
            break
        if not stripped:
            break
    return s


def _strip_dialogue_wrapper(text: str, expected_speaker: str = '') -> tuple[str, str]:
    """Strip optional outer quotes and leading speaker prefix from dialogue text.

    Returns (inner_text, detected_inline_speaker).
    """
    s = _strip_outer_quotes(text)
    exp_spk = (expected_speaker or '').strip()
    if exp_spk and s.startswith(exp_spk):
        rest = s[len(exp_spk):]
        if rest and rest[0] in (':', '：'):
            body = rest[1:].lstrip()
            if inner := _strip_outer_quotes(body):
                return inner, exp_spk
    if exp_spk:
        m = _SPEAKER_PREFIX_RE.fullmatch(s)
        if m:
            prefix, body = m.group(1), m.group(2)
            if any(ch.isalpha() for ch in prefix) and not body.startswith('//') and (inner := _strip_outer_quotes(body)):
                return inner, prefix
    return s, ''


def _matches_dialogue_text(norm_text: str, expected: str, expected_speaker: str) -> tuple[bool, str]:
    if norm_text == expected:
        return True, ''
    if _strip_outer_quotes(norm_text) == expected:
        return True, ''
    inner, inline_spk = _strip_dialogue_wrapper(norm_text, expected_speaker)
    if inner == expected:
        return True, inline_spk
    return False, ''


def _dialogue_partial_ok(acc_norm: str, expected: str, expected_speaker: str) -> bool:
    if expected.startswith(acc_norm):
        return True
    s = acc_norm.lstrip()
    s_no_q = s.lstrip(_OPEN_QUOTES).lstrip()
    if expected.startswith(s_no_q):
        return True
    exp_spk = (expected_speaker or '').strip()
    if exp_spk:
        if exp_spk.startswith(s_no_q) or s_no_q in (exp_spk + ':', exp_spk + '：'):
            return True
        for cand in (s, s_no_q):
            if cand.startswith(exp_spk):
                rest = cand[len(exp_spk):]
                if rest and rest[0] in (':', '：'):
                    body = rest[1:].lstrip().lstrip(_OPEN_QUOTES).lstrip()
                    if expected.startswith(body):
                        return True
            m = _SPEAKER_PREFIX_RE.fullmatch(cand)
            if m and any(ch.isalpha() for ch in m.group(1)) and not m.group(2).startswith('//'):
                body = m.group(2).lstrip().lstrip(_OPEN_QUOTES).lstrip()
                if expected.startswith(body):
                    return True
    return False


def _matches_any_prose(text: str, prose_reqs: list[dict[str, Any]], prose_texts: set[str]) -> bool:
    norm = _normalize('prose', text)
    if norm in prose_texts or _strip_outer_quotes(norm) in prose_texts:
        return True
    for req in prose_reqs:
        if req.get('role') == 'dialogue' and _matches_dialogue_text(norm, _normalize('prose', req['text']), req.get('speaker') or '')[0]:
            return True
    return False


def _is_decorative_symbol(blk: dict[str, Any]) -> bool:
    if (blk.get('region') or 'unknown') not in _DECORATIVE_REGIONS:
        return False
    s = (blk.get('text') or '').strip()
    return 1 <= len(s) <= 2 and not any(ch.isalnum() for ch in s)


def _issue(
    ident: str,
    location: str,
    observed: str,
    expected: str,
    *,
    kind: str = 'difference',
    severity: str = 'major',
    certainty: str = '',
    instruction: str = '',
) -> dict[str, Any]:
    default_inst = {
        'missing': '请按原稿补全这一处漏掉的文字，确保清晰可读。',
        'extra': '请移除原稿中未出现的这处多余文字，保留画面其余部分。',
        'speaker': '请修正这一处对白的说话人归属或气泡尾巴指向，并确保气泡内只保留纯对白。',
        'status': '请按原稿准确改正这一处状态词，不要改含义。',
        'order': '请按原稿顺序调整对白的阅读先后。',
        'uncertain_text': '请目视确认这一处字迹是否清晰准确；如确实模糊或多余请修订。',
        'uncertain_match': '读出文字与原稿一致，仅字形或标点待目视确认；确认无误无需重画。',
        'decorative_symbol': '界面装饰小符号，如需去除可勾选后修订；不影响阅读时可保留。',
    }.get(kind, '按原稿改正这一处文字。不要改含义，不要删代码或数字，也不要靠缩小字体硬塞。')
    out: dict[str, Any] = {
        'id': ident,
        'requirement': 'copy',
        'kind': kind,
        'severity': severity,
        'location': human_location(location),
        'observed': observed,
        'expected': expected,
        'instruction': instruction or default_inst,
    }
    if certainty:
        out['certainty'] = certainty
    return out


def _without_status(text: str) -> str:
    for word in STATUS_WORDS:
        text = text.replace(word, '〈状态〉')
    return text


def _same_region(item: dict[str, Any], block: dict[str, Any]) -> bool:
    obs_panel, exp_panel = block.get('panel') or 0, item.get('panel') or 0
    if obs_panel and exp_panel and obs_panel != exp_panel:
        return False
    obs_region, exp_role = block.get('region') or 'unknown', item.get('role') or ''
    if not exp_role or obs_region == 'unknown' or obs_region == exp_role:
        return True
    if exp_role == 'page_mark' and obs_region in ('footer', 'page_mark') and not obs_panel:
        return True
    return obs_region in _SCREEN_REGIONS and exp_role in _SCREEN_REGIONS


def _same_object(prev: dict[str, Any], cur: dict[str, Any]) -> bool:
    if (cur.get('panel', 0) != prev.get('panel', 0) or (cur.get('speaker') or '') != (prev.get('speaker') or '')
            or (cur.get('region') or 'unknown') != (prev.get('region') or 'unknown')):
        return False
    if prev.get('_origin') == cur.get('_origin'):
        return True
    oid, p_ord, c_ord = prev.get('object_id') or '', prev.get('order'), cur.get('order')
    return bool(oid and oid == (cur.get('object_id') or '') and type(p_ord) is int and type(c_ord) is int and c_ord == p_ord + 1)


def _near_symbol(expected: str, observed: str) -> bool:
    pipe_diff = ('｜' in expected and '|' in observed) or ('|' in expected and '｜' in observed)
    return pipe_diff and expected.replace('｜', '|').replace(' ', '') == observed.replace('｜', '|').replace(' ', '')


def _fuzzy_score(item: dict[str, Any], blk: dict[str, Any]) -> float:
    kind = item.get('kind') or 'prose'
    exp_raw, obs_raw = item['text'], blk['text']
    best = SequenceMatcher(None, exp_raw, obs_raw).ratio()
    exp_norm, obs_norm = _normalize(kind, exp_raw), _normalize(kind, obs_raw)
    if exp_norm != exp_raw or obs_norm != obs_raw:
        best = max(best, SequenceMatcher(None, exp_norm, obs_norm).ratio())
    if _near_symbol(exp_norm, obs_norm):
        best = max(best, 0.9)
    if item.get('role') == 'dialogue':
        q_stripped = _strip_outer_quotes(obs_norm)
        best = max(best, SequenceMatcher(None, exp_norm, q_stripped).ratio())
        inner, _ = _strip_dialogue_wrapper(obs_norm, item.get('speaker') or '')
        best = max(best, SequenceMatcher(None, exp_norm, inner).ratio())
    return best


def _expand_and_merge(requirements: list[dict[str, Any]], observations: list[Any]) -> tuple[list[dict[str, Any]], list[Any]]:
    reqs: list[dict[str, Any]] = []
    for item in requirements:
        if isinstance(item, dict) and item.get('kind') == 'screen' and isinstance(item.get('text'), str) and '\n' in item['text']:
            reqs.extend({**item, 'id': f"{item['id']}.row{n}", 'text': ln} for n, ln in enumerate(item['text'].splitlines(), 1) if ln.strip())
        else:
            reqs.append(item)
    code_texts = {x['text'] for x in reqs if isinstance(x, dict) and x.get('kind') == 'code' and isinstance(x.get('text'), str)}
    prose_reqs = [x for x in reqs if isinstance(x, dict) and x.get('kind') == 'prose' and isinstance(x.get('text'), str)]
    prose_texts = {_normalize('prose', x['text']) for x in prose_reqs}
    all_req_texts = {_normalize(x.get('kind') or 'prose', x['text']) for x in reqs if isinstance(x, dict) and isinstance(x.get('text'), str)}
    obs: list[Any] = []
    for origin, block in enumerate(observations):
        if not isinstance(block, dict):
            obs.append(block)
            continue
        tagged, text = {**block, '_origin': origin}, block.get('text')
        should_split = isinstance(text, str) and '\n' in text and text not in code_texts and not _matches_any_prose(text, prose_reqs, prose_texts)
        if should_split and (block.get('region') or 'unknown') in _PROSE_WRAP_REGIONS:
            lines = [ln for ln in text.splitlines() if ln.strip()]
            should_split = len(lines) >= 2 and all(ln in all_req_texts or _matches_any_prose(ln, prose_reqs, prose_texts) for ln in lines)
        if should_split:
            obs.extend({**tagged, 'id': f"{tagged.get('id', '')}:{n}", 'text': ln} for n, ln in enumerate(text.splitlines()) if ln.strip())
        else:
            obs.append(tagged)
    for item in reqs:
        if not isinstance(item, dict) or item.get('kind') not in ('prose', 'screen') or not isinstance(item.get('text'), str):
            continue
        expected = _normalize('prose', item['text'])
        is_dlg, exp_spk = item.get('role') == 'dialogue', item.get('speaker') or ''
        start = 0
        while start < len(obs):
            first = obs[start]
            if not _valid_block(first) or not _same_region(item, first):
                start += 1
                continue
            acc = first['text']
            for end in range(start + 1, min(len(obs), start + 12)):
                blk = obs[end]
                if not _valid_block(blk) or not _same_object(obs[end - 1], blk):
                    break
                acc += blk['text']
                acc_norm = _normalize('prose', acc)
                exact = _matches_dialogue_text(acc_norm, expected, exp_spk)[0] if is_dlg else (acc_norm == expected)
                if exact:
                    span = obs[start:end + 1]
                    merged_readable = 'uncertain' if any(x.get('readable') == 'uncertain' for x in span) else 'readable'
                    obs[start:end + 1] = [{**first, 'text': acc, 'readable': merged_readable, 'joined_observations': [x.get('id') for x in span]}]
                    break
                partial_ok = _dialogue_partial_ok(acc_norm, expected, exp_spk) if is_dlg else expected.startswith(acc_norm)
                if not partial_ok:
                    break
            start += 1
    # Merge remaining consecutive blocks of the exact same physical dialogue bubble (matching non-empty object_id)
    idx = 0
    while idx < len(obs):
        first = obs[idx]
        if (not _valid_block(first) or first.get('region') != 'dialogue'
                or not (first.get('object_id') or '')
                or _matches_any_prose(first['text'], prose_reqs, prose_texts)):
            idx += 1
            continue
        end = idx
        while end + 1 < len(obs):
            nxt = obs[end + 1]
            if (not _valid_block(nxt) or not _same_object(obs[end], nxt)
                    or _matches_any_prose(nxt['text'], prose_reqs, prose_texts)):
                break
            end += 1
        if end > idx:
            span = obs[idx:end + 1]
            merged_readable = 'uncertain' if any(x.get('readable') == 'uncertain' for x in span) else 'readable'
            obs[idx:end + 1] = [{
                **first, 'text': ''.join(x['text'] for x in span),
                'readable': merged_readable, 'joined_observations': [x.get('id') for x in span],
            }]
        idx += 1
    return reqs, obs


def compare_page_text(requirements: list[dict[str, Any]], observations: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Compare blind-read observations against manuscript requirements deterministically."""
    if not isinstance(observations, list) or not isinstance(requirements, list):
        msg = '读图结果无效，不能当成没有文字错误。' if not isinstance(observations, list) else '文字要求无效，不能比对。'
        return {'decision': 'invalid', 'summary': msg, 'issues': [], 'matches': []}
    malformed = any(not isinstance(b, dict) or b.get('readable') not in ('readable', 'uncertain') or not isinstance(b.get('text'), str) for b in observations)
    reqs, obs = _expand_and_merge(requirements, observations)
    used: set[int] = set()
    issues, matches, unmatched = [], [], []
    matched_orders: list[tuple[int, str]] = []
    dialogue_rows: list[tuple[tuple[int, int], int]] = []
    for item in reqs:
        if not isinstance(item, dict) or not str(item.get('text') or '').strip():
            continue
        kind = item.get('kind')
        if kind not in POLICIES:
            return {'decision': 'invalid', 'summary': '文字要求无效，不能比对。', 'issues': [], 'matches': []}
        expected, speaker, is_dlg = _normalize(kind, item['text']), (item.get('speaker') or '').strip(), item.get('role') == 'dialogue'
        found: dict[str, int | None] = {'readable': None, 'uncertain': None}
        speaker_hit: dict[str, tuple[int, str] | None] = {'readable': None, 'uncertain': None}
        status_hit: dict[str, int | None] = {'readable': None, 'uncertain': None}
        for tier in ('readable', 'uncertain'):
            for idx, blk in enumerate(obs):
                if idx in used or not _valid_block(blk) or blk.get('readable') != tier or not _same_region(item, blk):
                    continue
                observed = _normalize(kind, blk['text'])
                if is_dlg:
                    matched, inline_spk = _matches_dialogue_text(observed, expected, speaker)
                else:
                    matched, inline_spk = (observed == expected), ''
                if matched:
                    blk_spk = (blk.get('speaker') or '').strip()
                    wrong_spk = (inline_spk if (speaker and inline_spk and inline_spk != speaker) else
                                 blk_spk if (speaker and blk_spk and blk_spk != speaker) else '')
                    if wrong_spk:
                        if speaker_hit[tier] is None:
                            speaker_hit[tier] = (idx, wrong_spk)
                        continue
                    found[tier] = idx
                    break
                if status_hit[tier] is None:
                    cmp_text = _strip_dialogue_wrapper(observed, speaker)[0] if is_dlg else observed
                    if (_without_status(observed) == _without_status(expected)
                            or (is_dlg and _without_status(cmp_text) == _without_status(expected))):
                        status_hit[tier] = idx
            if found['readable'] is not None:
                break
        if found['readable'] is not None:
            idx = found['readable']
            used.add(idx)
            blk = obs[idx]
            matches.append({'requirement': item['id'], 'observation': blk.get('id'), 'text': blk['text']})
            if type(blk.get('order')) is int:
                if item.get('source'):
                    matched_orders.append((blk['order'], item['source']))
                if is_dlg:
                    dialogue_rows.append(((item.get('panel') or 0, item.get('line') or 0), blk['order']))
        elif found['uncertain'] is not None:
            idx = found['uncertain']
            used.add(idx)
            blk = obs[idx]
            matches.append({'requirement': item['id'], 'observation': blk.get('id'), 'text': blk['text'], 'certainty': 'uncertain'})
            if type(blk.get('order')) is int:
                if item.get('source'):
                    matched_orders.append((blk['order'], item['source']))
                if is_dlg:
                    dialogue_rows.append(((item.get('panel') or 0, item.get('line') or 0), blk['order']))
            issues.append(_issue(
                'text-uncertain-match-' + item['id'], item.get('source') or item['id'],
                blk['text'], item['text'], kind='uncertain_match', severity='minor', certainty='uncertain',
            ))
        elif speaker_hit['readable'] is not None or speaker_hit['uncertain'] is not None:
            tier = 'readable' if speaker_hit['readable'] is not None else 'uncertain'
            hit = speaker_hit[tier]
            assert hit is not None
            idx, got_spk = hit
            used.add(idx)
            blk = obs[idx]
            raw_txt = blk.get('text') or ''
            stripped_q = _strip_outer_quotes(raw_txt)
            obs_disp = raw_txt if stripped_q.startswith((f'{got_spk}：', f'{got_spk}:')) else f'{got_spk or "其他人"}：{raw_txt}'
            issues.append(_issue(
                'text-speaker-' + item['id'], item.get('source') or item['id'],
                obs_disp, f'{speaker}：{item["text"]}',
                kind='speaker', severity='major', certainty='uncertain' if tier == 'uncertain' else '',
            ))
        elif status_hit['readable'] is not None or status_hit['uncertain'] is not None:
            tier = 'readable' if status_hit['readable'] is not None else 'uncertain'
            idx = status_hit[tier]
            assert idx is not None
            used.add(idx)
            issues.append(_issue(
                'text-status-' + item['id'], item.get('source') or item['id'],
                obs[idx].get('text') or '', item['text'],
                kind='status', severity='major', certainty='uncertain' if tier == 'uncertain' else '',
            ))
        else:
            unmatched.append(item)
    for item in unmatched:
        paired = False
        for tier in ('readable', 'uncertain'):
            cands = sorted(
                ((r, idx) for idx, blk in enumerate(obs)
                 if idx not in used and _valid_block(blk) and blk.get('readable') == tier and _same_region(item, blk)
                 and (r := _fuzzy_score(item, blk)) >= 0.55),
                reverse=True,
            )
            if cands:
                if len(cands) == 1 or cands[0][0] > cands[1][0]:
                    used.add(cands[0][1])
                    issues.append(_issue(
                        'text-difference-' + item['id'], item.get('source') or item['id'],
                        obs[cands[0][1]]['text'], item['text'],
                        kind='difference', severity='major', certainty='uncertain' if tier == 'uncertain' else '',
                    ))
                    paired = True
                break
        if not paired:
            issues.append(_issue(
                'text-missing-' + item['id'], item.get('source') or item['id'],
                '（画面未识别到）', item['text'], kind='missing', severity='major',
            ))
    orders = [row[1] for row in sorted(dialogue_rows, key=lambda r: r[0])]
    if len(orders) > 1 and orders != sorted(orders):
        issues.append(_issue(
            'text-order-dialogue', '对白顺序',
            '两处对白的先后与原稿不一致', '按原稿的先后保留每一句对白',
            kind='order', severity='major',
        ))
    extra_counts: dict[str, int] = {}
    for idx, blk in enumerate(obs):
        if idx in used or not isinstance(blk, dict) or not isinstance(blk.get('text'), str) or not blk['text'].strip():
            continue
        sig = hashlib.sha256(f"{blk.get('panel') or ''}:{blk['text']}".encode()).hexdigest()[:16]
        extra_counts[sig] = extra_counts.get(sig, 0) + 1
        sid = f'{sig}-{extra_counts[sig]}'
        if _is_decorative_symbol(blk):
            issues.append(_issue(
                'text-decorative-' + sid, '界面小符号', blk['text'], '',
                kind='decorative_symbol', severity='minor', certainty='uncertain',
            ))
        elif blk.get('readable') == 'uncertain':
            issues.append(_issue(
                'text-uncertain-' + sid, '画面中字迹不清的文字', blk['text'], '',
                kind='uncertain_text', severity='major', certainty='uncertain',
            ))
        else:
            nearest = min(matched_orders, key=lambda p: abs(p[0] - blk['order']))[1] if type(blk.get('order')) is int and matched_orders else ''
            loc = human_location(nearest) if nearest else '画面中多出的文字'
            issues.append(_issue(
                'text-extra-' + sid, loc, blk['text'], '',
                kind='extra', severity='major',
            ))
    for issue in issues:
        if _near_symbol(issue.get('expected', ''), issue.get('observed', '')):
            issue['certainty'], issue['instruction'] = 'uncertain', '先复看同一图片的这处符号，保留精确差异；不能仅凭一次转录差异重画。'
    confirmed_major = [i for i in issues if i.get('severity') != 'minor' and i.get('certainty') != 'uncertain']
    major_issues = [i for i in issues if i.get('severity') != 'minor']
    minor_issues = [i for i in issues if i.get('severity') == 'minor']
    has_blank_uncertain = any(
        isinstance(b, dict) and b.get('readable') == 'uncertain' and isinstance(b.get('text'), str) and not b['text'].strip()
        for b in observations
    )
    uncertain = any(isinstance(b, dict) and b.get('readable') == 'uncertain' for b in observations) or any(i.get('certainty') == 'uncertain' for i in issues)
    if malformed:
        decision, summary = 'invalid', '读图结果缺字段，不能当成空白或通过。'
    elif confirmed_major:
        decision = 'differ'
        summary = (
            f'发现 {len(confirmed_major)} 处疑似文字差异（另有 {len(minor_issues)} 处轻微提示建议目视确认）。'
            if minor_issues else '文字与原稿不一致，需要按差异修订。'
        )
    elif uncertain:
        decision = 'uncertain'
        summary = (
            f'核心文案已对齐，有 {len(minor_issues)} 处轻微提示建议目视确认。'
            if minor_issues and not major_issues and not has_blank_uncertain else '有文字未能确认，建议目视核对后再采纳。'
        )
    elif issues:
        decision, summary = 'differ', '文字与原稿不一致，需要按差异修订。'
    else:
        decision, summary = 'pass', '独立读到的文字与原稿一致。'
    return {'decision': decision, 'summary': summary, 'issues': issues, 'matches': matches}


def text_check_binding(page_key: str, image_sha: str, manuscript_sha: str, model: str = '') -> dict[str, Any]:
    return {'contract': 1, 'page_key': page_key, 'image_sha256': image_sha, 'manuscript_sha256': manuscript_sha, 'model': model or ''}


def is_check_reusable(saved: dict[str, Any] | None, expected_binding: dict[str, Any]) -> bool:
    return (isinstance(saved, dict) and isinstance(expected_binding, dict)
            and saved.get('binding') == expected_binding and saved.get('decision') in _VALID_DECISIONS
            and isinstance(saved.get('observations'), list))


def _nonempty(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip()) and len(val) <= 16000


def _req(cond: bool, msg: str) -> None:
    if not cond:
        raise ValueError(msg)


def _validate_review(raw: Any, revision: dict[str, Any] | None) -> tuple[str, str]:
    _req(isinstance(raw, dict) and set(raw) == {'summary', 'checks', 'issues', 'previous_issues'} and _nonempty(raw['summary']), '检查结果缺少完整评估，候选保留。')
    checks, issues, prev = raw['checks'], raw['issues'], raw['previous_issues']
    _req(isinstance(checks, list) and len(checks) == len(REVIEW_CRITERIA), '检查没有覆盖全部创作要求，候选保留。')
    statuses, evidence_for = {}, {}
    for item in checks:
        _req(isinstance(item, dict) and set(item) == {'requirement', 'status', 'evidence'}
             and item['requirement'] in REVIEW_CRITERIA and item['requirement'] not in statuses
             and item['status'] in ('pass', 'change', 'uncertain') and _nonempty(item['evidence']), '检查项目重复、缺少证据或结果无效，候选保留。')
        statuses[item['requirement']], evidence_for[item['requirement']] = item['status'], item['evidence']
    _req(isinstance(issues, list) and len(issues) <= 32, '检查问题记录无效，候选保留。')
    ids, changed = set(), set()
    for item in issues:
        _req(isinstance(item, dict) and set(item) == set(_ISSUE_FIELDS) and all(_nonempty(v) for v in item.values())
             and len(item['id']) <= 100 and item['id'] not in ids and statuses.get(item['requirement']) == 'change', '检查问题缺少具体差异或与评估冲突，候选保留。')
        ids.add(item['id'])
        changed.add(item['requirement'])
    uncovered = {k for k, v in statuses.items() if v == 'change'} - changed
    _req(not any(not any(ident in evidence_for.get(k, '') for ident in ids) for k in uncovered), '检查要求修改却没有给出具体问题，候选保留。')
    prior_ids = {i['id'] for i in (revision.get('issues') if isinstance(revision, dict) and isinstance(revision.get('issues'), list) else []) if isinstance(i, dict) and isinstance(i.get('id'), str) and i['id']}
    _req(isinstance(prev, list) and len(prev) == len(prior_ids), '修订后没有逐项核对原问题，候选保留。')
    outcomes: dict[str, str] = {}
    for item in prev:
        _req(isinstance(item, dict) and set(item) == {'id', 'status', 'evidence'} and isinstance(item['id'], str) and item['id'] in prior_ids
             and item['id'] not in outcomes and item['status'] in ('resolved', 'remaining', 'uncertain') and _nonempty(item['evidence']), '原问题的复查记录无效，候选保留。')
        outcomes[item['id']] = item['status']
    _req(not any((st == 'remaining' and i not in ids) or (st == 'resolved' and i in ids) for i, st in outcomes.items()), '原问题的复查结论相互冲突，候选保留。')
    uncertain = 'uncertain' in statuses.values() or 'uncertain' in outcomes.values()
    decision = 'uncertain' if uncertain else ('revise' if issues else 'pass')
    stop = ''
    if prior_ids and decision != 'uncertain':
        stop = ('修订引入了新问题，已停止自动修改，前后候选均保留。' if ids - prior_ids else
                '本次修订没有解决原问题，已停止自动修改，前后候选均保留。' if issues and 'resolved' not in outcomes.values() else '')
    return ('stopped' if stop else decision), stop


def evaluate_visual_review(raw: dict[str, Any], binding: dict[str, Any], revision: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate 5-dimension visual review coverage and derive decision; salvage issues on format error."""
    data = copy.deepcopy(raw) if isinstance(raw, dict) else raw
    try:
        if isinstance(data, dict) and isinstance(revision, dict) and isinstance(data.get('issues'), list):
            old = [i for i in (revision.get('issues') if isinstance(revision.get('issues'), list) else []) if isinstance(i, dict)]
            aliases: dict[str, str] = {}
            for issue in data['issues']:
                if (isinstance(issue, dict) and isinstance(old_id := issue.get('id'), str)
                        and len(same := [p for p in old if all(issue.get(k) == p.get(k) for k in ('requirement', 'observed', 'expected'))]) == 1
                        and isinstance(same[0].get('id'), str)):
                    aliases[old_id] = issue['id'] = same[0]['id']
            if isinstance(data.get('previous_issues'), list):
                for out in data['previous_issues']:
                    if isinstance(out, dict) and isinstance(oid := out.get('id'), str) and oid in aliases:
                        out['id'] = aliases[oid]
        decision, stop = _validate_review(data, revision)
    except (ValueError, TypeError, KeyError) as exc:
        salvaged = [{k: i[k] for k in _ISSUE_FIELDS} for i in (data.get('issues') if isinstance(data, dict) and isinstance(data.get('issues'), list) else [])
                    if isinstance(i, dict) and all(_nonempty(i.get(k)) for k in _ISSUE_FIELDS) and i['requirement'] in REVIEW_CRITERIA and len(i['id']) <= 100]
        summary = data['summary'] if isinstance(data, dict) and _nonempty(data.get('summary')) else str(exc)
        return {'binding': copy.deepcopy(binding), 'summary': summary, 'checks': [], 'issues': salvaged,
                'previous_issues': [], 'decision': 'format', 'stop_reason': str(exc), 'format_errors': [str(exc)]}
    return {'binding': copy.deepcopy(binding), 'summary': data['summary'], 'checks': data['checks'], 'issues': data['issues'],
            'previous_issues': data['previous_issues'], 'decision': decision, 'stop_reason': stop, 'format_errors': []}
