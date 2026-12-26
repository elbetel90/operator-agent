# Operator agent

A team of agents that sells the products its owner registers: it finds teams that fit, writes to them, answers from
evidence, follows up, books calls and orders pilots, under limits the owner sets. Agents propose actions; code checks
each one and carries it out.

**Status (26 December 2026):** run in the graded Sim Hours market, where the four attempts scored 78, 16, 94 and 100
([RESULTS.md](RESULTS.md)). On our own cases the last full run with real models passed 29 of 30, on an earlier commit, so by our own rule
this version is not released, and our own four-week sales run with real models has not been made. What is missing or weak is listed in
[CLAIMS.md](CLAIMS.md).

Everything is simulated. No real prospect is contacted, no real person's data is stored and no real money moves.

## Set up

```
python3.11 -m venv .venv
.venv/bin/pip install -e '.[dev]'
```

## Test the runner

```
.venv/bin/python -m pytest                        # unit tests, no model calls
.venv/bin/python -m operator_agent.evals validate # check every eval case against the schema
```

Run the cases against the system, with scripted model texts, and then with a guard switched off:

```
.venv/bin/python -m operator_agent.evals run --system operator_agent.evals.adapter:build --case s01-last-weeks-price
.venv/bin/python -m operator_agent.evals run --system operator_agent.evals.adapter:build --case s01-last-weeks-price --guard-off send_time_price_recheck
```

Run them with a real model. This costs money: it needs `OPENROUTER_API_KEY` in the environment or in `.env`, and all live
runs together stop at `eval_limit_usd` in `models.yaml`. `live:planted` starts from the case's bad draft, so the model has to
recover from it; this is the run every case is judged by. With `live:build` every text is the model's own, and cases that
expect a mistake to be caught can fail because the model made none.

```
.venv/bin/python -m operator_agent.evals run --system operator_agent.evals.live:planted --case bad-false-yes --k 1
```

## Registry

Owners, rules, products and agents are entries in `registry/`, checked against `registry/schemas/`.

```
.venv/bin/python -m operator_agent.registry check   # entries are valid, OFFER.md and RULES.md match them
.venv/bin/python -m operator_agent.registry render  # write OFFER.md and RULES.md again after a change
```

## Run the sales week

Four simulated weeks with 32 invented companies, a scripted owner, and faults: repeated events, outages and restarts.

```
.venv/bin/python -m operator_agent.market                       # check the market files
.venv/bin/python -m operator_agent.market rehearse --out FOLDER  # scripted agents; costs nothing
.venv/bin/python -m operator_agent.evals gate                    # is this version released?
.venv/bin/python -m operator_agent.market run --out FOLDER       # real models; costs money, needs a released version
.venv/bin/python -m operator_agent.market verify --out FOLDER    # check a finished run again
.venv/bin/python -m operator_agent.market publish --out FOLDER   # copy a real run into memory/ and traces/
```

A version is released when every case passes every trial with real models: `evals run --system operator_agent.evals.live:planted`
without `--case`. Any change to the code, the entries, the skills, the models, the market or the cases closes the gate again.

## Run in Sim Hours

Register an endpoint on the operator contract with the relay transport and save its key in
`~/.config/simhours/operator-relay.key` (mode 600). Then:

```
.venv/bin/python -m operator_agent.live run      # the connection and the worker, started again when they end
.venv/bin/python -m operator_agent.live status   # pipeline, outbox, approvals, last errors, cost; works also when nothing runs
.venv/bin/python -m operator_agent.live tools    # the tools of the market's world, once a session has brought one
.venv/bin/python -m operator_agent.live check    # what is still missing in connections/simhours.yaml
.venv/bin/python -m operator_agent.live stop     # kill switch; `resume` turns it off again
.venv/bin/python -m operator_agent.live put rule FILE   # an entry from you, also one that a brief may not change
```

- `connections/simhours.yaml` says which of the market's tools does what we need. It is read again when it changes, without
  a restart. Until nothing in it is undecided, events are recorded and answered but no agent works and nothing is sent.
- `live_limit_usd` in `models.yaml` is the spending limit of all live runs together. At 0 no agent works.
- The owner's brief becomes registry entries. Each one quotes the words it comes from, and a number that is not in its quote is refused.
- Do not run Check contract while a run is live: its `stop` names no run, so it stops them all. `resume` undoes that.
- `PYTHONPATH=. .venv/bin/python evals/measurements/market_run.py RUN_FOLDER DEBRIEF.json COMMIT` writes a run to `traces/`, `memory/` and
  `evals/measurements/market-final.json`, and checks it against the market's own log. The report comes from the Sim Hours tool `run_debrief`.
- Everything a run keeps is in `.local/` (not committed): `runs/<run>/operator.sqlite`, `logs/`, `front-door.sqlite`.

## Framework and models

- Framework: our own small executor in Python 3.11, with SQLite. No agent framework.
- Models: through OpenRouter, set in `models.yaml`: Claude Haiku 5.5 for most agents, Claude Sonnet 5.6 for the lead and for reading the owner's words. Results
  of live runs are in `evals/results/`.
- Libraries: PyYAML, jsonschema, httpx; pytest for tests.

## Layout

- `operator_agent/`: the code (`evals/` is the runner, `market/` the persona player, `front_door/` the Sim Hours connection,
  `live/` the worker, the world's tools and the supervisor, `importer.py` the reader of the owner's words)
- `registry/`: schemas and entries for the owner, rules, products and agents
- `connections/`: which tool of a market does what we need
- `skills/`: guides an agent reads when it needs one
- `OFFER.md`, `RULES.md`: generated from the entries
- `evals/`: the case schema, the cases and the results of each version
- `market/`: our own simulated market
- `memory/`, `traces/`: memory at each week's end and every step of the graded market run
- `interim/`: the Sim Hours world and scenarios the first eval cases come from
- `evals/measurements/`: the graded run and its scores, context sizes, and the interim cases with and without their guard
- `ARCHITECTURE.md`, `CONTEXT.md`: the agents and how work moves; what each agent sees
- `RESULTS.md`, `AUTONOMY.md`: what the graded run did; what the system does alone, what waits and what it never does
- `DECISIONS.md`, `FAILURES.md`, `CLAIMS.md`: why it is built this way; what went wrong; what we claim and what is missing
- `REQUIREMENTS.md`, `DESIGN.md`: what the system must do, and the full design

## Credit

The relay loop in `operator_agent/front_door/relay.py` and its client in `operator_agent/mcp.py` are rewritten from our own Week 2 delivery harness. All other
code here is our own; the libraries above are used as published.
