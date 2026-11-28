"""Deterministic generator for the fictional municipality of Nova Aurélia.

Writes raw files that imitate the layouts of real Brazilian portals (semicolon CSVs, ``dd/mm/aaaa`` dates,
``1.234,56`` amounts, latin-1 electoral files, masked CPFs in two styles) so the ingestion and normalization
layers are exercised realistically. Everything is fictional and lives in collision-free namespaces:

- IBGE code ``9900001`` (no Brazilian state uses code 99), UF ``ZZ``;
- CNPJ roots ``9xxxxxxx`` (the numeric range was never issued before the 2026 alphanumeric CNPJ);
- CPFs only as masks (``***.ddd.ddd-**`` / ``***dddddd**``), never full numbers.

The planted scenarios (name variants, homonyms, branch CNPJs, supplier concentration, a spending spike,
an amended contract, malformed rows) are listed in ``data/synthetic/README.md``. They are test patterns for
retrieval and entity resolution; they say nothing about any real person, company or municipality.
"""

from __future__ import annotations

import csv
import io
import json
import random
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from civicgraph.contracts.identifiers import cnpj_check_digits, format_cnpj

SEED = 20241006  # first round of the 2024 municipal elections
IBGE_CODE = "9900001"
MUNICIPALITY = "Nova Aurélia"
UF = "ZZ"
EXPENSE_PREFIX = {"empenho": "NE", "liquidacao": "NL", "pagamento": "OB"}  # nota de empenho, liquidação, OB
SNAPSHOTS = (date(2026, 1, 15), date(2026, 7, 15))
DATA_END = {SNAPSHOTS[0]: date(2025, 12, 31), SNAPSHOTS[1]: date(2026, 6, 30)}
TERM_START, TERM_END = date(2025, 1, 1), date(2028, 12, 31)

FIRST_NAMES = (
    "Ana",
    "Bruno",
    "Carla",
    "Daniel",
    "Eduarda",
    "Fábio",
    "Gabriela",
    "Hugo",
    "Isabela",
    "João",
    "Karina",
    "Lucas",
    "Mariana",
    "Nelson",
    "Olívia",
    "Paulo",
    "Renata",
    "Sérgio",
    "Tatiane",
    "Vítor",
    "Yara",
    "Wagner",
    "Beatriz",
    "Caio",
    "Débora",
    "Elias",
    "Fernanda",
    "Gustavo",
    "Heloísa",
    "Igor",
)
LAST_NAMES = (
    "Albuquerque",
    "Barros",
    "Cardoso",
    "Damasceno",
    "Esteves",
    "Fonseca",
    "Guimarães",
    "Holanda",
    "Igarashi",
    "Junqueira",
    "Lacerda",
    "Macedo",
    "Nogueira",
    "Ourique",
    "Pimentel",
    "Quintela",
    "Rezende",
    "Sampaio",
    "Toledo",
    "Uchoa",
    "Vasconcelos",
    "Xavier",
    "Zanetti",
    "Bittencourt",
    "Coutinho",
    "Drummond",
)
PARTIES = ("PAZ", "PRA", "PVN", "UNI", "PSC")  # fictional abbreviations

AGENCIES = (
    ("PREF", "Prefeitura Municipal de Nova Aurélia", "executive", None),
    ("SEMOB", "Secretaria Municipal de Obras e Infraestrutura", "secretariat", "PREF"),
    ("SEMSA", "Secretaria Municipal de Saúde", "secretariat", "PREF"),
    ("SEMED", "Secretaria Municipal de Educação", "secretariat", "PREF"),
    ("SEMAD", "Secretaria Municipal de Administração", "secretariat", "PREF"),
    ("SAAE", "Serviço Autônomo de Água e Esgoto de Nova Aurélia", "autarchy", "PREF"),
    ("CAMARA", "Câmara Municipal de Nova Aurélia", "legislative", None),
)


# --------------------------------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------------------------------


def br_money(value: Decimal) -> str:
    """1234.5 -> '1.234,50' (Brazilian portal format)."""
    text = f"{value:,.2f}"
    return text.replace(",", "X").replace(".", ",").replace("X", ".")


def br_date(value: date) -> str:
    return value.strftime("%d/%m/%Y")


def strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def money(rng: random.Random, low: int, high: int) -> Decimal:
    return Decimal(rng.randint(low * 100, high * 100)) / 100


def q2(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass
class Person:
    key: str
    name: str
    cpf_mid: str  # the six visible digits of a masked CPF

    @property
    def cpf_dotted(self) -> str:
        return f"***.{self.cpf_mid[:3]}.{self.cpf_mid[3:]}-**"

    @property
    def cpf_plain(self) -> str:
        return f"***{self.cpf_mid}**"


@dataclass
class Company:
    key: str
    root: str
    legal_name: str
    trade_name: str
    sector: str
    opened_at: date
    partners: list[tuple[Person, str, date]] = field(default_factory=list)
    branch: str = "0001"

    @property
    def cnpj(self) -> str:
        base = self.root + self.branch
        return base + cnpj_check_digits(base)


@dataclass
class World:
    people: dict[str, Person]
    companies: dict[str, Company]
    servants: list[dict[str, Any]]
    candidates: list[dict[str, Any]]
    donations: list[dict[str, Any]]
    bids: list[dict[str, Any]]
    contracts: list[dict[str, Any]]
    expenses: list[dict[str, Any]]
    proposals: list[dict[str, Any]]
    votes: list[dict[str, Any]]
    party_roots: dict[str, str]


# --------------------------------------------------------------------------------------------------
# World building
# --------------------------------------------------------------------------------------------------


class _Builder:
    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)  # noqa: S311 - reproducible fixtures, not security
        self.people: dict[str, Person] = {}
        self.used_mids: set[str] = set()
        self.used_roots: set[str] = set()

    def person(self, key: str, name: str | None = None, mid: str | None = None) -> Person:
        if key in self.people:
            return self.people[key]
        if name is None:
            name = f"{self.rng.choice(FIRST_NAMES)} {self.rng.choice(LAST_NAMES)} {self.rng.choice(LAST_NAMES)}"
        while mid is None or mid in self.used_mids:
            mid = f"{self.rng.randint(0, 999_999):06d}"
        self.used_mids.add(mid)
        self.people[key] = Person(key, name, mid)
        return self.people[key]

    def root(self) -> str:
        while True:
            root = "9" + f"{self.rng.randint(0, 9_999_999):07d}"
            if root not in self.used_roots:
                self.used_roots.add(root)
                return root


def build_world(seed: int = SEED) -> World:
    b = _Builder(seed)
    rng = b.rng

    # --- People with planted roles --------------------------------------------------------------
    mayor = b.person("mayor", "Helena Prado Valadares")
    vice = b.person("vice_mayor", "Otávio Brandão Lins")
    mayor_rivals = [b.person("mayor_rival_1"), b.person("mayor_rival_2")]
    councillors = [b.person("councillor_0", "Marcos Teles Aguiar", "640213")]
    councillors += [b.person(f"councillor_{i}") for i in range(1, 9)]
    losing_council = [b.person(f"council_candidate_{i}") for i in range(8)]
    # Homonyms: the same printed name, different people (different masked CPF). Must never be merged.
    jc_servant = b.person("jose_carlos_servant", "José Carlos Pereira", "302118")
    jc_donor = b.person("jose_carlos_donor", "José Carlos Pereira", "775940")
    ricardo = b.person("ricardo", "Ricardo Menezes Lobo", "481226")
    patricia = b.person("patricia", "Patrícia Nunes Arantes", "159372")
    alfa_partner = b.person("alfa_partner", "Fernanda Lacerda Toledo", "820457")
    # Mask collision: a different person whose six visible CPF digits equal Ricardo's. Must not be merged.
    mask_twin = Person("mask_twin", "Ana Beatriz Coutinho", ricardo.cpf_mid)
    b.people[mask_twin.key] = mask_twin

    # --- Companies ------------------------------------------------------------------------------
    def company(key: str, legal: str, trade: str, sector: str, partners: Iterable[Person]) -> Company:
        opened = date(2005, 1, 1) + timedelta(days=rng.randint(0, 6500))
        comp = Company(key, b.root(), legal, trade, sector, opened)
        for idx, partner in enumerate(partners):
            role = "Sócio-Administrador" if idx == 0 else "Sócio"
            comp.partners.append((partner, role, opened + timedelta(days=rng.randint(0, 900))))
        return comp

    companies = {
        c.key: c
        for c in (
            company("horizonte", "Construtora Horizonte Ltda", "Horizonte Obras", "obras", [ricardo]),
            company("pavimentar", "Pavimentar Engenharia S.A.", "Pavimentar", "obras", [patricia, b.person("p1")]),
            company("alfa", "Alfa Serviços Gerais Ltda", "Alfa Serviços", "servicos", [alfa_partner]),
            company("medsul", "MedSul Distribuidora de Medicamentos Ltda", "MedSul", "saude", [b.person("p2")]),
            company("vitalis", "Vitalis Produtos Hospitalares Ltda", "Vitalis", "saude", [jc_servant]),
            company("clinimed", "Clinimed Equipamentos Eireli", "Clinimed", "saude", [b.person("p3")]),
            company("saber", "Editora Saber Escolar Ltda", "Saber Escolar", "educacao", [b.person("p4")]),
            company("nutribem", "Nutribem Alimentação Coletiva Ltda", "Nutribem", "educacao", [b.person("p5")]),
            company("transvia", "Transvia Transporte Escolar Ltda", "Transvia", "educacao", [b.person("p6")]),
            company("datacenter", "Nuvem Municipal Tecnologia Ltda", "Nuvem Municipal", "ti", [b.person("p7")]),
            company(
                "papelaria",
                "Papelaria Central do Vale Ltda",
                "Papelaria Central",
                "servicos",
                [b.person("p8")],
            ),
            company("aguaviva", "Água Viva Saneamento Ltda", "Água Viva", "saneamento", [b.person("p9")]),
            company("hidrotec", "Hidrotec Bombas e Tubos Ltda", "Hidrotec", "saneamento", [b.person("p10")]),
            company(
                "concretiza",
                "Concretiza Materiais de Construção Ltda",
                "Concretiza",
                "obras",
                [b.person("p11")],
            ),
        )
    }
    # Branch office of Horizonte (same root, branch 0002) used on one contract.
    horizonte_branch = Company(
        "horizonte_filial",
        companies["horizonte"].root,
        "Construtora Horizonte Ltda",
        "Horizonte Obras",
        "obras",
        companies["horizonte"].opened_at,
        list(companies["horizonte"].partners),
        branch="0002",
    )

    # --- Servants ---------------------------------------------------------------------------------
    servants: list[dict[str, Any]] = []

    def servant(p: Person, title: str, agency: str, link: str, start: date, end: date | None = None) -> None:
        servants.append(
            {
                "matricula": f"{1000 + len(servants):05d}",
                "person": p,
                "cargo": title,
                "orgao": agency,
                "vinculo": link,
                "inicio": start,
                "fim": end,
            }
        )

    servant(mayor, "Prefeita", "PREF", "eletivo", TERM_START, TERM_END)
    servant(vice, "Vice-Prefeito", "PREF", "eletivo", TERM_START, TERM_END)
    for agency, *_ in AGENCIES[1:6]:
        servant(b.person(f"secretary_{agency}"), f"Secretário(a) - {agency}", agency, "comissionado", TERM_START)
    # A secretary replaced mid-term (temporal validity).
    servants[3]["fim"] = date(2025, 6, 30)
    servant(b.person("secretary_SEMSA_2"), "Secretário(a) - SEMSA", "SEMSA", "comissionado", date(2025, 7, 1))
    servant(jc_servant, "Farmacêutico", "SEMSA", "efetivo", date(2012, 3, 1))
    for i in range(24):
        agency = AGENCIES[1 + i % 5][0]
        start = date(2008, 1, 1) + timedelta(days=rng.randint(0, 6000))
        servant(
            b.person(f"servant_{i}"),
            rng.choice(["Assistente Administrativo", "Engenheiro", "Professor", "Enfermeiro", "Técnico"]),
            agency,
            "efetivo",
            start,
        )
    for c in councillors:
        servant(c, "Vereador(a)", "CAMARA", "eletivo", TERM_START, TERM_END)

    # --- Candidates and donations (2024 election) -------------------------------------------------
    candidates: list[dict[str, Any]] = []

    def candidate(p: Person, office: str, elected: bool) -> dict[str, Any]:
        row = {
            "sq": f"2400{len(candidates) + 1:05d}",
            "person": p,
            "office": office,
            "elected": elected,
            "party": rng.choice(PARTIES),
            "number": rng.randint(10, 99) if office == "PREFEITO" else rng.randint(10000, 99999),
        }
        candidates.append(row)
        return row

    cand_mayor = candidate(mayor, "PREFEITO", True)
    candidate(vice, "VICE-PREFEITO", True)
    for p in mayor_rivals:
        candidate(p, "PREFEITO", False)
    cand_council = [candidate(p, "VEREADOR", True) for p in councillors]
    cand_council += [candidate(p, "VEREADOR", False) for p in losing_council]

    donations: list[dict[str, Any]] = []
    party_roots = {party: b.root() for party in PARTIES}

    def donation(cand: dict[str, Any], donor: Person | None, amount: Decimal, when: date) -> None:
        donations.append(
            {
                "id": f"REC{len(donations) + 1:06d}",
                "cand": cand,
                "donor": donor,
                "amount": q2(amount),
                "date": when,
            }
        )

    election_window = (date(2024, 8, 16), date(2024, 10, 5))

    def campaign_day() -> date:
        span = (election_window[1] - election_window[0]).days
        return election_window[0] + timedelta(days=rng.randint(0, span))

    # Planted: partners of suppliers donating to elected officials.
    donation(cand_mayor, ricardo, Decimal("15000.00"), date(2024, 9, 10))
    donation(cand_council[0], patricia, Decimal("8000.00"), date(2024, 9, 18))
    donation(cand_council[2], alfa_partner, Decimal("2500.00"), date(2024, 9, 25))
    donation(cand_council[4], jc_donor, Decimal("1200.00"), date(2024, 9, 2))  # homonym, NOT the servant
    donation(cand_council[11], mask_twin, Decimal("700.00"), date(2024, 9, 12))  # same mask as Ricardo
    for cand in candidates:
        donation(cand, None, money(rng, 5000, 60000), campaign_day())  # party fund transfer
        for _ in range(rng.randint(1, 4)):
            donor = b.person(f"donor_{len(b.people)}")
            donation(cand, donor, money(rng, 100, 5000), campaign_day())

    # --- Bids, contracts, expenses ----------------------------------------------------------------
    bids: list[dict[str, Any]] = []
    contracts: list[dict[str, Any]] = []
    expenses: list[dict[str, Any]] = []

    def bid(
        agency: str,
        obj: str,
        participants: list[Company],
        winner: Company | None,
        opened: date,
        estimate: Decimal,
        modality: str = "Pregão Eletrônico",
    ) -> dict[str, Any]:
        status = "Homologada" if winner else rng.choice(["Deserta", "Cancelada"])
        row = {
            "id": f"LIC-{opened.year}-{len(bids) + 1:03d}",
            "numero": f"{len(bids) + 1:03d}/{opened.year}",
            "modalidade": modality,
            "objeto": obj,
            "orgao": agency,
            "abertura": opened,
            "situacao": status,
            "estimado": q2(estimate),
            "participantes": participants,
            "vencedor": winner,
        }
        bids.append(row)
        return row

    def contract(
        agency: str,
        supplier: Company,
        obj: str,
        value: Decimal,
        signed: date,
        months: int,
        bid_row: dict[str, Any] | None,
        signer: Person,
    ) -> dict[str, Any]:
        row = {
            "id": f"CT-{signed.year}-{len(contracts) + 1:03d}",
            "numero": f"{len(contracts) + 1:03d}/{signed.year}",
            "orgao": agency,
            "fornecedor": supplier,
            "objeto": obj,
            "valor": q2(value),
            "assinatura": signed,
            "inicio": signed + timedelta(days=1),
            "fim": signed + timedelta(days=30 * months),
            "licitacao": bid_row["id"] if bid_row else None,
            "signatario": signer,
        }
        contracts.append(row)
        return row

    def secretary_on(agency: str, day: date) -> Person:
        if agency == "SEMSA" and day >= date(2025, 7, 1):
            return b.people["secretary_SEMSA_2"]
        return b.people[f"secretary_{agency}"]

    def tender(
        agency: str,
        obj: str,
        pool: list[str],
        winner: str,
        opened: date,
        value: Decimal,
        months: int,
        supplier: Company | None = None,
    ) -> dict[str, Any]:
        participants = [companies[k] for k in pool]
        bid_row = bid(agency, obj, participants, companies[winner], opened, value * Decimal("1.08"))
        signed = opened + timedelta(days=rng.randint(20, 40))
        signer = secretary_on(agency, signed)
        return contract(agency, supplier or companies[winner], obj, value, signed, months, bid_row, signer)

    # (agency, object, participants, winner, opened, contract value, months, contracting branch)
    tenders: list[tuple[str, str, list[str], str, date, str, int, Company | None]] = [
        ("SEMOB", "Pavimentação asfáltica de vias do bairro Jardim Primavera", ["horizonte", "pavimentar",
         "concretiza"], "horizonte", date(2025, 2, 10), "2350000.00", 12, None),
        ("SEMOB", "Reforma da Praça Central e passeios públicos", ["horizonte", "pavimentar"], "pavimentar",
         date(2025, 3, 5), "780000.00", 8, None),
        ("SEMOB", "Construção de ponte sobre o Córrego Fundo", ["horizonte", "concretiza"], "horizonte",
         date(2025, 4, 22), "1640000.00", 14, horizonte_branch),
        ("SEMOB", "Recapeamento da Avenida das Acácias", ["pavimentar", "horizonte", "concretiza"], "pavimentar",
         date(2025, 8, 4), "1120000.00", 10, None),
        ("SEMSA", "Fornecimento de medicamentos da farmácia básica", ["medsul", "vitalis", "clinimed"], "medsul",
         date(2025, 1, 20), "3200000.00", 12, None),
        ("SEMSA", "Fornecimento de insumos hospitalares", ["medsul", "vitalis"], "medsul", date(2025, 5, 12),
         "1450000.00", 12, None),
        ("SEMSA", "Material de curativo e EPIs", ["vitalis", "clinimed", "medsul"], "vitalis", date(2025, 6, 2),
         "210000.00", 12, None),
        ("SEMSA", "Manutenção de equipamentos de diagnóstico", ["clinimed", "vitalis"], "clinimed",
         date(2025, 7, 7), "160000.00", 12, None),
        ("SEMED", "Aquisição de livros didáticos complementares", ["saber", "papelaria"], "saber",
         date(2025, 1, 28), "420000.00", 6, None),
        ("SEMED", "Alimentação escolar", ["nutribem", "papelaria"], "nutribem", date(2025, 2, 3), "1980000.00", 12,
         None),
        ("SEMED", "Transporte escolar rural", ["transvia"], "transvia", date(2025, 2, 3), "860000.00", 12,
         None),
        ("SEMAD", "Serviços de limpeza e conservação predial", ["alfa"], "alfa", date(2025, 3, 17), "540000.00", 12,
         None),
        ("SEMAD", "Hospedagem em nuvem e suporte de sistemas", ["datacenter"], "datacenter", date(2025, 4, 1),
         "390000.00", 24, None),
        ("SAAE", "Fornecimento de bombas submersas", ["hidrotec", "aguaviva"], "hidrotec", date(2025, 5, 19),
         "310000.00", 6, None),
        ("SAAE", "Operação de estação de tratamento", ["aguaviva", "hidrotec"], "aguaviva", date(2025, 6, 23),
         "1250000.00", 24, None),
    ]  # fmt: skip
    for agency, obj, pool, winner, opened, value, months, branch in tenders:
        tender(agency, obj, pool, winner, opened, Decimal(value), months, branch)
    # A bid that failed (no winner, so no contract).
    bid("SEMOB", "Drenagem pluvial do bairro Vila Nova", [companies["horizonte"], companies["pavimentar"]], None,
        date(2025, 9, 15), Decimal("900000.00"), modality="Concorrência")  # fmt: skip
    # Direct contracting (no bid) – dispensa.
    contract(
        "SEMAD",
        companies["papelaria"],
        "Material de expediente (dispensa)",
        Decimal("48000.00"),
        date(2025, 2, 14),
        6,
        None,
        secretary_on("SEMAD", date(2025, 2, 14)),
    )

    # Expenses: commitment at signature, monthly liquidation + payment until the contract ends.
    def add_expense(stage: str, ct: dict[str, Any], amount: Decimal, when: date, commitment: str | None) -> str:
        eid = f"{EXPENSE_PREFIX[stage]}{len(expenses) + 1:06d}"
        expenses.append(
            {
                "id": eid,
                "fase": stage,
                "contrato": ct,
                "valor": q2(amount),
                "data": when,
                "empenho": commitment,
            }
        )
        return eid

    last_day = DATA_END[SNAPSHOTS[-1]]
    for ct in contracts:
        commitment = add_expense("empenho", ct, ct["valor"], ct["assinatura"], None)
        months = max(1, (ct["fim"] - ct["inicio"]).days // 30)
        installment = ct["valor"] / months
        for m in range(months):
            when = ct["inicio"] + timedelta(days=30 * m + 25)
            if when > last_day:
                break
            noise = Decimal(rng.randint(-300, 300)) / 10000  # +-3 %
            amount = installment * (1 + noise)
            add_expense("liquidacao", ct, amount, when, commitment)
            add_expense("pagamento", ct, amount, when + timedelta(days=rng.randint(3, 12)), commitment)

    # Planted spike: extra year-end payments by SEMOB in December 2025.
    for ct in (c for c in contracts if c["orgao"] == "SEMOB"):
        extra = q2(ct["valor"] * Decimal("0.22"))
        commitment = add_expense("empenho", ct, extra, date(2025, 12, 1), None)
        add_expense("liquidacao", ct, extra, date(2025, 12, 12), commitment)
        add_expense("pagamento", ct, extra, date(2025, 12, 19), commitment)

    # --- City council -----------------------------------------------------------------------------
    proposals: list[dict[str, Any]] = []
    votes: list[dict[str, Any]] = []
    topics = [
        ("Projeto de Lei", "Institui o programa municipal de manutenção de vias públicas"),
        ("Projeto de Lei", "Autoriza crédito suplementar para obras de pavimentação"),
        ("Indicação", "Indica a construção de ponte sobre o Córrego Fundo"),
        ("Projeto de Lei", "Dispõe sobre a transparência de filas na saúde municipal"),
        ("Requerimento", "Requer informações sobre contratos de alimentação escolar"),
        ("Projeto de Lei", "Cria o conselho municipal de saneamento"),
        ("Projeto de Lei", "Denomina a Praça Central como Praça das Acácias"),
        ("Indicação", "Indica a ampliação do transporte escolar rural"),
        ("Projeto de Lei", "Institui a semana municipal de dados abertos"),
        ("Projeto de Lei", "Autoriza convênio para reforma de unidades básicas de saúde"),
        ("Requerimento", "Requer relatório de execução de obras de drenagem"),
        ("Projeto de Lei", "Altera o código de posturas do município"),
    ]
    for idx, (kind, title) in enumerate(topics):
        presented = date(2025, 2, 3) + timedelta(days=35 * idx)
        authors = [councillors[0]] if idx in (0, 1) else rng.sample(councillors, k=rng.randint(1, 2))
        voted = kind == "Projeto de Lei"
        proposal = {
            "id": f"PROP-{presented.year}-{idx + 1:03d}",
            "numero": f"{idx + 1:03d}/{presented.year}",
            "tipo": kind,
            "ementa": title,
            "apresentacao": presented,
            "autores": authors,
            "situacao": "Aprovado" if voted else "Encaminhado",
        }
        proposals.append(proposal)
        if voted:
            session = presented + timedelta(days=21)
            for c in councillors:
                value = rng.choices(["sim", "nao", "abstencao", "ausente"], weights=[70, 15, 8, 7])[0]
                votes.append(
                    {
                        "id": f"VOT-{proposal['id']}-{c.key}",
                        "proposal": proposal,
                        "date": session,
                        "voter": c,
                        "value": value,
                    }
                )

    all_companies = dict(companies, horizonte_filial=horizonte_branch)
    return World(
        b.people,
        all_companies,
        servants,
        candidates,
        donations,
        bids,
        contracts,
        expenses,
        proposals,
        votes,
        party_roots,
    )


# --------------------------------------------------------------------------------------------------
# Rendering raw files
# --------------------------------------------------------------------------------------------------


def _csv(rows: list[list[str]], header: list[str], quote_all: bool = False) -> str:
    buffer = io.StringIO()
    writer = csv.writer(
        buffer, delimiter=";", lineterminator="\n", quoting=csv.QUOTE_ALL if quote_all else csv.QUOTE_MINIMAL
    )
    writer.writerow(header)
    writer.writerows(rows)
    return buffer.getvalue()


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def _variant(name: str, style: int) -> str:
    """Different portals print the same company name differently."""
    if style == 0:
        return name
    if style == 1:
        return strip_accents(name).upper()
    if style == 2:
        return name.replace(" Ltda", " Ltda.")
    return name.upper().replace(" LTDA", " LIMITADA")


def render_municipal(world: World, snapshot: date) -> dict[str, bytes]:
    end = DATA_END[snapshot]
    files: dict[str, bytes] = {}
    files["orgaos.json"] = _json(
        [
            {
                "codigo": code,
                "nome": name,
                "tipo": kind,
                "orgao_superior": parent,
                "municipio_ibge": IBGE_CODE,
            }
            for code, name, kind, parent in AGENCIES
        ]
    ).encode()

    servant_rows = [
        [
            s["matricula"],
            s["person"].name,
            s["person"].cpf_dotted,
            s["cargo"],
            s["orgao"],
            s["vinculo"],
            br_date(s["inicio"]),
            br_date(s["fim"]) if s["fim"] and s["fim"] <= end else "",
        ]
        for s in world.servants
        if s["inicio"] <= end
    ]
    files["servidores.csv"] = _csv(
        servant_rows,
        ["matricula", "nome", "cpf", "cargo", "orgao", "vinculo", "data_inicio", "data_fim"],
    ).encode()

    bids = [
        {
            "id": bd["id"],
            "numero": bd["numero"],
            "modalidade": bd["modalidade"],
            "objeto": bd["objeto"],
            "orgao": bd["orgao"],
            "data_abertura": br_date(bd["abertura"]),
            "situacao": bd["situacao"],
            "valor_estimado": br_money(bd["estimado"]),
            "participantes": [
                {"cnpj": format_cnpj(c.cnpj), "razao_social": _variant(c.legal_name, i % 2)}
                for i, c in enumerate(bd["participantes"])
            ],
            "vencedor_cnpj": format_cnpj(bd["vencedor"].cnpj) if bd["vencedor"] else None,
        }
        for bd in world.bids
        if bd["abertura"] <= end
    ]
    files["licitacoes.json"] = _json(bids).encode()

    contract_rows = []
    for idx, ct in enumerate(c for c in world.contracts if c["assinatura"] <= end):
        value = ct["valor"]
        if ct["id"] == "CT-2025-002" and snapshot >= SNAPSHOTS[1]:
            value = q2(value * Decimal("1.25"))  # planted: amendment (aditivo) published in the second snapshot
        cnpj = ct["fornecedor"].cnpj
        contract_rows.append(
            [
                ct["id"],
                ct["numero"],
                ct["orgao"],
                format_cnpj(cnpj) if idx % 3 else cnpj,
                _variant(ct["fornecedor"].legal_name, 1 if idx % 2 else 0),
                ct["objeto"],
                br_money(value),
                br_date(ct["assinatura"]),
                br_date(ct["inicio"]),
                br_date(ct["fim"]),
                ct["licitacao"] or "",
                ct["signatario"].name,
            ]
        )
    files["contratos.csv"] = _csv(
        contract_rows,
        [
            "id",
            "numero",
            "orgao",
            "fornecedor_cnpj",
            "fornecedor_nome",
            "objeto",
            "valor",
            "data_assinatura",
            "vigencia_inicio",
            "vigencia_fim",
            "licitacao_id",
            "signatario",
        ],
    ).encode()

    expense_rows = []
    for ex in (e for e in world.expenses if e["data"] <= end):
        idx = int(ex["id"][2:])  # style keyed to the record, so it is stable across snapshots
        ct = ex["contrato"]
        supplier: Company = ct["fornecedor"]
        cnpj = format_cnpj(supplier.cnpj) if idx % 4 else supplier.cnpj
        expense_rows.append(
            [
                ex["id"],
                ex["fase"],
                ct["orgao"],
                cnpj,
                _variant(supplier.legal_name, idx % 4),
                br_money(ex["valor"]),
                br_date(ex["data"]),
                f"{ex['fase'].upper()} REF. CONTRATO {ct['numero']} - {ct['objeto']}",
                ct["id"],
                ex["empenho"] or "",
            ]
        )
    # Planted data-quality problems: an exact duplicate row and a CNPJ with wrong check digits.
    expense_rows.insert(10, list(expense_rows[9]))
    broken = list(expense_rows[20])
    broken[0], broken[3] = "NE999999", broken[3][:-1] + str((int(broken[3][-1]) + 1) % 10)
    expense_rows.append(broken)
    if snapshot == SNAPSHOTS[0]:
        # Planted: a payment present only in the first snapshot (later withdrawn by the portal).
        ghost = list(expense_rows[30])
        ghost[0] = "OB999998"
        expense_rows.append(ghost)
    files["despesas.csv"] = _csv(
        expense_rows,
        [
            "id",
            "fase",
            "orgao",
            "favorecido_cnpj",
            "favorecido_nome",
            "valor",
            "data",
            "historico",
            "contrato_id",
            "empenho_id",
        ],
    ).encode()
    return files


# Planted typo: the registry misspells one partner's surname (same masked CPF).
REGISTRY_TYPOS = {"patricia": "PATRICIA NUNES ARANTE"}


def render_ground_truth(world: World) -> dict[str, bytes]:
    """Evaluation oracle: who is who. Used only by entity-resolution metrics, never by the pipeline."""
    rows = [[p.key, p.name, p.cpf_mid] for p in sorted(world.people.values(), key=lambda p: p.key)]
    return {"people.csv": _csv(rows, ["person_key", "name", "cpf_mask_digits"]).encode()}


def render_company_registry(world: World) -> dict[str, bytes]:
    companies = list(world.companies.values())
    rows = [
        [
            c.cnpj,
            c.legal_name.upper(),
            c.trade_name.upper(),
            c.opened_at.strftime("%Y%m%d"),
            "ATIVA",
            IBGE_CODE,
        ]
        for c in companies
    ]
    partner_rows = [
        [c.cnpj, REGISTRY_TYPOS.get(person.key, person.name.upper()), person.cpf_plain, role, since.strftime("%Y%m%d")]
        for c in companies
        if c.branch == "0001"
        for person, role, since in c.partners
    ]
    return {
        "empresas.csv": _csv(
            rows, ["cnpj", "razao_social", "nome_fantasia", "data_abertura", "situacao", "municipio_ibge"]
        ).encode(),
        "socios.csv": _csv(
            partner_rows, ["cnpj", "nome_socio", "cpf_cnpj_socio", "qualificacao", "data_entrada"]
        ).encode(),
    }


def render_electoral(world: World) -> dict[str, bytes]:
    cand_rows = [
        [
            "2024",
            "ELEIÇÃO ORDINÁRIA",
            UF,
            IBGE_CODE,
            MUNICIPALITY.upper(),
            c["office"],
            c["sq"],
            str(c["number"]),
            strip_accents(c["person"].name).upper(),
            c["person"].name.split()[0].upper(),
            c["person"].cpf_dotted,
            c["party"],
            "ELEITO" if c["elected"] else "NÃO ELEITO",
        ]
        for c in world.candidates
    ]
    party_roots = world.party_roots
    receipt_rows = []
    for d in world.donations:
        donor: Person | None = d["donor"]
        if donor is None:
            base = party_roots[d["cand"]["party"]] + "0001"
            doc, name, origin = (
                base + cnpj_check_digits(base),
                f"DIRETORIO MUNICIPAL {d['cand']['party']}",
                ("Recursos de partido político"),
            )
        else:
            doc, name, origin = (
                donor.cpf_plain,
                strip_accents(donor.name).upper(),
                "Recursos de pessoas físicas",
            )
        receipt_rows.append(
            [
                "2024",
                d["cand"]["sq"],
                d["cand"]["office"],
                d["id"],
                doc,
                name,
                origin,
                br_money(d["amount"]),
                br_date(d["date"]),
            ]
        )
    header_c = [
        "ANO_ELEICAO",
        "DS_ELEICAO",
        "SG_UF",
        "SG_UE",
        "NM_UE",
        "DS_CARGO",
        "SQ_CANDIDATO",
        "NR_CANDIDATO",
        "NM_CANDIDATO",
        "NM_URNA_CANDIDATO",
        "NR_CPF_CANDIDATO",
        "SG_PARTIDO",
        "DS_SIT_TOT_TURNO",
    ]
    header_r = [
        "AA_ELEICAO",
        "SQ_CANDIDATO",
        "DS_CARGO",
        "SQ_RECEITA",
        "NR_CPF_CNPJ_DOADOR",
        "NM_DOADOR",
        "DS_ORIGEM_RECEITA",
        "VR_RECEITA",
        "DT_RECEITA",
    ]
    # The TSE publishes latin-1 (ISO-8859-1) files with every field quoted.
    return {
        f"consulta_cand_2024_{UF}.csv": _csv(cand_rows, header_c, quote_all=True).encode("latin-1"),
        f"receitas_candidatos_2024_{UF}.csv": _csv(receipt_rows, header_r, quote_all=True).encode("latin-1"),
    }


def render_council(world: World, snapshot: date) -> dict[str, bytes]:
    end = DATA_END[snapshot]
    proposals = [
        {
            "id": p["id"],
            "numero": p["numero"],
            "tipo": p["tipo"],
            "ementa": p["ementa"],
            "data_apresentacao": p["apresentacao"].isoformat(),
            "autores": [a.name for a in p["autores"]],
            "situacao": p["situacao"] if p["apresentacao"] + timedelta(days=21) <= end else "Em tramitação",
        }
        for p in world.proposals
        if p["apresentacao"] <= end
    ]
    votes = [
        {
            "id": v["id"],
            "proposicao_id": v["proposal"]["id"],
            "data_sessao": v["date"].isoformat(),
            "vereador": v["voter"].name,
            "voto": v["value"],
        }
        for v in world.votes
        if v["date"] <= end
    ]
    return {"proposicoes.json": _json(proposals).encode(), "votacoes.json": _json(votes).encode()}


def generate(out_dir: Path, seed: int = SEED) -> list[Path]:
    """Write every synthetic source snapshot under ``out_dir``. Returns the written paths."""
    world = build_world(seed)
    plan: dict[str, dict[date, dict[str, bytes]]] = {
        "synthetic_municipal_portal": {s: render_municipal(world, s) for s in SNAPSHOTS},
        "synthetic_city_council": {s: render_council(world, s) for s in SNAPSHOTS},
        "synthetic_company_registry": {SNAPSHOTS[0]: render_company_registry(world)},
        "synthetic_electoral": {SNAPSHOTS[0]: render_electoral(world)},
    }
    written: list[Path] = []
    for source_id, snapshots in plan.items():
        for snapshot, files in snapshots.items():
            target = out_dir / source_id / snapshot.isoformat()
            target.mkdir(parents=True, exist_ok=True)
            for name, payload in files.items():
                path = target / name
                path.write_bytes(payload)
                written.append(path)
    truth_dir = out_dir / "_ground_truth"
    truth_dir.mkdir(parents=True, exist_ok=True)
    for name, payload in render_ground_truth(world).items():
        (truth_dir / name).write_bytes(payload)
        written.append(truth_dir / name)
    return sorted(written)
