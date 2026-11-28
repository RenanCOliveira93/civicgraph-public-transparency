"""Source-specific parsers: raw payload -> contract-validated records (or ``Rejected``).

Bump a parser's ``version`` whenever its output can change; backfill re-parses payloads stored with an older
parser version.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator
from datetime import date
from typing import Any

from civicgraph.contracts.records import (
    AgencyKind,
    BidRecord,
    BidStatus,
    CandidateRecord,
    CompanyRecord,
    ContractRecord,
    DonationRecord,
    DonorKind,
    ExpenseRecord,
    ExpenseStage,
    MunicipalityRecord,
    PartnershipRecord,
    PersonRef,
    ProposalRecord,
    PublicAgencyRecord,
    PublicServantRecord,
    VoteRecord,
    VoteValue,
)
from civicgraph.normalization.parsing import (
    ParseError,
    ParseItem,
    PayloadContext,
    PiiHasher,
    PolicyExclusionError,
    Rejected,
    canonical_document,
    clean_text,
    guarded,
    optional_date,
    optional_text,
    parse_br_date,
    parse_br_money,
    parse_cnpj,
    parse_masked_cpf,
    read_csv,
)

RowParser = Callable[[PayloadContext], Iterator[ParseItem]]


class _FileDispatchParser:
    """Routes each payload to a handler by file name; unknown files are rejected, not ignored."""

    version = "0"
    handlers: dict[str, RowParser]

    def parse(self, ctx: PayloadContext) -> Iterator[ParseItem]:
        handler = self.handlers.get(ctx.payload.file_name)
        if handler is None:
            yield Rejected("unknown", ctx.payload.file_name, "invalid", "no parser for this file", "")
            return
        yield from handler(ctx)


# --------------------------------------------------------------------------------------------------
# Municipal transparency portal (synthetic layout)
# --------------------------------------------------------------------------------------------------

BID_STATUS = {
    "homologada": BidStatus.AWARDED,
    "deserta": BidStatus.DESERTED,
    "cancelada": BidStatus.CANCELLED,
}


def _agencies(ctx: PayloadContext) -> Iterator[ParseItem]:
    for index, row in enumerate(json.loads(ctx.payload.content)):
        locator = f"{ctx.payload.file_name}#/{index}"

        def build(row: dict[str, Any] = row, locator: str = locator) -> PublicAgencyRecord:
            return PublicAgencyRecord(
                external_id=row["codigo"],
                provenance=ctx.provenance(locator),
                name=clean_text(row["nome"]),
                kind=AgencyKind(row["tipo"]),
                municipality_code=row["municipio_ibge"],
                parent_external_id=row.get("orgao_superior"),
            )

        yield guarded("public_agency", locator, row, build)


def _servants(ctx: PayloadContext) -> Iterator[ParseItem]:
    for line, row in read_csv(ctx.payload.content):
        locator = f"{ctx.payload.file_name}#row={line}"

        def build(row: dict[str, str] = row, locator: str = locator) -> PublicServantRecord:
            start, end = parse_br_date(row["data_inicio"]), optional_date(row["data_fim"])
            return PublicServantRecord(
                external_id=row["matricula"],
                provenance=ctx.provenance(locator, start, end),
                person=PersonRef(name=clean_text(row["nome"]), cpf_masked=parse_masked_cpf(row["cpf"])),
                role_title=clean_text(row["cargo"]),
                agency_external_id=row["orgao"],
                appointment=clean_text(row["vinculo"]),
                valid_from=start,
                valid_to=end,
            )

        yield guarded("public_servant", locator, row, build)


def _bids(ctx: PayloadContext) -> Iterator[ParseItem]:
    for index, row in enumerate(json.loads(ctx.payload.content)):
        locator = f"{ctx.payload.file_name}#/{index}"

        def build(row: dict[str, Any] = row, locator: str = locator) -> BidRecord:
            participants = [(parse_cnpj(p["cnpj"]), clean_text(p["razao_social"])) for p in row["participantes"]]
            opened = parse_br_date(row["data_abertura"])
            return BidRecord(
                external_id=row["id"],
                provenance=ctx.provenance(locator, opened),
                number=row["numero"],
                modality=clean_text(row["modalidade"]),
                object_description=clean_text(row["objeto"]),
                agency_external_id=row["orgao"],
                opened_at=opened,
                status=BID_STATUS.get(row["situacao"].lower(), BidStatus.OPEN),
                estimated_value=parse_br_money(row["valor_estimado"]) if row.get("valor_estimado") else None,
                participant_cnpjs=tuple(c for c, _ in participants),
                participant_names=dict(participants),
                winner_cnpj=parse_cnpj(row["vencedor_cnpj"]) if row.get("vencedor_cnpj") else None,
            )

        yield guarded("bid", locator, row, build)


def _contracts(ctx: PayloadContext) -> Iterator[ParseItem]:
    for line, row in read_csv(ctx.payload.content):
        locator = f"{ctx.payload.file_name}#row={line}"

        def build(row: dict[str, str] = row, locator: str = locator) -> ContractRecord:
            start, end = parse_br_date(row["vigencia_inicio"]), parse_br_date(row["vigencia_fim"])
            signatory = optional_text(row.get("signatario"))
            return ContractRecord(
                external_id=row["id"],
                provenance=ctx.provenance(locator, start, end),
                number=row["numero"],
                agency_external_id=row["orgao"],
                supplier_cnpj=parse_cnpj(row["fornecedor_cnpj"]),
                supplier_name=optional_text(row["fornecedor_nome"]),
                object_description=clean_text(row["objeto"]),
                value=parse_br_money(row["valor"]),
                signed_at=parse_br_date(row["data_assinatura"]),
                valid_from=start,
                valid_to=end,
                bid_external_id=optional_text(row.get("licitacao_id")),
                signatory=PersonRef(name=signatory) if signatory else None,
            )

        yield guarded("contract", locator, row, build)


def _expenses(ctx: PayloadContext) -> Iterator[ParseItem]:
    for line, row in read_csv(ctx.payload.content):
        locator = f"{ctx.payload.file_name}#row={line}"

        def build(row: dict[str, str] = row, locator: str = locator) -> ExpenseRecord:
            when = parse_br_date(row["data"])
            return ExpenseRecord(
                external_id=row["id"],
                provenance=ctx.provenance(locator, when, when),
                stage=ExpenseStage(row["fase"]),
                agency_external_id=row["orgao"],
                supplier_cnpj=parse_cnpj(row["favorecido_cnpj"]),
                supplier_name=optional_text(row["favorecido_nome"]),
                amount=parse_br_money(row["valor"]),
                occurred_at=when,
                description=clean_text(row["historico"]),
                contract_external_id=optional_text(row.get("contrato_id")),
                commitment_external_id=optional_text(row.get("empenho_id")),
            )

        yield guarded("expense", locator, row, build)


class MunicipalPortalParser(_FileDispatchParser):
    version = "1"

    def __init__(self) -> None:
        self.handlers = {
            "orgaos.json": _agencies,
            "servidores.csv": _servants,
            "licitacoes.json": _bids,
            "contratos.csv": _contracts,
            "despesas.csv": _expenses,
        }


# --------------------------------------------------------------------------------------------------
# Company registry (Receita-like layout)
# --------------------------------------------------------------------------------------------------


def _companies(ctx: PayloadContext) -> Iterator[ParseItem]:
    for line, row in read_csv(ctx.payload.content):
        locator = f"{ctx.payload.file_name}#row={line}"

        def build(row: dict[str, Any] = row, locator: str = locator) -> CompanyRecord:
            return CompanyRecord(
                external_id=canonical_document(row["cnpj"]),
                provenance=ctx.provenance(locator),
                cnpj=parse_cnpj(row["cnpj"]),
                legal_name=clean_text(row["razao_social"]),
                trade_name=optional_text(row["nome_fantasia"]),
                opened_at=optional_date(row["data_abertura"]),
                status=optional_text(row["situacao"]),
                municipality_code=optional_text(row["municipio_ibge"]),
            )

        yield guarded("company", locator, row, build)


def _partners(ctx: PayloadContext) -> Iterator[ParseItem]:
    for line, row in read_csv(ctx.payload.content):
        locator = f"{ctx.payload.file_name}#row={line}"

        def build(row: dict[str, str] = row, locator: str = locator) -> PartnershipRecord:
            company = parse_cnpj(row["cnpj"])
            document = canonical_document(row["cpf_cnpj_socio"])
            since = optional_date(row["data_entrada"])
            person, partner_cnpj = None, None
            if len(document) == 14 and "*" not in document:
                partner_cnpj = parse_cnpj(document)
            else:
                person = PersonRef(
                    name=clean_text(row["nome_socio"]), cpf_masked=parse_masked_cpf(row["cpf_cnpj_socio"])
                )
            # External id: the registry has no row id; company + partner document + role is unique per company.
            key = hashlib.sha256(f"{company}|{document}|{row['nome_socio']}|{row['qualificacao']}".encode()).hexdigest()
            return PartnershipRecord(
                external_id=f"{company}-{key[:16]}",
                provenance=ctx.provenance(locator, since),
                company_cnpj=company,
                partner_person=person,
                partner_cnpj=partner_cnpj,
                role=clean_text(row["qualificacao"]),
                since=since,
            )

        yield guarded("partnership", locator, row, build)


class CompanyRegistryParser(_FileDispatchParser):
    version = "1"

    def __init__(self) -> None:
        self.handlers = {"empresas.csv": _companies, "socios.csv": _partners}


# --------------------------------------------------------------------------------------------------
# Electoral (TSE layout: latin-1, quoted)
# --------------------------------------------------------------------------------------------------

ELECTED = {"ELEITO", "ELEITO POR QP", "ELEITO POR MÉDIA", "ELEITO POR MEDIA"}


def _municipal_term(election_year: int) -> tuple[date, date]:
    """Municipal mandates start on 1 January after the election and last four years."""
    return date(election_year + 1, 1, 1), date(election_year + 4, 12, 31)


def _candidates(ctx: PayloadContext) -> Iterator[ParseItem]:
    seen_municipalities: set[str] = set()
    for line, row in read_csv(ctx.payload.content, encoding="latin-1"):
        locator = f"{ctx.payload.file_name}#row={line}"
        if row.get("SG_UE") and row["SG_UE"] not in seen_municipalities:
            seen_municipalities.add(row["SG_UE"])

            def build_municipality(row: dict[str, Any] = row, locator: str = locator) -> MunicipalityRecord:
                return MunicipalityRecord(
                    external_id=row["SG_UE"],
                    provenance=ctx.provenance(locator),
                    ibge_code=row["SG_UE"],
                    name=clean_text(row["NM_UE"]).title(),
                    uf=row["SG_UF"],
                )

            yield guarded("municipality", locator, row, build_municipality)

        def build(row: dict[str, str] = row, locator: str = locator) -> CandidateRecord:
            year = int(row["ANO_ELEICAO"])
            elected = clean_text(row["DS_SIT_TOT_TURNO"]).upper() in ELECTED
            start, end = _municipal_term(year) if elected else (None, None)
            return CandidateRecord(
                external_id=row["SQ_CANDIDATO"],
                provenance=ctx.provenance(locator, start, end),
                person=PersonRef(
                    name=clean_text(row["NM_CANDIDATO"]), cpf_masked=parse_masked_cpf(row["NR_CPF_CANDIDATO"])
                ),
                ballot_name=clean_text(row["NM_URNA_CANDIDATO"]),
                office=clean_text(row["DS_CARGO"]),
                party=clean_text(row["SG_PARTIDO"]),
                election_year=year,
                municipality_code=row["SG_UE"],
                elected=elected,
                term_start=start,
                term_end=end,
            )

        yield guarded("candidate", locator, row, build)


def _receipts(ctx: PayloadContext) -> Iterator[ParseItem]:
    for line, row in read_csv(ctx.payload.content, encoding="latin-1"):
        locator = f"{ctx.payload.file_name}#row={line}"

        def build(row: dict[str, str] = row, locator: str = locator) -> DonationRecord:
            received = parse_br_date(row["DT_RECEITA"])
            document = canonical_document(row["NR_CPF_CNPJ_DOADOR"])
            origin = clean_text(row["DS_ORIGEM_RECEITA"])
            name = clean_text(row["NM_DOADOR"])
            common = {
                "external_id": row["SQ_RECEITA"],
                "provenance": ctx.provenance(locator, received, received),
                "candidate_external_id": row["SQ_CANDIDATO"],
                "donor_name": name,
                "amount": parse_br_money(row["VR_RECEITA"]),
                "received_at": received,
                "resource_type": origin,
            }
            if "*" in document:
                person = PersonRef(name=name, cpf_masked=parse_masked_cpf(row["NR_CPF_CNPJ_DOADOR"]))
                return DonationRecord(**common, donor_kind=DonorKind.PERSON, donor_person=person)
            kind = DonorKind.PARTY if "partido" in origin.lower() else DonorKind.COMPANY
            return DonationRecord(**common, donor_kind=kind, donor_cnpj=parse_cnpj(document))

        yield guarded("donation", locator, row, build)


class ElectoralParser(_FileDispatchParser):
    version = "1"

    def __init__(self) -> None:
        self.handlers = {}

    def parse(self, ctx: PayloadContext) -> Iterator[ParseItem]:
        name = ctx.payload.file_name
        if name.startswith("consulta_cand_"):
            yield from _candidates(ctx)
        elif name.startswith("receitas_candidatos_"):
            yield from _receipts(ctx)
        else:
            yield from super().parse(ctx)


# --------------------------------------------------------------------------------------------------
# City council
# --------------------------------------------------------------------------------------------------


def _proposals(ctx: PayloadContext) -> Iterator[ParseItem]:
    for index, row in enumerate(json.loads(ctx.payload.content)):
        locator = f"{ctx.payload.file_name}#/{index}"

        def build(row: dict[str, Any] = row, locator: str = locator) -> ProposalRecord:
            return ProposalRecord(
                external_id=row["id"],
                provenance=ctx.provenance(locator, parse_br_date(row["data_apresentacao"])),
                number=row["numero"],
                kind=clean_text(row["tipo"]),
                title=clean_text(row["ementa"]),
                presented_at=parse_br_date(row["data_apresentacao"]),
                author_names=tuple(clean_text(a) for a in row["autores"]),
                status=clean_text(row["situacao"]),
            )

        yield guarded("proposal", locator, row, build)


def _votes(ctx: PayloadContext) -> Iterator[ParseItem]:
    for index, row in enumerate(json.loads(ctx.payload.content)):
        locator = f"{ctx.payload.file_name}#/{index}"

        def build(row: dict[str, Any] = row, locator: str = locator) -> VoteRecord:
            return VoteRecord(
                external_id=row["id"],
                provenance=ctx.provenance(locator, parse_br_date(row["data_sessao"])),
                proposal_external_id=row["proposicao_id"],
                session_date=parse_br_date(row["data_sessao"]),
                voter_name=clean_text(row["vereador"]),
                value=VoteValue(row["voto"]),
            )

        yield guarded("vote", locator, row, build)


class CityCouncilParser(_FileDispatchParser):
    version = "1"

    def __init__(self) -> None:
        self.handlers = {"proposicoes.json": _proposals, "votacoes.json": _votes}


# --------------------------------------------------------------------------------------------------
# Câmara dos Deputados API
# --------------------------------------------------------------------------------------------------

CAMARA_AGENCY_ID = "CAMARA_DEPUTADOS"
BRASILIA_IBGE = "5300108"


class CamaraParser:
    version = "1"

    def __init__(self, hasher: PiiHasher) -> None:
        self.hasher = hasher

    def parse(self, ctx: PayloadContext) -> Iterator[ParseItem]:
        body = json.loads(ctx.payload.content)
        name = ctx.payload.file_name
        if "/despesas/" in name:
            deputy_id = name.split("/")[1]
            for index, item in enumerate(body.get("dados", [])):
                yield self._expense(ctx, deputy_id, index, item)
        elif name.startswith("deputados/"):
            yield from self._profile(ctx, body.get("dados", {}))
        else:
            yield Rejected("unknown", name, "invalid", "no parser for this file", "")

    def _profile(self, ctx: PayloadContext, data: dict[str, Any]) -> Iterator[ParseItem]:
        locator = f"{ctx.payload.file_name}#/dados"
        yield guarded(
            "public_agency",
            locator,
            {"agency": CAMARA_AGENCY_ID},
            lambda: PublicAgencyRecord(
                external_id=CAMARA_AGENCY_ID,
                provenance=ctx.provenance(locator),
                name="Câmara dos Deputados",
                kind=AgencyKind.LEGISLATIVE,
                municipality_code=BRASILIA_IBGE,
            ),
        )

        def build() -> PublicServantRecord:
            status = data.get("ultimoStatus") or {}
            digest, masked = (None, None)
            if data.get("cpf"):
                digest, masked = self.hasher.digest_and_mask(str(data["cpf"]))  # full CPF is dropped here
            start = parse_br_date(status["data"]) if status.get("data") else parse_br_date("1900-01-01")
            return PublicServantRecord(
                external_id=f"dep-{data['id']}",
                provenance=ctx.provenance(locator, start),
                person=PersonRef(
                    name=clean_text(data.get("nomeCivil") or status.get("nome")), cpf_masked=masked, cpf_digest=digest
                ),
                role_title="Deputado(a) Federal",
                agency_external_id=CAMARA_AGENCY_ID,
                appointment="eletivo",
                valid_from=start,
            )

        safe = {k: v for k, v in data.items() if k != "cpf"}
        yield guarded("public_servant", locator, safe, build)

    def _expense(self, ctx: PayloadContext, deputy_id: str, index: int, item: dict[str, Any]) -> ParseItem:
        locator = f"{ctx.payload.file_name}#/dados/{index}"

        def build() -> ExpenseRecord:
            document = canonical_document(str(item.get("cnpjCpfFornecedor") or ""))
            if len(document) == 11:
                raise PolicyExclusionError("supplier is a natural person (CPF); not ingested (data minimization)")
            if not document:
                raise ParseError("expense without supplier document")
            when = (
                parse_br_date(item["dataDocumento"])
                if item.get("dataDocumento")
                else date(int(item["ano"]), int(item["mes"]), 1)
            )
            doc_id = (
                item.get("codDocumento") or hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()[:16]
            )
            return ExpenseRecord(
                external_id=f"ceap-{deputy_id}-{doc_id}",
                provenance=ctx.provenance(locator, when, when),
                stage=ExpenseStage.PAYMENT,
                agency_external_id=CAMARA_AGENCY_ID,
                supplier_cnpj=parse_cnpj(document),
                supplier_name=optional_text(item.get("nomeFornecedor")),
                amount=parse_br_money(item["valorLiquido"]),
                occurred_at=when,
                description=f"CEAP: {clean_text(item.get('tipoDespesa'))}",
                requester_external_id=f"dep-{deputy_id}",
            )

        return guarded("expense", locator, item, build)


def get_parser(source_id: str, hasher: PiiHasher) -> Any:
    parsers: dict[str, Callable[[], Any]] = {
        "synthetic_municipal_portal": MunicipalPortalParser,
        "synthetic_company_registry": CompanyRegistryParser,
        "synthetic_electoral": ElectoralParser,
        "synthetic_city_council": CityCouncilParser,
        "camara_deputados": lambda: CamaraParser(hasher),
    }
    if source_id not in parsers:
        raise KeyError(f"no parser registered for {source_id}")
    return parsers[source_id]()
