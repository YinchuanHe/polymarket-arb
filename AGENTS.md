# Working on PolyTrading

- Start with [the pipeline design and handoff](docs/PIPELINE.md). It records the architecture, portal design, Railway service ownership, and the options trial status.
- Use the [README](README.md) for run commands and the [research notes](research/README.md) and [trial log](research/TRIALS.md) for experimental history.
- The portal is how the owner operates the pipeline. Anything that funds, restarts or changes a strategy (promote, resume, open a trial) must be signed with the owner's passkey in the browser and checked on the worker (`pmarb/operate.py`); the portal only relays it and never holds credentials that move money or write the registry. Pausing needs only the login, since it can only stop trading. Dashboard and Orders & Fills show real-money activity. Paper runs, simulated fills, and trial promotion checks belong under Trials.
- Keep deployments and volumes separate when testing alongside a running paper trial. Check the target service, deployment version, and volume before touching Railway. A version change invalidates a window pinned to the previous version.
- Live execution requires qualifying version-matched evidence, an approved capital tier, and venue eligibility. Read the handoff note before interpreting historical research budgets as authorization. Keep credentials and runtime data out of Git.
