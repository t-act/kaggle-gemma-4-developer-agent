import json

from src.trajectory import repeat_stats, tool_calls


def test_同じ呼び出しの連続と重複を数える():
    a = ("coder", "read_file", '{"path": "a.py"}')
    b = ("coder", "run_command", '{"command": "pytest"}')

    stats = repeat_stats([a, b, b, b, a])

    assert stats["calls"] == 5
    assert stats["duplicates"] == 3
    assert stats["max_streak"] == 3
    assert stats["top"]["tool"] == "run_command"
    assert stats["top"]["count"] == 3


def test_引数が違えば同じ呼び出しとみなさない():
    stats = repeat_stats([("coder", "read_file", '{"path": "a.py"}'), ("coder", "read_file", '{"path": "b.py"}')])

    assert stats["duplicates"] == 0
    assert stats["max_streak"] == 1


def test_呼び出しのない_trace_は_0_件になる():
    assert repeat_stats([]) == {"calls": 0, "duplicates": 0, "max_streak": 0, "top": None}


def test_保存された_trace_からツール呼び出しだけを取り出す(tmp_path):
    from adk_eval_core.tracing.trace import SessionTrace, TraceEntry

    trace = SessionTrace()
    trace.start()
    trace._add(TraceEntry(timestamp=0.0, elapsed=0.0, event_type="thinking", author="coder", content="..."))
    trace._add(
        TraceEntry(
            timestamp=0.0,
            elapsed=1.0,
            event_type="tool_call",
            author="coder",
            tool_name="read_file",
            tool_args={"path": "a.py"},
        )
    )
    path = tmp_path / "trace_x.json"
    trace.save(path)

    assert tool_calls(path) == [("coder", "read_file", json.dumps({"path": "a.py"}))]
