# ADR-0004: Deterministic synthetic demo data in collision-free namespaces

- Status: Accepted
- Date: 2026-11-28

## Context
The public repository needs data that runs end to end, supports reproducible metrics and exercises the hard parts
(name variants, homonyms, versioning, dirty rows). Using real municipal data in the repository would expose
personal data, require license checks per municipality and, worse, could present an automated relation about a real
person as if it meant something.

## Decision
- A seeded generator produces a fictional municipality (Nova Aurélia) and writes files in the layouts real portals
  use (semicolon CSV, Brazilian dates and amounts, latin-1 TSE files, masked CPFs in two styles).
- Identifiers live in namespaces that cannot collide with real ones: IBGE `99xxxxx`, UF `ZZ`, CNPJ roots
  `9xxxxxxx`, CPFs only masked.
- Generated files are committed; a test regenerates them and requires byte equality, so metrics are reproducible
  and any generator change shows up as a data diff.
- Planted scenarios are documented in `data/synthetic/README.md` and explicitly described as test patterns.
- Real-source connectors exist but are opt-in and never write to the repository.

## Alternatives considered
- **Real public data subset** – most convincing, but LGPD exposure and the risk of implying wrongdoing about real
  people outweigh it for a public demo. Real connectors remain available locally.
- **Faker-generated random data per run** – no reproducibility; metrics would drift run to run.
- **Hand-written fixtures** – precise but too small to exercise ranking, concentration or temporal queries.

## Consequences
- Synthetic data is cleaner than reality in ways we did not anticipate; limitations are logged.
- The generator must stay deterministic (no set iteration order, no time-dependent values).

## Acceptance criteria (tests/unit/test_synthetic_data.py)
- Regeneration is byte-identical to the committed dataset.
- All municipality codes are `9900001`; all CNPJs start with 9; every CPF is masked.
- Scenarios S2 (homonyms), S7 (amendment, withdrawn payment), S8 (duplicate, bad CNPJ), S9 (failed bid) exist.
