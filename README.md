# CivicGraph — Public Transparency GraphRAG

> Work in progress. This README grows with each development step; see [docs/adr](docs/adr) for decisions so far.

CivicGraph links official public records (contracts, bids, payments, suppliers, public officials, campaign
finance, legislative activity) into a temporal graph and answers questions with **citations, dates, graph paths
and stated limitations**. It shows documented relations; it never asserts wrongdoing.

## Development

```bash
make install        # uv sync
make check          # lint, type check, unit tests, secret scan
uv run civicgraph config show
make demo-ingest    # ingest the synthetic sources into a local SQLite catalog
uv run civicgraph ingest status
uv run civicgraph er run            # resolve people/companies with explainable rules
uv run civicgraph er evaluate       # pairwise precision/recall vs. synthetic ground truth
make test-integration  # same scenario on PostgreSQL (needs Docker or Podman)
```

Data: [docs/data-catalog.md](docs/data-catalog.md) · Synthetic demo: [data/synthetic/README.md](data/synthetic/README.md)

Configuration: [docs/configuration.md](docs/configuration.md) · Known limitations: [docs/limitations.md](docs/limitations.md)

## License
GPL-3.0-or-later. Demonstration data is synthetic; see the data documentation for sources and licenses.
