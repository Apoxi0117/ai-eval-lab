from pathlib import Path

from evaluation import load_dataset


EXAMPLE_SETS = {
    "智能家居助手": "smart_home_questions.jsonl",
    "智能硬件指令理解": "hardware_instruction_questions.jsonl",
    "AI Agent 工具调用": "agent_tool_questions.jsonl",
}


def load_example_set(label):
    path = Path(__file__).parent / "data" / EXAMPLE_SETS[label]
    return load_dataset(path.read_bytes(), path.name, questions_only=True)
