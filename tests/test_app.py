import unittest
from pathlib import Path

from streamlit.testing.v1 import AppTest

from evaluation import NORMALIZED, REJECTED


APP_PATH = Path(__file__).resolve().parents[1] / "app.py"


class AppTests(unittest.TestCase):
    def test_selected_rule_survives_switching_to_an_empty_upload(self):
        app = AppTest.from_file(str(APP_PATH)).run()
        self.assertFalse(app.exception)
        self.assertEqual(app.metric[1].value, "50.0%")
        app.radio(key="rule").set_value(NORMALIZED).run()
        self.assertEqual(app.metric[1].value, "56.2%")
        app.sidebar.button(key="nav_pair").click().run()
        self.assertEqual(app.radio(key="rule").value, NORMALIZED)
        self.assertFalse(app.metric)
        self.assertEqual(len(app.main.get("file_uploader")), 2)
        self.assertFalse(app.sidebar.get("file_uploader"))
        app.sidebar.button(key="nav_file").click().run()
        self.assertEqual(len(app.main.get("file_uploader")), 1)
        self.assertFalse(app.sidebar.get("file_uploader"))
        app.sidebar.button(key="nav_camera").click().run()
        self.assertFalse(app.sidebar.radio)
        app.sidebar.button(key="nav_demo").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.metric[1].value, "56.2%")
        self.assertEqual(len(app.metric), 4)

    def test_review_form_saves_verdict_category_and_note_together(self):
        app = AppTest.from_file(str(APP_PATH)).run()
        verdict = next(radio for radio in app.radio if radio.label == "人工语义判断")
        category = next(select for select in app.selectbox if select.label == "Badcase 主因")
        verdict.set_value(REJECTED)
        category.set_value("格式约束")
        app.text_input[0].set_value("参考答案遗漏格式约束")
        next(button for button in app.button if button.label == "保存标注").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(
            app.session_state["reviews"][("演示模型 A", "HW-01")],
            (REJECTED, "格式约束", "参考答案遗漏格式约束"),
        )
        self.assertEqual(app.metric[1].value, "50.0%")


if __name__ == "__main__":
    unittest.main()
