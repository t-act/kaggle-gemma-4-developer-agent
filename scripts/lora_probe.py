"""LoRA の配線を GPU 環境で確かめる。学習前に、採点と同じ経路でアダプタが効くかを見る。

1. わざと重みを乱したアダプタを作る（名前と形は sample_submission の main_lora と同じ。lora_B が 0 だと効かないので乱数にする）
2. そのアダプタを同梱した agent/ で、採点と同じ設定の vLLM を起動する
3. ベースとアダプタに同じプロンプトを temperature 0 で投げ、出力が変わるかを見る
4. アダプタに約 20k tokens のプロンプトを投げ、通るか（KV キャッシュが縮んで止まらないか）を見る
結果は data/lora_probe.json に書く。

既定は Colab で確かめたときの設定（rank 4、q_proj・o_proj、GPU メモリ 0.90）。
Kaggle の 4xL4 では、学習中のアダプタと同じ形（--rank 16 --modules all）と採点と同じ GPU メモリ 0.80 で回す。
--adapter-dir を渡すと、乱したアダプタの代わりに学習済みのアダプタで確かめる。
"""

import argparse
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
ALL_MODULES = ("q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj")
_SHAPE_KEY = re.compile(
    r"language_model\.layers\.(\d+)\.(?:self_attn|mlp)\.(q_proj|k_proj|v_proj|o_proj|gate_proj|up_proj|down_proj)\.weight_shape$"
)
_PARENT = {m: "self_attn" if m.endswith(("q_proj", "k_proj", "v_proj", "o_proj")) else "mlp" for m in ALL_MODULES}


def module_shapes(model_dir):
    """{(層, モジュール): (出力, 入力)}。量子化済みの重みは weight_shape に元の形を持つので、全層の形をそこから読む（層ごとに形が違いうるため）。"""
    from safetensors import safe_open

    shapes = {}
    for f in sorted(Path(model_dir).glob("*.safetensors")):
        with safe_open(str(f), "pt") as st:
            for k in st.keys():  # noqa: SIM118  safe_open は辞書ではなく keys() しか持たない
                m = _SHAPE_KEY.search(k)
                if m:
                    out, inp = (int(x) for x in st.get_tensor(k).tolist())
                    shapes[(int(m.group(1)), m.group(2))] = (out, inp)
    return shapes


PROMPT = "List the first ten prime numbers, separated by commas."


def make_adapter(root, shapes, rank, modules):
    import torch
    from safetensors.torch import save_file

    torch.manual_seed(0)
    tensors = {}
    for (layer, module), (out, inp) in sorted(shapes.items()):
        if module not in modules:
            continue
        prefix = f"base_model.model.model.language_model.layers.{layer}.{_PARENT[module]}.{module}"
        tensors[f"{prefix}.lora_A.weight"] = (torch.randn(rank, inp) * 0.5).to(torch.bfloat16)
        tensors[f"{prefix}.lora_B.weight"] = (torch.randn(out, rank) * 0.5).to(torch.bfloat16)
    d = root / "adapters" / ADAPTER
    d.mkdir(parents=True)
    save_file(tensors, str(d / "adapter_model.safetensors"))
    config = {
        "base_model_name_or_path": "google/gemma-4-31b-it-qat-w4a16-ct",
        "peft_type": "LORA",
        "task_type": "CAUSAL_LM",
        "r": rank,
        "lora_alpha": 2 * rank,
        "lora_dropout": 0.0,
        "bias": "none",
        "target_modules": list(modules),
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
        f"{base_url}/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"}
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
    with urllib.request.urlopen(f"{base_url}/models", timeout=30) as r:
        return [m["id"] for m in json.loads(r.read())["data"]]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rank", type=int, default=4)
    parser.add_argument("--modules", default="q_proj,o_proj", help="カンマ区切り、または all（学習と同じ 7 種）")
    parser.add_argument("--gpu-mem", type=float, default=0.90)
    parser.add_argument(
        "--adapter-dir",
        type=Path,
        help="学習済みのアダプタ（adapter_config.json と adapter_model.safetensors のあるディレクトリ）",
    )
    args = parser.parse_args()
    modules = ALL_MODULES if args.modules == "all" else tuple(args.modules.split(","))
    result = {"rank": args.rank, "modules": list(modules), "gpu_memory_utilization": args.gpu_mem}
    with tempfile.TemporaryDirectory() as td:
        agent = Path(td) / "agent"
        agent.mkdir()
        model_dir = default_model_path()
        if args.adapter_dir:
            dest = agent / "adapters" / ADAPTER
            shutil.copytree(args.adapter_dir, dest)
            result["adapter_source"] = str(args.adapter_dir)
            result["rank"] = json.loads((dest / "adapter_config.json").read_text())["r"]
        else:
            shapes = module_shapes(model_dir)
            result["perturbed_modules"] = sum(1 for (_, m) in shapes if m in modules)
            result["distinct_shapes"] = sorted({str(s) for (_, m), s in shapes.items() if m in modules})
            if not result["perturbed_modules"]:
                raise SystemExit("weight_shape が見つからず、全層の形が分からない")
            make_adapter(agent, shapes, args.rank, modules)
        server, _, record = start_vllm(agent, model_dir, args.gpu_mem, "auto", 32768)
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
