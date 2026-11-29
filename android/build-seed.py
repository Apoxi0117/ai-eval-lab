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
    payload = json.dumps({"demo": demo, "casefold": mapping}, ensure_ascii=True)
    output.write_text(f"window.LabSeed = {payload};\n", encoding="utf-8")


if __name__ == "__main__":
    main()
