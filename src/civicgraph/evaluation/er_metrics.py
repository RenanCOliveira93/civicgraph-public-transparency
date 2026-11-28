"""Entity-resolution metrics against the synthetic ground truth (pairwise precision/recall, false merges/splits).

The oracle maps each person mention to a true person using the generator's ``_ground_truth/people.csv``:
mentions with a masked CPF are matched on the six visible digits (disambiguated by name when two people share
them); name-only mentions are matched on the exact folded name, which is unique for every name-only role in the
synthetic world.
"""

from __future__ import annotations

import csv
from collections import defaultdict
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path

from civicgraph.entity_resolution.mentions import Mention
from civicgraph.normalization.names import name_similarity, person_name_key


@dataclass(frozen=True)
class TruePerson:
    key: str
    name: str
    mask_digits: str


@dataclass
class ErMetrics:
    mentions: int
    pairs_predicted: int
    pairs_true: int
    true_positive_pairs: int
    precision: float
    recall: float
    f1: float
    false_merges: list[tuple[str, str]] = field(default_factory=list)
    false_splits: list[tuple[str, str]] = field(default_factory=list)
    unmapped_mentions: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "mentions": self.mentions,
            "pairs_predicted": self.pairs_predicted,
            "pairs_true": self.pairs_true,
            "true_positive_pairs": self.true_positive_pairs,
            "precision": round(self.precision, 4),
            "recall": round(self.recall, 4),
            "f1": round(self.f1, 4),
            "false_merges": len(self.false_merges),
            "false_splits": len(self.false_splits),
            "unmapped_mentions": len(self.unmapped_mentions),
        }


def load_truth(path: Path) -> list[TruePerson]:
    with path.open(encoding="utf-8") as fh:
        return [TruePerson(r["person_key"], r["name"], r["cpf_mask_digits"]) for r in csv.DictReader(fh, delimiter=";")]


def oracle(mention: Mention, people: list[TruePerson]) -> str | None:
    key = person_name_key(mention.name)
    if mention.cpf_masked:
        digits = mention.cpf_masked.replace("*", "").replace(".", "").replace("-", "")
        candidates = [p for p in people if p.mask_digits == digits]
        if len(candidates) > 1:
            candidates = [max(candidates, key=lambda p: name_similarity(person_name_key(p.name), key))]
    else:
        candidates = [p for p in people if person_name_key(p.name) == key]
    return candidates[0].key if len(candidates) == 1 else None


def evaluate(mentions: list[Mention], assignment: dict[str, str], people: list[TruePerson]) -> ErMetrics:
    persons = [m for m in mentions if m.entity_type == "person"]
    truth: dict[str, str] = {}
    unmapped: list[str] = []
    for m in persons:
        key = oracle(m, people)
        if key is None:
            unmapped.append(m.mention_id)
        else:
            truth[m.mention_id] = key
    ids = sorted(truth)
    predicted_pairs = {(a, b) for a, b in combinations(ids, 2) if assignment[a] == assignment[b]}
    true_pairs = {(a, b) for a, b in combinations(ids, 2) if truth[a] == truth[b]}
    tp = len(predicted_pairs & true_pairs)
    precision = tp / len(predicted_pairs) if predicted_pairs else 1.0
    recall = tp / len(true_pairs) if true_pairs else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    # Report errors per entity pair rather than per mention pair, so one bad merge is one finding.
    merges: dict[tuple[str, str], tuple[str, str]] = {}
    for a, b in sorted(predicted_pairs - true_pairs):
        merges.setdefault(tuple(sorted((truth[a], truth[b]))), (a, b))  # type: ignore[arg-type]
    splits: dict[str, tuple[str, str]] = defaultdict(tuple)  # type: ignore[arg-type]
    for a, b in sorted(true_pairs - predicted_pairs):
        splits.setdefault(truth[a], (a, b))
    return ErMetrics(
        mentions=len(persons),
        pairs_predicted=len(predicted_pairs),
        pairs_true=len(true_pairs),
        true_positive_pairs=tp,
        precision=precision,
        recall=recall,
        f1=f1,
        false_merges=list(merges.values()),
        false_splits=list(splits.values()),
        unmapped_mentions=unmapped,
    )
