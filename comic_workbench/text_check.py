"""Blind text verification, programmatic manuscript diff, and visual review."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from difflib import SequenceMatcher
from itertools import pairwise
from typing import Any

from .backend import ExecutionError, validate_json_output

POLICIES = {'prose': 'prose_layout_breaks', 'screen': 'exact', 'code': 'exact', 'data': 'exact'}
STATUS_WORDS = ('已确认', '待确认', '建议')
AUTO_REPAIR_KINDS = frozenset({'missing', 'difference', 'speaker', 'status'})
_VALID_DECISIONS = frozenset({'pass', 'differ', 'uncertain', 'invalid'})
_HEADER_REGIONS = frozenset({'title', 'subtitle'})
_SCREEN_REGIONS = frozenset({'screen', 'interface', 'diagram'})
_CAPTION_REGIONS = frozenset({'dialogue', 'screen', 'interface', 'diagram', 'footer'})
_DECORATIVE_REGIONS = frozenset({'screen', 'interface', 'diagram', 'unknown'})
_PROSE_WRAP_REGIONS = frozenset({'title', 'subtitle', 'footer', 'dialogue'})
_ALL_REGIONS = ['title', 'subtitle', 'footer', 'page_mark', 'dialogue', 'screen', 'interface', 'diagram', 'unknown']
_ISSUE_FIELDS = ('id', 'requirement', 'location', 'observed', 'expected', 'instruction')
_STATIC_LOCATIONS = {
    'title': '主标题',
    'global_subtitle': '整篇副标题',
    'subtitle': '副标题',
    'footer': '页脚',
    'page_mark': '页码',
}
_OBS_REGION_LABELS = {'dialogue': '对白', 'interface': '界面标签', 'screen': '屏幕文字', 'diagram': '示意图'}
_PANEL_SOURCE_RE = re.compile(r'\Apanel_(\d+)(?:\.([a-z0-9_.-]+))?\Z')
_DIALOGUE_PART_RE = re.compile(r'\Adialogue_(\d+)\Z')
_QUOTE_PAIRS: tuple[tuple[str, str], ...] = (
    ('「', '」'), ('『', '』'), ('“', '”'), ('‘', '’'), ('"', '"'), ("'", "'"),
)
_OPEN_QUOTES = '「『“‘"\''
_SPEAKER_PREFIX_RE = re.compile(r'\A([^\s:：，。？！、；（）()\[\]【】「」『』“”"\'<>]{1,12})[:：]\s*(.+)\Z', re.DOTALL)
_PROSE_PUNCT_TRANS = str.maketrans({
    '：': ':',
    '，': ',',
    '？': '?',
    '！': '!',
    '；': ';',
    '（': '(',
    '）': ')',
    '—': '-',
    '–': '-',
    '－': '-',
    '「': '"',
    '」': '"',
    '『': '"',
    '』': '"',
    '“': '"',
    '”': '"',
    '‘': '"',
    '’': '"',
    "'": '"',
})
_ELLIPSIS_RE = re.compile(r'…+|\.{3,}')
_CJK_OR_PUNCT_SPACE_RE = re.compile(
    r'(?<=[\u4e00-\u9fff\u3400-\u4dbf])\s+|\s+(?=[\u4e00-\u9fff\u3400-\u4dbf])|(?<=[^\w\s])\s+|\s+(?=[^\w\s])'
)
_TRAILING_PERIOD_RE = re.compile(r'(?<![。.])[。.]\Z')
_MINOR_PUNCT_INSTRUCTION = '仅标点形态或空格略有差异，核心文字一致；请目视确认，无误无需重画。'
_BLIND_PROMPT = (
    '列出这张图里实际能看到的文字块，按阅读顺序编号。同一卡片、气泡或标签里的视觉换行留在同一 text，用换行分隔，不把相邻独立卡片合为一个块。object_id 标记实际同一个物理对象；不同卡片或气泡必须不同，无法确认留空。只有画面气泡或铭牌中明确写出人名、或你能明确确认角色姓名时才填 speaker，否则留空字符串，不要自行编造「店主」「男生」等泛称。'
    '清晰可辨的正常中文字体与常见中文标点（，。？！：）应标为 readable；仅当字迹模糊、残缺、被遮挡截断，或竖线/特殊符号在外观上确实无法区分全半角时才标为 uncertain，不要凭记忆猜字。'
    'panel 填实际所在的漫画大分格序号（1 到 12，按从上到下、从左到右顺数；同一横排内表示连贯动作的子格或画中画小框若明显属于同一大格，尽量归入同一格号；页眉页脚或无法确认具体格号时填 0）；region 填实际区域，不能确认填 unknown。不要给转录内容额外加引号，只有画面实际出现引号才记录。不要补写、不要翻译、不要绘图或排版。'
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
    'meaning': '事实与叙事：动作、发言归属、对白阅读顺序和机制符合分镜与事实边界；重点核查明显破坏物理与人体解剖常识的实质问题（如断手/异常拉长手臂/手指器物穿模、双屏/顶盖反面显示、接口错插掌托前缘、明显不合场景的跨格服饰道具泄漏如深夜在家背通勤双肩包、人体与动作手归属脱节或反人体工学扭曲（如仅露边缘半个头却伸出正中完整双手、身体前倾却反手拧抓椅背、手肘手腕异常折断）、工位键鼠明显物理错位（如右手鼠标错放键盘左侧、键盘摆在显示器侧面、人贴边侧坐而屏幕正对读者）、普通显示器被压成约 2.5:1 以上畸形超宽条）；忽略不影响语义的细微瑕疵（如进度条填充比例 1%～10% 肉眼微差、非关键手部握点或角度微偏、次要装饰贴纸或缩略图标/背景小物件上的极微局部配色偏差如小贴纸爪尖色块，除非分镜或修订说明中明确强调该装饰细节），严禁为此判 change。',
    'reference': '人物与美术：有参考图时对照参考图与角色设定（不继承旧剧情）；未附参考图时仅对照分镜角色与场景设定，不得仅因缺少参考图判为 uncertain。仅对角色年龄段、成年人头身比或核心外观明显突变（如成人画成小孩、换错发型/服饰），以及未经作者要求却整页误画成真人实拍照片偏离漫画插画媒介的实质画风问题判 change，不纠结细微画风或线条抖动；忽略次要装饰贴纸、缩略图标或背景小物件上的极微局部配色偏差（如小贴纸爪尖色块），除非分镜或修订说明中明确强调该装饰细节。',
    'composition': '画面可读：文字与环境融合，气泡、界面、人物和关键手势没有不当遮挡。对普通显示器随扁格严重拉伸变形或人物贴边而屏幕正对读者的空间拼接错位判 change；严禁对次要装饰物的前后叠放或压角次序（如便签与杯垫谁压谁）、未要求精确对齐的细微背景偏移判 change。',
    'intent': '本篇要求与修订意图：仅围绕作者明确要求与明显破坏阅读/常识的实质问题判断是否达成目标；若有修改前图片，检查是否产生破坏语义或结构的非目标改动，忽略主标题或分页副标题末尾句号等轻微标点省略，不因吹毛求疵的细枝末节判 change。',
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


def _is_cjk_char(ch: str) -> bool:
    return bool(ch) and ('\u4e00' <= ch <= '\u9fff' or '\u3400' <= ch <= '\u4dbf')


def _is_ascii_tok_char(ch: str) -> bool:
    return bool(ch) and (ch.isascii() and (ch.isalnum() or ch in '_/`'))


def _is_ascii_alnum(ch: str) -> bool:
    return bool(ch) and ch.isascii() and ch.isalnum()


def _prose_wrap_equal(obs_raw: str, exp_raw: str) -> bool:
    """Allow visual line breaks in prose bubbles at CJK/ASCII boundaries to match single spaces."""
    if not isinstance(obs_raw, str) or not isinstance(exp_raw, str):
        return False
    if '\n' not in obs_raw and '\r' not in obs_raw:
        return False
    lines = [ln for ln in obs_raw.replace('\r\n', '\n').replace('\r', '\n').split('\n') if ln]
    if len(lines) < 2 or len(lines) > 20:
        return False
    target = _normalize('prose', exp_raw)
    parts: list[str] = [re.escape(lines[0])]
    for prev_ln, cur_ln in pairwise(lines):
        lc, rc = prev_ln[-1], cur_ln[0]
        if lc.isspace() or rc.isspace():
            sep = r'\s*'
        elif _is_ascii_alnum(lc) and _is_ascii_alnum(rc):
            sep = r'\s+'
        elif (_is_cjk_char(lc) and _is_ascii_tok_char(rc)) or (_is_ascii_tok_char(lc) and _is_cjk_char(rc)):
            sep = r'\s?'
        else:
            sep = ''
        parts.append(sep)
        parts.append(re.escape(cur_ln))
    return re.fullmatch(''.join(parts), target) is not None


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


def _matches_dialogue_text(norm_text: str, expected: str, expected_speaker: str, raw_text: str = '') -> tuple[bool, str]:
    if norm_text == expected:
        return True, ''
    if raw_text and _prose_wrap_equal(raw_text, expected):
        return True, ''
    if _strip_outer_quotes(norm_text) == expected:
        return True, ''
    inner, inline_spk = _strip_dialogue_wrapper(norm_text, expected_speaker)
    if inner == expected:
        return True, inline_spk
    if raw_text and ('\n' in raw_text or '\r' in raw_text):
        raw_inner, raw_spk = _strip_dialogue_wrapper(raw_text.replace('\r\n', '\n').replace('\r', '\n'), expected_speaker)
        if _prose_wrap_equal(raw_inner, expected):
            return True, raw_spk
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
        exp_norm = _normalize('prose', req['text'])
        if req.get('role') == 'dialogue':
            if _matches_dialogue_text(norm, exp_norm, req.get('speaker') or '', raw_text=text)[0]:
                return True
        elif _prose_wrap_equal(text, exp_norm):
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
        'panel_mismatch': '请确认这一处文字所在的分格位置；画面已有该文字，如分格放错请移回原稿对应格。',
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


def _obs_location(blk: dict[str, Any]) -> str:
    pnum = blk.get('panel') or 0
    if pnum <= 0:
        return ''
    label = _OBS_REGION_LABELS.get(blk.get('region') or '')
    return f'第 {pnum} 格 · {label}' if label else f'第 {pnum} 格'


def _same_region_ignore_panel(item: dict[str, Any], block: dict[str, Any]) -> bool:
    obs_region, exp_role = block.get('region') or 'unknown', item.get('role') or ''
    if not exp_role or obs_region == 'unknown' or obs_region == exp_role:
        return True
    if exp_role in ('title', 'subtitle') and obs_region in ('title', 'subtitle') and not (block.get('panel') or 0) and not (item.get('panel') or 0):
        return True
    if exp_role == 'page_mark' and obs_region in ('footer', 'page_mark') and not (block.get('panel') or 0):
        return True
    if exp_role == 'dialogue' and not (item.get('speaker') or '').strip() and obs_region in _CAPTION_REGIONS:
        return True
    return obs_region in _SCREEN_REGIONS and exp_role in _SCREEN_REGIONS


def _same_region(item: dict[str, Any], block: dict[str, Any]) -> bool:
    obs_panel, exp_panel = block.get('panel') or 0, item.get('panel') or 0
    if obs_panel and exp_panel and obs_panel != exp_panel:
        return False
    return _same_region_ignore_panel(item, block)


def _same_object(prev: dict[str, Any], cur: dict[str, Any]) -> bool:
    if (cur.get('panel', 0) != prev.get('panel', 0) or (cur.get('speaker') or '') != (prev.get('speaker') or '')
            or (cur.get('region') or 'unknown') != (prev.get('region') or 'unknown')):
        return False
    if prev.get('_origin') == cur.get('_origin'):
        return True
    oid, p_ord, c_ord = prev.get('object_id') or '', prev.get('order'), cur.get('order')
    return bool(oid and oid == (cur.get('object_id') or '') and type(p_ord) is int and type(c_ord) is int and c_ord == p_ord + 1)


def _can_join_blocks(prev: dict[str, Any], cur: dict[str, Any], item: dict[str, Any]) -> bool:
    if _same_object(prev, cur):
        return True
    role = item.get('role') or ''
    p_panel, c_panel = prev.get('panel') or 0, cur.get('panel') or 0
    if p_panel != c_panel:
        return False
    p_reg, c_reg = prev.get('region') or 'unknown', cur.get('region') or 'unknown'
    is_caption = role == 'dialogue' and not (item.get('speaker') or '').strip()
    if role in _SCREEN_REGIONS:
        if p_reg not in _SCREEN_REGIONS or c_reg not in _SCREEN_REGIONS:
            return False
    elif role in _HEADER_REGIONS and not (item.get('panel') or 0) and p_panel == 0:
        if (prev.get('speaker') or '') != (cur.get('speaker') or '') or p_reg not in _HEADER_REGIONS or c_reg not in _HEADER_REGIONS:
            return False
    elif is_caption:
        if (prev.get('speaker') or '') != (cur.get('speaker') or '') or p_reg not in _CAPTION_REGIONS or c_reg not in _CAPTION_REGIONS:
            return False
    else:
        return False
    if prev.get('_origin') == cur.get('_origin'):
        return True
    p_oid, c_oid = prev.get('object_id') or '', cur.get('object_id') or ''
    p_ord, c_ord = prev.get('order'), cur.get('order')
    if role in _HEADER_REGIONS or is_caption:
        return bool(p_oid and p_oid == c_oid and type(p_ord) is int and type(c_ord) is int and c_ord == p_ord + 1)
    if role in _SCREEN_REGIONS:
        return type(p_ord) is int and type(c_ord) is int and c_ord == p_ord + 1
    return p_oid == c_oid and type(p_ord) is int and type(c_ord) is int and c_ord == p_ord + 1


def _matches_req_strict(blk: dict[str, Any], req: dict[str, Any]) -> bool:
    kind = req.get('kind')
    if kind not in POLICIES or not isinstance(req.get('text'), str) or not req['text'].strip():
        return False
    if not _same_region(req, blk):
        return False
    obs_norm, exp_norm = _normalize(kind, blk['text']), _normalize(kind, req['text'])
    if req.get('role') == 'dialogue':
        return _matches_dialogue_text(obs_norm, exp_norm, req.get('speaker') or '', raw_text=blk['text'])[0]
    return obs_norm == exp_norm or (kind == 'prose' and _prose_wrap_equal(blk['text'], exp_norm))


def _is_protected_obs(blk: dict[str, Any], reqs: list[dict[str, Any]]) -> bool:
    return any(_matches_req_strict(blk, req) for req in reqs if isinstance(req, dict))


def _has_exact_obs(item: dict[str, Any], obs: list[Any], region_fn: Any) -> bool:
    expected = _normalize('prose', item['text'])
    is_dlg, exp_spk = item.get('role') == 'dialogue', item.get('speaker') or ''
    for blk in obs:
        if not _valid_block(blk) or not region_fn(item, blk):
            continue
        blk_norm = _normalize('prose', blk['text'])
        if _matches_dialogue_text(blk_norm, expected, exp_spk, raw_text=blk['text'])[0] if is_dlg else (blk_norm == expected or _prose_wrap_equal(blk['text'], expected)):
            return True
    return False


def _merge_item_runs(
    item: dict[str, Any],
    obs: list[Any],
    region_fn: Any,
    reqs: list[dict[str, Any]],
    *,
    cross_panel: bool = False,
) -> None:
    expected = _normalize('prose', item['text'])
    is_dlg, exp_spk = item.get('role') == 'dialogue', item.get('speaker') or ''
    start = 0
    while start < len(obs):
        first = obs[start]
        if not _valid_block(first) or not region_fn(item, first):
            start += 1
            continue
        if cross_panel and _is_protected_obs(first, reqs):
            start += 1
            continue
        first_protected: bool | None = None
        acc = first['text']
        for end in range(start + 1, min(len(obs), start + 12)):
            blk = obs[end]
            if not _valid_block(blk) or not _can_join_blocks(obs[end - 1], blk, item):
                break
            if cross_panel and _is_protected_obs(blk, reqs):
                break
            if not cross_panel and not _same_object(obs[end - 1], blk):
                if first_protected is None:
                    first_protected = _is_protected_obs(first, reqs)
                if first_protected or _is_protected_obs(obs[end - 1], reqs) or _is_protected_obs(blk, reqs):
                    break
            cands = [acc + blk['text']]
            if acc and blk['text'] and not acc[-1].isspace() and not blk['text'][0].isspace():
                cands.append(acc + ' ' + blk['text'])
            matched_acc, next_acc = '', ''
            for cand in cands:
                cand_norm = _normalize('prose', cand)
                if _matches_dialogue_text(cand_norm, expected, exp_spk)[0] if is_dlg else (cand_norm == expected):
                    matched_acc = cand
                    break
                if not next_acc and (_dialogue_partial_ok(cand_norm, expected, exp_spk) if is_dlg else expected.startswith(cand_norm)):
                    next_acc = cand
            if matched_acc:
                span = obs[start:end + 1]
                merged_readable = 'uncertain' if any(x.get('readable') == 'uncertain' for x in span) else 'readable'
                obs[start:end + 1] = [{**first, 'text': matched_acc, 'readable': merged_readable, 'joined_observations': [x.get('id') for x in span]}]
                break
            if not next_acc:
                break
            acc = next_acc
        start += 1


def _near_symbol(expected: str, observed: str) -> bool:
    pipe_diff = ('｜' in expected and '|' in observed) or ('|' in expected and '｜' in observed)
    return pipe_diff and expected.replace('｜', '|').replace(' ', '') == observed.replace('｜', '|').replace(' ', '')


def _norm_prose_punct(text: str) -> str:
    s = _normalize('prose', text)
    s = _ELLIPSIS_RE.sub('…', s).translate(_PROSE_PUNCT_TRANS)
    s = re.sub(r'\s+', ' ', s).strip()
    s = _CJK_OR_PUNCT_SPACE_RE.sub('', s)
    return _TRAILING_PERIOD_RE.sub('', s)


def _is_minor_prose_punct_diff(expected: str, observed: str) -> bool:
    if not isinstance(expected, str) or not isinstance(observed, str) or expected == observed:
        return False
    norm_exp, norm_obs = _norm_prose_punct(expected), _norm_prose_punct(observed)
    return bool(norm_exp) and norm_exp == norm_obs and any(ch.isalnum() for ch in norm_exp)


_CODE_SYNTAX_TOKENS = ('{', '}', '[', ']', '=>', 'def ', 'class ', 'function ', 'http://', 'https://', '//', '=', ';', '"', "'", '`')


def _is_explanatory_screen_text(text: str) -> bool:
    if not isinstance(text, str) or not any('\u4e00' <= ch <= '\u9fff' for ch in text):
        return False
    if any(tok in text for tok in _CODE_SYNTAX_TOKENS):
        return False
    return not any(w in text for w in STATUS_WORDS)


def _matches_minor_prose_punct(
    item: dict[str, Any],
    blk: dict[str, Any],
    known_speakers: set[str] | frozenset[str] = frozenset(),
) -> bool:
    kind = item.get('kind')
    if kind == 'screen' and item.get('role') == 'screen' and _is_explanatory_screen_text(item['text']):
        exp_norm = _normalize('screen', item['text'])
        obs_norm = _normalize('screen', blk['text'])
        return not _near_symbol(exp_norm, obs_norm) and _is_minor_prose_punct_diff(exp_norm, obs_norm)
    if kind != 'prose':
        return False
    exp_norm = _normalize('prose', item['text'])
    obs_norm = _normalize('prose', blk['text'])
    if _near_symbol(exp_norm, obs_norm):
        return False
    if item.get('role') == 'dialogue':
        exp_spk = (item.get('speaker') or '').strip()
        blk_spk = (blk.get('speaker') or '').strip()
        if exp_spk and blk_spk and blk_spk != exp_spk and blk_spk in known_speakers:
            return False
        if _is_minor_prose_punct_diff(exp_norm, obs_norm):
            return True
        q_stripped = _strip_outer_quotes(obs_norm)
        if q_stripped != obs_norm and _is_minor_prose_punct_diff(exp_norm, q_stripped):
            return True
        inner, inline_spk = _strip_dialogue_wrapper(obs_norm, exp_spk)
        if exp_spk and inline_spk and inline_spk != exp_spk:
            return False
        return inner != obs_norm and _is_minor_prose_punct_diff(exp_norm, inner)
    return _is_minor_prose_punct_diff(exp_norm, obs_norm)


def _fuzzy_score(item: dict[str, Any], blk: dict[str, Any]) -> float:
    kind = item.get('kind') or 'prose'
    exp_raw, obs_raw = item['text'], blk['text']
    best = SequenceMatcher(None, exp_raw, obs_raw).ratio()
    exp_norm, obs_norm = _normalize(kind, exp_raw), _normalize(kind, obs_raw)
    if exp_norm != exp_raw or obs_norm != obs_raw:
        best = max(best, SequenceMatcher(None, exp_norm, obs_norm).ratio())
    if _near_symbol(exp_norm, obs_norm):
        best = max(best, 0.9)
    if _matches_minor_prose_punct(item, blk):
        best = max(best, 0.95)
    if item.get('role') == 'dialogue':
        q_stripped = _strip_outer_quotes(obs_norm)
        best = max(best, SequenceMatcher(None, exp_norm, q_stripped).ratio())
        inner, _ = _strip_dialogue_wrapper(obs_norm, item.get('speaker') or '')
        best = max(best, SequenceMatcher(None, exp_norm, inner).ratio())
    return best


def _merge_code_runs(
    item: dict[str, Any],
    obs: list[Any],
    region_fn: Any,
    reqs: list[dict[str, Any]],
) -> None:
    """Re-assemble split multi-line code blocks (and inline space-split lines like GET + /pets) verbatim."""
    exp_lines = [ln for ln in item['text'].replace('\r\n', '\n').replace('\r', '\n').splitlines() if ln.strip()]
    if len(exp_lines) < 2:
        return
    need = len(exp_lines)
    start = 0
    while start < len(obs):
        first = obs[start]
        if not _valid_block(first) or not region_fn(item, first) or _is_protected_obs(first, reqs):
            start += 1
            continue
        acc_lines: list[str] = []
        partial = ''
        f_lines = [ln for ln in first['text'].replace('\r\n', '\n').replace('\r', '\n').splitlines() if ln.strip()]
        if not f_lines or len(f_lines) > need:
            start += 1
            continue
        if f_lines == exp_lines[:len(f_lines)]:
            acc_lines.extend(f_lines)
        elif len(f_lines) == 1 and exp_lines[0].startswith(f_lines[0] + ' '):
            partial = f_lines[0]
        else:
            start += 1
            continue
        end = start
        ok = True
        while ok and (partial or len(acc_lines) < need) and end + 1 < len(obs):
            end += 1
            cur = obs[end]
            if (not _valid_block(cur) or not _can_join_blocks(obs[end - 1], cur, item)
                    or _is_protected_obs(cur, reqs)):
                ok = False
                break
            cur_lines = [ln for ln in cur['text'].replace('\r\n', '\n').replace('\r', '\n').splitlines() if ln.strip()]
            if not cur_lines:
                ok = False
                break
            idx = len(acc_lines)
            if partial:
                if len(cur_lines) != 1 or idx >= need:
                    ok = False
                    break
                joined = partial + ' ' + cur_lines[0]
                if joined == exp_lines[idx]:
                    acc_lines.append(joined)
                    partial = ''
                elif exp_lines[idx].startswith(joined + ' '):
                    partial = joined
                else:
                    ok = False
                    break
            elif idx + len(cur_lines) <= need and cur_lines == exp_lines[idx:idx + len(cur_lines)]:
                acc_lines.extend(cur_lines)
            elif len(cur_lines) == 1 and idx < need and exp_lines[idx].startswith(cur_lines[0] + ' '):
                partial = cur_lines[0]
            else:
                ok = False
                break
        if ok and not partial and end > start and acc_lines == exp_lines:
            span = obs[start:end + 1]
            merged_readable = 'uncertain' if any(x.get('readable') == 'uncertain' for x in span) else 'readable'
            obs[start:end + 1] = [{
                **first,
                'text': item['text'],
                'readable': merged_readable,
                'joined_observations': [x.get('id') for x in span],
            }]
        start += 1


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
    mergeable_reqs = [
        item for item in reqs
        if isinstance(item, dict) and item.get('kind') in ('prose', 'screen') and isinstance(item.get('text'), str)
    ]
    for item in mergeable_reqs:
        _merge_item_runs(item, obs, _same_region, reqs, cross_panel=False)
    for item in mergeable_reqs:
        if (item.get('panel') or 0) > 0 and not _has_exact_obs(item, obs, _same_region):
            _merge_item_runs(item, obs, _same_region_ignore_panel, reqs, cross_panel=True)
    for item in reqs:
        if isinstance(item, dict) and item.get('kind') == 'code' and isinstance(item.get('text'), str) and '\n' in item['text']:
            _merge_code_runs(item, obs, _same_region, reqs)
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


def _match_block_candidate(
    blk: dict[str, Any],
    kind: str,
    expected: str,
    speaker: str,
    is_dlg: bool,
    known_speakers: set[str] | frozenset[str] = frozenset(),
) -> tuple[str, str] | None:
    observed = _normalize(kind, blk['text'])
    if is_dlg:
        matched, inline_spk = _matches_dialogue_text(observed, expected, speaker, raw_text=blk['text'])
    else:
        matched, inline_spk = (observed == expected or (kind == 'prose' and _prose_wrap_equal(blk['text'], expected))), ''
    if matched:
        blk_spk = (blk.get('speaker') or '').strip()
        wrong_spk = (inline_spk if (speaker and inline_spk and inline_spk != speaker) else
                     blk_spk if (speaker and blk_spk and blk_spk != speaker and blk_spk in known_speakers) else '')
        return ('speaker', wrong_spk) if wrong_spk else ('exact', '')
    cmp_text = _strip_dialogue_wrapper(observed, speaker)[0] if is_dlg else observed
    if (_without_status(observed) == _without_status(expected)
            or (is_dlg and _without_status(cmp_text) == _without_status(expected))):
        return ('status', '')
    return None


def _settle_match(
    item: dict[str, Any],
    blk: dict[str, Any],
    hit_kind: str,
    tier: str,
    extra: str,
    matches: list[dict[str, Any]],
    issues: list[dict[str, Any]],
    matched_orders: list[tuple[int, str, int]],
    dialogue_rows: list[tuple[tuple[int, int], int]],
) -> None:
    is_dlg = item.get('role') == 'dialogue'
    speaker = (item.get('speaker') or '').strip()
    obs_panel = blk.get('panel') or 0
    if hit_kind == 'exact':
        rec: dict[str, Any] = {'requirement': item['id'], 'observation': blk.get('id'), 'text': blk['text']}
        if tier == 'uncertain':
            rec['certainty'] = 'uncertain'
        matches.append(rec)
        if type(blk.get('order')) is int:
            if item.get('source'):
                matched_orders.append((blk['order'], item['source'], obs_panel))
            if is_dlg:
                dialogue_rows.append(((item.get('panel') or 0, item.get('line') or 0), blk['order']))
        if tier == 'uncertain':
            issues.append(_issue(
                'text-uncertain-match-' + item['id'], item.get('source') or item['id'],
                blk['text'], item['text'], kind='uncertain_match', severity='minor', certainty='uncertain',
            ))
    elif hit_kind == 'speaker':
        raw_txt = blk.get('text') or ''
        stripped_q = _strip_outer_quotes(raw_txt)
        obs_disp = raw_txt if stripped_q.startswith((f'{extra}：', f'{extra}:')) else f'{extra or "其他人"}：{raw_txt}'
        issues.append(_issue(
            'text-speaker-' + item['id'], item.get('source') or item['id'],
            obs_disp, f'{speaker}：{item["text"]}',
            kind='speaker', severity='major', certainty='uncertain' if tier == 'uncertain' else '',
        ))
    elif hit_kind == 'status':
        issues.append(_issue(
            'text-status-' + item['id'], item.get('source') or item['id'],
            blk.get('text') or '', item['text'],
            kind='status', severity='major', certainty='uncertain' if tier == 'uncertain' else '',
        ))


_HIT_PRIORITY: tuple[tuple[str, str], ...] = (
    ('exact', 'readable'), ('exact', 'uncertain'),
    ('speaker', 'readable'), ('speaker', 'uncertain'),
    ('status', 'readable'), ('status', 'uncertain'),
)


def _is_benign_panel_shift(
    exp_panel: int,
    obs_panel: int,
    panel_links: dict[int, set[int]],
    all_exp_panels: set[int],
) -> bool:
    if len(all_exp_panels) <= 1 or panel_links.get(exp_panel) != {obs_panel}:
        return False
    has_other_ref = False
    for e2, o2_set in panel_links.items():
        if e2 == exp_panel or not o2_set:
            continue
        has_other_ref = True
        if obs_panel in o2_set:
            return False
        if e2 < exp_panel and any(o2 >= obs_panel for o2 in o2_set):
            return False
        if e2 > exp_panel and any(o2 <= obs_panel for o2 in o2_set):
            return False
    return has_other_ref


def _valid_shift_obs(exp_panel: int, obs_panel: int, panel_links: dict[int, set[int]]) -> bool:
    if obs_panel <= 0 or obs_panel == exp_panel:
        return False
    for e2, o2_set in panel_links.items():
        if e2 == exp_panel or not o2_set:
            continue
        if obs_panel in o2_set:
            return False
        if e2 < exp_panel and any(o2 >= obs_panel for o2 in o2_set):
            return False
        if e2 > exp_panel and any(o2 <= obs_panel for o2 in o2_set):
            return False
    return True


def _match_items_in_obs_panel(
    items: list[dict[str, Any]],
    obs_panel: int,
    obs: list[Any],
    used: set[int],
    known_speakers: set[str] | frozenset[str] = frozenset(),
) -> list[tuple[dict[str, Any], int, str, str, str]]:
    local_used = set(used)
    hits: list[tuple[dict[str, Any], int, str, str, str]] = []
    for item in items:
        kind = item['kind']
        expected, speaker, is_dlg = _normalize(kind, item['text']), (item.get('speaker') or '').strip(), item.get('role') == 'dialogue'
        buckets: dict[tuple[str, str], list[tuple[int, str]]] = {k: [] for k in _HIT_PRIORITY}
        for tier in ('readable', 'uncertain'):
            for idx, blk in enumerate(obs):
                if idx in local_used or not _valid_block(blk) or blk.get('readable') != tier:
                    continue
                if (blk.get('panel') or 0) != obs_panel or not _same_region_ignore_panel(item, blk):
                    continue
                hit = _match_block_candidate(blk, kind, expected, speaker, is_dlg, known_speakers)
                if hit is not None:
                    buckets[(hit[0], tier)].append((idx, hit[1]))
        for hit_kind, tier in _HIT_PRIORITY:
            if buckets[(hit_kind, tier)]:
                best_idx, extra = buckets[(hit_kind, tier)][0]
                local_used.add(best_idx)
                hits.append((item, best_idx, hit_kind, tier, extra))
                break
    return hits


def _has_other_panel_match(
    item: dict[str, Any],
    exclude_obs_panel: int,
    obs: list[Any],
    used: set[int],
    known_speakers: set[str] | frozenset[str] = frozenset(),
) -> bool:
    kind = item['kind']
    expected, speaker, is_dlg = _normalize(kind, item['text']), (item.get('speaker') or '').strip(), item.get('role') == 'dialogue'
    for idx, blk in enumerate(obs):
        if idx in used or not _valid_block(blk):
            continue
        obs_panel = blk.get('panel') or 0
        if obs_panel <= 0 or obs_panel == exclude_obs_panel or not _same_region_ignore_panel(item, blk):
            continue
        if _match_block_candidate(blk, kind, expected, speaker, is_dlg, known_speakers) is not None:
            return True
    return False


def _try_fuzzy_pair(
    item: dict[str, Any],
    obs: list[Any],
    used: set[int],
    issues: list[dict[str, Any]],
    pred: Any,
    skip_indices: set[int] | None = None,
    known_speakers: set[str] | frozenset[str] = frozenset(),
) -> int | None:
    skip = skip_indices or set()
    for tier in ('readable', 'uncertain'):
        cands = sorted(
            ((r, idx) for idx, blk in enumerate(obs)
             if idx not in used and idx not in skip and _valid_block(blk) and blk.get('readable') == tier and pred(blk)
             and (r := _fuzzy_score(item, blk)) >= 0.55),
            reverse=True,
        )
        if cands:
            if len(cands) == 1 or cands[0][0] > cands[1][0]:
                best_idx = cands[0][1]
                used.add(best_idx)
                blk = obs[best_idx]
                if _matches_minor_prose_punct(item, blk, known_speakers):
                    issues.append(_issue(
                        'text-difference-' + item['id'], item.get('source') or item['id'],
                        blk['text'], item['text'],
                        kind='difference', severity='minor', certainty='uncertain',
                        instruction=_MINOR_PUNCT_INSTRUCTION,
                    ))
                else:
                    issues.append(_issue(
                        'text-difference-' + item['id'], item.get('source') or item['id'],
                        blk['text'], item['text'],
                        kind='difference', severity='major', certainty='uncertain' if tier == 'uncertain' else '',
                    ))
                return best_idx
            return None
    return None


def compare_page_text(requirements: list[dict[str, Any]], observations: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Compare blind-read observations against manuscript requirements deterministically."""
    if not isinstance(observations, list) or not isinstance(requirements, list):
        msg = '读图结果无效，不能当成没有文字错误。' if not isinstance(observations, list) else '文字要求无效，不能比对。'
        return {'decision': 'invalid', 'summary': msg, 'issues': [], 'matches': []}
    malformed = any(not isinstance(b, dict) or b.get('readable') not in ('readable', 'uncertain') or not isinstance(b.get('text'), str) for b in observations)
    reqs, obs = _expand_and_merge(requirements, observations)
    known_speakers = {(r.get('speaker') or '').strip() for r in reqs if isinstance(r, dict) and (r.get('speaker') or '').strip()}
    used: set[int] = set()
    issues, matches, unmatched = [], [], []
    matched_orders: list[tuple[int, str, int]] = []
    dialogue_rows: list[tuple[tuple[int, int], int]] = []
    panel_links: dict[int, set[int]] = {}
    all_exp_panels: set[int] = set()
    _reg_tier_order = ((True, 'readable'), (True, 'uncertain'), (False, 'readable'), (False, 'uncertain'))
    for item in reqs:
        if not isinstance(item, dict) or not str(item.get('text') or '').strip():
            continue
        kind = item.get('kind')
        if kind not in POLICIES:
            return {'decision': 'invalid', 'summary': '文字要求无效，不能比对。', 'issues': [], 'matches': []}
        exp_panel = item.get('panel') or 0
        if exp_panel > 0:
            all_exp_panels.add(exp_panel)
        exp_role = item.get('role') or ''
        expected, speaker, is_dlg = _normalize(kind, item['text']), (item.get('speaker') or '').strip(), exp_role == 'dialogue'
        found: dict[tuple[bool, str], int | None] = {k: None for k in _reg_tier_order}
        speaker_hit: dict[tuple[bool, str], tuple[int, str] | None] = {k: None for k in _reg_tier_order}
        status_hit: dict[tuple[bool, str], int | None] = {k: None for k in _reg_tier_order}
        for tier in ('readable', 'uncertain'):
            for idx, blk in enumerate(obs):
                if idx in used or not _valid_block(blk) or blk.get('readable') != tier or not _same_region(item, blk):
                    continue
                hit = _match_block_candidate(blk, kind, expected, speaker, is_dlg, known_speakers)
                if hit is None:
                    continue
                key = ((blk.get('region') or 'unknown') == exp_role, tier)
                if hit[0] == 'exact':
                    if found[key] is None:
                        found[key] = idx
                    if key == (True, 'readable'):
                        break
                elif hit[0] == 'speaker' and speaker_hit[key] is None:
                    speaker_hit[key] = (idx, hit[1])
                elif hit[0] == 'status' and status_hit[key] is None:
                    status_hit[key] = idx
            if found[(True, 'readable')] is not None:
                break
        settled: tuple[int, str, str, str] | None = None
        for key in _reg_tier_order:
            if (f_idx := found[key]) is not None:
                settled = (f_idx, 'exact', key[1], '')
                break
        if settled is None:
            for key in _reg_tier_order:
                if (hit_pair := speaker_hit[key]) is not None:
                    settled = (hit_pair[0], 'speaker', key[1], hit_pair[1])
                    break
        if settled is None:
            for key in _reg_tier_order:
                if (s_idx := status_hit[key]) is not None:
                    settled = (s_idx, 'status', key[1], '')
                    break
        if settled is not None:
            idx, hit_kind, tier, extra = settled
            used.add(idx)
            blk = obs[idx]
            obs_panel = blk.get('panel') or 0
            if exp_panel > 0 and obs_panel > 0:
                panel_links.setdefault(exp_panel, set()).add(obs_panel)
            _settle_match(item, blk, hit_kind, tier, extra, matches, issues, matched_orders, dialogue_rows)
        else:
            unmatched.append(item)
    # Pass 1.5: strict same-panel fuzzy typo pairing (anchors panel_links before Pass 2)
    cross_panel_claimed: set[int] = set()
    for other in unmatched:
        o_panel = other.get('panel') or 0
        if o_panel <= 0:
            continue
        o_kind = other['kind']
        o_exp, o_spk, o_dlg = _normalize(o_kind, other['text']), (other.get('speaker') or '').strip(), other.get('role') == 'dialogue'
        for idx, blk in enumerate(obs):
            if idx in used or not _valid_block(blk):
                continue
            b_panel = blk.get('panel') or 0
            if b_panel <= 0 or b_panel == o_panel or not _same_region_ignore_panel(other, blk):
                continue
            hit = _match_block_candidate(blk, o_kind, o_exp, o_spk, o_dlg, known_speakers)
            if hit is not None and hit[0] == 'exact':
                cross_panel_claimed.add(idx)
    unmatched_p1_5: list[dict[str, Any]] = []
    for item in unmatched:
        f_idx = _try_fuzzy_pair(
            item, obs, used, issues,
            lambda blk, _it=item: _same_region(_it, blk),
            skip_indices=cross_panel_claimed,
            known_speakers=known_speakers,
        )
        if f_idx is not None:
            blk = obs[f_idx]
            exp_panel, obs_panel = item.get('panel') or 0, blk.get('panel') or 0
            if exp_panel > 0 and obs_panel > 0:
                panel_links.setdefault(exp_panel, set()).add(obs_panel)
            if type(blk.get('order')) is int and item.get('source'):
                matched_orders.append((blk['order'], item['source'], obs_panel))
        else:
            unmatched_p1_5.append(item)

    # Pass 2a: benign monotonic shifted panels first (only unanchored exp_panels)
    by_exp: dict[int, list[dict[str, Any]]] = {}
    for item in unmatched_p1_5:
        exp_panel = item.get('panel') or 0
        if exp_panel > 0 and exp_panel not in panel_links:
            by_exp.setdefault(exp_panel, []).append(item)
    unused_obs_panels = sorted({
        blk.get('panel') or 0 for idx, blk in enumerate(obs)
        if idx not in used and _valid_block(blk) and (blk.get('panel') or 0) > 0
    })
    proposals: list[tuple[int, int, int, float]] = []
    for exp_panel, items in by_exp.items():
        for obs_panel in unused_obs_panels:
            if not _valid_shift_obs(exp_panel, obs_panel, panel_links):
                continue
            hits = _match_items_in_obs_panel(items, obs_panel, obs, used, known_speakers)
            if hits:
                proposals.append((exp_panel, obs_panel, len(hits), len(hits) / len(items)))
    proposals.sort(key=lambda p: (-p[2], -p[3], abs(p[1] - p[0]), p[0], p[1]))
    tentative_links: dict[int, set[int]] = {k: set(v) for k, v in panel_links.items()}
    tentative_used = set(used)
    accepted: dict[int, tuple[int, list[tuple[dict[str, Any], int, str, str, str]]]] = {}
    for exp_panel, obs_panel, _cnt, _ratio in proposals:
        if exp_panel in tentative_links or not _valid_shift_obs(exp_panel, obs_panel, tentative_links):
            continue
        hits = _match_items_in_obs_panel(by_exp[exp_panel], obs_panel, obs, tentative_used, known_speakers)
        if not hits:
            continue
        tentative_links[exp_panel] = {obs_panel}
        for _, h_idx, _, _, _ in hits:
            tentative_used.add(h_idx)
        accepted[exp_panel] = (obs_panel, hits)
    changed = True
    while changed:
        changed = False
        for exp_panel in list(accepted):
            obs_panel, hits = accepted[exp_panel]
            matched_ids = {id(h[0]) for h in hits}
            is_split = any(
                id(it) not in matched_ids and _has_other_panel_match(it, obs_panel, obs, tentative_used, known_speakers)
                for it in by_exp[exp_panel]
            )
            has_inversion = False
            if not is_split:
                for other_exp, other_items in by_exp.items():
                    if other_exp in accepted or other_exp == exp_panel:
                        continue
                    for o_op in unused_obs_panels:
                        if (((other_exp < exp_panel and o_op >= obs_panel) or (other_exp > exp_panel and o_op <= obs_panel))
                                and _match_items_in_obs_panel(other_items, o_op, obs, tentative_used, known_speakers)):
                            has_inversion = True
                            break
                    if has_inversion:
                        break
            if is_split or has_inversion or not _is_benign_panel_shift(exp_panel, obs_panel, tentative_links, all_exp_panels):
                del accepted[exp_panel]
                del tentative_links[exp_panel]
                for _, h_idx, _, _, _ in hits:
                    tentative_used.discard(h_idx)
                changed = True
    benign_panel_map: dict[int, int] = {}
    settled_p2a_items: set[int] = set()
    for exp_panel in sorted(accepted):
        obs_panel, hits = accepted[exp_panel]
        benign_panel_map[exp_panel] = obs_panel
        panel_links.setdefault(exp_panel, set()).add(obs_panel)
        for item, idx, hit_kind, tier, extra in hits:
            used.add(idx)
            settled_p2a_items.add(id(item))
            _settle_match(item, obs[idx], hit_kind, tier, extra, matches, issues, matched_orders, dialogue_rows)
    unmatched_p2a = [item for item in unmatched_p1_5 if id(item) not in settled_p2a_items]

    # Pass 3: shifted-panel fuzzy typo pairing within established benign_panel_map
    unmatched_p3: list[dict[str, Any]] = []
    for item in unmatched_p2a:
        mapped_obs = benign_panel_map.get(item.get('panel') or 0)
        f_idx = (
            _try_fuzzy_pair(
                item, obs, used, issues,
                lambda blk, _it=item, _op=mapped_obs: (blk.get('panel') or 0) == _op and _same_region_ignore_panel(_it, blk),
                known_speakers=known_speakers,
            )
            if mapped_obs else None
        )
        if f_idx is not None:
            blk = obs[f_idx]
            if type(blk.get('order')) is int and item.get('source'):
                matched_orders.append((blk['order'], item['source'], blk.get('panel') or 0))
        else:
            unmatched_p3.append(item)

    # Pass 2b: true cross-panel misplacements -> single panel_mismatch (never mutates panel_links or benign_panel_map)
    for item in unmatched_p3:
        exp_panel = item.get('panel') or 0
        picked: tuple[int, str, str, str] | None = None
        if exp_panel > 0:
            kind = item['kind']
            expected, speaker, is_dlg = _normalize(kind, item['text']), (item.get('speaker') or '').strip(), item.get('role') == 'dialogue'
            buckets: dict[tuple[str, str], list[tuple[int, str]]] = {k: [] for k in _HIT_PRIORITY}
            for tier in ('readable', 'uncertain'):
                for idx, blk in enumerate(obs):
                    if idx in used or not _valid_block(blk) or blk.get('readable') != tier:
                        continue
                    obs_panel = blk.get('panel') or 0
                    if obs_panel <= 0 or obs_panel == exp_panel or not _same_region_ignore_panel(item, blk):
                        continue
                    hit = _match_block_candidate(blk, kind, expected, speaker, is_dlg, known_speakers)
                    if hit is not None:
                        buckets[(hit[0], tier)].append((idx, hit[1]))
            for hit_kind, tier in _HIT_PRIORITY:
                cands = buckets[(hit_kind, tier)]
                if cands:
                    best_idx, extra = min(cands, key=lambda pair: (abs((obs[pair[0]].get('panel') or 0) - exp_panel), pair[0]))
                    picked = (best_idx, hit_kind, tier, extra)
                    break
        if picked is not None:
            best_idx, _hit_kind, tier, _extra = picked
            used.add(best_idx)
            blk = obs[best_idx]
            obs_panel = blk.get('panel') or 0
            issues.append(_issue(
                'text-panel-' + item['id'], item.get('source') or item['id'],
                f"在第 {obs_panel} 格读到「{blk['text']}」",
                f"应在第 {exp_panel} 格显示「{item['text']}」",
                kind='panel_mismatch', severity='major', certainty='uncertain' if tier == 'uncertain' else '',
            ))
        else:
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
            obs_panel = blk.get('panel') or 0
            blk_ord = blk.get('order')
            if obs_panel > 0:
                same_panel_orders = [m for m in matched_orders if m[2] == obs_panel]
                nearest = min(same_panel_orders, key=lambda p: abs(p[0] - blk_ord))[1] if type(blk_ord) is int and same_panel_orders else ''
                loc = human_location(nearest) if nearest else _obs_location(blk)
            else:
                reg_loc = _STATIC_LOCATIONS.get(blk.get('region') or '')
                nearest = min(matched_orders, key=lambda p: abs(p[0] - blk_ord))[1] if not reg_loc and type(blk_ord) is int and matched_orders else ''
                loc = reg_loc or (human_location(nearest) if nearest else '画面中多出的文字')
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


def auto_repair_issues(tc: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Select high-confidence substantive text defects eligible for automatic repair."""
    if not isinstance(tc, dict) or tc.get('decision') != 'differ':
        return []
    raw_issues = tc.get('issues')
    if not isinstance(raw_issues, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for issue in raw_issues:
        if not isinstance(issue, dict):
            continue
        iid = issue.get('id')
        if not isinstance(iid, str) or not iid.strip() or iid in seen:
            continue
        if issue.get('severity') == 'minor' or issue.get('certainty') == 'uncertain':
            continue
        if (issue.get('kind') or 'difference') not in AUTO_REPAIR_KINDS:
            continue
        seen.add(iid)
        out.append(issue)
    return out


def text_check_binding(page_key: str, image_sha: str, manuscript_sha: str, model: str = '') -> dict[str, Any]:
    return {'contract': 3, 'page_key': page_key, 'image_sha256': image_sha, 'manuscript_sha256': manuscript_sha, 'model': model or ''}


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
