"""Data-quality checks run after each ingestion. ``error`` failures block graph loading for that source."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal

from civicgraph.config import QualitySettings

Severity = Literal["error", "warn"]

# (child type, child field, parent type, parent key field) – references resolvable inside one source.
REFERENCES: tuple[tuple[str, str, str, str], ...] = (
    ("expense", "contract_external_id", "contract", "external_id"),
    ("expense", "agency_external_id", "public_agency", "external_id"),
    ("contract", "bid_external_id", "bid", "external_id"),
    ("contract", "agency_external_id", "public_agency", "external_id"),
    ("bid", "agency_external_id", "public_agency", "external_id"),
    ("public_servant", "agency_external_id", "public_agency", "external_id"),
    ("vote", "proposal_external_id", "proposal", "external_id"),
    ("donation", "candidate_external_id", "candidate", "external_id"),
    ("partnership", "company_cnpj", "company", "cnpj"),
)
# Optional fields whose coverage we track (warn only): (record type, field, minimum share filled).
COMPLETENESS: tuple[tuple[str, str, float], ...] = (
    ("expense", "supplier_name", 0.9),
    ("contract", "bid_external_id", 0.5),
    ("public_servant", "person.cpf_masked", 0.9),
)


@dataclass(frozen=True)
class CheckResult:
    check_name: str
    record_type: str
    severity: Severity
    passed: bool
    observed: float
    threshold: float
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class RunCounts:
    """Per record type counters collected while parsing one run."""

    seen: Counter[str] = field(default_factory=Counter)
    invalid: Counter[str] = field(default_factory=Counter)
    duplicates: Counter[str] = field(default_factory=Counter)


def _get(payload: dict[str, Any], dotted: str) -> Any:
    value: Any = payload
    for part in dotted.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return value


def _business_dates(payloads: Iterable[dict[str, Any]]) -> Iterable[date]:
    for payload in payloads:
        valid_from = _get(payload, "provenance.valid_from")
        if valid_from:
            yield date.fromisoformat(valid_from)


def run_quality_checks(
    current: dict[str, list[dict[str, Any]]],
    counts: RunCounts,
    retrieved_at: datetime | None,
    settings: QualitySettings,
    check_freshness: bool = True,
) -> list[CheckResult]:
    """``current`` maps record type -> current record payloads (``model_dump(mode='json')``)."""
    results: list[CheckResult] = []

    for record_type in sorted(set(counts.seen) | set(counts.invalid)):
        total = counts.seen[record_type] + counts.invalid[record_type]
        invalid_rate = counts.invalid[record_type] / total if total else 0.0
        results.append(
            CheckResult(
                "invalid_rate",
                record_type,
                "error",
                invalid_rate <= settings.max_invalid_rate,
                round(invalid_rate, 6),
                settings.max_invalid_rate,
                {"invalid": counts.invalid[record_type], "total": total},
            )
        )
        seen = counts.seen[record_type]
        duplicate_rate = counts.duplicates[record_type] / seen if seen else 0.0
        results.append(
            CheckResult(
                "duplicate_rate",
                record_type,
                "warn",
                duplicate_rate <= settings.max_duplicate_rate,
                round(duplicate_rate, 6),
                settings.max_duplicate_rate,
                {"duplicates": counts.duplicates[record_type]},
            )
        )

    for child, child_field, parent, parent_field in REFERENCES:
        children = [p for p in current.get(child, []) if p.get(child_field)]
        if not children or parent not in current:
            continue
        keys = {p.get(parent_field) for p in current[parent]}
        dangling = sorted({p[child_field] for p in children if p[child_field] not in keys})
        resolved = sum(1 for p in children if p[child_field] in keys) / len(children)
        results.append(
            CheckResult(
                f"ref:{child_field}->{parent}",
                child,
                "error",
                resolved >= settings.min_referential_integrity,
                round(resolved, 6),
                settings.min_referential_integrity,
                {"dangling_sample": dangling[:5]},
            )
        )

    for record_type, dotted, minimum in COMPLETENESS:
        rows = current.get(record_type, [])
        if not rows:
            continue
        filled = sum(1 for p in rows if _get(p, dotted) not in (None, "")) / len(rows)
        results.append(
            CheckResult(f"completeness:{dotted}", record_type, "warn", filled >= minimum, round(filled, 6), minimum)
        )

    if check_freshness and retrieved_at is not None:
        dates = list(_business_dates(p for rows in current.values() for p in rows))
        if dates:
            past = [d for d in dates if d <= retrieved_at.date()]
            newest = max(past) if past else min(dates)
            staleness = (retrieved_at.date() - newest).days
            results.append(
                CheckResult(
                    "freshness_days",
                    "*",
                    "warn",
                    staleness <= settings.max_staleness_days,
                    float(staleness),
                    float(settings.max_staleness_days),
                    {"newest_business_date": newest.isoformat()},
                )
            )
    return results
