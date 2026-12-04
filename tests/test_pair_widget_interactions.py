import os
import unittest
from types import MethodType, SimpleNamespace


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qtpy.QtWidgets import QApplication

from ballontranslator.ui.canvas import Canvas
from ballontranslator.ui.text_engine.editing.manager import SceneTextManager
from ballontranslator.ui.text_engine.editing.widgets import (
    TextEditListScrollArea,
    TransPairWidget,
)
from ballontranslator.ui.text_engine.item import TextBlkItem
from ballontranslator.utils.textblock import TextBlock


class _ManagerHarness:
    pass


class PairWidgetInteractionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.canvas = Canvas()
        self.canvas.editor_index = 1
        self.edit_list = TextEditListScrollArea()
        self.edit_list.pairwidget_list = []
        self.items = []
        self.pairs = []
        for idx in range(4):
            block = TextBlock(
                [idx * 120, 0, idx * 120 + 100, 60],
                _bounding_rect=[idx * 120, 0, 100, 60],
                translation=f"item {idx}",
            )
            item = TextBlkItem(block, idx)
            item.setParentItem(self.canvas.textLayer)
            pair = TransPairWidget(idx, False)
            self.items.append(item)
            self.pairs.append(pair)
            self.edit_list.pairwidget_list.append(pair)
            self.edit_list.addPairWidget(pair)

        self.panel_updates = []
        formatpanel = SimpleNamespace(
            set_textblk_item=lambda *args, **kwargs: self.panel_updates.append(
                (args, kwargs)
            ),
            cancel_text_transform_edits_for_scene_change=lambda: None,
            text_transform_session=SimpleNamespace(
                _sync_transform_controller=lambda: None,
            ),
        )
        self.manager = _ManagerHarness()
        self.manager.app = self.app
        self.manager.canvas = self.canvas
        self.manager.textEditList = self.edit_list
        self.manager.textblk_item_list = self.items
        self.manager.pairwidget_list = self.pairs
        self.manager.txtblkShapeControl = self.canvas.txtblkShapeControl
        self.manager.formatpanel = formatpanel
        self.manager._text_move_snapshot = {}
        self.manager.hovering_transwidget = None
        for name in (
            "_update_selection_panels",
            "clearSceneTextitems",
            "editingTextItem",
            "is_editting",
            "on_incanvas_selection_changed",
            "onTextBlkItemEndEdit",
            "on_transwidget_focus_in",
            "on_transwidget_selection_changed",
        ):
            setattr(
                self.manager,
                name,
                MethodType(getattr(SceneTextManager, name), self.manager),
            )

        self.canvas.incanvas_selection_changed.connect(
            self.manager.on_incanvas_selection_changed
        )
        self.edit_list.selection_changed.connect(
            self.manager.on_transwidget_selection_changed
        )
        for item, pair in zip(self.items, self.pairs):
            item.end_edit.connect(self.manager.onTextBlkItemEndEdit)
            pair.e_source.focus_in.connect(self.manager.on_transwidget_focus_in)
            pair.e_trans.focus_in.connect(self.manager.on_transwidget_focus_in)

    def tearDown(self) -> None:
        self.canvas.block_selection_signal = True
        for item in self.items:
            item.geometry_controller.release_render_resources()
            if item.scene() is self.canvas:
                self.canvas.removeItem(item)
        self.edit_list.deleteLater()
        self.canvas.gv.close()
        self.app.processEvents()

    def test_shift_selection_keeps_drag_anchor_and_reorders_selected_pairs(self) -> None:
        self.edit_list.on_widget_checkstate_changed(
            self.pairs[1], shift_pressed=False, ctrl_pressed=False
        )
        self.assertIs(self.edit_list.sel_anchor_widget, self.pairs[1])
        self.assertEqual(
            [item.idx for item in self.canvas.selected_text_items()], [1]
        )

        # A redundant canvas sync must not discard the user's range/drag anchor.
        self.edit_list.set_selected_list([1])
        self.assertIs(self.edit_list.sel_anchor_widget, self.pairs[1])
        self.edit_list.on_widget_checkstate_changed(
            self.pairs[3], shift_pressed=True, ctrl_pressed=False
        )
        self.assertEqual(
            [pair.idx for pair in self.edit_list.checked_list], [1, 2, 3]
        )
        self.assertIs(self.edit_list.sel_anchor_widget, self.pairs[1])
        self.assertIs(
            self.panel_updates[-1][1]['primary_item'], self.items[1]
        )

        rearrangements = []
        self.edit_list.rearrange_blks.connect(rearrangements.append)
        self.edit_list.drag_to_pos = 0
        self.edit_list.on_pw_dropped()
        self.assertEqual(rearrangements, [([1, 2, 3, 0], [0, 1, 2, 3])])

    def test_selecting_other_pair_ends_edit_and_replaces_canvas_selection(self) -> None:
        self.edit_list.set_selected_list([0])
        self.items[0].setSelected(True)
        self.canvas.txtblkShapeControl.setBlkItem(self.items[0])
        self.canvas.editing_textblkitem = self.items[0]
        self.items[0].startEdit()
        self.canvas.txtblkShapeControl.startEditing()

        self.edit_list.on_widget_checkstate_changed(
            self.pairs[1], shift_pressed=False, ctrl_pressed=False
        )

        self.assertFalse(self.items[0].isEditing())
        self.assertIsNone(self.canvas.editing_textblkitem)
        self.assertEqual(
            [item.idx for item in self.canvas.selected_text_items()], [1]
        )
        self.assertEqual(
            [pair.idx for pair in self.edit_list.checked_list], [1]
        )

    def test_canvas_primary_anchor_self_heals_and_clears_with_scene(self) -> None:
        self.canvas.set_primary_selected_text_item(self.items[1])
        self.assertIs(
            self.canvas.primary_selected_text_item([self.items[0]]),
            self.items[0],
        )
        self.assertIs(
            self.canvas._primary_selected_text_item, self.items[0]
        )

        self.canvas.set_primary_selected_text_item(self.items[2])
        self.manager.clearSceneTextitems()

        self.assertIsNone(self.canvas._primary_selected_text_item)
        self.assertIsNone(self.canvas.primary_selected_text_item([]))


    def test_proofread_variant_preview_shows_two_bordered_slots(self) -> None:
        pair = self.pairs[0]
        payload = {
            'candidates': [
                {'pass': 0, 'text': ['默认译文']},
                {'pass': 1, 'text': ['蓝色译文']},
                {'pass': 2, 'text': ['粉色译文']},
            ],
            'names': ['默认翻译', '翻译①', '翻译②'],
        }

        pair.set_proofread_text('默认译文', payload)

        self.assertEqual(
            [(slot, text) for slot, text in pair.e_proof_variants._rows],
            [(1, '蓝色译文'), (2, '粉色译文')],
        )
        self.assertFalse(pair.e_proof_variants.isHidden())
        self.assertTrue(pair.e_proofread.isHidden())
        slot1 = pair.e_proof_variants._slots[1]
        slot2 = pair.e_proof_variants._slots[2]
        self.assertFalse(slot1.isHidden())
        self.assertFalse(slot2.isHidden())
        self.assertEqual(slot1.toPlainText(), '蓝色译文')
        self.assertEqual(slot2.toPlainText(), '粉色译文')
        self.assertEqual(slot1.objectName(), 'ProofVariantSlot1')
        self.assertEqual(slot2.objectName(), 'ProofVariantSlot2')

        pair.set_proofread_text('复核后的译文', {})

        self.assertTrue(pair.e_proof_variants.isHidden())
        self.assertFalse(pair.e_proofread.isHidden())
        self.assertEqual(pair.e_proofread.toPlainText(), '复核后的译文')

    def test_proofread_variant_slots_follow_textarea_fold(self) -> None:
        from qtpy.QtWidgets import QTextEdit

        payload = {
            'candidates': [
                {'pass': 1, 'text': ['第一行译文']},
                {'pass': 2, 'text': ['第二行译文']},
            ],
        }
        for pair in self.pairs:
            pair.set_proofread_text('默认译文', payload)
        slots = [pair.e_proof_variants._slots[1] for pair in self.pairs]

        self.edit_list.setFoldTextarea(True)
        for slot in slots:
            self.assertEqual(
                slot.lineWrapMode(), QTextEdit.LineWrapMode.NoWrap
            )
            # 短文本也应与原文/译文框一致：折叠时最小高度 35px
            self.assertEqual(slot.min_height, 35)
            self.assertEqual(slot.height(), 35)
        self.edit_list.setFoldTextarea(False)
        for slot in slots:
            self.assertEqual(
                slot.lineWrapMode(), QTextEdit.LineWrapMode.WidgetWidth
            )
            # 展开时最小高度 45px，即使文字没有超过一行也变化
            self.assertEqual(slot.min_height, 45)
            self.assertEqual(slot.height(), 45)

    def test_proofread_variant_slots_honor_initial_fold(self) -> None:
        from qtpy.QtWidgets import QTextEdit

        folded = TransPairWidget(99, True)
        self.addCleanup(folded.deleteLater)
        self.assertEqual(
            folded.e_proof_variants._slots[1].lineWrapMode(),
            QTextEdit.LineWrapMode.NoWrap,
        )
        self.assertEqual(folded.e_proof_variants._slots[1].min_height, 35)

    def test_proofread_variant_slots_use_theme_stylesheet(self) -> None:
        import os
        from ballontranslator.utils import shared

        with open(shared.STYLESHEET_PATH, 'r', encoding='utf-8') as f:
            css = f.read()

        self.assertIn('ProofVariantEdit {', css)
        self.assertIn('background-color: @emptyContentBackgroundColor;', css.split('ProofVariantEdit {')[1])
        self.assertIn(
            'ProofVariantEdit#ProofVariantSlot1 {\n    border-left: 2px solid rgb(30, 147, 229);',
            css,
        )
        self.assertIn(
            'ProofVariantEdit#ProofVariantSlot2 {\n    border-left: 2px solid rgb(233, 84, 160);',
            css,
        )

    def test_proofread_variant_preview_shows_one_slot_for_one_variant(self) -> None:
        pair = self.pairs[0]
        payload = {
            'candidates': [
                {'pass': 0, 'text': ['默认译文']},
                {'pass': 1, 'text': ['蓝色译文']},
            ],
            'names': ['默认翻译', '翻译①'],
        }

        pair.set_proofread_text('默认译文', payload)

        self.assertFalse(pair.e_proof_variants.isHidden())
        self.assertFalse(pair.e_proof_variants._slots[1].isHidden())
        self.assertTrue(pair.e_proof_variants._slots[2].isHidden())


if __name__ == "__main__":
    unittest.main()
