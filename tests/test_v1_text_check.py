"""Comprehensive tests for v1.0 blind text verification and prompt builders."""

from __future__ import annotations

import ast
import json
import sys
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PACKAGE))

from comic_workbench import models, prompts, text_check
from comic_workbench.backend import ExecutionError, validate_json_output


def _sample_storyboard() -> dict:
    return models.validate_storyboard({
        'title': '04｜缓存抽屉怎么省时间',
        'subtitle': '系列副标题',
        'footer': '知识漫画工坊 · 原生整页',
        'core_question': '相同参数为什么能直接复用结果？',
        'art_direction': '清爽科普条漫，蓝橙双色点缀，线条清晰。',
        'characters': [
            {'name': '阿明', 'appearance': '短发穿蓝格子衬衫，戴黑框眼镜'},
            {'name': '小柚', 'appearance': '马尾辫穿米白卫衣'},
        ],
        'pages': [
            {
                'page_key': 'p1', 'role': 'main', 'subtitle': '第一页专属副标题', 'purpose': '引出重复计算痛点',
                'panels': [
                    {
                        'scene': '阿明盯着发烫的笔记本电脑，屏幕不断重复查询同一用户。',
                        'shot_focus': '屏幕日志与阿明皱眉的表情',
                        'dialogue': [
                            {'speaker': '阿明', 'text': '相同参数，取出结果。'},
                            {'speaker': '小柚', 'text': '先查抽屉，再算账。'},
                        ],
                        'interface_label': '状态：待确认',
                        'screen_text': 'def load(key):\n    return cache[key]',
                        'diagram': {'rows': [{'items': ['key', '12']}]},
                    },
                ],
            },
            {
                'page_key': 'p2', 'role': 'main', 'purpose': '展开命中与未命中路径',
                'panels': [{'scene': '小柚拉开抽屉拿出结果卡片。', 'dialogue': [{'speaker': '小柚', 'text': '命中直接返回。'}]}],
            },
            {
                'page_key': 'p3', 'role': 'main', 'purpose': '说明过期策略',
                'panels': [{'scene': '闹钟提醒卡片过期。', 'dialogue': [{'speaker': '阿明', 'text': '到点就刷新。'}]}],
            },
            {
                'page_key': 'p4', 'role': 'main', 'purpose': '对比前后耗时',
                'panels': [{'scene': '计时器从 500ms 降到 2ms。', 'screen_text': '创建成功\n创建成功'}],
            },
            {
                'page_key': 'appendix', 'role': 'appendix', 'page_label': '附页', 'purpose': '总结与互动提问',
                'panels': [{'scene': '角色举起总结白板。', 'dialogue': [{'speaker': '小柚', 'text': '你在项目里怎么设 TTL？'}]}],
            },
        ],
    })


def _obs_from_reqs(reqs: list[dict]) -> list[dict]:
    return [
        {
            'id': f'b{i}', 'text': r['text'], 'order': i, 'readable': 'readable',
            'speaker': r.get('speaker', ''), 'object_id': f'obj-{i}',
            'panel': r.get('panel', 0), 'region': r.get('role', 'unknown') or 'unknown',
        }
        for i, r in enumerate(reqs, 1)
    ]


def _review_payload(
    *, summary: str = '整页复核完成。', statuses: dict[str, str] | None = None,
    issues: list[dict] | None = None, previous_issues: list[dict] | None = None,
    evidences: dict[str, str] | None = None,
) -> dict:
    st = {k: 'pass' for k in text_check.REVIEW_CRITERIA}
    if statuses:
        st.update(statuses)
    ev = {k: f'{k} 核对完成' for k in text_check.REVIEW_CRITERIA}
    if evidences:
        ev.update(evidences)
    return {
        'summary': summary,
        'checks': [{'requirement': k, 'status': st[k], 'evidence': ev[k]} for k in text_check.REVIEW_CRITERIA],
        'issues': issues or [],
        'previous_issues': previous_issues or [],
    }


class BlindReadContractTests(unittest.TestCase):
    def test_blind_read_request_contains_no_manuscript_and_instructs_blind_read(self):
        prompt, instructions = text_check.blind_read_request()
        combined = prompt + '\n' + instructions
        self.assertIn('uncertain', combined)
        self.assertIn('object_id', combined)
        self.assertIn('1 到 12', combined)
        self.assertIn('，。？！：', combined)
        self.assertIn('标为 readable', combined)
        self.assertIn('不要自行编造', combined)
        for forbidden in ('相同参数', '{manuscript}', '{storyboard}', '原稿文案如下'):
            self.assertNotIn(forbidden, combined)

    def test_parse_blind_read_valid_defaults_and_panels_5_to_12(self):
        raw = json.dumps({'blocks': [
            {'id': 'b1', 'text': '页眉标题', 'order': 1, 'readable': 'readable'},
            {'id': 'b2', 'text': '第十二格对白', 'order': 2, 'readable': 'uncertain', 'panel': 12, 'region': 'dialogue', 'speaker': '阿明', 'object_id': 'o2'},
            {'id': 'b3', 'text': '第五格标签', 'order': 3, 'readable': 'readable', 'panel': 5, 'region': 'interface'},
        ]}, ensure_ascii=False)
        blocks = text_check.parse_blind_read(raw)
        self.assertIsNotNone(blocks)
        assert blocks is not None
        self.assertEqual(len(blocks), 3)
        self.assertEqual(blocks[0]['panel'], 0)
        self.assertEqual(blocks[0]['region'], 'unknown')
        self.assertEqual(blocks[0]['object_id'], '')
        self.assertEqual(blocks[0]['speaker'], '')
        self.assertEqual(blocks[1]['panel'], 12)
        self.assertEqual(blocks[2]['panel'], 5)

    def test_parse_blind_read_fails_closed_on_invalid_inputs(self):
        bad_inputs = [
            '', '   ', 'not json', '[]', json.dumps(_sample_storyboard(), ensure_ascii=False),
            '{"blocks":[{"id":"a","text":"缺字段"}]}',
            '{"blocks":[{"id":"a","text":"越界","order":1,"readable":"readable","panel":13}]}',
            '{"blocks":[{"id":"a","text":"负数","order":1,"readable":"readable","panel":-1}]}',
            '{"blocks":[{"id":"a","text":"布尔格","order":1,"readable":"readable","panel":true}]}',
            '{"blocks":[{"id":"a","text":"非法区","order":1,"readable":"readable","region":"header"}]}',
            '{"blocks":[{"id":"a","text":"重复键","order":1,"readable":"readable"}],"blocks":[]}',
            '{"blocks":[{"id":"a","text":"额外键","order":1,"readable":"readable","extra":1}]}',
        ]
        for raw in bad_inputs:
            self.assertIsNone(text_check.parse_blind_read(raw), f'Expected None for: {raw[:60]}')


class ComparePageTextRegressionTests(unittest.TestCase):
    def test_exact_pass_on_main_and_appendix_pages(self):
        spec = _sample_storyboard()
        for page_key, expected_mark in (('p1', '1/4'), ('appendix', '附页')):
            reqs = models.extract_page_text_requirements(spec, page_key)
            self.assertIn(expected_mark, [r['text'] for r in reqs])
            res = text_check.compare_page_text(reqs, _obs_from_reqs(reqs))
            self.assertEqual(res['decision'], 'pass')
            self.assertEqual(res['issues'], [])
            self.assertEqual(len(res['matches']), len(reqs))

    def test_visual_wrap_merge_same_object_vs_distinct_objects_and_panels(self):
        req = [{'id': 'p1_d1', 'kind': 'prose', 'text': '这句对白，必须完整。', 'source': 'panel_1.dialogue_1', 'speaker': '阿明', 'panel': 1, 'role': 'dialogue', 'line': 1}]
        same_obj = [
            {'id': 'b1', 'text': '这句对白，', 'order': 1, 'readable': 'readable', 'speaker': '阿明', 'object_id': 'bubble-1', 'panel': 1, 'region': 'dialogue'},
            {'id': 'b2', 'text': '必须完整。', 'order': 2, 'readable': 'readable', 'speaker': '阿明', 'object_id': 'bubble-1', 'panel': 1, 'region': 'dialogue'},
        ]
        self.assertEqual(text_check.compare_page_text(req, same_obj)['decision'], 'pass')
        diff_obj = [same_obj[0], {**same_obj[1], 'object_id': 'bubble-2'}]
        self.assertNotEqual(text_check.compare_page_text(req, diff_obj)['decision'], 'pass')
        no_obj = [{**same_obj[0], 'object_id': ''}, {**same_obj[1], 'object_id': ''}]
        self.assertNotEqual(text_check.compare_page_text(req, no_obj)['decision'], 'pass')
        diff_panel = [same_obj[0], {**same_obj[1], 'panel': 2}]
        self.assertNotEqual(text_check.compare_page_text(req, diff_panel)['decision'], 'pass')
        non_consecutive = [same_obj[0], {**same_obj[1], 'order': 4}]
        self.assertNotEqual(text_check.compare_page_text(req, non_consecutive)['decision'], 'pass')
        # Same _origin multiline screen label wraps and merges back cleanly
        screen_req = [{'id': 'p1_s', 'kind': 'screen', 'text': '完整卡片标题', 'source': 'panel_1.screen_text', 'speaker': '', 'panel': 1, 'role': 'screen', 'line': 0}]
        multiline_obs = [{'id': 'b1', 'text': '完整卡片\n标题', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': '', 'panel': 1, 'region': 'screen'}]
        self.assertEqual(text_check.compare_page_text(screen_req, multiline_obs)['decision'], 'pass')

    def test_repeat_count_preserved_without_global_dedup(self):
        spec = _sample_storyboard()
        reqs = models.extract_page_text_requirements(spec, 'p4')
        base_obs = _obs_from_reqs(reqs)
        # p4 screen_text is "创建成功\n创建成功" -> splits into 2 row requirements
        self.assertEqual(text_check.compare_page_text(reqs, base_obs)['decision'], 'pass')
        # 3 observed vs 2 expected -> 1 extra
        three_obs = [b for b in base_obs if b['text'] != '创建成功\n创建成功'] + [
            {'id': 'e1', 'text': '创建成功', 'order': 10, 'readable': 'readable', 'speaker': '', 'object_id': 's1', 'panel': 1, 'region': 'screen'},
            {'id': 'e2', 'text': '创建成功', 'order': 11, 'readable': 'readable', 'speaker': '', 'object_id': 's2', 'panel': 1, 'region': 'screen'},
            {'id': 'e3', 'text': '创建成功', 'order': 12, 'readable': 'readable', 'speaker': '', 'object_id': 's3', 'panel': 1, 'region': 'screen'},
        ]
        res_extra = text_check.compare_page_text(reqs, three_obs)
        self.assertEqual(res_extra['decision'], 'differ')
        self.assertEqual(len(res_extra['issues']), 1)
        self.assertTrue(res_extra['issues'][0]['id'].startswith('text-extra-'))
        # 1 observed vs 2 expected -> 1 missing
        one_obs = three_obs[:-2]
        res_miss = text_check.compare_page_text(reqs, one_obs)
        self.assertEqual(res_miss['decision'], 'differ')
        self.assertEqual(len(res_miss['issues']), 1)
        self.assertTrue(res_miss['issues'][0]['id'].startswith('text-missing-'))

    def test_status_word_change_and_speaker_swap_and_dialogue_order(self):
        spec = _sample_storyboard()
        reqs = models.extract_page_text_requirements(spec, 'p1')
        # Status word: 待确认 -> 已确认
        obs_status = _obs_from_reqs(reqs)
        for blk in obs_status:
            if blk['text'] == '状态：待确认':
                blk['text'] = '状态：已确认'
        res = text_check.compare_page_text(reqs, obs_status)
        self.assertEqual(res['decision'], 'differ')
        self.assertTrue(any(i['id'] == 'text-status-p1_interface' for i in res['issues']))
        # Speaker swap
        obs_spk = _obs_from_reqs(reqs)
        for blk in obs_spk:
            if blk['text'] == '相同参数，取出结果。':
                blk['speaker'] = '小柚'
        res_spk = text_check.compare_page_text(reqs, obs_spk)
        self.assertEqual(res_spk['decision'], 'differ')
        self.assertTrue(any(i['id'] == 'text-speaker-p1_d1' for i in res_spk['issues']))
        # Dialogue reading order swap
        obs_ord = _obs_from_reqs(reqs)
        d1 = next(b for b in obs_ord if b['text'] == '相同参数，取出结果。')
        d2 = next(b for b in obs_ord if b['text'] == '先查抽屉，再算账。')
        d1['order'], d2['order'] = d2['order'], d1['order']
        res_ord = text_check.compare_page_text(reqs, obs_ord)
        self.assertEqual(res_ord['decision'], 'differ')
        self.assertTrue(any(i['id'] == 'text-order-dialogue' for i in res_ord['issues']))

    def test_code_exact_vs_prose_wrap(self):
        spec = _sample_storyboard()
        reqs = models.extract_page_text_requirements(spec, 'p1')
        # Prose wrap passes
        obs_wrap = _obs_from_reqs(reqs)
        for blk in obs_wrap:
            if blk['text'] == '相同参数，取出结果。':
                blk['text'] = '相同参数，\n取出结果。'
        self.assertEqual(text_check.compare_page_text(reqs, obs_wrap)['decision'], 'pass')
        # Code indentation change fails
        obs_indent = _obs_from_reqs(reqs)
        for blk in obs_indent:
            if 'def load' in blk['text']:
                blk['text'] = 'def load(key):\n  return cache[key]'
        res_code = text_check.compare_page_text(reqs, obs_indent)
        self.assertEqual(res_code['decision'], 'differ')
        self.assertTrue(any(i['id'].startswith('text-difference-p1_screen') for i in res_code['issues']))

    def test_near_symbol_pipe_marks_uncertain_without_exact_pass(self):
        reqs = [{'id': 'title', 'kind': 'prose', 'text': '04｜检查', 'source': 'title', 'speaker': '', 'panel': 0, 'role': 'title', 'line': 0}]
        obs = [{'id': 'b1', 'text': '04 | 检查', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 't1', 'panel': 0, 'region': 'title'}]
        res = text_check.compare_page_text(reqs, obs)
        self.assertEqual(res['decision'], 'uncertain')
        self.assertEqual(len(res['issues']), 1)
        self.assertEqual(res['issues'][0].get('certainty'), 'uncertain')
        self.assertIn('复看', res['issues'][0]['instruction'])

    def test_fuzzy_typo_pairing_and_stable_extra_ids(self):
        reqs = [{'id': 'd1', 'kind': 'prose', 'text': '相同参数，取出结果。', 'source': 'panel_1.dialogue_1', 'speaker': '', 'panel': 1, 'role': 'dialogue', 'line': 1}]
        obs = [{'id': 'b1', 'text': '相同参数，取出结过。', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 'o1', 'panel': 1, 'region': 'dialogue'}]
        res = text_check.compare_page_text(reqs, obs)
        self.assertEqual(res['decision'], 'differ')
        self.assertEqual([i['id'] for i in res['issues']], ['text-difference-d1'])
        # Extra text gets stable ID independent of reader's block id and nearest matched source
        obs_extra_a = [
            {'id': 'x1', 'text': '相同参数，取出结果。', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 'o1', 'panel': 1, 'region': 'dialogue'},
            {'id': 'x2', 'text': '多出来的注脚', 'order': 2, 'readable': 'readable', 'speaker': '', 'object_id': 'o2', 'panel': 1, 'region': 'unknown'},
        ]
        obs_extra_b = [{**obs_extra_a[0], 'id': 'renamed-1'}, {**obs_extra_a[1], 'id': 'renamed-2'}]
        res_a = text_check.compare_page_text(reqs, obs_extra_a)
        res_b = text_check.compare_page_text(reqs, obs_extra_b)
        self.assertEqual(res_a['issues'], res_b['issues'])
        self.assertTrue(res_a['issues'][0]['id'].startswith('text-extra-'))
        self.assertEqual(res_a['issues'][0]['location'], '第 1 格 · 对白 1')

    def test_region_compatibility_and_malformed_fail_closed(self):
        reqs = [
            {'id': 'pm', 'kind': 'data', 'text': '1/4', 'source': 'page_mark', 'speaker': '', 'panel': 0, 'role': 'page_mark', 'line': 0},
            {'id': 'diag', 'kind': 'data', 'text': '12', 'source': 'panel_1.diagram_1_1', 'speaker': '', 'panel': 1, 'role': 'diagram', 'line': 1},
            {'id': 'iface', 'kind': 'screen', 'text': '按钮', 'source': 'panel_1.interface_label', 'speaker': '', 'panel': 1, 'role': 'interface', 'line': 0},
        ]
        obs = [
            {'id': 'b1', 'text': '1/4', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': '', 'panel': 0, 'region': 'footer'},
            {'id': 'b2', 'text': '12', 'order': 2, 'readable': 'readable', 'speaker': '', 'object_id': '', 'panel': 1, 'region': 'screen'},
            {'id': 'b3', 'text': '按钮', 'order': 3, 'readable': 'readable', 'speaker': '', 'object_id': '', 'panel': 1, 'region': 'diagram'},
        ]
        self.assertEqual(text_check.compare_page_text(reqs, obs)['decision'], 'pass')
        # Wrong panel rejected
        wrong_panel = [obs[0], {**obs[1], 'panel': 2}, obs[2]]
        self.assertEqual(text_check.compare_page_text(reqs, wrong_panel)['decision'], 'differ')
        # Malformed observations force invalid
        self.assertEqual(text_check.compare_page_text(reqs, None)['decision'], 'invalid')
        self.assertEqual(text_check.compare_page_text(reqs, [{'id': 'b1', 'text': '1/4'}])['decision'], 'invalid')
        self.assertEqual(text_check.compare_page_text(reqs, ['not-a-dict'])['decision'], 'invalid')

    def test_whitespace_only_uncertain_block_never_passes(self):
        reqs = [{'id': 'pm', 'kind': 'data', 'text': '1/4', 'source': 'page_mark', 'speaker': '', 'panel': 0, 'role': 'page_mark', 'line': 0}]
        obs = [
            {'id': 'b1', 'text': '1/4', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': '', 'panel': 0, 'region': 'page_mark'},
            {'id': 'b2', 'text': '\n', 'order': 2, 'readable': 'uncertain', 'speaker': '', 'object_id': '', 'panel': 1, 'region': 'unknown'},
        ]
        res = text_check.compare_page_text(reqs, obs)
        self.assertEqual(res['decision'], 'uncertain')

    def test_human_location_translates_internal_keys_and_preserves_chinese(self):
        cases = {
            'title': '主标题',
            'global_subtitle': '整篇副标题',
            'subtitle': '副标题',
            'footer': '页脚',
            'page_mark': '页码',
            'panel_4.dialogue_1': '第 4 格 · 对白 1',
            'panel_2.screen_text': '第 2 格 · 屏幕文字',
            'panel_2.screen_text.row1': '第 2 格 · 屏幕文字',
            'panel_2.interface_label': '第 2 格 · 界面标签',
            'panel_1.diagram_1_2': '第 1 格 · 示意图',
            '对白顺序': '对白顺序',
            '自定义区域': '自定义区域',
        }
        for raw, expected in cases.items():
            self.assertEqual(text_check.human_location(raw), expected)

    def test_uncertain_title_verbatim_match_emits_single_minor_hint(self):
        reqs = [{'id': 'title', 'kind': 'prose', 'text': '合上电脑以后，谁帮我盯着？', 'source': 'title', 'speaker': '', 'panel': 0, 'role': 'title', 'line': 0}]
        obs = [{'id': 'b1', 'text': '合上电脑以后，谁帮我盯着？', 'order': 1, 'readable': 'uncertain', 'speaker': '', 'object_id': 't1', 'panel': 0, 'region': 'title'}]
        res = text_check.compare_page_text(reqs, obs)
        self.assertEqual(res['decision'], 'uncertain')
        self.assertIn('核心文案已对齐', res['summary'])
        self.assertEqual(len(res['issues']), 1)
        iss = res['issues'][0]
        self.assertEqual(iss['kind'], 'uncertain_match')
        self.assertEqual(iss['severity'], 'minor')
        self.assertEqual(iss['certainty'], 'uncertain')
        self.assertEqual(iss['location'], '主标题')
        self.assertFalse(any(i['kind'] in ('missing', 'extra', 'uncertain_text') for i in res['issues']))

    def test_multiline_dialogue_with_speaker_prefix_and_quotes_does_not_shatter(self):
        req = [{'id': 'p4_d1', 'kind': 'prose', 'text': '等会儿有人再推代码，测试又挂了呢？', 'source': 'panel_4.dialogue_1', 'speaker': '小林', 'panel': 4, 'role': 'dialogue', 'line': 1}]
        # 1. Single multiline block (readable) -> pass with zero issues
        single_readable = [{'id': 'b1', 'text': '小林：「等会儿有人再推\n代码，测试又挂了呢？」', 'order': 1, 'readable': 'readable', 'speaker': '小林', 'object_id': 'bub-4', 'panel': 4, 'region': 'dialogue'}]
        res_sr = text_check.compare_page_text(req, single_readable)
        self.assertEqual(res_sr['decision'], 'pass')
        self.assertEqual(res_sr['issues'], [])
        # 2. Single multiline block (uncertain) -> single minor uncertain_match, zero missing/extra
        single_uncertain = [{**single_readable[0], 'readable': 'uncertain'}]
        res_su = text_check.compare_page_text(req, single_uncertain)
        self.assertEqual(res_su['decision'], 'uncertain')
        self.assertEqual([(i['kind'], i['severity'], i['location']) for i in res_su['issues']], [('uncertain_match', 'minor', '第 4 格 · 对白 1')])
        # 3. Two adjacent same-object blocks (readable) -> merges cleanly and passes
        two_readable = [
            {'id': 'b1', 'text': '小林：「等会儿有人再推', 'order': 1, 'readable': 'readable', 'speaker': '小林', 'object_id': 'bub-4', 'panel': 4, 'region': 'dialogue'},
            {'id': 'b2', 'text': '代码，测试又挂了呢？」', 'order': 2, 'readable': 'readable', 'speaker': '小林', 'object_id': 'bub-4', 'panel': 4, 'region': 'dialogue'},
        ]
        res_tr = text_check.compare_page_text(req, two_readable)
        self.assertEqual(res_tr['decision'], 'pass')
        self.assertEqual(res_tr['issues'], [])
        # 4. Two adjacent same-object blocks (mixed readable + uncertain) -> merged block becomes uncertain_match
        two_mixed = [two_readable[0], {**two_readable[1], 'readable': 'uncertain'}]
        res_tm = text_check.compare_page_text(req, two_mixed)
        self.assertEqual(res_tm['decision'], 'uncertain')
        self.assertEqual([(i['kind'], i['severity'], i.get('certainty')) for i in res_tm['issues']], [('uncertain_match', 'minor', 'uncertain')])
        # 5. Three adjacent same-object blocks (including split before closing quote) -> merges cleanly
        three_blocks = [
            {'id': 'b1', 'text': '小林：「等会儿', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 'bub-4', 'panel': 4, 'region': 'dialogue'},
            {'id': 'b2', 'text': '有人再推代码，', 'order': 2, 'readable': 'readable', 'speaker': '', 'object_id': 'bub-4', 'panel': 4, 'region': 'dialogue'},
            {'id': 'b3', 'text': '测试又挂了呢？」', 'order': 3, 'readable': 'readable', 'speaker': '', 'object_id': 'bub-4', 'panel': 4, 'region': 'dialogue'},
        ]
        self.assertEqual(text_check.compare_page_text(req, three_blocks)['decision'], 'pass')

    def test_wrong_inline_speaker_prefix_caught_as_speaker_mismatch(self):
        req = [{'id': 'p4_d1', 'kind': 'prose', 'text': '等会儿有人再推代码，测试又挂了呢？', 'source': 'panel_4.dialogue_1', 'speaker': '小林', 'panel': 4, 'role': 'dialogue', 'line': 1}]
        obs = [{'id': 'b1', 'text': '老王：「等会儿有人再推代码，测试又挂了呢？」', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 'bub-4', 'panel': 4, 'region': 'dialogue'}]
        res = text_check.compare_page_text(req, obs)
        self.assertEqual(res['decision'], 'differ')
        self.assertEqual(len(res['issues']), 1)
        iss = res['issues'][0]
        self.assertEqual(iss['id'], 'text-speaker-p4_d1')
        self.assertEqual(iss['kind'], 'speaker')
        self.assertEqual(iss['severity'], 'major')
        self.assertEqual(iss['location'], '第 4 格 · 对白 1')

    def test_dialogue_wrapper_preserves_normal_colon_and_non_enclosing_quotes(self):
        # Normal dialogue containing colon when expected_speaker is empty must not be stripped
        self.assertEqual(text_check._strip_dialogue_wrapper('注意：先保存再运行。', ''), ('注意：先保存再运行。', ''))
        # Non-enclosing quotes like 「甲」和「乙」 must not be corrupted
        self.assertEqual(text_check._strip_dialogue_wrapper('「甲」和「乙」', '小林'), ('「甲」和「乙」', ''))
        # Dialogue containing a colon with outer quotes still matches expected text verbatim
        req = [{'id': 'p1_d1', 'kind': 'prose', 'text': '注意：先保存再运行。', 'source': 'panel_1.dialogue_1', 'speaker': '小林', 'panel': 1, 'role': 'dialogue', 'line': 1}]
        obs = [{'id': 'b1', 'text': '「注意：先保存再运行。」', 'order': 1, 'readable': 'readable', 'speaker': '小林', 'object_id': 'b1', 'panel': 1, 'region': 'dialogue'}]
        self.assertEqual(text_check.compare_page_text(req, obs)['decision'], 'pass')

    def test_decorative_symbol_vs_real_extra_and_uncertain_fuzzy_pairing(self):
        req = [{'id': 'p2_s', 'kind': 'screen', 'text': 'pytest -q', 'source': 'panel_2.screen_text', 'speaker': '', 'panel': 2, 'role': 'screen', 'line': 0}]
        # Isolated terminal prompt '>' -> minor decorative_symbol
        obs_sym = [
            {'id': 'b1', 'text': 'pytest -q', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 's1', 'panel': 2, 'region': 'screen'},
            {'id': 'b2', 'text': '>', 'order': 2, 'readable': 'readable', 'speaker': '', 'object_id': 's2', 'panel': 2, 'region': 'screen'},
        ]
        res_sym = text_check.compare_page_text(req, obs_sym)
        self.assertEqual(res_sym['decision'], 'uncertain')
        self.assertEqual(len(res_sym['issues']), 1)
        self.assertEqual(res_sym['issues'][0]['kind'], 'decorative_symbol')
        self.assertEqual(res_sym['issues'][0]['severity'], 'minor')
        self.assertEqual(res_sym['issues'][0]['certainty'], 'uncertain')
        self.assertEqual(res_sym['issues'][0]['location'], '界面小符号')
        # Short alphanumeric 'OK' in screen is NOT decorative
        obs_alnum = [obs_sym[0], {**obs_sym[1], 'text': 'OK'}]
        res_alnum = text_check.compare_page_text(req, obs_alnum)
        self.assertEqual(res_alnum['decision'], 'differ')
        self.assertEqual(res_alnum['issues'][0]['kind'], 'extra')
        self.assertEqual(res_alnum['issues'][0]['severity'], 'major')
        # Fuzzy typo on an uncertain block pairs as ONE difference issue (no missing + extra double-report)
        req_dlg = [{'id': 'p1_d1', 'kind': 'prose', 'text': '相同参数，取出结果。', 'source': 'panel_1.dialogue_1', 'speaker': '阿明', 'panel': 1, 'role': 'dialogue', 'line': 1}]
        obs_fuzzy_unc = [{'id': 'b1', 'text': '相同参数，取出结过。', 'order': 1, 'readable': 'uncertain', 'speaker': '阿明', 'object_id': 'd1', 'panel': 1, 'region': 'dialogue'}]
        res_fu = text_check.compare_page_text(req_dlg, obs_fuzzy_unc)
        self.assertEqual(res_fu['decision'], 'uncertain')
        self.assertEqual(len(res_fu['issues']), 1)
        self.assertEqual(res_fu['issues'][0]['kind'], 'difference')
        self.assertEqual(res_fu['issues'][0]['severity'], 'major')
        self.assertEqual(res_fu['issues'][0]['certainty'], 'uncertain')
        self.assertEqual(res_fu['issues'][0]['location'], '第 1 格 · 对白 1')
        # Confirmed major difference + minor uncertain_match -> decision stays 'differ'
        reqs_mix = [
            {'id': 'title', 'kind': 'prose', 'text': '缓存机制', 'source': 'title', 'speaker': '', 'panel': 0, 'role': 'title', 'line': 0},
            req_dlg[0],
        ]
        obs_mix = [
            {'id': 'b0', 'text': '缓存机制', 'order': 1, 'readable': 'uncertain', 'speaker': '', 'object_id': 't0', 'panel': 0, 'region': 'title'},
            {'id': 'b1', 'text': '相同参数，取出结过。', 'order': 2, 'readable': 'readable', 'speaker': '阿明', 'object_id': 'd1', 'panel': 1, 'region': 'dialogue'},
        ]
        res_mix = text_check.compare_page_text(reqs_mix, obs_mix)
        self.assertEqual(res_mix['decision'], 'differ')
        self.assertEqual({i['kind'] for i in res_mix['issues']}, {'uncertain_match', 'difference'})

    def test_composite_minor_page_and_wrapped_bubble_with_typo_no_double_report(self):
        # Composite page: uncertain verbatim title + wrapped uncertain dialogue with speaker+quotes + terminal '>'
        reqs = [
            {'id': 'title', 'kind': 'prose', 'text': '合上电脑以后，谁帮我盯着？', 'source': 'title', 'speaker': '', 'panel': 0, 'role': 'title', 'line': 0},
            {'id': 'p2_s', 'kind': 'screen', 'text': 'pytest -q', 'source': 'panel_2.screen_text', 'speaker': '', 'panel': 2, 'role': 'screen', 'line': 0},
            {'id': 'p4_d1', 'kind': 'prose', 'text': '等会儿有人再推代码，测试又挂了呢？', 'source': 'panel_4.dialogue_1', 'speaker': '小林', 'panel': 4, 'role': 'dialogue', 'line': 1},
        ]
        obs = [
            {'id': 'b1', 'text': '合上电脑以后，谁帮我盯着？', 'order': 1, 'readable': 'uncertain', 'speaker': '', 'object_id': 't1', 'panel': 0, 'region': 'title'},
            {'id': 'b2', 'text': '>', 'order': 2, 'readable': 'readable', 'speaker': '', 'object_id': 's0', 'panel': 2, 'region': 'screen'},
            {'id': 'b3', 'text': 'pytest -q', 'order': 3, 'readable': 'readable', 'speaker': '', 'object_id': 's1', 'panel': 2, 'region': 'screen'},
            {'id': 'b4', 'text': '小林：「等会儿有人再推\n代码，测试又挂了呢？」', 'order': 4, 'readable': 'uncertain', 'speaker': '小林', 'object_id': 'd4', 'panel': 4, 'region': 'dialogue'},
        ]
        res = text_check.compare_page_text(reqs, obs)
        self.assertEqual(res['decision'], 'uncertain')
        self.assertEqual(res['summary'], '核心文案已对齐，有 3 处轻微提示建议目视确认。')
        self.assertTrue(all(i['severity'] == 'minor' for i in res['issues']))
        self.assertEqual([i['kind'] for i in res['issues']], ['uncertain_match', 'uncertain_match', 'decorative_symbol'])
        # Wrapped bubble across 2 same-object blocks with a 1-char typo -> single difference, zero missing/extra
        req_only_dlg = [reqs[2]]
        obs_typo_wrapped = [
            {'id': 'b1', 'text': '小林：「等会儿有人再推', 'order': 1, 'readable': 'readable', 'speaker': '小林', 'object_id': 'd4', 'panel': 4, 'region': 'dialogue'},
            {'id': 'b2', 'text': '代码，测试又跨了呢？」', 'order': 2, 'readable': 'readable', 'speaker': '小林', 'object_id': 'd4', 'panel': 4, 'region': 'dialogue'},
        ]
        res_tw = text_check.compare_page_text(req_only_dlg, obs_typo_wrapped)
        self.assertEqual(res_tw['decision'], 'differ')
        self.assertEqual([(i['kind'], i['location']) for i in res_tw['issues']], [('difference', '第 4 格 · 对白 1')])

    def test_monotonic_shifted_panel_and_space_wrap_pass_home_server_scenario(self):
        # Exact 3/6 home-server scenario: panels 1-3 normal, panel 3 drawn as 3 sub-panels
        # so all 4 items of panel 4 are numbered panel=6, including space-wrapped screen text.
        reqs = [
            {'id': 'title', 'kind': 'prose', 'text': '把测试托付给家用小主机', 'source': 'title', 'speaker': '', 'panel': 0, 'role': 'title', 'line': 0},
            {'id': 'pm', 'kind': 'data', 'text': '3/6', 'source': 'page_mark', 'speaker': '', 'panel': 0, 'role': 'page_mark', 'line': 0},
            {'id': 'p1_d1', 'kind': 'prose', 'text': '先把旧电脑接上电。', 'source': 'panel_1.dialogue_1', 'speaker': '小林', 'panel': 1, 'role': 'dialogue', 'line': 1},
            {'id': 'p2_d1', 'kind': 'prose', 'text': '定时任务每十分钟巡检一次。', 'source': 'panel_2.dialogue_1', 'speaker': '小林', 'panel': 2, 'role': 'dialogue', 'line': 1},
            {'id': 'p3_s1', 'kind': 'screen', 'text': '检测到新提交，开始运行测试', 'source': 'panel_3.screen_text', 'speaker': '', 'panel': 3, 'role': 'screen', 'line': 0},
            {'id': 'p4_iface', 'kind': 'screen', 'text': '测试助手', 'source': 'panel_4.interface_label', 'speaker': '', 'panel': 4, 'role': 'interface', 'line': 0},
            {'id': 'p4_s1', 'kind': 'screen', 'text': '登录测试失败：预期状态码 200，实际为 500。', 'source': 'panel_4.screen_text.row1', 'speaker': '', 'panel': 4, 'role': 'screen', 'line': 0},
            {'id': 'p4_s2', 'kind': 'screen', 'text': '已定位到 auth.py 第 42 行', 'source': 'panel_4.screen_text.row2', 'speaker': '', 'panel': 4, 'role': 'screen', 'line': 0},
            {'id': 'p4_d1', 'kind': 'prose', 'text': '这样合上电脑也能第一时间收到提醒！', 'source': 'panel_4.dialogue_1', 'speaker': '小林', 'panel': 4, 'role': 'dialogue', 'line': 1},
        ]
        # Case A: panel 6 screen text split across two consecutive empty-object_id blocks at the space
        obs_split = [
            {'id': 'b1', 'text': '把测试托付给家用小主机', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 't1', 'panel': 0, 'region': 'title'},
            {'id': 'b2', 'text': '3/6', 'order': 2, 'readable': 'readable', 'speaker': '', 'object_id': 'pm', 'panel': 0, 'region': 'page_mark'},
            {'id': 'b3', 'text': '先把旧电脑接上电。', 'order': 3, 'readable': 'readable', 'speaker': '小林', 'object_id': 'd1', 'panel': 1, 'region': 'dialogue'},
            {'id': 'b4', 'text': '定时任务每十分钟巡检一次。', 'order': 4, 'readable': 'readable', 'speaker': '小林', 'object_id': 'd2', 'panel': 2, 'region': 'dialogue'},
            {'id': 'b5', 'text': '检测到新提交，开始运行测试', 'order': 5, 'readable': 'readable', 'speaker': '', 'object_id': 's3', 'panel': 3, 'region': 'screen'},
            {'id': 'b6', 'text': '测试助手', 'order': 6, 'readable': 'readable', 'speaker': '', 'object_id': '', 'panel': 6, 'region': 'interface'},
            {'id': 'b7', 'text': '登录测试失败：预期状态码', 'order': 7, 'readable': 'readable', 'speaker': '', 'object_id': '', 'panel': 6, 'region': 'screen'},
            {'id': 'b8', 'text': '200，实际为 500。', 'order': 8, 'readable': 'readable', 'speaker': '', 'object_id': '', 'panel': 6, 'region': 'screen'},
            {'id': 'b9', 'text': '已定位到 auth.py 第 42 行', 'order': 9, 'readable': 'readable', 'speaker': '', 'object_id': '', 'panel': 6, 'region': 'screen'},
            {'id': 'b10', 'text': '这样合上电脑也能第一时间收到提醒！', 'order': 10, 'readable': 'readable', 'speaker': '小林', 'object_id': 'd4', 'panel': 6, 'region': 'dialogue'},
        ]
        res_split = text_check.compare_page_text(reqs, obs_split)
        self.assertEqual(res_split['decision'], 'pass')
        self.assertEqual(res_split['issues'], [])
        self.assertEqual(len(res_split['matches']), len(reqs))

        # Case B: single multiline screen block with newline at the space
        obs_multiline = obs_split[:6] + [
            {'id': 'b7m', 'text': '登录测试失败：预期状态码\n200，实际为 500。', 'order': 7, 'readable': 'readable', 'speaker': '', 'object_id': '', 'panel': 6, 'region': 'screen'},
        ] + obs_split[8:]
        res_multi = text_check.compare_page_text(reqs, obs_multiline)
        self.assertEqual(res_multi['decision'], 'pass')
        self.assertEqual(res_multi['issues'], [])
        self.assertEqual(len(res_multi['matches']), len(reqs))

    def test_shifted_panel_with_single_typo_reports_only_difference(self):
        reqs = [
            {'id': 'p1_d1', 'kind': 'prose', 'text': '先把旧电脑接上电。', 'source': 'panel_1.dialogue_1', 'speaker': '小林', 'panel': 1, 'role': 'dialogue', 'line': 1},
            {'id': 'p2_d1', 'kind': 'prose', 'text': '定时任务每十分钟巡检一次。', 'source': 'panel_2.dialogue_1', 'speaker': '小林', 'panel': 2, 'role': 'dialogue', 'line': 1},
            {'id': 'p4_iface', 'kind': 'screen', 'text': '测试助手', 'source': 'panel_4.interface_label', 'speaker': '', 'panel': 4, 'role': 'interface', 'line': 0},
            {'id': 'p4_d1', 'kind': 'prose', 'text': '这样合上电脑也能第一时间收到提醒！', 'source': 'panel_4.dialogue_1', 'speaker': '小林', 'panel': 4, 'role': 'dialogue', 'line': 1},
        ]
        obs = [
            {'id': 'b1', 'text': '先把旧电脑接上电。', 'order': 1, 'readable': 'readable', 'speaker': '小林', 'object_id': 'd1', 'panel': 1, 'region': 'dialogue'},
            {'id': 'b2', 'text': '定时任务每十分钟巡检一次。', 'order': 2, 'readable': 'readable', 'speaker': '小林', 'object_id': 'd2', 'panel': 2, 'region': 'dialogue'},
            {'id': 'b3', 'text': '测试助手', 'order': 3, 'readable': 'readable', 'speaker': '', 'object_id': 'i4', 'panel': 6, 'region': 'interface'},
            {'id': 'b4', 'text': '这样合上电脑也能第一时间收到提型！', 'order': 4, 'readable': 'readable', 'speaker': '小林', 'object_id': 'd4', 'panel': 6, 'region': 'dialogue'},
        ]
        res = text_check.compare_page_text(reqs, obs)
        self.assertEqual(res['decision'], 'differ')
        self.assertEqual(len(res['issues']), 1)
        self.assertEqual(res['issues'][0]['kind'], 'difference')
        self.assertEqual(res['issues'][0]['id'], 'text-difference-p4_d1')
        self.assertEqual(res['issues'][0]['location'], '第 4 格 · 对白 1')
        self.assertFalse(any(i['kind'] in ('missing', 'extra') for i in res['issues']))

    def test_true_cross_panel_misplacement_emits_single_panel_mismatch_without_missing_or_extra(self):
        # 1. Single-panel split (same shape as wrong_panel): one item stayed in panel 1, another moved to panel 2
        reqs_split = [
            {'id': 'diag', 'kind': 'data', 'text': '12', 'source': 'panel_1.diagram_1_1', 'speaker': '', 'panel': 1, 'role': 'diagram', 'line': 1},
            {'id': 'iface', 'kind': 'screen', 'text': '按钮', 'source': 'panel_1.interface_label', 'speaker': '', 'panel': 1, 'role': 'interface', 'line': 0},
        ]
        obs_split = [
            {'id': 'b1', 'text': '12', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': '', 'panel': 2, 'region': 'screen'},
            {'id': 'b2', 'text': '按钮', 'order': 2, 'readable': 'readable', 'speaker': '', 'object_id': '', 'panel': 1, 'region': 'interface'},
        ]
        res_split = text_check.compare_page_text(reqs_split, obs_split)
        self.assertEqual(res_split['decision'], 'differ')
        self.assertEqual(len(res_split['issues']), 1)
        iss = res_split['issues'][0]
        self.assertEqual(iss['kind'], 'panel_mismatch')
        self.assertEqual(iss['id'], 'text-panel-diag')
        self.assertEqual(iss['location'], '第 1 格 · 示意图')
        self.assertEqual(iss['observed'], '在第 2 格读到「12」')
        self.assertEqual(iss['expected'], '应在第 1 格显示「12」')
        self.assertFalse(any(i['kind'] in ('missing', 'extra') for i in res_split['issues']))

        # 2. Two panels swapped (panel 1 <-> panel 2): both report panel_mismatch, zero missing/extra
        reqs_swap = [
            {'id': 'p1_d1', 'kind': 'prose', 'text': '第一格台词。', 'source': 'panel_1.dialogue_1', 'speaker': '小林', 'panel': 1, 'role': 'dialogue', 'line': 1},
            {'id': 'p2_d1', 'kind': 'prose', 'text': '第二格台词。', 'source': 'panel_2.dialogue_1', 'speaker': '小林', 'panel': 2, 'role': 'dialogue', 'line': 1},
        ]
        obs_swap = [
            {'id': 'b1', 'text': '第二格台词。', 'order': 1, 'readable': 'readable', 'speaker': '小林', 'object_id': 'o1', 'panel': 1, 'region': 'dialogue'},
            {'id': 'b2', 'text': '第一格台词。', 'order': 2, 'readable': 'readable', 'speaker': '小林', 'object_id': 'o2', 'panel': 2, 'region': 'dialogue'},
        ]
        res_swap = text_check.compare_page_text(reqs_swap, obs_swap)
        self.assertEqual(res_swap['decision'], 'differ')
        self.assertEqual([i['kind'] for i in res_swap['issues']], ['panel_mismatch', 'panel_mismatch'])
        self.assertTrue(all(i['id'].startswith('text-panel-') for i in res_swap['issues']))
        self.assertFalse(any(i['kind'] in ('missing', 'extra') for i in res_swap['issues']))

        # 3. Cross-panel collision into an already occupied panel (panel 2 text misplaced into panel 1)
        obs_collide = [
            {'id': 'b1', 'text': '第一格台词。', 'order': 1, 'readable': 'readable', 'speaker': '小林', 'object_id': 'o1', 'panel': 1, 'region': 'dialogue'},
            {'id': 'b2', 'text': '第二格台词。', 'order': 2, 'readable': 'readable', 'speaker': '小林', 'object_id': 'o2', 'panel': 1, 'region': 'dialogue'},
        ]
        res_collide = text_check.compare_page_text(reqs_swap, obs_collide)
        self.assertEqual(res_collide['decision'], 'differ')
        self.assertEqual(len(res_collide['issues']), 1)
        self.assertEqual(res_collide['issues'][0]['kind'], 'panel_mismatch')
        self.assertEqual(res_collide['issues'][0]['id'], 'text-panel-p2_d1')
        self.assertFalse(any(i['kind'] in ('missing', 'extra') for i in res_collide['issues']))

    def test_extra_text_does_not_borrow_previous_panel_location(self):
        reqs = [
            {'id': 'p3_s1', 'kind': 'screen', 'text': '运行中', 'source': 'panel_3.screen_text', 'speaker': '', 'panel': 3, 'role': 'screen', 'line': 0},
        ]
        obs = [
            {'id': 'b1', 'text': '运行中', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 's3', 'panel': 3, 'region': 'screen'},
            {'id': 'b2', 'text': '未知弹窗', 'order': 2, 'readable': 'readable', 'speaker': '', 'object_id': 's6', 'panel': 6, 'region': 'screen'},
        ]
        res = text_check.compare_page_text(reqs, obs)
        self.assertEqual(res['decision'], 'differ')
        self.assertEqual(len(res['issues']), 1)
        self.assertEqual(res['issues'][0]['kind'], 'extra')
        self.assertEqual(res['issues'][0]['location'], '第 6 格 · 屏幕文字')
        self.assertNotIn('第 3 格', res['issues'][0]['location'])

    def test_missing_duplicate_label_in_earlier_panel_does_not_poison_shifted_panel(self):
        # Panels 1-3 normal except panel 2 is missing duplicate label '测试助手';
        # panel 4 is cleanly shifted to panel 6 with both '测试助手' and '格四。'.
        reqs = [
            {'id': 'p1_d1', 'kind': 'prose', 'text': '格一。', 'source': 'panel_1.dialogue_1', 'speaker': '小林', 'panel': 1, 'role': 'dialogue', 'line': 1},
            {'id': 'p2_iface', 'kind': 'screen', 'text': '测试助手', 'source': 'panel_2.interface_label', 'speaker': '', 'panel': 2, 'role': 'interface', 'line': 0},
            {'id': 'p2_d1', 'kind': 'prose', 'text': '格二。', 'source': 'panel_2.dialogue_1', 'speaker': '小林', 'panel': 2, 'role': 'dialogue', 'line': 1},
            {'id': 'p3_d1', 'kind': 'prose', 'text': '格三。', 'source': 'panel_3.dialogue_1', 'speaker': '小林', 'panel': 3, 'role': 'dialogue', 'line': 1},
            {'id': 'p4_iface', 'kind': 'screen', 'text': '测试助手', 'source': 'panel_4.interface_label', 'speaker': '', 'panel': 4, 'role': 'interface', 'line': 0},
            {'id': 'p4_d1', 'kind': 'prose', 'text': '格四。', 'source': 'panel_4.dialogue_1', 'speaker': '小林', 'panel': 4, 'role': 'dialogue', 'line': 1},
        ]
        obs = [
            {'id': 'b1', 'text': '格一。', 'order': 1, 'readable': 'readable', 'speaker': '小林', 'object_id': 'd1', 'panel': 1, 'region': 'dialogue'},
            {'id': 'b2', 'text': '格二。', 'order': 2, 'readable': 'readable', 'speaker': '小林', 'object_id': 'd2', 'panel': 2, 'region': 'dialogue'},
            {'id': 'b3', 'text': '格三。', 'order': 3, 'readable': 'readable', 'speaker': '小林', 'object_id': 'd3', 'panel': 3, 'region': 'dialogue'},
            {'id': 'b4', 'text': '测试助手', 'order': 4, 'readable': 'readable', 'speaker': '', 'object_id': 'i4', 'panel': 6, 'region': 'interface'},
            {'id': 'b5', 'text': '格四。', 'order': 5, 'readable': 'readable', 'speaker': '小林', 'object_id': 'd4', 'panel': 6, 'region': 'dialogue'},
        ]
        res = text_check.compare_page_text(reqs, obs)
        self.assertEqual(res['decision'], 'differ')
        self.assertEqual([(i['id'], i['kind']) for i in res['issues']], [('text-missing-p2_iface', 'missing')])
        matched_reqs = {m['requirement'] for m in res['matches']}
        self.assertTrue({'p4_iface', 'p4_d1'}.issubset(matched_reqs))

    def test_fuzzy_anchored_panel_catches_collision_split_and_unanchored_rollback(self):
        # Case A: typo anchors panel 1 + panel 2 text collided into panel 1 -> difference + panel_mismatch
        reqs_a = [
            {'id': 'p1_d1', 'kind': 'prose', 'text': '第一格的完整台词。', 'source': 'panel_1.dialogue_1', 'speaker': '小林', 'panel': 1, 'role': 'dialogue', 'line': 1},
            {'id': 'p2_d1', 'kind': 'prose', 'text': '第二格的完整台词。', 'source': 'panel_2.dialogue_1', 'speaker': '小林', 'panel': 2, 'role': 'dialogue', 'line': 1},
        ]
        obs_a = [
            {'id': 'b1', 'text': '第一格的完整台词错。', 'order': 1, 'readable': 'readable', 'speaker': '小林', 'object_id': 'o1', 'panel': 1, 'region': 'dialogue'},
            {'id': 'b2', 'text': '第二格的完整台词。', 'order': 2, 'readable': 'readable', 'speaker': '小林', 'object_id': 'o2', 'panel': 1, 'region': 'dialogue'},
        ]
        res_a = text_check.compare_page_text(reqs_a, obs_a)
        self.assertEqual(res_a['decision'], 'differ')
        self.assertEqual(
            {(i['id'], i['kind']) for i in res_a['issues']},
            {('text-difference-p1_d1', 'difference'), ('text-panel-p2_d1', 'panel_mismatch')},
        )

        # Case B: typo anchors panel 1 + panel 1's second item split into panel 2 -> difference + panel_mismatch
        reqs_b = [
            {'id': 'p1_a', 'kind': 'prose', 'text': '第一格第一句完整台词。', 'source': 'panel_1.dialogue_1', 'speaker': '小林', 'panel': 1, 'role': 'dialogue', 'line': 1},
            {'id': 'p1_b', 'kind': 'screen', 'text': '按钮', 'source': 'panel_1.interface_label', 'speaker': '', 'panel': 1, 'role': 'interface', 'line': 0},
            {'id': 'p3_a', 'kind': 'prose', 'text': '第三格台词。', 'source': 'panel_3.dialogue_1', 'speaker': '小林', 'panel': 3, 'role': 'dialogue', 'line': 1},
        ]
        obs_b = [
            {'id': 'b1', 'text': '第一格第一句完整台词错。', 'order': 1, 'readable': 'readable', 'speaker': '小林', 'object_id': 'o1', 'panel': 1, 'region': 'dialogue'},
            {'id': 'b2', 'text': '按钮', 'order': 2, 'readable': 'readable', 'speaker': '', 'object_id': 'o2', 'panel': 2, 'region': 'interface'},
            {'id': 'b3', 'text': '第三格台词。', 'order': 3, 'readable': 'readable', 'speaker': '小林', 'object_id': 'o3', 'panel': 3, 'region': 'dialogue'},
        ]
        res_b = text_check.compare_page_text(reqs_b, obs_b)
        self.assertEqual(res_b['decision'], 'differ')
        self.assertEqual(
            {(i['id'], i['kind']) for i in res_b['issues']},
            {('text-difference-p1_a', 'difference'), ('text-panel-p1_b', 'panel_mismatch')},
        )

        # Case C: unanchored rollback (2-panel page, panel 1 missing, panel 2 drawn in panel 1) -> missing + panel_mismatch
        obs_c = [
            {'id': 'b1', 'text': '第二格的完整台词。', 'order': 1, 'readable': 'readable', 'speaker': '小林', 'object_id': 'o1', 'panel': 1, 'region': 'dialogue'},
        ]
        res_c = text_check.compare_page_text(reqs_a, obs_c)
        self.assertEqual(res_c['decision'], 'differ')
        self.assertEqual(
            {(i['id'], i['kind']) for i in res_c['issues']},
            {('text-missing-p1_d1', 'missing'), ('text-panel-p2_d1', 'panel_mismatch')},
        )

        # Case D: 3-panel page with panels 1 & 2 swapped while panel 3 is anchored -> BOTH swapped items report panel_mismatch
        reqs_d = reqs_a + [
            {'id': 'p3_d1', 'kind': 'prose', 'text': '第三格的完整台词。', 'source': 'panel_3.dialogue_1', 'speaker': '小林', 'panel': 3, 'role': 'dialogue', 'line': 1},
        ]
        obs_d = [
            {'id': 'b1', 'text': '第二格的完整台词。', 'order': 1, 'readable': 'readable', 'speaker': '小林', 'object_id': 'o1', 'panel': 1, 'region': 'dialogue'},
            {'id': 'b2', 'text': '第一格的完整台词。', 'order': 2, 'readable': 'readable', 'speaker': '小林', 'object_id': 'o2', 'panel': 2, 'region': 'dialogue'},
            {'id': 'b3', 'text': '第三格的完整台词。', 'order': 3, 'readable': 'readable', 'speaker': '小林', 'object_id': 'o3', 'panel': 3, 'region': 'dialogue'},
        ]
        res_d = text_check.compare_page_text(reqs_d, obs_d)
        self.assertEqual(res_d['decision'], 'differ')
        self.assertEqual(
            {(i['id'], i['kind']) for i in res_d['issues']},
            {('text-panel-p1_d1', 'panel_mismatch'), ('text-panel-p2_d1', 'panel_mismatch')},
        )

    def test_cross_panel_and_empty_oid_merge_protects_strictly_matched_screen_blocks(self):
        # Cross-panel merge must not swallow panel 1's exact-matched '状态' + '正常' to satisfy missing panel 4 '状态 正常'
        reqs = [
            {'id': 'p1_s1', 'kind': 'screen', 'text': '状态', 'source': 'panel_1.screen_text.row1', 'speaker': '', 'panel': 1, 'role': 'screen', 'line': 0},
            {'id': 'p1_s2', 'kind': 'screen', 'text': '正常', 'source': 'panel_1.screen_text.row2', 'speaker': '', 'panel': 1, 'role': 'screen', 'line': 0},
            {'id': 'p4_s1', 'kind': 'screen', 'text': '状态 正常', 'source': 'panel_4.screen_text', 'speaker': '', 'panel': 4, 'role': 'screen', 'line': 0},
        ]
        obs = [
            {'id': 'b1', 'text': '状态', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': '', 'panel': 1, 'region': 'screen'},
            {'id': 'b2', 'text': '正常', 'order': 2, 'readable': 'readable', 'speaker': '', 'object_id': '', 'panel': 1, 'region': 'screen'},
        ]
        res = text_check.compare_page_text(reqs, obs)
        self.assertEqual(res['decision'], 'differ')
        self.assertEqual([(i['id'], i['kind']) for i in res['issues']], [('text-missing-p4_s1', 'missing')])
        self.assertEqual({m['requirement'] for m in res['matches']}, {'p1_s1', 'p1_s2'})

        # Same-panel empty-object_id merge must also protect exact-matched blocks
        reqs_same = [
            {'id': 'p1_s1', 'kind': 'screen', 'text': '状态', 'source': 'panel_1.screen_text.row1', 'speaker': '', 'panel': 1, 'role': 'screen', 'line': 0},
            {'id': 'p1_s2', 'kind': 'screen', 'text': '正常', 'source': 'panel_1.screen_text.row2', 'speaker': '', 'panel': 1, 'role': 'screen', 'line': 0},
            {'id': 'p1_s3', 'kind': 'screen', 'text': '状态 正常', 'source': 'panel_1.screen_text.row3', 'speaker': '', 'panel': 1, 'role': 'screen', 'line': 0},
        ]
        res_same = text_check.compare_page_text(reqs_same, obs)
        self.assertEqual(res_same['decision'], 'differ')
        self.assertEqual([(i['id'], i['kind']) for i in res_same['issues']], [('text-missing-p1_s3', 'missing')])
        self.assertEqual({m['requirement'] for m in res_same['matches']}, {'p1_s1', 'p1_s2'})

    def test_first_both_dual_subtitle_blind_read_and_header_mode_text_check(self):
        spec = {
            **_sample_storyboard(),
            'title_display': 'first_page',
            'subtitle_display': 'first_both',
        }
        # Page 1 has BOTH global_subtitle ('系列副标题') and subtitle ('第一页专属副标题')
        reqs_p1 = models.extract_page_text_requirements(spec, 'p1')
        ids_p1 = [r['id'] for r in reqs_p1]
        self.assertIn('title', ids_p1)
        self.assertIn('global_subtitle', ids_p1)
        self.assertIn('subtitle', ids_p1)

        # 1. Two separate blocks in normal order -> pass
        obs_p1 = _obs_from_reqs(reqs_p1)
        res_ok = text_check.compare_page_text(reqs_p1, obs_p1)
        self.assertEqual(res_ok['decision'], 'pass')
        self.assertEqual(res_ok['issues'], [])
        self.assertEqual(len(res_ok['matches']), len(reqs_p1))

        # 2. Two separate blocks in REVERSED order -> pass without stealing
        obs_rev = list(obs_p1)
        gi = next(i for i, b in enumerate(obs_rev) if b['text'] == '系列副标题')
        si = next(i for i, b in enumerate(obs_rev) if b['text'] == '第一页专属副标题')
        obs_rev[gi], obs_rev[si] = obs_rev[si], obs_rev[gi]
        self.assertEqual(text_check.compare_page_text(reqs_p1, obs_rev)['decision'], 'pass')

        # 3. Single merged multiline block "系列副标题\n第一页专属副标题" -> splits cleanly and passes
        obs_merged = [b for b in obs_p1 if b['text'] not in ('系列副标题', '第一页专属副标题')] + [{
            'id': 'sub_both', 'text': '系列副标题\n第一页专属副标题', 'order': 2,
            'readable': 'readable', 'speaker': '', 'object_id': 'sub-box', 'panel': 0, 'region': 'subtitle',
        }]
        res_merged = text_check.compare_page_text(reqs_p1, obs_merged)
        self.assertEqual(res_merged['decision'], 'pass')
        self.assertEqual(res_merged['issues'], [])

        # 4. One wrapped subtitle alongside the other subtitle -> passes
        obs_wrap = [
            {**b, 'text': '第一页专属\n副标题'} if b['text'] == '第一页专属副标题' else b
            for b in obs_p1
        ]
        self.assertEqual(text_check.compare_page_text(reqs_p1, obs_wrap)['decision'], 'pass')

        # 5. Similar global/page subtitles where global is missing -> exact page subtitle is NOT stolen
        sim_reqs = [
            {'id': 'global_subtitle', 'kind': 'prose', 'text': '缓存原理解析', 'source': 'global_subtitle', 'speaker': '', 'panel': 0, 'role': 'subtitle', 'line': 0},
            {'id': 'subtitle', 'kind': 'prose', 'text': '缓存原理入门', 'source': 'subtitle', 'speaker': '', 'panel': 0, 'role': 'subtitle', 'line': 0},
        ]
        sim_obs = [
            {'id': 'b1', 'text': '缓存原理入门', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 's1', 'panel': 0, 'region': 'subtitle'},
        ]
        res_miss_g = text_check.compare_page_text(sim_reqs, sim_obs)
        self.assertEqual(res_miss_g['decision'], 'differ')
        self.assertEqual([m['requirement'] for m in res_miss_g['matches']], ['subtitle'])
        self.assertEqual(len(res_miss_g['issues']), 1)
        self.assertEqual(res_miss_g['issues'][0]['kind'], 'missing')
        self.assertEqual(res_miss_g['issues'][0]['location'], '整篇副标题')
        self.assertEqual(res_miss_g['issues'][0]['expected'], '缓存原理解析')

        # 6. One exact + one typo -> single difference with exact location, zero missing/extra
        obs_g_typo = [
            {**b, 'text': '系列副标体'} if b['text'] == '系列副标题' else b
            for b in obs_p1
        ]
        res_g_typo = text_check.compare_page_text(reqs_p1, obs_g_typo)
        self.assertEqual(res_g_typo['decision'], 'differ')
        self.assertEqual([(i['id'], i['kind'], i['location']) for i in res_g_typo['issues']], [
            ('text-difference-global_subtitle', 'difference', '整篇副标题'),
        ])

        # 7. Both subtitles have typos -> paired cleanly without missing/extra
        obs_both_typo = [
            {**b, 'text': '系列副标体'} if b['text'] == '系列副标题' else (
                {**b, 'text': '第一页专属副标体'} if b['text'] == '第一页专属副标题' else b
            )
            for b in obs_p1
        ]
        res_bt = text_check.compare_page_text(reqs_p1, obs_both_typo)
        self.assertEqual(res_bt['decision'], 'differ')
        self.assertEqual({(i['id'], i['kind'], i['location']) for i in res_bt['issues']}, {
            ('text-difference-global_subtitle', 'difference', '整篇副标题'),
            ('text-difference-subtitle', 'difference', '副标题'),
        })

        # 8. Page 2 under (first_page, first_both) with empty page subtitle expects NEITHER title NOR subtitle;
        #    unexpectedly drawn title/subtitle are flagged as extra with clear static locations
        reqs_p2 = models.extract_page_text_requirements(spec, 'p2')
        self.assertNotIn('title', {r['id'] for r in reqs_p2})
        self.assertNotIn('subtitle', {r['id'] for r in reqs_p2})
        obs_p2_clean = _obs_from_reqs(reqs_p2)
        self.assertEqual(text_check.compare_page_text(reqs_p2, obs_p2_clean)['decision'], 'pass')

        obs_p2_extra = obs_p2_clean + [
            {'id': 'xt', 'text': '04｜缓存抽屉怎么省时间', 'order': 0, 'readable': 'readable', 'speaker': '', 'object_id': 't0', 'panel': 0, 'region': 'title'},
            {'id': 'xs', 'text': '系列副标题', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 's0', 'panel': 0, 'region': 'subtitle'},
        ]
        res_p2_extra = text_check.compare_page_text(reqs_p2, obs_p2_extra)
        self.assertEqual(res_p2_extra['decision'], 'differ')
        self.assertEqual({(i['kind'], i['location']) for i in res_p2_extra['issues']}, {
            ('extra', '主标题'),
            ('extra', '副标题'),
        })

    def test_order_cost_page2_subtitle_labeled_as_title_and_header_region_compatibility(self):
        order_cost_spec = models.validate_storyboard({
            'title': '一单看似入账百元，实际剩多少',
            'subtitle': '小店每单真实利润拆解',
            'title_display': 'first_page',
            'subtitle_display': 'page_override',
            'footer': '@经营漫画',
            'core_question': '为什么看着热闹却不赚钱？',
            'art_direction': '清晰墨线 2D 手绘科普漫画，暖黄与青灰配色。',
            'characters': [{'name': '店主小陈', 'appearance': '二十多岁成年青年，正常头身比，系深灰围裙'}],
            'pages': [
                {
                    'page_key': 'p1', 'role': 'main', 'subtitle': '账面收入不等于到手利润', 'purpose': '引出误区',
                    'panels': [{'scene': '小陈看着收款提示笑逐颜开。', 'dialogue': [{'speaker': '店主小陈', 'text': '今天又接了三十单！'}]}],
                },
                {
                    'page_key': 'order-cost', 'role': 'main', 'subtitle': '这一单赚多少？', 'purpose': '逐项扣减成本',
                    'panels': [{
                        'scene': '小陈在账本上逐项划掉食材、包装与平台抽成。',
                        'dialogue': [{'speaker': '店主小陈', 'text': '扣完原料和抽成，怎么只剩八块？'}],
                        'screen_text': '实收 36 元',
                    }],
                },
                {
                    'page_key': 'p3', 'role': 'main', 'subtitle': '把隐性损耗提前写进定价表', 'purpose': '给出解法',
                    'panels': [{'scene': '小陈重算定价表。', 'dialogue': [{'speaker': '店主小陈', 'text': '先算清底线再做活动。'}]}],
                },
            ],
        })

        # 1. Real-world order-cost page 2: expected role='subtitle' ("这一单赚多少？"), no expected title;
        #    blind read labels the centered large header as panel=0, region='title' -> pass with zero issues
        reqs_p2 = models.extract_page_text_requirements(order_cost_spec, 'order-cost')
        self.assertNotIn('title', {r['id'] for r in reqs_p2})
        self.assertIn('subtitle', {r['id'] for r in reqs_p2})
        obs_p2_as_title = [
            {**b, 'region': 'title'} if b['text'] == '这一单赚多少？' else b
            for b in _obs_from_reqs(reqs_p2)
        ]
        res_p2 = text_check.compare_page_text(reqs_p2, obs_p2_as_title)
        self.assertEqual(res_p2['decision'], 'pass')
        self.assertEqual(res_p2['issues'], [])
        self.assertEqual(len(res_p2['matches']), len(reqs_p2))

        # Single-block multiline wrap & 2-block wrap on page 3 (both 'title', or mixed 'title' + 'subtitle' on panel 0)
        reqs_p3 = models.extract_page_text_requirements(order_cost_spec, 'p3')
        base_p3_non_sub = [b for b in _obs_from_reqs(reqs_p3) if b['text'] != '把隐性损耗提前写进定价表']
        obs_p3_multiline = [
            {'id': 'h1', 'text': '把隐性损耗\n提前写进定价表', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 'hdr-3', 'panel': 0, 'region': 'title'},
            *base_p3_non_sub,
        ]
        self.assertEqual(text_check.compare_page_text(reqs_p3, obs_p3_multiline)['decision'], 'pass')

        for r1, r2 in (('title', 'title'), ('title', 'subtitle'), ('subtitle', 'title')):
            obs_p3_joined = [
                {'id': 'h1', 'text': '把隐性损耗', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 'hdr-3', 'panel': 0, 'region': r1},
                {'id': 'h2', 'text': '提前写进定价表', 'order': 2, 'readable': 'readable', 'speaker': '', 'object_id': 'hdr-3', 'panel': 0, 'region': r2},
                *[{**b, 'order': b['order'] + 2} for b in base_p3_non_sub],
            ]
            res_joined = text_check.compare_page_text(reqs_p3, obs_p3_joined)
            self.assertEqual(res_joined['decision'], 'pass', (r1, r2))
            self.assertEqual(res_joined['issues'], [], (r1, r2))

        # Unconnected header fragments (different object_id, empty object_id, or non-consecutive order) must NOT merge
        for bad_h2 in (
            {'id': 'h2', 'text': '提前写进定价表', 'order': 2, 'readable': 'readable', 'speaker': '', 'object_id': 'hdr-other', 'panel': 0, 'region': 'subtitle'},
            {'id': 'h2', 'text': '提前写进定价表', 'order': 2, 'readable': 'readable', 'speaker': '', 'object_id': '', 'panel': 0, 'region': 'subtitle'},
            {'id': 'h2', 'text': '提前写进定价表', 'order': 4, 'readable': 'readable', 'speaker': '', 'object_id': 'hdr-3', 'panel': 0, 'region': 'subtitle'},
        ):
            obs_bad_wrap = [
                {'id': 'h1', 'text': '把隐性损耗', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 'hdr-3' if bad_h2['object_id'] else '', 'panel': 0, 'region': 'title'},
                bad_h2,
                *[{**b, 'order': b['order'] + 5} for b in base_p3_non_sub],
            ]
            self.assertEqual(text_check.compare_page_text(reqs_p3, obs_bad_wrap)['decision'], 'differ')

        # 1-char typo in page 2 subtitle labeled as 'title' pairs as ONE difference issue (no missing + extra)
        obs_p2_typo = [
            {**b, 'region': 'title', 'text': '这一单赚多小？'} if b['text'] == '这一单赚多少？' else b
            for b in _obs_from_reqs(reqs_p2)
        ]
        res_p2_typo = text_check.compare_page_text(reqs_p2, obs_p2_typo)
        self.assertEqual(res_p2_typo['decision'], 'differ')
        self.assertEqual([(i['id'], i['kind'], i['location']) for i in res_p2_typo['issues']], [
            ('text-difference-subtitle', 'difference', '副标题'),
        ])

        # 2. Page 2 mistakenly prints the global main title (alongside subtitle, or alone instead of subtitle) -> caught!
        obs_p2_both = [
            {'id': 'xt', 'text': '一单看似入账百元，实际剩多少', 'order': 0, 'readable': 'readable', 'speaker': '', 'object_id': 't0', 'panel': 0, 'region': 'title'},
            *obs_p2_as_title,
        ]
        res_p2_both = text_check.compare_page_text(reqs_p2, obs_p2_both)
        self.assertEqual(res_p2_both['decision'], 'differ')
        self.assertEqual([(i['kind'], i['location'], i['observed']) for i in res_p2_both['issues']], [
            ('extra', '主标题', '一单看似入账百元，实际剩多少'),
        ])

        obs_p2_only_global_title = [
            {**b, 'region': 'title', 'text': '一单看似入账百元，实际剩多少'} if b['text'] == '这一单赚多少？' else b
            for b in _obs_from_reqs(reqs_p2)
        ]
        res_p2_only_gt = text_check.compare_page_text(reqs_p2, obs_p2_only_global_title)
        self.assertEqual(res_p2_only_gt['decision'], 'differ')
        self.assertEqual({(i['kind'], i['location']) for i in res_p2_only_gt['issues']}, {
            ('missing', '副标题'),
            ('extra', '主标题'),
        })

        # 3. Page 1 with title + subtitle (and first_both dual subtitles): all labeled 'title', all 'subtitle', or swapped -> exact match without stealing
        reqs_p1 = models.extract_page_text_requirements(order_cost_spec, 'p1')
        for t_reg, s_reg in (('title', 'title'), ('subtitle', 'subtitle'), ('subtitle', 'title')):
            obs_p1_regs = [
                {**b, 'region': t_reg} if b['text'] == '一单看似入账百元，实际剩多少' else (
                    {**b, 'region': s_reg} if b['text'] == '账面收入不等于到手利润' else b
                )
                for b in _obs_from_reqs(reqs_p1)
            ]
            res_p1 = text_check.compare_page_text(reqs_p1, obs_p1_regs)
            self.assertEqual(res_p1['decision'], 'pass', (t_reg, s_reg))
            self.assertEqual(res_p1['issues'], [])
            matched_map = {m['requirement']: m['text'] for m in res_p1['matches']}
            self.assertEqual(matched_map['title'], '一单看似入账百元，实际剩多少')
            self.assertEqual(matched_map['subtitle'], '账面收入不等于到手利润')

        reqs_p1_dual = models.extract_page_text_requirements({**order_cost_spec, 'subtitle_display': 'first_both'}, 'p1')
        for forced_reg in ('title', 'subtitle'):
            obs_dual = [
                {**b, 'region': forced_reg} if b['panel'] == 0 and b['region'] in ('title', 'subtitle') else b
                for b in reversed(_obs_from_reqs(reqs_p1_dual))
            ]
            res_dual = text_check.compare_page_text(reqs_p1_dual, obs_dual)
            self.assertEqual(res_dual['decision'], 'pass', forced_reg)
            self.assertEqual(res_dual['issues'], [])
            dual_map = {m['requirement']: m['text'] for m in res_dual['matches']}
            self.assertEqual(dual_map['title'], '一单看似入账百元，实际剩多少')
            self.assertEqual(dual_map['global_subtitle'], '小店每单真实利润拆解')
            self.assertEqual(dual_map['subtitle'], '账面收入不等于到手利润')

        # Prefix guard: exact matched title ('算清成本') must not be swallowed by broken subtitle fragment ('再接单') across regions
        prefix_reqs = [
            {'id': 'title', 'kind': 'prose', 'text': '算清成本', 'source': 'title', 'speaker': '', 'panel': 0, 'role': 'title', 'line': 0},
            {'id': 'subtitle', 'kind': 'prose', 'text': '算清成本再接单', 'source': 'subtitle', 'speaker': '', 'panel': 0, 'role': 'subtitle', 'line': 0},
        ]
        prefix_obs = [
            {'id': 'b1', 'text': '算清成本', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 'hdr', 'panel': 0, 'region': 'title'},
            {'id': 'b2', 'text': '再接单', 'order': 2, 'readable': 'readable', 'speaker': '', 'object_id': 'hdr', 'panel': 0, 'region': 'subtitle'},
        ]
        res_prefix = text_check.compare_page_text(prefix_reqs, prefix_obs)
        self.assertEqual(res_prefix['decision'], 'differ')
        self.assertEqual([m['requirement'] for m in res_prefix['matches']], ['title'])

        # 4. In-panel blocks (panel > 0) are completely unaffected by panel==0 title/subtitle compatibility
        obs_in_panel = [
            {**b, 'panel': 1, 'region': 'title'} if b['text'] == '这一单赚多少？' else b
            for b in _obs_from_reqs(reqs_p2)
        ]
        self.assertEqual(text_check.compare_page_text(reqs_p2, obs_in_panel)['decision'], 'differ')
        panel_dlg_req = [{'id': 'p1_d1', 'kind': 'prose', 'text': '格内台词不跨标题合并', 'source': 'panel_1.dialogue_1', 'speaker': '', 'panel': 1, 'role': 'dialogue', 'line': 1}]
        panel_mixed_obs = [
            {'id': 'b1', 'text': '格内台词', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 'o1', 'panel': 1, 'region': 'title'},
            {'id': 'b2', 'text': '不跨标题合并', 'order': 2, 'readable': 'readable', 'speaker': '', 'object_id': 'o1', 'panel': 1, 'region': 'subtitle'},
        ]
        self.assertEqual(text_check.compare_page_text(panel_dlg_req, panel_mixed_obs)['decision'], 'differ')

    def test_buy_or_invest_speaker_guess_denoise_and_speakerless_caption_regions(self):
        # 1. Panel 3: expected speaker='朋友', pure bubble text, blind read guesses '店主' (not in page known_speakers) -> pass
        reqs_p3 = [
            {'id': 'p3_d1', 'kind': 'prose', 'text': '那你还想知道什么？', 'source': 'panel_3.dialogue_1', 'speaker': '朋友', 'panel': 3, 'role': 'dialogue', 'line': 1},
            {'id': 'p3_d2', 'kind': 'prose', 'text': '如果十年后回看呢？', 'source': 'panel_3.dialogue_2', 'speaker': '主角', 'panel': 3, 'role': 'dialogue', 'line': 2},
        ]
        obs_guess = [
            {'id': 'b1', 'text': '那你还想知道什么？', 'order': 1, 'readable': 'readable', 'speaker': '店主', 'object_id': 'bub-1', 'panel': 3, 'region': 'dialogue'},
            {'id': 'b2', 'text': '如果十年后回看呢？', 'order': 2, 'readable': 'readable', 'speaker': '主角', 'object_id': 'bub-2', 'panel': 3, 'region': 'dialogue'},
        ]
        res_guess = text_check.compare_page_text(reqs_p3, obs_guess)
        self.assertEqual(res_guess['decision'], 'pass')
        self.assertEqual(res_guess['issues'], [])

        # Known character swap on the same page (朋友 -> 主角) MUST still trigger text-speaker-*
        obs_known_swap = [
            {**obs_guess[0], 'speaker': '主角'},
            obs_guess[1],
        ]
        res_swap = text_check.compare_page_text(reqs_p3, obs_known_swap)
        self.assertEqual(res_swap['decision'], 'differ')
        self.assertEqual([(i['id'], i['kind']) for i in res_swap['issues']], [('text-speaker-p3_d1', 'speaker')])

        # Wrong speaker prefix printed literally inside bubble ('老王：…' or '店主：…') MUST ALWAYS trigger text-speaker-*
        for wrong_inline in ('老王：「那你还想知道什么？」', '店主：那你还想知道什么？'):
            obs_inline = [{**obs_guess[0], 'text': wrong_inline, 'speaker': ''}, obs_guess[1]]
            res_inline = text_check.compare_page_text(reqs_p3, obs_inline)
            self.assertEqual(res_inline['decision'], 'differ', wrong_inline)
            self.assertEqual([(i['id'], i['kind']) for i in res_inline['issues']], [('text-speaker-p3_d1', 'speaker')])

        # 2. Panel 5: 3 speakerless caption/quote/question items (with line wraps) labeled 'screen' / 'footer' -> pass
        reqs_p5 = [
            {'id': 'p5_d1', 'kind': 'prose', 'text': '买喜欢的东西，看的是当下体验；', 'source': 'panel_5.dialogue_1', 'speaker': '', 'panel': 5, 'role': 'dialogue', 'line': 1},
            {'id': 'p5_d2', 'kind': 'prose', 'text': '做长期投资，算的是未来现金流。', 'source': 'panel_5.dialogue_2', 'speaker': '', 'panel': 5, 'role': 'dialogue', 'line': 2},
            {'id': 'p5_d3', 'kind': 'prose', 'text': '你最近买过哪件「消费」被当成了「投资」？', 'source': 'panel_5.dialogue_3', 'speaker': '', 'panel': 5, 'role': 'dialogue', 'line': 3},
        ]
        obs_p5 = [
            {'id': 'c1', 'text': '买喜欢的东西，\n看的是当下体验；', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 'cap-1', 'panel': 5, 'region': 'screen'},
            # Two wrapped lines across compatible caption regions sharing object_id + consecutive order
            {'id': 'c2a', 'text': '做长期投资，', 'order': 2, 'readable': 'readable', 'speaker': '', 'object_id': 'cap-2', 'panel': 5, 'region': 'dialogue'},
            {'id': 'c2b', 'text': '算的是未来现金流。', 'order': 3, 'readable': 'readable', 'speaker': '', 'object_id': 'cap-2', 'panel': 5, 'region': 'screen'},
            {'id': 'c3', 'text': '你最近买过哪件「消费」\n被当成了「投资」？', 'order': 4, 'readable': 'readable', 'speaker': '', 'object_id': 'cap-3', 'panel': 5, 'region': 'footer'},
        ]
        res_p5 = text_check.compare_page_text(reqs_p5, obs_p5)
        self.assertEqual(res_p5['decision'], 'pass')
        self.assertEqual(res_p5['issues'], [])
        self.assertEqual(len(res_p5['matches']), 3)

        # Missing one caption still reports missing; real unscripted extra screen text still reports extra
        res_miss = text_check.compare_page_text(reqs_p5, obs_p5[:-1])
        self.assertEqual(res_miss['decision'], 'differ')
        self.assertEqual([(i['id'], i['kind']) for i in res_miss['issues']], [('text-missing-p5_d3', 'missing')])

        res_extra = text_check.compare_page_text(reqs_p5, [
            *obs_p5,
            {'id': 'cx', 'text': '限时特惠 99 元', 'order': 5, 'readable': 'readable', 'speaker': '', 'object_id': 'ad-1', 'panel': 5, 'region': 'screen'},
        ])
        self.assertEqual(res_extra['decision'], 'differ')
        self.assertEqual([i['kind'] for i in res_extra['issues']], ['extra'])

        # 3. Same-panel identical text in both speakerless dialogue and screen: exact region wins, no stealing
        same_text_reqs = [
            {'id': 'p5_d1', 'kind': 'prose', 'text': '先算清真实回报', 'source': 'panel_5.dialogue_1', 'speaker': '', 'panel': 5, 'role': 'dialogue', 'line': 1},
            {'id': 'p5_s1', 'kind': 'screen', 'text': '先算清真实回报', 'source': 'panel_5.screen_text', 'speaker': '', 'panel': 5, 'role': 'screen', 'line': 0},
        ]
        # Put screen block BEFORE dialogue block in obs to prove Pass 1 prefers exact region (dialogue -> dialogue, screen -> screen)
        same_text_obs = [
            {'id': 'b_scr', 'text': '先算清真实回报', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 's1', 'panel': 5, 'region': 'screen'},
            {'id': 'b_dlg', 'text': '先算清真实回报', 'order': 2, 'readable': 'readable', 'speaker': '', 'object_id': 'd1', 'panel': 5, 'region': 'dialogue'},
        ]
        res_same = text_check.compare_page_text(same_text_reqs, same_text_obs)
        self.assertEqual(res_same['decision'], 'pass')
        self.assertEqual(res_same['issues'], [])
        match_by_req = {m['requirement']: m['observation'] for m in res_same['matches']}
        self.assertEqual(match_by_req, {'p5_d1': 'b_dlg', 'p5_s1': 'b_scr'})

    def test_minor_prose_punct_diff_downgraded_while_strict_kinds_stay_major(self):
        # Direct helper checks: full/half-width punct, quotes, ellipsis, dash, CJK/punct spaces, optional trailing period
        minor_pairs = [
            ('缓存机制：为什么快', '缓存机制: 为什么快'),
            ('相同参数，取出结果。', '相同参数, 取出结果'),
            ('第一次握手', '第一次握手。'),
            ('握手从 SYN 开始。', '握手从SYN开始.'),
            ('先说「消费」再谈「投资」？', '先说“消费”再谈"投资"?'),
            ('别急（马上就好）！', '别急 (马上就好)!'),
            ('等待…', '等待...'),
            ('核心思路—先查再算；别重复', '核心思路 - 先查再算; 别重复'),
        ]
        for exp, obs in minor_pairs:
            self.assertTrue(text_check._is_minor_prose_punct_diff(exp, obs), (exp, obs))

        # Non-minor / rejected cases
        non_minor_pairs = [
            ('相同参数，取出结果。', '相同参数，取出结果。'),  # exact identical
            ('相同参数，取出结果。', '相同参数，取出结过。'),  # real typo
            ('相同参数，取出结果？', '相同参数，取出结果。'),  # question mark vs period
            ('等待...', '等待'),                                # ellipsis vs no ellipsis
            ('auth.py 第 42 行', 'authpy 第 42 行'),            # internal dot missing
            ('hello world', 'helloworld'),                      # ASCII word boundary lost
            ('04｜检查', '04 | 检查'),                          # pipe stays handled by _near_symbol
            ('。', '.'),                                        # pure punctuation
            ('……', '...'),                                      # pure punctuation
            ('？', '?'),                                        # pure punctuation
        ]
        for exp, obs in non_minor_pairs:
            self.assertFalse(text_check._is_minor_prose_punct_diff(exp, obs), (exp, obs))

        # End-to-end prose page: title colon/space + subtitle trailing period + dialogue comma/quotes/speaker wrapper -> all minor, decision='uncertain', auto_repair=[]
        prose_reqs = [
            {'id': 'title', 'kind': 'prose', 'text': '缓存机制：为什么快', 'source': 'title', 'speaker': '', 'panel': 0, 'role': 'title', 'line': 0},
            {'id': 'subtitle', 'kind': 'prose', 'text': '握手从 SYN 开始', 'source': 'subtitle', 'speaker': '', 'panel': 0, 'role': 'subtitle', 'line': 0},
            {'id': 'p1_d1', 'kind': 'prose', 'text': '相同参数，取出结果。', 'source': 'panel_1.dialogue_1', 'speaker': '阿明', 'panel': 1, 'role': 'dialogue', 'line': 1},
            {'id': 'p1_d2', 'kind': 'prose', 'text': '先查抽屉，再算账。', 'source': 'panel_1.dialogue_2', 'speaker': '小柚', 'panel': 1, 'role': 'dialogue', 'line': 2},
        ]
        prose_obs = [
            {'id': 'b1', 'text': '缓存机制: 为什么快', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 't1', 'panel': 0, 'region': 'title'},
            {'id': 'b2', 'text': '握手从SYN开始。', 'order': 2, 'readable': 'readable', 'speaker': '', 'object_id': 's1', 'panel': 0, 'region': 'subtitle'},
            {'id': 'b3', 'text': '「相同参数, 取出结果」', 'order': 3, 'readable': 'readable', 'speaker': '阿明', 'object_id': 'd1', 'panel': 1, 'region': 'dialogue'},
            {'id': 'b4', 'text': '小柚：「先查抽屉,再算账」', 'order': 4, 'readable': 'readable', 'speaker': '', 'object_id': 'd2', 'panel': 1, 'region': 'dialogue'},
        ]
        res_prose = text_check.compare_page_text(prose_reqs, prose_obs)
        self.assertEqual(res_prose['decision'], 'uncertain')
        self.assertEqual(res_prose['summary'], '核心文案已对齐，有 4 处轻微提示建议目视确认。')
        self.assertEqual(len(res_prose['issues']), 4)
        for iss in res_prose['issues']:
            self.assertEqual(iss['kind'], 'difference')
            self.assertEqual(iss['severity'], 'minor')
            self.assertEqual(iss['certainty'], 'uncertain')
            self.assertIn('仅标点形态或空格略有差异', iss['instruction'])
        self.assertEqual(text_check.auto_repair_issues(res_prose), [])

        # Wrong inline speaker or known speaker swap on dialogue MUST NOT be downgraded to minor even if body only has punct diff
        obs_wrong_inline = [
            prose_obs[0], prose_obs[1],
            {'id': 'b3', 'text': '小柚：「相同参数, 取出结果」', 'order': 3, 'readable': 'readable', 'speaker': '', 'object_id': 'd1', 'panel': 1, 'region': 'dialogue'},
            prose_obs[3],
        ]
        res_wrong_inline = text_check.compare_page_text(prose_reqs, obs_wrong_inline)
        self.assertEqual(res_wrong_inline['decision'], 'differ')
        self.assertEqual([i['id'] for i in text_check.auto_repair_issues(res_wrong_inline)], ['text-difference-p1_d1'])

        obs_wrong_spk_field = [
            prose_obs[0], prose_obs[1],
            {'id': 'b3', 'text': '相同参数, 取出结果', 'order': 3, 'readable': 'readable', 'speaker': '小柚', 'object_id': 'd1', 'panel': 1, 'region': 'dialogue'},
            prose_obs[3],
        ]
        res_wrong_spk = text_check.compare_page_text(prose_reqs, obs_wrong_spk_field)
        self.assertEqual(res_wrong_spk['decision'], 'differ')
        self.assertEqual([i['id'] for i in text_check.auto_repair_issues(res_wrong_spk)], ['text-difference-p1_d1'])

        # Strict kinds (code, screen, data) NEVER relax punctuation or whitespace differences
        strict_cases = [
            (
                'code',
                {'id': 'p1_code', 'kind': 'code', 'text': 'def load(key):', 'source': 'panel_1.screen_text', 'speaker': '', 'panel': 1, 'role': 'screen', 'line': 0},
                {'id': 'b1', 'text': 'def load(key)：', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 'c1', 'panel': 1, 'region': 'screen'},
            ),
            (
                'screen',
                {'id': 'p1_iface', 'kind': 'screen', 'text': '状态：待确认', 'source': 'panel_1.interface_label', 'speaker': '', 'panel': 1, 'role': 'interface', 'line': 0},
                {'id': 'b1', 'text': '状态: 待确认', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 'i1', 'panel': 1, 'region': 'interface'},
            ),
            (
                'data',
                {'id': 'p1_data', 'kind': 'data', 'text': '1/4', 'source': 'page_mark', 'speaker': '', 'panel': 0, 'role': 'page_mark', 'line': 0},
                {'id': 'b1', 'text': '1 / 4', 'order': 1, 'readable': 'readable', 'speaker': '', 'object_id': 'm1', 'panel': 0, 'region': 'page_mark'},
            ),
        ]
        for label, req, obs in strict_cases:
            res_strict = text_check.compare_page_text([req], [obs])
            self.assertEqual(res_strict['decision'], 'differ', label)
            self.assertEqual(len(res_strict['issues']), 1, label)
            self.assertEqual(res_strict['issues'][0]['severity'], 'major', label)
            self.assertNotEqual(res_strict['issues'][0].get('certainty'), 'uncertain', label)
            repair_ids = [i['id'] for i in text_check.auto_repair_issues(res_strict)]
            self.assertEqual(repair_ids, [res_strict['issues'][0]['id']], label)

    def test_auto_repair_issues_filtering_kinds_and_mixed_scenarios(self):
        self.assertEqual(text_check.AUTO_REPAIR_KINDS, frozenset({'missing', 'difference', 'speaker', 'status'}))
        self.assertEqual(text_check.auto_repair_issues(None), [])
        self.assertEqual(text_check.auto_repair_issues({'decision': 'pass', 'issues': []}), [])
        self.assertEqual(text_check.auto_repair_issues({'decision': 'uncertain', 'issues': [{'id': 'a', 'kind': 'missing', 'severity': 'major'}]}), [])
        self.assertEqual(text_check.auto_repair_issues({'decision': 'differ', 'issues': 'bad'}), [])

        spec = _sample_storyboard()
        reqs = models.extract_page_text_requirements(spec, 'p1')

        # 1. Substantive defects (difference, missing, speaker, status) ALL enter auto_repair_issues
        obs_diff = _obs_from_reqs(reqs)
        for b in obs_diff:
            if b['text'] == '相同参数，取出结果。':
                b['text'] = '相同参数，取出结过。'
        res_diff = text_check.compare_page_text(reqs, obs_diff)
        self.assertEqual([i['id'] for i in text_check.auto_repair_issues(res_diff)], ['text-difference-p1_d1'])

        obs_miss = [b for b in _obs_from_reqs(reqs) if b['text'] != '先查抽屉，再算账。']
        res_miss = text_check.compare_page_text(reqs, obs_miss)
        self.assertEqual([i['id'] for i in text_check.auto_repair_issues(res_miss)], ['text-missing-p1_d2'])

        obs_spk = _obs_from_reqs(reqs)
        for b in obs_spk:
            if b['text'] == '相同参数，取出结果。':
                b['speaker'] = '小柚'
        res_spk = text_check.compare_page_text(reqs, obs_spk)
        self.assertEqual([i['id'] for i in text_check.auto_repair_issues(res_spk)], ['text-speaker-p1_d1'])

        obs_status = _obs_from_reqs(reqs)
        for b in obs_status:
            if b['text'] == '状态：待确认':
                b['text'] = '状态：已确认'
        res_status = text_check.compare_page_text(reqs, obs_status)
        self.assertEqual([i['id'] for i in text_check.auto_repair_issues(res_status)], ['text-status-p1_interface'])

        # 2. Non-auto-repair kinds (extra, panel_mismatch, order) remain in compare_page_text for human review,
        #    but are EXCLUDED from auto_repair_issues()
        obs_extra = [
            *_obs_from_reqs(reqs),
            {'id': 'ex1', 'text': '装饰提示标签', 'order': 99, 'readable': 'readable', 'speaker': '', 'object_id': 'x1', 'panel': 1, 'region': 'interface'},
        ]
        res_extra = text_check.compare_page_text(reqs, obs_extra)
        self.assertEqual(res_extra['decision'], 'differ')
        self.assertEqual([i['kind'] for i in res_extra['issues']], ['extra'])
        self.assertEqual(text_check.auto_repair_issues(res_extra), [])

        obs_ord = _obs_from_reqs(reqs)
        d1 = next(b for b in obs_ord if b['text'] == '相同参数，取出结果。')
        d2 = next(b for b in obs_ord if b['text'] == '先查抽屉，再算账。')
        d1['order'], d2['order'] = d2['order'], d1['order']
        res_ord = text_check.compare_page_text(reqs, obs_ord)
        self.assertEqual(res_ord['decision'], 'differ')
        self.assertEqual([i['kind'] for i in res_ord['issues']], ['order'])
        self.assertEqual(text_check.auto_repair_issues(res_ord), [])

        reqs_panel = [
            {'id': 'p1_d1', 'kind': 'prose', 'text': '第一格台词。', 'source': 'panel_1.dialogue_1', 'speaker': '小林', 'panel': 1, 'role': 'dialogue', 'line': 1},
            {'id': 'p2_d1', 'kind': 'prose', 'text': '第二格台词。', 'source': 'panel_2.dialogue_1', 'speaker': '小林', 'panel': 2, 'role': 'dialogue', 'line': 1},
        ]
        obs_panel = [
            {'id': 'b1', 'text': '第一格台词。', 'order': 1, 'readable': 'readable', 'speaker': '小林', 'object_id': 'o1', 'panel': 1, 'region': 'dialogue'},
            {'id': 'b2', 'text': '第二格台词。', 'order': 2, 'readable': 'readable', 'speaker': '小林', 'object_id': 'o2', 'panel': 1, 'region': 'dialogue'},
        ]
        res_panel = text_check.compare_page_text(reqs_panel, obs_panel)
        self.assertEqual(res_panel['decision'], 'differ')
        self.assertEqual([i['kind'] for i in res_panel['issues']], ['panel_mismatch'])
        self.assertEqual(text_check.auto_repair_issues(res_panel), [])

        # 3. Mixed scenario: real difference + extra + panel_mismatch -> ONLY substantive difference returned
        reqs_mix = [
            {'id': 'p1_d1', 'kind': 'prose', 'text': '第一格台词。', 'source': 'panel_1.dialogue_1', 'speaker': '小林', 'panel': 1, 'role': 'dialogue', 'line': 1},
            {'id': 'p1_d2', 'kind': 'prose', 'text': '相同参数，取出结果。', 'source': 'panel_1.dialogue_2', 'speaker': '小林', 'panel': 1, 'role': 'dialogue', 'line': 2},
            {'id': 'p2_d1', 'kind': 'prose', 'text': '第二格台词。', 'source': 'panel_2.dialogue_1', 'speaker': '小林', 'panel': 2, 'role': 'dialogue', 'line': 1},
        ]
        obs_mix = [
            {'id': 'b1', 'text': '第一格台词。', 'order': 1, 'readable': 'readable', 'speaker': '小林', 'object_id': 'o1', 'panel': 1, 'region': 'dialogue'},
            {'id': 'b2', 'text': '相同参数，取出结过。', 'order': 2, 'readable': 'readable', 'speaker': '小林', 'object_id': 'o2', 'panel': 1, 'region': 'dialogue'},
            {'id': 'b3', 'text': '第二格台词。', 'order': 3, 'readable': 'readable', 'speaker': '小林', 'object_id': 'o3', 'panel': 1, 'region': 'dialogue'},
            {'id': 'b4', 'text': '多出来的界面小字', 'order': 4, 'readable': 'readable', 'speaker': '', 'object_id': 'o4', 'panel': 1, 'region': 'interface'},
        ]
        res_mix = text_check.compare_page_text(reqs_mix, obs_mix)
        self.assertEqual(res_mix['decision'], 'differ')
        self.assertEqual({i['kind'] for i in res_mix['issues']}, {'difference', 'panel_mismatch', 'extra'})
        repair_mix = text_check.auto_repair_issues(res_mix)
        self.assertEqual([(i['id'], i['kind']) for i in repair_mix], [('text-difference-p1_d2', 'difference')])

        # 4. Deduplication preserving order + legacy issue without kind defaults to 'difference'
        synth = {
            'decision': 'differ',
            'issues': [
                {'id': 'id-1', 'kind': 'missing', 'severity': 'major'},
                {'id': 'id-2', 'kind': 'extra', 'severity': 'major'},
                {'id': 'id-1', 'kind': 'missing', 'severity': 'major'},
                {'id': 'id-3', 'severity': 'major'},  # missing kind -> defaults to 'difference'
                {'id': 'id-4', 'kind': 'difference', 'severity': 'minor'},
                {'id': 'id-5', 'kind': 'difference', 'severity': 'major', 'certainty': 'uncertain'},
                {'id': '', 'kind': 'missing', 'severity': 'major'},
                'not-a-dict',
            ],
        }
        self.assertEqual([i['id'] for i in text_check.auto_repair_issues(synth)], ['id-1', 'id-3'])


class BindingAndVisualReviewTests(unittest.TestCase):
    def test_binding_and_reuse_invalidation(self):
        bound = text_check.text_check_binding('p1', 'a' * 64, 'b' * 64, 'gpt-5')
        self.assertEqual(bound['contract'], 3)
        saved = {'binding': bound, 'decision': 'pass', 'observations': []}
        self.assertTrue(text_check.is_check_reusable(saved, bound))
        for old_ver in (1, 2):
            legacy_saved = {'binding': {**bound, 'contract': old_ver}, 'decision': 'pass', 'observations': []}
            self.assertFalse(text_check.is_check_reusable(legacy_saved, bound))
        self.assertFalse(text_check.is_check_reusable(saved, text_check.text_check_binding('p1', 'c' * 64, 'b' * 64, 'gpt-5')))
        self.assertFalse(text_check.is_check_reusable(saved, text_check.text_check_binding('p1', 'a' * 64, 'd' * 64, 'gpt-5')))
        self.assertFalse(text_check.is_check_reusable(saved, text_check.text_check_binding('p1', 'a' * 64, 'b' * 64, 'gpt-5-mini')))
        self.assertFalse(text_check.is_check_reusable({**saved, 'decision': 'guessed'}, bound))
        self.assertFalse(text_check.is_check_reusable({**saved, 'observations': None}, bound))
        self.assertFalse(text_check.is_check_reusable(None, bound))

    def test_evaluate_visual_review_all_decisions_and_salvage(self):
        bound = text_check.text_check_binding('p1', 'a' * 64, 'b' * 64, 'gpt-5')
        # Pass
        ok = text_check.evaluate_visual_review(_review_payload(), bound)
        self.assertEqual(ok['decision'], 'pass')
        self.assertEqual(ok['format_errors'], [])
        # Revise (including cited summary on intent)
        issue_1 = {'id': 'copy-1', 'requirement': 'copy', 'location': '第1格', 'observed': '结过', 'expected': '结果', 'instruction': '改为结果'}
        rev = text_check.evaluate_visual_review(
            _review_payload(statuses={'copy': 'change', 'intent': 'change'}, evidences={'intent': '见 copy-1'}, issues=[issue_1]), bound,
        )
        self.assertEqual(rev['decision'], 'revise')
        # Uncertain
        unc = text_check.evaluate_visual_review(_review_payload(statuses={'copy': 'uncertain'}), bound)
        self.assertEqual(unc['decision'], 'uncertain')
        # Stopped: revision introduces new issue
        issue_new = {'id': 'comp-2', 'requirement': 'composition', 'location': '第2格', 'observed': '气泡遮脸', 'expected': '不遮挡', 'instruction': '移开气泡'}
        stopped_new = text_check.evaluate_visual_review(
            _review_payload(
                statuses={'composition': 'change'},
                issues=[issue_new],
                previous_issues=[{'id': 'copy-1', 'status': 'resolved', 'evidence': '已修正'}],
            ),
            bound, revision={'issues': [issue_1]},
        )
        self.assertEqual(stopped_new['decision'], 'stopped')
        self.assertIn('新问题', stopped_new['stop_reason'])
        # Stopped: zero prior issues resolved (also verifies alias matching!)
        aliased_issue = {**issue_1, 'id': 'renamed-id'}
        stopped_zero = text_check.evaluate_visual_review(
            _review_payload(
                statuses={'copy': 'change'},
                issues=[aliased_issue],
                previous_issues=[{'id': 'renamed-id', 'status': 'remaining', 'evidence': '仍为结过'}],
            ),
            bound, revision={'issues': [issue_1]},
        )
        self.assertEqual(stopped_zero['decision'], 'stopped')
        self.assertIn('没有解决', stopped_zero['stop_reason'])
        self.assertEqual(stopped_zero['issues'][0]['id'], 'copy-1')
        # Format error salvages valid issues and never trusts fake passed flag
        bad = text_check.evaluate_visual_review(
            {'passed': True, 'summary': '格式缺损', 'checks': [], 'issues': [issue_1, {'id': ''}], 'previous_issues': []},
            bound,
        )
        self.assertEqual(bad['decision'], 'format')
        self.assertEqual(len(bad['format_errors']), 1)
        self.assertEqual(bad['issues'], [issue_1])

    def test_evaluate_visual_review_malformed_revision_shapes_fail_closed(self):
        bound = text_check.text_check_binding('p1', 'a' * 64, 'b' * 64, 'gpt-5')
        issue_1 = {'id': 'copy-1', 'requirement': 'copy', 'location': '第1格', 'observed': '结过', 'expected': '结果', 'instruction': '改为结果'}
        # Non-list previous_issues with revision context must not raise TypeError
        res_int_prev = text_check.evaluate_visual_review(
            {'summary': '坏结构', 'checks': [], 'issues': [issue_1], 'previous_issues': 123},
            bound, revision={'issues': [issue_1]},
        )
        self.assertEqual(res_int_prev['decision'], 'format')
        self.assertEqual(res_int_prev['issues'], [issue_1])
        # Unhashable issue id & unhashable previous_issues id must fail closed to format
        unhashable_issue = {**issue_1, 'id': ['x']}
        res_unhash = text_check.evaluate_visual_review(
            {'summary': '坏ID', 'checks': [], 'issues': [unhashable_issue, issue_1], 'previous_issues': [{'id': ['y'], 'status': 'remaining', 'evidence': '仍存在'}]},
            bound, revision={'issues': [issue_1]},
        )
        self.assertEqual(res_unhash['decision'], 'format')
        self.assertEqual(res_unhash['issues'], [issue_1])


class PromptsAndSchemaTests(unittest.TestCase):
    def test_schemas_validate_fixtures_via_backend(self):
        spec = _sample_storyboard()
        validated = validate_json_output(json.dumps(spec, ensure_ascii=False), prompts.STORYBOARD_SCHEMA)
        self.assertEqual(validated['title'], spec['title'])
        rewrite_obj = {'page': spec['pages'][0], 'summary': '重写了第1页对白节奏。'}
        validate_json_output(json.dumps(rewrite_obj, ensure_ascii=False), prompts.PAGE_REWRITE_SCHEMA)
        pub_obj = {
            'titles': [{'angle': '机制拆解', 'text': '标题1'}],
            'bodies': [{'angle': '机制拆解', 'text': '正文1'}],
            'hashtags': [{'text': '#知识漫画 #缓存'}],
        }
        validate_json_output(json.dumps(pub_obj, ensure_ascii=False), prompts.PUBLICATION_SCHEMA)
        validate_json_output(json.dumps(_review_payload(), ensure_ascii=False), text_check.REVIEW_SCHEMA)
        with self.assertRaises(ExecutionError):
            validate_json_output(json.dumps({**pub_obj, 'extra': 1}, ensure_ascii=False), prompts.PUBLICATION_SCHEMA)
        with self.assertRaises(ExecutionError):
            validate_json_output(
                json.dumps({**pub_obj, 'titles': [{'text': '缺少angle的标题'}]}, ensure_ascii=False),
                prompts.PUBLICATION_SCHEMA,
            )

    def test_prompt_builders_and_stream_title_extraction(self):
        spec = _sample_storyboard()
        inst = prompts.compose_instructions('', '多用生活类比', {'palette': '蓝橙', 'text_style': '口语精炼'})
        self.assertIn(models.DEFAULT_SYSTEM_PROMPT, inst)
        self.assertIn('多用生活类比', inst)
        self.assertIn('蓝橙', inst)

        disc_no_title = prompts.discussion_prompt('参考材料', [{'role': 'user', 'content': '讲缓存'}], '怎么切分 4 页？')
        self.assertIn('不要输出 JSON', disc_no_title)
        self.assertNotIn('[[TITLE:', disc_no_title)
        disc_title = prompts.discussion_prompt('', [], '讲讲缓存机制', need_title=True)
        self.assertIn('[[TITLE:', disc_title)

        self.assertEqual(prompts.extract_stream_title('讨论正文。\n\n[[TITLE: 缓存抽屉原理]]\n'), ('讨论正文。', '缓存抽屉原理'))
        self.assertEqual(prompts.extract_stream_title('讨论正文。\n[[TITLE：全角冒号标题]]'), ('讨论正文。', '全角冒号标题'))
        self.assertEqual(prompts.extract_stream_title('讨论正文。\n[[TITLE:]]'), ('讨论正文。', ''))
        self.assertEqual(prompts.extract_stream_title('讨论正文。\n[[TITLE:   ]]'), ('讨论正文。', ''))
        self.assertEqual(prompts.extract_stream_title('讨论正文。\n[[TITLE: 「缓存抽屉」]]'), ('讨论正文。', '缓存抽屉'))
        self.assertEqual(prompts.extract_stream_title('讨论正文。\n[[TITLE: "Cache 101"]]'), ('讨论正文。', 'Cache 101'))
        clean_long, capped_title = prompts.extract_stream_title('讨论正文。\n[[TITLE: ' + '标' * 80 + ']]')
        self.assertEqual(clean_long, '讨论正文。')
        self.assertEqual(len(capped_title), 60)
        self.assertEqual(prompts.extract_stream_title('纯正文没有标记'), ('纯正文没有标记', ''))

        sb_p = prompts.storyboard_prompt('资料', [], '拆成 4 页', default_appendix=True)
        self.assertIn('appendix', sb_p)
        rw_p = prompts.page_rewrite_prompt(spec, 'p2', '增加一个比喻')
        self.assertIn('2/4', rw_p)
        self.assertIn('增加一个比喻', rw_p)

        refs = (
            {'label': '阿明三视图', 'use': 'appearance', 'note': '保持眼镜'},
            {'label': '   ', 'name': '画风样本', 'use_mode': 'style'},
            {'label': '   ', 'name': '  ', 'use_mode': 'composition'},
        )
        draw_p2 = prompts.full_page_draw_prompt(spec, 'p2', {'palette': '清爽蓝橙'}, refs)
        self.assertIn('image_gen', draw_p2)
        self.assertIn('2/4', draw_p2)
        self.assertIn('系列副标题', draw_p2)
        self.assertIn('阿明三视图', draw_p2)
        self.assertIn('第 2 张附图（画风样本 · 用途：画风配色）', draw_p2)
        self.assertIn('第 3 张附图（参考图 3 · 用途：分格构图）', draw_p2)

        draw_app = prompts.full_page_draw_prompt(spec, 'appendix')
        self.assertIn('附页', draw_app)
        self.assertIn('你在项目里怎么设 TTL？', draw_app)
        # Dialogue bubble drawing rules forbid drawing speaker prefix or outer quotes into bubbles
        self.assertIn('不加「说话人：」或外层「」', draw_p2)
        self.assertIn('对白气泡（说话人：小柚，气泡尾巴指向该角色；气泡内只画下方纯对白，不要把人名、冒号或外层引号画进气泡）：命中直接返回。', draw_p2)
        self.assertNotIn('精确对白：小柚：「命中直接返回。」', draw_p2)
        # Empty speaker dialogue omits speaker attribution while forbidding outer quotes
        spec_no_spk = json.loads(json.dumps(spec))
        spec_no_spk['pages'][1]['panels'][0]['dialogue'][0]['speaker'] = ''
        draw_no_spk = prompts.full_page_draw_prompt(spec_no_spk, 'p2')
        self.assertIn('对白气泡（气泡内只画下方纯对白，不要额外加外层引号）：命中直接返回。', draw_no_spk)

        rev_p = prompts.targeted_revision_prompt(
            spec, 'p1',
            [{'id': 'text-difference-p1_d1', 'location': '第 1 格 · 对白 1', 'observed': '结过', 'expected': '结果', 'instruction': '改为结果'}],
            user_note='顺便把气泡留白调大一点', references_meta=refs[:1],
        )
        self.assertIn('第 1 张附图：当前待修订的候选整页', rev_p)
        self.assertIn('text-difference-p1_d1', rev_p)
        self.assertIn('顺便把气泡留白调大一点', rev_p)
        self.assertIn('第 2 张附图（阿明三视图', rev_p)
        self.assertIn('不加「说话人：」或外层「」', rev_p)

        vr_p = prompts.visual_review_prompt(spec, 'p1', {'issues': [{'id': 'copy-1'}]})
        for dim in text_check.REVIEW_CRITERIA:
            self.assertIn(dim, vr_p)
        self.assertIn('1/4', vr_p)
        self.assertIn('物理结构与常识错误', vr_p)
        self.assertNotIn('本轮未附外部参考图', vr_p)
        vr_no_ref = prompts.visual_review_prompt(spec, 'p1', has_references=False)
        self.assertIn('本轮未附外部参考图', vr_no_ref)
        self.assertIn('不要因缺少参考图而标为 uncertain', vr_no_ref)

        pub_p = prompts.publication_prompt(spec, '偏工程师语气', {'titles': 4, 'bodies': 2, 'hashtags': 5})
        self.assertIn('titles 恰好 4 条', pub_p)
        self.assertIn('bodies 恰好 2 条', pub_p)
        self.assertIn('hashtags 恰好 5 组', pub_p)
        self.assertIn('不要按分格逐格复述', pub_p)

    def test_header_modes_across_storyboard_draw_revision_and_review_prompts(self):
        base = _sample_storyboard()

        # 1. STORYBOARD_SCHEMA enforces title_display & subtitle_display enums
        for bad_patch in ({'title_display': 'bad'}, {'subtitle_display': 'bad'}, {'title_display': ''}):
            with self.assertRaises(ExecutionError):
                validate_json_output(json.dumps({**base, **bad_patch}, ensure_ascii=False), prompts.STORYBOARD_SCHEMA)

        # 2. storyboard_prompt injects defaults, explains modes, and forbids conflicting art_direction / diagram misuse
        sb_new = prompts.storyboard_prompt(
            '资料', [], '保持清晰', default_title_display='none', default_subtitle_display='first_both',
        )
        self.assertIn('title_display="none"', sb_new)
        self.assertIn('subtitle_display="first_both"', sb_new)
        self.assertIn('严禁在 art_direction 中写入与 title_display / subtitle_display 冲突的页眉规则', sb_new)
        self.assertIn('严禁把整篇主标题、整篇副标题或本页副标题塞进分格的 diagram 中充当页眉', sb_new)
        sb_upd = prompts.storyboard_prompt('资料', [], '微调第2页', current_storyboard=base)
        self.assertIn('保留现有分镜的 title_display 与 subtitle_display', sb_upd)

        # 3. Exhaustive 3 x 4 matrix across full_page_draw_prompt, targeted_revision_prompt, visual_review_prompt
        for td in models.TITLE_DISPLAY_MODES:
            for sd in models.SUBTITLE_DISPLAY_MODES:
                spec = {**base, 'title_display': td, 'subtitle_display': sd}
                for pk in ('p1', 'p2', 'appendix'):
                    hdr = models.effective_page_header(spec, pk)
                    subs = hdr['subtitles']
                    draw_p = prompts.full_page_draw_prompt(spec, pk)
                    rev_p = prompts.targeted_revision_prompt(spec, pk, [])
                    vr_p = prompts.visual_review_prompt(spec, pk)

                    # Title expectations
                    if hdr['title']:
                        self.assertIn(f'精确主标题：{hdr["title"]}', draw_p, (td, sd, pk))
                        self.assertIn(f'精确主标题：{hdr["title"]}', rev_p, (td, sd, pk))
                        self.assertIn(f'精确主标题：{hdr["title"]}', vr_p, (td, sd, pk))
                    else:
                        self.assertIn('本页不印整篇主标题', draw_p, (td, sd, pk))
                        self.assertNotIn(base['title'], draw_p, (td, sd, pk))
                        self.assertIn('主标题：本页不印整篇主标题', rev_p, (td, sd, pk))
                        self.assertNotIn(base['title'], rev_p, (td, sd, pk))
                        self.assertIn('主标题：本页不印整篇主标题', vr_p, (td, sd, pk))
                        self.assertNotIn(base['title'], vr_p, (td, sd, pk))

                    # Subtitle expectations (0 / 1 / 2)
                    if len(subs) == 0:
                        self.assertIn('本页不印副标题', draw_p, (td, sd, pk))
                        self.assertIn('副标题：本页不印副标题', rev_p, (td, sd, pk))
                        self.assertIn('副标题：本页不印副标题', vr_p, (td, sd, pk))
                    elif len(subs) == 1:
                        self.assertIn(f'精确副标题：{subs[0]}', draw_p, (td, sd, pk))
                        self.assertIn(f'精确副标题：{subs[0]}', rev_p, (td, sd, pk))
                        self.assertIn(f'精确副标题：{subs[0]}', vr_p, (td, sd, pk))
                    else:
                        self.assertIn(f'精确整篇副标题：{subs[0]}', draw_p, (td, sd, pk))
                        self.assertIn(f'精确本页副标题：{subs[1]}', draw_p, (td, sd, pk))
                        self.assertIn(f'精确整篇副标题：{subs[0]}', rev_p, (td, sd, pk))
                        self.assertIn(f'精确本页副标题：{subs[1]}', rev_p, (td, sd, pk))
                        self.assertIn(f'精确整篇副标题：{subs[0]}', vr_p, (td, sd, pk))
                        self.assertIn(f'精确本页副标题：{subs[1]}', vr_p, (td, sd, pk))

                    # visual_review_prompt ctx JSON carries effective title, subtitles, compat subtitle, and header_mode
                    ctx_marker = '【当前页原稿】\n'
                    ctx_start = vr_p.index(ctx_marker) + len(ctx_marker)
                    ctx_end = vr_p.index('\n\n', ctx_start)
                    ctx_obj = json.loads(vr_p[ctx_start:ctx_end])
                    self.assertEqual(ctx_obj['title'], hdr['title'])
                    self.assertEqual(ctx_obj['subtitles'], subs)
                    self.assertEqual(
                        ctx_obj['subtitle'],
                        subs[0] if len(subs) == 1 else (' / '.join(subs) if subs else ''),
                    )
                    self.assertEqual(ctx_obj['header_mode'], {
                        'title_display': td,
                        'subtitle_display': sd,
                        'is_first': hdr['is_first'],
                    })

    def test_three_layer_physical_common_sense_and_revision_refine_contract(self):
        spec = _sample_storyboard()
        # Layer 1: storyboard & page rewrite physical rules
        sb_p = prompts.storyboard_prompt('素材', [], '保持真实器物结构')
        rw_p = prompts.page_rewrite_prompt(spec, 'p1', '修正第1格笔记本机位')
        for text in (sb_p, rw_p):
            self.assertIn('物理常识与镜头可画性规范', text)
            self.assertIn('瞬时定格', text)
            self.assertIn('顶盖背面空白无显示', text)
            self.assertIn('机身侧面而非掌托前缘', text)
            self.assertIn('深夜在家不背通勤双肩包', text)
            self.assertIn('先说话者位于更左侧或更上方', text)

        # Layer 2: full_page_draw_prompt (with & without user_note) and targeted_revision_prompt
        draw_plain = prompts.full_page_draw_prompt(spec, 'p1')
        self.assertIn('翻盖笔记本仅内侧有单面屏幕', draw_plain)
        self.assertIn('机身侧边而非掌托前缘', draw_plain)
        self.assertNotIn('作者本次干净重画说明', draw_plain)

        draw_guided = prompts.full_page_draw_prompt(spec, 'p1', user_note='第1格改为侧后方视角，顶盖背面空白，电源线插在左侧机身。')
        self.assertIn('作者本次干净重画说明', draw_guided)
        self.assertIn('第1格改为侧后方视角，顶盖背面空白，电源线插在左侧机身。', draw_guided)

        rev_p = prompts.targeted_revision_prompt(spec, 'p1', [], user_note='去掉反面屏幕并把线挪到机身侧面')
        self.assertIn('正向空间与机位关系彻底重绘该局部结构', rev_p)
        self.assertIn('双屏/顶盖反面显示', rev_p)
        self.assertIn('从左到右、从上到下的发言阅读顺序', rev_p)

        # Layer 3: review dimensions & criteria cover physical common sense + no-reference rule
        for mapping in (prompts._REVIEW_DIMENSIONS, text_check.REVIEW_CRITERIA):
            self.assertIn('双屏/顶盖反面显示', mapping['meaning'])
            self.assertIn('接口错插掌托前缘', mapping['meaning'])
            self.assertIn('未附参考图时仅对照分镜角色与场景设定', mapping['reference'])
            self.assertIn('uncertain', mapping['reference'])
        for dim in ('meaning', 'reference', 'composition', 'intent'):
            self.assertEqual(prompts._REVIEW_DIMENSIONS[dim], text_check.REVIEW_CRITERIA[dim])

        # Vision-assisted revision_refine_prompt & REVISION_REFINE_SCHEMA
        valid_refine = {
            'diagnosis': '第1格笔记本顶盖背面出现多余屏幕且电源线插在掌托前缘。',
            'recommended_mode': 'clean_redraw',
            'positive_instruction': '第1格采用角色右后方 3/4 视角，翻盖笔记本仅内侧屏幕面向阿明，外侧顶盖纯灰空白，充电线接入机身左侧接口。',
        }
        parsed = validate_json_output(json.dumps(valid_refine, ensure_ascii=False), prompts.REVISION_REFINE_SCHEMA)
        self.assertEqual(parsed['recommended_mode'], 'clean_redraw')
        for bad_refine in (
            {**valid_refine, 'recommended_mode': 'invalid_mode'},
            {**valid_refine, 'diagnosis': ''},
            {**valid_refine, 'positive_instruction': ''},
            {**valid_refine, 'extra': 1},
        ):
            with self.assertRaises(ExecutionError):
                validate_json_output(json.dumps(bad_refine, ensure_ascii=False), prompts.REVISION_REFINE_SCHEMA)

        ref_revise = prompts.revision_refine_prompt(
            spec, 'p1',
            [{'id': 'm1', 'location': '第1格', 'observed': '双面屏', 'expected': '单面屏', 'instruction': '重画笔记本'}],
            user_note='不要双屏，充电线别插前面', target_mode='revise',
        )
        self.assertIn('基于当前画稿定向修订（revise）', ref_revise)
        self.assertIn('不要双屏，充电线别插前面', ref_revise)
        self.assertIn('绝对不要篡改本页原稿文案', ref_revise)

        ref_redraw = prompts.revision_refine_prompt(spec, 'p1', [], user_note='深夜在家别背双肩包', target_mode='clean_redraw')
        self.assertIn('全新干净重画（clean_redraw，不沿用旧图）', ref_redraw)
        self.assertIn('深夜在家别背双肩包', ref_redraw)

    def test_ergonomic_naturalness_character_proportions_and_review_denoise_prompts(self):
        spec = _sample_storyboard()

        # 1. storyboard_prompt: character age/proportions + ergonomic naturalness & no micro-routing
        sb_p = prompts.storyboard_prompt('素材', [], '保持自然动作')
        self.assertIn('characters[].appearance', sb_p)
        self.assertIn('年龄段、漫画语境下的成年人物比例（避免写真人写真头身数据诱发照片风，同时避免把成年人画成小孩）与核心外观辨识特征', sb_p)
        self.assertIn('避免跨格或跨页人物忽大忽小或身份漂移', sb_p)
        self.assertIn('人体自然度与顺手机位优先（做减法）', sb_p)
        self.assertIn('严禁要求人物一边做另一动作、一边跨过机身前缘硬拗伸手去够对侧接口', sb_p)
        self.assertIn('严禁堆砌毫米级手臂绕行路线、避让小灯或次要道具压角次序等微操', sb_p)

        # 2. discussion_prompt (attached mode): ergonomic subtraction, author-first denoise, clean rewrite_and_redraw
        attached = {
            'page_key': 'p1', 'display_mark': '1/4', 'version_label': '版本 2',
            'page_spec': spec['pages'][0], 'review_summary': '进度条偏差约 5%',
        }
        disc_att = prompts.discussion_prompt('素材', [], '第1格手臂太长穿模了', storyboard=spec, attached_page=attached)
        self.assertIn('人体自然度优先（做减法）', disc_att)
        self.assertIn('简化格内动作、删掉多余并发动作、换更自然的机位或把操作接口换到顺手一侧', disc_att)
        self.assertIn('反人体工学微操硬补旧机位', disc_att)
        self.assertIn('以作者明确诉求为主', disc_att)
        self.assertIn('不要把下方附带的 5 维视觉复核细枝末节（如进度条 1%～10% 肉眼比例微差、次要道具压角次序、非关键握点微偏等）全盘照单全收', disc_att)
        self.assertIn('系统更新分镜后会直接按干净的新分镜重画，不再把冗长的 positive_instruction 重复叠在分镜后面', disc_att)
        self.assertIn('改成什么自然机位/精简掉什么动作/修改哪一格哪句文案', disc_att)

        # 3. page_rewrite_prompt: subtraction & ergonomic naturalness in rewrite_rules + physical rules
        rw_p = prompts.page_rewrite_prompt(spec, 'p1', '简化第1格手部动作')
        self.assertIn('做减法、人体自然度优先', rw_p)
        self.assertIn('严禁通过堆砌毫米级手臂绕行路线或装饰道具压角细则来硬补旧机位', rw_p)
        self.assertIn('人体自然度与顺手机位优先（做减法）', rw_p)

        # 4. full_page_draw_prompt, targeted_revision_prompt, revision_refine_prompt: anatomy & no micro-routing
        draw_p = prompts.full_page_draw_prompt(spec, 'p1')
        self.assertIn('保持自然人体比例与解剖结构', draw_p)
        self.assertIn('正常人体头身比', draw_p)
        self.assertIn('绝不出现断肢、断手、跨桌异常拉长手臂或怪异扭曲握持', draw_p)

        rev_p = prompts.targeted_revision_prompt(spec, 'p1', [], user_note='把手势改自然')
        self.assertIn('正常人体头身比', rev_p)
        self.assertIn('绝不出现断肢、跨桌异常拉长手臂或怪异扭曲握持', rev_p)
        self.assertIn('断手/异常拉长手臂', rev_p)

        ref_p = prompts.revision_refine_prompt(spec, 'p1', [], user_note='手臂别扭', target_mode='revise')
        self.assertIn('正常头身比', ref_p)
        self.assertIn('绝不出现断肢、跨桌异常拉长手臂或怪异扭曲握持', ref_p)
        self.assertIn('做减法、禁止微操绕路', ref_p)
        self.assertIn('反人体工学的绕路微操', ref_p)
        self.assertIn('改走 clean_redraw', ref_p)

        # 5. visual_review_prompt & text_check.REVIEW_CRITERIA: substantive redlines vs nitpick denoise
        vr_p = prompts.visual_review_prompt(spec, 'p1')
        self.assertIn('【实质问题 vs 吹毛求疵判定红线】', vr_p)
        self.assertIn('仅对实质问题判 change', vr_p)
        self.assertIn('断手/异常拉长手臂/手指器物穿模', vr_p)
        self.assertIn('角色年龄/头身比/核心外观明显突变', vr_p)
        self.assertIn('明确禁止判 change（直接忽略不报）', vr_p)
        self.assertIn('进度条填充比例 1%～10% 的肉眼微差', vr_p)
        self.assertIn('次要装饰物的前后叠放或压角次序（如便签与杯垫谁压谁）', vr_p)
        self.assertIn('不影响语义的非关键手部握点或角度微偏', vr_p)
        self.assertIn('未要求精确对齐的细微背景偏移', vr_p)

        for mapping in (prompts._REVIEW_DIMENSIONS, text_check.REVIEW_CRITERIA):
            self.assertIn('断手/异常拉长手臂/手指器物穿模', mapping['meaning'])
            self.assertIn('进度条填充比例 1%～10% 肉眼微差', mapping['meaning'])
            self.assertIn('非关键手部握点或角度微偏', mapping['meaning'])
            self.assertIn('严禁为此判 change', mapping['meaning'])
            self.assertIn('角色年龄段、成年人头身比或核心外观明显突变', mapping['reference'])
            self.assertIn('次要装饰物的前后叠放或压角次序（如便签与杯垫谁压谁）', mapping['composition'])
            self.assertIn('未要求精确对齐的细微背景偏移判 change', mapping['composition'])
            self.assertIn('不因吹毛求疵的细枝末节判 change', mapping['intent'])

    def test_comic_medium_guard_title_period_denoise_and_discussion_flow_prompts(self):
        spec = _sample_storyboard()

        # 1. storyboard_prompt: explicit 2D comic art_direction, anti-photo vague wording, no title trailing period, comic-context proportions
        sb_p = prompts.storyboard_prompt('素材', [], '讲清投资边界')
        self.assertIn('art_direction 开头必须明确写出具体的 2D 漫画插画画风与媒介', sb_p)
        self.assertIn('自然日光 / 温暖木色 / 真实演示', sb_p)
        self.assertIn('易被误解为真人实拍摄影的泛词', sb_p)
        self.assertIn('主标题（title）与整篇/分页副标题（subtitle）末尾不要加句号「。」', sb_p)
        self.assertIn('问号「？」或感叹号「！」仅在语气确实需要时保留', sb_p)
        self.assertIn('漫画语境下的成年人物比例（避免写真人写真头身数据诱发照片风，同时避免把成年人画成小孩）', sb_p)

        # 2. full_page_draw_prompt & targeted_revision_prompt: 2D comic medium iron rule & ban photorealistic photos
        draw_p = prompts.full_page_draw_prompt(spec, 'p1')
        rev_p = prompts.targeted_revision_prompt(spec, 'p1', [], user_note='修正第1格画风')
        for p_text in (draw_p, rev_p):
            self.assertIn('默认采用 2D 手绘漫画 / 叙事插画媒介', p_text)
            self.assertIn('清晰手绘线条轮廓、漫画质感上色与生动表现力', p_text)
            self.assertIn('严禁画成真人实拍摄影照片或剧照拼贴气泡', p_text)
            self.assertIn('除非画风说明中作者明确指定写实摄影风格', p_text)

        # 3. plain discussion_prompt (no attached_page): confirm art style + do not hand-write long storyboard after approval
        disc_plain = prompts.discussion_prompt('素材', [], '好，开始做分镜吧', storyboard=None)
        self.assertIn('漫画画风（未指定时可提议清晰墨线的手绘叙事漫画）', disc_plain)
        self.assertIn('不要在聊天气泡里重复手打一整篇长文分镜', disc_plain)
        self.assertIn('2～4 句简短确认核心要点', disc_plain)
        self.assertIn('直接点击下方「生成分镜」按钮', disc_plain)

        # Attached-page discussion mode must NOT include the pre-storyboard hint
        attached = {'page_key': 'p1', 'display_mark': '1/4', 'page_spec': spec['pages'][0]}
        disc_att = prompts.discussion_prompt('素材', [], '看看第1页', storyboard=spec, attached_page=attached)
        self.assertNotIn('不要在聊天气泡里重复手打一整篇长文分镜', disc_att)
        self.assertNotIn('漫画画风（未指定时可提议清晰墨线的手绘叙事漫画）', disc_att)

        # 4. visual_review_prompt & text_check.REVIEW_CRITERIA: flag unintended photorealism & ignore title trailing period
        vr_p = prompts.visual_review_prompt(spec, 'p1')
        self.assertIn('未经作者要求却整页误画成真人实拍照片偏离漫画插画媒介', vr_p)
        self.assertIn('主标题或分页副标题末尾句号等轻微标点省略（不得仅因标题/副标题少了末尾句号就把整页判为需改）', vr_p)
        for mapping in (prompts._REVIEW_DIMENSIONS, text_check.REVIEW_CRITERIA):
            self.assertIn('未经作者要求却整页误画成真人实拍照片偏离漫画插画媒介的实质画风问题判 change', mapping['reference'])
            self.assertIn('小贴纸爪尖色块', mapping['meaning'])
            self.assertIn('小贴纸爪尖色块', mapping['reference'])
            self.assertIn('忽略主标题或分页副标题末尾句号等轻微标点省略', mapping['intent'])
        for dim in ('meaning', 'reference', 'composition', 'intent'):
            self.assertEqual(prompts._REVIEW_DIMENSIONS[dim], text_check.REVIEW_CRITERIA[dim])

    def test_attached_page_discussion_prompt_and_extract_stream_action(self):
        spec = _sample_storyboard()
        plain = prompts.discussion_prompt('素材', [], '普通讨论', storyboard=spec)
        self.assertNotIn('[[ACTION:', plain)
        self.assertNotIn('本轮附带审阅画稿', plain)

        attached = {
            'page_key': 'p1',
            'display_mark': '1/4',
            'version_label': '版本 2',
            'page_spec': spec['pages'][0],
            'text_check_summary': '发现 1 处文字差异。',
            'review_summary': '第1格笔记本出现反面屏幕。',
            'issues': [
                {'id': 'iss-1', 'location': '第 1 格 · 对白 1', 'observed': '取出结过', 'expected': '取出结果', 'instruction': '改为结果'},
            ],
        }
        prompt_att = prompts.discussion_prompt('素材', [], '第1格笔记本画成了双屏', storyboard=spec, attached_page=attached)
        self.assertIn('本轮附带审阅画稿', prompt_att)
        self.assertIn('分镜机位/物理结构描述冲突', prompt_att)
        self.assertIn('1/4', prompt_att)
        self.assertIn('版本 2', prompt_att)
        self.assertIn('发现 1 处文字差异', prompt_att)
        self.assertIn('第1格笔记本出现反面屏幕', prompt_att)
        self.assertIn('取出结过', prompt_att)
        self.assertIn('[[ACTION:', prompt_att)
        self.assertIn('rewrite_and_redraw', prompt_att)

        # Plain reply without marker stays untouched
        self.assertEqual(prompts.extract_stream_action('普通回复内容'), ('普通回复内容', None))

        # Valid ACTION marker with brackets inside JSON string + full-width colon + clipping >2000 chars
        long_pos = '正' * 2100
        raw_valid = (
            '这是根因诊断。\n\n'
            + '[[ACTION： {"recommended_mode":"rewrite_and_redraw",'
            + f'"positive_instruction":"{long_pos}",'
            + '"storyboard_rewrite_instruction":"保留 [[标签]] 说明并调整机位"}]]\n'
        )
        clean, act = prompts.extract_stream_action(raw_valid)
        self.assertEqual(clean, '这是根因诊断。')
        assert act is not None
        self.assertEqual(act['recommended_mode'], 'rewrite_and_redraw')
        self.assertEqual(len(act['positive_instruction']), 2000)
        self.assertEqual(act['storyboard_rewrite_instruction'], '保留 [[标签]] 说明并调整机位')

        # Coexistence with [[TITLE: ...]] in BOTH orders and BOTH call orders
        action_json = '{"recommended_mode":"clean_redraw","positive_instruction":"改为侧后方单面屏视角"}'
        for combined in (
            f'诊断正文。\n[[TITLE: 缓存原理]]\n[[ACTION: {action_json}]]\n',
            f'诊断正文。\n[[ACTION: {action_json}]]\n[[TITLE: 缓存原理]]\n',
        ):
            t1, a1 = prompts.extract_stream_action(combined)
            t2, title1 = prompts.extract_stream_title(t1)
            self.assertEqual(t2, '诊断正文。')
            self.assertEqual(title1, '缓存原理')
            self.assertEqual(a1, {
                'recommended_mode': 'clean_redraw',
                'positive_instruction': '改为侧后方单面屏视角',
                'storyboard_rewrite_instruction': '',
            })

            s1, title2 = prompts.extract_stream_title(combined)
            s2, a2 = prompts.extract_stream_action(s1)
            self.assertEqual(s2, '诊断正文。')
            self.assertEqual(title2, '缓存原理')
            self.assertEqual(a2, a1)

        # Fail-closed on invalid JSON, invalid mode, empty positive_instruction, bad types, truncated tail
        bad_replies = [
            '诊断正文。\n[[ACTION: {not valid json}]]',
            '诊断正文。\n[[ACTION: []]]',
            '诊断正文。\n[[ACTION: {"recommended_mode":"unknown_mode","positive_instruction":"改清晰"}]]',
            '诊断正文。\n[[ACTION: {"recommended_mode":"revise","positive_instruction":"   "}]]',
            '诊断正文。\n[[ACTION: {"recommended_mode":"revise","positive_instruction":"改字","storyboard_rewrite_instruction":123}]]',
            '诊断正文。\n[[ACTION: {"recommended_mode":"revise","positive_instruction":"被截断了',
        ]
        for raw in bad_replies:
            clean_bad, parsed_bad = prompts.extract_stream_action(raw)
            self.assertIsNone(parsed_bad, f'Expected None for: {raw}')
            self.assertEqual(clean_bad, '诊断正文。', f'Broken marker must be stripped for: {raw}')
            self.assertNotIn('[[ACTION:', clean_bad)

    def test_discussion_focus_pacing_and_extract_research_notes(self):
        spec = _sample_storyboard()

        # 1. Auto mode (no storyboard): incremental pacing, no upfront storyboard dump, ask before search, skip topic if clear
        p_auto = prompts.discussion_prompt('', [], '最近想画一篇和 Agent 相关的漫画，但还没想好讲啥', need_title=True)
        self.assertIn('一次只推进一小步', p_auto)
        self.assertIn('2～3 个简短具体的候选方向', p_auto)
        self.assertIn('严禁提前展开完整机制拆解、角色设定、分页方案、逐格分镜', p_auto)
        self.assertIn('先简短问一句“要不要我帮你查一下 XX 方面的资料？”', p_auto)
        self.assertIn('不要机械回头硬走定题步骤', p_auto)
        self.assertIn('前期聊选题或查资料时切勿提前问', p_auto)
        self.assertIn('[[RESEARCH_NOTES:', p_auto)
        self.assertIn('仍在发散选题或不确定时请不要附此标记', p_auto)

        # 2. Topic focus: strictly narrows topic, omits art-style/header confirmation and publication hints
        p_topic = prompts.discussion_prompt('', [], '帮我理理选题角度', storyboard=spec, discussion_focus='topic')
        self.assertIn('本轮讨论重点：聊选题', p_topic)
        self.assertIn('绝不替作者强行定题', p_topic)
        self.assertNotIn('漫画画风（未指定时可提议清晰墨线的手绘叙事漫画）', p_topic)
        self.assertNotIn('发布观点碰撞', p_topic)

        # 3. Research focus: prioritizes web search & concise facts, strong research-notes prompt, omits storyboard/header prompts
        p_res = prompts.discussion_prompt('', [], '帮我核实 TCP 三次握手的 RFC 出处和真实案例', storyboard=spec, discussion_focus='research')
        self.assertIn('本轮讨论重点：查资料与核实事实', p_res)
        self.assertIn('优先使用联网检索查证准确事实', p_res)
        self.assertIn('[[RESEARCH_NOTES:', p_res)
        self.assertNotIn('漫画画风（未指定时可提议清晰墨线的手绘叙事漫画）', p_res)
        self.assertNotIn('发布观点碰撞', p_res)

        # 4. Structure focus: explores metaphor/examples/pacing and keeps pre-storyboard confirmation hint
        p_struct = prompts.discussion_prompt('已有素材', [], '选题定了，聊聊怎么讲更顺', discussion_focus='structure')
        self.assertIn('本轮讨论重点：聊表达与结构', p_struct)
        self.assertIn('漫画画风（未指定时可提议清晰墨线的手绘叙事漫画）', p_struct)
        self.assertIn('直接点击下方「生成分镜」按钮', p_struct)

        # 5. Attached-page & publication modes never leak research-notes or topic-focus blocks
        att = {'page_key': 'p1', 'display_mark': '1/4', 'page_spec': spec['pages'][0]}
        p_att = prompts.discussion_prompt('素材', [], '看图', storyboard=spec, attached_page=att, discussion_focus='research')
        self.assertNotIn('[[RESEARCH_NOTES:', p_att)
        self.assertNotIn('本轮讨论重点：查资料', p_att)
        p_pub = prompts.discussion_prompt('素材', [], '聊发布方向', storyboard=spec, publication_context={'mode': 'discuss'}, discussion_focus='topic')
        self.assertNotIn('[[RESEARCH_NOTES:', p_pub)
        self.assertNotIn('本轮讨论重点：聊选题', p_pub)

        # 6. extract_stream_research_notes + extract_stream_title in BOTH orders and BOTH call orders
        notes_json = '{"title":"TCP 握手出处","notes":"- RFC 9293 定义了三次握手\\n- 延迟 SYN 可能导致半开连接"}'
        for combined in (
            f'整理好了核心资料。\n[[TITLE: TCP 三次握手]]\n[[RESEARCH_NOTES: {notes_json}]]\n',
            f'整理好了核心资料。\n[[RESEARCH_NOTES: {notes_json}]]\n[[TITLE: TCP 三次握手]]\n',
        ):
            t1, rn1 = prompts.extract_stream_research_notes(combined)
            t2, title1 = prompts.extract_stream_title(t1)
            self.assertEqual(t2, '整理好了核心资料。')
            self.assertEqual(title1, 'TCP 三次握手')
            self.assertEqual(rn1, {
                'title': 'TCP 握手出处',
                'notes': '- RFC 9293 定义了三次握手\n- 延迟 SYN 可能导致半开连接',
            })

            s1, title2 = prompts.extract_stream_title(combined)
            s2, rn2 = prompts.extract_stream_research_notes(s1)
            self.assertEqual(s2, '整理好了核心资料。')
            self.assertEqual(title2, 'TCP 三次握手')
            self.assertEqual(rn2, rn1)

        # Optional title + middle-of-text mention untouched + fail-closed on broken markers
        c_notitle, rn_notitle = prompts.extract_stream_research_notes('要点如下。\n[[RESEARCH_NOTES: {"notes":"- 事实 A"}]]')
        self.assertEqual(c_notitle, '要点如下。')
        self.assertEqual(rn_notitle, {'title': '', 'notes': '- 事实 A'})

        mid_text = '示例格式 [[RESEARCH_NOTES: {"notes":"不会误删"}]]\n\n后面还有正常讨论段落。'
        self.assertEqual(prompts.extract_stream_research_notes(mid_text), (mid_text, None))

        for bad in (
            '正文。\n[[RESEARCH_NOTES: {bad json}]]',
            '正文。\n[[RESEARCH_NOTES: {"title":"只有标题","notes":"   "}]]',
            '正文。\n[[RESEARCH_NOTES: {"title":123,"notes":"要点"}]]',
            '正文。\n[[RESEARCH_NOTES: {"title":"截断","notes":"未闭合',
        ):
            clean_b, parsed_b = prompts.extract_stream_research_notes(bad)
            self.assertIsNone(parsed_b, f'Expected None for: {bad}')
            self.assertEqual(clean_b, '正文。')
            self.assertNotIn('[[RESEARCH_NOTES:', clean_b)

    def test_openapi_panel5_code_run_and_cjk_ascii_bubble_wrap_denoising(self):
        spec = models.validate_storyboard({
            'title': 'OpenAPI：让机器读懂接口',
            'title_display': 'none',
            'subtitle_display': 'none',
            'pages': [{
                'page_key': 'p5',
                'role': 'main',
                'title': '',
                'subtitle': '',
                'panels': [
                    {
                        'scene': '电脑屏幕显示响应与监视 JSON 结果。',
                        'interface_label': '响应与监视',
                        'screen_text': '[\n  {\n    "nickname": "白袜",\n    "photo": "baiwa.jpg"\n  }\n]\n\npet.name = undefined',
                        'dialogue': [
                            {'speaker': '小美', 'text': '我读的是 species。'},
                            {'speaker': '阿杰', 'text': '你先别写 OpenAPI 了。'},
                            {'speaker': '阿杰', 'text': '先看 JSON 键名吧。'},
                            {'speaker': '小美', 'text': '这里应该叫 helloworld。'},
                        ],
                    },
                ],
            }],
        })
        reqs = models.extract_page_text_requirements(spec, 'p5')
        # 1. Split across JSON + blank line + assignment + CJK/ASCII wrapped bubbles -> pass, zero auto-repair
        def _b(idx: int, text: str, region: str, panel: int, oid: str = '') -> dict:
            return {'id': f'b{idx}', 'text': text, 'order': idx, 'readable': 'readable', 'speaker': '', 'object_id': oid or f'obj-{idx}', 'panel': panel, 'region': region}

        blocks_ok = [
            _b(0, '1/1', 'page_mark', 0),
            _b(1, '响应与监视', 'interface', 1),
            _b(2, '[\n  {\n    "nickname": "白袜",\n    "photo": "baiwa.jpg"\n  }\n]', 'screen', 1, 'screen-1'),
            _b(3, 'pet.name = undefined', 'screen', 1, 'screen-1'),
            _b(4, '我读的是\nspecies。', 'dialogue', 1),
            _b(5, '你先别写\nOpenAPI 了。', 'dialogue', 1),
            _b(6, '先看 JSON\n键名吧。', 'dialogue', 1),
            _b(7, '这里应该叫\nhelloworld。', 'dialogue', 1),
        ]
        rep_ok = text_check.compare_page_text(reqs, blocks_ok)
        self.assertEqual(rep_ok['decision'], 'pass', rep_ok['issues'])
        self.assertEqual(text_check.auto_repair_issues(rep_ok), [])

        # 2. Indentation mismatch in code stays strict -> differ
        blocks_indent = [
            {**b, 'text': b['text'].replace('    "nickname"', '  "nickname"')} if b['region'] == 'screen' else b
            for b in blocks_ok
        ]
        rep_indent = text_check.compare_page_text(reqs, blocks_indent)
        self.assertEqual(rep_indent['decision'], 'differ')

        # 3. Real ASCII space error (helloworld -> hello world) stays differ
        blocks_space = [
            {**b, 'text': '这里应该叫\nhello world。'} if 'helloworld' in b['text'] else b
            for b in blocks_ok
        ]
        rep_space = text_check.compare_page_text(reqs, blocks_space)
        self.assertEqual(rep_space['decision'], 'differ')

    def test_craft_rules_validation_resolution_prompt_injection_and_rule_suggestion(self):
        from comic_workbench import models

        # 1. validate_craft_rules & resolve_craft_rules
        defaults = models.default_craft_rules()
        self.assertEqual(len(defaults), 3)
        custom = models.validate_craft_rules(
            [*defaults, {'id': 'custom_1', 'title': '自定义分镜规则', 'scope': 'storyboard_draw', 'enabled': True, 'builtin': False, 'source': 'manual', 'content': '每格只表达一个核心动作。'}],
            max_items=models.MAX_GLOBAL_CRAFT_RULES,
            allow_builtin=True,
        )
        proj_settings = {
            'disabled_rule_ids': ['builtin_desk_ergonomics_ots'],
            'craft_rules': [
                {'id': 'proj_rev_1', 'title': '系列复核重点', 'scope': 'review', 'enabled': True, 'builtin': False, 'source': 'distilled', 'content': '检查猫耳朵配色一致。'},
            ],
        }
        draw_rules = models.resolve_craft_rules(custom, proj_settings, stage='storyboard_draw')
        draw_ids = {r['id'] for r in draw_rules}
        self.assertIn('builtin_panel_density_aspect', draw_ids)
        self.assertIn('custom_1', draw_ids)
        self.assertNotIn('builtin_desk_ergonomics_ots', draw_ids)
        self.assertNotIn('proj_rev_1', draw_ids)

        rev_rules = models.resolve_craft_rules(custom, proj_settings, stage='review')
        rev_ids = {r['id'] for r in rev_rules}
        self.assertIn('proj_rev_1', rev_ids)
        self.assertNotIn('custom_1', rev_ids)
        self.assertNotIn('builtin_desk_ergonomics_ots', rev_ids)

        with self.assertRaises(ValueError):
            models.validate_craft_rules([{'title': '坏 scope', 'scope': 'invalid', 'content': '内容'}], max_items=5, allow_builtin=False)

        # 2. craft_rules injected across storyboard / rewrite / draw / review prompts + parity
        spec = _sample_storyboard()
        sb_p = prompts.storyboard_prompt('素材', [], '说明', current_storyboard=spec, craft_rules=draw_rules)
        self.assertIn('自定义分镜规则', sb_p)
        self.assertIn('共性问题跨页同步更新要求', sb_p)
        rw_p = prompts.page_rewrite_prompt(spec, 'p1', '改写', craft_rules=draw_rules)
        self.assertIn('自定义分镜规则', rw_p)
        dr_p = prompts.full_page_draw_prompt(spec, 'p1', craft_rules=draw_rules)
        self.assertIn('自定义分镜规则', dr_p)
        vr_p = prompts.visual_review_prompt(spec, 'p1', craft_rules=rev_rules)
        self.assertIn('系列复核重点', vr_p)
        wr_p = prompts.work_finished_review_prompt(spec, [{'page_key': 'p1', 'display_mark': '1/2', 'title': '', 'purpose': '', 'adopted': True, 'stale': False}], [], [], craft_rules=rev_rules)
        self.assertIn('系列复核重点', wr_p)
        for dim in ('meaning', 'reference', 'composition', 'intent'):
            self.assertEqual(prompts._REVIEW_DIMENSIONS[dim], text_check.REVIEW_CRITERIA[dim])
        self.assertIn('空间拼接错位', text_check.REVIEW_CRITERIA['composition'])
        self.assertIn('严重拉伸变形', text_check.REVIEW_CRITERIA['composition'])

        # 3. extract_stream_rule_suggestion standalone, coexisting with TITLE & ACTION, mid-text untouched, malformed fail-closed
        rs_json = '{"title":"避免反手抓椅背","content":"单格只写静态定格姿势。","scope":"all"}'
        act_json = '{"recommended_mode":"rewrite_and_redraw","positive_instruction":"正面向屏幕"}'
        combined = f'诊断完毕。\n[[TITLE: 工位修复]]\n[[ACTION: {act_json}]]\n[[RULE_SUGGESTION: {rs_json}]]\n'
        c1, rs1 = prompts.extract_stream_rule_suggestion(combined)
        c2, act1 = prompts.extract_stream_action(c1)
        c3, title1 = prompts.extract_stream_title(c2)
        self.assertEqual(c3, '诊断完毕。')
        self.assertEqual(title1, '工位修复')
        self.assertEqual(act1['recommended_mode'], 'rewrite_and_redraw')
        self.assertEqual(rs1, {'title': '避免反手抓椅背', 'content': '单格只写静态定格姿势。', 'scope': 'all'})

        mid = '示例 [[RULE_SUGGESTION: {"title":"保留","content":"保留","scope":"all"}]]\n\n后续正文。'
        self.assertEqual(prompts.extract_stream_rule_suggestion(mid), (mid, None))

        for bad in (
            '正文。\n[[RULE_SUGGESTION: {bad json}]]',
            '正文。\n[[RULE_SUGGESTION: {"title":"缺内容","content":"   ","scope":"all"}]]',
            '正文。\n[[RULE_SUGGESTION: {"title":"截断","content":"未闭合',
        ):
            clean_b, parsed_b = prompts.extract_stream_rule_suggestion(bad)
            self.assertIsNone(parsed_b)
            self.assertEqual(clean_b, '正文。')
            self.assertNotIn('[[RULE_SUGGESTION:', clean_b)
        clean_s, parsed_s = prompts.extract_stream_rule_suggestion('正文。\n[[RULE_SUGGESTION: {"title":"未知scope回落","content":"内容","scope":"nope"}]]')
        self.assertEqual(clean_s, '正文。')
        self.assertEqual(parsed_s, {'title': '未知scope回落', 'scope': 'storyboard_review', 'content': '内容'})

    def test_one_contract_split_controls_and_explanatory_screen_punct_denoise(self):
        spec = models.validate_storyboard({
            'title': 'OpenAPI 工具生态',
            'title_display': 'none',
            'subtitle_display': 'none',
            'pages': [{
                'page_key': 'p7',
                'role': 'main',
                'panels': [
                    {
                        'scene': '白板参数说明。',
                        'screen_text': 'GET /pets?species=cat\n\nspecies：可选，字符串',
                        'dialogue': [],
                    },
                    {
                        'scene': 'Swagger UI 操作栏。',
                        'screen_text': 'GET /pets\nParameters\nspecies\nstring (query)\ncat\nExecute',
                        'dialogue': [],
                    },
                    {
                        'scene': '前端编辑器与悬浮提示。',
                        'screen_text': 'api.listPets({ species: "cat" })\n\nspecies?: string',
                        'dialogue': [],
                    },
                    {
                        'scene': '接口响应校验工具。',
                        'screen_text': 'GET /pets?species=cat\n200 OK\n\n[\n  {\n    "nickname": "白袜",\n    "photo": "baiwa.jpg"\n  }\n]\n\n响应校验失败\n第 1 项缺少必填字段 name',
                        'dialogue': [],
                    },
                ],
            }],
        })
        reqs = models.extract_page_text_requirements(spec, 'p7')

        def _b(idx: int, text: str, region: str, panel: int, oid: str) -> dict:
            return {'id': f'b{idx}', 'text': text, 'order': idx, 'readable': 'readable', 'speaker': '', 'object_id': oid, 'panel': panel, 'region': region}

        blocks = [
            _b(0, '1/1', 'page_mark', 0, 'pm'),
            _b(1, 'GET /pets?species=cat', 'screen', 1, 'wb'),
            _b(2, 'species: 可选，字符串', 'screen', 1, 'wb'),
            _b(3, 'GET', 'interface', 2, 'method_1'),
            _b(4, '/pets', 'interface', 2, 'endpoint_1'),
            _b(5, 'Parameters', 'interface', 2, 'param_hdr'),
            _b(6, 'species\nstring (query)', 'interface', 2, 'param_1'),
            _b(7, 'cat', 'interface', 2, 'input_1'),
            _b(8, 'Execute', 'interface', 2, 'btn_1'),
            _b(9, 'api.listPets({ species: "cat" })', 'screen', 3, 'code_1'),
            _b(10, 'species?: string', 'interface', 3, 'tooltip_1'),
            _b(11, 'GET /pets?species=cat\n200 OK', 'screen', 4, 'screen_4'),
            _b(12, '[\n  {\n    "nickname": "白袜",\n    "photo": "baiwa.jpg"\n  }\n]', 'screen', 4, 'screen_4'),
            _b(13, '响应校验失败\n第 1 项缺少必填字段 name', 'interface', 4, 'error_1'),
        ]
        res = text_check.compare_page_text(reqs, blocks)
        self.assertEqual(res['decision'], 'uncertain', res['issues'])
        self.assertEqual(len(res['issues']), 1, res['issues'])
        self.assertEqual(res['issues'][0]['severity'], 'minor')
        self.assertEqual(res['issues'][0]['expected'], 'species：可选，字符串')
        self.assertEqual(text_check.auto_repair_issues(res), [])

        # Code JSON colon mismatch stays major & triggers auto-repair
        json_spec = models.validate_storyboard({
            'title': '代码冒号严格校验',
            'title_display': 'none',
            'subtitle_display': 'none',
            'pages': [{'page_key': 'p1', 'role': 'main', 'panels': [{'scene': 's', 'screen_text': '{"name": "白袜"}'}]}],
        })
        json_reqs = models.extract_page_text_requirements(json_spec, 'p1')
        json_obs = [
            _b(0, '1/1', 'page_mark', 0, 'pm'),
            _b(1, '{"name"："白袜"}', 'screen', 1, 'code_1'),
        ]
        json_res = text_check.compare_page_text(json_reqs, json_obs)
        self.assertEqual(json_res['decision'], 'differ')
        self.assertEqual(len(text_check.auto_repair_issues(json_res)), 1)

        # Prompt slimming: default storyboard_review rules NOT injected into full_page_draw_prompt
        sb_p = prompts.storyboard_prompt('素材', [], '说明')
        self.assertIn('120～250 字', sb_p)
        img_rules = models.resolve_craft_rules(models.default_craft_rules(), stage='image')
        self.assertEqual(img_rules, [])
        draw_p = prompts.full_page_draw_prompt(spec, 'p7', craft_rules=img_rules)
        self.assertNotIn('额外绘图硬约束', draw_p)

    def test_module_import_boundaries_are_pure(self):
        forbidden = {'os', 'pathlib', 'sqlite3', 'subprocess', 'urllib', 'http', 'creative', 'assessment', 'production', 'execution', 'contracts', 'store'}
        for rel, allowed_local in (('text_check.py', {'backend', 'models'}), ('prompts.py', {'models'})):
            tree = ast.parse((PACKAGE / 'comic_workbench' / rel).read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name.split('.')[0], forbidden)
                elif isinstance(node, ast.ImportFrom):
                    mod = (node.module or '').split('.')[0]
                    self.assertNotIn(mod, forbidden)
                    if node.level > 0:
                        self.assertIn(mod, allowed_local, f'{rel} imported disallowed local module: {mod}')


if __name__ == '__main__':
    unittest.main(verbosity=2)
