# Architecture

A team of six agents sells the products its owner registers. One rule holds it together: **agents propose, code
disposes.** An agent never calls a service. It returns proposed actions; code checks each one, records it, and only then
carries it out. Safety does not depend on a model behaving.

## The agents

Each agent is an entry in `registry/agents/`, with its own instructions, tools, context recipe, budget and triggers. One
executor (`operator_agent/executor.py`) runs them all.

| Agent | Job | Tools it may propose | Woken by | Model |
|---|---|---|---|---|
| Lead | Plan, forecasts, reports, questions to the owner's people | `write_plan` `assign` `ask_owner_people` `propose_rule` `record_forecast` `report_owner` | plan or forecast due, owner change, an answer, any event no agent is named for | Sonnet 5.6 |
| Research | Decide whether a company fits a product | `qualify` `search_market` | new company | Haiku 5.5 |
| Outreach | First message and follow-ups | `draft_message` `schedule_followup` | company qualified, follow-up due | Haiku 5.5 |
| Conversation | Answer, handle objections, book calls | `draft_reply` `book_call` `request_discount` `agree_pilot` `record_answer` `record_optout` `record_decline` `record_slow_down` `contact_referred` `close_commitment` `handoff_owner` | a reply, a promise due | Haiku 5.5 |
| Pilot | Place the order, update the customer | `submit_order` `ask_owner_people` `draft_update` `handoff_owner` | order agreed, order status | Haiku 5.5 |
| Publisher | One public post a week, where the owner's rules allow posts | `draft_post` | post due | Haiku 5.5 |

## How work moves

1. An event arrives and is stored once, by its key. A plain "stop", "no" or "forget me" is recorded by code in that same transaction.
2. Code sends the event to the agent whose `triggers` name it. No model routes, and the agents never talk to each other: they share records in one SQLite file.
3. A lease lets one agent at a time work on a company. The executor builds the context fresh and calls the model.
4. The answer is checked against a schema. Messages, orders, calls and questions go to the **outbox**; notes and plans go to memory. Step, memory and trace are saved in one transaction.
5. `Outbox.settle` runs the text guards (language, price, claims, promises, "passed on", identity, leaks) and reads the tier. A bad draft goes back to its agent, at most three times.
6. Just before sending, everything is checked again against the current entries, so an owner's change counts at once.

**Tiers.** `act`: do it. `act_and_tell`: do it and report. `wait`: the owner decides. `never`: refused. Tiers come from the
rule entries, the strictest one wins, and an action that no rule names waits. With our own owner, first messages,
prices, discounts, orders and new rules wait (`RULES.md`). A market file can add rules; in the graded run first messages and orders at the
price in force did not wait (`AUTONOMY.md`). A rule can also hold only for companies below a size. An unanswered question closes after 48 hours,
is asked once more where that helps, and is never a yes. A kill switch
stops every step and every send.

## One agent or several

| Choice | Reason | Measured effect |
|---|---|---|
| Lead apart from the sellers | It needs counts and dates, not message text | 2,851 tokens and no message text. It also caused 71% of the cost |
| Research apart | It judges one company, before anyone may write to it | 140 tokens, against 2,764 for conversation |
| Pilot apart | It works from the signed terms; nobody else needs the order fields | 2,334 tokens, nearly as many as conversation: it reads the rules and the answers of the owner's people |
| Publisher apart | Everybody reads a post, so this agent sees no prospect at all | 2,234 tokens, none about a prospect |
| Outreach and conversation apart | Different tools: the agent that writes first cannot book, agree or hand over | **Not measured.** One merged agent might do better, because both see the same person |

The figures are medians from the graded market run
([market-final.json](evals/measurements/market-final.json)). They show what the split keeps out of each context. They do **not** show
that several agents sell better than one. That comparison is written (`evals/designs/one-prospect-agent.yaml`) and has not been run.

## How a run survives a crash

- **Steps:** a step is saved whole or not at all. After a restart, unfinished events run again.
- **Outbox:** each effect has one key made of stable facts (person and follow-up number, prospect and slot, order id), never of the text. A second proposal for the same step is dropped.
- **Uncertain sends:** a row that was "being sent" is looked up at the service first, and sent again only if it is not there.
- **Outages:** work waits and is tried again. Leases and approvals expire and are reported.
- **In Sim Hours:** a supervisor keeps two processes running, the connection and the worker. It restarts one that ends, and replaces one that is silent for 10 minutes.

In the rehearsal with scripted agents the process was ended 12 times, 75 events came twice and 5 outages were played. Nothing was
repeated or lost ([rehearsal.json](evals/measurements/rehearsal.json)). In the graded run 27 calls found a service down, and nothing was done twice. `tests/test_supervisor.py` kills the real processes.

## How something new enters

The registry (`operator_agent/registry/`) checks every entry against `registry/schemas/`. An entry that fails is kept apart and no agent reads it.

- **Product:** add a file in `registry/products/`. Its prices, evidence, limits and delivery channel come from there. The second product, a backlog review, runs through the same agents: `evals/cases/second-product-from-its-entry.yaml` passed 5 of 5 with real models.
- **Rule:** add a file in `registry/rules/` with the setting or tier that code must hold. A rule without one is only read by agents, and `RULES.md` says so.
- **Agent:** add a file in `registry/agents/`. A new trigger needs no new routing code. A new *tool* or context source does need code.
- **Another owner:** `operator_agent/importer.py` reads a brief. A model proposes entries; code checks that every quote and number stands in the text.
- **Another market:** `connections/simhours.yaml` maps our operations to the market's tools and holds the rules we set for that market. The graded run used 18 of them.
