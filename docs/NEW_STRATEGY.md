# From a discovery to a paper trial

How a new strategy gets from an idea to a scored paper trial, and who does each step. It is written for agents: a research agent that finds and tests the idea, and an operator agent that ships it to the paper service. One session may play both parts. The owner does only what needs the passkey, which is anything that touches money.

PR #63 (kind `optrisk`, records `risk1` and `stop1`) is the worked example throughout.

| Step | Who | Result |
| --- | --- | --- |
| 1. Plan, test, report | Research agent | A PR with the plan, the backtest, the report and the trial log entry |
| 2. Package for paper | Research agent | In the same PR: the kind (if new code is needed), the record files and the paper criteria |
| 3. Merge and deploy | Operator agent | The code on the Hong Kong worker and on `paper-trials`; no live version changed |
| 4. Add the records | Operator agent | The records in the registry at stage `paper`; `paper-trials` trades them within five minutes |
| 5. Open the trial | Operator agent | A trial of each record for the hours in the paper criteria, opened right after its first poll |
| 6. Score | Hong Kong worker, then research agent | The worker's report, then the verdict on the paper criteria in `research/TRIALS.md` |
| 7. Promote | Owner | Promote on the portal, only for a kind with a live runner |

## 1. Plan, test, report (research agent)

Follow the [rules for calling something a result](../research/README.md#rules-for-calling-something-a-result).

- Commit `research/<study>/PLAN.txt` before computing any result: the data, the rule under test, and what counts as a pass. The first commit of the PR is the plan alone, so the order is visible.
- Add the study to `research/TRIALS.md` whatever it shows, and take it off `research/IDEAS.md` if it was there.
- Test on prices that could have been traded, with fees. Put the report in `reports/<date>/<study>.txt` and a row in the table in `research/README.md`.
- A t-statistic of 3 is a result; under that it is a lead. Either may go to paper. Neither goes to real money without a paper trial.

## 2. Package for paper (research agent)

**A change of parameters only** needs no code: one record file with a new id. The operator can also make it with `python -m pmarb.pipeline retune <from> <new id> key=value`.

**New behaviour** needs a new kind, in its own module:

- Write `pmarb/<module>.py` with a parameter dataclass and a paper runner. Give the dataclass `strategy` and `run` fields, as `TakerConfig` and `RiskConfig` have. The runner keeps the layout of the other runs, so the status API and trial scoring read it unchanged: `state.json`, and `equity.jsonl` rows carrying `version`, `equity`, `pnl` and `halted`, plus `fills.jsonl`.
- Register it in `KINDS` in `pmarb/registry.py` with every module its decisions depend on, and no live modules. A kind without live modules is paper only: the registry refuses stage `live` for it.
- **Do not edit any module in an existing kind's list.** Import from them instead. Editing one changes the version of every record of that kind: for a paper record it fails any open trial, and for a live record it changes the live version, so the owner must press Re-activate. The lists are in `KINDS`. `api.py` and `fills.py` are shared by every kind. Changes to `live_options.py`, `orders.py` or `promotion.py` change `opt1`'s live version.
- Add tests for the decisions (`tests/test_risk.py` is the model), and run the whole suite.

**The record files** go beside the study, as `research/<study>/<id>.json`:

```json
{"id": "risk1", "kind": "optrisk", "stage": "paper", "params": {"...": "every parameter, written out"}, "note": "what it is and why"}
```

Give each record a new id; ids are never reused, because the id names the state directory and a record that comes back with other params is refused. Write every parameter out, so a changed default in code cannot change what runs. Start with $1,000 of paper cash (`start_cash`), as the other runs do.

**The paper criteria** go in `research/<study>/PAPER.txt`, written before any record runs and not moved afterwards (see [`research/opt_stops/PAPER.txt`](../research/opt_stops/PAPER.txt)):

- the window in hours, and which records start together;
- the conditions for a pass beyond the automatic score, for example a minimum number of markets entered;
- what follows each outcome: promote, a new record, or retire.

**The PR body** ends with a section titled "To run on paper", listing each record file, the window in hours, and whether the PR changes code (then the operator deploys before adding the records) or only adds records.

The research agent does not merge, deploy or write the registry unless it is also acting as the operator.

## 3. Merge and deploy (operator agent)

1. Run `python -m pmarb.pipeline show` and note any open trial. A deploy that changes a module of a running record fails that record's open trial, so wait for it to end.
2. Read the PR, run the tests (`python -m pytest -q`) and merge it into `trading-pipeline`.
3. Check that no existing version changed. `python -m pmarb.pipeline show` computes versions with the checkout's code. They must equal the versions `paper-trials` logs (`strategy <id> kind=<kind> ... version=<version>`) and, for a live record, the `code` in its journal on the worker. If a live version changes, the owner presses Re-activate once after the deploy; say so in the PR.
4. If the PR changes code, deploy it **before** adding any record of a new kind:
   - the Hong Kong worker: `RAILWAY_LINKED_DIR=<linked dir> python3 deploy/hk-worker/azure/worker.py deploy` (see [HK_WORKER.md](HK_WORKER.md));
   - `paper-trials`: fast-forward the GitHub `paper-trader` branch to the same commit (`git push origin <commit>:refs/heads/paper-trader`). Railway deploys it.

   Code that does not know a kind rejects every registry snapshot that holds a record of it and stays on its last good snapshot. The paper service would not start the record, and the worker would stop seeing registry changes, so the owner's portal actions would fail. The portal does not check kinds and needs no deploy for a new one.

A change that only adds records needs no deploy.

## 4. Add the records (operator agent)

```bash
python -m pmarb.pipeline add research/<study>/<id>.json      # one commit to the registry branch per record
```

Within five minutes `paper-trials` logs `strategy <id> kind=<kind> running version=<version>` and starts writing equity. The record appears on the portal's Trials page under Strategies, with Start trial. Check its first equity rows there, then open the trial.

## 5. Open the trial (operator agent)

A trial pins a window of a paper run to the version the service reports, so that its evidence can later support a promotion. A paper trial moves no money, so the operator agent opens it, as the owner decided on 2026-12-08:

```bash
RAILWAY_LINKED_DIR=<linked dir> python -m pmarb.pipeline trial-start <id>-w1 <id> --hours <hours from PAPER.txt>
```

`RAILWAY_LINKED_DIR` lets the command read `paper-trials`' status URL and token from Railway itself, so the token never passes through the agent. Number windows `<id>-w1`, `<id>-w2` and so on. The trial opens only on a run that has polled in the last two minutes, and only one trial of a record can be open at a time. Records that `PAPER.txt` compares open back to back.

Open it as soon as the record's first poll is logged. A record trades from that poll, and positions opened before the window are not scored: `risk1` had already taken most of its loss budget when its trial opened 14 hours late.

The owner can open the same trial on the portal with Start trial, signed with the passkey. A trial of a live tier, read from its journal, is the owner's alone.

## 6. Score (worker, then research agent)

The worker scores each trial a few minutes after its window ends and records the report: `eligible`, `failed` (with reasons) or `incomplete`. That score is `pmarb.promotion`'s alone: the window complete with no gap longer than its maximum, one version, no halt, and a profit after fees.

The research agent then checks the other conditions in `PAPER.txt` against the run's data on the status API, writes the verdict into `research/TRIALS.md`, and acts on it as `PAPER.txt` says. A record that failed is retired with `python -m pmarb.pipeline stage <id> retired`. A retune is a new record with a new id and a new window, never an edit in place.

## 7. Promote (owner)

Only the owner promotes, on the portal, with the passkey. Promote is offered only for a kind with a live runner; today that is `options`. A paper-only kind that passes needs its live change first. That is a PR of its own, and it changes `opt1`'s live version (see [What live execution would need](PIPELINE.md#what-live-execution-would-need) for `optrisk`).
