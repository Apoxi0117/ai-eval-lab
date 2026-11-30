import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pandas as pd
from streamlit.testing.v1 import AppTest

from api_runner import CUSTOM, make_target, retry_api_batch, run_api_batch
from device_simulator import CameraState, execute
from evaluation import ACCEPTED, EXACT, PARTIAL, REJECTED, UNCERTAIN, DatasetError, evaluate, load_dataset
from release_report import build_report, report_markdown
from run_history import RunStore, Snapshot
from test_api import local_api, questions


APP_PATH = Path(__file__).resolve().parents[1] / "app.py"
CAMERA_ROW = (
    '{"id":"CAM-01","input":"关提醒","expected":"ALERT_MOTION_OFF","required":true,'
    '"device_test":{"online":true,"alert_before":true,"alert_after":false}}'
)


def item(elements, label):
    return next(widget for widget in elements if widget.label == label)


def fixture_snapshot(run_id, data, actual, config=None):
    plan = data.assign(model="模型", rule=EXACT)
    rows = evaluate(plan.assign(actual=actual, latency_ms=10.0), EXACT)
    return Snapshot(run_id, "测试", {"rule": EXACT, "category_rules": {}, **(config or {})}, plan, rows, pd.DataFrame())


class ReleaseWorkflowTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database = Path(directory.name) / "test.sqlite3"
        self.store = RunStore(database)
        env = patch.dict(os.environ, {"AI_EVAL_LAB_DB": str(database)})
        env.start()
        self.addCleanup(env.stop)

    def test_device_executes_commands_respects_offline_and_preserves_state_on_unknown_action(self):
        self.assertEqual(execute(CameraState(True, True), "ALERT_MOTION_OFF"), (CameraState(True, False), "applied"))
        self.assertEqual(execute(CameraState(False, True), "ALERT_MOTION_OFF"), (CameraState(False, True), "offline"))
        self.assertEqual(execute(CameraState(True, True), "已关闭 ALERT_MOTION_OFF"),
                         (CameraState(True, True), "unknown_action"))
        forged = CAMERA_ROW.replace('"alert_after":false', '"alert_after":true')
        with self.assertRaisesRegex(DatasetError, "无法通过该动作"):
            load_dataset(forged.encode(), "camera.jsonl", questions_only=True)

    def test_acceptance_gate_distinguishes_required_regression_missing_and_human_rubric(self):
        payload = (CAMERA_ROW + '\n{"id":"T2","input":"换绑","expected":"先解绑再添加",'
                   '"checkpoints":["解绑","添加"]}').encode()
        data = load_dataset(payload, "release.jsonl", questions_only=True)
        votes = {("模型", "T2"): (ACCEPTED, "", "", {"解绑": "满足", "添加": "满足"})}
        good = fixture_snapshot("good", data, ["ALERT_MOTION_OFF", "先移除再绑定"])
        bad = fixture_snapshot("bad", data, ["ALERT_MOTION_ON", "先移除再绑定"])
        self.assertEqual(build_report(good, "模型", {})["decision"], "待补测")
        self.assertEqual(build_report(good, "模型", votes)["decision"], "可发布")
        verdict = build_report(bad, "模型", votes, (good, "模型", votes))
        self.assertEqual((verdict["decision"], verdict["regressions"], verdict["required_passed"]), ("暂缓发布", 1, 0))
        self.assertIn("虚拟设备", report_markdown(verdict, "bad", "模型", "good", "模型"))
        partial = fixture_snapshot("partial", data.iloc[1:], ["先移除再绑定"], {"omitted_required": ["CAM-01"]})
        self.assertEqual(build_report(partial, "模型", votes, (good, "模型", votes))["decision"], "待补测")
        self.assertEqual(build_report(good, "模型", {("模型", "CAM-01"): (REJECTED, "", "")})["decision"], "暂缓发布")

    def test_question_editor_persists_edits_and_has_separate_historical_plan(self):
        app = AppTest.from_file(str(APP_PATH)).run()
        app.sidebar.button(key="nav_bank").click().run()
        item(app.text_input, "题号").set_value("CAM-01")
        item(app.text_input, "场景").set_value("控制")
        item(app.text_input, "题目").set_value("关闭提醒")
        item(app.text_input, "参考答案").set_value("ALERT_MOTION_OFF")
        item(app.checkbox, "标为必测题").check()
        item(app.selectbox, "虚拟摄像头测试").set_value("设备在线")
        item(app.button, "保存题目").click().run()
        self.assertFalse(app.exception)
        case = self.store.list_questions()[0]
        self.assertTrue(case["required"])
        self.assertEqual(case["input"], "关闭提醒")
        prior = fixture_snapshot("older", pd.DataFrame([case]), ["ALERT_MOTION_OFF"])
        self.store.save(prior, {})
        item(app.text_input, "题目").set_value("请关闭提醒")
        item(app.button, "保存题目").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(self.store.list_questions()[0]["input"], "请关闭提醒")
        self.assertEqual(self.store.load("older").plan.iloc[0]["input"], "关闭提醒")

    def test_incomplete_and_uncertain_reviews_override_passing_rule_for_release(self):
        data = load_dataset(b"id,input,expected,required\n001,Q,A,true\n", "cases.csv", questions_only=True)
        run = fixture_snapshot("current", data, ["A"])
        self.store.save(run, {})
        for label, decision, pending, reason in (
            (PARTIAL, "暂缓发布", 0, "部分满足"),
            (UNCERTAIN, "待补测", 1, "待补证据"),
        ):
            self.store.save_review(run.run_id, ("模型", "001"), (label, "", "人工核对"))
            reviews = self.store.reviews(run.run_id)
            self.assertEqual(reviews[("模型", "001")][0], label)
            report = build_report(run, "模型", reviews)
            self.assertEqual((report["decision"], report["required_passed"], report["pending_count"]), (decision, 0, pending))
            self.assertIn(reason, report_markdown(report, run.run_id, "模型"))

    def test_retry_sends_only_unanswered_model_question_and_keeps_original_answer(self):
        data = questions()
        with local_api() as (address, calls):
            first, second = [
                make_target(slot, CUSTOM, model, address, "")
                for slot, model in (("A", "retry-once"), ("B", "good"))
            ]
            rows, failures = run_api_batch(data, [first, second], 512)
            plan = pd.concat([data.assign(model=target.label) for target in (first, second)], ignore_index=True)
            original = Snapshot("old", "API", {"output_tokens": 512}, plan, rows, failures)
            merged, remaining = retry_api_batch(original, [first])
            asked = [(body["model"], body["messages"][0]["content"]) for _, _, body in calls]
        self.assertEqual(asked[-1:], [("retry-once", "问题二")])
        self.assertEqual(len(asked), 5)
        self.assertEqual(len(merged), 4)
        self.assertTrue(remaining.empty)
        self.assertEqual(merged.at[0, "latency_ms"], rows.at[0, "latency_ms"])
        self.assertEqual(len(original.rows), 3)

    def test_history_retry_form_creates_new_record_and_report_without_reasking_success(self):
        data = questions()
        with local_api() as (address, calls):
            model = make_target("A", CUSTOM, "retry-once", address, "")
            rows, failures = run_api_batch(data, [model], 512)
            plan = data.assign(model=model.label, rule=EXACT)
            original = Snapshot("old", "API 自动评测", {
                "output_tokens": 512, "rule": EXACT, "category_rules": {}, "question_source": "测试",
                "models": [{"name": model.label, "provider": CUSTOM, "model_id": model.model}],
            }, plan, evaluate(rows, EXACT), failures)
            self.store.save(original, {(model.label, "001"): (ACCEPTED, "", "已有复核")})
            app = AppTest.from_file(str(APP_PATH)).run()
            app.sidebar.button(key="nav_history").click().run()
            item(app.text_input, "模型 A 的 API 地址").set_value(address)
            item(app.button, "开始重试").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(len(calls), 3)
            self.assertEqual(calls[-1][2]["messages"][0]["content"], "问题二")
            entries = self.store.list_runs()
            self.assertEqual(entries[0]["retry_of"], "old")
            self.assertEqual(entries[0]["answered_count"], 2)
            self.assertEqual(entries[1]["answered_count"], 1)
            self.assertEqual(self.store.reviews(entries[0]["run_id"])[(model.label, "001")][2], "已有复核")

    def test_badcase_copy_prefills_a_new_required_question(self):
        app = AppTest.from_file(str(APP_PATH)).run()
        item(app.selectbox, "选择样本").set_value(3).run()
        item(app.button, "复制此题到我的题库，标为必测").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["workspace_page"], "我的题库")
        self.assertEqual(item(app.text_input, "题号").value, "HW-04-回归")
        self.assertTrue(item(app.checkbox, "标为必测题").value)


if __name__ == "__main__":
    unittest.main()
