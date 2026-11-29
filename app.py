import json
import sqlite3
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pandas as pd
import streamlit as st

from api_runner import (
    CUSTOM, MAX_QUESTIONS, PRESETS, QUESTION_COLUMNS, RETRY_LOCK, make_target,
    pending_questions, retry_api_batch, run_api_batch,
)
from device_simulator import RESULT_LABELS
from evaluation import (
    ACCEPTED, BADCASE_TYPES, CHECKPOINT_STATES, EXACT, NORMALIZED, PENDING, REJECTED,
    QUESTION_FIELDS, DatasetError, attach_reviews, badcase_counts, compare_models,
    effective_rules, evaluate, export_csv, failure_mask, grouped_summary, load_dataset, summarize,
)
from lab_pages import ALERT_LABELS, question_frame, show_camera, show_question_bank, start_badcase_question
from release_report import build_report, report_markdown
from run_history import COMPARABLE, IMPROVED, REGRESSED, UNCHANGED, RunStore, Snapshot, compare_runs
from sidebar import API_MODE, BANK_MODE, CAMERA_MODE, DEMO_MODE, FILE_MODE, HISTORY_MODE, open_workspace, show_navigation, show_rule


DEMO_FILE = Path(__file__).parent / "data" / "hardware_assistant_demo.jsonl"
RULES = {EXACT: "Exact match · 逐字匹配", NORMALIZED: "Normalized match · 规范化匹配"}
ALL = "全部样本"
FAILURES = "规则、语义或设备失败"
RULE_FAILURES = "仅筛选规则失败"
HUMAN_FAILURES = "仅筛选语义失败"
UNCLASSIFIED = "未标注"
TABLE_LABELS = {
    "id": "样本 ID", "model": "模型", "category": "场景", "input": "输入",
    "expected": "期望输出", "actual": "实际输出", "rule_pass": "规则通过",
    "rule_reason": "规则理由", "semantic_review": "人工语义",
    "badcase_type": "Badcase 主因", "review_note": "复核备注", "latency_ms": "延迟 (ms)",
    "total": "样本数", "passed": "通过数", "failed": "失败数", "pass_rate": "规则通过率",
    "measured": "实测覆盖数", "mean_latency_ms": "平均延迟 (ms)",
    "status": "调用状态", "error": "调用说明",
    "rule": "评分规则", "checkpoints": "人工检查要点", "change": "差异",
    "old_result": "基线规则结果", "new_result": "新版规则结果",
    "required": "必测", "verdict": "验收结果", "reason": "判定依据", "comparison": "与基线对比",
    "device_pass": "设备验收通过",
}


@st.cache_data(show_spinner=False)
def parse_file(content, filename, default_model="未命名模型"):
    return load_dataset(content, filename, default_model)


def demo_questions():
    demo = parse_file(DEMO_FILE.read_bytes(), DEMO_FILE.name)
    columns = QUESTION_COLUMNS + [name for name in QUESTION_FIELDS if name in demo]
    return demo.drop_duplicates("id")[columns]


def read_upload(upload, default_model="未命名模型"):
    try:
        return parse_file(upload.getvalue(), upload.name, default_model)
    except DatasetError as exc:
        raise DatasetError(f"{upload.name} · {exc}") from exc


def select_data(mode):
    if mode == DEMO_MODE:
        content = DEMO_FILE.read_bytes()
        return parse_file(content, DEMO_FILE.name), ("demo", sha256(content).hexdigest())
    if mode == FILE_MODE:
        st.subheader("导入单个文件")
        st.caption("上传包含 id、input、expected、actual 的 CSV 或 JSONL 文件。")
        with st.container(border=True):
            upload = st.file_uploader("上传测试集", type=["jsonl", "csv"])
        if upload is None:
            st.stop()
        return read_upload(upload), ("one", sha256(upload.getvalue()).hexdigest())

    st.subheader("比较两个文件")
    st.caption("分别上传两个模型的输出。使用相同的样本 ID 对齐同一道题。")
    left, right = st.columns(2)
    with left.container(border=True):
        st.markdown("**模型 A**")
        name_a = st.text_input("模型 A 名称", "模型 A").strip()
        first = st.file_uploader("上传模型 A 的输出", type=["jsonl", "csv"], key="file_a")
    with right.container(border=True):
        st.markdown("**模型 B**")
        name_b = st.text_input("模型 B 名称", "模型 B").strip()
        second = st.file_uploader("上传模型 B 的输出", type=["jsonl", "csv"], key="file_b")
    if first is None or second is None:
        st.stop()
    if not name_a or not name_b or name_a == name_b:
        raise DatasetError("请为两个文件填写不同的非空模型名称。")
    frames = []
    for upload, label in ((first, name_a), (second, name_b)):
        frame = read_upload(upload, label)
        if frame["model"].nunique() != 1:
            raise DatasetError(f"{upload.name} 含多个模型。请使用单文件模式或拆成单模型文件。")
        frames.append(frame.assign(model=label))
    fingerprint = (
        "two", name_a, name_b, sha256(first.getvalue()).hexdigest(),
        sha256(second.getvalue()).hexdigest(),
    )
    return pd.concat(frames, ignore_index=True), fingerprint


def show_table(rows):
    st.dataframe(rows.rename(columns=TABLE_LABELS), hide_index=True, use_container_width=True)


def select_category_rules(questions, settings):
    if questions is None or questions.empty:
        return {}
    options = {"": "沿用默认规则", **RULES}
    selected = {}
    with settings.expander("按场景设置规则"):
        st.caption("题目自带规则优先，其次使用场景规则，最后用默认规则。")
        for category in sorted(questions["category"].unique()):
            rule = st.selectbox(category, tuple(options), format_func=options.get, key=f"scene_{category}")
            if rule:
                selected[category] = rule
    return selected


def make_snapshot(run_id, source, config, plan, rows, failures):
    default, overrides = config["rule"], config["category_rules"]
    scored = evaluate(rows, default, overrides) if not rows.empty else rows
    plan = plan.assign(rule=effective_rules(plan, default, overrides))
    for column in QUESTION_FIELDS:
        if column in plan:
            plan[column] = plan[column].eq(True) if column == "required" else plan[column].fillna("")
    return Snapshot(run_id, source, config, plan, scored, failures)


def save_snapshot(store, snapshot, reviews):
    try:
        store.save(snapshot, reviews)
    except (sqlite3.Error, OSError):
        st.error("无法写入本地评测历史。当前结果仍可查看和导出。")
        return False
    return True


def show_api_failures(failures, expanded=False):
    if not failures.empty:
        st.warning(f"{len(failures)} 项调用失败或未发送，规则通过率仅统计收到的输出。")
        with st.expander("查看 API 调用记录", expanded=expanded):
            show_table(failures)
            st.download_button("下载 API 调用记录 CSV", export_csv(failures), "ai_eval_api_errors.csv", "text/csv")


def api_target_inputs(slot, provider, fixed_model=None):
    base_url, default_model = PRESETS[provider]
    if provider == CUSTOM:
        base_url = st.text_input(
            f"模型 {slot} 的 API 地址", placeholder="https://api.example.com/v1",
            help="填写支持 Chat Completions 的基础地址。远程服务使用 HTTPS。",
        )
    else:
        st.caption(f"接口地址 {base_url}" + (" · 非思考模式" if provider == "DeepSeek" else ""))
    model = st.text_input(
        f"模型 {slot} 的模型 ID", fixed_model or default_model, max_chars=200, disabled=fixed_model is not None,
    )
    key = st.text_input(
        f"模型 {slot} 的 API Key", type="password", autocomplete="off", key=f"api_key_{slot}_{provider}",
    )
    return slot, provider, model, base_url, key


def select_api_data(store, rule, settings):
    previous = st.session_state.get("api_run_snapshot")
    with st.expander("配置 API 自动评测", expanded=previous is None):
        sources = ("内置智能硬件题目", "上传题库文件", BANK_MODE)
        source = st.radio("题库来源", sources, horizontal=True)
        if source == sources[0]:
            questions = demo_questions()
        elif source == BANK_MODE:
            questions = question_frame(store.list_questions())
            if questions.empty:
                st.info("请先到左侧「我的题库」新增题目，或复制内置智能硬件题目。")
        else:
            upload = st.file_uploader("上传题库（CSV 或 JSONL）", type=["csv", "jsonl"])
            st.caption("题库需要 id、input、expected。category 可选，回答由 API 自动生成。")
            questions = None
            if upload is not None:
                try:
                    questions = load_dataset(upload.getvalue(), upload.name, questions_only=True)
                except DatasetError as exc:
                    st.error(str(exc))
        total = len(questions) if questions is not None else 0
        overrides = select_category_rules(questions, settings)
        left, right = st.columns(2)
        limit = left.number_input(
            "本次最多测试的题数", min_value=1, max_value=min(total or MAX_QUESTIONS, MAX_QUESTIONS),
            value=min(total or 3, 3),
        )
        count = right.radio("本次测试几个模型", (1, 2), horizontal=True)
        providers = [left.selectbox("模型 A 的服务商", tuple(PRESETS))]
        if count == 2:
            providers.append(right.selectbox("模型 B 的服务商", tuple(PRESETS), index=1))
        st.caption(f"将按题库顺序每个模型最多发 {limit} 道题，本次合计最多 {limit * count} 次请求。")
        st.caption("云端 API 可能收费。程序会发送题目文本，参考答案留在本机。")
        chosen = questions.head(limit) if questions is not None else None
        omitted = []
        if questions is not None and "required" in questions:
            outside = questions.iloc[limit:]
            omitted = outside.loc[outside["required"], "id"].tolist()
            if omitted:
                st.warning(f"题数上限之外还有 {len(omitted)} 道必测题，报告会标记为待补测。")
        with st.form("api_settings", enter_to_submit=False):
            inputs = []
            columns = st.columns(count)
            for column, slot, provider in zip(columns, ("A", "B"), providers):
                with column:
                    inputs.append(api_target_inputs(slot, provider))
            output_tokens = st.number_input(
                "每次回答的生成上限（tokens）", 128, 4096, 1024, step=128,
                help="数值越大，模型可以生成的内容越长，部分模型的推理也占用这项额度。",
            )
            submitted = st.form_submit_button("开始 API 评测", type="primary", disabled=not total)
        if submitted:
            try:
                targets = [make_target(*values) for values in inputs]
                progress = st.progress(0.0, text="正在调用模型 API")
                rows, failures = run_api_batch(
                    chosen, targets, output_tokens,
                    progress=lambda done, size: progress.progress(done / size, text=f"已处理 {done} / {size} 项"),
                )
            except ValueError as exc:
                st.error(str(exc))
            else:
                plan = pd.concat(
                    [chosen.assign(model=target.label) for target in targets], ignore_index=True
                )
                config = {
                    "rule": rule, "category_rules": overrides, "question_source": source,
                    "output_tokens": output_tokens, "omitted_required": omitted,
                    "models": [{"name": target.label, "provider": target.provider, "model_id": target.model}
                               for target in targets],
                }
                snapshot = make_snapshot(uuid4().hex, API_MODE, config, plan, rows, failures)
                previous = (snapshot, save_snapshot(store, snapshot, {}))
                st.session_state["api_run_snapshot"] = previous
    if previous is None:
        st.info("先配置模型和 API Key，再点击「开始 API 评测」。")
        st.stop()
    snapshot, saved = previous
    st.caption(f"最近一次运行 · 收到 {len(snapshot.rows)} / {len(snapshot.plan)} 条模型输出。")
    show_api_failures(snapshot.failures, expanded=snapshot.rows.empty)
    return snapshot, saved


def show_breakdown(rows, key):
    table = grouped_summary(rows, key)
    table["pass_rate"] = table["pass_rate"].map("{:.1%}".format)
    if not table["measured"].any():
        table = table.drop(columns=["measured", "mean_latency_ms"])
    else:
        table["mean_latency_ms"] = table["mean_latency_ms"].round(1)
    show_table(table)


def show_overview(rows):
    stats = summarize(rows)
    reviews = rows["semantic_review"].value_counts()
    accepted, rejected = int(reviews.get(ACCEPTED, 0)), int(reviews.get(REJECTED, 0))
    columns = st.columns(5 if stats["measured"] else 4)
    columns[0].metric("样本数", stats["total"])
    columns[1].metric("规则通过率", f"{stats['pass_rate']:.1%}" if stats["total"] else "—")
    columns[2].metric("规则失败", stats["failed"])
    columns[3].metric("人工已复核", f"{accepted + rejected} / {stats['total']}")
    if stats["measured"]:
        columns[4].metric("平均实测延迟", f"{stats['mean_latency_ms']:.1f} ms")
        st.caption(f"实测覆盖 {stats['measured']} / {stats['total']} 条。")
    st.caption(f"人工语义通过 {accepted} 条 · 语义失败 {rejected} 条。")
    if rows.empty:
        return
    st.subheader("场景通过率")
    show_breakdown(rows, "category")
    types = badcase_counts(rows)
    if types:
        st.subheader("已标注 Badcase 主因")
        show_table(pd.DataFrame(types.most_common(), columns=["Badcase 主因", "样本数"]))


def show_comparison(rows):
    st.subheader("模型分组")
    st.caption("分组表包含各模型在当前范围的全部输出。向下查看同题对比。")
    show_breakdown(rows, "model")
    models = sorted(rows["model"].unique())
    if len(models) < 2:
        return
    st.subheader("同题对比")
    left, right = st.columns(2)
    name_a = left.selectbox("基线模型", models)
    name_b = right.selectbox("待对比模型", [model for model in models if model != name_a])
    pairs, coverage = compare_models(rows, name_a, name_b)
    st.caption(
        f"配对 {len(pairs)} 题 · {name_a} 共 {coverage['a_total']} 题（独有 {coverage['a_only']}）"
        f" · {name_b} 共 {coverage['b_total']} 题（独有 {coverage['b_only']}）"
        f" · 同 ID 但题目或评分标准不一致 {coverage['conflicts']} 题"
    )
    if pairs.empty:
        st.info("当前范围没有可配对的题目。")
        return
    show_table(pd.DataFrame([
        {"model": name_a, "通过 / 配对": f"{pairs['rule_pass_a'].sum()} / {len(pairs)}",
         "规则通过率": f"{pairs['rule_pass_a'].mean():.1%}"},
        {"model": name_b, "通过 / 配对": f"{pairs['rule_pass_b'].sum()} / {len(pairs)}",
         "规则通过率": f"{pairs['rule_pass_b'].mean():.1%}"},
    ]))
    if st.checkbox("只显示规则结果有分歧的题目"):
        pairs = pairs.loc[pairs["rule_pass_a"].ne(pairs["rule_pass_b"])]
    show_table(pairs.rename(columns={
        "actual_a": "基线输出", "actual_b": "对比输出",
        "rule_pass_a": "基线通过", "rule_pass_b": "对比通过",
    }))


def review_sample(rows, scope, save_review):
    if rows.empty:
        return
    st.subheader("复核一条样本")
    index = st.selectbox(
        "选择样本", rows.index.tolist(), key=f"sample_selector_{scope}",
        format_func=lambda item: f"{rows.at[item, 'model']} / {rows.at[item, 'id']}",
    )
    row = rows.loc[index]
    st.markdown("**用户输入**")
    st.text(row["input"])
    expected, actual = st.columns(2)
    for column, title, field in (
        (expected, "期望输出", "expected"), (actual, "实际输出", "actual")
    ):
        with column:
            st.markdown(f"**{title}**")
            st.code(repr(row[field]), language=None)
    verdict = "通过" if row["rule_pass"] else "失败"
    st.caption(f"{RULES[row['rule']]} · {verdict} · {row['rule_reason']}")
    if pd.notna(row.get("device_result")):
        device_label = "通过" if row["device_pass"] else "失败"
        st.caption(f"虚拟摄像头验收 {device_label} · {RESULT_LABELS[row['device_result']]}"
                   f" · 执行后提醒{ALERT_LABELS[row['device_alert_after']]}")
    if bool(failure_mask(rows.loc[[index]]).iloc[0]):
        st.button("复制此题到我的题库，标为必测", on_click=start_badcase_question, args=(row.to_dict(),))
    finish_reason = row.get("api_finish_reason")
    if finish_reason == "length":
        st.warning("模型达到生成上限，回答可能被截断。")
    elif finish_reason and finish_reason != "stop":
        st.caption(f"API 返回的结束原因 · {finish_reason}")
    if row["rule"] == NORMALIZED:
        with st.expander("查看规范化后的文本"):
            st.text(f"期望 {row['normalized_expected']!r}")
            st.text(f"实际 {row['normalized_actual']!r}")
    key = (row["model"], row["id"])
    form_key = sha256(repr((scope, key)).encode("utf-8")).hexdigest()
    with st.form(f"review_{form_key}"):
        statuses = (PENDING, ACCEPTED, REJECTED)
        status = st.radio(
            "人工语义判断", statuses, index=statuses.index(row["semantic_review"]), horizontal=True
        )
        checked = {}
        points = json.loads(row.get("checkpoint_review") or "{}")
        if points:
            st.markdown("**逐项检查**")
            for index, (point, previous) in enumerate(points.items()):
                st.text(point)
                checked[point] = st.radio(
                    f"要点 {index + 1}", CHECKPOINT_STATES, index=CHECKPOINT_STATES.index(previous),
                    horizontal=True, label_visibility="collapsed", key=f"point_{form_key}_{index}",
                )
        types = ("",) + BADCASE_TYPES
        case_type = st.selectbox(
            "Badcase 主因", types, index=types.index(row["badcase_type"]),
            format_func=lambda label: label or UNCLASSIFIED,
        )
        note = st.text_input("复核备注", row["review_note"], max_chars=2000)
        if st.form_submit_button("保存标注", type="primary"):
            values = (status, case_type, note, checked) if points else (status, case_type, note)
            if save_review(key, values):
                st.session_state["review_saved"] = True
                st.rerun()


def show_cases(rows, scope_key, save_review, persisted):
    st.subheader("筛选与导出")
    left, right = st.columns(2)
    scope = left.selectbox("样本范围", (ALL, FAILURES, RULE_FAILURES, HUMAN_FAILURES))
    types = right.multiselect("Badcase 主因", (UNCLASSIFIED,) + BADCASE_TYPES, placeholder="全部主因")
    if scope == FAILURES:
        rows = rows.loc[failure_mask(rows)]
    elif scope == RULE_FAILURES:
        rows = rows.loc[~rows["rule_pass"]]
    elif scope == HUMAN_FAILURES:
        rows = rows.loc[rows["semantic_review"].eq(REJECTED)]
    if types:
        rows = rows.loc[rows["badcase_type"].replace("", UNCLASSIFIED).isin(types)]
    if rows.empty:
        st.info("当前筛选没有匹配样本。")
        return
    storage = "标注保存到本地历史。" if persisted else "标注保存在当前会话，可将整轮保存到历史。"
    st.caption(f"{len(rows)} 条样本 · {storage}")
    columns = ["model", "id", "category", "rule", "rule_pass", "rule_reason", "semantic_review", "badcase_type"]
    if "device_pass" in rows:
        columns.append("device_pass")
    show_table(rows[columns])
    st.download_button("下载当前结果 CSV", export_csv(rows), "ai_eval_results.csv", "text/csv")
    review_sample(rows, scope_key, save_review)


def persist_review(store, run_id, key, values):
    try:
        store.save_review(run_id, key, values)
    except (sqlite3.Error, OSError):
        st.error("标注写入失败。请检查本地评测历史是否可写后重试。")
        return False
    return True


def show_results(rows, scope, save_review, persisted):
    overview, cases, comparison = st.tabs(("评测总览", "样本与 Badcase", "模型对比"))
    with overview:
        show_overview(rows)
    with cases:
        show_cases(rows, scope, save_review, persisted)
    with comparison:
        if rows.empty:
            st.info("当前模型和场景范围没有样本。")
        else:
            show_comparison(rows)


def run_label(entry):
    timestamp = entry["created_at"].replace("T", " ")
    coverage = f"{entry['answered_count']}/{entry['planned_count']} 条回答"
    names = entry["model_names"]
    models = f" · {' / '.join(names[:2])}" if names else ""
    if len(names) > 2:
        models += f" 等 {len(names)} 个模型"
    return f"{timestamp} · {entry['source']}{models} · {coverage} · {entry['run_id'][:8]}"


def show_history_comparison(store, labels):
    if len(labels) < 2:
        st.info("保存两轮评测后，可以在这里逐题对比。")
        return
    left, right = st.columns(2)
    run_ids = list(labels)
    old_id = left.selectbox("基线记录", run_ids, index=1, format_func=labels.get)
    new_id = right.selectbox("新版记录", [run_id for run_id in run_ids if run_id != old_id], format_func=labels.get)
    baseline, candidate = store.load(old_id), store.load(new_id)
    old_model = left.selectbox("基线记录中的模型", sorted(baseline.plan["model"].unique()))
    new_model = right.selectbox("新版记录中的模型", sorted(candidate.plan["model"].unique()))
    changes = compare_runs(baseline, old_model, candidate, new_model)
    summary = st.columns(4)
    summary[0].metric("可比题数", sum(item["change"] in COMPARABLE for item in changes))
    for column, status in zip(summary[1:], (IMPROVED, REGRESSED, UNCHANGED)):
        column.metric(status, sum(item["change"] == status for item in changes))
    st.caption("差异按保存时的规则结果计算。题目或评分标准变化、缺少回答的样本单独列出。")
    options = list(dict.fromkeys(item["change"] for item in changes))
    selected = st.multiselect("筛选差异", options, placeholder="所有差异")
    visible = [item for item in changes if not selected or item["change"] in selected]
    fields = ("id", "category", "change", "old_result", "new_result")
    show_table(pd.DataFrame([{field: item[field] for field in fields} for item in visible]))
    by_id = {item["id"]: item for item in visible}
    case_id = st.selectbox("查看两版回答", list(by_id))
    comparison = by_id[case_id]
    detail_columns = st.columns(2)
    for prefix, column, title in zip(("old", "new"), detail_columns, ("基线", "新版")):
        with column:
            st.markdown(f"**{title}**")
            case = comparison[f"{prefix}_case"]
            answer = comparison[f"{prefix}_answer"]
            error = comparison[f"{prefix}_error"]
            if case:
                st.text(f"输入  {case['input']}")
                st.text(f"期望  {case['expected']}")
                st.caption(RULES[case["rule"]])
            if answer:
                st.code(repr(answer["actual"]), language=None)
                st.caption(answer["rule_reason"])
            else:
                st.caption(error["error"] if error else "这一轮没有此题。")


def focus_history(run_id):
    st.session_state["history_focus"] = run_id
    open_workspace(HISTORY_MODE)


def show_api_retry(store, snapshot, entries):
    pending = pending_questions(snapshot)
    if not pending or not snapshot.config.get("output_tokens"):
        return
    with st.expander("仅重试未取得回答的题"):
        child_id = next((entry["run_id"] for entry in entries if entry["retry_of"] == snapshot.run_id), None)
        if child_id:
            st.caption("这轮已生成重试记录。若仍有未完成的题，请从该记录继续。")
            st.button("打开重试记录", on_click=focus_history, args=(child_id,))
            return
        draft_key = f"unsaved_retry_{snapshot.run_id}"
        unsaved = st.session_state.get(draft_key)
        if unsaved is not None:
            if st.button("保存本次重试结果到历史") and save_snapshot(store, unsaved, store.reviews(snapshot.run_id)):
                st.session_state.pop(draft_key)
                st.session_state["history_focus"] = unsaved.run_id
                st.rerun()
            if not unsaved.rows.empty:
                st.download_button("下载本次重试后的回答 CSV", export_csv(unsaved.rows), "retry_results.csv")
            return
        models = [model for model in snapshot.config["models"] if model["name"] in pending]
        total = sum(len(questions) for questions in pending.values())
        st.caption(f"最多重新发 {total} 项，只补调用失败或未发送的题。成功取得的回答、标注和原始记录会保留。")
        with st.form(f"retry_{snapshot.run_id}", enter_to_submit=False):
            inputs = [
                api_target_inputs(model["name"].split(" · ", 1)[0], model["provider"], model["model_id"])
                for model in models
            ]
            submitted = st.form_submit_button("开始重试", type="primary")
        if submitted:
            with RETRY_LOCK:
                existing = next(
                    (entry["run_id"] for entry in store.list_runs() if entry["retry_of"] == snapshot.run_id), None
                )
                if existing:
                    st.session_state["history_focus"] = existing
                    st.rerun()
                try:
                    targets = [make_target(*values) for values in inputs]
                    progress = st.progress(0.0, text="正在重试")
                    rows, failures = retry_api_batch(
                        snapshot, targets, lambda done, size: progress.progress(done / size, text=f"已处理 {done}/{size}"),
                    )
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    config = {**snapshot.config, "retry_of": snapshot.run_id}
                    result = make_snapshot(uuid4().hex, "API 失败重试", config, snapshot.plan, rows, failures)
                    if save_snapshot(store, result, store.reviews(snapshot.run_id)):
                        st.session_state["history_focus"] = result.run_id
                        st.rerun()
                    st.session_state[draft_key] = result


def show_release(store, labels):
    run_ids = list(labels)
    left, right = st.columns(2)
    run_id = left.selectbox("验收评测记录", run_ids, format_func=labels.get)
    run = store.load(run_id)
    model = left.selectbox("验收模型", sorted(run.plan["model"].unique()))
    baseline_id = right.selectbox(
        "可选对比基线", [""] + [other for other in run_ids if other != run_id],
        format_func=lambda value: labels.get(value, "仅验收本轮"),
    )
    baseline = None
    baseline_model = None
    if baseline_id:
        previous = store.load(baseline_id)
        baseline_model = right.selectbox("基线验收模型", sorted(previous.plan["model"].unique()))
        baseline = (previous, baseline_model, store.reviews(baseline_id))
    report = build_report(run, model, store.reviews(run_id), baseline)
    st.subheader(report["decision"])
    metrics = st.columns(3)
    metrics[0].metric("必测通过", f"{report['required_passed']} / {report['required_count']}")
    metrics[1].metric("待补测题数", report["pending_count"] + len(report["omitted"]))
    metrics[2].metric("退步题数", report["regressions"] if baseline else "—")
    if baseline:
        st.caption(f"有 {report['comparable']} 题满足同题、同标准且两轮均有验收结论。")
    if report["omitted"]:
        st.warning("本轮题数上限未纳入的必测题 · " + "、".join(report["omitted"]))
    st.caption("报告使用当前人工标注。配置了人工要点的题按要点验收，虚拟设备失败或人工语义失败会阻止该题通过。")
    show_table(pd.DataFrame(report["rows"]))
    st.download_button(
        "下载发布验收报告", report_markdown(report, run_id, model, baseline_id, baseline_model).encode("utf-8"),
        f"release_acceptance_{run_id[:8]}.md", "text/markdown",
    )


def show_history(store):
    entries = store.list_runs()
    st.subheader("评测历史")
    if not entries:
        st.info("API 运行自动保存。演示与导入可点击「保存当前评测到历史」。")
        return
    labels = {entry["run_id"]: run_label(entry) for entry in entries}
    open_tab, diff_tab, release_tab = st.tabs(("查看记录", "对比两轮", "发布验收报告"))
    with open_tab:
        if "history_focus" in st.session_state:
            st.session_state["history_open"] = st.session_state.pop("history_focus")
        run_id = st.selectbox("打开评测记录", list(labels), format_func=labels.get, key="history_open")
        snapshot = store.load(run_id)
        st.caption(f"来源 {snapshot.source} · 默认规则 {RULES[snapshot.config['rule']]}。")
        if snapshot.config.get("output_tokens"):
            st.caption(f"题库 {snapshot.config['question_source']} · 生成上限 {snapshot.config['output_tokens']} tokens。")
        overrides = snapshot.config.get("category_rules", {})
        if overrides:
            st.caption("场景规则 · " + "，".join(f"{category}（{RULES[rule]}）" for category, rule in overrides.items()))
        show_api_failures(snapshot.failures, expanded=snapshot.rows.empty)
        show_api_retry(store, snapshot, entries)
        if not snapshot.rows.empty:
            rows = attach_reviews(snapshot.rows, store.reviews(run_id))
            show_results(rows, run_id, lambda key, values: persist_review(store, run_id, key, values), True)
    with diff_tab:
        show_history_comparison(store, labels)
    with release_tab:
        show_release(store, labels)


def main():
    st.set_page_config(page_title="AI Eval Lab", layout="wide")
    st.title("AI Eval Lab")
    st.caption("导入回答或通过 API 收集回答，检查规则通过率并复核失败样本。")
    mode = show_navigation()
    store = RunStore()
    if st.session_state.pop("review_saved", False):
        st.toast("标注已保存")
    if mode in (BANK_MODE, HISTORY_MODE, CAMERA_MODE):
        try:
            if mode == BANK_MODE:
                show_question_bank(store, demo_questions(), RULES)
            elif mode == HISTORY_MODE:
                show_history(store)
            else:
                show_camera()
        except (sqlite3.Error, OSError):
            st.error("无法读写本地题库或评测历史。请检查项目目录是否可读写。")
        return
    settings = st.sidebar.container(key="workspace_settings")
    rule = show_rule(settings)
    try:
        if mode == API_MODE:
            api_snapshot, saved = select_api_data(store, rule, settings)
            dataset, plan = api_snapshot.rows, api_snapshot.plan
            dataset_key = ("api", api_snapshot.run_id)
            config = {**api_snapshot.config, "rule": rule}
            failures = api_snapshot.failures
            automatic_id = api_snapshot.run_id if saved and api_snapshot.config == config else None
        else:
            dataset, dataset_key = select_data(mode)
            plan = dataset[["id", "input", "expected", "model", "category"]
                           + [name for name in QUESTION_FIELDS if name in dataset]]
            config = {
                "rule": rule, "category_rules": select_category_rules(plan, settings),
                "models": [{"name": model} for model in sorted(plan["model"].unique())],
            }
            failures = pd.DataFrame()
            automatic_id = None
    except DatasetError as exc:
        st.error(str(exc))
        st.stop()
    if dataset_key != st.session_state.get("dataset_key"):
        st.session_state["reviews"] = {}
        st.session_state["dataset_key"] = dataset_key
        for key in ("model_filter", "category_filter", "live_history"):
            st.session_state.pop(key, None)
    if dataset_key[0] == "demo":
        st.info("内置演示 · 样本和两组回答均为人工编写示例。")
    view_key = (dataset_key, rule, tuple(config["category_rules"].items()))
    view_history = st.session_state.get("live_history")
    run_id = view_history[1] if view_history and view_history[0] == view_key else automatic_id
    reviews = st.session_state["reviews"]
    if not run_id and st.button("保存当前评测到历史"):
        snapshot = make_snapshot(uuid4().hex, mode, config, plan, dataset, failures)
        if save_snapshot(store, snapshot, reviews):
            run_id = snapshot.run_id
            st.session_state["live_history"] = (view_key, run_id)
    if run_id:
        st.caption("本轮已保存到评测历史。")
        st.button("在评测历史中查看本轮", on_click=focus_history, args=(run_id,))
        try:
            reviews = store.reviews(run_id)
        except (sqlite3.Error, OSError):
            st.error("暂时无法读取本轮已保存的标注。")
    if dataset.empty:
        return

    def save_live_review(key, values):
        if run_id and not persist_review(store, run_id, key, values):
            return False
        st.session_state["reviews"][key] = values
        return True

    with settings.expander("筛选当前结果"):
        models = st.multiselect(
            "筛选模型", sorted(dataset["model"].unique()), key="model_filter", placeholder="全部模型"
        )
        categories = st.multiselect(
            "筛选场景", sorted(dataset["category"].unique()), key="category_filter", placeholder="全部场景"
        )
    if models:
        dataset = dataset.loc[dataset["model"].isin(models)]
    if categories:
        dataset = dataset.loc[dataset["category"].isin(categories)]
    rows = attach_reviews(evaluate(dataset, rule, config["category_rules"]), reviews)
    scope = sha256(repr(view_key).encode("utf-8")).hexdigest()
    show_results(rows, scope, save_live_review, bool(run_id))


if __name__ == "__main__":
    main()
