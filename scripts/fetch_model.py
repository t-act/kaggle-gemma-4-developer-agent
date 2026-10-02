"""採点と同じモデル（gemma-4-31b-it-qat-w4a16-ct、約 23GB）を取得し、パスを models/MODEL_PATH に記録する。"""

import argparse

from src.paths import MODELS_DIR
from src.runner import MODEL_PATH_FILE
from src.stack import HF_MODEL_ID, HF_MODEL_REVISION, KAGGLE_MODEL_HANDLE


def fetch_kaggle():
    import kagglehub

    return kagglehub.model_download(KAGGLE_MODEL_HANDLE)


def fetch_hf():
    from huggingface_hub import snapshot_download

    return snapshot_download(
        HF_MODEL_ID, revision=HF_MODEL_REVISION, local_dir=MODELS_DIR / f"hf-{HF_MODEL_REVISION[:8]}"
    )


def main():
    parser = argparse.ArgumentParser(description="評価に使うモデルを取得する")
    parser.add_argument(
        "--source",
        choices=["kaggle", "hf"],
        default="kaggle",
        help="既定は公式ノートと同じ Kaggle の版。hf は Kaggle から取れないときの代替（同じファイルのリビジョン）",
    )
    args = parser.parse_args()

    path = fetch_kaggle() if args.source == "kaggle" else fetch_hf()
    MODELS_DIR.mkdir(exist_ok=True)
    MODEL_PATH_FILE.write_text(f"{path}\n")
    print(f"{path} を {MODEL_PATH_FILE} に記録した")


if __name__ == "__main__":
    main()
