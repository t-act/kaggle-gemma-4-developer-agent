import pytest

from src.metric import paired_comparison, sign_test_p, wilson_interval


def test_wilson_区間は観測した率を含み_0_と_1_の外に出ない():
    low, high = wilson_interval(0, 30)
    assert low == 0.0 and 0.0 < high < 0.2
    low, high = wilson_interval(30, 30)
    assert 0.8 < low < 1.0 and high == pytest.approx(1.0)
    low, high = wilson_interval(10, 30)
    assert low < 10 / 30 < high


def test_符号検定は勝ち負けが同数なら_p_が_1():
    assert sign_test_p(3, 3) == 1.0
    assert sign_test_p(0, 0) == 1.0


def test_符号検定は_10_勝_0_敗なら有意():
    assert sign_test_p(10, 0) == pytest.approx(2 / 2**10)


def test_親との比較は同じタスクだけで勝ち負けを数える():
    child = {"a": 1.0, "b": 0.0, "c": 1.0, "only_child": 1.0}
    parent = {"a": 0.0, "b": 0.0, "c": 1.0, "only_parent": 0.0}

    result = paired_comparison(child, parent)

    assert (result["n"], result["wins"], result["losses"], result["ties"]) == (3, 1, 0, 2)
    assert result["delta"] == pytest.approx(1 / 3)


def test_複数_run_の平均は半分以上解けたタスクを解決とみなす():
    result = paired_comparison({"a": 0.5}, {"a": 0.0})
    assert result["wins"] == 1
