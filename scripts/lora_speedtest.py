"""LoRA の学習の速さとメモリを、設定を変えて 1 回の VM で続けて測る（モデルのダウンロードを 1 回で済ませるため）。

結果は data/lora/speedtest.json に、設定ごとの 1 秒あたりの token 数と最大メモリ（失敗したらその理由）を書く。
"""

import json
import subprocess
import sys

from src.paths import PROJECT_ROOT

CONFIGS = {
    "4bit_len12k": ["--max-len", "12000"],
    "bf16_len12k": ["--max-len", "12000", "--bf16"],
    "bf16_len16k": ["--max-len", "16000", "--bf16"],
}
COMMON = ["--limit", "40", "--max-steps", "2", "--grad-accum", "2", "--save-every", "1000"]


def main():
    results = {}
    for name, extra in CONFIGS.items():
        out = f"data/lora/speedtest/{name}"
        cmd = [sys.executable, "scripts/train_lora.py", *COMMON, *extra, "--out", out]
        print("+", " ".join(cmd), flush=True)
        proc = subprocess.run(cmd, cwd=PROJECT_ROOT, capture_output=True, text=True, check=False)
        tail = (proc.stdout + proc.stderr)[-1500:]
        log_path = PROJECT_ROOT / out / "train_log.json"
        if proc.returncode == 0 and log_path.exists():
            log = json.loads(log_path.read_text())
            steps = log["steps"]
            results[name] = {
                "ok": True,
                "tokens_per_s": round(sum(s["tokens_per_s"] for s in steps) / len(steps), 1),
                "peak_mem_gb": max(s["peak_mem_gb"] for s in steps),
                "examples": log["data"]["examples"],
                "tokens_p50": log["data"]["tokens_p50"],
                "load_seconds": log["load_seconds"],
            }
        else:
            results[name] = {"ok": False, "error": "OutOfMemory" if "OutOfMemoryError" in tail else tail[-400:]}
        print(name, json.dumps(results[name]), flush=True)
        (PROJECT_ROOT / "data/lora").mkdir(parents=True, exist_ok=True)
        (PROJECT_ROOT / "data/lora/speedtest.json").write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
