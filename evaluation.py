import csv
import io
import json
import math
import unicodedata
from collections import Counter

import pandas as pd

from device_simulator import ACTIONS, grade_device_test
from tool_eval import TOOL_CALL, canonical, parse_call, parse_tools, score_call


REQUIRED = ("id", "input", "expected", "actual")
EXACT = "exact_match"
NORMALIZED = "normalized_match"
SCORE_FIELDS = ("score_rule", "checkpoints")
QUESTION_FIELDS = SCORE_FIELDS + ("required", "device_test", "tools")
CHECKPOINT_STATES = ("待判断", "满足", "缺失")
PENDING = "待复核"
ACCEPTED = "语义通过"
REJECTED = "语义失败"
PARTIAL = "部分满足"
UNCERTAIN = "无法判断"
SEMANTIC_REVIEW_OPTIONS = (PENDING, ACCEPTED, PARTIAL, REJECTED, UNCERTAIN)
INCOMPLETE_REVIEWS = (PARTIAL, REJECTED)
BADCASE_TYPES = (
    "意图识别错误", "参数提取错误", "模型幻觉", "工具调用错误", "指令执行失败", "上下文错误",
    "意图识别", "步骤错误或遗漏", "无依据陈述", "格式约束", "设备安全", "其他",
)


class DatasetError(ValueError):
    pass


def read_csv(source, required):
    reader = csv.reader(io.StringIO(source, newline=""), strict=True)
    try:
        header = [name.strip() for name in next(reader, [])]
        missing = [name for name in required if name not in header]
        if missing:
            raise DatasetError(f"CSV 缺少表头字段 {', '.join(missing)}。")
        if "" in header or len(header) != len(set(header)):
            raise DatasetError("CSV 表头包含空列名或重复列名。")
        for values in reader:
            if not values:
                continue
            location = f"CSV 第 {reader.line_num} 行（记录结束行）"
            if len(values) != len(header):
                raise DatasetError(f"{location}的列数与表头不一致。")
            yield location, dict(zip(header, values))
    except csv.Error as exc:
        raise DatasetError(f"CSV 第 {reader.line_num} 行附近格式有误。") from exc


def read_jsonl(source):
    for number, line in enumerate(source.split("\n"), 1):
        if not line.strip():
            continue
        location = f"JSONL 第 {number} 行"
        try:
            record = json.loads(line)
        except (ValueError, RecursionError) as exc:
            raise DatasetError(f"{location}不是有效的 JSON。") from exc
        if not isinstance(record, dict):
            raise DatasetError(f"{location}必须是 JSON 对象。")
        yield location, record


def parse_latency(record, location):
    values = [
        record[key] for key in ("latency_ms", "latency")
        if record.get(key) is not None and str(record[key]).strip()
    ]
    if not values:
        return None
    if len(values) > 1:
        raise DatasetError(f"{location}同时填写了 latency 和 latency_ms。")
    try:
        value = float(values[0]) if not isinstance(values[0], bool) else math.nan
    except (ValueError, TypeError, OverflowError):
        value = math.nan
    if not math.isfinite(value) or value < 0:
        raise DatasetError(f"{location}的延迟必须是非负有限数值（毫秒）。")
    return value


def parse_run_fields(record, location):
    fields = {}
    for name in ("prompt_tokens", "completion_tokens", "total_tokens", "api_native_tool_calls"):
        value = record.get(name)
        if value is None or value == "":
            continue
        try:
            number = float(value) if not isinstance(value, bool) else math.nan
        except (TypeError, ValueError, OverflowError):
            number = math.nan
        if not math.isfinite(number) or not number.is_integer() or not 0 <= number <= 10**9:
            raise DatasetError(f"{location}的 {name} 必须是非负整数。")
        fields[name] = int(number)
    amount = record.get("reported_cost_usd")
    if amount is not None and amount != "":
        try:
            cost = float(amount) if not isinstance(amount, bool) else math.nan
        except (ValueError, TypeError, OverflowError):
            cost = math.nan
        if not math.isfinite(cost) or not 0 <= cost <= 10**9:
            raise DatasetError(f"{location}的 reported_cost_usd 必须是有效的非负金额。")
        fields["reported_cost_usd"] = cost
    if any(name in fields for name in ("prompt_tokens", "completion_tokens", "total_tokens", "reported_cost_usd")):
        fields["usage_origin"] = "import_declared"
    for name in ("model_version", "prompt_version", "system_prompt", "api_response_id", "api_response_model"):
        value = record.get(name)
        if value is None or value == "":
            continue
        if not isinstance(value, str):
            raise DatasetError(f"{location}的 {name} 必须是文本。")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise DatasetError(f"{location}的 {name} 含有无效 Unicode。") from exc
        fields[name] = value
    return fields


def parse_score_fields(record, location):
    rule = record.get("score_rule")
    if rule is not None and not isinstance(rule, str):
        raise DatasetError(f"{location}的 score_rule 必须是文本。")
    rule = (rule or "").strip()
    if rule and rule not in (EXACT, NORMALIZED, TOOL_CALL):
        raise DatasetError(f"{location}的 score_rule 请选择 exact_match、normalized_match 或 tool_call。")
    points = record.get("checkpoints")
    if isinstance(points, str):
        points = points.strip()
        if points.startswith("["):
            try:
                points = json.loads(points)
            except (ValueError, RecursionError) as exc:
                raise DatasetError(f"{location}的 checkpoints JSON 格式有误。") from exc
        else:
            points = points.split("|") if points else []
    if points is None:
        points = []
    if not isinstance(points, list) or any(not isinstance(point, str) or not point.strip() for point in points):
        raise DatasetError(f"{location}的 checkpoints 需要由非空文本要点组成。")
    points = [point.strip() for point in points]
    if len(points) > 10 or len(points) != len(set(points)):
        raise DatasetError(f"{location}的检查要点最多 10 项，每项需唯一。")
    encoded = json.dumps(points, ensure_ascii=False)
    try:
        encoded.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise DatasetError(f"{location}的检查要点含有无效 Unicode 字符。") from exc
    fields = {"score_rule": rule, "checkpoints": encoded if points else ""}
    return {name: value for name, value in fields.items() if value}


def parse_question_options(record, location):
    fields = parse_score_fields(record, location)
    if fields.get("score_rule") == TOOL_CALL and parse_call(record.get("expected")) is None:
        raise DatasetError(f"{location}的工具调用参考答案需要 name 和 arguments 对象。")
    raw_tools = record.get("tools")
    if raw_tools is not None and raw_tools != "":
        try:
            tools, names = parse_tools(raw_tools)
            wanted = parse_call(record.get("expected"))
            if fields.get("score_rule") != TOOL_CALL or wanted["name"] not in names:
                raise ValueError("需启用 tool_call，且工具定义包含参考工具。")
            fields["tools"] = canonical(tools)
            fields["tools"].encode("utf-8")
        except (ValueError, TypeError, RecursionError) as exc:
            raise DatasetError(f"{location}的 tools 不合法。{exc}") from exc
    value = record.get("required")
    if isinstance(value, str):
        value = value.strip().lower()
    if value is True or value in ("true", "1"):
        fields["required"] = True
    elif value is not None and value is not False and value not in ("false", "0", ""):
        raise DatasetError(f"{location}的 required 请填 true 或 false。")

    config = record.get("device_test")
    if isinstance(config, str):
        config = config.strip()
        if config:
            try:
                config = json.loads(config)
            except (ValueError, RecursionError) as exc:
                raise DatasetError(f"{location}的 device_test 需要填写 JSON 对象。") from exc
    if config is None or config == "":
        return fields
    keys = ("online", "alert_before", "alert_after")
    if not isinstance(config, dict) or set(config) != set(keys) or any(type(config[key]) is not bool for key in keys):
        raise DatasetError(f"{location}的 device_test 需要 online、alert_before、alert_after 三个布尔值。")
    expected = record.get("expected")
    if expected not in ACTIONS:
        raise DatasetError(f"{location}的设备测试参考答案要填写有效的提醒动作码。")
    reachable = ACTIONS[expected] if config["online"] else config["alert_before"]
    if config["alert_after"] != reachable:
        raise DatasetError(f"{location}的设备预期状态无法通过该动作达到。")
    fields["device_test"] = json.dumps({key: config[key] for key in keys})
    return fields


def load_dataset(content, filename, default_model="未命名模型", *, questions_only=False):
    try:
        source = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DatasetError("文件须使用 UTF-8 编码。") from exc

    extension = filename.lower().rsplit(".", 1)[-1]
    required = REQUIRED[:3] if questions_only else REQUIRED
    readers = {"csv": lambda value: read_csv(value, required), "jsonl": read_jsonl}
    if extension not in readers:
        raise DatasetError("文件扩展名须为 .csv 或 .jsonl。")

    records = []
    seen = set()
    for location, record in readers[extension](source):
        row = {}
        for name in required:
            value = record.get(name)
            selected_rule = record.get("score_rule")
            is_tool_case = isinstance(selected_rule, str) and selected_rule.strip() == TOOL_CALL
            if name in ("expected", "actual") and isinstance(value, dict) and is_tool_case:
                try:
                    value = canonical(value)
                except (ValueError, TypeError, RecursionError) as exc:
                    raise DatasetError(f"{location}的 {name} 不是有效 JSON。") from exc
            if not isinstance(value, str):
                raise DatasetError(f"{location}的 {name} 缺失或不是文本。")
            if name != "actual" and not value.strip():
                raise DatasetError(f"{location}的 {name} 不能为空。")
            try:
                value.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise DatasetError(f"{location}的 {name} 含有无效 Unicode 字符。") from exc
            row[name] = value
        for name, default in (("category", "未分类"), ("model", default_model)):
            if questions_only and name == "model":
                continue
            value = record.get(name)
            if value is not None and not isinstance(value, str):
                raise DatasetError(f"{location}的 {name} 必须是文本或留空。")
            row[name] = (value or "").strip() or default
            try:
                row[name].encode("utf-8")
            except UnicodeEncodeError as exc:
                raise DatasetError(f"{location}的 {name} 含有无效 Unicode 字符。") from exc
        row["id"] = row["id"].strip()
        key = row["id"] if questions_only else (row["model"], row["id"])
        if key in seen:
            if questions_only:
                raise DatasetError(f"{location}的题号重复（{key}）。请为每道题保留一行。")
            raise DatasetError(f"{location}的模型与 ID 组合重复（{key[0]} / {key[1]}）。")
        seen.add(key)
        if not questions_only:
            row["latency_ms"] = parse_latency(record, location)
            row.update(parse_run_fields(record, location))
        row.update(parse_question_options(record, location))
        records.append(row)

    if not records:
        raise DatasetError("文件没有可评测的样本。")
    result = pd.DataFrame.from_records(records)
    if not questions_only:
        result["latency_ms"] = result["latency_ms"].astype(float)
    for name in QUESTION_FIELDS:
        if name in result:
            result[name] = result[name].eq(True) if name == "required" else result[name].fillna("")
    return result


def normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def effective_rules(rows, rule, category_rules=None):
    if rule not in (EXACT, NORMALIZED):
        raise ValueError(f"Unknown rule: {rule}")
    per_case = rows.get("score_rule", pd.Series("", index=rows.index, dtype="string")).astype("string")
    per_category = rows["category"].map(category_rules or {}).astype("string")
    return per_case.mask(per_case.eq("")).fillna(per_category).fillna(rule)


def evaluate(rows, rule, category_rules=None):
    result = rows.drop(columns=["normalized_expected", "normalized_actual"], errors="ignore")
    result["rule"] = effective_rules(rows, rule, category_rules)
    exact = result["expected"] == result["actual"]
    result["rule_pass"] = exact
    result["rule_reason"] = exact.map({True: "原文完全一致", False: "原文存在字符差异"})
    mask = result["rule"].eq(NORMALIZED)
    if mask.any():
        result.loc[mask, "normalized_expected"] = result.loc[mask, "expected"].map(normalize)
        result.loc[mask, "normalized_actual"] = result.loc[mask, "actual"].map(normalize)
        passed = result.loc[mask, "normalized_expected"] == result.loc[mask, "normalized_actual"]
        result.loc[mask, "rule_pass"] = passed
        result.loc[mask & ~exact, "rule_reason"] = passed.map({
            True: "规范化后文本一致", False: "规范化后仍有差异",
        })
    result.loc[result["actual"].eq(""), "rule_reason"] = "模型返回空文本"
    for index, row in result.loc[result["rule"].eq(TOOL_CALL)].iterrows():
        passed, reason, kind = score_call(row["expected"], row["actual"])
        native = row.get("api_native_tool_calls")
        tools = row.get("tools")
        if isinstance(tools, str) and tools and pd.notna(native) and native != 1:
            passed, reason, kind = False, "本题要求一次原生工具调用，实际调用次数不同。", "工具调用错误"
        result.at[index, "rule_pass"] = passed
        result.at[index, "rule_reason"] = reason
        result.at[index, "rule_badcase"] = kind
    if "device_test" in result:
        for index, row in result.loc[result["device_test"].fillna("").ne("")].iterrows():
            fields = grade_device_test(json.loads(row["device_test"]), row["expected"], row["actual"])
            for name, value in fields.items():
                result.at[index, name] = value
            if not fields["device_pass"]:
                result.at[index, "rule_badcase"] = "指令执行失败"
    return result


def summarize(rows):
    measured = rows["latency_ms"].dropna()
    total = len(rows)
    passed = int(rows["rule_pass"].sum())
    return {
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "pass_rate": passed / total if total else None,
        "measured": len(measured),
        "mean_latency_ms": math.fsum(value / len(measured) for value in measured)
        if len(measured) else None,
    }


def grouped_summary(rows, key):
    return pd.DataFrame.from_records([
        {key: name, **summarize(group)}
        for name, group in rows.groupby(key, sort=True)
    ])


def compare_models(rows, model_a, model_b):
    keys = ["id", "input", "expected", "category", "rule"]
    keys.extend(name for name in ("checkpoints", "device_test", "tools") if name in rows)
    columns = keys + ["actual", "rule_pass"]
    blanks = {"checkpoints": "", "device_test": "", "tools": ""}
    left = rows.loc[rows["model"].eq(model_a), columns].fillna(blanks)
    right = rows.loc[rows["model"].eq(model_b), columns].fillna(blanks)
    pairs = left.merge(right, on=keys, validate="one_to_one", suffixes=("_a", "_b"))
    matching_ids = len(set(left["id"]) & set(right["id"]))
    coverage = {
        "a_total": len(left),
        "b_total": len(right),
        "a_only": len(left) - matching_ids,
        "b_only": len(right) - matching_ids,
        "conflicts": matching_ids - len(pairs),
    }
    return pairs, coverage


def attach_reviews(rows, reviews):
    result = rows.copy()
    labels = [
        reviews.get((model, case_id), (PENDING, "", ""))
        for model, case_id in zip(rows["model"], rows["id"])
    ]
    result[["semantic_review", "badcase_type", "review_note"]] = pd.DataFrame(
        [label[:3] for label in labels], index=result.index,
        columns=["semantic_review", "badcase_type", "review_note"],
    )
    result["optimization_note"] = [label[4] if len(label) > 4 else "" for label in labels]
    if "checkpoints" in result:
        result["checkpoints"] = result["checkpoints"].fillna("")
        result["checkpoint_review"] = [
            json.dumps({point: checked.get(point, CHECKPOINT_STATES[0]) for point in json.loads(points or "[]")},
                       ensure_ascii=False) if points else ""
            for points, checked in zip(result["checkpoints"], (label[3] if len(label) > 3 else {} for label in labels))
        ]
    return result


def failure_mask(rows):
    devices = rows.get("device_pass", pd.Series(index=rows.index, dtype=object))
    judge = rows.get("judge_verdict", pd.Series(index=rows.index, dtype=object))
    return ~rows["rule_pass"] | rows["semantic_review"].isin(INCOMPLETE_REVIEWS) | devices.eq(False) | judge.eq("fail")


def badcase_counts(rows):
    return Counter(value for value in rows.loc[failure_mask(rows), "badcase_type"] if value)


def export_csv(rows):
    result = rows.copy()
    text_columns = result.select_dtypes(include=["object", "string"]).columns
    for column in text_columns:
        result[column] = result[column].map(neutralize_formula)
    return result.to_csv(index=False).encode("utf-8-sig")


def export_jsonl(rows):
    return rows.to_json(orient="records", lines=True, force_ascii=False).encode("utf-8")


def neutralize_formula(value):
    if isinstance(value, str) and (
        value.startswith(("\t", "\r", "\n"))
        or value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠"))
    ):
        return "'" + value
    return value
