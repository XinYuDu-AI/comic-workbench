"""Offline v1.0 browser E2E fixture: real WorkbenchApp + WorkbenchServer + synthetic backend."""

from __future__ import annotations

import json
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

PACKAGE = Path(__file__).resolve().parents[2]
if str(PACKAGE) not in sys.path:
    sys.path.insert(0, str(PACKAGE))

from comic_workbench.app import WorkbenchApp
from comic_workbench.backend import (
    ExecutionBackend,
    ExecutionError,
    ExecutionRequest,
    ExecutionResult,
)
from comic_workbench.models import extract_page_text_requirements, sha256_bytes
from comic_workbench.server import WorkbenchServer
from comic_workbench.text_check import REVIEW_CRITERIA


def make_fixture_spec(title: str = "图书馆目录的原理") -> dict[str, Any]:
    return {
        "title": title,
        "subtitle": "从索引卡片到数据库",
        "footer": "知识漫画工坊",
        "core_question": "为什么索引能让查找变快？",
        "art_direction": "暖白纸面手绘线稿，人物动作和书架环境清晰",
        "characters": [{"name": "馆长", "appearance": "蓝色围巾的图书管理员"}],
        "pages": [
            {
                "page_key": "p1",
                "role": "main",
                "subtitle": "",
                "page_label": "",
                "purpose": "用书架与索引卡片对比查找成本",
                "panels": [
                    {
                        "scene": "读者面对十排高大书架发愁，馆长指着目录柜",
                        "shot_focus": "中景双人",
                        "dialogue": [{"speaker": "馆长", "text": "目录卡片帮你快速定位书架"}],
                        "interface_label": "索引目录柜",
                        "screen_text": "SELECT shelf FROM catalog WHERE key = 'B-12'",
                        "diagram": {"rows": [{"items": ["目录卡片", "书架位置"]}]},
                    }
                ],
            },
            {
                "page_key": "app1",
                "role": "appendix",
                "subtitle": "一页总结",
                "page_label": "总结附页",
                "purpose": "回顾索引核心要点",
                "panels": [
                    {
                        "scene": "馆长在白板前总结两步查书流程",
                        "shot_focus": "全景白板",
                        "dialogue": [{"speaker": "馆长", "text": "先查索引再取书"}],
                        "interface_label": "要点回顾",
                        "screen_text": "O(log N)",
                        "diagram": {},
                    }
                ],
            },
        ],
    }


def render_png(path: Path, color: tuple[int, int, int], label: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (640, 860), color)
    draw = ImageDraw.Draw(img)
    draw.rectangle((24, 24, 616, 836), outline=(47, 39, 32), width=4)
    draw.text((48, 48), label, fill=(47, 39, 32))
    img.save(path, format="PNG")
    return path


class FixtureBackend(ExecutionBackend):
    """Deterministic synthetic ExecutionBackend with zero external network or Codex calls."""

    def __init__(self, spec_ref: dict[str, Any]) -> None:
        self._lock = threading.Lock()
        self._spec_ref = spec_ref
        self.requests: list[ExecutionRequest] = []
        self._img_seq = 0
        self._first_p1_checked = False
        self._revise_blocked_once = False
        self._page_by_sha: dict[str, str] = {}
        self._slow_active = 0
        self._cancel_events: dict[str, threading.Event] = {}

    def probe(self) -> dict[str, Any]:
        return {
            "ready": True,
            "runtime": "codex",
            "cli_version": "synthetic-1.0",
            "auth_mode": "chatgpt",
            "category": "ready",
            "message": "合成 Codex 已连接",
            "models": [
                {"id": "fixture-a", "name": "合成模型 A", "description": "快捷日常模型", "default": True},
                {"id": "fixture-b", "name": "合成模型 B", "description": "复杂任务最强模型", "default": False},
            ],
        }

    def start(self, request: ExecutionRequest, on_event: Any) -> ExecutionResult:
        with self._lock:
            self.requests.append(request)
        op = request.operation
        if op == "discussion":
            if "慢速思考进度测试" in request.prompt:
                on_event({"type": "progress", "phase": "thinking", "message": "正在梳理知识脉络与案例…"})
                time.sleep(0.8)
            current_turn = request.prompt.rsplit("【本轮作者发言】", 1)[-1]
            if "可停止流式回复测试" in current_turn:
                cancel_ev = threading.Event()
                with self._lock:
                    self._cancel_events[request.task_id] = cancel_ev
                try:
                    on_event({"type": "delta", "text": "已流式输出的前半段思路。"})
                    if cancel_ev.wait(timeout=10.0):
                        raise InterruptedError()
                    on_event({"type": "delta", "text": "后半段完整收尾。"})
                    return ExecutionResult(text="已流式输出的前半段思路。后半段完整收尾。", capabilities={"text"})
                finally:
                    with self._lock:
                        self._cancel_events.pop(request.task_id, None)
            if "长回复流式滚动测试" in current_turn:
                parts: list[str] = []
                for idx in range(1, 27):
                    chunk = (
                        f"### 第 {idx} 段机制拆解\n\n"
                        f"这是第 {idx} 段用于验证流式长回复滚动行为的详细说明："
                        "当创作助手逐段推送 Markdown 内容时，停留在底部的读者应当平滑跟随最新段落，"
                        "而主动向上回看前文细节的读者绝不应被自动拉回底部。\n\n"
                    )
                    parts.append(chunk)
                    on_event({"type": "delta", "text": chunk})
                    time.sleep(0.07)
                return ExecutionResult(text="".join(parts), capabilities={"text"})
            if "富文本表格与气泡测试" in current_turn:
                chunk1 = (
                    "##### 逐页结构与对比\n\n"
                    "1. 第 1 页：抛出痛点\n"
                    "   - 画面：十排高大书架与目录柜对比\n"
                    "   - 对白：~~逐排翻找太慢~~改用目录卡片定位\n"
                    "2. 第 2 页：揭示原理\n"
                    "   - 画面：索引卡片指向书架编号\n\n"
                )
                chunk2 = (
                    "核心指标对比如下：\n"
                    "| 方式 | 查找步数 | 适用场景 | 备注说明 |\n"
                    "| :--- | :---: | :---: | ---: |\n"
                    "| 顺序翻找 | `O(N)` | 小型书架 | 逐本检查耗时高 |\n"
                    "| **目录索引** | `O(log N)` | 万级馆藏 | 快速定位书架编号 |\n\n"
                    "~~~sql\n"
                    "SELECT shelf, drawer FROM catalog WHERE key = 'B-12';\n"
                    "~~~"
                )
                on_event({"type": "delta", "text": chunk1})
                time.sleep(0.3)
                on_event({"type": "delta", "text": chunk2})
                return ExecutionResult(text=chunk1 + chunk2, capabilities={"text"})
            if "【发布文案方向讨论模式】" in request.prompt:
                chunk1 = "从陌生读者刷到信息流的第一视角看，这条候选的钩子够直接，但还可以把「为什么不用逐页翻找」的反差再往前推半步。\n\n"
                chunk2 = "建议两条延伸方向：\n- **认知反差型**：先抛「查十排书架只要翻一张卡片」的画面感\n- **场景痛点型**：从数据库慢查询的真实焦虑切入，聊定后直接点下方「整理发布文案」落稿。"
                on_event({"type": "delta", "text": chunk1})
                on_event({"type": "delta", "text": chunk2})
                return ExecutionResult(text=chunk1 + chunk2, capabilities={"text"})
            if request.images:
                if "【本轮附带审阅画稿】" in request.prompt:
                    act = json.dumps({
                        "recommended_mode": "rewrite_and_redraw",
                        "positive_instruction": "第1格采用角色右后方 3/4 视角，翻盖笔记本仅内侧单面屏朝向角色、顶盖背面纯色空白，电源线接在机身左侧边。",
                        "storyboard_rewrite_instruction": "改写第1格机位为侧后方视角，明确单面屏幕朝内与左侧接口位置。",
                    }, ensure_ascii=False)
                    chunk1 = "看过附图了，根因是 **分镜机位描述冲突**（要求同时看到正面表情和屏幕内容，导致画面画成双屏）。\n\n"
                    chunk2 = f"建议先更新本页分镜的机位说明，再带正向约束干净重画。\n[[ACTION: {act}]]"
                    on_event({"type": "delta", "text": chunk1})
                    on_event({"type": "delta", "text": chunk2})
                    return ExecutionResult(text=chunk1 + chunk2, capabilities={"text"})
                count = len(request.images)
                chunk1 = f"已收到你发来的 {count} 张讨论图片！构图节奏和视觉元素都很清晰，我们可以直接顺着这个方向聊分镜。\n\n"
                chunk2 = "聊定后点下方「生成分镜」即可生成可编辑的结构化页面。"
                on_event({"type": "delta", "text": chunk1})
                on_event({"type": "delta", "text": chunk2})
                return ExecutionResult(text=chunk1 + chunk2, capabilities={"text"})
            if "【本轮讨论重点：聊选题" in request.prompt:
                chunk1 = "先收敛主选题，有 2 个很适合漫画讲透的角度：\n- 方向 A：为什么大家总觉得缓存越加越快，结果却踩坑？\n- 方向 B：一张图分清缓存穿透与击穿的差别。\n\n"
                chunk2 = "你更想先打哪个角度？确定后如果需要，我可以帮你查几个真实线上案例。"
                on_event({"type": "delta", "text": chunk1})
                on_event({"type": "delta", "text": chunk2})
                return ExecutionResult(text=chunk1 + chunk2, capabilities={"text"})
            if "【本轮讨论重点：查资料" in request.prompt:
                notes = json.dumps({
                    "title": "缓存失效关键事实",
                    "notes": "- 缓存穿透：查不存在的 key 绕过缓存直达数据库\n- 常用解法：空值缓存或布隆过滤器（来源：Redis 官方文档）",
                }, ensure_ascii=False)
                on_event({"type": "progress", "phase": "search", "message": "正在联网检索资料…", "detail": "Redis cache penetration"})
                chunk1 = "已为你联网核实缓存穿透的核心定义与经典解法，要点已整理在下方卡片中。\n"
                chunk2 = f"确认要保留的话，可以直接一键追加进「本篇参考材料」。\n[[RESEARCH_NOTES: {notes}]]\n[[TITLE: 缓存为什么会骗人]]"
                on_event({"type": "delta", "text": chunk1})
                on_event({"type": "delta", "text": chunk2})
                return ExecutionResult(text=chunk1 + chunk2, capabilities={"text", "search"})
            chunk1 = "好主意！建议定成 **《图书馆目录的原理》**，先用图书馆目录柜作最小例子：\n\n- 先查目录卡片定位书架\n"
            chunk2 = "- 再过渡到数据库 `SELECT` 索引\n[[TITLE: 图书馆目录的原理]]"
            on_event({"type": "delta", "text": chunk1})
            on_event({"type": "delta", "text": chunk2})
            return ExecutionResult(
                text=chunk1 + chunk2,
                capabilities={"text"},
            )
        if op == "storyboard":
            if "慢速分镜进度测试" in request.prompt:
                on_event({"type": "progress", "phase": "thinking", "message": "正在规划分镜格数与对白…"})
                time.sleep(0.8)
            props = (request.output_schema or {}).get("properties") or {}
            if "intent" in props and "note" in props:
                on_event({"type": "progress", "phase": "thinking", "message": "正在从讨论与分镜提炼候选创作意图…"})
                payload = {
                    "intent": {
                        "target_reader": "对检索原理好奇的普通读者",
                        "core_question": "为什么加了索引目录查找会变快？",
                        "thesis": "索引把逐排线性翻找变成按目录卡片直达书架。",
                        "reader_takeaway": "记住先查目录再直达书架的两步定位直觉。",
                        "opening_question": "十排高大书架里怎么一眼找到想要的那本书？",
                        "must_keep": ["十排书架逐排翻找与目录卡片定位的对比"],
                        "confirmed_decisions": ["用图书馆目录柜类比数据库索引"],
                        "exclusions": ["不堆砌底层 B+ 树指针公式"],
                    },
                    "note": "已根据讨论与分镜整理候选创作意图，请核对后再决定是否保存。",
                }
                return ExecutionResult(text=json.dumps(payload, ensure_ascii=False), capabilities={"text"})
            if "summary" in props and "page" in props:
                if "慢速单页改写测试" in request.prompt:
                    on_event({"type": "progress", "phase": "thinking", "message": "正在重构本页镜头与对白…"})
                    time.sleep(0.8)
                rewritten = make_fixture_spec()["pages"][0]
                rewritten["purpose"] = "改写后的本页叙事目标"
                return ExecutionResult(
                    text=json.dumps({"summary": "已按要求强化目录对比场景", "page": rewritten}, ensure_ascii=False),
                    capabilities={"text"},
                )
            spec = make_fixture_spec("合成生成分镜漫画")
            self._spec_ref["spec"] = spec
            return ExecutionResult(text=json.dumps(spec, ensure_ascii=False), capabilities={"text"})
        if op == "image":
            cancel_ev = threading.Event()
            with self._lock:
                self._cancel_events[request.task_id] = cancel_ev
                should_block = (
                    "触发命令拦截测试" in request.prompt and not self._revise_blocked_once
                )
                if should_block:
                    self._revise_blocked_once = True
                is_batch_early = "批绘单页先完测试" in request.prompt
                is_batch_p1 = is_batch_early and ("- 页面：p1 " in request.prompt)
                is_batch_fail_p2 = is_batch_early and ("- 页面：p2 " in request.prompt)
                is_batch_slow_app1 = is_batch_early and ("- 页面：app1 " in request.prompt)
                is_long_slow = "长时并发取消测试" in request.prompt
                is_slow = is_long_slow or ("慢速并发测试" in request.prompt)
                overlap_slow = (not is_slow) and (not is_batch_early) and (self._slow_active > 0)
                if is_slow:
                    self._slow_active += 1
            try:
                if should_block:
                    raise ExecutionError(
                        "助手在本阶段尝试执行终端命令或改动文件，工作台已自动拦下以保护你的文件。你可以直接点「重试」再试一次；若多次出现，建议换一个模型或补充更明确的画面要求。",
                        "policy_violation",
                        blocked_tool="commandExecution",
                        blocked_summary='/bin/zsh -lc "rm -rf ~"',
                    )
                if is_batch_fail_p2:
                    if cancel_ev.wait(timeout=0.35):
                        raise InterruptedError()
                    return ExecutionResult(
                        text="我先列一下第 2 页分镜草稿，暂未调用画图工具。",
                        artifacts=[],
                        capabilities={"text"},
                        image_attempts=0,
                    )
                if is_batch_p1 and cancel_ev.wait(timeout=0.25):
                    raise InterruptedError()
                if is_batch_slow_app1:
                    on_event({"type": "progress", "phase": "drawing", "message": "慢速绘制 app1 中…"})
                    if cancel_ev.wait(timeout=2.5):
                        raise InterruptedError()
                if is_slow or overlap_slow:
                    on_event({"type": "progress", "phase": "drawing", "message": "慢速并发绘制中…"})
                    wait_sec = 4.5 if is_long_slow else (1.8 if is_slow else 0.9)
                    if cancel_ev.wait(timeout=wait_sec):
                        raise InterruptedError()
                with self._lock:
                    self._img_seq += 1
                    seq = self._img_seq
                on_event({"type": "progress", "phase": "drawing", "message": f"正在绘制合成画稿 #{seq}"})
                palette = [(245, 236, 224), (232, 241, 235), (236, 234, 246), (248, 238, 226)]
                out = render_png(request.work_dir / f"synth_{seq}.png", palette[seq % len(palette)], f"Synthetic Page #{seq}")
                page_key = "app1" if ("app1" in request.prompt or "总结附页" in request.prompt) else "p1"
                with self._lock:
                    self._page_by_sha[sha256_bytes(out.read_bytes())] = page_key
                on_event({"type": "artifact", "path": str(out)})
                return ExecutionResult(text="drawn", artifacts=[out], capabilities={"image"}, image_attempts=1)
            finally:
                with self._lock:
                    self._cancel_events.pop(request.task_id, None)
                    if is_slow:
                        self._slow_active = max(0, self._slow_active - 1)
        if op == "text_read":
            spec = self._spec_ref["spec"]
            img_sha = sha256_bytes(request.images[0].read_bytes()) if request.images else ""
            with self._lock:
                page_key = self._page_by_sha.get(img_sha, "p1")
                inject_typo = (page_key == "p1") and (not self._first_p1_checked)
                if page_key == "p1":
                    self._first_p1_checked = True
            reqs = extract_page_text_requirements(spec, page_key)
            blocks = []
            for idx, item in enumerate(reqs, 1):
                txt = "目录卡片帮你快速找到书架" if (inject_typo and item["role"] == "dialogue") else item["text"]
                readable = "uncertain" if (inject_typo and item["role"] == "title") else "readable"
                blocks.append({
                    "id": f"b{idx}",
                    "text": txt,
                    "order": idx,
                    "readable": readable,
                    "speaker": item.get("speaker") or "",
                    "object_id": f"obj{idx}",
                    "panel": item.get("panel") or 0,
                    "region": item.get("role") or "unknown",
                })
            if inject_typo:
                blocks.append({
                    "id": "b_prompt",
                    "text": ">",
                    "order": len(blocks) + 1,
                    "readable": "readable",
                    "speaker": "",
                    "object_id": "obj_prompt",
                    "panel": 1,
                    "region": "screen",
                })
            return ExecutionResult(text=json.dumps({"blocks": blocks}, ensure_ascii=False), capabilities={"text"})
        if op == "review":
            props = (request.output_schema or {}).get("properties") or {}
            if "perceived_story" in props:
                on_event({"type": "progress", "phase": "blind_read", "message": "正在模拟陌生读者通读整篇分镜…"})
                payload = {
                    "perceived_story": "馆长用图书馆目录柜帮发愁的读者快速定位书架，并在附页回顾了两步查书流程。",
                    "opening_question": "十排高大书架里怎么快速找到想要的那本书？",
                    "question_answered": "yes",
                    "answer_evidence": "p1 展示了目录卡片定位书架，app1 总结了先查索引再取书。",
                    "confusing_jumps": [],
                    "missing_links": [
                        {
                            "page_keys": ["p1", "app1"],
                            "description": "从目录卡片到 O(log N) 复杂度之间略显跳跃",
                            "evidence": "app1 直接出现 O(log N) 屏幕文字",
                        }
                    ],
                    "without_slogan_clear": "yes",
                    "without_slogan_note": "书架与目录柜的对照画面本身已经说清核心原理。",
                    "reader_takeaway": "查目录卡片比逐排翻找快得多。",
                    "drop_off_pages": [],
                }
                return ExecutionResult(text=json.dumps(payload, ensure_ascii=False), capabilities={"text"})
            if "narrative_coherence_summary" in props:
                on_event({"type": "progress", "phase": "editorial", "message": "正在对照创作意图完成编辑审查…"})
                has_intent = "作者当前尚未填写或确认创作意图" not in request.prompt
                payload = {
                    "verdict": "suggest_changes",
                    "narrative_coherence": "needs_attention",
                    "narrative_coherence_summary": "整体起承自然，但第 1 页到总结附页的复杂度过渡可以更平滑。",
                    "intent_alignment": "pass" if has_intent else "no_intent",
                    "intent_alignment_summary": (
                        "紧扣图书馆目录对比主线，未偏离已确认创作意图。"
                        if has_intent
                        else "当前尚未设置创作意图，仅做独立叙事连贯性审查。"
                    ),
                    "summary": "陌生读者能看懂目录加速原理，建议在总结附页补充一句白话衔接 O(log N)。",
                    "strengths": ["第 1 页书架与目录柜对比直观易懂"],
                    "issues": [
                        {
                            "id": "nar-iss-1",
                            "category": "narrative_gap",
                            "where": "总结附页（app1）第 1 格",
                            "affected_pages": ["app1"],
                            "problem": "从目录卡片直接跳到 O(log N) 符号，非技术读者可能短暂卡顿。",
                            "evidence": "盲读反馈指出 p1 到 app1 之间缺少对符号的白话过渡。",
                            "reader_impact": "普通读者在结尾回顾时容易被术语分散注意力。",
                            "minimal_fix": "在 app1 对白中补一句「不用一本本翻，每次把范围折半」，再对应 O(log N)。",
                        }
                    ],
                }
                return ExecutionResult(text=json.dumps(payload, ensure_ascii=False), capabilities={"text"})
            if "visual_consistency" in props:
                on_event({"type": "progress", "phase": "reviewing", "message": f"正在核查 {len(request.images)} 张真实成稿图…"})
                has_intent = "作者当前尚未填写或确认创作意图" not in request.prompt
                payload = {
                    "verdict": "suggest_changes",
                    "narrative_coherence": "pass",
                    "intent_alignment": "pass" if has_intent else "no_intent",
                    "visual_consistency": "pass",
                    "summary": f"已核查 {len(request.images)} 张已采用成稿图，整体画风与角色外观保持统一。",
                    "strengths": ["馆长蓝色围巾与暖白纸面画风跨页一致"],
                    "issues": [
                        {
                            "id": "fin-iss-1",
                            "category": "readability",
                            "where": "第 1 页（p1）屏幕代码区",
                            "affected_pages": ["p1"],
                            "problem": "索引目录柜旁的 SQL 字号略紧凑，手机竖屏浏览时建议略微放大留白。",
                            "evidence": "基于第 1 张已采用成稿图观察，右下角屏幕框内文字密度偏高。",
                            "reader_impact": "移动端连贯滑屏阅读时需要停顿放大才能看清。",
                            "minimal_fix": "保持台词不变，适度放大屏幕区域或分行排版 SQL 语句。",
                        }
                    ],
                }
                return ExecutionResult(text=json.dumps(payload, ensure_ascii=False), capabilities={"text"})
            if "positive_instruction" in props:
                payload = {
                    "diagnosis": "第1格设备机位存在反面屏幕与接口错位问题。",
                    "recommended_mode": "clean_redraw",
                    "positive_instruction": "第1格采用角色右后方 3/4 视角，笔记本单面屏朝向角色、顶盖背面空白，充电线接在机身左侧边。",
                }
                return ExecutionResult(text=json.dumps(payload, ensure_ascii=False), capabilities={"text"})
            payload = {
                "summary": "合成五维度视觉复核通过。",
                "checks": [{"requirement": k, "status": "pass", "evidence": f"{k} 维度核对清晰"} for k in REVIEW_CRITERIA],
                "issues": [],
                "previous_issues": [],
            }
            return ExecutionResult(text=json.dumps(payload, ensure_ascii=False), capabilities={"text"})
        if op == "publication":
            if "慢速文案进度测试" in request.prompt:
                on_event({"type": "progress", "phase": "thinking", "message": "正在提炼作者观点与发布切入角度…"})
                time.sleep(0.9)
            payload = {
                "titles": [{"angle": f"角度 {i}", "text": f"合成标题 {i}"} for i in range(1, 4)],
                "bodies": [
                    {
                        "angle": f"角度 {i}",
                        "text": f"这是第 {i} 版合成发布正文，用图书馆索引卡片解释为什么目录能加速查找。",
                    }
                    for i in range(1, 4)
                ],
                "hashtags": [{"text": f"#知识漫画 #合成标签{i}"} for i in range(1, 4)],
            }
            return ExecutionResult(text=json.dumps(payload, ensure_ascii=False), capabilities={"text"})
        return ExecutionResult(text="{}", capabilities={"text"})

    def respond(self, task_id: str, request_id: str, answer: dict[str, Any]) -> None:
        return None

    def cancel(self, task_id: str) -> None:
        with self._lock:
            ev = self._cancel_events.get(task_id)
        if ev is not None:
            ev.set()


def main() -> None:
    root = Path(sys.argv[1]).resolve()
    if root.exists() and any(root.iterdir()):
        raise SystemExit("Fixture root must be empty")
    root.mkdir(parents=True, exist_ok=True)

    spec = make_fixture_spec("浏览器合成验收")
    spec_ref: dict[str, Any] = {"spec": spec}
    backend = FixtureBackend(spec_ref)
    app = WorkbenchApp(root, backend=backend)

    work = app.library.create_work(title="浏览器合成验收")
    app.chat.save_storyboard(work["id"], spec)
    app.pipeline.start_draw(work["id"], sync=True)
    # Adopt p1 candidate as well so ZIP export has adopted images immediately while retaining text_check diff
    detail = app.get_work_detail(work["id"])
    for p in detail["pages"]:
        if not p["adopted_candidate_id"] and p["candidates"]:
            app.pipeline.adopt_candidate(work["id"], p["page_key"], p["candidates"][0]["id"])

    token = secrets.token_urlsafe(32)
    server = WorkbenchServer(("127.0.0.1", 0), app, token)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    session = root / ".studio-session.json"
    session.write_text(json.dumps({"base": base, "url": f"{base}/#{token}", "token": token}), encoding="utf-8")
    session.chmod(0o600)
    (root / "fixture.json").write_text(json.dumps({"work": work["id"]}), encoding="utf-8")
    print("Synthetic browser fixture ready", flush=True)
    try:
        server.serve_forever()
    finally:
        (root / "execution-summary.json").write_text(
            json.dumps({"operations": [r.operation for r in backend.requests]}),
            encoding="utf-8",
        )
        server.server_close()
        app.close()
        session.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
