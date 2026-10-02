"""公式のサンドボックス画像に、公開 wheel に欠けていたテスト依存を pip で入れた overlay 画像を作る。

wheels ディレクトリに足す方式は採らない。swegemma は wheel を展開した tar を名前だけで一時ディレクトリに
キャッシュするため足した wheel が反映されず、pytest のプラグイン（pytest_httpbin）は展開の対象から外されている。
足すのは evalsets/overlay_wheels.txt の版に固定したものだけで、data/wheels にある名前は入れない。
"""

import re
import subprocess
import sys
import tempfile
from pathlib import Path

from src.paths import OVERLAY_REQUIREMENTS, TEST_WHEELS_DIR
from src.stack import OVERLAY_IMAGE, SANDBOX_IMAGE

# サンドボックスの画像（python:3.13-slim、linux/amd64）に合う wheel だけを取る
PLATFORM_ARGS = [
    "--only-binary=:all:",
    "--python-version",
    "3.13",
    "--implementation",
    "cp",
    *[a for p in ("manylinux2014_x86_64", "manylinux_2_17_x86_64", "manylinux_2_28_x86_64") for a in ("--platform", p)],
]
DOCKERFILE = f"""FROM {SANDBOX_IMAGE}
COPY overlay/ /tmp/overlay/
RUN pip install --no-cache-dir --no-index --no-deps /tmp/overlay/*.whl && rm -rf /tmp/overlay
"""


def normalize(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def requirements():
    lines = OVERLAY_REQUIREMENTS.read_text().splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def main():
    if not TEST_WHEELS_DIR.is_dir():
        sys.exit(f"{TEST_WHEELS_DIR} がない。make data で競技データを展開する")
    public = {normalize(p.name.split("-")[0]) for p in TEST_WHEELS_DIR.glob("*.whl")}
    reqs = requirements()
    clash = [r for r in reqs if normalize(r.split("==")[0]) in public]
    if clash:
        sys.exit(f"data/wheels にある名前は足さない（採点の土台の版を変えないため）: {clash}")

    with tempfile.TemporaryDirectory() as tmp:
        overlay = Path(tmp) / "overlay"
        # 依存の解決は要らない。足す wheel は版まで固定してあり、残りは公式画像と data/wheels にある
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "download",
                "--quiet",
                "--no-deps",
                "--dest",
                str(overlay),
                *PLATFORM_ARGS,
                *reqs,
            ],
            check=True,
        )
        (Path(tmp) / "Dockerfile").write_text(DOCKERFILE)
        subprocess.run(
            [
                "docker",
                "build",
                "--platform",
                "linux/amd64",
                "--provenance=false",
                "--sbom=false",
                "-t",
                OVERLAY_IMAGE,
                tmp,
            ],
            check=True,
        )
    image_id = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", OVERLAY_IMAGE], capture_output=True, text=True, check=True
    ).stdout.strip()
    print(f"{OVERLAY_IMAGE} {image_id}（{SANDBOX_IMAGE} + {len(reqs)} パッケージ）")


if __name__ == "__main__":
    main()
