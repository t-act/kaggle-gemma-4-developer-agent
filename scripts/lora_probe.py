"""LoRA の配線を GPU 環境で確かめる。学習前に、採点と同じ経路でアダプタが効くかを見る。

1. わざと重みを乱したアダプタを作る（名前と形は sample_submission の main_lora と同じ。lora_B が 0 だと効かないので乱数にする）
2. そのアダプタを同梱した agent/ で、採点と同じ設定の vLLM を起動する
3. ベースとアダプタに同じプロンプトを temperature 0 で投げ、出力が変わるかを見る
4. アダプタに約 20k tokens のプロンプトを投げ、通るか（KV キャッシュが縮んで止まらないか）を見る
結果は data/lora_probe.json に書く。
"""

import json
import re
import shutil
import tempfile
import time
import urllib.request
from pathlib import Path

from src.paths import PROJECT_ROOT
from src.runner import default_model_path, start_vllm

OUT = PROJECT_ROOT / "data" / "lora_probe.json"
ADAPTER = "probe_lora"
RANK = 4
# sample_submission の main_lora と同じ。Gemma 4 31B の q_proj は 5376→8192、o_proj は 8192→5376
SHAPES = {
    "q_proj": {"lora_A": (RANK, 5376), "lora_B": (8192, RANK)},
    "o_proj": {"lora_A": (RANK, 8192), "lora_B": (5376, RANK)},
}
# 層の数はモデルの設定を見ないと分からないので、sample_submission と同じ 0 層目だけを乱す。効きが見えるよう値を大きくする
LAYERS = [0]
PROMPT = "List the first ten prime numbers, separated by commas."


def make_adapter(root):
    import torch
    from safetensors.torch import save_file

    torch.manual_seed(0)
    tensors = {}
    for layer in LAYERS:
        for module, shapes in SHAPES.items():
            prefix = f"base_model.model.model.language_model.layers.{layer}.self_attn.{module}"
            for part, shape in shapes.items():
                tensors[f"{prefix}.{part}.weight"] = (torch.randn(shape) * 0.5).to(torch.bfloat16)
    d = root / "adapters" / ADAPTER
    d.mkdir(parents=True)
    save_file(tensors, str(d / "adapter_model.safetensors"))
    config = {
        "base_model_name_or_path": "google/gemma-4-31b-it-qat-w4a16-ct",
        "peft_type": "LORA",
        "task_type": "CAUSAL_LM",
        "r": RANK,
        "lora_alpha": 2 * RANK,
        "lora_dropout": 0.0,
        "bias": "none",
        "target_modules": list(SHAPES),
        "layers_to_transform": list(LAYERS),
        "inference_mode": True,
    }
    (d / "adapter_config.json").write_text(json.dumps(config, indent=2))
    return d


def chat(base_url, model, content, max_tokens):
    body = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "temperature": 0,
        "max_tokens": max_tokens,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    req = urllib.request.Request(
        f"{base_url}/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            data = json.loads(r.read())
        return {
            "ok": True,
            "text": data["choices"][0]["message"].get("content") or "",
            "prompt_tokens": data["usage"]["prompt_tokens"],
            "seconds": round(time.perf_counter() - started, 1),
        }
    except Exception as e:  # noqa: BLE001
        body = getattr(e, "read", lambda: b"")().decode(errors="replace")[:500]
        return {"ok": False, "error": f"{e} {body}", "seconds": round(time.perf_counter() - started, 1)}


def served_models(base_url):
    with urllib.request.urlopen(f"{base_url}/v1/models", timeout=30) as r:
        return [m["id"] for m in json.loads(r.read())["data"]]


def main():
    result = {}
    with tempfile.TemporaryDirectory() as td:
        agent = Path(td) / "agent"
        agent.mkdir()
        make_adapter(agent)
        server, _, record = start_vllm(agent, default_model_path(), 0.90, "auto", 32768)
        try:
            result["vllm"] = record
            log = Path(server.log_path).read_text(errors="replace")
            m = re.search(r"GPU KV cache size: ([\d,]+) tokens", log)
            result["kv_cache_tokens"] = int(m.group(1).replace(",", "")) if m else None
            models = served_models(server.base_url)
            result["served_models"] = models
            base = next(m for m in models if m != ADAPTER)
            result["base"] = chat(server.base_url, base, PROMPT, 64)
            result["adapter"] = chat(server.base_url, ADAPTER, PROMPT, 64)
            result["outputs_differ"] = result["base"].get("text") != result["adapter"].get("text")
            # 約 20k tokens。英単語 1 語がほぼ 1 token
            long_prompt = "word " * 20000 + "\n\nHow many times does the word appear above? Answer with one number."
            result["adapter_long"] = chat(server.base_url, ADAPTER, long_prompt, 16)
        finally:
            shutil.copy(server.log_path, PROJECT_ROOT / "data" / "lora_probe_vllm.log")
            server.stop()
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
