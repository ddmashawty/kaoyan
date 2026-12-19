"""M1 evaluation gates must fail closed when a scoring population shrinks."""

from copy import deepcopy
from pathlib import Path

import pytest

from kaoyan.eval.runner import regressions, sample_manifest
from scripts.eval_kaoyan import load_baseline

ROOT = Path(__file__).resolve().parents[1]


def test_ci_baseline_requires_all_layers_and_pins_skips():
    baseline = load_baseline(ROOT / "docs/eval/baseline.json")
    assert set(baseline["samples"]["layers"]) == {"L0", "L1", "L2"}
    assert baseline["samples"]["layers"]["L2"]["skipped"] == ["sup-13", "sup-16"]
    assert not regressions(baseline, baseline, 0.02)
    now = deepcopy(baseline)
    del now["layers"]["L2"]
    assert regressions(now, baseline, 0.02) == ["L2: missing layer"]


@pytest.mark.parametrize("value", [None, "0.7", False, float("nan"), float("inf")])
def test_invalid_metric_is_not_a_pass(value):
    base = {"layers": {"L0": {"summary": {"exact": 0.7}}}}
    now = {"layers": {"L0": {"summary": {"exact": value}}}}
    assert regressions(now, base, 0.02) == ["L0.exact: invalid metric"]


def test_missing_group_denominator_and_metric_changes():
    base = {
        "layers": {
            "L1": {"summary": {"rows": 2, "unscorable": 0, "fact_recall": 1.0}, "by_trap": {"scope": {"rows": 1}}}
        }
    }
    now = {"layers": {"L1": {"summary": {"rows": 1, "unscorable": 1}}}}
    assert regressions(now, base, 0.02) == [
        "L1.rows: count changed 2 -> 1",
        "L1.unscorable: count changed 0 -> 1",
        "L1.fact_recall: missing metric",
        "L1[scope]: missing summary",
    ]


@pytest.mark.parametrize(
    ("name", "skipped", "scored"),
    [
        ("L1", "unscorable", "pass"),
        ("L2", "skipped", "scored"),
    ],
)
def test_same_count_cannot_hide_skipped_question_swap(name, skipped, scored):
    gold = [{"id": "a", "split": "dev"}, {"id": "b", "split": "dev"}]
    layers = {name: {"summary": {"rows": 1}, "rows": [{"id": "a", "status": skipped}, {"id": "b", "status": scored}]}}
    base = {"layers": layers, "samples": sample_manifest(gold, layers)}
    changed = deepcopy(layers)
    changed[name]["rows"][0]["id"] = "b"
    changed[name]["rows"][1]["id"] = "a"
    now = {"layers": changed, "samples": sample_manifest(gold, changed)}
    assert regressions(now, base, 0.02) == [f"{name}: scored or skipped question IDs changed"]


def test_public_question_replacement_detected_but_order_and_frozen_data_ignored():
    gold = [{"id": "a", "split": "dev"}, {"id": "b", "split": "dev"}]
    layers = {"L0": {"rows": gold, "summary": {"rows": 2}}}
    samples = sample_manifest(gold, layers)
    assert sample_manifest([*reversed(gold), {"id": "secret", "split": "test"}], layers) == samples
    base = {"layers": layers, "samples": samples}
    now = {"layers": layers, "samples": sample_manifest([gold[1], dict(gold[0], turns=["changed"])], layers)}
    assert regressions(now, base, 0.02) == ["visible gold questions changed"]


def test_m1_preserves_m0_populations_and_records_year_policy_change():
    old = load_baseline(ROOT / "docs/eval/baseline.json")
    new = load_baseline(ROOT / "docs/eval/m1.json")
    assert new["samples"] == old["samples"]
    for name in ("L0", "L2"):
        assert new["layers"][name] == old["layers"][name]
    assert set(new["known_failures"]["L1"]) == {"v1-13"}
    assert len(new["known_failures"]["L1"]["v1-13"]) == 4
