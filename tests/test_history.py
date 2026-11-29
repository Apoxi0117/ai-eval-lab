import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pandas as pd
from streamlit.testing.v1 import AppTest

from evaluation import ACCEPTED, EXACT, NORMALIZED, DatasetError, attach_reviews, evaluate, export_csv, load_dataset
from run_history import CHANGED, IMPROVED, MISSING, REGRESSED, UNCHANGED, UNPAIRED, RunStore, Snapshot, compare_runs


APP_PATH = Path(__file__).resolve().parents[1] / "app.py"


def snapshot(run_id, answers, *, extra_rule=None):
    plan = pd.DataFrame([
        {"id": case_id, "model": "模型", "input": f"问题{case_id}", "expected": "是", "category": "配网"}
        for case_id in answers
    ])
    if extra_rule:
        plan.loc[plan["id"].eq(extra_rule), "score_rule"] = NORMALIZED
    rows = plan.assign(actual=plan["id"].map(answers), latency_ms=15.5).dropna(subset=["actual"])
    failures = pd.DataFrame([
        {"model": "模型", "id": case_id, "status": "调用失败", "error": "HTTP 401"}
        for case_id, answer in answers.items() if answer is None
    ])
    plan["rule"] = plan.get("score_rule", pd.Series(index=plan.index, dtype=str)).fillna(EXACT)
    return Snapshot(
        run_id, "测试", {"rule": EXACT, "category_rules": {}, "models": [{"name": "模型"}]},
        plan, evaluate(rows, EXACT), failures,
    )


class HistoryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "history.sqlite3"

    def test_reopen_and_update_review_without_rewriting_snapshot(self):
        original = snapshot("baseline", {"001": "是", "002": None})
        first = RunStore(self.path)
        first.save(original, {})
        first.save(original, {})
        self.assertEqual(len(first.list_runs()), 1)
        reopened = RunStore(self.path)
        reopened.save_review("baseline", ("模型", "001"), (ACCEPTED, "", "已核对", {"步骤": "满足"}))
        loaded = first.load("baseline")
        self.assertEqual(loaded.rows.at[0, "id"], "001")
        self.assertEqual(loaded.rows.at[0, "latency_ms"], 15.5)
        self.assertEqual(loaded.failures.at[0, "status"], "调用失败")
        self.assertEqual(first.reviews("baseline")[("模型", "001")][3], {"步骤": "满足"})
        self.assertTrue(loaded.rows.at[0, "rule_pass"])

    def test_comparison_keeps_missing_and_incompatible_results_out_of_regression_counts(self):
        old = snapshot("before", {"001": "否", "002": "是", "003": "是", "004": "是", "005": "是", "006": "是"})
        new = snapshot("after", {"001": "是", "002": "否", "003": "是", "004": None, "005": "是"}, extra_rule="005")
        changes = compare_runs(old, "模型", new, "模型")
        self.assertEqual([row["change"] for row in changes],
                         [IMPROVED, REGRESSED, UNCHANGED, MISSING, CHANGED, UNPAIRED])
        self.assertEqual(changes[3]["new_result"], "调用失败")
        self.assertIsNone(changes[3]["new_answer"])
        self.assertEqual(changes[1]["old_answer"]["actual"], "是")

    def test_scene_rules_and_case_rules_use_documented_precedence(self):
        raw = ("id,input,expected,actual,category,score_rule,checkpoints\n"
               "1,控制,ON,ｏｎ,控制,exact_match,确认设备|遵守格式\n"
               "2,配网,ON,ｏｎ,配网,,\n"
               "3,安全,ON,ｏｎ,安全,,").encode()
        data = load_dataset(raw, "rubric.csv")
        result = evaluate(data, EXACT, {"控制": NORMALIZED, "配网": NORMALIZED})
        self.assertEqual(result["rule"].tolist(), [EXACT, NORMALIZED, EXACT])
        self.assertEqual(result["rule_pass"].tolist(), [False, True, False])
        reviewed = attach_reviews(result, {
            ("未命名模型", "1"): (ACCEPTED, "", "", {"确认设备": "满足", "遵守格式": "缺失"}),
        })
        self.assertEqual(json.loads(reviewed.at[0, "checkpoint_review"]), {"确认设备": "满足", "遵守格式": "缺失"})
        self.assertIn("遵守格式", export_csv(reviewed).decode("utf-8-sig"))
        with self.assertRaisesRegex(DatasetError, "每项需唯一"):
            load_dataset(raw.replace("确认设备|遵守格式".encode(), "确认设备|确认设备".encode()), "rubric.csv")

    def test_saved_demo_review_survives_new_app_session(self):
        with patch.dict(os.environ, {"AI_EVAL_LAB_DB": str(self.path)}):
            app = AppTest.from_file(str(APP_PATH)).run()
            next(widget for widget in app.button if widget.label == "保存当前评测到历史").click().run()
            next(widget for widget in app.selectbox if widget.label == "选择样本").set_value(1).run()
            next(widget for widget in app.radio if widget.label == "人工语义判断").set_value(ACCEPTED)
            next(widget for widget in app.radio if widget.label == "要点 1").set_value("满足")
            next(widget for widget in app.radio if widget.label == "要点 2").set_value("满足")
            next(widget for widget in app.text_input if widget.label == "复核备注").set_value("两步均有说明")
            next(widget for widget in app.button if widget.label == "保存标注").click().run()
            self.assertFalse(app.exception)
            reopened = AppTest.from_file(str(APP_PATH)).run()
            reopened.sidebar.button(key="nav_history").click().run()
            next(widget for widget in reopened.selectbox if widget.label == "选择样本").set_value(1).run()
            self.assertFalse(reopened.exception)
            self.assertEqual(next(widget for widget in reopened.radio if widget.label == "要点 2").value, "满足")
            self.assertEqual(next(widget for widget in reopened.text_input if widget.label == "复核备注").value,
                             "两步均有说明")

    def test_history_comparison_in_app(self):
        store = RunStore(self.path)
        store.save(snapshot("before", {"001": "否", "002": "是", "003": "是"}), {})
        store.save(snapshot("after", {"001": "是", "002": "否", "003": None}), {})
        with patch.dict(os.environ, {"AI_EVAL_LAB_DB": str(self.path)}):
            app = AppTest.from_file(str(APP_PATH)).run()
            app.sidebar.button(key="nav_history").click().run()
            self.assertFalse(app.exception)
            metrics = {widget.label: widget.value for widget in app.metric}
            self.assertEqual(metrics["可比题数"], "2")
            self.assertEqual(metrics[IMPROVED], "1")
            self.assertEqual(metrics[REGRESSED], "1")


if __name__ == "__main__":
    unittest.main()
