# Data catalog

The authoritative registry is `src/civicgraph/contracts/sources.py`; a connector can only ingest a registered
source. Licenses of real sources were checked on 2026-11-28 and must be re-checked before production use.

## Sources

| source_id | Publisher | Kind | License | Status |
|-----------|-----------|------|---------|--------|
| `synthetic_municipal_portal` | CivicGraph generator | spending/procurement/payroll | CC0-1.0 | default demo |
| `synthetic_company_registry` | CivicGraph generator | company registry | CC0-1.0 | default demo |
| `synthetic_electoral` | CivicGraph generator | electoral | CC0-1.0 | default demo |
| `synthetic_city_council` | CivicGraph generator | legislative | CC0-1.0 | default demo |
| `camara_deputados` | Câmara dos Deputados | legislative | General portal terms: free reproduction citing the source ([terms](https://www2.camara.leg.br/termo-de-uso-e-politica-de-privacidade/termos-gerais)) | opt-in connector |
| `tse_dados_abertos` | Tribunal Superior Eleitoral | electoral | Dataset pages labelled Creative Commons Attribution ([portal](https://dadosabertos.tse.jus.br)) | opt-in connector |

Not registered on purpose: Portal da Transparência da União (needs an API key and its own terms of use; to be
added with a verified license), private enrichment APIs (licensing and LGPD), candidate photos (separate terms).

## Provenance fields (every record)

| Field | Meaning |
|-------|---------|
| `source_id` / `source_name` | Registry key and human name |
| `source_url` | Original URL (or `synthetic://…`) of the payload |
| `retrieved_at` | When CivicGraph fetched it (timezone-aware) |
| `published_at` | When the publisher released it, if known |
| `valid_from` / `valid_to` | Period in which the fact holds (e.g. contract term, office term) |
| `source_hash` | sha256 of the raw payload bytes; identifies the exact version cited |
| `license` | License id of the source |
| `record_locator` | Position inside the payload (`file.csv#row=N`, JSON pointer) |

`evidence_id = source_id:hash[:12]:record_locator` is the citation key used in answers.

## Record contracts

JSON Schemas live in `contracts/schemas/` (regenerate with `uv run civicgraph contracts export`).

| Record type | Version | Natural key | Notes |
|-------------|---------|-------------|-------|
| `municipality` | 1.0 | (source, external_id) | IBGE code, UF |
| `public_agency` | 1.0 | idem | executive/secretariat/legislative/autarchy, parent agency |
| `company` | 2.0 | idem | CNPJ (numeric or alphanumeric); 2.0 moved partners out |
| `partnership` | 1.0 | idem | company ← person (masked CPF) or company, role, since |
| `public_servant` | 1.0 | idem | person (masked CPF), role, agency, appointment, validity |
| `bid` | 1.1 | idem | participants, winner must be a participant |
| `contract` | 1.1 | idem | supplier CNPJ, value ≥ 0 with 2 decimals, term ordering |
| `expense` | 1.1 | idem | stage: empenho / liquidação / pagamento; supplier name, requester |
| `candidate` | 1.0 | idem | office, party, election year, elected |
| `donation` | 1.0 | idem | donor person/company/party rules |
| `proposal` | 1.0 | idem | authors, kind, status |
| `vote` | 1.0 | idem | sim / não / abstenção / ausente |
