# Operator agent

A team of agents that sells the products its owner registers: it finds teams that fit, writes to them, answers from
evidence, follows up, books calls and orders pilots, under limits the owner sets. Agents propose actions; code checks
each one and carries it out.

**Status:** the eval runner is built. The agents, the registries and the sales week are not built yet.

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

## Framework and models

- Framework: our own small executor in Python 3.11, with SQLite. No agent framework.
- Models: through OpenRouter. The model is not chosen yet; it will be named here after a cost and quality test.
- Libraries: PyYAML, jsonschema, httpx; pytest for tests.

## Layout

- `operator_agent/`: the code (`evals/` is the runner, `market/` the persona player)
- `registry/`: schemas and entries for the owner, products and agents
- `evals/`: the case schema, the cases and the results of each version
- `market/`, `memory/`, `traces/`: the simulated market, memory at each week's end, and every step
- `interim/`: the Sim Hours world and scenarios the first eval cases come from
- `REQUIREMENTS.md`, `DESIGN.md`: what the system must do, and how

## Credit

All code here is our own so far; the libraries above are used as published.
