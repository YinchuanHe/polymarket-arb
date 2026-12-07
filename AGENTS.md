# Working on PolyTrading

- Start with [the pipeline design and handoff](docs/PIPELINE.md). It records the architecture, portal design, Railway service ownership, and the options trial status.
- Use the [README](README.md) for run commands and the [research notes](research/README.md) and [trial log](research/TRIALS.md) for experimental history.
- Keep the portal read-only except for pausing a live strategy: it may pause one, never resume, fund or change it. Dashboard and Orders & Fills show real-money activity. Paper runs, simulated fills, and trial promotion checks belong under Trials.
- Keep deployments and volumes separate when testing alongside a running paper trial. Check the target service, deployment version, and volume before touching Railway. A version change invalidates a window pinned to the previous version.
- Live execution requires qualifying version-matched evidence, an approved capital tier, and venue eligibility. Read the handoff note before interpreting historical research budgets as authorization. Keep credentials and runtime data out of Git.
