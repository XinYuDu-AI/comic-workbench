"""Pure domain models, storyboard validation, and deterministic hashing."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, NoReturn

PAGE_KEY_RE = re.compile(r"\A[a-z0-9][a-z0-9_-]{0,23}\Z")
MAX_STORYBOARD_PAGES = 16
_CODE_TOKENS = ("def ", "class ", "function ", "=>", "{", "};", "#!/")

TITLE_DISPLAY_MODES = ("first_page", "every_page", "none")
SUBTITLE_DISPLAY_MODES = ("page_override", "first_both", "global_only", "none")
DISCUSSION_FOCUS_MODES: tuple[str, ...] = ("auto", "topic", "research", "structure")
REASONING_EFFORTS: tuple[str, ...] = ("low", "medium", "high", "xhigh")
DRAW_REASONING_EFFORTS: tuple[str, ...] = ("", "low", "medium", "high")
CRAFT_RULE_SCOPES: tuple[str, ...] = ("storyboard_review", "all", "storyboard_draw", "review")
CRAFT_RULE_SOURCES: tuple[str, ...] = ("builtin", "manual", "distilled")
MAX_GLOBAL_CRAFT_RULES = 20
MAX_PROJECT_CRAFT_RULES = 10
MAX_DRAW_INJECTED_RULES = 3
MAX_DISABLED_RULE_IDS = 40
_CRAFT_RULE_ID_RE = re.compile(r"\A[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z")
LEGACY_TITLE_DISPLAY = "every_page"
LEGACY_SUBTITLE_DISPLAY = "page_override"

DEFAULT_CRAFT_RULES: tuple[dict[str, Any], ...] = (
    {
        "id": "builtin_panel_density_aspect",
        "title": "竖版 3～4 格与设备比例防拉伸",
        "scope": "storyboard_review",
        "enabled": True,
        "builtin": True,
        "source": "builtin",
        "content": (
            "竖版整页优先安排 3～4 格（最多 5 格时避免连续扁长横格硬塞人物+完整显示器+代码）；"
            "外接显示器保持约 16:9 正常比例，横向分格通过环境或人物填充两侧，"
            "或改用正对屏幕的无边框局部特写，严禁把显示器压扁拉长成超宽条。"
        ),
    },
    {
        "id": "builtin_desk_ergonomics_ots",
        "title": "电脑工位纵深与越肩不硬画手",
        "scope": "storyboard_review",
        "enabled": True,
        "builtin": True,
        "source": "builtin",
        "content": (
            "展示电脑或屏幕内容时二选一：①真肩后视角（人坐屏幕正前方，桌面纵深依次为显示器→居中键盘→右侧鼠标）；"
            "②屏幕局部特写（边框自然出画）。近距离越肩看代码默认将双手与键盘留在画外；"
            "严禁人贴边侧坐却屏幕正对读者、鼠标放键盘左侧、键盘放屏幕侧面，或只露边缘半个头却伸出正中完整双手。"
        ),
    },
    {
        "id": "builtin_static_pose_gesture",
        "title": "单格静态定格与无遮挡互动手势",
        "scope": "storyboard_review",
        "enabled": True,
        "builtin": True,
        "source": "builtin",
        "content": (
            "单格只写已完成态静态姿势，严禁写「拉椅子坐下」「边打字边转身」等跨瞬间连贯词，"
            "避免反手拧抓椅背等扭曲姿态；碰拳、击掌、递物等双人互动镜头拉远中景并让前景设备低位避让，"
            "确保肩、上臂、手肘与手腕连续可见。"
        ),
    },
)


def default_craft_rules() -> list[dict[str, Any]]:
    return [dict(r) for r in DEFAULT_CRAFT_RULES]


DEFAULT_SYSTEM_PROMPT = (
    "你是知识漫画创作伙伴，只走原生整页绘制路线。"
    "先通过具体场景与最小例子解释核心机制，由人物动作、环境与软件界面共同推进叙事，"
    "不画装饰头像配大段文字卡片。"
    "整页画面中的标题、气泡、界面与代码文字必须严格使用给定文案，"
    "确保中文、代码、数字与标点清晰可读。"
)

DEFAULT_SETTINGS: dict[str, Any] = {
    "codex_path": "", "model": "", "reasoning_effort": "high",
    "draw_reasoning_effort": "low",
    "system_prompt": DEFAULT_SYSTEM_PROMPT,
    "personal_prompt": "", "enable_visual_review": False, "enable_auto_repair": False,
    "draw_concurrency": 3,
    "default_title_display": "first_page",
    "default_subtitle_display": "page_override",
    "craft_rules": default_craft_rules(),
}

DEFAULT_PROJECT_SETTINGS: dict[str, Any] = {
    "characters": "", "palette": "", "text_style": "", "default_appendix": False,
    "default_title_display": "", "default_subtitle_display": "",
    "publication_counts": {"titles": 3, "bodies": 3, "hashtags": 3},
    "disabled_rule_ids": [],
    "craft_rules": [],
}

EMPTY_CREATIVE_INTENT: dict[str, Any] = {
    "target_reader": "",
    "core_question": "",
    "thesis": "",
    "reader_takeaway": "",
    "opening_question": "",
    "must_keep": [],
    "confirmed_decisions": [],
    "exclusions": [],
}

_INTENT_STR_FIELDS: tuple[tuple[str, int, str], ...] = (
    ("target_reader", 300, "目标读者"),
    ("core_question", 400, "核心问题"),
    ("thesis", 500, "作者真正想表达的观点"),
    ("reader_takeaway", 500, "读者最终应获得的收获"),
    ("opening_question", 400, "开头向读者提出的问题"),
)
_INTENT_LIST_FIELDS: tuple[tuple[str, str], ...] = (
    ("must_keep", "必须保留的关键情节与对照"),
    ("confirmed_decisions", "已确认的创作决定"),
    ("exclusions", "明确排除或不可偏离的方向"),
)


def stable_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _bad(msg: str) -> NoReturn:
    raise ValueError(msg)


def _str(obj: dict[str, Any], key: str, cap: int, label: str, req: bool = False) -> str:
    val = obj.get(key)
    if val is None:
        return _bad(f"{label}不能为空。") if req else ""
    if not isinstance(val, str):
        _bad(f"{label}必须是文字。")
    text = val.strip()
    if req and not text:
        _bad(f"{label}不能为空。")
    if len(text) > cap:
        _bad(f"{label}不能超过 {cap} 字。")
    return text


def _str_list(raw: Any, label: str) -> list[str]:
    if not isinstance(raw, list) or not all(isinstance(c, str) for c in raw):
        _bad(f"{label}必须是文字列表。")
    return [clean for c in raw if (clean := c.strip())]


def _norm_characters(raw: Any) -> list[dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 20:
        _bad("角色设定必须是列表，且不能超过 20 个。")
    out: list[dict[str, str]] = []
    for item in raw:
        if isinstance(item, str):
            name = item.strip()
            if not name or len(name) > 60:
                _bad("角色名称不能为空且不能超过 60 字。")
            out.append({"name": name, "appearance": ""})
        elif isinstance(item, dict):
            out.append({"name": _str(item, "name", 60, "角色名称", req=True),
                        "appearance": _str(item, "appearance", 300, "角色外观")})
        else:
            _bad("角色设定项必须是文字或对象。")
    return out


def _norm_diagram(raw: Any) -> dict[str, Any]:
    if raw is None or raw == {} or raw == []:
        return {}
    if isinstance(raw, list):
        items = _str_list(raw, "示意图条目")
        return {"rows": [{"items": items}]} if items else {}
    if not isinstance(raw, dict):
        _bad("示意图必须是对象或文字列表。")
    if "rows" in raw:
        if not isinstance(raw["rows"], list):
            _bad("示意图的 rows 必须是列表。")
        rows: list[dict[str, list[str]]] = []
        for row in raw["rows"]:
            if not isinstance(row, (dict, list)):
                _bad("示意图的每一行必须是包含 items 的对象或文字列表。")
            src = row.get("items", []) if isinstance(row, dict) else row
            if items := _str_list(src, "示意图行内容"):
                rows.append({"items": items})
        return {"rows": rows} if rows else {}
    if "items" in raw:
        items = _str_list(raw["items"], "示意图条目")
        return {"rows": [{"items": items}]} if items else {}
    _bad("示意图对象必须包含 rows 或 items。")


def _norm_dialogue(raw: Any) -> list[dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 12:
        _bad("对白必须是列表，且单格不能超过 12 条。")
    out: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            _bad("每条对白必须是包含 speaker 和 text 的对象。")
        out.append({"speaker": _str(item, "speaker", 60, "说话人"),
                    "text": _str(item, "text", 1000, "对白内容", req=True)})
    return out


def _norm_panel(raw: Any, pi: int, i: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        _bad(f"第 {pi} 页第 {i} 格必须是对象。")
    p = f"第 {pi} 页第 {i} 格"
    return {
        "scene": _str(raw, "scene", 1000, f"{p}画面场景", req=True),
        "shot_focus": _str(raw, "shot_focus", 300, f"{p}镜头焦点"),
        "dialogue": _norm_dialogue(raw.get("dialogue")),
        "screen_text": _str(raw, "screen_text", 2000, f"{p}屏幕文字"),
        "interface_label": _str(raw, "interface_label", 300, f"{p}界面标签"),
        "diagram": _norm_diagram(raw.get("diagram")),
    }


def _resolve_page_keys(raw_pages: list[Any]) -> list[str]:
    used: set[str] = set()
    explicit: list[str | None] = []
    for idx, page in enumerate(raw_pages, 1):
        if not isinstance(page, dict):
            _bad(f"第 {idx} 页必须是对象。")
        rk = page.get("page_key")
        if rk is None or rk == "":
            explicit.append(None)
        elif not isinstance(rk, str) or not PAGE_KEY_RE.fullmatch(rk):
            _bad(f"第 {idx} 页的页面标识「{rk}」格式不正确。")
        elif rk in used:
            _bad(f"页面标识「{rk}」重复，请确保每页标识唯一。")
        else:
            used.add(rk)
            explicit.append(rk)
    keys, seq = [], 1
    for key in explicit:
        if key is None:
            while f"p{seq}" in used:
                seq += 1
            key = f"p{seq}"
            used.add(key)
        keys.append(key)
    return keys


def _enum_opt(
    obj: dict[str, Any], key: str, allowed: tuple[str, ...], default: str, label: str,
) -> str:
    val = obj.get(key)
    if val is None:
        return default
    if not isinstance(val, str) or val not in allowed:
        opts = "、".join(allowed)
        _bad(f"{label}只能是 {opts}。")
    return val


def validate_storyboard(spec: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(spec, dict):
        _bad("分镜必须是对象。")
    raw_pages = spec.get("pages")
    if not isinstance(raw_pages, list) or not (1 <= len(raw_pages) <= MAX_STORYBOARD_PAGES):
        _bad(f"分镜页数必须在 1 到 {MAX_STORYBOARD_PAGES} 页之间。")
    pages: list[dict[str, Any]] = []
    for idx, (page, key) in enumerate(zip(raw_pages, _resolve_page_keys(raw_pages)), 1):
        role = "main" if page.get("role", "main") is None else page.get("role", "main")
        if role not in ("main", "appendix"):
            _bad(f"第 {idx} 页类型只能是 main 或 appendix。")
        raw_panels = page.get("panels")
        if not isinstance(raw_panels, list) or not (1 <= len(raw_panels) <= 12):
            _bad(f"第 {idx} 页的分格数量必须在 1 到 12 格之间。")
        pages.append({
            "page_key": key, "role": role,
            "subtitle": _str(page, "subtitle", 160, f"第 {idx} 页副标题"),
            "page_label": _str(page, "page_label", 40, f"第 {idx} 页页码标签"),
            "purpose": _str(page, "purpose", 400, f"第 {idx} 页目标"),
            "panels": [_norm_panel(p, idx, i) for i, p in enumerate(raw_panels, 1)],
        })
    return {
        "title": _str(spec, "title", 120, "标题", req=True),
        "subtitle": _str(spec, "subtitle", 160, "副标题"),
        "title_display": _enum_opt(
            spec, "title_display", TITLE_DISPLAY_MODES, LEGACY_TITLE_DISPLAY, "主标题显示方式",
        ),
        "subtitle_display": _enum_opt(
            spec, "subtitle_display", SUBTITLE_DISPLAY_MODES, LEGACY_SUBTITLE_DISPLAY, "副标题显示方式",
        ),
        "footer": _str(spec, "footer", 160, "页脚"),
        "core_question": _str(spec, "core_question", 400, "核心问题"),
        "art_direction": _str(spec, "art_direction", 1000, "画面风格"),
        "characters": _norm_characters(spec.get("characters")),
        "pages": pages,
    }


def effective_subtitle(spec: dict[str, Any], page: dict[str, Any]) -> str:
    p_sub = str(page.get("subtitle") or "").strip()
    return p_sub or str(spec.get("subtitle") or "").strip()


def effective_page_header(spec: dict[str, Any], page_key: str) -> dict[str, Any]:
    norm = validate_storyboard(spec)
    page = _find_page(norm, page_key)
    first_main_key = next(
        (p["page_key"] for p in norm["pages"] if p["role"] == "main"),
        norm["pages"][0]["page_key"],
    )
    is_first = page_key == first_main_key
    td, sd = norm["title_display"], norm["subtitle_display"]
    if td == "every_page":
        title = norm["title"]
    elif td == "first_page":
        title = norm["title"] if is_first else ""
    else:
        title = ""

    g_sub, p_sub = norm["subtitle"], page["subtitle"]
    subtitles: list[str] = []
    if sd == "page_override":
        if s := (p_sub or g_sub):
            subtitles = [s]
    elif sd == "first_both":
        if is_first:
            for s in (g_sub, p_sub):
                if s and s not in subtitles:
                    subtitles.append(s)
        elif p_sub:
            subtitles = [p_sub]
    elif sd == "global_only" and g_sub:
        subtitles = [g_sub]

    return {
        "title": title,
        "subtitles": subtitles,
        "title_display": td,
        "subtitle_display": sd,
        "is_first": is_first,
    }


def page_display_marks(spec: dict[str, Any]) -> dict[str, str]:
    norm = validate_storyboard(spec)
    total_main = sum(1 for p in norm["pages"] if p["role"] == "main")
    marks, main_idx = {}, 0
    for page in norm["pages"]:
        if page["role"] == "main":
            main_idx += 1
            marks[page["page_key"]] = f"{main_idx}/{total_main}"
        else:
            marks[page["page_key"]] = page["page_label"] or "附页"
    return marks


def storyboard_sha256(spec: dict[str, Any]) -> str:
    return sha256_text(stable_json(validate_storyboard(spec)))


def _find_page(norm: dict[str, Any], page_key: str) -> dict[str, Any]:
    for page in norm["pages"]:
        if page["page_key"] == page_key:
            return page
    _bad(f"分镜中找不到页面「{page_key}」。")


def page_manuscript_sha256(spec: dict[str, Any], page_key: str) -> str:
    norm = validate_storyboard(spec)
    page = _find_page(norm, page_key)
    hdr = effective_page_header(norm, page_key)
    fields = ("role", "subtitle", "page_label", "purpose", "panels")
    payload: dict[str, Any] = {
        "title": hdr["title"],
        "subtitle": hdr["subtitles"][0] if len(hdr["subtitles"]) == 1 else "",
        "footer": norm["footer"],
        "art_direction": norm["art_direction"],
        "characters": norm["characters"],
        "page_mark": page_display_marks(norm)[page_key],
        "page": {k: page[k] for k in fields},
    }
    if len(hdr["subtitles"]) > 1:
        payload["subtitles"] = hdr["subtitles"]
    return sha256_text(stable_json(payload))


def extract_page_text_requirements(spec: dict[str, Any], page_key: str) -> list[dict[str, Any]]:
    norm = validate_storyboard(spec)
    page = _find_page(norm, page_key)
    mark = page_display_marks(norm)[page_key]
    hdr = effective_page_header(norm, page_key)
    items: list[dict[str, Any]] = []

    def add(iid: str, kind: str, text: str, src: str,
            *, speaker: str = "", panel: int = 0, role: str = "", line: int = 0) -> None:
        if clean := text.strip():
            items.append({"id": iid, "kind": kind, "text": clean, "source": src,
                          "speaker": speaker, "panel": panel, "role": role, "line": line})

    if hdr["title"]:
        add("title", "prose", hdr["title"], "title", role="title")
    add("footer", "prose", norm["footer"], "footer", role="footer")
    add("page_mark", "data", mark, "page_mark", role="page_mark")
    subs = hdr["subtitles"]
    if len(subs) == 1:
        add("subtitle", "prose", subs[0], "subtitle", role="subtitle")
    elif len(subs) == 2:
        add("global_subtitle", "prose", subs[0], "global_subtitle", role="subtitle")
        add("subtitle", "prose", subs[1], "subtitle", role="subtitle")
    for pi, panel in enumerate(page["panels"], 1):
        for li, dlg in enumerate(panel["dialogue"], 1):
            add(f"p{pi}_d{li}", "prose", dlg["text"], f"panel_{pi}.dialogue_{li}",
                speaker=dlg["speaker"], panel=pi, role="dialogue", line=li)
        add(f"p{pi}_interface", "screen", panel["interface_label"],
            f"panel_{pi}.interface_label", panel=pi, role="interface")
        if st := panel["screen_text"]:
            kind = "code" if any(t in st for t in _CODE_TOKENS) else "screen"
            add(f"p{pi}_screen", kind, st, f"panel_{pi}.screen_text",
                panel=pi, role="screen")
        for ri, row in enumerate(panel["diagram"].get("rows", []), 1):
            for ci, cell in enumerate(row.get("items", []), 1):
                add(f"p{pi}_diag_{ri}_{ci}", "data", cell,
                    f"panel_{pi}.diagram_{ri}_{ci}", panel=pi, role="diagram", line=ci)
    return items


def _norm_intent_list(raw: Any, label: str) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        _bad(f"{label}必须是文字列表。")
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            _bad(f"{label}的每一项必须是文字。")
        clean = item.strip()
        if not clean:
            continue
        if len(clean) > 300:
            _bad(f"{label}的单条内容不能超过 300 字。")
        if clean not in seen:
            seen.add(clean)
            out.append(clean)
    if len(out) > 12:
        _bad(f"{label}最多只能保留 12 条。")
    return out


def validate_creative_intent(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        _bad("创作意图必须是对象。")
    out: dict[str, Any] = {}
    for key, cap, label in _INTENT_STR_FIELDS:
        out[key] = _str(raw, key, cap, label)
    for key, label in _INTENT_LIST_FIELDS:
        out[key] = _norm_intent_list(raw.get(key), label)
    return out


def is_empty_creative_intent(intent: dict[str, Any] | None) -> bool:
    if intent is None:
        return True
    norm = validate_creative_intent(intent)
    return not any(norm.values())


def creative_intent_sha256(intent: dict[str, Any] | None) -> str:
    if intent is None:
        return ""
    norm = validate_creative_intent(intent)
    return "" if not any(norm.values()) else sha256_text(stable_json(norm))


def publication_digest(
    storyboard_sha256: str,
    adopted_pages: list[list[str]],
    intent_sha256: str = "",
) -> str:
    payload: dict[str, Any] = {
        "storyboard_sha256": storyboard_sha256,
        "adopted_pages": adopted_pages,
    }
    if intent_sha256:
        payload["intent_sha256"] = intent_sha256
    return sha256_text(stable_json(payload))


def build_reader_facing_storyboard(spec: dict[str, Any]) -> dict[str, Any]:
    """Return strictly reader-visible storyboard pages without hidden intent, core_question, or purpose."""
    norm = validate_storyboard(spec)
    marks = page_display_marks(norm)
    pages: list[dict[str, Any]] = []
    for page in norm["pages"]:
        pk = page["page_key"]
        hdr = effective_page_header(norm, pk)
        panels: list[dict[str, Any]] = []
        for idx, panel in enumerate(page["panels"], 1):
            diag_rows = panel["diagram"].get("rows", []) if panel["diagram"] else []
            panels.append({
                "panel": idx,
                "scene": panel["scene"],
                "shot_focus": panel["shot_focus"],
                "dialogue": [
                    {"speaker": d["speaker"], "text": d["text"]}
                    for d in panel["dialogue"]
                ],
                "interface_label": panel["interface_label"],
                "screen_text": panel["screen_text"],
                "diagram": (
                    {"rows": [{"items": list(r["items"])} for r in diag_rows]}
                    if diag_rows
                    else {}
                ),
            })
        pages.append({
            "page_key": pk,
            "role": page["role"],
            "page_mark": marks[pk],
            "visible_title": hdr["title"],
            "visible_subtitles": list(hdr["subtitles"]),
            "footer": norm["footer"],
            "panels": panels,
        })
    return {"pages": pages}


def adopted_pages_fingerprint(adopted_items: list[dict[str, Any]]) -> str:
    """Compute a stable SHA-256 fingerprint over ordered [page_key, candidate_id, image_sha256] triples."""
    if not adopted_items:
        return ""
    rows = [
        [
            str(item.get("page_key") or ""),
            str(item.get("candidate_id") or ""),
            str(item.get("image_sha256") or ""),
        ]
        for item in adopted_items
    ]
    return sha256_text(stable_json(rows))


def validate_craft_rules(
    raw: Any,
    *,
    max_items: int = MAX_GLOBAL_CRAFT_RULES,
    allow_builtin: bool = True,
) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        _bad("规则清单必须是列表。")
    if len(raw) > max_items:
        _bad(f"规则数量不能超过 {max_items} 条。")
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            _bad("每条规则必须是对象。")
        title = _str(item, "title", 40, "规则标题", req=True)
        content = _str(item, "content", 400, "规则内容", req=True)
        raw_scope = item.get("scope", "storyboard_review")
        if not isinstance(raw_scope, str) or raw_scope.strip() not in CRAFT_RULE_SCOPES:
            _bad("规则适用阶段只能是 storyboard_review、all、storyboard_draw 或 review。")
        scope = raw_scope.strip()
        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            _bad("规则开关必须是布尔值。")
        builtin_raw = item.get("builtin", False)
        if not isinstance(builtin_raw, bool):
            _bad("规则 builtin 标记必须是布尔值。")
        builtin = builtin_raw if allow_builtin else False
        raw_source = item.get("source", "builtin" if builtin else "manual")
        if not isinstance(raw_source, str) or raw_source.strip() not in CRAFT_RULE_SOURCES:
            _bad("规则来源只能是 builtin、manual 或 distilled。")
        source = raw_source.strip()
        if not allow_builtin and source == "builtin":
            source = "manual"
        raw_id = item.get("id", "")
        if not isinstance(raw_id, str):
            _bad("规则编号必须是文字。")
        rid = raw_id.strip()
        if not rid:
            rid = f"rule_{sha256_text(f'{title}|{content}')[:12]}"
        elif not _CRAFT_RULE_ID_RE.fullmatch(rid):
            _bad("规则编号格式无效。")
        if rid in seen_ids:
            _bad(f"规则编号「{rid}」重复。")
        seen_ids.add(rid)
        out.append({
            "id": rid,
            "title": title,
            "scope": scope,
            "enabled": enabled,
            "builtin": builtin,
            "source": source,
            "content": content,
        })
    return out


def validate_disabled_rule_ids(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        _bad("项目禁用规则列表必须是数组。")
    if len(raw) > MAX_DISABLED_RULE_IDS:
        _bad(f"项目禁用规则不能超过 {MAX_DISABLED_RULE_IDS} 条。")
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            _bad("项目禁用规则编号必须是文字。")
        rid = item.strip()
        if not rid:
            continue
        if not _CRAFT_RULE_ID_RE.fullmatch(rid):
            _bad("项目禁用规则编号格式无效。")
        if rid not in seen:
            seen.add(rid)
            out.append(rid)
    return out


def normalize_project_settings(raw: Any) -> dict[str, Any]:
    """Safely parse project settings JSON string or dict into a fresh normalized dict."""
    base: dict[str, Any] = {
        **DEFAULT_PROJECT_SETTINGS,
        "publication_counts": dict(DEFAULT_PROJECT_SETTINGS["publication_counts"]),
        "disabled_rule_ids": [],
        "craft_rules": [],
    }
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            parsed = {}
    elif isinstance(raw, dict):
        parsed = raw
    else:
        parsed = {}
    if not isinstance(parsed, dict):
        return base
    out: dict[str, Any] = {
        **base,
        **{
            k: v
            for k, v in parsed.items()
            if k in base and k not in ("publication_counts", "disabled_rule_ids", "craft_rules")
        },
    }
    if not isinstance(out.get("default_title_display"), str) or out["default_title_display"] not in ("", *TITLE_DISPLAY_MODES):
        out["default_title_display"] = ""
    if not isinstance(out.get("default_subtitle_display"), str) or out["default_subtitle_display"] not in ("", *SUBTITLE_DISPLAY_MODES):
        out["default_subtitle_display"] = ""
    if isinstance(counts := parsed.get("publication_counts"), dict):
        out["publication_counts"] = {
            k: counts[k] if type(counts.get(k)) is int and 1 <= counts[k] <= 6 else base["publication_counts"][k]
            for k in ("titles", "bodies", "hashtags")
        }
    if "disabled_rule_ids" in parsed:
        try:
            out["disabled_rule_ids"] = validate_disabled_rule_ids(parsed["disabled_rule_ids"])
        except ValueError:
            out["disabled_rule_ids"] = []
    if "craft_rules" in parsed:
        try:
            out["craft_rules"] = validate_craft_rules(
                parsed["craft_rules"], max_items=MAX_PROJECT_CRAFT_RULES, allow_builtin=False
            )
        except ValueError:
            out["craft_rules"] = []
    return out


def _rule_matches_stage(scope: str, stage: str) -> bool:
    if stage == "all":
        return True
    if stage == "image":
        return scope in ("all", "storyboard_draw")
    if stage in ("storyboard", "storyboard_draw"):
        return scope in ("storyboard_review", "all", "storyboard_draw")
    if stage == "review":
        return scope in ("storyboard_review", "all", "review")
    return True


def resolve_craft_rules(
    global_rules: Any,
    project_settings: dict[str, Any] | None = None,
    *,
    stage: str = "all",
    max_items: int | None = None,
) -> list[dict[str, Any]]:
    """Merge enabled global rules (excluding project-disabled IDs) with enabled project rules for one stage."""
    ps = project_settings if isinstance(project_settings, dict) else {}
    disabled = {
        str(x).strip()
        for x in (ps.get("disabled_rule_ids") or ())
        if isinstance(x, str) and x.strip()
    }
    def _pick(src: Any, *, skip_disabled: bool) -> list[dict[str, Any]]:
        if not isinstance(src, (list, tuple)):
            return []
        picked: list[dict[str, Any]] = []
        for rule in src:
            if not isinstance(rule, dict) or not rule.get("enabled", True):
                continue
            rid = str(rule.get("id") or "").strip()
            if skip_disabled and rid and rid in disabled:
                continue
            scope = str(rule.get("scope") or "storyboard_review").strip() or "storyboard_review"
            if _rule_matches_stage(scope, stage):
                picked.append(dict(rule))
        return picked

    g_picked = _pick(global_rules, skip_disabled=True)
    p_picked = _pick(ps.get("craft_rules") or (), skip_disabled=False)
    # For native image drawing, prioritize explicit project hard constraints and cap count to avoid prompt bloat
    if stage == "image":
        out = p_picked + g_picked
        cap = MAX_DRAW_INJECTED_RULES if max_items is None else max_items
        return out[: max(0, cap)]
    out = g_picked + p_picked
    return out[: max(0, max_items)] if max_items is not None else out
