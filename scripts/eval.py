import argparse
import os
import platform
import sys

from src.paths import EXPERIMENTS_DIR
from src.runner import platform_name, run_eval
from src.stack import VLLM_MAX_MODEL_LEN

PLATFORMS = ["colab", "kaggle", "mac", "linux"]


def main():
    parser = argparse.ArgumentParser(
        description="GPU 環境で評価セットを回し、results.json と records/ に run を記録する"
    )
    parser.add_argument("--exp", required=True)
    parser.add_argument("--evalset", required=True, help="例: dev30_v1")
    parser.add_argument("--platform", choices=PLATFORMS, default=None, help="既定は実行環境から判定する")
    parser.add_argument(
        "--time-scale",
        type=float,
        default=1.0,
        help="max_time_minutes に掛ける係数。手元 GPU が採点機（4xL4）より速いときに 1 未満にする",
    )
    parser.add_argument("--concurrency", type=int, default=1, help="採点側は逐次なので、時間を比べるときは 1 のまま")
    parser.add_argument(
        "--sandbox",
        choices=["subprocess", "docker"],
        default=None,
        help="既定は Linux で subprocess、macOS で docker（Colab では Docker が動かない）",
    )
    parser.add_argument("--api-base", help="起動済みの OpenAI 互換の口。指定すると vLLM を起動しない")
    parser.add_argument("--model-path", help="既定は make model が models/MODEL_PATH に記録したパス")
    parser.add_argument("--gpu-memory-utilization", type=float, default=0.90)
    parser.add_argument(
        "--kv-cache-dtype",
        default="auto",
        help="A100 40GB では fp8 にしないと 32k の文脈が収まらない。採点側は auto（bf16）",
    )
    parser.add_argument("--max-model-len", type=int, default=VLLM_MAX_MODEL_LEN)
    args = parser.parse_args()

    exp_dir = EXPERIMENTS_DIR / args.exp
    # infoaug の評価セットは問題文を差し替えた版でしか意味がない。元の問題文で回すと cv19 の結果と区別できなくなる
    if args.evalset.startswith("infoaug") and not os.environ.get("G4DA_TASKS_PATH"):
        sys.exit(f"{args.evalset} は G4DA_TASKS_PATH で問題文を差し替えて回す")
    if not exp_dir.is_dir():
        sys.exit(f"{exp_dir} がない")
    sandbox = args.sandbox or ("docker" if platform.system() == "Darwin" else "subprocess")
    run = run_eval(
        exp_dir,
        args.evalset,
        platform=args.platform or platform_name(),
        time_scale=args.time_scale,
        concurrency=args.concurrency,
        sandbox=sandbox,
        api_base=args.api_base,
        model_path=args.model_path,
        gpu_memory_utilization=args.gpu_memory_utilization,
        kv_cache_dtype=args.kv_cache_dtype,
        max_model_len=args.max_model_len,
    )
    score = run["score"]
    print(f"{args.exp} {run['run_id']}: {score['resolved']}/{score['n']} resolved ({score['rate']:.1%})")
    print(f"usage: {run['usage']}")


if __name__ == "__main__":
    main()
