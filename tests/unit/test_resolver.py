from __future__ import annotations

from civicgraph.config import EntityResolutionSettings
from civicgraph.entity_resolution.mentions import Mention
from civicgraph.entity_resolution.resolver import Override, resolve
from civicgraph.normalization.names import person_name_key
from tests.factories import make_cnpj

S = EntityResolutionSettings()


def person(mid: str, name: str, mask: str | None = None, digest: str | None = None, **context: object) -> Mention:
    return Mention(mid, "person", "src", "t", mid, "r", name, cpf_masked=mask, cpf_digest=digest, context=dict(context))


def servant(mid: str, name: str, mask: str, agency: str, start: str, end: str | None = None) -> Mention:
    return person(mid, name, mask, agency=agency, valid_from=start, valid_to=end, agency_kind="secretariat")


def same(resolution: object, a: str, b: str) -> bool:
    return resolution.assignment[a] == resolution.assignment[b]  # type: ignore[attr-defined]


def test_homonyms_with_different_masks_stay_apart() -> None:
    r = resolve(
        [person("a", "José Carlos Pereira", "***.302.118-**"), person("b", "JOSE CARLOS PEREIRA", "***.775.940-**")], S
    )
    assert not same(r, "a", "b")


def test_mask_collision_with_different_names_stays_apart() -> None:
    mentions = [
        person("a", "Ricardo Menezes Lobo", "***.481.226-**"),
        person("b", "RICARDO MENEZES LOBO", "***.481.226-**"),
        person("c", "ANA BEATRIZ COUTINHO", "***.481.226-**"),
    ]
    r = resolve(mentions, S)
    assert same(r, "a", "b") and not same(r, "a", "c")
    assert r.links["b"].rule == "masked_cpf_and_name_exact"


def test_typo_links_through_mask_with_lower_confidence() -> None:
    r = resolve(
        [
            person("a", "Patrícia Nunes Arantes", "***.159.372-**"),
            person("b", "PATRICIA NUNES ARANTE", "***.159.372-**"),
        ],
        S,
    )
    assert same(r, "a", "b")
    link = r.links["b"]
    assert link.rule == "masked_cpf_and_name_similar" and link.confidence == 0.90
    assert link.evidence["name_similarity"] > 0.9
    assert r.entities[r.assignment["a"]].confidence == 0.90  # weakest link
    assert r.entities[r.assignment["a"]].canonical_name == "Patrícia Nunes Arantes"


def test_digest_beats_name_spelling() -> None:
    r = resolve(
        [person("a", "Deputada Exemplo", digest="d" * 64), person("b", "Dep. Exemplo da Silva", digest="d" * 64)], S
    )
    assert same(r, "a", "b") and r.links["b"].rule == "cpf_digest_exact"


def test_signatory_attaches_only_with_role_context() -> None:
    mentions = [
        servant("sec", "Débora Rezende Zanetti", "***.005.125-**", "SEMOB", "2025-01-01"),
        person("sig_ok", "Débora Rezende Zanetti", agency="SEMOB", on="2025-03-10"),
        person("sig_wrong_agency", "Débora Rezende Zanetti", agency="SEMSA", on="2025-03-10"),
        person("sig_before", "Débora Rezende Zanetti", agency="SEMOB", on="2024-12-01"),
    ]
    r = resolve(mentions, S)
    assert same(r, "sec", "sig_ok") and r.links["sig_ok"].rule == "name_with_role_context"
    assert not same(r, "sec", "sig_wrong_agency") and not same(r, "sec", "sig_before")
    assert {item.mention_id for item in r.review} == {"sig_wrong_agency", "sig_before"}
    assert all(item.confidence == 0.60 for item in r.review)


def test_ambiguous_name_goes_to_review() -> None:
    mentions = [
        servant("s1", "José Carlos Pereira", "***.302.118-**", "SEMSA", "2012-01-01"),
        servant("s2", "José Carlos Pereira", "***.775.940-**", "SEMSA", "2015-01-01"),
        person("sig", "José Carlos Pereira", agency="SEMSA", on="2025-03-10"),
    ]
    r = resolve(mentions, S)
    assert not same(r, "sig", "s1") and not same(r, "sig", "s2")
    [item] = r.review
    assert "ambiguous" in item.reason and len(item.candidate_entity_ids) == 2


def test_manual_overrides_win() -> None:
    mentions = [person("a", "Ana Souza", "***.111.222-**"), person("b", "Ana Souza", "***.111.222-**"),
                person("c", "A. Souza")]  # fmt: skip
    split = resolve(mentions, S, [Override("cannot_link", "a", "b", "analyst", "different birth dates in source")])
    assert not same(split, "a", "b")
    joined = resolve(mentions, S, [Override("must_link", "a", "c", "analyst", "same signature in document")])
    assert same(joined, "a", "c") and joined.links["c"].rule == "manual_must_link"
    stale = resolve(mentions, S, [Override("must_link", "a", "gone", "x", "y")])
    assert len(stale.stale_overrides) == 1


def test_companies_group_by_cnpj_root_and_flag_name_mismatch() -> None:
    hq, branch = make_cnpj("925633140001"), make_cnpj("925633140002")
    mentions = [
        Mention("reg", "company", "reg", "company", hq, "registry", "CONSTRUTORA HORIZONTE LTDA", cnpj=hq),
        Mention("c1", "company", "p", "contract", "1", "supplier", "Construtora Horizonte Ltda.", cnpj=branch),
        Mention("e1", "company", "p", "expense", "2", "payee", "Padaria Pão Quente", cnpj=hq),
    ]
    r = resolve(mentions, S)
    assert len({r.assignment[m] for m in ("reg", "c1", "e1")}) == 1
    assert r.assignment["reg"] == "company:92563314"
    assert r.links["c1"].rule == "cnpj_root" and r.links["c1"].confidence == 0.99
    assert r.links["e1"].rule == "cnpj_exact" and "warning" in r.links["e1"].evidence
    assert r.entities["company:92563314"].canonical_name == "CONSTRUTORA HORIZONTE LTDA"


def test_ids_are_stable_and_merges_leave_redirects() -> None:
    a, b = person("a", "Ana Souza", "***.111.222-**"), person("b", "ANA SOUZA")
    first = resolve([a, b], S)
    assert not same(first, "a", "b")  # name-only, no context -> separate
    previous = dict(first.assignment)
    again = resolve([a, b], S, previous=previous)
    assert again.assignment == first.assignment
    merged = resolve([a, b], S, [Override("must_link", "a", "b", "x", "y")], previous=previous)
    assert merged.assignment["a"] == merged.assignment["b"] == first.assignment["a"]
    assert merged.redirects == {first.assignment["b"]: first.assignment["a"]}


def test_ablation_name_only_merging_would_create_false_merges() -> None:
    """Why the conservative rules matter: a naive 'same folded name' rule merges both homonyms."""
    a, b = person("a", "José Carlos Pereira", "***.302.118-**"), person("b", "JOSE CARLOS PEREIRA", "***.775.940-**")
    assert person_name_key(a.name) == person_name_key(b.name)  # naive rule would merge
    assert not same(resolve([a, b], S), "a", "b")  # our rules do not
