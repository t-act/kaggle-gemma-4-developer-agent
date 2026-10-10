import os
from pathlib import Path

COMPETITION = "gemma-4-developer-agent"
WHEELHOUSE_DATASET = "metric/gemma-4-developer-agent-wheelhouse"
# 評価セットに要る競技データと wheelhouse をまとめた private データセット（scripts/make_data_dataset.sh で作る）
DATA_DATASET = "mototact/g4da-data"

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
EXPERIMENTS_DIR = PROJECT_ROOT / "experiments"
EVALSETS_DIR = PROJECT_ROOT / "evalsets"
CONTROLS_DIR = EVALSETS_DIR / "controls"
VENDOR_DIR = PROJECT_ROOT / "vendor"
WHEELHOUSE_DIR = VENDOR_DIR / "wheelhouse"
MODELS_DIR = PROJECT_ROOT / "models"
DASHBOARD_PATH = PROJECT_ROOT / "dashboard" / "index.html"

# 競技データの展開先。Kaggle のデータ一覧と同じ相対パスで置く
# 診断の評価（問題文に情報を足した版など）だけ、G4DA_TASKS_PATH で問題文のファイルを差し替える。比べる評価では使わない
TASKS_PATH = Path(os.environ["G4DA_TASKS_PATH"]) if os.environ.get("G4DA_TASKS_PATH") else DATA_DIR / "tasks.jsonl"
SNAPSHOTS_DIR = DATA_DIR / "snapshots"
GRAPHS_DIR = DATA_DIR / "graphs"
EMBEDDINGS_DIR = DATA_DIR / "embeddings"
TEST_WHEELS_DIR = DATA_DIR / "wheels"
# 公開 wheel に欠けていたテスト依存。公式画像に足して overlay 画像を作る（scripts/build_overlay_image.py）
OVERLAY_REQUIREMENTS = EVALSETS_DIR / "overlay_wheels.txt"
DOCKER_DIR = DATA_DIR / "docker"
SANDBOX_SETUP = DATA_DIR / "sandbox" / "setup.py"

# 実験ディレクトリの中の決まった名前
CONFIG_FILE = "config.yaml"
AGENT_DIR = "agent"
RESULTS_FILE = "results.json"
RECORDS_DIR = "records"
RUNS_DIR = "runs"
BUNDLE_FILE = "submission.zip"
