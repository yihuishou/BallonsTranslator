"""Multi-proofreading workflow: config compatibility and candidate merging.

The stage itself needs a model, so these tests stay model-free: they pin the
config contract, slot normalization, and the write-back/comparison rules.
"""

import os
import tempfile
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from ballontranslator.utils.config import (
    ModuleConfig,
    ProgramConfig,
    RunStatus,
    json_dump_program_config,
)
from qtpy.QtWidgets import QApplication

from ballontranslator.ui.multi_extract_review_dialog import MultiExtractReviewDialog
from ballontranslator.utils.multi_extract import resolve
from ballontranslator.utils.multi_proofread import (
    dump_mismatches,
    load_translation_dump,
    merge_proofread_variants,
)
from ballontranslator.utils.textblock import TextBlock
from ballontranslator.modules import text_correction


DUMP = """### 001.png
1. 今天天气不错
2. 我们一起去看电影

### 002.png
1. 他回来了
"""


class ProofreadStageConfigTests(unittest.TestCase):

    def test_legacy_switch_does_not_extend_the_pipeline_finish_code(self):
        config = ModuleConfig()
        config.enable_proofread = True
        config.update_finish_code()

        self.assertEqual(config.finish_code, RunStatus.FIN_ALL & ~RunStatus.FIN_PROOFREAD)
        self.assertFalse(config.all_stages_disabled())

    def test_legacy_switch_alone_does_not_keep_the_pipeline_busy(self):
        config = ModuleConfig()
        for index in (0, 1, 2, 3):
            config.set_stage_enabled(index, False)
        config.enable_proofread = True

        self.assertTrue(config.all_stages_disabled())
        self.assertEqual(config.finish_code, 0)

    def test_legacy_finished_pages_still_count_as_finished(self):
        self.assertEqual(RunStatus.FIN_ALL, 31)
        self.assertEqual(RunStatus.FIN_ALL & 15, 15)


class MultiProofreadSlotTests(unittest.TestCase):

    def test_defaults_are_three_slots_with_one_default_translation(self):
        slots = ModuleConfig().normalized_multi_proofread_slots()

        self.assertEqual(len(slots), 3)
        self.assertEqual(
            [slot['enabled'] for slot in slots], [True, False, False]
        )
        self.assertTrue(all(slot['name'] == '' and slot['path'] == '' for slot in slots))

    def test_bad_entries_are_sanitized_without_dropping_good_ones(self):
        config = ModuleConfig()
        config.multi_proofread_slots = [
            {'enabled': True, 'name': 'mine', 'path': 'a.txt'},
            None,
            {'enabled': 1, 'name': None, 'path': 3},
        ]

        slots = config.normalized_multi_proofread_slots()

        self.assertEqual(slots[0], {'enabled': True, 'name': 'mine', 'path': 'a.txt'})
        self.assertEqual(slots[1], {'enabled': False, 'name': '', 'path': ''})
        self.assertEqual(slots[2], {'enabled': True, 'name': '', 'path': ''})

    def test_slots_survive_a_config_round_trip(self):
        config = ProgramConfig()
        config.module.multi_proofread_slots = [
            {'enabled': True, 'name': '默认翻译', 'path': 'translations/a.txt'}
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'config.json')
            with open(path, 'w', encoding='utf8') as f:
                f.write(json_dump_program_config(config))
            loaded = ProgramConfig.load(path)

        self.assertEqual(
            loaded.module.normalized_multi_proofread_slots()[0]['name'],
            '默认翻译',
        )


class MultiProofreadMergeTests(unittest.TestCase):

    def test_dump_is_parsed_by_page_and_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'translation.txt')
            with open(path, 'w', encoding='utf8') as f:
                f.write(DUMP)
            texts = load_translation_dump(path)

        self.assertEqual(list(texts), ['001.png', '002.png'])
        self.assertEqual(texts['001.png'], ['今天天气不错', '我们一起去看电影'])

    def test_dump_mismatches_are_reported_per_slot(self):
        problems = dump_mismatches(
            {'001.png': [TextBlock(), TextBlock()], '002.png': [TextBlock()]},
            {'001.png': ['one'], '003.png': ['two']},
        )

        self.assertTrue(any('missing: 002.png' in item for item in problems))
        self.assertTrue(any('unexpected: 003.png' in item for item in problems))
        self.assertTrue(any('block count differs: 001.png' in item for item in problems))

    def test_default_translation_wins_and_differences_are_marked(self):
        first, second = TextBlock(), TextBlock()
        variants = [
            {'name': '默认翻译', 'texts': {'p': ['今天天气不错', '一起去看电影']}},
            {'name': '翻译①', 'texts': {'p': ['今天天气很好', '一起去看电影']}},
        ]

        marked = merge_proofread_variants({'p': [first, second]}, variants)

        self.assertEqual(marked, 1)
        self.assertEqual(first.proofread, '今天天气不错')
        self.assertEqual(first.multi_proofread['chosen'], 0)
        self.assertEqual(first.multi_proofread['names'], ['默认翻译', '翻译①'])
        self.assertEqual(
            first.multi_proofread['candidates'],
            [{'pass': 1, 'text': ['今天天气很好']}],
        )
        self.assertEqual(second.proofread, '一起去看电影')
        self.assertEqual(second.multi_proofread, {})

    def test_agreement_and_missing_pages_leave_no_conflict(self):
        block = TextBlock()
        variants = [
            {'name': 'a', 'texts': {'p': ['same']}},
            {'name': 'b', 'texts': {'other': ['ignored']}},
        ]

        marked = merge_proofread_variants({'p': [block]}, variants)

        self.assertEqual(marked, 0)
        self.assertEqual(block.proofread, 'same')
        self.assertEqual(block.multi_proofread, {})


class MultiProofreadReviewTests(unittest.TestCase):

    def test_review_writes_into_the_proofread_column(self):
        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        block = TextBlock()
        block.proofread = '默认翻译'
        block.multi_proofread = {
            'chosen': 0,
            'support': [0, 1],
            'names': ['默认翻译', '翻译①'],
            'candidates': [{'pass': 1, 'text': ['翻译①']}],
        }
        project = type('Project', (), {'pages': {'p': [block]}})()

        def apply(_page, edited, pass_index):
            resolve(edited, pass_index, 'multi_proofread', 'proofread')

        dialog = MultiExtractReviewDialog(
            project,
            apply_callback=apply,
            payload_attr='multi_proofread',
            text_attr='proofread',
        )
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog._radio_buttons[1].text(), '翻译①')
        dialog._radio_buttons[1].setChecked(True)
        dialog.apply_current()

        self.assertEqual(block.proofread, '翻译①')
        self.assertEqual(block.multi_proofread, {})


class ProofreadModelSettingsTests(unittest.TestCase):
    """The prompt and generation settings configured in the settings panel."""

    def test_empty_prompt_falls_back_to_the_shipped_instruction(self):
        corrector = text_correction.ChineseTextCorrector(prompt='   ')

        self.assertEqual(corrector.prompt, text_correction.default_prompt())
        self.assertEqual(
            corrector._build_prompt('我跟我朋友去。'),
            text_correction.default_prompt() + '\n我跟我朋友去。',
        )

    def test_custom_prompt_is_used_verbatim(self):
        corrector = text_correction.ChineseTextCorrector(
            prompt='只输出纠正后的句子。', max_new_tokens=512
        )

        self.assertEqual(
            corrector._build_prompt('我跟我朋友去。'), '只输出纠正后的句子。\n我跟我朋友去。'
        )
        self.assertEqual(corrector.max_new_tokens, 512)

    def test_corrector_is_rebuilt_only_when_settings_change(self):
        self.addCleanup(text_correction.release_corrector)
        first = text_correction.get_corrector(model_dir='m', prompt='a')
        same = text_correction.get_corrector(model_dir='m', prompt='a')
        changed = text_correction.get_corrector(model_dir='m', prompt='b')
        retuned = text_correction.get_corrector(model_dir='m', prompt='b', max_new_tokens=256)

        self.assertIs(first, same)
        self.assertIsNot(first, changed)
        self.assertEqual(changed.prompt, 'b')
        self.assertIsNot(changed, retuned)
        self.assertEqual(retuned.max_new_tokens, 256)

    def test_settings_survive_a_config_round_trip(self):
        config = ProgramConfig()
        config.text_correction_prompt = '只输出纠正后的句子。'
        config.text_correction_max_new_tokens = 512
        config.text_correction_batch_size = 3
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'config.json')
            with open(path, 'w', encoding='utf8') as f:
                f.write(json_dump_program_config(config))
            loaded = ProgramConfig.load(path)

        self.assertEqual(loaded.text_correction_prompt, '只输出纠正后的句子。')
        self.assertEqual(loaded.text_correction_max_new_tokens, 512)
        self.assertEqual(loaded.text_correction_batch_size, 3)


if __name__ == '__main__':
    unittest.main()
