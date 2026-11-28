# Local secrets (git-ignored)

`make secrets` creates random values here once. They are mounted as Docker/Podman secrets and read by the app
through `CIVICGRAPH_*_FILE` variables. Nothing in this directory except this README is ever committed.
