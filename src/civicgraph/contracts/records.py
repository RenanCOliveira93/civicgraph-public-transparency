"""Source-record contracts: what a normalized record must look like before entity resolution.

Each class carries ``RECORD_TYPE`` and ``CONTRACT_VERSION``. The JSON Schema of every contract is committed
under ``contracts/schemas``; ``tests/unit/test_contracts.py`` fails on drift. Bump the major version for
breaking changes (removed/renamed field, tighter type), the minor version for additive ones.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import ClassVar

from pydantic import Field, model_validator

from civicgraph.contracts.identifiers import CNPJ, IbgeCode, MaskedCPF, Money, PersonDigest
from civicgraph.contracts.provenance import Provenance, StrictModel


class SourceRecord(StrictModel):
    RECORD_TYPE: ClassVar[str]
    CONTRACT_VERSION: ClassVar[str]

    external_id: str = Field(min_length=1, description="Identifier assigned by the source")
    provenance: Provenance

    @property
    def natural_key(self) -> tuple[str, str, str]:
        """Idempotency key: the same (source, type, external_id) is the same record, possibly a new version."""
        return (self.provenance.source_id, self.RECORD_TYPE, self.external_id)


class PersonRef(StrictModel):
    """A person as named by a source. Never a full CPF."""

    name: str = Field(min_length=2)
    cpf_masked: MaskedCPF | None = None
    cpf_digest: PersonDigest | None = None


class MunicipalityRecord(SourceRecord):
    RECORD_TYPE: ClassVar[str] = "municipality"
    CONTRACT_VERSION: ClassVar[str] = "1.0"

    ibge_code: IbgeCode
    name: str
    uf: str = Field(pattern=r"^[A-Z]{2}$")


class AgencyKind(StrEnum):
    EXECUTIVE = "executive"
    SECRETARIAT = "secretariat"
    LEGISLATIVE = "legislative"
    AUTARCHY = "autarchy"


class PublicAgencyRecord(SourceRecord):
    RECORD_TYPE: ClassVar[str] = "public_agency"
    CONTRACT_VERSION: ClassVar[str] = "1.0"

    name: str
    kind: AgencyKind
    municipality_code: IbgeCode
    cnpj: CNPJ | None = None
    parent_external_id: str | None = None


class CompanyRecord(SourceRecord):
    RECORD_TYPE: ClassVar[str] = "company"
    CONTRACT_VERSION: ClassVar[str] = "2.0"  # 2.0: partners moved to PartnershipRecord (breaking)

    cnpj: CNPJ
    legal_name: str
    trade_name: str | None = None
    opened_at: date | None = None
    status: str | None = None
    municipality_code: IbgeCode | None = None


class PartnershipRecord(SourceRecord):
    """One row of the partner registry (QSA): a person or company holding a stake/role in a company.

    A separate record (not a list inside CompanyRecord) so that each relation carries its own provenance.
    """

    RECORD_TYPE: ClassVar[str] = "partnership"
    CONTRACT_VERSION: ClassVar[str] = "1.0"

    company_cnpj: CNPJ
    partner_person: PersonRef | None = None
    partner_cnpj: CNPJ | None = None
    role: str
    since: date | None = None

    @model_validator(mode="after")
    def _exactly_one_holder(self) -> PartnershipRecord:
        if (self.partner_person is None) == (self.partner_cnpj is None):
            raise ValueError("a partner is either a person or a company")
        return self


class PublicServantRecord(SourceRecord):
    RECORD_TYPE: ClassVar[str] = "public_servant"
    CONTRACT_VERSION: ClassVar[str] = "1.0"

    person: PersonRef
    role_title: str
    agency_external_id: str
    appointment: str = Field(description="e.g. 'efetivo', 'comissionado', 'eletivo'")
    valid_from: date
    valid_to: date | None = None

    @model_validator(mode="after")
    def _ordered(self) -> PublicServantRecord:
        if self.valid_to and self.valid_to < self.valid_from:
            raise ValueError("valid_to earlier than valid_from")
        return self


class BidStatus(StrEnum):
    OPEN = "open"
    AWARDED = "awarded"
    CANCELLED = "cancelled"
    DESERTED = "deserted"


class BidRecord(SourceRecord):
    RECORD_TYPE: ClassVar[str] = "bid"
    CONTRACT_VERSION: ClassVar[str] = "1.1"  # 1.1: participant_names (additive)

    number: str
    modality: str
    object_description: str
    agency_external_id: str
    opened_at: date
    status: BidStatus
    estimated_value: Money | None = None
    participant_cnpjs: tuple[CNPJ, ...] = ()
    participant_names: dict[str, str] = Field(default_factory=dict, description="CNPJ -> name as printed")
    winner_cnpj: CNPJ | None = None

    @model_validator(mode="after")
    def _winner_participated(self) -> BidRecord:
        if self.winner_cnpj and self.winner_cnpj not in self.participant_cnpjs:
            raise ValueError("winner must be one of the participants")
        if self.status is BidStatus.AWARDED and not self.winner_cnpj:
            raise ValueError("awarded bid without winner")
        return self


class ContractRecord(SourceRecord):
    RECORD_TYPE: ClassVar[str] = "contract"
    CONTRACT_VERSION: ClassVar[str] = "1.1"  # 1.1: supplier_name (additive)

    number: str
    agency_external_id: str
    supplier_cnpj: CNPJ
    supplier_name: str | None = Field(default=None, description="Supplier name as printed by the source")
    object_description: str
    value: Money
    signed_at: date
    valid_from: date
    valid_to: date
    bid_external_id: str | None = None
    signatory: PersonRef | None = None

    @model_validator(mode="after")
    def _ordered(self) -> ContractRecord:
        if self.valid_to < self.valid_from:
            raise ValueError("valid_to earlier than valid_from")
        if self.signed_at > self.valid_to:
            raise ValueError("signed after the contract expired")
        return self


class ExpenseStage(StrEnum):
    COMMITMENT = "empenho"
    LIQUIDATION = "liquidacao"
    PAYMENT = "pagamento"


class ExpenseRecord(SourceRecord):
    RECORD_TYPE: ClassVar[str] = "expense"
    CONTRACT_VERSION: ClassVar[str] = "1.1"  # 1.1: supplier_name (additive)

    stage: ExpenseStage
    agency_external_id: str
    supplier_cnpj: CNPJ
    supplier_name: str | None = Field(default=None, description="Supplier name as printed by the source")
    amount: Money
    occurred_at: date
    description: str
    contract_external_id: str | None = None
    requester_external_id: str | None = Field(
        default=None, description="Public servant who incurred the expense (e.g. the deputy in CEAP)"
    )
    commitment_external_id: str | None = Field(default=None, description="Empenho this liquidation/payment settles")


class CandidateRecord(SourceRecord):
    RECORD_TYPE: ClassVar[str] = "candidate"
    CONTRACT_VERSION: ClassVar[str] = "1.0"

    person: PersonRef
    ballot_name: str
    office: str
    party: str
    election_year: int = Field(ge=1994, le=2100)
    municipality_code: IbgeCode
    elected: bool
    term_start: date | None = None
    term_end: date | None = None


class DonorKind(StrEnum):
    PERSON = "person"
    COMPANY = "company"
    PARTY = "party"


class DonationRecord(SourceRecord):
    RECORD_TYPE: ClassVar[str] = "donation"
    CONTRACT_VERSION: ClassVar[str] = "1.0"

    candidate_external_id: str
    donor_kind: DonorKind
    donor_name: str
    donor_person: PersonRef | None = None
    donor_cnpj: CNPJ | None = None
    amount: Money
    received_at: date
    resource_type: str = Field(description="e.g. 'Recursos de pessoas físicas', 'Fundo Partidário'")

    @model_validator(mode="after")
    def _donor_identity(self) -> DonationRecord:
        if self.donor_kind is DonorKind.PERSON and self.donor_person is None:
            raise ValueError("person donation requires donor_person")
        if self.donor_kind is not DonorKind.PERSON and self.donor_person is not None:
            raise ValueError("donor_person only for person donations")
        return self


class ProposalRecord(SourceRecord):
    RECORD_TYPE: ClassVar[str] = "proposal"
    CONTRACT_VERSION: ClassVar[str] = "1.0"

    number: str
    kind: str = Field(description="e.g. 'Projeto de Lei', 'Indicação', 'Requerimento'")
    title: str
    presented_at: date
    author_names: tuple[str, ...] = Field(min_length=1)
    status: str


class VoteValue(StrEnum):
    YES = "sim"
    NO = "nao"
    ABSTENTION = "abstencao"
    ABSENT = "ausente"


class VoteRecord(SourceRecord):
    RECORD_TYPE: ClassVar[str] = "vote"
    CONTRACT_VERSION: ClassVar[str] = "1.0"

    proposal_external_id: str
    session_date: date
    voter_name: str
    value: VoteValue


ALL_RECORD_TYPES: tuple[type[SourceRecord], ...] = (
    MunicipalityRecord,
    PublicAgencyRecord,
    CompanyRecord,
    PartnershipRecord,
    PublicServantRecord,
    BidRecord,
    ContractRecord,
    ExpenseRecord,
    CandidateRecord,
    DonationRecord,
    ProposalRecord,
    VoteRecord,
)
RECORD_TYPES: dict[str, type[SourceRecord]] = {cls.RECORD_TYPE: cls for cls in ALL_RECORD_TYPES}
