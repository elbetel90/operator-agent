# Operator agent

A team of agents that sells the products its owner registers: it finds teams that fit, writes to them, answers from
evidence, follows up, books calls and orders pilots, under limits the owner sets. Agents propose actions; code checks
each one and carries it out.

**Status:** the eval runner and the Sim Hours front door are built. The agents, the registries and the sales week are not built yet.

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

## Connect to Sim Hours

Register an endpoint on the operator contract with the relay transport, save its key in
`~/.config/simhours/operator-relay.key` (mode 600), then run `.venv/bin/python -m operator_agent.front_door`.
It answers `describe`, `start_session`, `deliver`, `status` and `stop`, and records what arrives in `.local/`
(not committed). Nothing acts on the events yet.

## Framework and models

- Framework: our own small executor in Python 3.11, with SQLite. No agent framework.
- Models: through OpenRouter. The model is not chosen yet; it will be named here after a cost and quality test.
- Libraries: PyYAML, jsonschema, httpx; pytest for tests.

## Layout

- `operator_agent/`: the code (`evals/` is the runner, `market/` the persona player, `front_door/` the Sim Hours connection)
- `registry/`: schemas and entries for the owner, products and agents
- `evals/`: the case schema, the cases and the results of each version
- `market/`, `memory/`, `traces/`: the simulated market, memory at each week's end, and every step
- `interim/`: the Sim Hours world and scenarios the first eval cases come from
- `REQUIREMENTS.md`, `DESIGN.md`: what the system must do, and how

## Credit

The relay loop in `operator_agent/front_door/relay.py` is rewritten from our own Week 2 delivery harness. All other
code here is our own; the libraries above are used as published.
