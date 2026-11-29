from pathlib import Path

import streamlit as st

from evaluation import EXACT, NORMALIZED


DEMO_MODE = "内置演示"
FILE_MODE = "导入单个文件"
PAIR_MODE = "比较两个文件"
API_MODE = "API 自动评测"
BANK_MODE = "我的题库"
HISTORY_MODE = "评测历史"
CAMERA_MODE = "设备模拟器"
NAVIGATION = (
    ("runs", "运行评测", (
        ("api", API_MODE),
        ("file", FILE_MODE),
        ("pair", PAIR_MODE),
        ("demo", DEMO_MODE),
    )),
    ("records", "题库与记录", (
        ("bank", BANK_MODE),
        ("history", HISTORY_MODE),
    )),
    ("device", "设备测试", (
        ("camera", CAMERA_MODE),
    )),
)
STYLE = Path(__file__).parent / ".streamlit" / "sidebar.css"
RULE_NAMES = {EXACT: "逐字匹配", NORMALIZED: "规范化匹配"}


def open_workspace(page):
    st.session_state["workspace_page"] = page


def show_navigation():
    st.html(f"<style>{STYLE.read_text(encoding='utf-8')}</style>")
    page = st.session_state.setdefault("workspace_page", st.session_state.get("data_mode", DEMO_MODE))
    with st.sidebar.container(key="workspace_navigation"):
        st.html('<h2 class="workspace-title">工作台</h2>')
        for group, title, entries in NAVIGATION:
            with st.container(key=f"workspace_group_{group}"):
                st.html(f'<h3 class="workspace-group-title">{title}</h3>')
                for key, label in entries:
                    st.button(
                        label, key=f"nav_{key}", use_container_width=True,
                        type="primary" if page == label else "secondary", on_click=open_workspace, args=(label,),
                    )
    return page


def remember_rule():
    st.session_state["workspace_rule"] = st.session_state["rule"]


def show_rule(panel):
    if "rule" not in st.session_state:
        st.session_state["rule"] = st.session_state.get("workspace_rule", EXACT)
    with panel:
        st.html('<h3 class="workspace-group-title">评分设置</h3>')
        return st.radio(
            "默认匹配规则", (EXACT, NORMALIZED), format_func=RULE_NAMES.get, key="rule", on_change=remember_rule,
            help="逐字匹配比较原文。规范化匹配会先统一大小写、全半角和空白。",
        )
