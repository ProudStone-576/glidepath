import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import speedup_report as report  # noqa: E402


def test_speed_md_is_rendered_from_the_raw_files():
    assert report.runs(), "no raw comparison committed"
    assert report.OUT.read_text(encoding="utf-8").replace("\r\n", "\n") == report.render(report.runs())


def test_a_difference_within_the_noise_is_no_speedup():
    assert report.speedup([[30.0, 31.0], [36.0, 37.0]], [28.0] * 3) == "no change"  # the machine varies by 6
    assert report.speedup([[100.0], [101.0]], [95.0] * 3) == "no change"  # under 10 %
    assert report.speedup([[100.0], [101.0]], [20.0] * 3) == "5.0x"
    assert report.speedup([[100.0], [101.0]], [200.0] * 3) == "2.0x slower"
    assert report.speedup([[100.0], [101.0]], []) == "-"
    assert report.speedup([[100.0], [101.0]], [20.0, 20.0]) == "not judged"


def test_a_target_is_judged_by_its_worst_sample_and_needs_one():
    def run(samples):
        rows = {key: {"unit": "ms", "samples": samples} for _, key, _ in report.TARGETS}
        meta = dict(before="a" * 40, after="b" * 40, date="d", run=1, url="u", name="n")
        return {"meta": meta, "before": [rows, rows], "after": rows}

    assert "| **no** |" in report.render([run([1.0, 1.0, 400.0])])
    assert "| yes |" not in report.render([run([])])
    assert "| **no** |" not in report.render([run([1.0])])
