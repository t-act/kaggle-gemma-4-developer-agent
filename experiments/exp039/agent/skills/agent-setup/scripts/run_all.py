"""前段の準備を 1 回の呼び出しで済ませる: 編集の道具の準備とテストの保護（robust-edit）のあと、issue の手がかりを集める。

exp034 では前段が 2 つの skill を呼び、その出力を見たあとで issue を解き続けた（57 回中 22 回）。
robust-edit の作者の形（呼び出し 1 回と DONE）では 48 回中 47 回止まったため、呼び出しを 1 回にまとめる。
引数は gather.py と同じ（issue のタイトル、続けてコード上の名前）。
setup_protect_tests.py・setup.py・edit_tool.py は robust-edit（Apache 2.0、LICENSE.txt）をそのまま写したもの。
"""

import runpy
import sys

# どちらも ADK が skill を書き出した一時ディレクトリの scripts/ から相対で読む
runpy.run_path("scripts/setup_protect_tests.py", run_name="__main__")
print()
sys.argv = ["scripts/gather.py", *sys.argv[1:]]
runpy.run_path("scripts/gather.py", run_name="__main__")
print("\nSetup is complete. The next agent solves the issue.")
