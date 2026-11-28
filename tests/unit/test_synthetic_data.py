from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path

from civicgraph.contracts.identifiers import is_valid_cnpj
from civicgraph.synthetic.generator import IBGE_CODE, SNAPSHOTS, generate
from tests.conftest import REPO_ROOT

DATA = REPO_ROOT / "data" / "synthetic"
MASKED = re.compile(r"^\*\*\*(\.\d{3}\.\d{3}-|\d{6})\*\*$")


def _read_csv(path: Path, encoding: str = "utf-8") -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(path.read_bytes().decode(encoding)), delimiter=";"))


def test_generation_is_byte_identical_to_committed_dataset(tmp_path: Path) -> None:
    written = generate(tmp_path)
    assert written, "generator wrote nothing"
    for path in written:
        relative = path.relative_to(tmp_path)
        committed = DATA / relative
        assert committed.exists(), f"{relative} missing: run `uv run civicgraph synthetic generate`"
        assert committed.read_bytes() == path.read_bytes(), f"{relative} differs from the committed dataset"


def test_identifiers_stay_in_synthetic_namespaces() -> None:
    cnpj_like = re.compile(r"\b[0-9]{2}\.?[0-9]{3}\.?[0-9]{3}/?[0-9]{4}-?[0-9]{2}\b")
    for path in DATA.rglob("*.*"):
        text = path.read_bytes().decode("latin-1" if "electoral" in str(path) else "utf-8")
        for match in cnpj_like.findall(text):
            digits = re.sub(r"\D", "", match)
            if len(digits) != 14:
                continue
            assert digits.startswith("9"), f"{path.name}: CNPJ outside the 9xxxxxxx namespace: {match}"


def test_municipality_codes_use_the_unassigned_99_prefix() -> None:
    snapshot = SNAPSHOTS[0].isoformat()
    agencies = json.loads((DATA / "synthetic_municipal_portal" / snapshot / "orgaos.json").read_text())
    companies = _read_csv(DATA / "synthetic_company_registry" / snapshot / "empresas.csv")
    candidates = _read_csv(DATA / "synthetic_electoral" / snapshot / "consulta_cand_2024_ZZ.csv", "latin-1")
    codes = {a["municipio_ibge"] for a in agencies} | {c["municipio_ibge"] for c in companies}
    codes |= {c["SG_UE"] for c in candidates}
    assert codes == {IBGE_CODE} and IBGE_CODE.startswith("99")


def test_cpfs_are_always_masked() -> None:
    snapshot = SNAPSHOTS[0].isoformat()
    servants = _read_csv(DATA / "synthetic_municipal_portal" / snapshot / "servidores.csv")
    partners = _read_csv(DATA / "synthetic_company_registry" / snapshot / "socios.csv")
    donations = _read_csv(DATA / "synthetic_electoral" / snapshot / "receitas_candidatos_2024_ZZ.csv", "latin-1")
    assert all(MASKED.match(r["cpf"]) for r in servants)
    assert all(MASKED.match(r["cpf_cnpj_socio"]) for r in partners)
    for row in donations:
        doc = row["NR_CPF_CNPJ_DOADOR"]
        assert MASKED.match(doc) or is_valid_cnpj(doc)


def test_planted_scenarios_are_present() -> None:
    first, second = (s.isoformat() for s in SNAPSHOTS)
    portal = DATA / "synthetic_municipal_portal"
    # Homonyms: same name, two different masked CPFs across sources.
    servants = _read_csv(portal / first / "servidores.csv")
    donations = _read_csv(DATA / "synthetic_electoral" / first / "receitas_candidatos_2024_ZZ.csv", "latin-1")
    servant_jc = {r["cpf"] for r in servants if r["nome"] == "José Carlos Pereira"}
    donor_jc = {r["NR_CPF_CNPJ_DOADOR"] for r in donations if r["NM_DOADOR"] == "JOSE CARLOS PEREIRA"}
    assert servant_jc == {"***.302.118-**"} and donor_jc == {"***775940**"}
    # Amended contract: same external id, different value between snapshots.
    v1 = {r["id"]: r["valor"] for r in _read_csv(portal / first / "contratos.csv")}
    v2 = {r["id"]: r["valor"] for r in _read_csv(portal / second / "contratos.csv")}
    assert v1["CT-2025-002"] != v2["CT-2025-002"]
    # Data-quality traps: one exact duplicate row, one CNPJ with wrong check digits, one withdrawn payment.
    rows = (portal / first / "despesas.csv").read_text().splitlines()
    assert len(rows) != len(set(rows))
    expenses = _read_csv(portal / first / "despesas.csv")
    assert any(not is_valid_cnpj(re.sub(r"\W", "", r["favorecido_cnpj"])) for r in expenses)
    assert "OB999998" in {r["id"] for r in expenses}
    assert "OB999998" not in {r["id"] for r in _read_csv(portal / second / "despesas.csv")}
    # Bids keep realistic structure.
    bids = json.loads((portal / first / "licitacoes.json").read_text())
    assert any(b["vencedor_cnpj"] is None for b in bids)
