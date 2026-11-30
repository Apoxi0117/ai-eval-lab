import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pandas as pd
from streamlit.testing.v1 import AppTest

from analysis_metrics import coverage, error_distribution, trend_point, usage_summary
from api_runner import CUSTOM, OPENROUTER, make_target, response_usage, run_api_batch, target_config
from evaluation import EXACT, attach_reviews, evaluate, export_csv, export_jsonl, load_dataset
from example_sets import load_example_set
from judge import attach_judgments, grade_rows, parse_judgment
from run_history import UNRESOLVED, RunStore, Snapshot, compare_runs
from test_api import local_api, questions


APP = Path(__file__).resolve().parents[1] / "app.py"


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = RunStore(Path(temp.name) / "eval.sqlite3")
        override = patch.dict(os.environ, {"AI_EVAL_LAB_DB": str(self.store.path)})
        override.start()
        self.addCleanup(override.stop)

    def test_named_bank_keeps_legacy_bank_and_supports_jsonl_roundtrip(self):
        cases = load_example_set("AI Agent 工具调用")
        rows = cases.to_dict("records")
        self.store.add_questions(rows[:1])
        name = self.store.create_question_set("Regression")
        self.assertEqual(self.store.add_questions(rows, name), 3)
        self.assertEqual(self.store.add_questions(rows, name), 0)
        loaded = pd.DataFrame(RunStore(self.store.path).list_questions(name))
        self.assertEqual(len(self.store.list_questions()), 1)
        self.assertEqual(load_dataset(export_jsonl(loaded), "out.jsonl", questions_only=True)["id"].tolist(),
                         cases["id"].tolist())
        with self.assertRaises(ValueError):
            self.store.create_question_set("regression")

    def test_native_tool_call_and_prompt_metadata_use_real_chat_compat_protocol(self):
        with local_api() as (address, calls):
            target = make_target("A", CUSTOM, "native-tool", address, "fake-key",
                                 "Only use the available tools.", "p1", "m1")
            case = load_example_set("AI Agent 工具调用").head(1)
            raw, errors = run_api_batch(case, [target], 128)
        self.assertTrue(errors.empty)
        payload = calls[0][2]
        self.assertEqual(payload["messages"][0], {"role": "system", "content": target.system_prompt})
        self.assertEqual(payload["tools"][0]["function"]["name"], "get_device_status")
        self.assertNotIn("fake-key", str(target_config(target)))
        self.assertEqual(raw.at[0, "total_tokens"], 15)
        self.assertEqual(raw.at[0, "api_native_tool_calls"], 1)
        self.assertTrue(evaluate(raw, EXACT).at[0, "rule_pass"])
        self.assertFalse(evaluate(raw.assign(api_native_tool_calls=0), EXACT).at[0, "rule_pass"])
        raw.loc[0, "actual"] = '{"name":"get_device_status","arguments":{"device_id":123}}'
        scored = attach_reviews(evaluate(raw, EXACT), {})
        self.assertEqual(scored.at[0, "rule_badcase"], "参数提取错误")
        self.assertEqual(error_distribution(scored).iloc[0]["类别"], "参数提取错误")

    def test_usage_zero_is_known_unknown_is_not_zero_and_import_is_declared(self):
        tracked = response_usage({"usage": {"total_tokens": 21, "cost": 0}}, OPENROUTER)
        unknown = response_usage({"usage": {"total_tokens": 14, "cost": 9}}, CUSTOM)
        summary = usage_summary(pd.DataFrame([tracked, unknown]), planned=3)
        self.assertEqual((summary["tokens"], summary["cost_count"], summary["reported_cost_usd"]), (35, 1, 0))
        self.assertIsNone(usage_summary(pd.DataFrame([unknown]))["reported_cost_usd"])
        raw = questions().assign(actual="参考", total_tokens=[12, None], reported_cost_usd=[None, 0.002])
        restored = load_dataset(export_csv(raw), "receipts.csv")
        self.assertTrue(usage_summary(restored)["imported"])
        self.assertEqual(usage_summary(restored)["reported_cost_usd"], 0.002)

    def test_judge_is_saved_independently_and_errors_are_not_fails(self):
        rows = evaluate(questions().head(1).assign(model="generation", actual="参考", latency_ms=5), EXACT)
        snapshot = Snapshot("run", "test", {"rule": EXACT, "category_rules": {}}, rows, rows, pd.DataFrame())
        self.store.save(snapshot, {})
        with local_api() as (address, calls):
            judgments = grade_rows(rows, make_target("J", CUSTOM, "judge-good", address, "mock-key"))
        item = judgments[("generation", "001")]
        self.assertEqual((item["verdict"], item["category"]), ("fail", "上下文错误"))
        evidence = json.loads(calls[0][2]["messages"][1]["content"])
        self.assertEqual(evidence["reference"], "参考")
        self.assertEqual(calls[0][2]["response_format"]["type"], "json_object")
        self.store.save_judgments("run", judgments)
        self.assertEqual(self.store.reviews("run"), {})
        combined = attach_judgments(attach_reviews(rows, {}), self.store.judgments("run"))
        self.assertEqual(error_distribution(combined).iloc[0]["来源"], "裁判建议")
        self.assertTrue(combined.at[0, "rule_pass"])
        with self.assertRaises(ValueError):
            parse_judgment('{"verdict": "yes"}')

    def test_pending_coverage_and_persistent_badcase(self):
        plan = questions().assign(rule=EXACT, model="same")
        raw = plan.head(1).assign(latency_ms=1, actual="错误")
        rows = evaluate(raw, EXACT)
        snapshot = Snapshot("ka", "内置演示", {"rule": EXACT}, plan, rows, pd.DataFrame())
        updated = Snapshot("kb", "内置演示", {"rule": EXACT}, plan, rows, pd.DataFrame())
        detail = coverage(plan, attach_reviews(rows, {}))
        self.assertEqual(int(detail["task_pending"].sum()), 1)
        self.assertEqual(compare_runs(snapshot, "same", updated, "same")[0]["change"], UNRESOLVED)
        metadata = {"created_at": "2026-11-30T01:00:00+08:00"}
        self.assertEqual(trend_point(snapshot, metadata, "same")["对比组"],
                         trend_point(updated, metadata, "same")["对比组"])

    def test_api_batch_can_score_four_configurations_on_the_same_question(self):
        with local_api() as (address, calls):
            targets = [make_target(slot, CUSTOM, "good", address, "") for slot in "ABCD"]
            rows, failures = run_api_batch(questions().head(1), targets, 128)
        self.assertTrue(failures.empty)
        self.assertEqual(len(calls), 4)
        self.assertEqual(rows["model"].nunique(), 4)

    def test_history_judge_ui_can_send_and_reopen_saved_annotations(self):
        rows = evaluate(questions().head(1).assign(model="generation", actual="参考", latency_ms=5), EXACT)
        self.store.save(Snapshot("run", "测试", {"rule": EXACT, "category_rules": {}},
                                 rows, rows, pd.DataFrame()), {})
        app = AppTest.from_file(str(APP), default_timeout=15).run()
        app.sidebar.button(key="nav_history").click().run()
        next(widget for widget in app.selectbox if widget.label == "裁判服务商").set_value(CUSTOM).run()
        with local_api() as (address, calls):
            next(w for w in app.text_input if w.label == "模型 裁判 的 API 地址").set_value(address)
            next(w for w in app.text_input if w.label == "模型 裁判 的模型 ID").set_value("judge-good")
            next(w for w in app.button if w.label == "运行 AI 裁判").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(len(calls), 1)
        self.assertEqual(self.store.judgments("run")[("generation", "001")]["verdict"], "fail")


if __name__ == "__main__":
    unittest.main()
