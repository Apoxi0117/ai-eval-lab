import csv
import io
import json
import unittest
from pathlib import Path

import pandas as pd

from evaluation import (
    ACCEPTED, EXACT, NORMALIZED, PENDING, REJECTED, DatasetError, attach_reviews,
    badcase_counts, compare_models, evaluate, export_csv, failure_mask,
    grouped_summary, load_dataset, normalize, summarize,
)


def sample(**fields):
    return {"id": "001", "input": "请求", "expected": "MODE_QUIET", "actual": "MODE_QUIET", **fields}


def json_rows(*rows):
    return load_dataset("\n".join(map(json.dumps, rows)).encode(), "sample.jsonl")


class EvaluationTests(unittest.TestCase):
    def test_exact_and_normalized_are_text_rules(self):
        rows = json_rows(
            sample(actual="  ｍｏｄｅ＿ｑｕｉｅｔ  "),
            sample(id="002", expected="请先解绑。", actual="先解除绑定。"),
            sample(id="003", actual=""),
            sample(id="004", actual="MODE_QUIET"),
            sample(id="005", expected="请先解绑。", actual="请先解绑"),
        )
        exact = evaluate(rows, EXACT)
        normalized = evaluate(rows, NORMALIZED)
        self.assertEqual(exact["rule_pass"].tolist(), [False, False, False, True, False])
        self.assertEqual(normalized["rule_pass"].tolist(), [True, False, False, True, False])
        self.assertEqual(normalized["rule_reason"][0], "规范化后文本一致")
        self.assertEqual(normalized["rule_reason"][2], "模型返回空文本")
        self.assertEqual(normalize("  Ａ\t\n Ｂ  "), "a b")
        self.assertEqual(rows.at[0, "actual"], "  ｍｏｄｅ＿ｑｕｉｅｔ  ")

    def test_csv_preserves_multiline_whitespace_literal_na_and_leading_zero(self):
        data = 'id,input,expected,actual,latency,category\r\n001,"第一行\r\n第二行",NA," NA ",0,\r\n'
        row = load_dataset(data.encode("utf-8-sig"), "fixture.CSV").iloc[0]
        self.assertEqual(row["id"], "001")
        self.assertEqual(row["input"], "第一行\r\n第二行")
        self.assertEqual(row["expected"], "NA")
        self.assertEqual(row["actual"], " NA ")
        self.assertEqual(row["latency_ms"], 0)
        self.assertEqual(row["category"], "未分类")

    def test_invalid_imports_have_useful_errors(self):
        cases = [
            (b"id,input,actual\n", "a.csv", "expected"),
            (b"id,id,input,expected,actual\n", "a.csv", "重复列名"),
            (b"id,input,expected,actual\n1,a,b", "a.csv", "第 2 行"),
            (b"id,input,expected,actual\n1,a,b,\"unfinished", "a.csv", "格式有误"),
            (b'[]\n', "a.jsonl", "JSON 对象"),
            (b'\n{', "a.jsonl", "第 2 行"),
            (b'\xff', "a.csv", "UTF-8"),
            (b'', "a.jsonl", "没有可评测"),
        ]
        for data, filename, error in cases:
            with self.subTest(data=data), self.assertRaisesRegex(DatasetError, error):
                load_dataset(data, filename)

    def test_invalid_values_and_duplicate_keys(self):
        cases = [
            ((sample(actual=None),), "actual"),
            ((sample(input=" "),), "input"),
            ((sample(actual="\ud800"),), "Unicode"),
            ((sample(model=4),), "model"),
            ((sample(latency=True),), "非负有限"),
            ((sample(latency=-1),), "非负有限"),
            ((sample(latency="inf"),), "非负有限"),
            ((sample(latency=1, latency_ms=2),), "同时填写"),
            ((sample(), sample(id=" 001 ")), "组合重复"),
        ]
        for rows, error in cases:
            with self.subTest(rows=rows), self.assertRaisesRegex(DatasetError, error):
                json_rows(*rows)

    def test_grouped_pass_rates_ignore_missing_latency_values(self):
        rows = evaluate(json_rows(
            sample(latency_ms=0, category="故障"),
            sample(id="002", latency=100, actual="no", category="故障"),
            sample(id="003", category="配网"),
        ), EXACT)
        summary = summarize(rows)
        self.assertEqual((summary["passed"], summary["failed"], summary["measured"]), (2, 1, 2))
        self.assertAlmostEqual(summary["pass_rate"], 2 / 3)
        self.assertEqual(summary["mean_latency_ms"], 50)
        groups = grouped_summary(rows, "category").set_index("category")
        self.assertEqual(groups.at["故障", "pass_rate"], 0.5)
        self.assertTrue(pd.isna(groups.at["配网", "mean_latency_ms"]))
        self.assertIsNone(summarize(rows.iloc[:0])["pass_rate"])

    def test_model_pairs_exclude_conflicts_and_unshared_ids(self):
        rows = evaluate(json_rows(
            sample(model="A"), sample(model="B", actual="no"),
            sample(model="A", id="002"), sample(model="B", id="002", expected="other"),
            sample(model="A", id="003"), sample(model="B", id="004"),
        ), EXACT)
        pairs, coverage = compare_models(rows, "A", "B")
        self.assertEqual(coverage, {"a_total": 3, "b_total": 3, "a_only": 1, "b_only": 1, "conflicts": 1})
        self.assertEqual(pairs["id"].tolist(), ["001"])
        self.assertTrue(pairs.at[0, "rule_pass_a"])
        self.assertFalse(pairs.at[0, "rule_pass_b"])

    def test_reviews_preserve_rule_and_export_current_rows(self):
        rows = evaluate(json_rows(
            sample(model="A", actual="=demo"), sample(model="B"),
            sample(model="A", id="003"),
        ), EXACT)
        rows = attach_reviews(rows, {
            ("A", "001"): (ACCEPTED, "", "同义"),
            ("B", "001"): (REJECTED, "格式约束", "+人工备注"),
        })
        self.assertEqual(rows["semantic_review"].tolist(), [ACCEPTED, REJECTED, PENDING])
        self.assertEqual(rows["rule_pass"].tolist(), [False, True, True])
        self.assertEqual(badcase_counts(rows), {"格式约束": 1})
        payload = export_csv(rows.loc[failure_mask(rows)])
        self.assertTrue(payload.startswith(b"\xef\xbb\xbf"))
        output = list(csv.DictReader(io.StringIO(payload.decode("utf-8-sig"))))
        self.assertEqual(len(output), 2)
        self.assertEqual(output[0]["id"], "001")
        self.assertEqual(output[0]["actual"], "'=demo")
        self.assertEqual(output[1]["review_note"], "'+人工备注")
        self.assertEqual(output[1]["badcase_type"], "格式约束")

    def test_demo_is_paired_and_has_no_measured_latency(self):
        path = Path(__file__).resolve().parents[1] / "data" / "hardware_assistant_demo.jsonl"
        data = load_dataset(path.read_bytes(), path.name)
        exact = evaluate(data, EXACT)
        normalized = evaluate(data, NORMALIZED)
        self.assertEqual(len(exact), 16)
        self.assertEqual(summarize(exact)["passed"], 8)
        self.assertEqual(summarize(normalized)["passed"], 9)
        self.assertEqual(summarize(exact)["measured"], 0)
        pairs, coverage = compare_models(exact, "演示模型 A", "演示模型 B")
        self.assertEqual(len(pairs), 8)
        self.assertEqual(coverage["conflicts"], 0)


if __name__ == "__main__":
    unittest.main()
