"""採点側のソフトウェアと設定。全実験で共有し、実験の中では変えない。

手元の評価を採点側に近づけるための値を1か所に集める。
wheelhouse が更新されたら HARNESS_VERSION を上げる。版が違う実行どうしは比較しない。
"""

from importlib.metadata import PackageNotFoundError, version

# metric/gemma-4-developer-agent-wheelhouse の最終更新日。版番号ではなく日付で識別する。Kaggle CLI からデータセットの版番号を取れないため
HARNESS_VERSION = "wheelhouse-2026-10-09"

MODEL_NAME = "gemma-4-31b-it-qat-w4a16-ct"
# HF の main ではなく、公式ノートと同じ Kaggle の v2 を使う。main は chat template が新しく、ツール呼び出しの挙動が採点時とずれる
KAGGLE_MODEL_HANDLE = "google/gemma-4/other/gemma-4-31b-it-qat-w4a16-ct/2"
# Kaggle の v2 とファイルが一致する HF のリビジョン。Kaggle から取れないときの代替
HF_MODEL_ID = "google/gemma-4-31B-it-qat-w4a16-ct"
HF_MODEL_REVISION = "ca9d5250d08695be35f2d632b434938b6d4aecfe"

# 採点側の vLLM 設定（HARNESS_README §3.1）。手元で変えた値は実行記録の env に残す
VLLM_MAX_MODEL_LEN = 32768
VLLM_TOOL_CALL_PARSER = "gemma4"
VLLM_REASONING_PARSER = "gemma4"
SCORER_GPU_MEMORY_UTILIZATION = 0.80
SCORER_GPU = "4xL4"

# 採点側の ADK のコンテキスト管理（HARNESS_README §7.2）。公式ノートの compaction_interval=15 ではなく、
# 採点側の inference.py を記述した README の 5 に合わせる
COMPACTION = {"compaction_interval": 5, "overlap_size": 2, "token_threshold": 14336, "event_retention_size": 5}
CONTEXT_CACHE = {"min_tokens": 2048, "ttl_seconds": 1800, "cache_intervals": 10}

# 採点の全体の制約（Evaluation ページ）
SCORER_TIME_LIMIT_HOURS = 12.0
SCORER_TASK_COUNT = 120
# vLLM の起動に約 340 秒かかるという報告がある。完走見込みの計算で差し引く
SCORER_STARTUP_MINUTES = 6.0

SANDBOX_IMAGE = "swebench-sandbox:public"
# 公開 wheel に欠けていたテスト依存を足した画像。手元の採点で gold パッチが通るタスクを増やすためで、採点側の環境ではない
OVERLAY_IMAGE = "swebench-sandbox:overlay"
# 学習用のタスクの健全さを測るための画像。fastapi のテストが読み込む依存を足す（評価セットの採点には使わない）
OVERLAY_FASTAPI_IMAGE = "swebench-sandbox:overlay-fastapi"
# overlay-fastapi に、採点の仕組みが入れる依存をあらかじめ入れて starlette だけ 0.47.3 に固定したもの。
# 採点の仕組みは wheels の最新版（starlette 1.6.0）を毎回入れ直すが、古い fastapi のスナップショットは starlette < 0.51 を要るため
OVERLAY_FASTAPI_S047_IMAGE = "swebench-sandbox:overlay-fastapi-s047"
SANDBOX_PROFILES = {
    "public": SANDBOX_IMAGE,
    "overlay": OVERLAY_IMAGE,
    "overlay-fastapi": OVERLAY_FASTAPI_IMAGE,
    "overlay-fastapi-s047": OVERLAY_FASTAPI_S047_IMAGE,
}

PACKAGES = ["swegemma", "adk-submission", "adk-eval-core", "google-adk", "google-genai", "transformers", "torch"]


def installed_versions():
    """実行記録に残す、いま入っているパッケージの版。vLLM は GPU 環境にしかないため、無ければ None にする。"""
    versions = {}
    for name in [*PACKAGES, "vllm"]:
        try:
            versions[name] = version(name)
        except PackageNotFoundError:
            versions[name] = None
    return versions


def stack_record():
    return {"harness_version": HARNESS_VERSION, "model": MODEL_NAME, "packages": installed_versions()}
