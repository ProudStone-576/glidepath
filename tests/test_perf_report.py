import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import perf_report  # noqa: E402


def test_performance_md_is_rendered_from_the_raw_files():
    """Every number in PERFORMANCE.md comes from benchmarks/perf/*.json."""
    assert perf_report.load_raws(), "no raw performance run committed"
    want = perf_report.render(perf_report.load_raws())
    assert (ROOT / "PERFORMANCE.md").read_text(encoding="utf-8").replace("\r\n", "\n") == want


def test_nearest_rank_percentiles():
    xs = [float(i) for i in range(1, 101)]
    assert (perf_report.pct(xs, 0.5), perf_report.pct(xs, 0.95), perf_report.pct(xs, 0.99)) == (50.0, 95.0, 99.0)
    assert perf_report.pct([], 0.5) is None


def test_local_steps_are_measured_without_a_model(monkeypatch):
    from brain_host import as_brain_host

    as_brain_host(monkeypatch, "windows")  # the gate is built for the Windows host it measures
    out = perf_report.measure_local(runs=20)
    assert set(out) == {key for key, _, _ in perf_report.LOCAL_ROWS}
    assert all(s["n"] == 20 and s["p50"] is not None for s in out.values())


def test_a_missing_speech_run_is_reported_not_invented():
    raw = perf_report.load_raws()[0] | {"speech": {"error": ["no audio device"]}}
    text = perf_report.render([raw])
    assert "Not measured on this machine: no audio device" in text
