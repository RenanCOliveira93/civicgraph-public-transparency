from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import func, select

from civicgraph.catalog.models import Entity, EntityMention, ErRun, IdentityOverride
from civicgraph.entity_resolution.service import EntityResolutionService
from civicgraph.evaluation.er_metrics import evaluate, load_truth
from tests.pipeline_helpers import SYNTHETIC, Pipeline, make_settings, publish_snapshot

SOURCES = ("synthetic_company_registry", "synthetic_electoral", "synthetic_municipal_portal", "synthetic_city_council")


@pytest.fixture(scope="module")
def loaded(tmp_path_factory: pytest.TempPathFactory) -> Pipeline:
    pipeline = Pipeline(make_settings(tmp_path_factory.mktemp("er")))
    for source in SOURCES:
        for snapshot in sorted(p.name for p in (SYNTHETIC / source).iterdir()):
            publish_snapshot(pipeline.settings, source, snapshot)
        assert pipeline.run(source).status == "succeeded"
    return pipeline


def _entity_of(pipeline: Pipeline, **filters: str) -> set[str]:
    with pipeline.sessions() as session:
        query = select(EntityMention.entity_id)
        for key, value in filters.items():
            query = query.where(getattr(EntityMention, key) == value)
        return set(session.scalars(query))


def test_metrics_on_synthetic_ground_truth(loaded: Pipeline) -> None:
    result = EntityResolutionService(loaded.settings, loaded.sessions).run()
    metrics = evaluate(
        result.mentions, result.resolution.assignment, load_truth(SYNTHETIC / "_ground_truth" / "people.csv")
    )
    assert metrics.unmapped_mentions == []
    assert metrics.false_merges == [], metrics.false_merges
    assert metrics.precision == 1.0
    assert metrics.recall >= 0.95, metrics.false_splits


def test_planted_scenarios(loaded: Pipeline) -> None:
    EntityResolutionService(loaded.settings, loaded.sessions).run()
    jose = _entity_of(loaded, name_as_published="José Carlos Pereira") | _entity_of(
        loaded, name_as_published="JOSE CARLOS PEREIRA"
    )
    assert len(jose) == 2  # homonyms: servant/partner vs donor
    ricardo, ana = (
        _entity_of(loaded, name_as_published="RICARDO MENEZES LOBO"),
        _entity_of(loaded, name_as_published="ANA BEATRIZ COUTINHO"),
    )
    assert len(ricardo) == 1 and len(ana) == 1 and ricardo != ana  # mask collision
    patricia = _entity_of(loaded, name_as_published="PATRICIA NUNES ARANTE") | _entity_of(
        loaded, name_as_published="PATRICIA NUNES ARANTES"
    )
    assert len(patricia) == 1  # typo in registry linked through the mask
    with loaded.sessions() as session:
        horizonte = session.get(
            Entity,
            "company:"
            + next(iter(_entity_of(loaded, role="registry", name_as_published="CONSTRUTORA HORIZONTE LTDA"))).split(
                ":"
            )[1],
        )
        assert horizonte is not None and len(horizonte.attributes["establishments"]) == 2  # HQ + branch
        mayor = session.scalars(select(Entity).where(Entity.canonical_name == "Helena Prado Valadares")).one()
        assert set(mayor.attributes["roles"]) >= {"servant", "candidate"}


def test_reruns_keep_ids_and_overrides_apply(loaded: Pipeline) -> None:
    service = EntityResolutionService(loaded.settings, loaded.sessions)
    first = service.run()
    second = service.run()
    assert first.resolution.assignment == second.resolution.assignment
    donor = next(m for m in second.mentions if m.name == "ANA BEATRIZ COUTINHO")
    partner = next(m for m in second.mentions if m.name == "RICARDO MENEZES LOBO" and m.role == "partner")
    service.add_override("must_link", partner.mention_id, donor.mention_id, "test", "fixture: force a merge")
    forced = service.run()
    assert forced.resolution.assignment[donor.mention_id] == forced.resolution.assignment[partner.mention_id]
    service.add_override("cannot_link", partner.mention_id, donor.mention_id, "test", "undo")
    undone = service.run()
    assert undone.resolution.assignment[donor.mention_id] != undone.resolution.assignment[partner.mention_id]
    with loaded.sessions() as session:
        assert (
            session.scalar(select(func.count()).select_from(IdentityOverride).where(IdentityOverride.active.is_(False)))
            == 1
        )
        assert session.scalar(select(func.count()).select_from(ErRun)) >= 4


def test_override_requires_reason(loaded: Pipeline) -> None:
    with pytest.raises(ValueError, match="reason"):
        EntityResolutionService(loaded.settings, loaded.sessions).add_override("must_link", "a", "b", "x", " ")


def test_blocked_sources_are_not_resolved(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings = settings.model_copy(update={"quality": settings.quality.model_copy(update={"max_invalid_rate": 0.0})})
    pipeline = Pipeline(settings)
    publish_snapshot(settings, "synthetic_municipal_portal", "2026-01-15")
    assert pipeline.run("synthetic_municipal_portal").status == "blocked"
    result = EntityResolutionService(settings, pipeline.sessions).run()
    assert result.sources == {} and result.mentions == []
