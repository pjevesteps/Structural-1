from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal


@dataclass
class MetricResult:
    name: str
    expected: float
    actual: float
    unit: str
    diff_pct: float
    tol_pct: float
    status: Literal["PASS", "CLOSE", "FAIL"]
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class BenchmarkResult:
    model_id: str
    tier: Literal[1, 2, 3]
    name: str
    category: str
    status: Literal["PASS", "CLOSE", "FAIL", "PENDING_STAAD_ANL"]
    max_abs_diff_pct: float
    metrics: list[MetricResult] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "tier": self.tier,
            "name": self.name,
            "category": self.category,
            "status": self.status,
            "max_abs_diff_pct": round(float(self.max_abs_diff_pct), 4),
            "metrics": [m.to_dict() for m in self.metrics],
            "notes": list(self.notes),
        }


def compare_metric(
    name: str,
    expected: float,
    actual: float,
    unit: str,
    tol_pct: float,
    abs_floor: float = 0.0,
    abs_tol: float = 0.05,
    note: str = "",
) -> MetricResult:
    """
    Compare numerical actual vs expected reference:
      - When |expected| <= abs_floor (near-zero symmetric/orthogonal noise), use |actual - expected| <= abs_tol.
      - Otherwise compute signed % difference ((actual - expected) / |expected|)*100 and check |diff_pct| <= tol_pct.
    """
    exp_f = float(expected)
    act_f = float(actual)
    abs_err = abs(act_f - exp_f)
    if abs(exp_f) <= abs_floor:
        diff_pct = 0.0 if abs_err <= 1e-9 else ((act_f - exp_f) / max(abs_tol, 1e-6)) * tol_pct
        ok = abs_err <= abs_tol
    else:
        diff_pct = ((act_f - exp_f) / abs(exp_f)) * 100.0
        ok = abs(diff_pct) <= tol_pct

    return MetricResult(
        name=name,
        expected=round(exp_f, 4),
        actual=round(act_f, 4),
        unit=unit,
        diff_pct=round(diff_pct, 4),
        tol_pct=float(tol_pct),
        status="PASS" if ok else "FAIL",
        note=note,
    )


def summarize_benchmark_status(metrics: list[MetricResult]) -> tuple[Literal["PASS", "FAIL"], float]:
    if not metrics:
        return "PASS", 0.0
    max_abs = max(abs(m.diff_pct) for m in metrics)
    ok = all(m.status in ("PASS", "CLOSE") for m in metrics)
    return ("PASS" if ok else "FAIL"), round(max_abs, 4)
