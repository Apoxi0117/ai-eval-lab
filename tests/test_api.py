import json
import os
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from api_runner import CUSTOM, make_target, run_api_batch
from evaluation import DatasetError, load_dataset
from run_history import RunStore


@contextmanager
def local_api():
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, self.headers.get("Authorization"), body))
            model = body["model"]
            if model == "denied":
                self.send_response(401)
                answer = {"error": "fake-key must never appear in an error"}
            elif model == "redirect":
                self.send_response(307)
                self.send_header("Location", "/other")
                answer = {}
            elif model == "retry-once" and body["messages"][0]["content"] == "问题二" and sum(
                call["model"] == model and call["messages"][0]["content"] == "问题二" for _, _, call in calls
            ) == 1:
                self.send_response(503)
                answer = {}
            elif model == "judge-good":
                self.send_response(200)
                content = json.dumps({
                    "verdict": "fail", "reason": "缺少参考步骤", "category": "上下文错误", "suggestion": "补上设备 ID",
                }, ensure_ascii=False)
                answer = {"choices": [{"message": {"content": content}}], "usage": {"total_tokens": 17}}
            elif model == "native-tool":
                self.send_response(200)
                answer = {"choices": [{"message": {"content": None, "tool_calls": [{
                    "type": "function", "function": {"name": "get_device_status",
                                                     "arguments": '{"device_id":"camera_living"}'},
                }]}, "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 10, "total_tokens": 15}}
            else:
                self.send_response(200)
                content, reason = ("参考", "stop") if model in ("good", "retry-once") else ("不同回答", "length")
                answer = {"choices": [{"message": {"content": content}, "finish_reason": reason}]}
            payload = json.dumps(answer).encode()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", calls
        finally:
            server.shutdown()
            thread.join()


def questions():
    payload = "id,input,expected\n001,问题一,参考\n002,问题二,参考".encode()
    return load_dataset(payload, "questions.csv", questions_only=True)


class ApiTests(unittest.TestCase):
    def test_question_only_import_and_duplicate_ids(self):
        self.assertEqual(list(questions().columns), ["id", "input", "expected", "category"])
        payload = b'{"id":"001","input":"question","expected":"answer","actual":null,"latency":-1}'
        one = load_dataset(payload, "questions.jsonl", questions_only=True)
        self.assertEqual(one.iloc[0]["id"], "001")
        with self.assertRaisesRegex(DatasetError, "题号重复"):
            load_dataset(payload + b"\n" + payload, "questions.jsonl", questions_only=True)

    def test_target_validation_and_preset_addresses(self):
        target = make_target("A", "OpenAI", "demo", "https://other.example", "fake-key")
        self.assertEqual(target.endpoint, "https://api.openai.com/v1/chat/completions")
        self.assertNotIn("fake-key", repr(target))
        local = make_target("A", CUSTOM, "demo", "http://localhost:9000/chat/completions/", "")
        self.assertEqual(local.endpoint, "http://localhost:9000/chat/completions")
        for address in ("http://example.com", "https://user:pass@example.com", "https://example.com?key=a"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                make_target("A", CUSTOM, "demo", address, "fake-key")

    def test_batch_sends_prompts_only_and_keeps_each_output(self):
        progress = []
        with local_api() as (address, calls):
            targets = [
                make_target("A", CUSTOM, "good", address, "fake-key"),
                make_target("B", CUSTOM, "other", address, ""),
            ]
            rows, failures = run_api_batch(questions(), targets, 512, progress=lambda n, total: progress.append(n))
        self.assertTrue(failures.empty)
        self.assertEqual(progress, [1, 2, 3, 4])
        self.assertEqual(rows["actual"].tolist(), ["参考", "参考", "不同回答", "不同回答"])
        self.assertEqual(rows["api_finish_reason"].tolist(), ["stop", "stop", "length", "length"])
        self.assertTrue(rows["latency_ms"].ge(0).all())
        self.assertEqual([body["messages"][0]["content"] for _, _, body in calls], ["问题一", "问题二"] * 2)
        self.assertTrue(all("参考" not in str(body) and body["max_tokens"] == 512 for _, _, body in calls))
        self.assertEqual([auth for _, auth, _ in calls], ["Bearer fake-key"] * 2 + [None] * 2)
        self.assertTrue(all(path == "/v1/chat/completions" for path, _, _ in calls))

    def test_authentication_errors_and_redirects_keep_outputs_separate(self):
        with local_api() as (address, calls):
            rows, failures = run_api_batch(questions(), [
                make_target("A", CUSTOM, "denied", address, "fake-key"),
                make_target("B", CUSTOM, "good", address, ""),
            ], 512)
            _, redirects = run_api_batch(questions().head(1), [
                make_target("A", CUSTOM, "redirect", address, "fake-key")
            ], 512)
        self.assertEqual(len(calls), 4)
        self.assertEqual(len(rows), 2)
        self.assertEqual(failures["status"].tolist(), ["调用失败", "未发送"])
        self.assertIn("401", failures.at[0, "error"])
        self.assertNotIn("fake-key", failures.to_csv(index=False))
        self.assertIn("307", redirects.at[0, "error"])
        self.assertTrue(all(path != "/other" for path, _, _ in calls))

    def test_app_launches_real_local_requests_only_after_form_submit(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        disk = RunStore(Path(directory.name) / "history.sqlite3")
        environment = patch.dict(os.environ, {"AI_EVAL_LAB_DB": str(disk.path)})
        environment.start()
        self.addCleanup(environment.stop)
        app_path = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_path)).run()
        app.sidebar.button(key="nav_api").click().run()
        with local_api() as (address, calls):
            app.selectbox[0].set_value(CUSTOM).run()
            next(widget for widget in app.number_input if widget.label == "本次最多测试的题数").set_value(1).run()
            self.assertEqual(calls, [])
            app.text_input[0].set_value(address)
            app.text_input[1].set_value("good")
            app.text_input(key=f"api_key_A_{CUSTOM}").set_value("fake-key")
            next(button for button in app.button if button.label == "开始 API 评测").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][1], "Bearer fake-key")
            entries = disk.list_runs()
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["answered_count"], 1)
            self.assertNotIn(b"fake-key", disk.path.read_bytes())
            self.assertEqual(app.metric[0].value, "1")
            self.assertEqual(app.metric[4].label, "平均实测延迟")
            app.sidebar.radio(key="rule").set_value("normalized_match").run()
            self.assertEqual(len(calls), 1)
            app.selectbox[0].set_value("OpenAI").run()
            self.assertEqual(app.text_input(key="api_key_A_OpenAI").value, "")
            self.assertEqual(len(calls), 1)
            app.selectbox[0].set_value(CUSTOM).run()
            app.text_input[0].set_value(address)
            app.text_input[1].set_value("denied")
            next(button for button in app.button if button.label == "开始 API 评测").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(len(calls), 2)
            failed = disk.list_runs()[0]
            self.assertEqual((failed["answered_count"], failed["planned_count"]), (0, 1))
            self.assertEqual(disk.load(failed["run_id"]).failures.at[0, "status"], "调用失败")

if __name__ == "__main__":
    unittest.main()
