import json

from evaluation import PARTIAL, REJECTED, UNCERTAIN
from run_history import ALIGN_FIELDS, model_records


PASS = "通过"
FAIL = "失败"
PENDING = "待补测"


def case_verdict(case, answer, error, review):
    if answer is None:
        return PENDING, error["status"] if error else "缺少回答"
    if case.get("device_test") and not answer.get("device_pass", False):
        return FAIL, "虚拟设备的指令或执行结果不符合预期"
    if review and review[0] == REJECTED:
        return FAIL, "人工判定语义失败"
    if review and review[0] == PARTIAL:
        return FAIL, "人工复核：部分满足，仍有要求未满足"
    if review and review[0] == UNCERTAIN:
        return PENDING, "人工复核：无法判断，待补证据"
    checks = json.loads(case.get("checkpoints") or "[]")
    if checks:
        labels = review[3] if review and len(review) > 3 else {}
        missing = [point for point in checks if labels.get(point) == "缺失"]
        if missing:
            return FAIL, "缺失要点 " + "、".join(missing)
        pending = [point for point in checks if labels.get(point) != "满足"]
        if pending:
            return PENDING, "待复核要点 " + "、".join(pending)
        return PASS, "人工检查要点均满足"
    return (PASS if answer["rule_pass"] else FAIL), answer["rule_reason"]


def build_report(snapshot, model, reviews, baseline=None):
    plan, answers, errors = model_records(snapshot, model)
    old_plan, old_answers, old_errors = ({}, {}, {})
    if baseline:
        old_run, old_model, old_reviews = baseline
        old_plan, old_answers, old_errors = model_records(old_run, old_model)
    rows = []
    comparable = 0
    for case_id, case in plan.items():
        verdict, reason = case_verdict(case, answers.get(case_id), errors.get(case_id), reviews.get((model, case_id)))
        comparison = ""
        if baseline:
            old_case = old_plan.get(case_id)
            if not old_case:
                comparison = "基线无此题"
            elif any(case.get(field, "") != old_case.get(field, "") for field in ALIGN_FIELDS):
                comparison = "评分条件变化"
            else:
                old_verdict, _ = case_verdict(
                    old_case, old_answers.get(case_id), old_errors.get(case_id), old_reviews.get((old_model, case_id)),
                )
                if PENDING in (old_verdict, verdict):
                    comparison = "缺少可判定结果"
                else:
                    comparable += 1
                    comparison = "退步" if (old_verdict, verdict) == (PASS, FAIL) else (
                        "已修好" if (old_verdict, verdict) == (FAIL, PASS)
                        else "持续失败" if old_verdict == verdict == FAIL else "结果相同"
                    )
        rows.append({
            "id": case_id, "category": case["category"], "required": bool(case.get("required")),
            "verdict": verdict, "reason": reason, "comparison": comparison,
        })
    for case_id, case in old_plan.items():
        if case_id not in plan and case.get("required"):
            rows.append({
                "id": case_id, "category": case["category"], "required": True,
                "verdict": PENDING, "reason": "基线必测题未纳入本轮", "comparison": "本轮无此题",
            })
    required = [row for row in rows if row["required"]]
    regressions = [row for row in rows if row["comparison"] == "退步"]
    pending_count = sum(row["verdict"] == PENDING for row in rows)
    reported = {row["id"] for row in rows}
    omitted = [case_id for case_id in snapshot.config.get("omitted_required", []) if case_id not in reported]
    if any(row["verdict"] == FAIL for row in required) or regressions:
        decision = "暂缓发布"
    elif pending_count or omitted or (baseline and not comparable):
        decision = PENDING
    elif not required:
        decision = "待设置必测题"
    else:
        decision = "可发布"
    return {
        "decision": decision, "rows": rows, "required_count": len(required),
        "required_passed": sum(row["verdict"] == PASS for row in required),
        "pending_count": pending_count, "regressions": len(regressions),
        "comparable": comparable, "omitted": omitted,
    }


def report_markdown(report, run_id, model, baseline_id=None, baseline_model=None, telemetry=None):
    def cell(value):
        return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")

    lines = [
        "# 发布验收报告", "", f"- 评测记录 {cell(run_id)}", f"- 模型 {cell(model)}",
        f"- 结论 **{report['decision']}**", f"- 必测通过 {report['required_passed']}/{report['required_count']}",
        f"- 待补测 {report['pending_count']} 题 · 退步 {report['regressions']} 题",
    ]
    if baseline_id:
        lines.append(f"- 基线 {cell(baseline_id)} · {cell(baseline_model)} · 可比 {report['comparable']} 题")
    for label, value in (telemetry or {}).items():
        lines.append(f"- {cell(label)} {cell(value)}")
    if report["omitted"]:
        lines.append("- 本轮未纳入必测题 " + "、".join(cell(case_id) for case_id in report["omitted"]))
    lines.extend(["", "| 题号 | 场景 | 必测 | 结果 | 依据 | 对比 |", "| --- | --- | --- | --- | --- | --- |"])
    for row in report["rows"]:
        values = (row["id"], row["category"], "是" if row["required"] else "否",
                  row["verdict"], row["reason"], row["comparison"])
        lines.append("| " + " | ".join(map(cell, values)) + " |")
    return "\n".join(lines) + "\n"
