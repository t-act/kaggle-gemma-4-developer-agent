"""アダプタを載せたときの vLLM の生成の速さを、採点と同じ経路（adk_submission の VllmServer）で測る。

exp017・exp018 でアダプタを載せると生成が 120→92 tok/s に落ちたため、遅さが LoRA の処理そのものか、
アダプタの形（rank、対象のモジュール）で変わるかを確かめる。採点側の vLLM の引数は変えられないので、
提出で変えられるアダプタの形だけを比べる。重みは乱数（速さは値に関わらない）で、lora_probe.py と同じ作り方。

構成ごとに vLLM を起動し直し、同時 1 本と 3 本（評価の並列数）で、約 6k tokens の文脈から 512 tokens を生成させる。
結果は data/lora_speed_vllm.json に書く。
"""

import argparse
import json
import random
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from lora_probe import ADAPTER, ALL_MODULES, make_adapter, module_shapes, served_models
from src.paths import PROJECT_ROOT
from src.runner import default_model_path, start_vllm

OUT = PROJECT_ROOT / "data" / "lora_speed_vllm.json"
ATTN = ("q_proj", "k_proj", "v_proj", "o_proj")
CONFIGS = {
    "none": None,
    "r16_all": (16, ALL_MODULES),
    "r8_all": (8, ALL_MODULES),
    "r16_attn": (16, ATTN),
}
GEN_TOKENS = 512
# 約 6k tokens。エージェントの文脈に近いよう、コードの断片を繰り返す
CONTEXT = "\n".join(f"def handler_{i}(request, value={i}):\n    return process(request, value) + {i}\n" for i in range(400))


def generate(base_url, model, seed):
    body = {
        "model": model,
        # 同じ文脈の prefix キャッシュで速く見えないよう、先頭を毎回変える
        "messages": [{"role": "user", "content": f"[{seed}]\n{CONTEXT}\n\nExplain this code in detail."}],
        "temperature": 0.7,
        "max_tokens": GEN_TOKENS,
        "ignore_eos": True,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    req = urllib.request.Request(
        f"{base_url}/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    started = time.perf_counter()
    with urllib.request.urlopen(req, timeout=600) as r:
        data = json.loads(r.read())
    seconds = time.perf_counter() - started
    return {
        "prompt_tokens": data["usage"]["prompt_tokens"],
        "completion_tokens": data["usage"]["completion_tokens"],
        "seconds": round(seconds, 2),
        "tok_s": round(data["usage"]["completion_tokens"] / seconds, 1),
    }


def bench(base_url, model, concurrency, rounds):
    out = []
    for _ in range(rounds):
        with ThreadPoolExecutor(concurrency) as ex:
            out.append(list(ex.map(lambda _: generate(base_url, model, random.random()), range(concurrency))))
    # 1 回目は暖機として捨て、残りの 1 本あたりの速さを平均する
    warm = [x for rnd in out[1:] for x in rnd]
    return {"per_stream_tok_s": round(sum(x["tok_s"] for x in warm) / len(warm), 1), "raw": out}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--configs", default=",".join(CONFIGS))
    parser.add_argument("--gpu-mem", type=float, default=0.90)
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()
    model_dir = default_model_path()
    shapes = module_shapes(model_dir)
    result = {}
    for name in args.configs.split(","):
        with tempfile.TemporaryDirectory() as td:
            agent = Path(td) / "agent"
            agent.mkdir()
            if CONFIGS[name]:
                rank, modules = CONFIGS[name]
                make_adapter(agent, shapes, rank, modules)
            server, _, record = start_vllm(agent, model_dir, args.gpu_mem, "auto", 32768)
            try:
                models = served_models(server.base_url)
                base = next(m for m in models if m != ADAPTER)
                targets = {"adapter": ADAPTER} if CONFIGS[name] else {}
                # LoRA を有効にしたまま土台のモデルに投げる。遅さが LoRA の有効化か、アダプタの適用かを分ける
                targets["base"] = base
                r = {"vllm": record}
                for label, model in targets.items():
                    r[label] = {f"c{c}": bench(server.base_url, model, c, args.rounds) for c in (1, 3)}
                result[name] = r
                print(name, {k: {c: v[c]["per_stream_tok_s"] for c in v} for k, v in r.items() if k != "vllm"}, flush=True)
            finally:
                server.stop()
        OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    summary = {
        n: {k: {c: v[c]["per_stream_tok_s"] for c in v} for k, v in r.items() if k != "vllm"} for n, r in result.items()
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
