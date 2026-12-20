"""Unit tests for v1.0 pure domain models and structured SQLite database."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent
if str(PACKAGE) not in sys.path:
    sys.path.insert(0, str(PACKAGE))

from comic_workbench.db import (
    ConflictError,
    Database,
    NotFoundError,
    SchemaIncompatibleError,
    atomic_write_bytes,
    atomic_write_text,
    new_id,
    now_iso,
)
from comic_workbench.models import (
    DEFAULT_PROJECT_SETTINGS,
    DEFAULT_SETTINGS,
    DEFAULT_SYSTEM_PROMPT,
    EMPTY_CREATIVE_INTENT,
    LEGACY_SUBTITLE_DISPLAY,
    LEGACY_TITLE_DISPLAY,
    MAX_STORYBOARD_PAGES,
    REASONING_EFFORTS,
    SUBTITLE_DISPLAY_MODES,
    TITLE_DISPLAY_MODES,
    adopted_pages_fingerprint,
    build_reader_facing_storyboard,
    creative_intent_sha256,
    effective_page_header,
    effective_subtitle,
    extract_page_text_requirements,
    is_empty_creative_intent,
    page_display_marks,
    page_manuscript_sha256,
    publication_digest,
    sha256_bytes,
    sha256_text,
    stable_json,
    storyboard_sha256,
    validate_creative_intent,
    validate_storyboard,
)


def _sample_spec() -> dict:
    return {
        "title": "为什么缓存会穿透",
        "subtitle": "三分钟看懂空值查询",
        "footer": "知识漫画实验室",
        "core_question": "请求查不到数据时，为什么数据库会突然被打满？",
        "art_direction": "清爽手绘技术漫画风，浅灰暖白底色",
        "characters": [
            {"name": "阿哲", "appearance": "戴黑框眼镜，穿浅蓝卫衣"},
            "小琳",
        ],
        "pages": [
            {
                "page_key": "p1",
                "role": "main",
                "purpose": "展示缓存穿透现象",
                "panels": [
                    {
                        "scene": "阿哲盯着飙红的数据库监控大屏",
                        "shot_focus": "监控曲线与人物表情",
                        "dialogue": [
                            {"speaker": "阿哲", "text": "缓存命中率怎么掉到 10% 了？"},
                            {"speaker": "小琳", "text": "全是查不存在 ID 的请求！"},
                        ],
                        "interface_label": "监控面板 · DB QPS",
                        "screen_text": "QPS: 9820 / ERR: 0",
                        "diagram": ["用户请求", "缓存未命中", "直击数据库"],
                    },
                    {
                        "scene": "小琳在白板旁指着代码片段解释",
                        "screen_text": "def get_user(uid):\n    return cache.get(uid)",
                        "diagram": {
                            "rows": [
                                {"items": ["布隆过滤器", "缓存空对象"]},
                                {"items": ["拦截非法 ID", "短期兜底"]},
                            ]
                        },
                    },
                ],
            },
            {
                "page_key": "p2",
                "role": "main",
                "subtitle": "两种常见解法对比",
                "purpose": "总结解决方案",
                "panels": [
                    {
                        "scene": "阿哲在终端开启空值缓存后曲线回落",
                        "dialogue": [{"speaker": "阿哲", "text": "QPS 终于稳住了。"}],
                        "diagram": {"items": ["请求", "命中空值", "立即返回"]},
                    }
                ],
            },
        ],
    }


class TestModels(unittest.TestCase):
    def test_defaults_and_hashing_helpers(self) -> None:
        self.assertEqual(MAX_STORYBOARD_PAGES, 16)
        self.assertIn("原生整页", DEFAULT_SYSTEM_PROMPT)
        self.assertEqual(DEFAULT_SETTINGS["system_prompt"], DEFAULT_SYSTEM_PROMPT)
        self.assertFalse(DEFAULT_SETTINGS["enable_visual_review"])
        self.assertFalse(DEFAULT_SETTINGS["enable_auto_repair"])
        self.assertEqual(DEFAULT_SETTINGS["draw_concurrency"], 3)
        self.assertEqual(DEFAULT_SETTINGS["reasoning_effort"], "high")
        self.assertEqual(REASONING_EFFORTS, ("low", "medium", "high", "xhigh"))
        self.assertNotIn("ultra", REASONING_EFFORTS)
        self.assertEqual(DEFAULT_SETTINGS["default_title_display"], "first_page")
        self.assertEqual(DEFAULT_SETTINGS["default_subtitle_display"], "page_override")
        self.assertEqual(DEFAULT_PROJECT_SETTINGS["default_title_display"], "")
        self.assertEqual(DEFAULT_PROJECT_SETTINGS["default_subtitle_display"], "")
        self.assertEqual(TITLE_DISPLAY_MODES, ("first_page", "every_page", "none"))
        self.assertEqual(SUBTITLE_DISPLAY_MODES, ("page_override", "first_both", "global_only", "none"))
        self.assertEqual(LEGACY_TITLE_DISPLAY, "every_page")
        self.assertEqual(LEGACY_SUBTITLE_DISPLAY, "page_override")
        self.assertEqual(
            DEFAULT_PROJECT_SETTINGS["publication_counts"],
            {"titles": 3, "bodies": 3, "hashtags": 3},
        )
        self.assertEqual(stable_json({"b": 1, "a": "中"}), '{"a":"中","b":1}')
        self.assertEqual(sha256_text("abc"), sha256_bytes(b"abc"))

    def test_validate_storyboard_normalizes_and_deep_copies(self) -> None:
        raw = _sample_spec()
        norm = validate_storyboard(raw)
        self.assertEqual(
            norm["characters"],
            [
                {"name": "阿哲", "appearance": "戴黑框眼镜，穿浅蓝卫衣"},
                {"name": "小琳", "appearance": ""},
            ],
        )
        # Diagram normalized from list, dict.rows, and dict.items
        self.assertEqual(
            norm["pages"][0]["panels"][0]["diagram"],
            {"rows": [{"items": ["用户请求", "缓存未命中", "直击数据库"]}]},
        )
        self.assertEqual(
            norm["pages"][1]["panels"][0]["diagram"],
            {"rows": [{"items": ["请求", "命中空值", "立即返回"]}]},
        )
        # Idempotent and detached from original
        self.assertEqual(validate_storyboard(norm), norm)
        raw["title"] = "改写原对象"
        self.assertEqual(norm["title"], "为什么缓存会穿透")

    def test_validate_storyboard_auto_page_keys_avoid_collisions(self) -> None:
        spec = {
            "title": "自动编号测试",
            "pages": [
                {"panels": [{"scene": "第一页场景"}]},
                {"page_key": "p1", "panels": [{"scene": "显式占用 p1"}]},
                {"panels": [{"scene": "第三页场景"}]},
            ],
        }
        norm = validate_storyboard(spec)
        self.assertEqual(
            [p["page_key"] for p in norm["pages"]],
            ["p2", "p1", "p3"],
        )

    def test_validate_storyboard_rejects_invalid_inputs(self) -> None:
        # Missing title
        bad = _sample_spec()
        bad["title"] = "   "
        with self.assertRaises(ValueError):
            validate_storyboard(bad)

        # 0 pages and > MAX_STORYBOARD_PAGES (17) rejected; 1, 8, and 16 pages accepted
        bad = _sample_spec()
        bad["pages"] = []
        with self.assertRaisesRegex(ValueError, "1 到 16 页"):
            validate_storyboard(bad)

        for ok_count in (1, 8, MAX_STORYBOARD_PAGES):
            ok_spec = _sample_spec()
            ok_spec["pages"] = [
                {"page_key": f"p{i}", "role": "main", "panels": [{"scene": f"第 {i} 页场景"}]}
                for i in range(1, ok_count + 1)
            ]
            norm_ok = validate_storyboard(ok_spec)
            self.assertEqual(len(norm_ok["pages"]), ok_count)
            marks = page_display_marks(norm_ok)
            self.assertEqual(marks["p1"], f"1/{ok_count}")
            self.assertEqual(marks[f"p{ok_count}"], f"{ok_count}/{ok_count}")

        bad = _sample_spec()
        bad["pages"] = [{"panels": [{"scene": f"s{i}"}]} for i in range(MAX_STORYBOARD_PAGES + 1)]
        with self.assertRaisesRegex(ValueError, "1 到 16 页"):
            validate_storyboard(bad)

        # > 12 panels
        bad = _sample_spec()
        bad["pages"][0]["panels"] = [{"scene": f"s{i}"} for i in range(13)]
        with self.assertRaises(ValueError):
            validate_storyboard(bad)

        # Duplicate page_keys
        bad = _sample_spec()
        bad["pages"][1]["page_key"] = "p1"
        with self.assertRaises(ValueError):
            validate_storyboard(bad)

        # Bad page_key pattern (including trailing newline)
        for bad_key in ("Invalid Key!", "p1\n", "_p1", "p1/2"):
            bad = _sample_spec()
            bad["pages"][0]["page_key"] = bad_key
            with self.assertRaises(ValueError, msg=f"should reject {bad_key!r}"):
                validate_storyboard(bad)

        # Bad role
        bad = _sample_spec()
        bad["pages"][0]["role"] = "cover"
        with self.assertRaises(ValueError):
            validate_storyboard(bad)

        # Empty dialogue text
        bad = _sample_spec()
        bad["pages"][0]["panels"][0]["dialogue"] = [{"speaker": "阿哲", "text": "  "}]
        with self.assertRaises(ValueError):
            validate_storyboard(bad)

        # Invalid diagram object
        bad = _sample_spec()
        bad["pages"][0]["panels"][0]["diagram"] = {"other": ["x"]}
        with self.assertRaises(ValueError):
            validate_storyboard(bad)

    def test_page_display_marks_and_manuscript_hashing(self) -> None:
        spec = _sample_spec()
        self.assertEqual(page_display_marks(spec), {"p1": "1/2", "p2": "2/2"})

        p1_hash_before = page_manuscript_sha256(spec, "p1")
        p2_hash_before = page_manuscript_sha256(spec, "p2")
        sb_hash_before = storyboard_sha256(spec)

        # Add default appendix and custom-labeled appendix
        with_appendix = _sample_spec()
        with_appendix["pages"].append({
            "page_key": "app1",
            "role": "appendix",
            "panels": [{"scene": "总结卡片场景"}],
        })
        with_appendix["pages"].append({
            "page_key": "app2",
            "role": "appendix",
            "page_label": "互动附页",
            "panels": [{"scene": "读者思考题场景"}],
        })
        self.assertEqual(
            page_display_marks(with_appendix),
            {"p1": "1/2", "p2": "2/2", "app1": "附页", "app2": "互动附页"},
        )
        # Adding appendix MUST NOT change main page manuscript hashes
        self.assertEqual(page_manuscript_sha256(with_appendix, "p1"), p1_hash_before)
        self.assertEqual(page_manuscript_sha256(with_appendix, "p2"), p2_hash_before)
        # Storyboard hash itself does change
        self.assertNotEqual(storyboard_sha256(with_appendix), sb_hash_before)

        # Editing page 2 MUST NOT change page 1 manuscript hash
        edited_p2 = _sample_spec()
        edited_p2["pages"][1]["panels"][0]["scene"] = "完全换了一个结尾画面"
        self.assertEqual(page_manuscript_sha256(edited_p2, "p1"), p1_hash_before)
        self.assertNotEqual(page_manuscript_sha256(edited_p2, "p2"), p2_hash_before)

        # Adding a 3rd main page changes 1/2 -> 1/3, so p1 hash MUST change
        with_main3 = _sample_spec()
        with_main3["pages"].append({
            "page_key": "p3",
            "role": "main",
            "panels": [{"scene": "第三页正文"}],
        })
        self.assertNotEqual(page_manuscript_sha256(with_main3, "p1"), p1_hash_before)

        # 8-page single-line edit isolation: editing only p4 dialogue changes ONLY p4 hash
        eight_spec = {
            **_sample_spec(),
            "title_display": "first_page",
            "subtitle_display": "page_override",
            "pages": [
                {
                    "page_key": f"p{i}",
                    "role": "main",
                    "subtitle": f"第 {i} 步机制",
                    "purpose": f"说明第 {i} 步因果",
                    "panels": [{
                        "scene": f"角色演示第 {i} 步操作",
                        "dialogue": [{"speaker": "阿哲", "text": f"这是第 {i} 页原台词。"}],
                    }],
                }
                for i in range(1, 9)
            ],
        }
        before_hashes = {f"p{i}": page_manuscript_sha256(eight_spec, f"p{i}") for i in range(1, 9)}
        before_sb_sha = storyboard_sha256(eight_spec)
        edited_eight = json.loads(json.dumps(eight_spec, ensure_ascii=False))
        edited_eight["pages"][3]["panels"][0]["dialogue"][0]["text"] = "这是第 4 页修改后的台词。"
        self.assertNotEqual(storyboard_sha256(edited_eight), before_sb_sha)
        for i in range(1, 9):
            pk = f"p{i}"
            after_sha = page_manuscript_sha256(edited_eight, pk)
            if pk == "p4":
                self.assertNotEqual(after_sha, before_hashes[pk])
            else:
                self.assertEqual(after_sha, before_hashes[pk])

    def test_effective_subtitle_and_text_requirement_extraction(self) -> None:
        spec = _sample_spec()
        self.assertEqual(
            effective_subtitle(spec, spec["pages"][0]), "三分钟看懂空值查询"
        )
        self.assertEqual(
            effective_subtitle(spec, spec["pages"][1]), "两种常见解法对比"
        )

        p1_reqs = extract_page_text_requirements(spec, "p1")
        required_keys = {"id", "kind", "text", "source", "speaker", "panel", "role", "line"}
        for item in p1_reqs:
            self.assertEqual(set(item.keys()), required_keys)

        by_id = {item["id"]: item for item in p1_reqs}
        self.assertEqual(by_id["title"]["kind"], "prose")
        self.assertEqual(by_id["title"]["panel"], 0)
        self.assertEqual(by_id["footer"]["text"], "知识漫画实验室")
        self.assertEqual(by_id["page_mark"], {
            "id": "page_mark", "kind": "data", "text": "1/2", "source": "page_mark",
            "speaker": "", "panel": 0, "role": "page_mark", "line": 0,
        })
        self.assertEqual(by_id["subtitle"]["text"], "三分钟看懂空值查询")
        self.assertEqual(by_id["p1_d1"]["speaker"], "阿哲")
        self.assertEqual(by_id["p1_d1"]["role"], "dialogue")
        self.assertEqual(by_id["p1_d1"]["panel"], 1)
        self.assertEqual(by_id["p1_d1"]["line"], 1)
        self.assertEqual(by_id["p1_d2"]["line"], 2)
        self.assertEqual(by_id["p1_interface"]["kind"], "screen")
        self.assertEqual(by_id["p1_interface"]["role"], "interface")
        self.assertEqual(by_id["p1_screen"]["kind"], "screen")
        self.assertEqual(by_id["p2_screen"]["kind"], "code")
        self.assertEqual(by_id["p1_diag_1_1"]["kind"], "data")
        self.assertEqual(by_id["p1_diag_1_1"]["role"], "diagram")
        self.assertEqual(by_id["p2_diag_2_2"]["text"], "短期兜底")

        # Page 2 uses per-page subtitle override and skips blank screen/interface fields
        p2_reqs = extract_page_text_requirements(spec, "p2")
        p2_by_id = {item["id"]: item for item in p2_reqs}
        self.assertEqual(p2_by_id["subtitle"]["text"], "两种常见解法对比")
        self.assertNotIn("p1_interface", p2_by_id)
        self.assertNotIn("p1_screen", p2_by_id)

    def test_header_display_modes_matrix_and_legacy_hash_compatibility(self) -> None:
        # 1. Legacy spec without title_display / subtitle_display falls back cleanly
        legacy = _sample_spec()
        norm_legacy = validate_storyboard(legacy)
        self.assertEqual(norm_legacy["title_display"], "every_page")
        self.assertEqual(norm_legacy["subtitle_display"], "page_override")
        # Byte-for-byte identical to pre-change golden hashes
        self.assertEqual(
            page_manuscript_sha256(legacy, "p1"),
            "169dab4bd39b0a99367f63237326673ebce3253d8fcb4897c4844b4b6f8fc994",
        )
        self.assertEqual(
            page_manuscript_sha256(legacy, "p2"),
            "77648d1d8719069653d45e78ee74d377ca946ec178177c74138a18643f0e747f",
        )

        # Invalid enum values rejected with plain Chinese ValueError
        for field in ("title_display", "subtitle_display"):
            for bad_val in ("", "invalid", 123, True, []):
                bad_spec = {**_sample_spec(), field: bad_val}
                with self.assertRaises(ValueError, msg=f"{field}={bad_val!r}"):
                    validate_storyboard(bad_spec)

        # 2. Full 3 x 4 matrix across p1 (both subtitles), p2 (empty page subtitle),
        #    p3 (page subtitle), and a1 (appendix with empty page subtitle)
        base_matrix = {
            "title": "整篇主标题",
            "subtitle": "整篇副标题",
            "footer": "页脚",
            "pages": [
                {"page_key": "p1", "role": "main", "subtitle": "首页副标题", "panels": [{"scene": "场景1"}]},
                {"page_key": "p2", "role": "main", "subtitle": "", "panels": [{"scene": "场景2"}]},
                {"page_key": "p3", "role": "main", "subtitle": "第三页副标题", "panels": [{"scene": "场景3"}]},
                {"page_key": "a1", "role": "appendix", "subtitle": "", "panels": [{"scene": "附页场景"}]},
            ],
        }
        expected_titles = {
            "first_page": {"p1": "整篇主标题", "p2": "", "p3": "", "a1": ""},
            "every_page": {"p1": "整篇主标题", "p2": "整篇主标题", "p3": "整篇主标题", "a1": "整篇主标题"},
            "none": {"p1": "", "p2": "", "p3": "", "a1": ""},
        }
        expected_subs = {
            "page_override": {
                "p1": ["首页副标题"],
                "p2": ["整篇副标题"],
                "p3": ["第三页副标题"],
                "a1": ["整篇副标题"],
            },
            "first_both": {
                "p1": ["整篇副标题", "首页副标题"],
                "p2": [],
                "p3": ["第三页副标题"],
                "a1": [],
            },
            "global_only": {
                "p1": ["整篇副标题"],
                "p2": ["整篇副标题"],
                "p3": ["整篇副标题"],
                "a1": ["整篇副标题"],
            },
            "none": {"p1": [], "p2": [], "p3": [], "a1": []},
        }
        for td in TITLE_DISPLAY_MODES:
            for sd in SUBTITLE_DISPLAY_MODES:
                spec = {**base_matrix, "title_display": td, "subtitle_display": sd}
                for pk in ("p1", "p2", "p3", "a1"):
                    hdr = effective_page_header(spec, pk)
                    self.assertEqual(hdr["title"], expected_titles[td][pk], (td, sd, pk))
                    self.assertEqual(hdr["subtitles"], expected_subs[sd][pk], (td, sd, pk))
                    self.assertEqual(hdr["title_display"], td)
                    self.assertEqual(hdr["subtitle_display"], sd)
                    self.assertEqual(hdr["is_first"], pk == "p1")

                    reqs = extract_page_text_requirements(spec, pk)
                    by_id = {r["id"]: r for r in reqs}
                    if expected_titles[td][pk]:
                        self.assertEqual(by_id["title"]["text"], expected_titles[td][pk])
                    else:
                        self.assertNotIn("title", by_id)
                    exp_s = expected_subs[sd][pk]
                    if len(exp_s) == 0:
                        self.assertNotIn("subtitle", by_id)
                        self.assertNotIn("global_subtitle", by_id)
                    elif len(exp_s) == 1:
                        self.assertNotIn("global_subtitle", by_id)
                        self.assertEqual(by_id["subtitle"]["text"], exp_s[0])
                        self.assertEqual(by_id["subtitle"]["source"], "subtitle")
                        self.assertEqual(by_id["subtitle"]["role"], "subtitle")
                    else:
                        self.assertEqual(by_id["global_subtitle"]["text"], exp_s[0])
                        self.assertEqual(by_id["global_subtitle"]["source"], "global_subtitle")
                        self.assertEqual(by_id["global_subtitle"]["role"], "subtitle")
                        self.assertEqual(by_id["subtitle"]["text"], exp_s[1])
                        self.assertEqual(by_id["subtitle"]["source"], "subtitle")
                        self.assertEqual(by_id["subtitle"]["role"], "subtitle")

        # 3. first_both deduplicates identical global & page subtitles
        dedup_spec = {
            **base_matrix,
            "title_display": "first_page",
            "subtitle_display": "first_both",
            "pages": [
                {"page_key": "p1", "role": "main", "subtitle": "整篇副标题", "panels": [{"scene": "场景1"}]},
            ],
        }
        self.assertEqual(effective_page_header(dedup_spec, "p1")["subtitles"], ["整篇副标题"])
        self.assertNotIn("global_subtitle", {r["id"] for r in extract_page_text_requirements(dedup_spec, "p1")})

        # 4. first_main_key edge cases: appendix before main & all-appendix fallback
        app_first = {
            "title": "标题",
            "title_display": "first_page",
            "pages": [
                {"page_key": "a0", "role": "appendix", "panels": [{"scene": "前附页"}]},
                {"page_key": "m1", "role": "main", "panels": [{"scene": "首正文"}]},
            ],
        }
        self.assertFalse(effective_page_header(app_first, "a0")["is_first"])
        self.assertEqual(effective_page_header(app_first, "a0")["title"], "")
        self.assertTrue(effective_page_header(app_first, "m1")["is_first"])
        self.assertEqual(effective_page_header(app_first, "m1")["title"], "标题")

        all_app = {
            "title": "标题",
            "title_display": "first_page",
            "pages": [
                {"page_key": "a1", "role": "appendix", "panels": [{"scene": "附页1"}]},
                {"page_key": "a2", "role": "appendix", "panels": [{"scene": "附页2"}]},
            ],
        }
        self.assertTrue(effective_page_header(all_app, "a1")["is_first"])
        self.assertEqual(effective_page_header(all_app, "a1")["title"], "标题")
        self.assertFalse(effective_page_header(all_app, "a2")["is_first"])
        self.assertEqual(effective_page_header(all_app, "a2")["title"], "")

        # 5. Hash sensitivity when switching modes
        h_leg_p1 = page_manuscript_sha256(legacy, "p1")
        h_leg_p2 = page_manuscript_sha256(legacy, "p2")
        spec_first = {**legacy, "title_display": "first_page"}
        self.assertEqual(page_manuscript_sha256(spec_first, "p1"), h_leg_p1)
        self.assertNotEqual(page_manuscript_sha256(spec_first, "p2"), h_leg_p2)

        spec_none_t = {**legacy, "title_display": "none"}
        self.assertNotEqual(page_manuscript_sha256(spec_none_t, "p1"), h_leg_p1)

        # first_both affects p1 (when both subtitles present) and p2 (when page subtitle empty)
        h_bm_p1_ov = page_manuscript_sha256({**base_matrix, "subtitle_display": "page_override"}, "p1")
        h_bm_p2_ov = page_manuscript_sha256({**base_matrix, "subtitle_display": "page_override"}, "p2")
        h_bm_p1_fb = page_manuscript_sha256({**base_matrix, "subtitle_display": "first_both"}, "p1")
        h_bm_p2_fb = page_manuscript_sha256({**base_matrix, "subtitle_display": "first_both"}, "p2")
        self.assertNotEqual(h_bm_p1_fb, h_bm_p1_ov)
        self.assertNotEqual(h_bm_p2_fb, h_bm_p2_ov)
        self.assertNotEqual(
            page_manuscript_sha256({**base_matrix, "subtitle_display": "none"}, "p1"),
            h_bm_p1_ov,
        )
        self.assertNotEqual(
            page_manuscript_sha256({**base_matrix, "subtitle_display": "global_only"}, "p3"),
            page_manuscript_sha256({**base_matrix, "subtitle_display": "page_override"}, "p3"),
        )

    def test_creative_intent_validation_hashing_and_publication_digest(self) -> None:
        # Empty & whitespace-only intents are valid and treated as empty
        self.assertEqual(validate_creative_intent({}), EMPTY_CREATIVE_INTENT)
        self.assertTrue(is_empty_creative_intent(None))
        self.assertTrue(is_empty_creative_intent({}))
        self.assertTrue(is_empty_creative_intent(EMPTY_CREATIVE_INTENT))
        self.assertTrue(is_empty_creative_intent({
            "target_reader": "   ",
            "must_keep": ["", "   "],
            "exclusions": None,
        }))
        self.assertEqual(creative_intent_sha256(None), "")
        self.assertEqual(creative_intent_sha256({}), "")
        self.assertEqual(creative_intent_sha256({"core_question": "  ", "must_keep": [" "]}), "")

        # Normalization trims strings, strips/filters empty list entries, and deduplicates preserving order
        raw_intent = {
            "target_reader": "  刚接触并发编程的开发者  ",
            "core_question": "为什么缓存穿透会打垮数据库？",
            "thesis": "穿透的本质是缺失数据绕过了缓存屏障。",
            "reader_takeaway": "学会按流量特征选用空值缓存或布隆过滤器。",
            "opening_question": "明明加了缓存，为什么数据库还是突然飙红？",
            "must_keep": ["  监控飙红对照  ", "", "白板机制拆解", "监控飙红对照", "  "],
            "confirmed_decisions": ["不画抽象概念卡", "保留终端真实命令"],
            "exclusions": ["不讲分布式锁", "不讲分布式锁"],
        }
        norm = validate_creative_intent(raw_intent)
        self.assertEqual(norm["target_reader"], "刚接触并发编程的开发者")
        self.assertEqual(norm["must_keep"], ["监控飙红对照", "白板机制拆解"])
        self.assertEqual(norm["exclusions"], ["不讲分布式锁"])
        self.assertFalse(is_empty_creative_intent(norm))
        # Detached copy & idempotent
        raw_intent["must_keep"].append("不应泄漏")
        self.assertEqual(norm["must_keep"], ["监控飙红对照", "白板机制拆解"])
        self.assertEqual(validate_creative_intent(norm), norm)

        # Deterministic canonical hash
        h1 = creative_intent_sha256(norm)
        h2 = creative_intent_sha256({**norm, "must_keep": [" 监控飙红对照 ", "", "白板机制拆解", "监控飙红对照"]})
        self.assertEqual(len(h1), 64)
        self.assertEqual(h1, h2)
        h3 = creative_intent_sha256({**norm, "thesis": "更新后的核心观点。"})
        self.assertNotEqual(h1, h3)

        # Boundary acceptance: exact string caps & 12 items of 300 chars
        max_valid = {
            "target_reader": "a" * 300,
            "core_question": "b" * 400,
            "thesis": "c" * 500,
            "reader_takeaway": "d" * 500,
            "opening_question": "e" * 400,
            "must_keep": [f"{i:02d}" + ("x" * 298) for i in range(12)],
            "confirmed_decisions": [f"决定 {i}" for i in range(12)],
            "exclusions": [f"排除 {i}" for i in range(12)],
        }
        self.assertEqual(len(validate_creative_intent(max_valid)["must_keep"]), 12)

        # Reject invalid types & length/count overflows
        for bad in (
            "not-a-dict",
            123,
            {"target_reader": 123},
            {"target_reader": "a" * 301},
            {"core_question": "b" * 401},
            {"thesis": "c" * 501},
            {"reader_takeaway": "d" * 501},
            {"opening_question": "e" * 401},
            {"must_keep": "should-be-list"},
            {"must_keep": [123]},
            {"must_keep": ["x" * 301]},
            {"must_keep": [f"条目 {i}" for i in range(13)]},
            {"confirmed_decisions": [f"决定 {i}" for i in range(13)]},
            {"exclusions": [f"排除 {i}" for i in range(13)]},
        ):
            with self.assertRaises(ValueError, msg=f"should reject {bad!r}"):
                validate_creative_intent(bad)

        # publication_digest matches legacy hash byte-for-byte when intent_sha256 is empty
        sb_sha = "abc123"
        adopted = [["p1", "img1"], ["p2", "img2"]]
        legacy_hash = sha256_text(stable_json({"storyboard_sha256": sb_sha, "adopted_pages": adopted}))
        self.assertEqual(publication_digest(sb_sha, adopted), legacy_hash)
        self.assertEqual(publication_digest(sb_sha, adopted, ""), legacy_hash)
        # Non-empty intent_sha256 changes publication_digest deterministically
        with_intent_1 = publication_digest(sb_sha, adopted, h1)
        with_intent_3 = publication_digest(sb_sha, adopted, h3)
        self.assertNotEqual(with_intent_1, legacy_hash)
        self.assertNotEqual(with_intent_1, with_intent_3)

    def test_build_reader_facing_storyboard_and_adopted_pages_fingerprint(self) -> None:
        spec = {
            **_sample_spec(),
            "title_display": "first_page",
            "subtitle_display": "page_override",
            "core_question": "隐藏核心问题_绝不能出现在盲读视图",
            "art_direction": "隐藏画风内部设定_绝不能出现在盲读视图",
            "characters": [{"name": "阿哲", "appearance": "隐藏角色内部外观设定"}],
            "pages": [
                {
                    **_sample_spec()["pages"][0],
                    "purpose": "隐藏第一页创作目的_绝不能出现在盲读视图",
                },
                {
                    **_sample_spec()["pages"][1],
                    "purpose": "隐藏第二页创作目的_绝不能出现在盲读视图",
                },
                {
                    "page_key": "a1",
                    "role": "appendix",
                    "page_label": "总结附页",
                    "purpose": "隐藏附页创作目的_绝不能出现在盲读视图",
                    "panels": [{"scene": "附页回顾图"}],
                },
            ],
        }
        view = build_reader_facing_storyboard(spec)
        self.assertEqual(set(view.keys()), {"pages"})
        self.assertEqual([p["page_key"] for p in view["pages"]], ["p1", "p2", "a1"])
        expected_page_keys = {
            "page_key", "role", "page_mark", "visible_title", "visible_subtitles", "footer", "panels",
        }
        expected_panel_keys = {
            "panel", "scene", "shot_focus", "dialogue", "interface_label", "screen_text", "diagram",
        }
        for page in view["pages"]:
            self.assertEqual(set(page.keys()), expected_page_keys)
            for idx, panel in enumerate(page["panels"], 1):
                self.assertEqual(set(panel.keys()), expected_panel_keys)
                self.assertEqual(panel["panel"], idx)
        self.assertEqual(view["pages"][0]["page_mark"], "1/2")
        self.assertEqual(view["pages"][0]["visible_title"], "为什么缓存会穿透")
        self.assertEqual(view["pages"][0]["visible_subtitles"], ["三分钟看懂空值查询"])
        self.assertEqual(view["pages"][1]["page_mark"], "2/2")
        self.assertEqual(view["pages"][1]["visible_title"], "")
        self.assertEqual(view["pages"][1]["visible_subtitles"], ["两种常见解法对比"])
        self.assertEqual(view["pages"][2]["page_mark"], "总结附页")
        self.assertEqual(view["pages"][2]["visible_title"], "")

        serialized = stable_json(view)
        for forbidden in (
            "core_question",
            "purpose",
            "art_direction",
            "characters",
            "隐藏核心问题",
            "隐藏第一页创作目的",
            "隐藏第二页创作目的",
            "隐藏附页创作目的",
            "隐藏画风内部设定",
            "隐藏角色内部外观设定",
        ):
            self.assertNotIn(forbidden, serialized)

        # Hidden title/subtitle modes must not leak spec title/subtitle into reader view
        hidden_hdr = {
            **spec,
            "title": "不可见内部标题",
            "subtitle": "不可见内部副标题",
            "title_display": "none",
            "subtitle_display": "none",
        }
        hidden_serialized = stable_json(build_reader_facing_storyboard(hidden_hdr))
        self.assertNotIn("不可见内部标题", hidden_serialized)
        self.assertNotIn("不可见内部副标题", hidden_serialized)

        # Detached copy: mutating view does not affect spec
        view["pages"][0]["panels"][0]["dialogue"][0]["text"] = "被改写"
        self.assertEqual(spec["pages"][0]["panels"][0]["dialogue"][0]["text"], "缓存命中率怎么掉到 10% 了？")

        # adopted_pages_fingerprint: empty -> "", deterministic, order/candidate/image sensitive
        self.assertEqual(adopted_pages_fingerprint([]), "")
        items_a = [
            {"page_key": "p1", "candidate_id": "c1", "image_sha256": "sha1"},
            {"page_key": "p2", "candidate_id": "c2", "image_sha256": "sha2"},
        ]
        fp1 = adopted_pages_fingerprint(items_a)
        self.assertEqual(len(fp1), 64)
        self.assertEqual(fp1, adopted_pages_fingerprint(list(items_a)))
        # Switching candidate_id even with identical image_sha256 changes fingerprint
        self.assertNotEqual(
            fp1,
            adopted_pages_fingerprint([
                {"page_key": "p1", "candidate_id": "c1-alt", "image_sha256": "sha1"},
                {"page_key": "p2", "candidate_id": "c2", "image_sha256": "sha2"},
            ]),
        )
        # Reordering pages or changing image_sha256 changes fingerprint
        self.assertNotEqual(fp1, adopted_pages_fingerprint(list(reversed(items_a))))
        self.assertNotEqual(
            fp1,
            adopted_pages_fingerprint([
                {"page_key": "p1", "candidate_id": "c1", "image_sha256": "sha1-new"},
                {"page_key": "p2", "candidate_id": "c2", "image_sha256": "sha2"},
            ]),
        )


class TestDatabase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _create_legacy_08_db(self, db_dir: Path, *, with_work: bool = False, catalog: str | None = None) -> None:
        db_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_dir / "workbench.sqlite3"))
        conn.executescript(
            """
            CREATE TABLE meta(key TEXT PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE works(id TEXT PRIMARY KEY, updated TEXT NOT NULL, data TEXT NOT NULL);
            CREATE TABLE archived_works(work_id TEXT PRIMARY KEY REFERENCES works(id));
            CREATE TABLE trashed_works(work_id TEXT PRIMARY KEY REFERENCES works(id), deleted_at TEXT NOT NULL);
            CREATE TABLE jobs(id TEXT PRIMARY KEY, work_id TEXT NOT NULL REFERENCES works(id), status TEXT NOT NULL, data TEXT NOT NULL);
            CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL REFERENCES jobs(id), data TEXT NOT NULL);
            CREATE TABLE revisions(id TEXT PRIMARY KEY, work_id TEXT NOT NULL REFERENCES works(id), data TEXT NOT NULL);
            """
        )
        conn.execute("INSERT INTO meta VALUES('settings', '{}')")
        if catalog is not None:
            conn.execute("INSERT INTO meta VALUES('series_catalog', ?)", (catalog,))
        if with_work:
            conn.execute("INSERT INTO works VALUES('w1', '2026-01-01T00:00:00Z', '{}')")
        conn.commit()
        conn.close()

    def test_fresh_init_and_reopen_idempotency(self) -> None:
        data_root = self.root / "fresh"
        db = Database(data_root)
        try:
            self.assertEqual(os.stat(data_root).st_mode & 0o777, 0o700)
            row = db.query_one("SELECT value FROM schema_meta WHERE key = 'schema_version'")
            self.assertEqual(row, {"value": "1"})
            tables = {
                r["name"]
                for r in db.query_all("SELECT name FROM sqlite_master WHERE type='table'")
            }
            expected = {
                "schema_meta", "settings", "projects", "reference_images", "works",
                "messages", "storyboards", "work_intents", "work_reviews", "pages",
                "candidates", "jobs", "calls", "publications",
            }
            self.assertTrue(expected.issubset(tables))
            indexes = {
                r["name"]
                for r in db.query_all("SELECT name FROM sqlite_master WHERE type='index'")
            }
            self.assertIn("idx_work_reviews_work_kind", indexes)
            work_cols = {r["name"] for r in db.query_all("PRAGMA table_info(works)")}
            self.assertIn("active_intent_rev", work_cols)
            db.update_settings({"model": "gpt-5.4"}, expected_revision=1)
        finally:
            db.close()

        db2 = Database(data_root)
        try:
            st = db2.get_settings()
            self.assertEqual(st["revision"], 2)
            self.assertEqual(st["model"], "gpt-5.4")
        finally:
            db2.close()

    def test_rejects_workbench_json_directory(self) -> None:
        legacy_dir = self.root / "legacy_json"
        legacy_dir.mkdir()
        (legacy_dir / "workbench.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(SchemaIncompatibleError):
            Database(legacy_dir)
        self.assertFalse((legacy_dir / "workbench.sqlite3").exists())

    def test_empty_legacy_08_db_upgrades_cleanly(self) -> None:
        legacy_dir = self.root / "legacy_empty"
        self._create_legacy_08_db(legacy_dir, with_work=False, catalog="[]")
        db = Database(legacy_dir)
        try:
            ver = db.query_one("SELECT value FROM schema_meta WHERE key = 'schema_version'")
            self.assertEqual(ver, {"value": "1"})
            tables = {
                r["name"]
                for r in db.query_all("SELECT name FROM sqlite_master WHERE type='table'")
            }
            self.assertNotIn("archived_works", tables)
            self.assertNotIn("meta", tables)
            self.assertIn("projects", tables)
            self.assertIn("publications", tables)
        finally:
            db.close()

    def test_nonempty_legacy_08_works_rejected(self) -> None:
        legacy_dir = self.root / "legacy_works"
        self._create_legacy_08_db(legacy_dir, with_work=True)
        db_file = legacy_dir / "workbench.sqlite3"
        before_bytes = db_file.read_bytes()
        with self.assertRaises(SchemaIncompatibleError):
            Database(legacy_dir)
        # Ensure original legacy DB is byte-for-byte untouched with no WAL sidecars
        self.assertEqual(db_file.read_bytes(), before_bytes)
        self.assertFalse((legacy_dir / "workbench.sqlite3-wal").exists())
        self.assertFalse((legacy_dir / "workbench.sqlite3-shm").exists())

    def test_readonly_legacy_08_db_rejected_cleanly(self) -> None:
        legacy_dir = self.root / "legacy_readonly"
        self._create_legacy_08_db(legacy_dir, with_work=True)
        db_file = legacy_dir / "workbench.sqlite3"
        before_bytes = db_file.read_bytes()
        os.chmod(db_file, 0o444)
        try:
            with self.assertRaises(SchemaIncompatibleError):
                Database(legacy_dir)
            self.assertEqual(db_file.read_bytes(), before_bytes)
        finally:
            os.chmod(db_file, 0o644)

    def test_nonempty_legacy_08_series_catalog_rejected(self) -> None:
        legacy_dir = self.root / "legacy_catalog"
        self._create_legacy_08_db(
            legacy_dir,
            with_work=False,
            catalog=json.dumps([{"id": "s1", "name": "系列一"}], ensure_ascii=False),
        )
        with self.assertRaises(SchemaIncompatibleError):
            Database(legacy_dir)

    def test_reentrant_transactions_rollback_and_fk_cascade(self) -> None:
        db = Database(self.root / "tx")
        try:
            ts = now_iso()
            pid, wid, jid, cid = new_id(), new_id(), new_id(), new_id()
            with db.transaction():
                db.execute(
                    "INSERT INTO projects(id,name,settings_json,created_at,updated_at) "
                    "VALUES(?,?,?,?,?)",
                    (pid, "项目A", "{}", ts, ts),
                )
                with db.transaction():
                    db.execute(
                        "INSERT INTO works(id,project_id,title,created_at,updated_at) "
                        "VALUES(?,?,?,?,?)",
                        (wid, pid, "作品一", ts, ts),
                    )
                # Inner rollback caught by outer should preserve outer inserts
                try:
                    with db.transaction():
                        db.execute(
                            "INSERT INTO messages(work_id,role,content,created_at) "
                            "VALUES(?,?,?,?)",
                            (wid, "user", "应被回滚", ts),
                        )
                        raise RuntimeError("inner fail")
                except RuntimeError:
                    pass
                db.execute(
                    "INSERT INTO messages(work_id,role,content,created_at) VALUES(?,?,?,?)",
                    (wid, "user", "保留消息", ts),
                )
                db.execute(
                    "INSERT INTO jobs(id,work_id,kind,status,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (jid, wid, "draw", "running", ts, ts),
                )
                db.execute(
                    "INSERT INTO calls(id,job_id,work_id,stage,status,created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (cid, jid, wid, "draw", "running", ts),
                )
                db.execute(
                    "INSERT INTO publications(work_id,updated_at) VALUES(?,?)",
                    (wid, ts),
                )
                db.execute(
                    "INSERT INTO work_intents(work_id,revision,source,intent_json,content_sha256,created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (wid, 1, "manual", '{"core_question":"测试"}', "abc", ts),
                )
                db.execute(
                    "INSERT INTO work_reviews(id,work_id,kind,storyboard_rev,storyboard_sha256,"
                    "intent_rev,intent_sha256,adopted_fingerprint,blind_read_json,editorial_json,status,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (new_id(), wid, "narrative", 1, "sbsha", 1, "intsha", "", "{}", "{}", "ready", ts),
                )

            msgs = db.query_all("SELECT content FROM messages WHERE work_id = ?", (wid,))
            self.assertEqual([m["content"] for m in msgs], ["保留消息"])

            # Outer rollback reverts everything inside
            with self.assertRaises(RuntimeError), db.transaction():
                db.execute(
                    "INSERT INTO messages(work_id,role,content,created_at) VALUES(?,?,?,?)",
                    (wid, "assistant", "外层回滚", ts),
                )
                raise RuntimeError("outer fail")
            self.assertEqual(
                len(db.query_all("SELECT id FROM messages WHERE work_id = ?", (wid,))), 1
            )

            # CHECK constraints enforce valid enum values
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "INSERT INTO messages(work_id,role,content,created_at) VALUES(?,?,?,?)",
                    (wid, "invalid_role", "bad", ts),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "INSERT INTO work_reviews(id,work_id,kind,created_at) VALUES(?,?,?,?)",
                    (new_id(), wid, "invalid_kind", ts),
                )
            self.assertTrue(issubclass(NotFoundError, ValueError))

            # Deleting project sets work.project_id = NULL
            db.execute("DELETE FROM projects WHERE id = ?", (pid,))
            w = db.query_one("SELECT project_id FROM works WHERE id = ?", (wid,))
            self.assertEqual(w, {"project_id": None})

            # Deleting work cascades to messages, jobs, calls, publications, work_intents, work_reviews
            db.execute("DELETE FROM works WHERE id = ?", (wid,))
            for tbl in ("messages", "jobs", "calls", "publications", "work_intents", "work_reviews"):
                self.assertEqual(db.query_all(f"SELECT * FROM {tbl}"), [])
        finally:
            db.close()

    def test_safe_path_and_atomic_write(self) -> None:
        db = Database(self.root / "paths")
        try:
            ok = db.safe_path("works/w1/page1.png")
            self.assertEqual(ok, db.root / "works" / "w1" / "page1.png")

            for bad in ("/etc/passwd", "../escape.txt", "a/../../b", "a\x00b", "", "."):
                with self.assertRaises(ValueError, msg=f"should reject {bad!r}"):
                    db.safe_path(bad)

            # Symlink pointing outside root must be rejected
            outside = self.root / "outside_dir"
            outside.mkdir()
            (outside / "secret.txt").write_text("secret", encoding="utf-8")
            link = db.root / "escape_link"
            link.symlink_to(outside)
            with self.assertRaises(ValueError):
                db.safe_path("escape_link/secret.txt")
            with self.assertRaises(ValueError):
                db.safe_path("escape_link/new_file.txt")

            # Atomic write bytes and text
            target_bin = db.safe_path("assets/a/test.bin")
            atomic_write_bytes(target_bin, b"\x00\x01hello")
            self.assertEqual(target_bin.read_bytes(), b"\x00\x01hello")

            target_txt = db.safe_path("assets/a/note.txt")
            atomic_write_text(target_txt, "第一次写入")
            atomic_write_text(target_txt, "原子替换成功")
            self.assertEqual(target_txt.read_text(encoding="utf-8"), "原子替换成功")
            tmp_files = list(target_txt.parent.glob("*.tmp"))
            self.assertEqual(tmp_files, [])
        finally:
            db.close()

    def test_settings_optimistic_concurrency_and_reset(self) -> None:
        db = Database(self.root / "settings")
        try:
            st = db.get_settings()
            self.assertEqual(st["revision"], 1)
            self.assertEqual(st["system_prompt"], DEFAULT_SYSTEM_PROMPT)

            # Bool revisions must be rejected even though True == 1 in Python
            with self.assertRaises(ValueError):
                db.update_settings({"model": "x"}, expected_revision=True)
            with self.assertRaises(ValueError):
                db.update_settings({"model": "x", "revision": True})
            with self.assertRaises(ValueError):
                db.update_settings({"model": "x", "revision": "1"})
            self.assertEqual(db.get_settings()["revision"], 1)

            updated = db.update_settings(
                {
                    "system_prompt": "自定义系统提示词",
                    "personal_prompt": "偏爱简洁线条",
                    "enable_visual_review": True,
                },
                expected_revision=1,
            )
            self.assertEqual(updated["revision"], 2)
            self.assertEqual(updated["system_prompt"], "自定义系统提示词")
            self.assertTrue(updated["enable_visual_review"])

            # Stale revision raises ConflictError without modifying DB
            with self.assertRaises(ConflictError):
                db.update_settings({"personal_prompt": "冲突覆盖"}, expected_revision=1)
            self.assertEqual(db.get_settings()["personal_prompt"], "偏爱简洁线条")

            # Invalid field type raises ValueError
            with self.assertRaises(ValueError):
                db.update_settings({"enable_auto_repair": "yes"}, expected_revision=2)

            # reset_system restores DEFAULT_SYSTEM_PROMPT
            reset = db.update_settings({"reset_system": True}, expected_revision=2)
            self.assertEqual(reset["revision"], 3)
            self.assertEqual(reset["system_prompt"], DEFAULT_SYSTEM_PROMPT)

            # draw_concurrency defaults to 3, accepts 1..4, rejects invalid values
            self.assertEqual(reset["draw_concurrency"], 3)
            rev = reset["revision"]
            for valid_conc in (1, 2, 3, 4):
                res = db.update_settings({"draw_concurrency": valid_conc}, expected_revision=rev)
                rev = res["revision"]
                self.assertEqual(res["draw_concurrency"], valid_conc)
                self.assertEqual(db.get_settings()["draw_concurrency"], valid_conc)

            for bad_conc in (0, 5, -1, True, False, "3", 2.5, None):
                with self.assertRaises(ValueError, msg=f"should reject {bad_conc!r}") as cm:
                    db.update_settings({"draw_concurrency": bad_conc}, expected_revision=rev)
                self.assertIn("并行绘制页数必须是 1 到 4 之间的整数", str(cm.exception))
            self.assertEqual(db.get_settings()["revision"], rev)
            self.assertEqual(db.get_settings()["draw_concurrency"], 4)

            # Legacy DB row missing draw_concurrency, reasoning_effort & header defaults backfills cleanly on get_settings()
            legacy_val = {
                k: v for k, v in DEFAULT_SETTINGS.items()
                if k not in ("draw_concurrency", "reasoning_effort", "default_title_display", "default_subtitle_display")
            }
            with db.transaction():
                db.execute(
                    "UPDATE settings SET value_json = ? WHERE key = 'app'",
                    (json.dumps(legacy_val, ensure_ascii=False),),
                )
            st_backfill = db.get_settings()
            self.assertEqual(st_backfill["draw_concurrency"], 3)
            self.assertEqual(st_backfill["reasoning_effort"], "high")
            self.assertEqual(st_backfill["default_title_display"], "first_page")
            self.assertEqual(st_backfill["default_subtitle_display"], "page_override")

            # reasoning_effort accepts valid levels and rejects invalid values (including ultra, empty, None, bool, int)
            rev = st_backfill["revision"]
            for effort in REASONING_EFFORTS:
                res = db.update_settings({"reasoning_effort": effort}, expected_revision=rev)
                rev = res["revision"]
                self.assertEqual(res["reasoning_effort"], effort)
                self.assertEqual(db.get_settings()["reasoning_effort"], effort)
            for bad_effort in ("ultra", "", "HIGH", "invalid", None, True, False, 123, []):
                with self.assertRaises(ValueError, msg=f"bad reasoning_effort={bad_effort!r}") as cm:
                    db.update_settings({"reasoning_effort": bad_effort}, expected_revision=rev)
                self.assertIn("推理深度", str(cm.exception))
            self.assertEqual(db.get_settings()["revision"], rev)
            self.assertEqual(db.get_settings()["reasoning_effort"], "xhigh")

            # default_title_display & default_subtitle_display accept valid modes and reject invalid values
            for mode in TITLE_DISPLAY_MODES:
                res = db.update_settings({"default_title_display": mode}, expected_revision=rev)
                rev = res["revision"]
                self.assertEqual(db.get_settings()["default_title_display"], mode)
            for mode in SUBTITLE_DISPLAY_MODES:
                res = db.update_settings({"default_subtitle_display": mode}, expected_revision=rev)
                rev = res["revision"]
                self.assertEqual(db.get_settings()["default_subtitle_display"], mode)
            for bad_td in ("", "invalid", None, True, 1):
                with self.assertRaises(ValueError, msg=f"bad default_title_display={bad_td!r}"):
                    db.update_settings({"default_title_display": bad_td}, expected_revision=rev)
            for bad_sd in ("", "invalid", None, False, 2):
                with self.assertRaises(ValueError, msg=f"bad default_subtitle_display={bad_sd!r}"):
                    db.update_settings({"default_subtitle_display": bad_sd}, expected_revision=rev)
            self.assertEqual(db.get_settings()["revision"], rev)

            # Corrupted stored reasoning_effort & header defaults fall back cleanly on read AND auto-heal on unrelated update
            for bad_effort, bad_td, bad_sd in (("ultra", "corrupted", ""), (None, None, 99), (123, "", "bad")):
                corrupted = {
                    **DEFAULT_SETTINGS,
                    "reasoning_effort": bad_effort,
                    "default_title_display": bad_td,
                    "default_subtitle_display": bad_sd,
                }
                with db.transaction():
                    db.execute(
                        "UPDATE settings SET value_json = ? WHERE key = 'app'",
                        (json.dumps(corrupted, ensure_ascii=False),),
                    )
                st_read = db.get_settings()
                self.assertEqual(st_read["reasoning_effort"], "high")
                self.assertEqual(st_read["default_title_display"], "first_page")
                self.assertEqual(st_read["default_subtitle_display"], "page_override")
                healed = db.update_settings({"model": "gpt-5-healed"}, expected_revision=rev)
                rev = healed["revision"]
                self.assertEqual(healed["reasoning_effort"], "high")
                self.assertEqual(healed["default_title_display"], "first_page")
                self.assertEqual(healed["default_subtitle_display"], "page_override")
                stored_raw = json.loads(
                    (db.query_one("SELECT value_json FROM settings WHERE key = 'app'") or {})["value_json"]
                )
                self.assertEqual(stored_raw["reasoning_effort"], "high")
                self.assertEqual(stored_raw["default_title_display"], "first_page")
                self.assertEqual(stored_raw["default_subtitle_display"], "page_override")
        finally:
            db.close()

    def test_v1_messages_meta_json_incremental_migration_preserves_existing_rows(self) -> None:
        old_v1_dir = self.root / "old_v1_no_meta"
        old_v1_dir.mkdir()
        conn = sqlite3.connect(str(old_v1_dir / "workbench.sqlite3"))
        conn.executescript(
            """
            CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO schema_meta(key, value) VALUES('schema_version', '1');
            CREATE TABLE works (
                id TEXT PRIMARY KEY,
                project_id TEXT,
                title TEXT NOT NULL,
                materials TEXT NOT NULL DEFAULT '',
                composer_draft TEXT NOT NULL DEFAULT '',
                active_storyboard_rev INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                deleted_with_project INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                work_id TEXT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
                role TEXT NOT NULL CHECK(role IN ('user','assistant','system')),
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            INSERT INTO works(id, title, created_at, updated_at)
                VALUES('w-old', '旧 v1 作品', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
            INSERT INTO messages(work_id, role, content, created_at)
                VALUES('w-old', 'user', '旧消息一', '2026-01-01T00:00:01Z');
            INSERT INTO messages(work_id, role, content, created_at)
                VALUES('w-old', 'assistant', '旧回复一', '2026-01-01T00:00:02Z');
            """
        )
        conn.commit()
        conn.close()

        db = Database(old_v1_dir)
        try:
            ver = db.query_one("SELECT value FROM schema_meta WHERE key = 'schema_version'")
            self.assertEqual(ver, {"value": "1"})
            cols = {r["name"] for r in db.query_all("PRAGMA table_info(messages)")}
            self.assertIn("meta_json", cols)
            rows = db.query_all("SELECT role, content, meta_json FROM messages WHERE work_id = 'w-old' ORDER BY id ASC")
            self.assertEqual(
                rows,
                [
                    {"role": "user", "content": "旧消息一", "meta_json": ""},
                    {"role": "assistant", "content": "旧回复一", "meta_json": ""},
                ],
            )
            with db.transaction():
                db.execute(
                    "INSERT INTO messages(work_id, role, content, created_at, meta_json) VALUES(?, 'user', ?, ?, ?)",
                    ("w-old", "带元数据新消息", now_iso(), '{"attachment":{"page_key":"p1"}}'),
                )
            newest = db.query_one("SELECT content, meta_json FROM messages WHERE work_id = 'w-old' ORDER BY id DESC LIMIT 1")
            self.assertEqual(newest, {"content": "带元数据新消息", "meta_json": '{"attachment":{"page_key":"p1"}}'})
        finally:
            db.close()

    def test_legacy_v101_db_without_intent_schema_migrates_losslessly(self) -> None:
        from comic_workbench.backend import ExecutionResult
        from comic_workbench.chat import ChatService
        from comic_workbench.export import ExportService

        old_dir = self.root / "old_v101_no_intent"
        old_dir.mkdir()
        spec = validate_storyboard(_sample_spec())
        sb_sha = storyboard_sha256(spec)
        p1_sha = page_manuscript_sha256(spec, "p1")
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        img_sha = sha256_bytes(png_bytes)
        img_rel = "works/w-legacy/pages/p1/cand-1.png"
        atomic_write_bytes(old_dir / img_rel, png_bytes)
        legacy_pub_sha = sha256_text(stable_json({
            "storyboard_sha256": sb_sha,
            "adopted_pages": [["p1", img_sha]],
        }))

        conn = sqlite3.connect(str(old_dir / "workbench.sqlite3"))
        conn.executescript(
            """
            CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO schema_meta(key, value) VALUES('schema_version', '1');
            CREATE TABLE settings (
                key TEXT PRIMARY KEY, revision INTEGER NOT NULL,
                value_json TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE projects (
                id TEXT PRIMARY KEY, name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '', settings_json TEXT NOT NULL,
                deleted_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE reference_images (
                id TEXT PRIMARY KEY, owner_type TEXT NOT NULL, owner_id TEXT NOT NULL,
                name TEXT NOT NULL, use_mode TEXT NOT NULL, rel_path TEXT NOT NULL,
                sha256 TEXT NOT NULL, source_work_id TEXT NOT NULL DEFAULT '',
                source_page_key TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
            );
            CREATE TABLE works (
                id TEXT PRIMARY KEY, project_id TEXT, title TEXT NOT NULL,
                materials TEXT NOT NULL DEFAULT '', composer_draft TEXT NOT NULL DEFAULT '',
                active_storyboard_rev INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT, deleted_with_project INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                work_id TEXT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
                role TEXT NOT NULL CHECK(role IN ('user','assistant','system')),
                content TEXT NOT NULL, created_at TEXT NOT NULL,
                meta_json TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE storyboards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                work_id TEXT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
                revision INTEGER NOT NULL, spec_json TEXT NOT NULL,
                content_sha256 TEXT NOT NULL, created_at TEXT NOT NULL,
                UNIQUE(work_id, revision)
            );
            CREATE TABLE pages (
                id TEXT PRIMARY KEY,
                work_id TEXT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
                page_key TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('main','appendix')),
                sort_order INTEGER NOT NULL, adopted_candidate_id TEXT, adopted_at TEXT,
                UNIQUE(work_id, page_key)
            );
            CREATE TABLE candidates (
                id TEXT PRIMARY KEY,
                work_id TEXT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
                page_key TEXT NOT NULL, job_id TEXT NOT NULL DEFAULT '',
                storyboard_rev INTEGER NOT NULL DEFAULT 0,
                manuscript_sha256 TEXT NOT NULL DEFAULT '',
                prompt_sha256 TEXT NOT NULL DEFAULT '',
                image_path TEXT NOT NULL, image_sha256 TEXT NOT NULL,
                text_check_json TEXT, review_json TEXT,
                status TEXT NOT NULL DEFAULT 'ready', created_at TEXT NOT NULL
            );
            CREATE TABLE publications (
                work_id TEXT PRIMARY KEY REFERENCES works(id) ON DELETE CASCADE,
                requirements TEXT NOT NULL DEFAULT '',
                titles_json TEXT NOT NULL DEFAULT '[]',
                bodies_json TEXT NOT NULL DEFAULT '[]',
                hashtags_json TEXT NOT NULL DEFAULT '[]',
                selected_json TEXT NOT NULL DEFAULT '{}',
                content_sha256 TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            "INSERT INTO works(id, title, materials, active_storyboard_rev, created_at, updated_at) "
            "VALUES('w-legacy', '旧版1.0.1作品', '旧参考资料', 1, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO storyboards(work_id, revision, spec_json, content_sha256, created_at) "
            "VALUES('w-legacy', 1, ?, ?, '2026-01-01T00:00:01Z')",
            (stable_json(spec), sb_sha),
        )
        conn.execute(
            "INSERT INTO pages(id, work_id, page_key, role, sort_order, adopted_candidate_id, adopted_at) "
            "VALUES('pg-1', 'w-legacy', 'p1', 'main', 0, 'cand-1', '2026-01-01T00:00:02Z')"
        )
        conn.execute(
            "INSERT INTO candidates(id, work_id, page_key, storyboard_rev, manuscript_sha256, image_path, image_sha256, created_at) "
            "VALUES('cand-1', 'w-legacy', 'p1', 1, ?, ?, ?, '2026-01-01T00:00:02Z')",
            (p1_sha, img_rel, img_sha),
        )
        conn.execute(
            "INSERT INTO publications(work_id, titles_json, selected_json, content_sha256, updated_at) "
            "VALUES('w-legacy', ?, ?, ?, '2026-01-01T00:00:03Z')",
            (
                json.dumps([{"id": "t1", "angle": "实操", "text": "旧版标题", "content_sha256": legacy_pub_sha}], ensure_ascii=False),
                json.dumps({"title_id": "t1", "body_id": None, "hashtag_id": None}),
                legacy_pub_sha,
            ),
        )
        conn.commit()
        conn.close()

        class _StubBackend:
            def probe(self) -> dict:
                return {"ok": True}

            def start(self, request: object, on_event: object) -> ExecutionResult:
                return ExecutionResult(text="ok")

            def respond(self, task_id: str, request_id: str, answer: dict) -> None:
                return None

            def cancel(self, task_id: str) -> None:
                return None

        db = Database(old_dir)
        try:
            self.assertEqual(db.query_one("SELECT value FROM schema_meta WHERE key = 'schema_version'"), {"value": "1"})
            work_cols = {r["name"] for r in db.query_all("PRAGMA table_info(works)")}
            self.assertIn("active_intent_rev", work_cols)
            tables = {r["name"] for r in db.query_all("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertIn("work_intents", tables)
            self.assertIn("work_reviews", tables)
            indexes = {r["name"] for r in db.query_all("SELECT name FROM sqlite_master WHERE type='index'")}
            self.assertIn("idx_work_reviews_work_kind", indexes)
            w_row = db.query_one("SELECT title, materials, active_intent_rev FROM works WHERE id = 'w-legacy'")
            self.assertEqual(w_row, {"title": "旧版1.0.1作品", "materials": "旧参考资料", "active_intent_rev": 0})

            chat = ChatService(db, _StubBackend())
            exp = ExportService(db)
            self.assertIsNone(chat.get_narrative_review("w-legacy"))
            self.assertIsNone(chat.get_work_review("w-legacy"))
            intent_view = chat.get_intent("w-legacy")
            self.assertEqual(intent_view["revision"], 0)
            self.assertTrue(intent_view["is_empty"])
            self.assertEqual(intent_view["content_sha256"], "")
            self.assertEqual(intent_view["history"], [])
            self.assertEqual(intent_view["intent"], EMPTY_CREATIVE_INTENT)

            # Existing publication remains fresh (legacy digest preserved) and exports cleanly
            pub_view = chat.get_publication("w-legacy")
            self.assertFalse(pub_view["stale"])
            self.assertEqual(pub_view["current_content_sha256"], legacy_pub_sha)
            import io
            import zipfile
            zip_bytes, _ = exp.export_zip("w-legacy")
            with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
                self.assertFalse(json.loads(zf.read("publication.json").decode("utf-8"))["stale"])
                self.assertNotIn("creative_intent", json.loads(zf.read("report.json").decode("utf-8")))

            # Legacy work can seamlessly save & restore creative intent afterwards
            saved = chat.save_intent("w-legacy", {"core_question": "新增核心问题"}, expected_revision=0)
            self.assertEqual(saved["revision"], 1)
            self.assertFalse(saved["is_empty"])
            self.assertTrue(chat.get_publication("w-legacy")["stale"])
        finally:
            db.close()

    def test_draw_reasoning_effort_and_craft_rule_image_priority_cap(self) -> None:
        from comic_workbench.models import (
            DEFAULT_SETTINGS,
            MAX_DRAW_INJECTED_RULES,
            default_craft_rules,
            resolve_craft_rules,
        )

        self.assertEqual(DEFAULT_SETTINGS["draw_reasoning_effort"], "low")
        self.assertEqual(MAX_DRAW_INJECTED_RULES, 3)
        self.assertTrue(all(r["scope"] == "storyboard_review" for r in default_craft_rules()))

        with tempfile.TemporaryDirectory(prefix="cw-v1-draw-effort-") as td:
            db = Database(td)
            try:
                # 1. Default & validation
                s0 = db.get_settings()
                self.assertEqual(s0["draw_reasoning_effort"], "low")
                s1 = db.update_settings({"draw_reasoning_effort": ""}, expected_revision=s0["revision"])
                self.assertEqual(s1["draw_reasoning_effort"], "")
                s2 = db.update_settings({"draw_reasoning_effort": "medium"}, expected_revision=s1["revision"])
                self.assertEqual(s2["draw_reasoning_effort"], "medium")
                for bad in ("xhigh", "ultra", 123, None):
                    with self.assertRaises(ValueError):
                        db.update_settings({"draw_reasoning_effort": bad}, expected_revision=s2["revision"])
            finally:
                db.close()

        # 2. Image stage excludes storyboard_review, prioritizes project rules, caps at 3
        g_rules = [
            *default_craft_rules(),
            {"id": "g_draw_1", "title": "全局绘图1", "scope": "all", "enabled": True, "builtin": False, "source": "manual", "content": "c1"},
            {"id": "g_draw_2", "title": "全局绘图2", "scope": "storyboard_draw", "enabled": True, "builtin": False, "source": "manual", "content": "c2"},
            {"id": "g_draw_3", "title": "全局绘图3", "scope": "all", "enabled": True, "builtin": False, "source": "manual", "content": "c3"},
        ]
        ps = {
            "disabled_rule_ids": ["g_draw_2"],
            "craft_rules": [
                {"id": "p_draw_1", "title": "项目绘图1", "scope": "all", "enabled": True, "builtin": False, "source": "manual", "content": "p1"},
                {"id": "p_draw_2", "title": "项目绘图2", "scope": "storyboard_draw", "enabled": True, "builtin": False, "source": "manual", "content": "p2"},
                {"id": "p_sb_only", "title": "项目分镜复核", "scope": "storyboard_review", "enabled": True, "builtin": False, "source": "manual", "content": "p3"},
            ],
        }
        img_rules = resolve_craft_rules(g_rules, ps, stage="image")
        self.assertEqual([r["id"] for r in img_rules], ["p_draw_1", "p_draw_2", "g_draw_1"])
        sb_rules = resolve_craft_rules(g_rules, ps, stage="storyboard")
        self.assertIn("builtin_panel_density_aspect", {r["id"] for r in sb_rules})
        self.assertIn("p_sb_only", {r["id"] for r in sb_rules})
        self.assertNotIn("g_draw_2", {r["id"] for r in sb_rules})
        rev_rules = resolve_craft_rules(g_rules, ps, stage="review")
        self.assertIn("builtin_panel_density_aspect", {r["id"] for r in rev_rules})
        self.assertNotIn("p_draw_2", {r["id"] for r in rev_rules})


if __name__ == "__main__":
    unittest.main()
