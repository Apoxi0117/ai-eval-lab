import json
import re


TOOL_CALL = "tool_call"


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def parse_call(raw):
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
        if not (
            isinstance(value, dict) and set(value) == {"name", "arguments"}
            and isinstance(value["name"], str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", value["name"])
            and isinstance(value["arguments"], dict)
        ):
            return None
        canonical(value).encode("utf-8")
        return value
    except (ValueError, TypeError, RecursionError):
        return None


def score_call(expected, actual):
    wanted, received = parse_call(expected), parse_call(actual)
    if wanted is None:
        return False, "参考工具调用需要包含 name 和 arguments。", "格式约束"
    if received is None:
        return False, "未返回单个可识别的工具调用。", "工具调用错误"
    if wanted["name"] != received["name"]:
        return False, f"预期工具 {wanted['name']}，实际调用 {received['name']}。", "工具调用错误"
    if canonical(wanted["arguments"]) != canonical(received["arguments"]):
        return False, "工具名正确，参数字段、值或类型不同。", "参数提取错误"
    return True, "工具名与参数均一致。", ""


def parse_tools(raw):
    schema = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(schema, list) or not 1 <= len(schema) <= 8:
        raise ValueError("tools 需包含 1 至 8 个函数定义。")
    names = set()
    for tool in schema:
        fn = tool.get("function") if isinstance(tool, dict) and tool.get("type") == "function" else None
        if not isinstance(fn, dict) or parse_call({"name": fn.get("name"), "arguments": {}}) is None:
            raise ValueError("tools 只接受带有效名称的 function 定义。")
        if fn["name"] in names or not isinstance(fn.get("parameters"), dict):
            raise ValueError("工具名称需要唯一，并提供 parameters 对象。")
        names.add(fn["name"])
    return schema, names


def tool_output(calls):
    result = []
    for raw in calls:
        function = raw["function"]
        arguments = function["arguments"]
        try:
            arguments = json.loads(arguments) if isinstance(arguments, str) else arguments
        except ValueError:
            pass
        result.append({"name": function["name"], "arguments": arguments})
    return canonical(result[0] if len(result) == 1 else result)
