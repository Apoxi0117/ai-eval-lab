import json
import os
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pandas as pd


IMPROVED = "已修好"
REGRESSED = "退步"
UNCHANGED = "规则结果相同"
UNRESOLVED = "持续失败"
MISSING = "缺少回答"
UNPAIRED = "仅一轮有此题"
CHANGED = "题目或评分标准变化"
COMPARABLE = (IMPROVED, REGRESSED, UNCHANGED, UNRESOLVED)
ALIGN_FIELDS = ("input", "expected", "category", "rule", "checkpoints", "device_test", "tools")


@dataclass
class Snapshot:
    run_id: str
    source: str
    config: dict
    plan: pd.DataFrame
    rows: pd.DataFrame
    failures: pd.DataFrame


class RunStore:
    def __init__(self, path=None):
        default = Path(__file__).parent / ".eval-lab" / "history.sqlite3"
        self.path = Path(path or os.environ.get("AI_EVAL_LAB_DB") or default)

    @contextmanager
    def connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(str(self.path), timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("""
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, source TEXT NOT NULL,
                    config TEXT NOT NULL, plan TEXT NOT NULL, rows TEXT NOT NULL, failures TEXT NOT NULL,
                    planned_count INTEGER NOT NULL, answered_count INTEGER NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS reviews (
                    run_id TEXT NOT NULL, model TEXT NOT NULL, case_id TEXT NOT NULL, review TEXT NOT NULL,
                    PRIMARY KEY (run_id, model, case_id), FOREIGN KEY (run_id) REFERENCES runs(run_id)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS questions (
                    case_id TEXT PRIMARY KEY, payload TEXT NOT NULL
                )
            """)
            db.execute("CREATE TABLE IF NOT EXISTS question_sets (name TEXT PRIMARY KEY COLLATE NOCASE)")
            db.execute("""
                CREATE TABLE IF NOT EXISTS set_questions (
                    collection TEXT NOT NULL, case_id TEXT NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY (collection, case_id), FOREIGN KEY (collection) REFERENCES question_sets(name)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS judgments (
                    run_id TEXT NOT NULL, model TEXT NOT NULL, case_id TEXT NOT NULL, judgment TEXT NOT NULL,
                    PRIMARY KEY (run_id, model, case_id), FOREIGN KEY (run_id) REFERENCES runs(run_id)
                )
            """)
            db.execute("PRAGMA foreign_keys = ON")
            yield db

    def save(self, snapshot, reviews):
        with self.connection() as db:
            inserted = db.execute(
                """INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(run_id) DO NOTHING""",
                (
                    snapshot.run_id, datetime.now().astimezone().isoformat(timespec="seconds"),
                    snapshot.source, json.dumps(snapshot.config, ensure_ascii=False),
                    frame_json(snapshot.plan), frame_json(snapshot.rows), frame_json(snapshot.failures),
                    len(snapshot.plan), len(snapshot.rows),
                ),
            ).rowcount
            if inserted:
                db.executemany(
                    "INSERT INTO reviews VALUES (?, ?, ?, ?)",
                    [(snapshot.run_id, model, case_id, json.dumps(review, ensure_ascii=False))
                     for (model, case_id), review in reviews.items()],
                )

    def list_runs(self, limit=-1):
        with self.connection() as db:
            records = [dict(row) for row in db.execute("""
                SELECT run_id, created_at, source, planned_count, answered_count, config FROM runs
                ORDER BY rowid DESC LIMIT ?
            """, (limit,))]
        for record in records:
            config = json.loads(record.pop("config"))
            record["model_names"] = [model["name"] for model in config.get("models", [])]
            record["retry_of"] = config.get("retry_of")
        return records

    def load(self, run_id):
        with self.connection() as db:
            stored = db.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if stored is None:
                raise KeyError(run_id)
            return Snapshot(
                run_id, stored["source"], json.loads(stored["config"]),
                frame_from_json(stored["plan"]), frame_from_json(stored["rows"]),
                frame_from_json(stored["failures"]),
            )

    def reviews(self, run_id):
        with self.connection() as db:
            return {
                (row["model"], row["case_id"]): tuple(json.loads(row["review"]))
                for row in db.execute("SELECT * FROM reviews WHERE run_id = ?", (run_id,))
            }

    def save_review(self, run_id, key, review):
        with self.connection() as db:
            db.execute("""
                INSERT INTO reviews VALUES (?, ?, ?, ?)
                ON CONFLICT(run_id, model, case_id) DO UPDATE SET review = excluded.review
            """, (run_id, *key, json.dumps(review, ensure_ascii=False)))

    def judgments(self, run_id):
        with self.connection() as db:
            return {
                (row["model"], row["case_id"]): json.loads(row["judgment"])
                for row in db.execute("SELECT * FROM judgments WHERE run_id = ?", (run_id,))
            }

    def save_judgments(self, run_id, records):
        with self.connection() as db:
            db.executemany("""
                INSERT INTO judgments VALUES (?, ?, ?, ?)
                ON CONFLICT(run_id, model, case_id) DO UPDATE SET judgment = excluded.judgment
                WHERE excluded.judgment IS NOT NULL
            """, [(run_id, model, case_id, json.dumps(result, ensure_ascii=False))
                   for (model, case_id), result in records.items()])

    def list_question_sets(self):
        with self.connection() as db:
            return [row["name"] for row in db.execute("SELECT name FROM question_sets ORDER BY rowid")]

    def create_question_set(self, name):
        name = name.strip()
        if not name or len(name) > 80 or name == "默认题库":
            raise ValueError("测试集名称须为 1 到 80 个字符，并与默认题库区分。")
        with self.connection() as db:
            if not db.execute("INSERT OR IGNORE INTO question_sets VALUES (?)", (name,)).rowcount:
                raise ValueError("该测试集名称已存在。")
        return name

    def list_questions(self, collection=""):
        with self.connection() as db:
            sql = "SELECT payload FROM questions ORDER BY rowid"
            if collection:
                sql = "SELECT payload FROM set_questions WHERE collection = ? ORDER BY rowid"
            return [json.loads(row["payload"]) for row in db.execute(sql, (collection,) if collection else ())]

    def save_question(self, question, *, update_id=None, collection=""):
        if update_id is not None and question["id"] != update_id:
            raise ValueError("已有题目的题号保持不变。")
        payload = json.dumps(question, ensure_ascii=False)
        with self.connection() as db:
            if update_id is None:
                inserted = db.execute(
                    "INSERT OR IGNORE INTO set_questions VALUES (?, ?, ?)" if collection
                    else "INSERT OR IGNORE INTO questions VALUES (?, ?)",
                    (collection, question["id"], payload) if collection else (question["id"], payload),
                ).rowcount
                if not inserted:
                    raise ValueError("该题号已在我的题库中，请更换题号或编辑已有题目。")
            else:
                updated = db.execute(
                    "UPDATE set_questions SET payload = ? WHERE collection = ? AND case_id = ?" if collection
                    else "UPDATE questions SET payload = ? WHERE case_id = ?",
                    (payload, collection, update_id) if collection else (payload, update_id),
                ).rowcount
                if not updated:
                    raise ValueError("这道题已不在题库中，请重新选择。")

    def add_questions(self, questions, collection=""):
        with self.connection() as db:
            return db.executemany(
                "INSERT OR IGNORE INTO set_questions VALUES (?, ?, ?)" if collection
                else "INSERT OR IGNORE INTO questions VALUES (?, ?)",
                [((collection,) if collection else ()) + (question["id"], json.dumps(question, ensure_ascii=False))
                 for question in questions],
            ).rowcount

    def delete_question(self, case_id, collection=""):
        with self.connection() as db:
            if collection:
                db.execute("DELETE FROM set_questions WHERE collection = ? AND case_id = ?", (collection, case_id))
            else:
                db.execute("DELETE FROM questions WHERE case_id = ?", (case_id,))


def frame_json(frame):
    return frame.to_json(orient="split", force_ascii=False, index=False, double_precision=15)


def frame_from_json(payload):
    stored = json.loads(payload)
    return pd.DataFrame(stored["data"], columns=stored["columns"])


def compare_runs(baseline, baseline_model, candidate, candidate_model):
    old_plan, old_rows, old_errors = model_records(baseline, baseline_model)
    new_plan, new_rows, new_errors = model_records(candidate, candidate_model)
    changes = []
    for case_id in sorted(old_plan.keys() | new_plan.keys()):
        old_case, new_case = old_plan.get(case_id), new_plan.get(case_id)
        old_answer, new_answer = old_rows.get(case_id), new_rows.get(case_id)
        if old_case is None or new_case is None:
            status = UNPAIRED
        elif old_answer is None or new_answer is None:
            status = MISSING
        elif any(old_case.get(field, "") != new_case.get(field, "") for field in ALIGN_FIELDS):
            status = CHANGED
        elif old_answer["rule_pass"] == new_answer["rule_pass"]:
            status = UNCHANGED if new_answer["rule_pass"] else UNRESOLVED
        else:
            status = IMPROVED if new_answer["rule_pass"] else REGRESSED
        changes.append({
            "id": case_id, "category": (new_case or old_case)["category"], "change": status,
            "old_case": old_case, "new_case": new_case, "old_answer": old_answer, "new_answer": new_answer,
            "old_result": result_label(old_answer, old_errors.get(case_id)),
            "new_result": result_label(new_answer, new_errors.get(case_id)),
            "old_error": old_errors.get(case_id), "new_error": new_errors.get(case_id),
        })
    return changes


def model_records(snapshot, model):
    return tuple(
        {row["id"]: row for row in frame.to_dict("records") if row["model"] == model}
        for frame in (snapshot.plan, snapshot.rows, snapshot.failures)
    )


def result_label(answer, error):
    if answer is not None:
        return "通过" if answer["rule_pass"] else "规则失败"
    return error["status"] if error else "无记录"
