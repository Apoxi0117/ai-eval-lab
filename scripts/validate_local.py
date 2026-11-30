"""Run the documented validation cases against an existing local Ollama model."""

import argparse
import json
from pathlib import Path

import pandas as pd

from api_runner import CUSTOM, OLLAMA, make_target, run_api_batch, target_config
from evaluation import EXACT, evaluate, export_jsonl
from example_sets import load_example_set
from judge import grade_rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="llama3-8b:latest")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--native-model", help="Optional tool-capable model for the two native-tool cases.")
    parser.add_argument("--native-base", default="http://127.0.0.1:11434/v1")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    cases = pd.concat([
        load_example_set("智能家居助手").tail(1),
        load_example_set("智能硬件指令理解").head(1),
        load_example_set("AI Agent 工具调用").tail(1),
    ], ignore_index=True).fillna({"required": False, "tools": "", "checkpoints": "", "device_test": ""})
    targets = [
        make_target("A", OLLAMA, args.model, "", "", "", "baseline", "local"),
        make_target("B", OLLAMA, args.model, "", "",
                    "Follow the user's output constraints exactly. Output only the requested code or JSON object.",
                    "format-v1", "local"),
    ]
    raw, failures = run_api_batch(cases, targets, 96, progress=lambda a, b: print(f"model {a}/{b}", flush=True))
    (args.output / "ollama-call-errors.json").write_text(failures.to_json(orient="records", force_ascii=False), encoding="utf-8")
    if raw.empty:
        raise SystemExit("No response; inspect ollama-call-errors.json.")
    scored = evaluate(raw, EXACT)
    profiles = {target.label: target_config(target) for target in targets}
    for field in ("prompt_version", "model_version", "system_prompt"):
        scored[field] = scored["model"].map(lambda label: profiles[label][field])
    (args.output / "ollama-real-outputs.jsonl").write_bytes(export_jsonl(scored))
    selected = scored.loc[scored["id"].eq("AGENT-03")].head(1)
    judged = grade_rows(selected if not selected.empty else scored.head(1), make_target("Judge", OLLAMA, args.model, "", ""))
    (args.output / "ollama-judge.json").write_text(json.dumps([
        {"model": key[0], "id": key[1], **value} for key, value in judged.items()
    ], ensure_ascii=False, indent=2), encoding="utf-8")
    if args.native_model:
        native = load_example_set("AI Agent 工具调用").head(2)
        target = make_target("A", CUSTOM, args.native_model, args.native_base, "",
                             "Call the appropriate tool using the supplied identifiers. /no_think")
        answers, errors = run_api_batch(native, [target], 512)
        if not answers.empty:
            results = evaluate(answers, EXACT)
            results["system_prompt"] = target.system_prompt
            (args.output / "qwen-native-tools.jsonl").write_bytes(export_jsonl(results))
        (args.output / "qwen-native-tool-errors.json").write_text(errors.to_json(orient="records"), encoding="utf-8")
    print(args.output.resolve())


if __name__ == "__main__":
    main()
