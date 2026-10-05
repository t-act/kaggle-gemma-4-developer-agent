"""公式のサンドボックス画像に、公開 wheel に欠けていたテスト依存を pip で入れた overlay 画像を作る。

wheels ディレクトリに足す方式は採らない。swegemma は wheel を展開した tar を名前だけで一時ディレクトリに
キャッシュするため足した wheel が反映されず、pytest のプラグイン（pytest_httpbin）は展開の対象から外されている。
足すのは evalsets/overlay_wheels.txt の版に固定したものだけで、data/wheels にある名前は入れない。
"""

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from src.paths import EVALSETS_DIR, OVERLAY_REQUIREMENTS, TEST_WHEELS_DIR
from src.stack import SANDBOX_IMAGE, SANDBOX_PROFILES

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


# 画像の種類ごとに、overlay の依存に足す依存の一覧
EXTRA_REQUIREMENTS = {"overlay": [], "overlay-fastapi": [EVALSETS_DIR / "overlay_fastapi_wheels.txt"]}


def requirements(profile):
    reqs = []
    for path in [OVERLAY_REQUIREMENTS, *EXTRA_REQUIREMENTS[profile]]:
        reqs += [line.strip() for line in path.read_text().splitlines() if line.strip() and not line.startswith("#")]
    return reqs


PIN_STARLETTE = "starlette-0.47.3-py3-none-any.whl"
PINNED_DOCKERFILE = """FROM {base}
COPY base/ /tmp/base/
RUN pip install --no-cache-dir --no-index --no-deps --force-reinstall /tmp/base/*.whl && rm -rf /tmp/base \\
 && touch /usr/local/lib/python3.13/site-packages/.swegemma_base_injected
"""


def build_pinned(image):
    """採点の仕組みが入れる依存（wheels の各最新版）を画像に先に入れ、starlette だけ古い版にし、入れ直しの印を置く。"""
    from swegemma.harness import container_setup

    base, _, _, _ = container_setup._inspect_wheels_dir(TEST_WHEELS_DIR)
    wheels = [w for w in base if not w.name.lower().startswith("starlette-")] + [TEST_WHEELS_DIR / PIN_STARLETTE]
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "base"
        dest.mkdir()
        for w in wheels:
            (dest / w.name).write_bytes(w.read_bytes())
        (Path(tmp) / "Dockerfile").write_text(PINNED_DOCKERFILE.format(base=SANDBOX_PROFILES["overlay-fastapi"]))
        subprocess.run(
            ["docker", "build", "--platform", "linux/amd64", "--provenance=false", "--sbom=false", "-t", image, tmp],
            check=True,
        )
    print(f"{image}（overlay-fastapi + 依存 {len(wheels)} 個を事前に導入、{PIN_STARLETTE}）")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", default="overlay", choices=[*sorted(EXTRA_REQUIREMENTS), "overlay-fastapi-s047"])
    args = parser.parse_args()
    image = SANDBOX_PROFILES[args.profile]
    if args.profile == "overlay-fastapi-s047":
        build_pinned(image)
        return
    if not TEST_WHEELS_DIR.is_dir():
        sys.exit(f"{TEST_WHEELS_DIR} がない。make data で競技データを展開する")
    public = {normalize(p.name.split("-")[0]) for p in TEST_WHEELS_DIR.glob("*.whl")}
    reqs = requirements(args.profile)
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
                image,
                tmp,
            ],
            check=True,
        )
    image_id = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image], capture_output=True, text=True, check=True
    ).stdout.strip()
    print(f"{image} {image_id}（{SANDBOX_IMAGE} + {len(reqs)} パッケージ）")


if __name__ == "__main__":
    main()
