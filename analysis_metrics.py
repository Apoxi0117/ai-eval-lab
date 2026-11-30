import hashlib
import json
import math
from collections import Counter

import pandas as pd

from evaluation import failure_mask
from release_report import PENDING, PASS, case_verdict
from run_history import ALIGN_FIELDS


def origin(snapshot):
    if snapshot.config.get("data_origin"):
        return snapshot.config["data_origin"]
    if snapshot.source == "内置演示" or snapshot.source == "演示":
        return "demo"
    return "api" if snapshot.config.get("output_tokens") else "import"


ORIGIN_LABELS = {"demo": "演示数据", "api": "API 真实运行", "import": "导入结果 · 来源由上传者声明"}


def known_values(rows, column):
    raw = rows.get(column, pd.Series(dtype=float))
    values = pd.to_numeric(raw, errors="coerce").dropna()
    return values[values.map(math.isfinite) & values.ge(0)]


def usage_summary(rows, planned=None, prefix=""):
    token = known_values(rows, prefix + "total_tokens")
    amount = known_values(rows, prefix + "reported_cost_usd")
    return {
        "planned": len(rows) if planned is None else planned,
        "token_count": len(token), "tokens": int(token.sum()) if len(token) else None,
        "cost_count": len(amount), "reported_cost_usd": math.fsum(amount) if len(amount) else None,
        "imported": not prefix and "usage_origin" in rows and rows["usage_origin"].eq("import_declared").any(),
    }


def coverage(plan, rows):
    if plan is None:
        plan = rows
    returned = {(row["model"], row["id"]): row for row in rows.to_dict("records")}
    records = []
    for case in plan.fillna("").to_dict("records"):
        model, case_id = case["model"], case["id"]
        answer = returned.get((model, case_id))
        review = None
        if answer:
            point_labels = json.loads(answer.get("checkpoint_review") or "{}")
            review = (answer.get("semantic_review"), "", "", point_labels)
        status, _ = case_verdict(case, answer, None, review)
        records.append({
            "model": model, "category": case["category"], "planned": 1,
            "answered": int(answer is not None), "task_passed": int(status == PASS),
            "task_pending": int(status == PENDING),
        })
    return pd.DataFrame.from_records(records, columns=[
        "model", "category", "planned", "answered", "task_passed", "task_pending",
    ])


def error_distribution(rows):
    counts = Counter()
    for row in rows.loc[failure_mask(rows)].fillna("").to_dict("records"):
        counts[classification(row)] += 1
    return pd.DataFrame(
        [{"类别": kind, "来源": source, "条数": count} for (kind, source), count in counts.items()],
        columns=["类别", "来源", "条数"],
    )


def classification(row):
    if row.get("badcase_type"):
        return row["badcase_type"], "人工标注"
    if row.get("rule_badcase"):
        return row["rule_badcase"], "规则线索"
    if row.get("judge_verdict") == "fail" and row.get("judge_category"):
        return row["judge_category"], "裁判建议"
    return "待归类", "待归类"


def trend_point(snapshot, meta, model):
    plan = snapshot.plan.loc[snapshot.plan["model"].eq(model)].fillna("")
    cases = sorted(
        (row["id"], *(row.get(field, "") for field in ALIGN_FIELDS))
        for row in plan.to_dict("records")
    )
    digest = hashlib.sha256(json.dumps(cases, ensure_ascii=False).encode("utf-8")).hexdigest()[:12]
    rows = snapshot.rows.loc[snapshot.rows["model"].eq(model)] if not snapshot.rows.empty else snapshot.rows
    config = next((entry for entry in snapshot.config.get("models", []) if entry["name"] == model), {})
    group = f"{config['provider']} / {config['model_id']}" if config.get("provider") else model
    return {
        "run_id": snapshot.run_id, "时间": meta["created_at"], "题数": len(plan),
        "对比组": f"{len(plan)} 题 · {digest}", "数据来源": ORIGIN_LABELS[origin(snapshot)],
        "模型": group, "Prompt 版本": config.get("prompt_version") or "未命名",
        "配置版本": config.get("model_version") or "未命名",
        "收到回答": len(rows),
        "规则准确率": float(rows["rule_pass"].mean()) if len(rows) else None,
        "回答覆盖率": len(rows) / len(plan) if len(plan) else None,
    }
