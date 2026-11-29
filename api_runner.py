from dataclasses import dataclass, field
from ipaddress import ip_address
from threading import Lock
from time import perf_counter
from urllib.parse import urlsplit, urlunsplit

import pandas as pd
import requests

from evaluation import QUESTION_FIELDS


CUSTOM = "自定义兼容 API"
PRESETS = {
    "OpenAI": ("https://api.openai.com/v1", "gpt-4.1-mini"),
    "DeepSeek": ("https://api.deepseek.com", "deepseek-flash"),
    CUSTOM: ("", ""),
}
QUESTION_COLUMNS = ["id", "input", "expected", "category"]
MAX_QUESTIONS = 10
MAX_INPUT_CHARS = 8000
RETRY_LOCK = Lock()


class ApiCallError(Exception):
    def __init__(self, message, *, stop_target=False):
        super().__init__(message)
        self.stop_target = stop_target


@dataclass(frozen=True)
class ApiTarget:
    label: str
    provider: str
    model: str
    endpoint: str
    key: str = field(repr=False)


def make_target(slot, provider, model, base_url, key):
    model, key = model.strip(), key.strip()
    base_url = base_url.strip() if provider == CUSTOM else PRESETS[provider][0]
    if not model:
        raise ValueError(f"请填写模型 {slot} 的模型 ID。")
    try:
        url = urlsplit(base_url)
        host = url.hostname
        url.port  # Validate the port before sending the batch.
    except ValueError:
        raise ValueError(f"模型 {slot} 的 API 地址格式有误。") from None
    if (
        not host or url.username is not None or url.password is not None
        or "?" in base_url or "#" in base_url
        or any(char.isspace() or ord(char) < 32 or char == "\\" for char in base_url)
    ):
        raise ValueError(f"模型 {slot} 需要填写不含凭据、查询参数的 API 地址。")
    try:
        loopback = ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    if url.scheme != "https" and not (url.scheme == "http" and loopback):
        raise ValueError(f"模型 {slot} 的远程 API 需要 HTTPS。本机服务可使用 HTTP。")
    if (provider != CUSTOM or not loopback) and not key:
        raise ValueError(f"请填写模型 {slot} 的 API Key。")
    if any(ord(char) < 33 or ord(char) > 126 for char in key):
        raise ValueError(f"模型 {slot} 的 API Key 格式有误，请重新复制。")
    path = url.path.rstrip("/")
    if not path.endswith("/chat/completions"):
        path += "/chat/completions"
    endpoint = urlunsplit((url.scheme, url.netloc, path, "", ""))
    return ApiTarget(f"{slot} · {provider} / {model}", provider, model, endpoint, key)


def request_reply(session, target, prompt, output_tokens):
    token_field = "max_completion_tokens" if target.provider == "OpenAI" else "max_tokens"
    payload = {
        "model": target.model,
        "messages": [{"role": "user", "content": prompt}],
        token_field: output_tokens,
        "stream": False,
    }
    if target.provider == "DeepSeek":
        payload["thinking"] = {"type": "disabled"}
    headers = {"Authorization": f"Bearer {target.key}"} if target.key else {}
    start = perf_counter()
    try:
        response = session.post(
            target.endpoint, json=payload, headers=headers, timeout=(5, 30), allow_redirects=False
        )
    except requests.Timeout:
        raise ApiCallError("请求超时。", stop_target=True) from None
    except requests.RequestException:
        raise ApiCallError("无法连接 API，请检查地址或网络。", stop_target=True) from None
    elapsed = (perf_counter() - start) * 1000
    status = response.status_code
    if not 200 <= status < 300:
        explanations = {
            400: "请检查模型 ID、接口格式和请求参数。",
            401: "请检查 API Key。",
            402: "请检查 API 账户余额。",
            403: "请检查 API Key 和账户权限。",
            404: "请检查 API 地址与模型 ID。",
            429: "请检查调用限额、余额或请求频率。",
        }
        hint = explanations.get(status, "请检查服务状态和接口配置。")
        raise ApiCallError(f"HTTP {status}。{hint}", stop_target=300 <= status < 500)

    try:
        choice = response.json()["choices"][0]
        message = choice["message"]
        reason = choice.get("finish_reason") or ""
        content = message["content"] if "content" in message else message["refusal"]
        if content is None:
            content = message.get("refusal") or ""
        if not isinstance(content, str) or not isinstance(reason, str):
            raise TypeError("Text reply required")
        content.encode("utf-8")
        reason.encode("utf-8")
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
        raise ApiCallError("API 返回格式有误，无法读取 Chat Completions 文本回答。", stop_target=True) from None
    return content, elapsed, reason


def run_api_batch(questions, targets, output_tokens, progress=None):
    if not 1 <= len(questions) <= MAX_QUESTIONS or not 1 <= len(targets) <= 2:
        raise ValueError("每次评测请选择 1 到 10 道题和 1 到 2 个模型。")
    if questions["input"].str.len().gt(MAX_INPUT_CHARS).any():
        raise ValueError(f"单个问题最多支持 {MAX_INPUT_CHARS} 个字符。")
    rows, failures = [], []
    total = len(questions) * len(targets)
    completed = 0
    columns = QUESTION_COLUMNS + [name for name in QUESTION_FIELDS if name in questions]
    cases = questions[columns].to_dict("records")
    for target in targets:
        with requests.Session() as session:
            # An implicit .netrc entry must never override the key supplied in the form.
            session.trust_env = False
            skip = False
            for case in cases:
                identity = {"model": target.label, "id": case["id"]}
                if skip:
                    failures.append({**identity, "status": "未发送", "error": "该模型前序调用中断。"})
                else:
                    try:
                        actual, elapsed, reason = request_reply(session, target, case["input"], output_tokens)
                        rows.append({
                            **case, **identity, "actual": actual, "latency_ms": elapsed,
                            "api_finish_reason": reason,
                        })
                    except ApiCallError as exc:
                        failures.append({**identity, "status": "调用失败", "error": str(exc)})
                        skip = exc.stop_target
                completed += 1
                if progress:
                    progress(completed, total)
    return pd.DataFrame(rows), pd.DataFrame(failures)


def pending_questions(snapshot):
    answered = set(zip(snapshot.rows.get("model", ()), snapshot.rows.get("id", ())))
    pending = {}
    for row in snapshot.failures.to_dict("records"):
        key = (row["model"], row["id"])
        if key not in answered and row["status"] in ("调用失败", "未发送"):
            pending.setdefault(row["model"], set()).add(row["id"])
    return {
        model: snapshot.plan.loc[snapshot.plan["model"].eq(model) & snapshot.plan["id"].isin(ids)]
        for model, ids in pending.items()
    }


def retry_api_batch(snapshot, targets, progress=None):
    pending = pending_questions(snapshot)
    if len(targets) != len(pending) or {target.label for target in targets} != set(pending):
        raise ValueError("请为所有待补测的模型填写 API 配置。")
    rows = [snapshot.rows]
    failures = []
    replayed = set()
    completed, total = 0, sum(len(questions) for questions in pending.values())
    for target in targets:
        questions = pending[target.label]
        new_rows, new_failures = run_api_batch(
            questions, [target], snapshot.config["output_tokens"],
            progress=(lambda count, size: progress(completed + count, total)) if progress else None,
        )
        rows.append(new_rows)
        failures.append(new_failures)
        replayed.update((target.label, case_id) for case_id in questions["id"])
        completed += len(questions)
    remaining = [
        row for row in snapshot.failures.to_dict("records") if (row["model"], row["id"]) not in replayed
    ]
    return pd.concat(rows, ignore_index=True), pd.concat([pd.DataFrame(remaining), *failures], ignore_index=True)
