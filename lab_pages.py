import json
from uuid import uuid4

import pandas as pd
import streamlit as st

from api_runner import QUESTION_COLUMNS
from device_simulator import ACTIONS, RESULT_LABELS, CameraState, execute
from evaluation import DatasetError, QUESTION_FIELDS, export_csv, export_jsonl, load_dataset
from example_sets import EXAMPLE_SETS, load_example_set
from sidebar import BANK_MODE, open_workspace


DEVICE_MODES = ("不执行设备测试", "设备在线", "设备离线")
ALERT_LABELS = {True: "开启", False: "关闭"}


def question_frame(questions):
    if not questions:
        return pd.DataFrame(columns=QUESTION_COLUMNS)
    rows = pd.DataFrame(questions)
    for name in QUESTION_FIELDS:
        if name in rows:
            rows[name] = rows[name].eq(True) if name == "required" else rows[name].fillna("")
    return rows


def start_badcase_question(row):
    fields = {
        name: row[name] for name in QUESTION_COLUMNS + list(QUESTION_FIELDS)
        if name in row and pd.notna(row[name])
    }
    fields["id"] = f"{fields['id']}-回归"
    st.session_state["bank_prefill"] = {"draft": uuid4().hex, "row": {**fields, "required": True}}
    st.session_state["bank_focus"] = ""
    open_workspace(BANK_MODE)


def show_question_bank(store, demo_questions, rules):
    st.subheader("我的题库")
    st.caption("建立可重复运行的测试集。历史记录保留评测当时的题目与评分标准。")
    if "bank_collection_focus" in st.session_state:
        st.session_state["bank_collection"] = st.session_state.pop("bank_collection_focus")
    collection = st.selectbox("测试集", [""] + store.list_question_sets(),
                              format_func=lambda value: value or "默认题库", key="bank_collection")
    with st.expander("导入或新建测试集"):
        with st.form("new_collection", enter_to_submit=False):
            name = st.text_input("新测试集名称")
            if st.form_submit_button("新建测试集"):
                try:
                    st.session_state["bank_collection_focus"] = store.create_question_set(name)
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.rerun()
        upload = st.file_uploader("CSV 或 JSONL 题库", type=["csv", "jsonl"], key="bank_bulk_upload")
        if st.button("导入到当前测试集", disabled=upload is None):
            try:
                imported = load_dataset(upload.getvalue(), upload.name, questions_only=True)
                count = store.add_questions(imported.to_dict("records"), collection)
            except DatasetError as exc:
                st.error(str(exc))
            else:
                st.success(f"已新增 {count} 道题，保留 {len(imported) - count} 道已有题。")
        example = st.selectbox("场景样例", list(EXAMPLE_SETS))
        if st.button("复制场景样例到当前测试集"):
            st.success(f"已新增 {store.add_questions(load_example_set(example).to_dict('records'), collection)} 道题。")
    if st.button("复制内置智能硬件题目"):
        count = store.add_questions(demo_questions.to_dict("records"), collection)
        st.success(f"新增 {count} 道题。相同题号的已有题目已保留。")
    frame = question_frame(store.list_questions(collection))
    rows = {row["id"]: row for row in frame.to_dict("records")}
    if rows:
        display = frame[["id", "input", "category"]].assign(
            required=frame.get("required", False)
        ).rename(columns={"id": "题号", "input": "题目", "category": "场景", "required": "必测"})
        scenes = sorted(frame["category"].unique())
        selected = st.multiselect("按场景查看题目", scenes, placeholder="全部场景")
        st.dataframe(display.loc[frame["category"].isin(selected)] if selected else display,
                     hide_index=True, use_container_width=True)
        left, right = st.columns(2)
        left.download_button("下载题库 CSV", export_csv(frame), "ai_eval_question_bank.csv", "text/csv")
        right.download_button("下载题库 JSONL", export_jsonl(frame), "ai_eval_question_bank.jsonl", "application/x-ndjson")

    if "bank_focus" in st.session_state:
        st.session_state["bank_selection"] = st.session_state.pop("bank_focus")
    case_id = st.selectbox(
        "编辑题目", [""] + list(rows), key="bank_selection",
        format_func=lambda value: value or "新增题目",
    )
    draft = st.session_state.get("bank_prefill", {})
    row = rows[case_id] if case_id else draft.get("row", {})
    config = json.loads(row.get("device_test") or "{}")
    checkpoints = json.loads(row.get("checkpoints") or "[]")
    points_text = row["checkpoints"] if any("|" in point for point in checkpoints) else " | ".join(checkpoints)
    defaults = 1 if config.get("online") else 2 if config else 0
    with st.form(f"bank_question_{collection}_{case_id or draft.get('draft', 'new')}", enter_to_submit=False):
        case_number = st.text_input("题号", row.get("id", ""), disabled=bool(case_id))
        category = st.text_input("场景", row.get("category", ""))
        prompt = question_text("题目", row.get("input", ""))
        expected = question_text("参考答案", row.get("expected", ""))
        required = st.checkbox("标为必测题", value=bool(row.get("required", False)))
        options = {"": "沿用场景或默认规则", **rules}
        rule = st.selectbox("单题匹配规则", tuple(options), index=list(options).index(row.get("score_rule", "")),
                            format_func=options.get)
        points = st.text_input("人工检查要点", points_text,
                               placeholder="先解绑旧账号 | 再用新账号添加")
        tools = st.text_input("工具定义 JSON（选填）", row.get("tools", ""))
        device_mode = st.selectbox("虚拟摄像头测试", DEVICE_MODES, index=defaults)
        start_alert = st.checkbox("虚拟摄像头的初始提醒开启", value=config.get("alert_before", True))
        st.caption("使用设备测试时，参考答案填 ALERT_MOTION_ON 或 ALERT_MOTION_OFF。离线时预期提醒保持原状。")
        submitted = st.form_submit_button("保存题目", type="primary")
    if submitted:
        data = {
            "id": case_number, "input": prompt, "expected": expected, "category": category,
            "required": required, "score_rule": rule, "checkpoints": points, "tools": tools.strip(),
        }
        if device_mode != DEVICE_MODES[0]:
            online = device_mode == DEVICE_MODES[1]
            data["device_test"] = {
                "online": online, "alert_before": start_alert,
                "alert_after": ACTIONS.get(expected, False) if online else start_alert,
            }
        try:
            verified = load_dataset(json.dumps(data).encode(), "题目.jsonl", questions_only=True)
            saved = verified.iloc[0].to_dict()
            store.save_question(saved, update_id=case_id or None, collection=collection)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.session_state.pop("bank_prefill", None)
            st.session_state["bank_focus"] = saved["id"]
            st.session_state["bank_message"] = "题目已保存。"
            st.rerun()
    if case_id:
        with st.expander("删除这道题"):
            st.caption("此操作从当前题库移除这道题。之前的评测记录仍保留该题。")
            confirm = st.checkbox("确认从我的题库移除", key=f"remove_{case_id}")
            if st.button("删除题目", disabled=not confirm):
                store.delete_question(case_id, collection)
                st.session_state["bank_focus"] = ""
                st.session_state["bank_message"] = "题目已从当前题库删除。"
                st.rerun()
    if message := st.session_state.pop("bank_message", None):
        st.toast(message)


def question_text(label, value):
    if "\n" in value or "\r" in value:
        return st.text_area(label, value)
    return st.text_input(label, value)


def show_camera():
    st.subheader("虚拟摄像头")
    st.caption("用本机的虚拟设备验证提醒指令。每次执行从这里选择的初始状态开始。")
    first, second = st.columns(2)
    online = first.checkbox("设备在线", value=True)
    alert = second.checkbox("初始提醒已开启", value=True)
    action = st.selectbox("发送给摄像头的指令", ("ALERT_MOTION_OFF", "ALERT_MOTION_ON", "INVALID_ACTION"))
    if st.button("执行设备指令", type="primary"):
        after, result = execute(CameraState(online, alert), action)
        left, right = st.columns(2)
        left.metric("执行前的提醒", ALERT_LABELS[alert])
        right.metric("执行后的提醒", ALERT_LABELS[after.alert_enabled])
        st.info(RESULT_LABELS[result])
