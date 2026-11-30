import json
import sys
from pathlib import Path


def main():
    source = Path(sys.argv[1])
    output = Path(sys.argv[2])
    demo = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines() if line.strip()]
    mapping = {
        char: char.casefold()
        for char in map(chr, range(0x110000))
        if char.casefold() != char.lower()
    }
    data_dir = source.parent
    sources = {
        "智能家居助手": "smart_home_questions.jsonl",
        "智能硬件指令": "hardware_instruction_questions.jsonl",
        "Agent 工具调用": "agent_tool_questions.jsonl",
    }
    sets = {
        label: [json.loads(line) for line in (data_dir / name).read_text(encoding="utf-8").splitlines() if line.strip()]
        for label, name in sources.items()
    }
    payload = json.dumps({"demo": demo, "casefold": mapping, "sets": sets}, ensure_ascii=True)
    output.write_text(f"window.LabSeed = {payload};\n", encoding="utf-8")


if __name__ == "__main__":
    main()
