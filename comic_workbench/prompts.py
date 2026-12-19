"""Centralized JSON schemas and pure prompt builders for Comic Workbench v1.0."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from .models import (
    CRAFT_RULE_SCOPES,
    DEFAULT_SYSTEM_PROMPT,
    DISCUSSION_FOCUS_MODES,
    MAX_STORYBOARD_PAGES,
    SUBTITLE_DISPLAY_MODES,
    TITLE_DISPLAY_MODES,
    build_reader_facing_storyboard,
    effective_page_header,
    is_empty_creative_intent,
    page_display_marks,
    stable_json,
    validate_creative_intent,
)

_STR: dict[str, Any] = {'type': 'string'}
_NONEMPTY: dict[str, Any] = {'type': 'string', 'minLength': 1}
_TITLE_RE = re.compile(r'(?:\r?\n)*\[\[\s*TITLE\s*[:：]\s*([^\[\]\r\n]*?)\s*\]\]\s*\Z')
_TITLE_ONLY_RE = re.compile(r'\s*\[\[\s*TITLE\s*[:：]\s*[^\[\]\r\n]*?\s*\]\]\s*\Z')
_ACTION_HEAD_RE = re.compile(r'\[\[\s*ACTION\s*[:：]')
_RESEARCH_NOTES_HEAD_RE = re.compile(r'\[\[\s*RESEARCH_NOTES\s*[:：]')
_RULE_SUGGESTION_HEAD_RE = re.compile(r'\[\[\s*RULE_SUGGESTION\s*[:：]')
_TRAILING_AUX_MARKER_RE = re.compile(
    r'(?:\s*\[\[\s*(?:TITLE\s*[:：]\s*[^\[\]\r\n]*?|ACTION\s*[:：]\s*\{.*\}|RULE_SUGGESTION\s*[:：]\s*\{.*\})\s*\]\])+\s*\Z',
    re.DOTALL,
)
_ACTION_MODES = frozenset({'revise', 'clean_redraw', 'rewrite_and_redraw'})
_CRAFT_RULE_SCOPES = frozenset(CRAFT_RULE_SCOPES)
_DISCUSSION_FOCUS_MODES = frozenset(DISCUSSION_FOCUS_MODES)
_REF_USE_LABELS = {
    'appearance': ('人物外观', '只约束人物外观与服饰，不要照搬参考图里的姿势、分格与旧剧情'),
    'style': ('画风配色', '只约束线条与配色风格，不要照搬人物长相、姿势与场景'),
    'composition': ('分格构图', '可参考分格节奏与镜头组织，文字和剧情仍严格按本页分镜'),
}
_REVIEW_DIMENSIONS = {
    'copy': '准确文案：标题、对白、界面文字、代码和数据完整、清晰、准确。',
    'meaning': '事实与叙事：动作、发言归属、对白阅读顺序和机制符合分镜与事实边界；重点核查明显破坏物理与人体解剖常识的实质问题（如断手/异常拉长手臂/手指器物穿模、双屏/顶盖反面显示、接口错插掌托前缘、明显不合场景的跨格服饰道具泄漏如深夜在家背通勤双肩包、人体与动作手归属脱节或反人体工学扭曲（如仅露边缘半个头却伸出正中完整双手、身体前倾却反手拧抓椅背、手肘手腕异常折断）、工位键鼠明显物理错位（如右手鼠标错放键盘左侧、键盘摆在显示器侧面、人贴边侧坐而屏幕正对读者）、普通显示器被压成约 2.5:1 以上畸形超宽条）；忽略不影响语义的细微瑕疵（如进度条填充比例 1%～10% 肉眼微差、非关键手部握点或角度微偏、次要装饰贴纸或缩略图标/背景小物件上的极微局部配色偏差如小贴纸爪尖色块，除非分镜或修订说明中明确强调该装饰细节），严禁为此判 change。',
    'reference': '人物与美术：有参考图时对照参考图与角色设定（不继承旧剧情）；未附参考图时仅对照分镜角色与场景设定，不得仅因缺少参考图判为 uncertain。仅对角色年龄段、成年人头身比或核心外观明显突变（如成人画成小孩、换错发型/服饰），以及未经作者要求却整页误画成真人实拍照片偏离漫画插画媒介的实质画风问题判 change，不纠结细微画风或线条抖动；忽略次要装饰贴纸、缩略图标或背景小物件上的极微局部配色偏差（如小贴纸爪尖色块），除非分镜或修订说明中明确强调该装饰细节。',
    'composition': '画面可读：文字与环境融合，气泡、界面、人物和关键手势没有不当遮挡。对普通显示器随扁格严重拉伸变形或人物贴边而屏幕正对读者的空间拼接错位判 change；严禁对次要装饰物的前后叠放或压角次序（如便签与杯垫谁压谁）、未要求精确对齐的细微背景偏移判 change。',
    'intent': '本篇要求与修订意图：仅围绕作者明确要求与明显破坏阅读/常识的实质问题判断是否达成目标；若有修改前图片，检查是否产生破坏语义或结构的非目标改动，忽略主标题或分页副标题末尾句号等轻微标点省略，不因吹毛求疵的细枝末节判 change。',
}
_COMIC_MEDIUM_RULE = (
    '默认采用 2D 手绘漫画 / 叙事插画媒介（清晰手绘线条轮廓、漫画质感上色与生动表现力），'
    '除非画风说明中作者明确指定写实摄影风格，否则严禁画成真人实拍摄影照片或剧照拼贴气泡。'
)
_NO_SHELL_RULE = '所有原图与参考图均已直接随本轮消息附上；禁止运行任何终端命令、脚本或扫描工作目录（如 ls/rg/find/python），请直接调用内置绘图/图像编辑工具完成本页。'
_STORYBOARD_NARRATIVE_RULES = (
    '【叙事构思与分页原则（非模板化）】\n'
    '- 分页前先理清三件事：这篇要回答什么核心问题、读者最容易卡在哪个常见误解、怎样推进最顺畅自然。\n'
    '- 可按题材自由选择合适的叙事结构（例如递进式、对照式、悬念揭晓式、因果推演式、日常冲突式、实验验证式、反直觉式、人物成长式等），'
    '以上仅作可选参考；严禁套用固定模板，严禁强求每篇都硬塞冲突、反转、互动页或金句。\n'
    f'- 篇幅服从叙事需要（1 到 {MAX_STORYBOARD_PAGES} 页，不硬凑也不硬砍）：短议题几页讲透即可，多步推演或复杂机制可自然展开。\n'
    '- 每页 purpose 必须写清“为什么需要这一页 / 读者看完产生什么认知变化”；跨页与多案例之间须有清晰的逻辑衔接，让前页疑问、对照或现象自然带出后页。\n'
    '- 善用视觉反差、悬念、小幽默与前后呼应，通过人物行动、神态、环境与软件界面自然体现观点，避免把知识漫画退化为“带插画的知识卡片”。'
)
_STORYBOARD_PHYSICAL_RULES = (
    '【物理常识与镜头可画性规范】\n'
    '- 每格只画一个清晰瞬时定格，不在单格硬塞前后冲突的多步动作。\n'
    '- 人体自然度与顺手机位优先（做减法）：人物姿态、头身比、手臂和手腕连接必须自然舒适；需要人机交互或插拔连线时，优先把接口或操作点安排在靠近人物动作手的一侧，或采用自然俯身/顺手机位，严禁要求人物一边做另一动作、一边跨过机身前缘硬拗伸手去够对侧接口。\n'
    '- 单格 scene 简洁交代“谁在哪里、做什么自然动作、镜头方向”即可，严禁堆砌毫米级手臂绕行路线、避让小灯或次要道具压角次序等微操。\n'
    '- 涉及电脑、手机、连线与设备时明确机位与物理结构：翻盖笔记本仅单面屏幕朝内、顶盖背面空白无显示、充电/USB 接口位于机身侧面而非掌托前缘，不要求屏幕同时朝向角色与读者两面。\n'
    '- 跨格服饰与道具须符合场景逻辑（如深夜在家不背通勤双肩包，切换通勤场景再出现）。\n'
    '- 对白人物站位与阅读顺序匹配：先说话者位于更左侧或更上方。'
)


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {'type': 'object', 'properties': props, 'required': list(props), 'additionalProperties': False}


def _s(cap: int, req: bool = False) -> dict[str, Any]:
    return {'type': 'string', 'minLength': 1, 'maxLength': cap} if req else {'type': 'string', 'maxLength': cap}


def _arr(item: dict[str, Any], lo: int = 0, hi: int = 20) -> dict[str, Any]:
    out: dict[str, Any] = {'type': 'array', 'maxItems': hi, 'items': item}
    return {**out, 'minItems': lo} if lo else out


_TITLE_DISPLAY_DESC = {
    'first_page': '仅第 1 页（首正文页）印整篇主标题，后续页与附页不印主标题',
    'every_page': '每页都印整篇主标题',
    'none': '全篇各页都不印主标题',
}
_SUBTITLE_DISPLAY_DESC = {
    'page_override': '每页有本页副标题时印本页副标题，留空时回落到整篇副标题',
    'first_both': '第 1 页同时印整篇副标题与本页副标题（去重），后续页仅印本页副标题（留空则不印）',
    'global_only': '每页统一印整篇副标题（忽略单页副标题）',
    'none': '全篇各页都不印副标题',
}

_DIAGRAM_SCHEMA: dict[str, Any] = {'anyOf': [_obj({}), _obj({'rows': {'type': 'array', 'items': _obj({'items': {'type': 'array', 'items': _STR}})}})]}
_PANEL_SCHEMA: dict[str, Any] = _obj({
    'scene': _s(1000, True), 'shot_focus': _s(300),
    'dialogue': _arr(_obj({'speaker': _s(60), 'text': _s(1000, True)}), hi=12),
    'screen_text': _s(2000), 'interface_label': _s(300), 'diagram': _DIAGRAM_SCHEMA,
})
_PAGE_SCHEMA: dict[str, Any] = _obj({
    'page_key': _s(24, True), 'role': {'type': 'string', 'enum': ['main', 'appendix']},
    'subtitle': _s(160), 'page_label': _s(40), 'purpose': _s(400),
    'panels': _arr(_PANEL_SCHEMA, lo=1, hi=12),
})
STORYBOARD_SCHEMA: dict[str, Any] = _obj({
    'title': _s(120, True), 'subtitle': _s(160),
    'title_display': {'type': 'string', 'enum': list(TITLE_DISPLAY_MODES)},
    'subtitle_display': {'type': 'string', 'enum': list(SUBTITLE_DISPLAY_MODES)},
    'footer': _s(160),
    'core_question': _s(400), 'art_direction': _s(1000),
    'characters': _arr(_obj({'name': _s(60, True), 'appearance': _s(300)}), hi=20),
    'pages': _arr(_PAGE_SCHEMA, lo=1, hi=MAX_STORYBOARD_PAGES),
})
PAGE_REWRITE_SCHEMA: dict[str, Any] = _obj({'page': _PAGE_SCHEMA, 'summary': _s(1000, True)})
PUBLICATION_SCHEMA: dict[str, Any] = _obj({
    'titles': _arr(_obj({'angle': _STR, 'text': _NONEMPTY}), lo=1, hi=10),
    'bodies': _arr(_obj({'angle': _STR, 'text': _NONEMPTY}), lo=1, hi=10),
    'hashtags': _arr(_obj({'text': _NONEMPTY}), lo=1, hi=10),
})
REVISION_REFINE_SCHEMA: dict[str, Any] = _obj({
    'diagnosis': _s(600, True),
    'recommended_mode': {'type': 'string', 'enum': ['revise', 'clean_redraw']},
    'positive_instruction': _s(2000, True),
})
_CREATIVE_INTENT_SCHEMA: dict[str, Any] = _obj({
    'target_reader': _s(300),
    'core_question': _s(400),
    'thesis': _s(500),
    'reader_takeaway': _s(500),
    'opening_question': _s(400),
    'must_keep': _arr(_s(300), hi=12),
    'confirmed_decisions': _arr(_s(300), hi=12),
    'exclusions': _arr(_s(300), hi=12),
})
INTENT_EXTRACT_SCHEMA: dict[str, Any] = _obj({
    'intent': _CREATIVE_INTENT_SCHEMA,
    'note': _s(600),
})
BLIND_READER_INSTRUCTIONS = (
    '你是一位第一次看到这篇漫画的普通好奇读者，对作者的创作意图、背景讨论和内部设定一无所知。'
    '请只根据眼前实际能看到的每一页画面描述、标题、对白、屏幕文字与示意图如实作答，不要脑补画外未交代的信息。'
    '请保持客观平实：如果故事读起来清楚顺畅，就如实肯定；不要为了显得专业而强行挑错或吹毛求疵。'
    '不要调用任何工具、不要绘图、不要运行命令，只输出符合给定 Schema 的严格 JSON。'
)
BLIND_READER_SCHEMA: dict[str, Any] = _obj({
    'perceived_story': _s(1000, True),
    'opening_question': _s(400),
    'question_answered': {'type': 'string', 'enum': ['yes', 'partial', 'no']},
    'answer_evidence': _s(600),
    'confusing_jumps': _arr(_obj({
        'page_key': _s(24, True),
        'description': _s(400, True),
        'evidence': _s(400, True),
    }), hi=10),
    'missing_links': _arr(_obj({
        'page_keys': _arr(_s(24, True), lo=1, hi=6),
        'description': _s(400, True),
        'evidence': _s(400, True),
    }), hi=10),
    'without_slogan_clear': {'type': 'string', 'enum': ['yes', 'partial', 'no']},
    'without_slogan_note': _s(600),
    'reader_takeaway': _s(600, True),
    'drop_off_pages': _arr(_obj({
        'page_key': _s(24, True),
        'reason': _s(400, True),
    }), hi=10),
})
_NARRATIVE_ISSUE_CATEGORIES = [
    'narrative_gap',
    'intent_drift',
    'unanswered_question',
    'slogan_leap',
    'pacing_drop',
    'title_mismatch',
    'other',
]
_FINISHED_ISSUE_CATEGORIES = [
    'intent_lost_in_drawing',
    'character_drift',
    'style_drift',
    'missing_contrast',
    'narrative_gap',
    'title_mismatch',
    'readability',
    'other',
]


def _review_issue_schema(categories: list[str]) -> dict[str, Any]:
    return _obj({
        'id': _s(40, True),
        'category': {'type': 'string', 'enum': categories},
        'where': _s(120, True),
        'affected_pages': _arr(_s(24, True), hi=MAX_STORYBOARD_PAGES),
        'problem': _s(500, True),
        'evidence': _s(500, True),
        'reader_impact': _s(500, True),
        'minimal_fix': _s(600, True),
    })


NARRATIVE_EDITORIAL_SCHEMA: dict[str, Any] = _obj({
    'verdict': {'type': 'string', 'enum': ['pass', 'suggest_changes']},
    'narrative_coherence': {'type': 'string', 'enum': ['pass', 'needs_attention']},
    'narrative_coherence_summary': _s(500, True),
    'intent_alignment': {'type': 'string', 'enum': ['pass', 'drifted', 'no_intent']},
    'intent_alignment_summary': _s(500, True),
    'summary': _s(800, True),
    'strengths': _arr(_s(300, True), hi=4),
    'issues': _arr(_review_issue_schema(_NARRATIVE_ISSUE_CATEGORIES), hi=3),
})
WORK_FINISHED_REVIEW_SCHEMA: dict[str, Any] = _obj({
    'verdict': {'type': 'string', 'enum': ['pass', 'suggest_changes']},
    'narrative_coherence': {'type': 'string', 'enum': ['pass', 'needs_attention']},
    'intent_alignment': {'type': 'string', 'enum': ['pass', 'drifted', 'no_intent']},
    'visual_consistency': {'type': 'string', 'enum': ['pass', 'needs_attention']},
    'summary': _s(800, True),
    'strengths': _arr(_s(300, True), hi=4),
    'issues': _arr(_review_issue_schema(_FINISHED_ISSUE_CATEGORIES), hi=3),
})


def _find_page(storyboard: dict[str, Any], page_key: str) -> dict[str, Any]:
    for page in storyboard.get('pages') or []:
        if isinstance(page, dict) and page.get('page_key') == page_key:
            return page
    raise ValueError(f'分镜中找不到页面「{page_key}」。')


def _message_page_info(item: dict[str, Any]) -> tuple[str, str]:
    meta = item.get('meta')
    if not isinstance(meta, dict):
        meta = None
        raw_meta = item.get('meta_json')
        if isinstance(raw_meta, str) and raw_meta.strip():
            try:
                parsed = json.loads(raw_meta)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, dict):
                meta = parsed
    if not isinstance(meta, dict):
        return '', ''
    for field in ('attachment', 'action', 'page_context'):
        info = meta.get(field)
        if isinstance(info, dict):
            raw_pk = info.get('page_key')
            pk = raw_pk.strip() if isinstance(raw_pk, str) else ''
            if pk:
                raw_mark = info.get('display_mark')
                mark = raw_mark.strip() if isinstance(raw_mark, str) else ''
                return pk, mark
    return '', ''


def _format_history(
    history: list[dict[str, Any]], *, target_page_key: str = '', include_page_scoped: bool = True,
) -> str:
    target_pk = (target_page_key or '').strip()
    lines: list[str] = []
    last_user_pk, last_user_mark = '', ''
    for i in history or []:
        if not isinstance(i, dict):
            continue
        is_user = i.get('role') == 'user'
        msg_pk, msg_mark = _message_page_info(i)
        if is_user:
            last_user_pk, last_user_mark = msg_pk, msg_mark
        elif not msg_pk:
            msg_pk, msg_mark = last_user_pk, last_user_mark
        c = str(i.get('content') or i.get('text') or '').strip()
        if not c:
            continue
        if not include_page_scoped and msg_pk:
            continue
        if target_pk and msg_pk and msg_pk != target_pk:
            continue
        role = '用户' if is_user else '助手'
        if msg_pk:
            tag = f'[针对页面 {msg_pk}（{msg_mark}）]' if (msg_mark and msg_mark != msg_pk) else f'[针对页面 {msg_pk}]'
        else:
            tag = ''
        lines.append(f'{role}{tag}：{c}')
    return '\n'.join(lines)


def _format_project_settings(settings: dict[str, Any] | None) -> str:
    if not isinstance(settings, dict):
        return ''
    labels = (('characters', '默认角色设定'), ('palette', '默认配色与画风'), ('text_style', '默认文字与文案风格'))
    return '\n'.join(f'- {label}：{val}' for key, label in labels if (val := str(settings.get(key) or '').strip()))


def _format_creative_intent(creative_intent: dict[str, Any] | None) -> str:
    if not isinstance(creative_intent, dict) or not creative_intent:
        return ''
    norm = validate_creative_intent(creative_intent)
    if is_empty_creative_intent(norm):
        return ''
    lines: list[str] = []
    str_labels = (
        ('target_reader', '目标读者'),
        ('core_question', '核心问题'),
        ('thesis', '作者真正想表达的观点'),
        ('reader_takeaway', '读者最终应获得的收获'),
        ('opening_question', '开头向读者提出的问题'),
    )
    for key, label in str_labels:
        if val := norm[key]:
            lines.append(f'- {label}：{val}')
    list_labels = (
        ('must_keep', '必须保留的关键情节与对照'),
        ('confirmed_decisions', '已确认的创作决定'),
        ('exclusions', '明确排除或不可偏离的方向'),
    )
    for key, label in list_labels:
        if items := norm[key]:
            lines.append(f'- {label}：')
            lines.extend(f'  * {item}' for item in items)
    return '\n'.join(lines)


def _format_references(references_meta: tuple[dict[str, Any], ...], *, first_is_candidate: bool = False) -> str:
    if not references_meta and not first_is_candidate:
        return ''
    lines = ['- 第 1 张附图：当前待修订的候选整页（请在它基础上完成定向修订）。'] if first_is_candidate else []
    for idx, meta in enumerate(references_meta, 2 if first_is_candidate else 1):
        if isinstance(meta, dict):
            use = str(meta.get('use') or '').strip() or str(meta.get('use_mode') or '').strip() or 'appearance'
            label, rule = _REF_USE_LABELS.get(use, _REF_USE_LABELS['appearance'])
            name = str(meta.get('label') or '').strip() or str(meta.get('name') or '').strip() or f'参考图 {idx}'
            tail = f'；补充说明：{note}' if (note := str(meta.get('note') or '').strip()) else ''
            lines.append(f'- 第 {idx} 张附图（{name} · 用途：{label}）：{rule}{tail}。')
    return '【附图说明与参考约束】\n' + '\n'.join(lines)


def _format_panels(page: dict[str, Any]) -> str:
    blocks: list[str] = []
    for idx, panel in enumerate(page.get('panels') or [], 1):
        lines = [f'第 {idx} 格：', f'  画面场景：{panel.get("scene", "")}']
        if focus := str(panel.get('shot_focus') or '').strip():
            lines.append(f'  镜头焦点：{focus}')
        for dlg in panel.get('dialogue') or []:
            spk = str(dlg.get('speaker') or '').strip()
            text = dlg.get('text', '')
            if spk:
                lines.append(f'  对白气泡（说话人：{spk}，气泡尾巴指向该角色；气泡内只画下方纯对白，不要把人名、冒号或外层引号画进气泡）：{text}')
            else:
                lines.append(f'  对白气泡（气泡内只画下方纯对白，不要额外加外层引号）：{text}')
        if label := str(panel.get('interface_label') or '').strip():
            lines.append(f'  精确界面标签：{label}')
        if screen := str(panel.get('screen_text') or '').strip():
            lines.append('  精确屏幕/代码文字：\n    ' + screen.replace('\n', '\n    '))
        rows = (panel.get('diagram') or {}).get('rows') or []
        if rendered := ' | '.join(' / '.join(r.get('items') or []) for r in rows if r.get('items')):
            lines.append(f'  精确示意图文字：{rendered}')
        blocks.append('\n'.join(lines))
    return '\n'.join(blocks)


def format_craft_rules(
    craft_rules: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None,
    *,
    heading: str = '【已启用的创作与画面规则】',
) -> str:
    """Format resolved enabled craft rules as a concise bullet block for prompt injection."""
    if not craft_rules:
        return ''
    lines: list[str] = []
    for rule in craft_rules:
        if not isinstance(rule, dict) or not rule.get('enabled', True):
            continue
        title = str(rule.get('title') or '').strip()
        content = str(rule.get('content') or '').strip()
        if title and content:
            lines.append(f'- 【{title}】{content}')
        elif content:
            lines.append(f'- {content}')
    return f'{heading}\n' + '\n'.join(lines) if lines else ''


def _join(parts: list[str]) -> str:
    return '\n\n'.join(p for p in parts if p)


def compose_instructions(
    system_prompt: str = '', personal_prompt: str = '', project_settings: dict[str, Any] | None = None,
) -> str:
    """Combine system prompt, user preference prompt, and project style defaults."""
    return _join([
        (system_prompt or '').strip() or DEFAULT_SYSTEM_PROMPT,
        f'【个人创作偏好】\n{p}' if (p := (personal_prompt or '').strip()) else '',
        f'【项目默认设定】\n{ps}' if (ps := _format_project_settings(project_settings)) else '',
    ])


def _format_effective_header_summary(hdr: dict[str, Any]) -> str:
    title_line = (
        f'主标题：本页应印「{hdr["title"]}」'
        if hdr.get('title') else
        '主标题：本页不印整篇主标题（严禁擅自补印）'
    )
    subs = hdr.get('subtitles') or []
    if not subs:
        sub_line = '副标题：本页不印副标题（严禁擅自补印）'
    elif len(subs) == 1:
        sub_line = f'副标题：本页仅印「{subs[0]}」'
    else:
        sub_line = f'副标题：本页同时印整篇副标题「{subs[0]}」与本页副标题「{subs[1]}」'
    return f'{title_line}；{sub_line}。'


def _scoped_storyboard_context(storyboard: dict[str, Any], page_key: str) -> dict[str, Any]:
    try:
        marks = page_display_marks(storyboard)
    except ValueError:
        marks = {}
    try:
        hdr: dict[str, Any] | None = effective_page_header(storyboard, page_key)
    except ValueError:
        hdr = None
    ctx: dict[str, Any] = {
        'title': storyboard.get('title', ''),
        'footer': storyboard.get('footer', ''),
        'core_question': storyboard.get('core_question', ''),
        'art_direction': storyboard.get('art_direction', ''),
        'title_display': hdr['title_display'] if hdr else storyboard.get('title_display', ''),
        'subtitle_display': hdr['subtitle_display'] if hdr else storyboard.get('subtitle_display', ''),
        'characters': storyboard.get('characters', []),
    }
    if hdr is not None:
        ctx['effective_header'] = hdr
    ctx['pages_overview'] = [
        {
            'page_key': p.get('page_key', ''),
            'role': p.get('role', 'main'),
            'mark': marks.get(p.get('page_key', ''), p.get('page_key', '')),
            'subtitle': p.get('subtitle', ''),
            'purpose': p.get('purpose', ''),
        }
        for p in (storyboard.get('pages') or [])
        if isinstance(p, dict)
    ]
    return ctx


def _format_attached_page(attached_page: dict[str, Any] | None) -> str:
    if not isinstance(attached_page, dict) or not attached_page:
        return ''
    pk = str(attached_page.get('page_key') or '').strip()
    mark = str(attached_page.get('display_mark') or pk).strip()
    ver = str(attached_page.get('version_label') or '').strip()
    header = [f'- 目标页面：{pk}（页码标识：{mark}）' + (f' · {ver}' if ver else '')]
    if tc := str(attached_page.get('text_check_summary') or '').strip():
        header.append(f'- 盲读文字核验摘要：{tc}')
    if rev := str(attached_page.get('review_summary') or '').strip():
        header.append(f'- 五维视觉复核摘要：{rev}')
    parts = [
        (
            '【本轮附带审阅画稿】\n'
            '本轮附带了作者正在审阅的画稿原图，请先直接观察附图，再对照下方本页分镜与核验信息，'
            '用清晰白话诊断问题根因（区分“局部画面画错”还是“分镜机位/物理结构描述冲突”），'
            '并给出正向、可定位的具体修改方案。\n' + '\n'.join(header)
        ),
        (
            '【审阅与改写硬性边界】\n'
            '- 以作者明确诉求为主、不串页讨论其他页面：当作者本轮指出了具体问题时，优先聚焦并彻底解决作者诉求以及明显破坏阅读/物理常识的重大问题，不要把下方附带的 5 维视觉复核细枝末节（如进度条 1%～10% 肉眼比例微差、次要道具压角次序、非关键握点微偏等）全盘照单全收塞进修改方案。\n'
            '- 人体自然度优先（做减法）：遇到手部穿模、断臂、超长怪手、姿态别扭或画面拥挤时，优先简化格内动作、删掉多余并发动作、换更自然的机位或把操作接口换到顺手一侧；严禁用“前臂沿机身前缘绕过某角落并避开某小灯”这类反人体工学微操硬补旧机位。\n'
            '- 未经作者明确要求，严禁擅自增删或修改原稿对白、界面文字、主标题或副标题；页眉严格遵循本页生效页眉规则，绝不擅自按旧习惯或整篇副标题强行“补齐”。\n'
            '- 严禁要求把主标题、整篇副标题、本页副标题或页码写入任何分格的 diagram、screen_text 或 interface_label。\n'
            '- 当作者明确要求修改台词、旁白、屏幕文字或界面文案本身（而非仅把画错的字修回原稿）时，recommended_mode 必须优先选 "rewrite_and_redraw"，先同步更新本页分镜再重画，避免盲读核验拿旧原稿报错。'
        ),
    ]
    if isinstance(page_spec := attached_page.get('page_spec'), dict) and page_spec:
        parts.append('【附带页面的当前分镜】\n' + stable_json(page_spec))
    if isinstance(issues := attached_page.get('issues'), list) and issues:
        issue_lines = [
            f'- [{i.get("id", "issue")}] {i.get("location", "当前页")}｜画面：{i.get("observed", "")}｜原稿：{i.get("expected", "")}'
            + (f'｜建议：{i.get("instruction", "")}' if i.get('instruction') else '')
            for i in issues if isinstance(i, dict)
        ]
        if issue_lines:
            parts.append('【本页已发现的核验问题】\n' + '\n'.join(issue_lines))
    return '\n\n'.join(parts)


def _format_publication_context(pub_ctx: dict[str, Any] | None) -> str:
    if not isinstance(pub_ctx, dict) or not pub_ctx:
        return ''
    mode = str(pub_ctx.get('mode') or '').strip()
    text = str(pub_ctx.get('text') or '').strip()
    part_labels = {'titles': '标题候选', 'bodies': '正文候选', 'hashtags': '标签候选'}
    label = str(pub_ctx.get('label') or '').strip() or part_labels.get(str(pub_ctx.get('part') or '').strip(), '参考候选')
    angle = str(pub_ctx.get('angle') or '').strip()
    parts = [
        (
            '【发布文案方向讨论模式】\n'
            '本轮请切换为「资深内容主编 + 尚未点开漫画的陌生读者第一视角」，与作者平等碰撞这篇作品的发布核心命题、情绪张力、标题感觉与正文延伸视角。\n'
            '- 硬边界：本轮专注聊发布方向与表达，不要把话题扯回改分镜、调机位或局部画面细节，不要输出 JSON，也不要写套路营销文案或提前调用画图/命令工具。\n'
            '- 陌生读者视角：假设读者还没点开漫画，避免在标题里塞入漫画内部角色名（人物名字）或没看画就看不懂的局部道具梗，优先提炼信息流里一眼能代入的普适认知反差与真实问题。\n'
            '- 收束提醒：方向敲定后，提醒作者可直接点击下方「整理发布文案」将共识落成右侧结构化候选。'
        ),
    ]
    if mode == 'refine' and text:
        focus_lines = [f'- 类型：{label}']
        if angle:
            focus_lines.append(f'- 当前切入角度：{angle}')
        focus_lines.append(f'- 候选内容：{text}')
        parts.append(
            '【本次聚焦打磨的候选】\n'
            + '\n'.join(focus_lines)
            + '\n请先点出这条种子的亮点与张力所在，再给出 2～3 个具体的延伸方向或改写思路，帮助作者敲定方向。'
        )
    return '\n\n'.join(parts)


def _format_chat_images(chat_images: list[dict[str, Any]] | None, *, has_attached_page: bool = False) -> str:
    if not isinstance(chat_images, list):
        return ''
    names = [
        str(i.get('name') or f'图片 {idx}').strip() or f'图片 {idx}'
        for idx, i in enumerate(chat_images, 1)
        if isinstance(i, dict)
    ]
    if not names:
        return ''
    desc = '、'.join(names)
    order_note = '（排在审阅画稿之后）' if has_attached_page else ''
    return (
        '【本轮作者附图】\n'
        f'作者本轮附带了 {len(names)} 张讨论图片{order_note}（{desc}），'
        '请结合图片与文字直接回复；这些图片仅用于讨论沟通，不会自动加入参考图。'
    )


def _discussion_focus_guidance(focus: str, *, has_storyboard: bool) -> tuple[str, str]:
    if focus == 'topic':
        return (
            '请用自然、清晰的中文帮作者收敛这篇知识漫画的主选题与切入角度。不要输出 JSON，不要套用固定模板，也不要提前调用画图或命令工具。',
            (
                '【本轮讨论重点：聊选题（严格边界）】\n'
                '- 本轮只聚焦把主选题聊透：这篇最想帮读者搞懂什么问题、面向哪类读者、最有意思的切入角度是什么。\n'
                '- 遵循“一次只推进一小步”：给出 2～3 个简短具体的备选方向或切入角度，并只提 1～2 个最关键的取舍问题帮作者拍板；绝不替作者强行定题。\n'
                '- 硬边界：本轮严禁提前展开完整机制拆解、角色设定、分页方案、逐格分镜，也不要询问画风或主副标题显示方式。\n'
                '- 查资料节制：若觉得查证某个背景事实有助于定题，先简短问一句“要不要我帮你查一下 XX 方面的资料？”，等作者同意后再查（除非作者本轮明确要求先查再选）。'
            ),
        )
    if focus == 'research':
        return (
            '请用自然、清晰的中文围绕当前选题帮作者查证事实、检索可靠案例与出处，并整理成精炼易读的参考要点。不要输出 JSON，不要套用固定模板，也不要提前调用画图或命令工具。',
            (
                '【本轮讨论重点：查资料与核实事实（严格边界）】\n'
                '- 围绕当前主选题或作者提出的具体问题，优先使用联网检索查证准确事实、关键机制、真实案例、数据与原始来源；如果问题仍太宽泛无从查起，先简短反问 1～2 个聚焦问题再查。\n'
                '- 输出克制精炼、层次清晰：分条整理核心结论、可用案例/数据与来源名称或链接，明确区分“已核实信息”和“仍不确定/有争议处”，避免照搬大段原文让作者看不过来。\n'
                '- 硬边界：本轮聚焦资料核实与素材整理，严禁提前展开分页大纲、逐格分镜、角色设定、画风建议或主副标题显示方式。'
            ),
        )
    if focus == 'structure':
        return (
            '请用自然、清晰的中文围绕已定选题与手头素材，与作者一起打磨这篇知识漫画的表达方式、核心例子与大概结构节奏。不要输出 JSON，不要套用固定模板，也不要提前调用画图或命令工具。',
            (
                '【本轮讨论重点：聊表达与结构】\n'
                '- 基于已确定的主选题和素材，聚焦怎么把内容讲顺、讲活：包括最贴切的核心比喻/最小例子、读者最容易卡住的误解、叙事节奏与大概页数脉络。\n'
                '- 遵循“一次只推进一小步”：本轮只聚焦当前最关键的表达或结构问题，回复精炼易读，不要在聊天气泡里一次吐出冗长的逐格分镜全文。'
            ),
        )
    opening = (
        '请用自然、清晰的中文作为知识漫画创作伙伴与作者平等讨论，遵循“一次只推进一小步”的克制节奏。不要输出 JSON，不要套用固定模板，也不要提前调用画图或命令工具。'
    )
    if has_storyboard:
        return (
            opening,
            (
                '【讨论节奏与克制原则（自动推进）】\n'
                '- 当前已有分镜，请围绕作者本轮提出的修改方向、表达调整或补充核实聚焦讨论，单轮精炼克制、不倾倒冗长无关内容。\n'
                '- 如需查证新的事实、数据或案例，先征求作者同意（若作者本轮已直接要求查证则直接联网检索）。'
            ),
        )
    return (
        opening,
        (
            '【讨论节奏与克制原则（自动推进）】\n'
            '- 先判断作者当前进度，绝不一股脑把选题、资料和分镜全包完：\n'
            '  1. 若作者本轮想法较模糊、开放，或在聊方向、犹豫选题：本轮只聚焦收敛主选题与切入角度——给出 2～3 个简短具体的候选方向，并只提 1～2 个关键问题帮作者拍板；严禁提前展开完整机制拆解、角色设定、分页方案、逐格分镜，也不要提前问画风或主副标题显示方式。\n'
            '  2. 若作者一开始就自带明确主选题、已确认创作意图或较完整的参考材料：简短复述确认主选题后，顺着作者当前诉求直接往下聊（按需查证资料或讨论表达与结构），不要机械回头硬走定题步骤。\n'
            '- 查资料时机：选题未明确前不要未经询问就检索并塞给作者一大堆资料；如判断需要外部事实、案例或数据支撑，先简短问一句“要不要我帮你查一下 XX 方面的资料？”，等作者同意或明确要求时再联网检索并精炼汇总。\n'
            '- 表达与结构时机：仅当主选题与所需素材已有共识（或作者明确要求开始聊怎么讲/怎么分页）时，再推进到核心例子、叙事节奏与大概分页思路。\n'
            '- 篇幅克制：每次回复紧扣当下这一小步、层次清晰，避免一次输出过多内容让作者看不过来。'
        ),
    )


def discussion_prompt(
    materials: str, history: list[dict[str, Any]], user_message: str,
    storyboard: dict[str, Any] | None = None, need_title: bool = False,
    attached_page: dict[str, Any] | None = None,
    publication_context: dict[str, Any] | None = None,
    chat_images: list[dict[str, Any]] | None = None,
    creative_intent: dict[str, Any] | None = None,
    discussion_focus: str = 'auto',
) -> str:
    """Build natural streaming Chinese discussion prompt (never JSON)."""
    attached_block = _format_attached_page(attached_page)
    pub_ctx_block = '' if attached_block else _format_publication_context(publication_context)
    chat_images_block = _format_chat_images(chat_images, has_attached_page=bool(attached_block))
    raw_focus = discussion_focus.strip() if isinstance(discussion_focus, str) else ''
    focus = raw_focus if raw_focus in _DISCUSSION_FOCUS_MODES else 'auto'
    plain_mode = not attached_block and not pub_ctx_block
    intent_text = _format_creative_intent(creative_intent)
    intent_block = (
        '【已确认的创作意图（最高约束，讨论时切勿偏离）】\n'
        f'{intent_text}\n'
        '请以以上已确认的创作意图为最高锚点推进讨论，不擅自推翻作者已拍板的决定或滑向明确排除的方向；'
        '若发现新想法与已确认意图冲突，请先明确提醒作者再讨论是否调整。'
    ) if intent_text else ''
    attached_pk = (
        str(attached_page.get('page_key') or '').strip()
        if isinstance(attached_page, dict) else ''
    )
    scoped_mode = bool(attached_block and attached_pk)
    title_hint = (
        '仅当主选题已经基本明确（不再是发散待选阶段）时，请在回复最末尾另起一行单独附上 [[TITLE: 简洁作品短标题]]（不超过 20 字，不要加引号）；仍在发散选题或不确定时请不要附此标记。'
    ) if need_title else ''
    action_hint = (
        '请在自然中文诊断回复的最末尾另起一行附上机器可读动作标记（不要放进代码块，供工作台生成一键执行按钮，绝不要擅自调用绘图或命令工具）：\n'
        '[[ACTION: {"recommended_mode":"rewrite_and_redraw","positive_instruction":"正向、可定位的画面与空间修改指令（不超过2000字）","storyboard_rewrite_instruction":"可选的单页分镜改写要求（不超过2000字，无需改分镜时留空字符串）"}]]\n'
        '其中 recommended_mode 只能从以下三项选一：\n'
        '- "revise"（适合仅把画错的字修回原稿或局部小修）；\n'
        '- "clean_redraw"（不改分镜，带正向空间约束干净重画）；\n'
        '- "rewrite_and_redraw"（适合双屏、别扭机位或动作拥挤等需先改单页分镜再干净重画；当作者明确要求修改台词、旁白、屏幕文字或界面文案本身时，必须优先选 "rewrite_and_redraw"，先同步更新本页分镜再重画，避免盲读核验拿旧原稿报错。选择此模式时，系统更新分镜后会直接按干净的新分镜重画，不再把冗长的 positive_instruction 重复叠在分镜后面，因此 storyboard_rewrite_instruction 须简洁清晰地写明“改成什么自然机位/精简掉什么动作/修改哪一格哪句文案”，不要写冗长毫米级绕路微操）。\n'
        '硬性约束：\n'
        '- 未经作者明确要求，positive_instruction 与 storyboard_rewrite_instruction 均严禁擅自增删或修改原稿对白、界面文字、主标题或副标题，绝不擅自按旧习惯或整篇副标题强行“补齐”页眉。\n'
        '- storyboard_rewrite_instruction 中严禁要求把主标题、整篇副标题、本页副标题或页码写入任何分格的 diagram、screen_text 或 interface_label。\n'
        '- positive_instruction 与 storyboard_rewrite_instruction 均遵循人体自然度优先（做减法），严禁堆砌反人体工学绕路微操或塞入 5 维复核中的吹毛求疵细枝末节。'
        '\n规则沉淀（可选）：仅当你发现本次问题属于**跨页或跨篇可复用的通用构图、工位、人体、设备比例或审查规律**（非单页错别字或一次性微调）时，'
        '可在 [[ACTION: ...]] 之后另起一行附上机器可读规则建议（不要放进代码块，供作者确认后一键存入规则库）：\n'
        '[[RULE_SUGGESTION: {"title":"不超过40字的白话规则名","scope":"all","content":"不超过400字的正向可复用规则"}]]\n'
        '其中 scope 只能选 "all"（全流程）、"storyboard_draw"（仅分镜与绘制）或 "review"（仅视觉复核）。若是一次性单页小修，切勿附此标记。'
    ) if attached_block else ''
    research_notes_hint = (
        (
            '参考资料沉淀：只要本轮整理出了可复用的查证事实、案例、数据或来源要点，请在回复最末尾另起一行附上机器可读标记'
            '（不要放进代码块，供工作台生成「追加到本篇参考材料」按钮）：\n'
            '[[RESEARCH_NOTES: {"title":"简短资料主题（不超过60字）","notes":"精炼分条的事实、案例、术语与来源要点（不超过4000字，直接可读，不写客套话）"}]]'
            if focus == 'research' else
            '参考资料沉淀：仅当你本轮实际联网查证了资料，或整理出了明确可复用的事实、案例、数据与来源要点时，请在回复最末尾另起一行附上机器可读标记'
            '（不要放进代码块，供工作台生成「追加到本篇参考材料」按钮）：\n'
            '[[RESEARCH_NOTES: {"title":"简短资料主题（不超过60字）","notes":"精炼分条的事实、案例、术语与来源要点（不超过4000字，直接可读，不写客套话）"}]]\n'
            '如果本轮只是普通聊选题或讨论想法、没有产出值得沉淀的资料要点，切勿附此标记。'
        )
        if plain_mode else ''
    )
    header_confirm_hint = (
        '仅当主选题与大概讲法都已敲定、准备生成分镜前（前期聊选题或查资料时切勿提前问），如作者尚未指定，可顺手简短确认两件事：'
        '① 主标题/副标题显示方式（默认仅第 1 页印主标题、每页印本页副标题）；'
        '② 漫画画风（未指定时可提议清晰墨线的手绘叙事漫画）。\n'
        '流程约束：当作者已经拍板要求“开始做分镜”或“生成分镜”时，不要在聊天气泡里重复手打一整篇长文分镜，'
        '只需 2～4 句简短确认核心要点，并提醒作者直接点击下方「生成分镜」按钮生成可编辑的结构化分镜。'
    ) if (plain_mode and focus in ('auto', 'structure')) else ''
    pub_discuss_hint = (
        '发布观点碰撞：当作者在讨论这篇漫画的发布思路、对作品的真实看法或想带给读者的思考角度时，'
        '请像平等聊天的朋友一样深入碰撞观点，不要输出 JSON，也不要写套路营销文案；'
        '聊顺后提醒作者可直接点击「整理为发布文案」或在右侧「发布文案」生成候选。'
    ) if (plain_mode and storyboard and focus in ('auto', 'structure')) else ''
    storyboard_block = ''
    if storyboard:
        if scoped_mode:
            scoped_ctx = _scoped_storyboard_context(storyboard, attached_pk)
            hdr = scoped_ctx.get('effective_header')
            hdr_line = (_format_effective_header_summary(hdr) + '\n') if isinstance(hdr, dict) else ''
            storyboard_block = '【整篇上下文与本页生效页眉】\n' + hdr_line + stable_json(scoped_ctx)
        else:
            storyboard_block = f'【当前分镜】\n{stable_json(storyboard)}'
    hist_text = _format_history(history, target_page_key=attached_pk if scoped_mode else '')
    if pub_ctx_block:
        opening, focus_block = (
            '请用自然、清晰的中文直接与作者碰撞这篇知识漫画的发布方向、标题感觉与正文延伸视角。不要输出 JSON，不要套用固定模板，也不要提前调用画图或命令工具。',
            '',
        )
    elif attached_block:
        opening, focus_block = (
            '请用自然、清晰的中文直接与作者诊断所附画稿并给出具体修改方案。不要输出 JSON（末尾动作标记除外），不要套用固定模板，也不要提前调用画图或命令工具。',
            '',
        )
    else:
        opening, focus_block = _discussion_focus_guidance(focus, has_storyboard=bool(storyboard))
    return _join([
        opening,
        focus_block,
        intent_block,
        header_confirm_hint,
        pub_discuss_hint,
        pub_ctx_block,
        attached_block,
        chat_images_block,
        f'【参考资料】\n{m}' if (m := (materials or '').strip()) else '',
        storyboard_block,
        f'【历史讨论】\n{hist_text}' if hist_text else '',
        f'【本轮作者发言】\n{(user_message or "").strip()}',
        title_hint,
        research_notes_hint,
        action_hint,
    ])


def _clean_title(raw_title: str) -> str:
    title = raw_title.strip()
    while len(title) >= 2 and (title[0], title[-1]) in (('"', '"'), ("'", "'"), ('“', '”'), ('‘', '’'), ('「', '」'), ('『', '』')):
        title = title[1:-1].strip()
    return title[:60].strip()


def _validate_stream_action(parsed: Any) -> dict[str, Any] | None:
    if not isinstance(parsed, dict):
        return None
    mode = parsed.get('recommended_mode')
    pos = parsed.get('positive_instruction')
    sb_rw = parsed.get('storyboard_rewrite_instruction', '')
    if not isinstance(mode, str) or mode not in _ACTION_MODES:
        return None
    if not isinstance(pos, str) or not (clean_pos := pos.strip()):
        return None
    if sb_rw is None:
        clean_rw = ''
    elif isinstance(sb_rw, str):
        clean_rw = sb_rw.strip()[:2000]
    else:
        return None
    return {
        'recommended_mode': mode,
        'positive_instruction': clean_pos[:2000],
        'storyboard_rewrite_instruction': clean_rw,
    }


def _validate_research_notes(parsed: Any) -> dict[str, str] | None:
    if not isinstance(parsed, dict):
        return None
    notes = parsed.get('notes')
    if not isinstance(notes, str) or not (clean_notes := notes.strip()):
        return None
    raw_title = parsed.get('title', '')
    if raw_title is None:
        clean_title = ''
    elif isinstance(raw_title, str):
        clean_title = raw_title.strip()[:80]
    else:
        return None
    return {'title': clean_title, 'notes': clean_notes[:4000]}


def _validate_rule_suggestion(parsed: Any) -> dict[str, str] | None:
    if not isinstance(parsed, dict):
        return None
    raw_title = parsed.get('title')
    raw_content = parsed.get('content')
    if not isinstance(raw_title, str) or not (clean_title := raw_title.strip()):
        return None
    if not isinstance(raw_content, str) or not (clean_content := raw_content.strip()):
        return None
    raw_scope = parsed.get('scope', 'all')
    scope = raw_scope.strip() if isinstance(raw_scope, str) and raw_scope.strip() in _CRAFT_RULE_SCOPES else 'all'
    return {
        'title': clean_title[:40],
        'scope': scope,
        'content': clean_content[:400],
    }


def _locate_trailing_json_marker(
    raw: str,
    head_re: re.Pattern[str],
    validator: Callable[[Any], dict[str, Any] | None],
) -> tuple[int, int, dict[str, Any] | None] | None:
    matches = list(head_re.finditer(raw))
    if not matches:
        return None
    m = matches[-1]
    idx = m.end()
    while idx < len(raw) and raw[idx].isspace():
        idx += 1
    try:
        parsed, end_idx = json.JSONDecoder().raw_decode(raw, idx)
    except json.JSONDecodeError:
        parsed, end_idx = None, -1
    if end_idx != -1:
        ws_end = end_idx
        while ws_end < len(raw) and raw[ws_end].isspace():
            ws_end += 1
        if raw[ws_end:ws_end + 2] == ']]':
            marker_end = ws_end + 2
            tail = raw[marker_end:]
            if not tail.strip() or _TITLE_ONLY_RE.fullmatch(tail) or _TRAILING_AUX_MARKER_RE.fullmatch(tail):
                return m.start(), marker_end, validator(parsed)
    close_idx = raw.find(']]', m.end())
    if close_idx != -1:
        marker_end = close_idx + 2
        tail = raw[marker_end:]
        if not tail.strip() or _TITLE_ONLY_RE.fullmatch(tail) or _TRAILING_AUX_MARKER_RE.fullmatch(tail):
            return m.start(), marker_end, None
    elif '\n\n' not in raw[m.start():]:
        return m.start(), len(raw), None
    return None


def _locate_trailing_action(raw: str) -> tuple[int, int, dict[str, Any] | None] | None:
    return _locate_trailing_json_marker(raw, _ACTION_HEAD_RE, _validate_stream_action)


def _locate_trailing_research_notes(raw: str) -> tuple[int, int, dict[str, Any] | None] | None:
    return _locate_trailing_json_marker(raw, _RESEARCH_NOTES_HEAD_RE, _validate_research_notes)


def _locate_trailing_rule_suggestion(raw: str) -> tuple[int, int, dict[str, Any] | None] | None:
    return _locate_trailing_json_marker(raw, _RULE_SUGGESTION_HEAD_RE, _validate_rule_suggestion)


def _strip_located(raw: str, found: tuple[int, int, dict[str, Any] | None] | None) -> tuple[str, dict[str, Any] | None]:
    if found is None:
        return raw, None
    start, end, data = found
    prefix = raw[:start].rstrip()
    suffix = raw[end:].strip()
    if prefix and suffix:
        return f'{prefix}\n{suffix}', data
    return prefix or suffix, data


def extract_stream_action(text: str) -> tuple[str, dict[str, Any] | None]:
    """Strip optional trailing [[ACTION: {...}]] marker and return (clean_text, action_or_none)."""
    raw = text or ''
    return _strip_located(raw, _locate_trailing_action(raw))


def extract_stream_research_notes(text: str) -> tuple[str, dict[str, str] | None]:
    """Strip optional trailing [[RESEARCH_NOTES: {...}]] marker and return (clean_text, notes_or_none)."""
    raw = text or ''
    clean, data = _strip_located(raw, _locate_trailing_research_notes(raw))
    return clean, data


def extract_stream_rule_suggestion(text: str) -> tuple[str, dict[str, str] | None]:
    """Strip optional trailing [[RULE_SUGGESTION: {...}]] marker and return (clean_text, rule_or_none)."""
    raw = text or ''
    clean, data = _strip_located(raw, _locate_trailing_rule_suggestion(raw))
    return clean, data


def extract_stream_title(text: str) -> tuple[str, str]:
    """Strip optional trailing [[TITLE: ...]] marker and return (clean_text, title)."""
    raw = text or ''
    match = _TITLE_RE.search(raw)
    if match:
        return raw[:match.start()].rstrip(), _clean_title(match.group(1))
    for locator in (_locate_trailing_action, _locate_trailing_research_notes, _locate_trailing_rule_suggestion):
        found = locator(raw)
        if found is not None and not raw[found[1]:].strip():
            head = raw[:found[0]]
            match = _TITLE_RE.search(head)
            if match:
                prefix = head[:match.start()].rstrip()
                marker_part = raw[found[0]:found[1]].strip()
                return (f'{prefix}\n{marker_part}' if prefix else marker_part), _clean_title(match.group(1))
    return raw, ''


def intent_extract_prompt(
    materials: str,
    history: list[dict[str, Any]],
    current_intent: dict[str, Any] | None = None,
    storyboard: dict[str, Any] | None = None,
    instruction: str = '',
) -> str:
    """Build read-only structured prompt extracting candidate creative intent for author review."""
    mat = (materials or '').strip()
    if len(mat) > 12000:
        mat = mat[:12000].rstrip() + '\n（参考资料较长，已截断保留前 12000 字）'
    hist = _format_history(history or [], include_page_scoped=False).strip()
    if len(hist) > 16000:
        hist = '（较早讨论已省略，以下保留末尾最新 16000 字）\n' + hist[-16000:].lstrip()
    cur_text = _format_creative_intent(current_intent)
    sb_overview = ''
    if isinstance(storyboard, dict) and storyboard:
        sb_summary = {
            'title': storyboard.get('title', ''),
            'subtitle': storyboard.get('subtitle', ''),
            'core_question': storyboard.get('core_question', ''),
            'pages': [
                {
                    'page_key': p.get('page_key', ''),
                    'role': p.get('role', 'main'),
                    'subtitle': p.get('subtitle', ''),
                    'purpose': p.get('purpose', ''),
                }
                for p in (storyboard.get('pages') or [])
                if isinstance(p, dict)
            ],
        }
        sb_overview = '【当前分镜概览（仅作背景参考，若与作者明确发言冲突，以作者发言为准）】\n' + stable_json(sb_summary)
    return _join([
        ('请从下面的讨论记录、参考资料与当前基线中，帮作者提炼一份简洁、准确的候选「创作意图（Creative Intent）」，'
         '只返回符合 Schema 的严格 JSON（包含 intent 与 note）。不要调用任何工具、不要绘图、不要运行命令。'),
        ('【严格提炼红线（防止把未拍板建议冒充成已确认决定）】\n'
         '- 严格区分「作者已确认的决定」与「模型/助手曾提过但作者未明确拍板的建议」：'
         '只有作者亲口提出、明确同意或已在当前基线中确认的内容，才能写入 confirmed_decisions、must_keep 或 exclusions；'
         '助手单方面提过、作者尚未表态或仍在犹豫的方案，严禁写入 confirmed_decisions。\n'
         '- 绝不编造作者没说过的读者画像、核心观点、保留情节或排除约束；没有明确依据的字段一律留空字符串 "" 或空列表 []。\n'
         '- 若下方已有【当前已确认的创作意图】，请把它视为已有基线：除非作者在更新的讨论或本轮说明中明确改口，否则保留原已确认条目，仅增量补充或修订有明确依据的部分。\n'
         '- 每条文案简明扼要、直接用自然中文陈述，不写空话套话；note 用 1～3 句白话向作者说明本轮提炼/更新了什么，以及哪些未拍板建议已特意留待作者确认。'),
        f'【当前已确认的创作意图（已有基线）】\n{cur_text}' if cur_text else '',
        f'【参考资料】\n{mat}' if mat else '',
        f'【讨论记录】\n{hist}' if hist else '',
        sb_overview,
        f'【本轮提炼补充说明】\n{inst}' if (inst := (instruction or '').strip()) else '',
    ])


def storyboard_prompt(
    materials: str, history: list[dict[str, Any]], instruction: str = '',
    current_storyboard: dict[str, Any] | None = None, default_appendix: bool = False,
    default_title_display: str = 'first_page', default_subtitle_display: str = 'page_override',
    creative_intent: dict[str, Any] | None = None,
    craft_rules: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
) -> str:
    """Build strict JSON storyboard generation or update prompt."""
    td_def = default_title_display if default_title_display in TITLE_DISPLAY_MODES else 'first_page'
    sd_def = default_subtitle_display if default_subtitle_display in SUBTITLE_DISPLAY_MODES else 'page_override'
    intent_text = _format_creative_intent(creative_intent)
    intent_block = (
        '【已确认的创作意图（整篇分镜与选材的最高锚点）】\n'
        f'{intent_text}\n'
        '硬性要求：\n'
        '- 整篇分页、选材、剧情推进与收束必须紧扣上述创作意图，完整落实必须保留的关键情节与对照以及已确认的创作决定，绝不偏离或触碰明确排除的方向。\n'
        '- 严禁把上述创作意图字段（目标读者、核心观点、创作决定、排除项等内部构思说明）直接当作需要印在漫画画面、标题、气泡、屏幕或示意图里的文字；它们仅用于指导叙事构思与选材。'
    ) if intent_text else ''
    header_guidance = (
        '【页眉标题与副标题规则（必须通过结构化字段控制）】\n'
        '- title_display（主标题显示方式）：\n'
        '  * "first_page"：仅第 1 页（首正文页）印整篇主标题，后续页与附页不印主标题；\n'
        '  * "every_page"：每页都印整篇主标题；\n'
        '  * "none"：全篇各页都不印主标题。\n'
        '- subtitle_display（副标题显示方式）：\n'
        '  * "page_override"：每页有本页副标题时印本页副标题，留空时回落到整篇副标题；\n'
        '  * "first_both"：第 1 页同时印整篇副标题与本页副标题（去重），后续页仅印本页副标题（留空则不印）；\n'
        '  * "global_only"：每页统一印整篇副标题；\n'
        '  * "none"：全篇各页都不印副标题。\n'
        + (
            '- 当前是基于现有分镜更新：若作者未在讨论或整理要求中明确要求改动页眉规则，请保留现有分镜的 title_display 与 subtitle_display；若作者明确要求改动，请按作者要求更新。\n'
            if current_storyboard else
            f'- 本篇默认设置：title_display="{td_def}"（{_TITLE_DISPLAY_DESC[td_def]}）、subtitle_display="{sd_def}"（{_SUBTITLE_DISPLAY_DESC[sd_def]}）。若作者在讨论或整理要求中确认了其他页眉方式，请按作者要求填写；否则直接采用上述默认值。\n'
        )
        + '- 主标题（title）与整篇/分页副标题（subtitle）末尾不要加句号「。」（问号「？」或感叹号「！」仅在语气确实需要时保留）。\n'
        '- 严禁在 art_direction 中写入与 title_display / subtitle_display 冲突的页眉规则。\n'
        '- 严禁把整篇主标题、整篇副标题或本页副标题塞进分格的 diagram 中充当页眉。'
    )
    return _join([
        (f'请整理一份可直接用于原生整页绘制的知识漫画分镜，只返回符合给定 Schema 的严格 JSON（1 到 {MAX_STORYBOARD_PAGES} 页，每页 1 到 12 格）。'
         '用具体场景、人物动作、环境和软件界面解释核心机制，不画空洞头像配文字卡片。所有可见文案均为最终入画权威文案，不得占位。'
         '正文页 role 填 "main"（程序按 1/N 编号）；总结或互动附页 role 填 "appendix"（page_label 默认填 "附页"）。'
         'art_direction 开头必须明确写出具体的 2D 漫画插画画风与媒介（如清新日系/国风叙事漫画、手绘墨线淡彩、轻线条知识插画等），'
         '除非作者明确要求写实摄影风格，否则严禁只写“自然日光 / 温暖木色 / 真实演示”这类易被误解为真人实拍摄影的泛词。'
         'characters[].appearance 必须写清角色的年龄段、漫画语境下的成年人物比例（避免写真人写真头身数据诱发照片风，同时避免把成年人画成小孩）与核心外观辨识特征（如发型、眼镜、服饰），避免跨格或跨页人物忽大忽小或身份漂移。'),
        _STORYBOARD_NARRATIVE_RULES,
        intent_block,
        header_guidance,
        _STORYBOARD_PHYSICAL_RULES,
        format_craft_rules(craft_rules, heading='【已启用的创作与画面规则（分镜阶段请严格落实）】'),
        ('【共性问题跨页同步更新要求】若下方【讨论记录】或【本轮整理要求】指出了多页共性的构图、工位纵深、手部归属或扁屏拉伸问题，'
         '请将同类机位与空间修正系统性地统一应用到所有受影响页面（包括尚未绘制的后续页）；'
         '在作者未要求改词的情况下，严格保留既定剧情脉络、对白与精确文案。') if current_storyboard else '',
        '本篇需要包含一页总结与互动附页（role="appendix"，page_label="附页"），与正文分开编号。' if default_appendix else '',
        f'【参考资料】\n{m}' if (m := (materials or '').strip()) else '',
        f'【讨论记录】\n{h}' if (h := _format_history(history)) else '',
        f'【现有分镜（请在其基础上更新）】\n{stable_json(current_storyboard)}' if current_storyboard else '',
        f'【本轮整理要求】\n{i}' if (i := (instruction or '').strip()) else '',
    ])


def page_rewrite_prompt(
    storyboard: dict[str, Any], page_key: str, instruction: str,
    creative_intent: dict[str, Any] | None = None,
    craft_rules: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
) -> str:
    """Build single-page rewrite prompt returning PAGE_REWRITE_SCHEMA JSON."""
    page, marks = _find_page(storyboard, page_key), page_display_marks(storyboard)
    hdr = effective_page_header(storyboard, page_key)
    intent_text = _format_creative_intent(creative_intent)
    intent_block = (
        '【已确认的创作意图（单页改写必须保持一致）】\n'
        f'{intent_text}\n'
        '硬性要求：改写本页时必须与上述创作意图保持一致，不得违背已确认的创作决定或触碰明确排除的方向；'
        '严禁把创作意图说明文字直接当作需要印进漫画画面、气泡、界面或示意图里的文案。'
    ) if intent_text else ''
    ctx: dict[str, Any] = {k: storyboard.get(k, '') for k in ('title', 'footer', 'core_question', 'art_direction')}
    ctx['title_display'], ctx['subtitle_display'] = hdr['title_display'], hdr['subtitle_display']
    ctx['effective_header'] = hdr
    if g_sub := str(storyboard.get('subtitle') or '').strip():
        ctx['global_subtitle_reference'] = g_sub
    ctx['characters'] = storyboard.get('characters', [])
    ctx['pages_overview'] = [
        {
            'page_key': p['page_key'],
            'role': p.get('role', 'main'),
            'mark': marks[p['page_key']],
            'subtitle': p.get('subtitle', ''),
            'purpose': p.get('purpose', ''),
        }
        for p in storyboard.get('pages') or []
    ]
    rewrite_rules = (
        '【单页改写硬性约束】\n'
        f'- 本页页眉由顶层页眉配置与程序页码统一控制（{_format_effective_header_summary(hdr).rstrip("。")}；'
        'global_subtitle_reference 仅作整篇参考，仅当出现在 effective_header.subtitles 时才入画）。\n'
        '- 严禁把整篇主标题、整篇副标题、本页副标题或页码写入任何分格的 diagram、screen_text 或 interface_label。\n'
        '- 除非【本轮改写要求】明确要求修改某句台词/文案或副标题，否则严格保留原分镜的 subtitle 与各格既定文案，不得擅自增删或从整篇副标题/其他页面搬运文案。\n'
        '- 叙事衔接与非模板化表达：对照 pages_overview 保持与前后页及多案例之间的逻辑衔接，并在 purpose 中清楚说明“为什么需要这一页 / 读者看完产生什么认知变化”；通过人物行动、视觉反差、悬念或幽默与界面细节自然体现观点，避免退化为带插画的知识卡片，严禁套用固定模板或强求硬塞冲突、反转、互动页或金句。\n'
        '- 做减法、人体自然度优先：单格 scene 保持清晰简洁（交代谁、在哪、做什么自然动作与镜头方向即可），遇到别扭机位直接换成顺手机位或删去多余并发动作，严禁通过堆砌毫米级手臂绕行路线或装饰道具压角细则来硬补旧机位。'
    )
    return _join([
        f'请只重写页面「{page_key}」（页码标识：{marks[page_key]}），保持与其他页衔接自然，只返回符合 Schema 的 JSON（page 与 summary）。保持 page_key 不变；文案须简洁可读。',
        intent_block,
        rewrite_rules,
        _STORYBOARD_PHYSICAL_RULES,
        format_craft_rules(craft_rules, heading='【已启用的创作与画面规则（单页改写请落实）】'),
        '【整篇上下文】\n' + stable_json(ctx),
        '【当前页原分镜】\n' + stable_json(page),
        '【本轮改写要求】\n' + (instruction or '').strip(),
    ])


def full_page_draw_prompt(
    storyboard: dict[str, Any], page_key: str,
    project_settings: dict[str, Any] | None = None, references_meta: tuple[dict[str, Any], ...] = (),
    user_note: str = '',
    craft_rules: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
) -> str:
    """Build native full-page drawing prompt with exact copy, computed page mark, and references."""
    page = _find_page(storyboard, page_key)
    mark = page_display_marks(storyboard)[page_key]
    hdr = effective_page_header(storyboard, page_key)
    role_desc = '正文页（按 1/N 编号）' if page.get('role', 'main') == 'main' else '总结附页（独立编号，不要改成正文页码）'
    header = [f'- 页面：{page_key} · {role_desc}', f'- 精确页码标识：{mark}']
    if hdr['title']:
        header.append(f'- 精确主标题：{hdr["title"]}')
    else:
        header.append('- 主标题：本页不印整篇主标题（请勿在页眉或画面顶部额外添加整篇主标题）')
    subs = hdr['subtitles']
    if not subs:
        header.append('- 副标题：本页不印副标题（请勿额外添加副标题）')
    elif len(subs) == 1:
        header.append(f'- 精确副标题：{subs[0]}')
    else:
        header.append(f'- 精确整篇副标题：{subs[0]}')
        header.append(f'- 精确本页副标题：{subs[1]}')
    for lbl, v in (('精确页脚', storyboard.get('footer')), ('本页叙事目标', page.get('purpose'))):
        if c := str(v or '').strip():
            header.append(f'- {lbl}：{c}')
    chars = '\n'.join(f"- {c['name']}" + (f"：{c['appearance']}" if c.get('appearance') else '') for c in (storyboard.get('characters') or []) if isinstance(c, dict) and c.get('name'))
    return _join([
        '第一项动作必须立即调用内置 image_gen 工具绘制这一整页知识漫画并保存图片。不要先输出计划、表格或分镜复述，不要写代码排版替代，没有图像工具时直接说明。',
        _NO_SHELL_RULE,
        ('【原生整页绘制铁律】\n'
         f'- {_COMIC_MEDIUM_RULE}\n'
         '- 所有文字直接画在漫画画面中（页眉、页码、气泡、屏幕界面、代码与示意图），不依赖后期程序叠字。\n'
         '- 严格按下方精确文案逐字呈现，确保中文、代码、数字与全半角标点清晰可读，绝不擅自增造多余文字或水印。\n'
         '- 对白气泡内只绘制纯对白文字，靠气泡尾巴指向说话人，不要把「说话人：」或外层「」画进气泡。\n'
         '- 保持自然人体比例与解剖结构：严格符合角色设定的年龄段与正常人体头身比（不把成年人画成小孩），手臂、手腕、手指连接自然完整，姿态舒展符合人体工学，绝不出现断肢、断手、跨桌异常拉长手臂或怪异扭曲握持。\n'
         '- 严守物理常识与器物结构：翻盖笔记本仅内侧有单面屏幕、顶盖背面空白无显示，充电/USB 接口位于机身侧边而非掌托前缘，手指与器物不穿模；不跨格误带无关道具（如室内不背通勤双肩包）；对白气泡按从左到右、从上到下的发言顺序排布。'),
        format_craft_rules(craft_rules, heading='【已启用的创作与画面规则（绘制请严格落实）】'),
        '【本页页眉、页码与页脚】\n' + '\n'.join(header),
        f'【画风与视觉方向】\n{art}' if (art := str(storyboard.get('art_direction') or '').strip()) else '',
        f'【项目风格补充】\n{ps}' if (ps := _format_project_settings(project_settings)) else '',
        f'【角色设定】\n{chars}' if chars else '',
        _format_references(references_meta),
        '【本页分格与精确文案】\n' + _format_panels(page),
        f'【作者本次干净重画说明（请按以下正向画面与空间要求全新构图，不要沿用旧版破损透视或结构错误）】\n{u}' if (u := (user_note or '').strip()) else '',
    ])


def targeted_revision_prompt(
    storyboard: dict[str, Any], page_key: str, selected_issues: list[dict[str, Any]],
    user_note: str = '', project_settings: dict[str, Any] | None = None,
    references_meta: tuple[dict[str, Any], ...] = (),
    craft_rules: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
) -> str:
    """Build native image-edit revision prompt targeting selected issues while preserving the rest."""
    page = _find_page(storyboard, page_key)
    mark = page_display_marks(storyboard)[page_key]
    hdr = effective_page_header(storyboard, page_key)
    issue_lines = [
        f'- [{i.get("id", "issue")}] 位置：{i.get("location", "当前页")}｜当前：{i.get("observed", "")}｜应为：{i.get("expected", "")}｜要求：{i.get("instruction", "")}'
        for i in selected_issues or [] if isinstance(i, dict)
    ]
    meta_parts = [
        f'页面 {page_key}',
        f'页码标识：{mark}',
        f'精确主标题：{hdr["title"]}' if hdr['title'] else '主标题：本页不印整篇主标题',
    ]
    subs = hdr['subtitles']
    if not subs:
        meta_parts.append('副标题：本页不印副标题')
    elif len(subs) == 1:
        meta_parts.append(f'精确副标题：{subs[0]}')
    else:
        meta_parts.append(f'精确整篇副标题：{subs[0]}')
        meta_parts.append(f'精确本页副标题：{subs[1]}')
    if footer := str(storyboard.get('footer') or '').strip():
        meta_parts.append(f'精确页脚：{footer}')
    meta = '｜'.join(meta_parts)
    return _join([
        '第一项动作必须调用内置图像编辑 / image_gen 工具修订第 1 张附图并保存结果。不要先输出文字计划或分镜复述。',
        _NO_SHELL_RULE,
        _format_references(references_meta, first_is_candidate=True),
        '【目标页面权威信息】' + meta,
        '【本次勾选的定向修订问题】\n' + ('\n'.join(issue_lines) if issue_lines else '（按下方补充要求修订）'),
        f'【作者补充修订说明】\n{n}' if (n := (user_note or '').strip()) else '',
        f'【项目风格保持】\n{ps}' if (ps := _format_project_settings(project_settings)) else '',
        format_craft_rules(craft_rules, heading='【已启用的创作与画面规则（修订请保持遵守）】'),
        ('【保留与正向结构替换要求】只修改上面明确列出的问题，尽量保留其余正确文案、人物身份外观、动作与已成立的分格关系；'
         f'{_COMIC_MEDIUM_RULE}'
         '始终保持符合角色设定的年龄与正常人体头身比，手臂、手腕、手指连接自然完整、姿态舒展符合人体工学，绝不出现断肢、跨桌异常拉长手臂或怪异扭曲握持。'
         '遇到人体姿态畸变或器物结构、透视、物理常识错误（如断手/异常拉长手臂、双屏/顶盖反面显示、充电/USB 接口错插掌托前缘、手指器物穿模、不合场景的多余道具），'
         '请直接用顺手、自然的正向空间与机位关系彻底重绘该局部结构，不要沿用破损透视；所有中文、代码、数字与标点必须清晰可读，不得新增原稿没有的文字。'
         '对白气泡内只绘制纯对白文字，靠气泡尾巴指向说话人，不要把「说话人：」或外层「」画进气泡，并保持从左到右、从上到下的发言阅读顺序。\n'
         '【本页原稿对照】\n' + _format_panels(page)),
    ])


def revision_refine_prompt(
    storyboard: dict[str, Any], page_key: str, selected_issues: list[dict[str, Any]],
    user_note: str = '', target_mode: str = 'revise',
    craft_rules: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
) -> str:
    """Build vision-assisted prompt that converts complaints into unambiguous positive spatial instructions."""
    page, mark = _find_page(storyboard, page_key), page_display_marks(storyboard)[page_key]
    issue_lines = [
        f'- [{i.get("id", "issue")}] 位置：{i.get("location", "当前页")}｜当前：{i.get("observed", "")}｜应为：{i.get("expected", "")}｜要求：{i.get("instruction", "")}'
        for i in selected_issues or [] if isinstance(i, dict)
    ]
    mode_desc = '全新干净重画（clean_redraw，不沿用旧图）' if target_mode == 'clean_redraw' else '基于当前画稿定向修订（revise）'
    return _join([
        ('请结合附图（当前画稿）与本页分镜，先定位具体分格的物理常识、器物结构、构图或文字问题，再把作者的口语或负向抱怨改写为无歧义的正向空间、机位、器物结构与画面描述指令。'
         '只返回符合 Schema 的严格 JSON；不要调用工具、不要绘图、不要写代码，也绝对不要篡改本页原稿文案。'),
        f'【本次目标模式】页面 {page_key}（{mark}）· 拟执行：{mode_desc}。若旧图存在顽固破损透视、别扭机位、断手/异常拉长手臂、双屏/反面显示或接口错位，可在 recommended_mode 中建议 clean_redraw，否则填 revise。',
        '【勾选的待修问题】\n' + ('\n'.join(issue_lines) if issue_lines else '（无单独勾选问题，请结合附图与下方作者说明定位）'),
        f'【作者原始说明】\n{n}' if (n := (user_note or '').strip()) else '【作者原始说明】\n（无额外文字说明）',
        ('【改写原则】\n'
         '- diagnosis 用白话指明第几格出现了什么具体人体姿态/结构/透视/文字问题。\n'
         '- positive_instruction 必须保证自然人体比例与解剖结构（符合角色年龄与正常头身比，手臂、手腕、手指连接自然完整、舒展符合人体工学，绝不出现断肢、跨桌异常拉长手臂或怪异扭曲握持），并用明确正向描述写出应画成的顺手机位与空间关系（如人物朝向、笔记本单面屏幕朝向与空白顶盖背面、接口位于机身侧边、场景对应服饰道具、对白气泡先后位置），避免只写“不要画错”。\n'
         '- 做减法、禁止微操绕路：严禁编造“前臂沿机身前缘绕过某角落并避开某小灯”等反人体工学的绕路微操；遇到别扭机位或并发动作拥挤，直接建议更自然的顺手姿态、精简多余动作或改走 clean_redraw。\n'
         '- 严禁删改原稿对白、代码、数字与页码。'),
        format_craft_rules(craft_rules, heading='【已启用的创作与画面规则】'),
        '【本页原稿分镜】\n' + _format_panels(page),
    ])


def visual_review_prompt(
    storyboard: dict[str, Any], page_key: str,
    revision_context: dict[str, Any] | None = None, project_settings: dict[str, Any] | None = None,
    has_references: bool = True,
    craft_rules: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
) -> str:
    """Build optional 5-dimension visual review prompt returning REVIEW_SCHEMA JSON."""
    page, mark = _find_page(storyboard, page_key), page_display_marks(storyboard)[page_key]
    hdr = effective_page_header(storyboard, page_key)
    subs = hdr['subtitles']
    header_parts = [
        f'精确主标题：{hdr["title"]}' if hdr['title'] else '主标题：本页不印整篇主标题',
        (
            '副标题：本页不印副标题' if not subs else
            f'精确副标题：{subs[0]}' if len(subs) == 1 else
            f'精确整篇副标题：{subs[0]}；精确本页副标题：{subs[1]}'
        ),
    ]
    ctx = {
        'page_key': page_key,
        'page_mark': mark,
        'title': hdr['title'],
        'subtitle': subs[0] if len(subs) == 1 else (' / '.join(subs) if subs else ''),
        'subtitles': subs,
        'header_mode': {
            'title_display': hdr['title_display'],
            'subtitle_display': hdr['subtitle_display'],
            'is_first': hdr['is_first'],
        },
        'footer': storyboard.get('footer', ''),
        'art_direction': storyboard.get('art_direction', ''),
        'characters': storyboard.get('characters', []),
        'page': page,
    }
    no_ref_note = (
        '【参考图说明】本轮未附外部参考图，`reference` 维度请仅依据角色文字设定与跨格服装/道具一致性评估，不要因缺少参考图而标为 uncertain。'
    ) if not has_references else ''
    return _join([
        ('请对照分镜原稿，对附图中的当前整页做五维度视觉复核，只返回符合 Schema 的严格 JSON。不要调用工具、不要绘图、不要写代码。'
         '只判断当前这一页；请重点核查物理结构与常识错误（断手或异常拉长手臂、双屏/顶盖反面屏幕、充电或 USB 接口错插掌托前缘、手指与器物穿模、角色年龄或外观突变、不合场景的跨格道具泄漏如室内背书包）及对白阅读顺序。'
         '看不清或证据不足必须标为 uncertain，不得猜测通过。'),
        ('【实质问题 vs 吹毛求疵判定红线】\n'
         '- 仅对实质问题判 change：明显破坏阅读理解、物理/人体解剖常识或原稿准确性的问题——包括断手/异常拉长手臂/手指器物穿模、人体与动作手归属脱节或扭曲（如边缘半个头却伸出正中完整双手、反手拧抓椅背、手肘手腕异常折断）、工位键鼠明显错位（如右手鼠标错放键盘左侧、键盘摆在显示器侧面、人贴边侧坐而屏幕正对读者）、普通显示器被压成约 2.5:1 以上畸形超宽条、双屏或顶盖反面显示、充电/USB 接口错插掌托前缘、关键文字错漏、说话人或阅读顺序错误、角色年龄/头身比/核心外观明显突变、未经作者要求却整页误画成真人实拍照片偏离漫画插画媒介、明显不合场景的跨格道具泄漏。\n'
         '- 明确禁止判 change（直接忽略不报）：进度条填充比例 1%～10% 的肉眼微差、次要装饰物的前后叠放或压角次序（如便签与杯垫谁压谁）、不影响语义的非关键手部握点或角度微偏、未要求精确对齐的细微背景偏移、主标题或分页副标题末尾句号等轻微标点省略（不得仅因标题/副标题少了末尾句号就把整页判为需改）。'),
        format_craft_rules(craft_rules, heading='【已启用的创作与画面规则（复核时对照检查，违反实质规则判 change）】'),
        '【本页页眉核对要求】' + '；'.join(header_parts) + '。',
        no_ref_note,
        '【五维度评估标准（checks 必须恰好覆盖这 5 项，每项 change 须配具体 issues）】\n' + stable_json(_REVIEW_DIMENSIONS),
        '【当前页原稿】\n' + stable_json(ctx),
        f'【项目默认设定】\n{ps}' if (ps := _format_project_settings(project_settings)) else '',
        '【修订复查上下文（有待修问题时，previous_issues 必须逐项核对；无修订时为空列表）】\n' + stable_json(revision_context or {}),
    ])


def _format_existing_publication(existing_publication: dict[str, Any] | None) -> str:
    if not isinstance(existing_publication, dict):
        return ''
    lines: list[str] = []
    titles = [t for t in (existing_publication.get('titles') or []) if isinstance(t, dict) and str(t.get('text') or '').strip()]
    bodies = [b for b in (existing_publication.get('bodies') or []) if isinstance(b, dict) and str(b.get('text') or '').strip()]
    if titles:
        lines.append('已有标题：')
        for item in titles[-12:]:
            ang = str(item.get('angle') or '').strip()
            txt = ' '.join(str(item.get('text') or '').split())[:100]
            lines.append(f'- [{ang}] {txt}' if ang else f'- {txt}')
    if bodies:
        lines.append('已有正文（角度与首句摘要）：')
        for item in bodies[-12:]:
            ang = str(item.get('angle') or '').strip()
            raw_txt = str(item.get('text') or '').strip()
            first = next((ln.strip() for ln in raw_txt.splitlines() if ln.strip()), '')
            snippet = first[:80] + ('…' if len(first) > 80 else '')
            lines.append(f'- [{ang}] {snippet}' if ang else f'- {snippet}')
    return '\n'.join(lines)


def _format_focus_option(focus_option: dict[str, Any] | None) -> str:
    if not isinstance(focus_option, dict):
        return ''
    text = str(focus_option.get('text') or '').strip()
    if not text:
        return ''
    part_labels = {'titles': '标题候选', 'bodies': '正文候选', 'hashtags': '标签候选'}
    label = str(focus_option.get('label') or '').strip() or part_labels.get(str(focus_option.get('part') or '').strip(), '参考候选')
    angle = str(focus_option.get('angle') or '').strip()
    lines = [f'- 类型：{label}']
    if angle:
        lines.append(f'- 原切入角度：{angle}')
    lines.append(f'- 候选内容：{text}')
    return '【作者指定的锚点候选（请围绕此核心方向打磨、延展标题与配套正文）】\n' + '\n'.join(lines)


def publication_prompt(
    storyboard: dict[str, Any],
    requirements: str = '',
    counts: dict[str, Any] | None = None,
    *,
    materials: str = '',
    history: list[dict[str, Any]] | None = None,
    project_description: str = '',
    existing_publication: dict[str, Any] | None = None,
    instruction: str = '',
    focus_option: dict[str, Any] | None = None,
    creative_intent: dict[str, Any] | None = None,
) -> str:
    """Build multi-candidate publication copy prompt (titles, bodies, hashtags)."""
    n_t, n_b, n_h = (v if type(v := (counts or {}).get(k, 3)) is int and 1 <= v <= 10 else 3 for k in ('titles', 'bodies', 'hashtags'))
    mat = (materials or '').strip()
    if len(mat) > 12000:
        mat = mat[:12000].rstrip() + '\n（参考资料较长，已截断保留前 12000 字）'
    hist = _format_history(history or [], include_page_scoped=False).strip()
    if len(hist) > 16000:
        hist = '（较早讨论已省略，以下保留末尾最新 16000 字）\n' + hist[-16000:].lstrip()
    existing_summary = _format_existing_publication(existing_publication)
    focus_block = _format_focus_option(focus_option)
    intent_text = _format_creative_intent(creative_intent)
    intent_block = (
        '【已确认的创作意图（发布文案必须紧扣作品初衷）】\n'
        f'{intent_text}\n'
        '请确保生成的标题、正文与标签紧扣上述核心问题、作者真正想表达的观点与读者收获，遵守排除方向，'
        '避免标题、封面感或正文视角与作品初衷脱节；不要生硬照搬内部意图字段名。'
    ) if intent_text else ''
    return _join([
        f'请结合下面的知识漫画分镜、参考资料与作者讨论记录，生成可直接用于社交媒体发布的候选文案，严格输出符合 Schema 的 JSON：titles 恰好 {n_t} 条、bodies 恰好 {n_b} 条、hashtags 恰好 {n_h} 组。',
        ('【陌生读者视角与防自嗨铁律】\n'
         '- 标题面向还没点开漫画的陌生读者，严禁把漫画内部角色名（人物名字）或未看画就看不懂的局部道具、分格细节直接写进标题；标题须提炼信息流里一眼能代入的普适冲突、认知反差或真实提问，简短利落（优先 8～20 字）。\n'
         '- 正文配合漫画延伸读者能带走的判断框架或共鸣，克制有质感，让陌生读者看完就能立刻明白这篇漫画为什么值得点开或收藏。'),
        ('【方向锚定最高优先级】\n'
         '- 若下方存在【作者指定的锚点候选】、【本轮整理要求】，或【作者构思与发布讨论记录】末尾作者与助手已敲定发布方向，全部生成的标题与正文均须围绕该已定方向做不同张力/层次的表达（如直击犀利 / 真实共鸣 / 留白反思），严禁忽略方向各自跑偏。'),
        ('【同源成套构思与自由混搭】\n'
         '- titles 与 bodies 的每一条都须填写简短清晰的 angle 切入角度（如「反常识追问」「踩坑复盘」「机制拆解」「现实对照」等）。\n'
         '- 第 k 条标题与第 k 条正文优先围绕同一个思考切入点成对构思、锋利呼应，避免为了“万金油混搭”把标题写得空泛软塌；同时保持每条标题、正文与标签组各自语义完整，支持作者在定稿时自由混搭。'),
        ('【写作视角与反 AI 运营八股铁律】\n'
         '- 以「作者本人刚画完这篇漫画、和关心这个话题的人说几句真话」的口吻写作；优先吸收讨论记录里作者亲口表达的真实观点、困惑、判断与延伸思考，紧扣漫画核心张力。\n'
         '- 严禁按分格逐格复述漫画剧情（不要按分格逐格复述），读者自己会看图，正文应给出背景、洞察、现实联想或真正值得琢磨的问题。\n'
         '- 严禁使用 AI 运营模板腔：禁止出现「你是否也曾遇到……」「今天用一幅漫画带你秒懂」「核心收获有以下三点」「总结来说」「欢迎在评论区聊聊你的看法」「干货满满」等八股套话；拒绝空洞鸡汤与夸张标题党，用克制、具体、有回味的人话收束。'),
        f'【所属系列说明】\n{pd}' if (pd := (project_description or '').strip()) else '',
        intent_block,
        f'【参考资料】\n{mat}' if mat else '',
        f'【作者构思与发布讨论记录】\n{hist}' if hist else '',
        '【作品分镜】\n' + stable_json(storyboard),
        f'【已有候选摘要（请提供新视角或更锋利的表达，避免重复车轱辘话）】\n{existing_summary}' if existing_summary else '',
        f'【作者附加发布要求】\n{r}' if (r := (requirements or '').strip()) else '',
        focus_block,
        f'【本轮整理要求（最高优先级，请严格落实）】\n{inst}' if (inst := (instruction or '').strip()) else '',
    ])


def blind_reader_prompt(storyboard: dict[str, Any]) -> str:
    """Build strictly reader-facing blind-read prompt without creative intent, history, or page purpose."""
    reader_view = build_reader_facing_storyboard(storyboard)
    return _join([
        ('请完全以“第一次读到这篇漫画的普通好奇读者”视角，从第一页按顺序读到最后一页，'
         '只依据下方读者实际能看到的标题、副标题、画面场景、对白、屏幕文字与示意图作答，'
         '只返回符合 Schema 的严格 JSON。不要调用任何工具、不要绘图、不要运行命令。'),
        ('【请按以下 8 个问题如实反馈】\n'
         '1. perceived_story：你读完后，觉得这篇漫画整体在讲什么故事或观点？\n'
         '2. opening_question：开头有没有抛出让你好奇的问题？如果有，是什么？（没有可留空字符串）\n'
         '3. question_answered 与 answer_evidence：后面的页面有没有真正回答这个开头问题（yes / partial / no）？请给出具体页面依据。\n'
         '4. confusing_jumps：翻页或转场时，有没有让你觉得突兀、跳跃、不明白为什么突然换话题的地方？每条写出 page_key、description 与 evidence；若顺畅无跳跃请留空数组 []。\n'
         '5. missing_links：页面之间、案例之间或因果推理里，有没有缺少关键过渡与逻辑衔接的地方？每条写出 page_keys、description 与 evidence；若衔接清楚请留空数组 []。\n'
         '6. without_slogan_clear 与 without_slogan_note：如果遮掉结尾的口号、金句或总结句，只看前面展示的情节与例子，观点本身是否仍然清楚站得住（yes / partial / no）？请说明理由。\n'
         '7. reader_takeaway：合上漫画后，你真正记住并带走的收获是什么？\n'
         '8. drop_off_pages：哪几页最容易让你失去兴趣、觉得重复或想划走？没有可留空数组 []。\n'
         '重要原则：如实作答，不要为了显得专业而强行挑错；读起来清楚顺畅就正常肯定，相关问题数组留空即可。'),
        '【读者实际看到的漫画内容（按翻页顺序）】\n' + stable_json(reader_view),
    ])


def narrative_editorial_prompt(
    storyboard: dict[str, Any],
    blind_read: dict[str, Any],
    creative_intent: dict[str, Any] | None = None,
) -> str:
    """Build step-2 editorial review prompt comparing blind-read observations against storyboard and confirmed intent."""
    intent_text = _format_creative_intent(creative_intent)
    intent_block = (
        '【作者已确认的创作意图】\n' + intent_text
        if intent_text else
        '【作者已确认的创作意图】\n（作者当前尚未填写或确认创作意图；本轮 intent_alignment 必须填 "no_intent"，严禁自行编造创作意图。）'
    )
    return _join([
        ('你是一位专业、克制的知识漫画编辑。请对照下方的「第一步：陌生读者盲读反馈」、「当前分镜」与「作者已确认的创作意图（如有）」，'
         '给出清晰可执行的整篇叙事审查结论，只返回符合 Schema 的严格 JSON。不要调用任何工具、不要绘图、不要运行命令。'),
        ('【核心审查原则】\n'
         '- 叙事连贯性（narrative_coherence）与意图一致性（intent_alignment）必须分别独立评价，不可混为一谈：\n'
         '  * 如果故事本身读起来顺畅连贯、因果清楚，但读者理解到的主题、核心观点或收束已经偏离作者已确认的创作意图（或漏掉必须保留的关键对照、触碰了排除方向），'
         '必须标出 narrative_coherence="pass"、intent_alignment="drifted"、verdict="suggest_changes"，并在 issues 中明确指出偏离处与最小改法。\n'
         '  * 如果主题方向吻合但跨页跳跃、因果断层、开头问题没接住或全靠结尾金句硬拔，必须标出 narrative_coherence="needs_attention"、verdict="suggest_changes"。\n'
         '- 无已确认创作意图时：intent_alignment 必须填 "no_intent"，在 intent_alignment_summary 中如实说明未设创作意图，严禁替作者编造意图。\n'
         '- 允许直接通过：如果叙事连贯且未偏离已确认意图，可以直接给 verdict="pass" 且 issues=[]；严禁使用百分制评分或机械打分。\n'
         '- 聚焦高价值问题：issues 仅提炼 0 到 3 条最值得作者优先解决的实质问题（不堆砌细枝末节），每条必须给出基于盲读反馈或分镜的具体 evidence、对读者的实际影响（reader_impact）与可落地的最小改动建议（minimal_fix）；'
         'affected_pages 只能填写当前分镜中实际存在的 page_key。strengths 最多列出 4 条真正成立的优点。'),
        intent_block,
        '【第一步：陌生读者盲读反馈】\n' + stable_json(blind_read),
        '【当前分镜】\n' + stable_json(storyboard),
    ])


def work_finished_review_prompt(
    storyboard: dict[str, Any],
    inspected_pages: list[dict[str, Any]],
    missing_pages: list[dict[str, Any]],
    stale_pages: list[dict[str, Any]],
    creative_intent: dict[str, Any] | None = None,
    craft_rules: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
) -> str:
    """Build whole-work finished-image review prompt with explicit attachment mapping and coverage boundaries."""
    intent_text = _format_creative_intent(creative_intent)
    intent_block = (
        '【作者已确认的创作意图】\n' + intent_text
        if intent_text else
        '【作者已确认的创作意图】\n（作者当前尚未填写或确认创作意图；本轮 intent_alignment 必须填 "no_intent"，严禁自行编造创作意图。）'
    )
    attached_lines = [
        f'- 第 {idx} 张附图：页面 {item.get("page_key", "")}（页码：{item.get("page_mark", "")}，'
        f'类型：{"附页" if item.get("role") == "appendix" else "正文页"}，'
        f'{"已落后于当前分镜" if item.get("stale") else "与当前分镜一致"}）'
        for idx, item in enumerate(inspected_pages, 1)
    ]
    missing_lines = [
        f'- 页面 {item.get("page_key", "")}（页码：{item.get("page_mark", "")}）：尚未采用成稿图片（本轮未附图）'
        for item in missing_pages
    ]
    stale_lines = [
        f'- 页面 {item.get("page_key", "")}（页码：{item.get("page_mark", "")}）：当前采用画稿绘制自旧版分镜，可能与最新分镜文案或画面不完全一致'
        for item in stale_pages
    ]
    return _join([
        ('你是一位专业、克制的知识漫画主编。本轮已按阅读顺序直接附上该作品当前已采用的成稿图片，'
         '请务必基于实际看到的每一张附图，对照分镜与已确认创作意图完成整篇成稿图片复核，只返回符合 Schema 的严格 JSON。不要调用任何工具、不要绘图、不要运行命令。'),
        ('【成稿图片复核硬性准则】\n'
         '- 诚实看图边界：只对你实际看到的附图做画面判断；对于下方列出的未采用/缺页页面，本轮未附其画稿，严禁假装已经看过或核查过这些页面的画面。\n'
         '- 重点核查四个整篇维度：\n'
         '  1. 分镜核心意图与关键对照是否在实际绘制中落地，有没有把关键机制、情绪反差或对照画丢、画弱或画偏（intent_lost_in_drawing / missing_contrast）；\n'
         '  2. 跨页角色长相、年龄段、服饰与整体画风配色是否连贯统一（character_drift / style_drift）；\n'
         '  3. 封面/首屏标题、副标题与整篇实际画出来的故事是否一致（title_mismatch）；\n'
         '  4. 跨页叙事衔接与画面整体可读性（narrative_gap / readability）。\n'
         '- 叙事连贯性（narrative_coherence）、意图一致性（intent_alignment）与视觉一致性（visual_consistency）分别独立评价；'
         '无已确认创作意图时 intent_alignment 必须填 "no_intent"，严禁编造意图。\n'
         '- 允许直接通过（verdict="pass" 且 issues=[]），严禁百分制评分；仅提炼 0 到 3 条最值得优先返工的实质问题（忽略不影响理解的极微细节），'
         '每条须给出对应附图/页面的具体视觉证据（evidence）、读者影响（reader_impact）与最小返工建议（minimal_fix），affected_pages 仅填写当前分镜存在的 page_key。'),
        intent_block,
        format_craft_rules(craft_rules, heading='【已启用的创作与画面规则（整篇一致性参照）】'),
        '【已附上的成稿图片清单（按阅读顺序）】\n' + ('\n'.join(attached_lines) if attached_lines else '（无）'),
        '【未采用/缺失成稿的页面】\n' + (
            '\n'.join(missing_lines) + '\n（注意：上述页面未附图，严禁假装已核查其画稿。）'
            if missing_lines else '全部页面均已采用成稿并随本轮附上。'
        ),
        '【已落后于当前分镜的采用页】\n' + ('\n'.join(stale_lines) if stale_lines else '无过期已采用页。'),
        '【当前分镜原稿】\n' + stable_json(storyboard),
    ])
