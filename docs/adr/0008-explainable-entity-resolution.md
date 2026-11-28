# ADR-0008: Rule-based, explainable entity resolution with human overrides

- Status: Accepted
- Date: 2026-11-28

## Context
People and companies are named differently by each source. Brazilian sources publish CPFs masked (six visible
digits), so two different people can share a mask and one person can appear with or without it. A false merge
creates a relation that does not exist — the most damaging error this product can make, because answers built on
it would associate a person with contracts or donations that are not theirs. A false split only hides a relation
and surfaces as "insufficient evidence".

## Decision
Deterministic rules, each with a fixed confidence and recorded evidence (`entity_mentions.rule/confidence/evidence`):

| Rule | Evidence | Confidence | Effect |
|------|----------|-----------:|--------|
| `manual_must_link` / `cannot_link` | human decision with author and reason | 1.00 | always wins |
| `cnpj_exact` | same 14-char CNPJ as the registry headquarters | 1.00 | merge |
| `cnpj_root` | same 8-char root (branch office) | 0.99 | merge |
| `cpf_digest_exact` | same HMAC of a full CPF | 0.99 | merge |
| `masked_cpf_and_name_exact` | same mask + same folded name (particles dropped) | 0.97 | merge |
| `masked_cpf_and_name_similar` | same mask + token-sort similarity ≥ 0.90 | 0.90 | merge |
| `name_with_role_context` | name-only mention + exactly one cluster with that name holding the right office on that date (signatory ↔ servant of the signing agency; voter/author ↔ councillor in term) | 0.88 | merge |
| `name_only` | name matches but no context, or several clusters share it | 0.60 | **review queue**, no merge |

Constraints: different masks or digests never merge; same mask with dissimilar names becomes a cannot-link (mask
collision). Links are applied in descending confidence through a union-find that checks constraints before every
union. Entity confidence is the weakest link in the cluster.

Companies resolve by CNPJ root; a printed name far from the registry name keeps the link (the CNPJ is the
identifier) but adds a `warning` to the evidence. Parties, agencies and municipalities resolve by source keys.

Stability: entity ids are derived from the strongest identifier; on re-runs the previous id with the largest
member overlap is reused, and absorbed ids get an `entity_redirects` row.

The whole resolution is recomputed from current records of sources whose latest ingestion `succeeded`.

## Alternatives considered
- **Probabilistic record linkage (Fellegi-Sunter via Splink, Dedupe)** – better recall at scale with learned
  weights, but harder to explain per decision and needs labelled pairs. The review queue and overrides produce
  exactly those labels; this is the planned evolution if real-data recall proves too low.
- **Name embeddings / LLM adjudication** – opaque, non-deterministic, and semantic similarity is meaningless for
  proper names. Rejected for merge decisions.
- **Merge on folded name alone** – trivially explainable and wrong: it merges the two "José Carlos Pereira"
  (tested in `test_ablation_name_only_merging_would_create_false_merges`).

## Consequences
- Precision is favoured over recall by design; unresolved name-only mentions become their own entities and show
  up in the review queue.
- Full recomputation is O(mentions) plus pairwise comparisons inside mask blocks; fine for municipal scale, needs
  incremental clustering for national scale.
- Overrides reference mention ids; when a record disappears, its overrides are reported as stale.

## Acceptance criteria
- Homonyms (S2) and the mask collision (S10) stay separate; the registry typo (S11) links at 0.90.
- Signatories, authors and voters attach by role context; wrong agency or date goes to review.
- Branch CNPJs join the company; a must-link/cannot-link changes the result and is audited.
- Re-runs keep ids; merges leave redirects.
- On the synthetic ground truth: pairwise precision 1.0, recall ≥ 0.95, zero false merges
  (`tests/unit/test_er_service.py`).
