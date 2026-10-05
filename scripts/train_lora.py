"""LoRA を QLoRA で学習する（GPU 環境で動かす）。学習データは scripts/convert_trajectories.py の JSONL。

土台は、採点用の量子化版（gemma-4-31b-it-qat-w4a16-ct）と同じ QAT の重みを量子化せずに出した版（qat-q4_0-unquantized）。
これを 4bit（NF4）で読み、言語モデルの線形層に LoRA を足して、エージェントの応答（assistant の部分）だけで損失を取る。
出力は PEFT の形（adapter_config.json と adapter_model.safetensors）で、採点側の adapters/<名前>/ にそのまま置ける。

例: python scripts/train_lora.py --limit 24 --max-steps 3   （配線とメモリ・速度の試し）
"""

import argparse
import json
import math
import random
import re
import subprocess
import sys
import time

from src.paths import PROJECT_ROOT

BASE_HANDLE = "google/gemma-4/transformers/gemma-4-31b-it-qat-q4_0-unquantized/2"
# 言語モデルの層だけに付ける（画像の塔には付けない。vLLM は画像の塔の LoRA を読まない）
TARGET = r".*language_model\.layers\.\d+\.(self_attn\.(q_proj|k_proj|v_proj|o_proj)|mlp\.(gate_proj|up_proj|down_proj))"
EXTRA_PACKAGES = ["peft", "bitsandbytes", "accelerate"]


def ensure_packages():
    missing = []
    for name in EXTRA_PACKAGES:
        try:
            __import__(name)
        except ImportError:
            missing.append(name)
    if missing:
        subprocess.run(["uv", "pip", "install", "--python", sys.executable, *missing], check=True)


def render(tokenizer, messages, tools, add_generation_prompt):
    # 採点時は thinking が on。off で描くと、生成の合図に空の思考のチャネルが付き、応答の描き方と食い違う
    return tokenizer.apply_chat_template(
        messages, tools=tools, tokenize=False, add_generation_prompt=add_generation_prompt, enable_thinking=True
    )


def encode(tokenizer, example, max_len):
    """会話を token に直し、assistant の応答の部分だけを学習の対象にする（labels のそれ以外は -100）。

    k 番目の assistant の応答は、「その前までの会話＋生成の合図」を描いた文字列の続きとして描かれる前提で、
    その差分の token を応答とみなす。前提が崩れる会話（テンプレートが前の発話を描き直すもの）は捨てる。
    """
    messages, tools = example["messages"], example["tools"]
    full = render(tokenizer, messages, tools, False)
    ids = tokenizer(full, add_special_tokens=False)["input_ids"]
    if len(ids) > max_len:
        return None, "too_long"
    labels = [-100] * len(ids)
    for k, m in enumerate(messages):
        if m["role"] != "assistant":
            continue
        prefix = render(tokenizer, messages[:k], tools, True)
        upto = render(tokenizer, messages[: k + 1], tools, False)
        if not upto.startswith(prefix):
            # ツールの結果の直後の締めの発言は、テンプレートが同じ model の番の続きとして描き、生成の合図の見出しを付けない。
            # その場合は見出しなしの描画を区切りに使う
            prefix = render(tokenizer, messages[:k], tools, False)
        if not (full.startswith(upto) and upto.startswith(prefix)):
            return None, "template_not_prefix"
        a = len(tokenizer(prefix, add_special_tokens=False)["input_ids"])
        b = len(tokenizer(upto, add_special_tokens=False)["input_ids"])
        labels[a:b] = ids[a:b]
    if all(x == -100 for x in labels):
        return None, "no_assistant"
    return {"input_ids": ids, "labels": labels}, None


def select_diverse(data, n):
    """タスクの多様さを優先して n 件を選ぶ。各タスクの 1 件目を先に取り、足りなければ 2 件目、3 件目と回す。"""
    by_task = {}
    for d in data:
        by_task.setdefault(d["instance_id"], []).append(d)
    tasks = list(by_task)
    random.shuffle(tasks)
    picked, rank = [], 0
    while len(picked) < n:
        added = False
        for t in tasks:
            if rank < len(by_task[t]) and len(picked) < n:
                picked.append(by_task[t][rank])
                added = True
        if not added:
            break
        rank += 1
    return picked


LOSS_CHUNK = 2048


def chunked_loss(model, input_ids, labels):
    """応答の位置だけ、2,048 位置ずつ語彙の出力に直して損失を取る。

    Gemma 4 の語彙は 26 万で、2 万 tokens の全位置の出力を一度に作ると逆伝播で 15GB を超えて G4 でも足りなかった。
    最終層の隠れ状態だけを受け取り、出力と交差エントロピーは区切りごとに再計算（checkpoint）してメモリを抑える。
    """
    import torch
    import torch.nn.functional as F
    from torch.utils.checkpoint import checkpoint

    inner = model.base_model.model  # Gemma4ForConditionalGeneration
    hidden = inner.model(input_ids=input_ids).last_hidden_state[0]
    targets = labels[0, 1:]
    pos = (targets != -100).nonzero(as_tuple=True)[0]
    cap = inner.config.get_text_config().final_logit_softcapping

    def part(h, y):
        logits = inner.lm_head(h).float()
        if cap is not None:
            logits = torch.tanh(logits / cap) * cap
        return F.cross_entropy(logits, y, reduction="sum")

    total = hidden.new_zeros((), dtype=torch.float32)
    for i in range(0, len(pos), LOSS_CHUNK):
        sel = pos[i : i + LOSS_CHUNK]
        total = total + checkpoint(part, hidden[sel], targets[sel], use_reentrant=False)
    return total / max(1, len(pos))


def main():
    import os

    # 長い系列で断片化して確保に失敗しないよう、可変長の区画を使う（torch を読む前に設定する）
    os.environ.setdefault("PYTORCH_ALLOC_CONF", "expandable_segments:True")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", default="data/external/swe_rebench_oh/sft_v2.jsonl")
    parser.add_argument("--base", default=BASE_HANDLE)
    parser.add_argument("--out", default="data/lora/sft_v1")
    parser.add_argument("--limit", type=int, help="使う記録の数（試しのとき）")
    parser.add_argument("--max-len", type=int, default=20000)
    parser.add_argument("--rank", type=int, default=16)
    parser.add_argument("--alpha", type=int, default=32)
    parser.add_argument("--lr", type=float, default=1e-4)
    parser.add_argument("--epochs", type=float, default=1.0)
    parser.add_argument("--grad-accum", type=int, default=8)
    parser.add_argument("--max-steps", type=int, help="最適化の回数の上限（試しのとき）")
    parser.add_argument("--save-every", type=int, default=50)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument(
        "--select", type=int, help="使う記録の数。各タスク 1 件ずつ選び、足りない分を 2 件目以降で埋める"
    )
    parser.add_argument(
        "--save-at", type=int, nargs="*", default=[], help="途中のアダプタを step_<n>/ に残す最適化の回数"
    )
    parser.add_argument("--bf16", action="store_true", help="4bit に詰めず bf16 で読む（速いがメモリを多く使う）")
    args = parser.parse_args()

    ensure_packages()
    import kagglehub
    import torch
    from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
    from transformers import AutoModelForImageTextToText, AutoTokenizer, BitsAndBytesConfig

    random.seed(args.seed)
    torch.manual_seed(args.seed)
    out = PROJECT_ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    log = {"args": vars(args), "steps": []}

    started = time.perf_counter()
    model_dir = kagglehub.model_download(args.base)
    log["download_seconds"] = round(time.perf_counter() - started, 1)
    tokenizer = AutoTokenizer.from_pretrained(model_dir)

    rows = [json.loads(line) for line in (PROJECT_ROOT / args.data).read_text().splitlines()]
    random.shuffle(rows)
    if args.limit:
        rows = rows[: args.limit]
    if args.select:
        # 応答の区切りを取る encode は会話 1 件で数十回描き直して重いので、全体の長さだけで先に絞ってから選ぶ
        fits = [
            r
            for r in rows
            if len(
                tokenizer(render(tokenizer, r["messages"], r["tools"], False), add_special_tokens=False)["input_ids"]
            )
            <= args.max_len
        ]
        rows = select_diverse(fits, args.select)
    data, skipped = [], {}
    for r in rows:
        enc, why = encode(tokenizer, r, args.max_len)
        if enc is None:
            skipped[why] = skipped.get(why, 0) + 1
            continue
        enc["instance_id"] = r["instance_id"]
        data.append(enc)
    lens = sorted(len(d["input_ids"]) for d in data)
    log["data"] = {
        "examples": len(data),
        "tasks": len({d["instance_id"] for d in data}),
        "skipped": skipped,
        "tokens_total": sum(lens),
        "tokens_p50": lens[len(lens) // 2] if lens else 0,
        "tokens_max": lens[-1] if lens else 0,
        "trained_tokens": sum(sum(1 for x in d["labels"] if x != -100) for d in data),
    }
    print(json.dumps(log["data"]), flush=True)
    if not data:
        raise SystemExit("学習できる記録がない")

    started = time.perf_counter()
    model = AutoModelForImageTextToText.from_pretrained(
        model_dir,
        quantization_config=None
        if args.bf16
        else BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_compute_dtype=torch.bfloat16,
            bnb_4bit_use_double_quant=True,
        ),
        torch_dtype=torch.bfloat16,
        device_map={"": 0},
        attn_implementation="sdpa",
    )
    if args.bf16:
        model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
        model.enable_input_require_grads()
    else:
        model = prepare_model_for_kbit_training(model, use_gradient_checkpointing=True)
    model = get_peft_model(
        model,
        LoraConfig(r=args.rank, lora_alpha=args.alpha, lora_dropout=0.0, target_modules=TARGET, task_type="CAUSAL_LM"),
    )
    log["load_seconds"] = round(time.perf_counter() - started, 1)
    trainable = sum(p.numel() for p in model.parameters() if p.requires_grad)
    log["trainable_params"] = trainable
    print(f"学習するパラメータ {trainable:,}、読み込み {log['load_seconds']} 秒", flush=True)

    params = [p for p in model.parameters() if p.requires_grad]
    optimizer = torch.optim.AdamW(params, lr=args.lr, weight_decay=0.0)
    total_steps = args.max_steps or max(1, math.ceil(len(data) * args.epochs / args.grad_accum))
    warmup = max(1, total_steps // 20)

    def lr_at(step):
        if step < warmup:
            return args.lr * (step + 1) / warmup
        return args.lr * 0.5 * (1 + math.cos(math.pi * (step - warmup) / max(1, total_steps - warmup)))

    model.train()
    order = [i % len(data) for i in range(total_steps * args.grad_accum)]
    random.shuffle(order)
    step_started, tokens, loss_sum = time.perf_counter(), 0, 0.0
    for i, idx in enumerate(order):
        d = data[idx]
        input_ids = torch.tensor([d["input_ids"]], device="cuda")
        labels = torch.tensor([d["labels"]], device="cuda")
        loss = chunked_loss(model, input_ids, labels) / args.grad_accum
        loss.backward()
        loss_sum += loss.item()
        tokens += len(d["input_ids"])
        if (i + 1) % args.grad_accum:
            continue
        step = (i + 1) // args.grad_accum - 1
        for g in optimizer.param_groups:
            g["lr"] = lr_at(step)
        torch.nn.utils.clip_grad_norm_(params, 1.0)
        optimizer.step()
        optimizer.zero_grad(set_to_none=True)
        elapsed = time.perf_counter() - step_started
        rec = {
            "step": step + 1,
            "loss": round(loss_sum, 4),
            "lr": lr_at(step),
            "tokens_per_s": round(tokens / elapsed, 1),
            "peak_mem_gb": round(torch.cuda.max_memory_allocated() / 2**30, 1),
        }
        log["steps"].append(rec)
        print(json.dumps(rec), flush=True)
        step_started, tokens, loss_sum = time.perf_counter(), 0, 0.0
        if (step + 1) % args.save_every == 0:
            model.save_pretrained(out)
        if (step + 1) in args.save_at:
            # 件数を増やすと効くかを 1 回の学習で比べるため、途中のアダプタを別に残す
            model.save_pretrained(out / f"step_{step + 1}")
        (out / "train_log.json").write_text(json.dumps(log, indent=2))

    model.save_pretrained(out)
    # vLLM が読む形にそろっているか（名前の頭と対象の層）を、保存したファイルから確かめて記録する
    from safetensors import safe_open

    with safe_open(str(out / "adapter_model.safetensors"), "pt") as st:
        keys = list(st.keys())
    log["adapter_keys"] = {
        "count": len(keys),
        "examples": keys[:4],
        "modules": sorted({re.sub(r".*\.(\w+_proj)\..*", r"\1", k) for k in keys}),
    }
    (out / "train_log.json").write_text(json.dumps(log, indent=2))
    print(json.dumps(log["adapter_keys"]), flush=True)


if __name__ == "__main__":
    main()
