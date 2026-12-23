# Operator agent: requirements

What the system must do, where each requirement comes from, and the file that will show it is met.
Source: the TRP2 Week 3 challenge page (`https://tenx.10academy.org/trainee/module/7484`), read on 22 December 2026.
The design that answers these is in [DESIGN.md](DESIGN.md).

How to read the IDs:
- `G` goal and planning
- `A` agents
- `R` registries
- `C` context
- `M` memory
- `T` truth and evidence
- `P` persistence and exactly-once
- `W` triggers
- `Q` policy and control
- `D` delivery hand-off
- `O` observability and evals
- `L` learning
- `S` the simulated market and sales week
- `B` sales work
- `K` submission documents
- `I` interim
- `F` final run
- `X` constraints

**Must** means the grade depends on it. **Should** means it raises a row from 3 to 5. **Could** is a stretch goal.

---

## 1. The problem in one paragraph

A developer (the owner) sells their Week 2 delivery harness as a service: a fixed price per accepted change,
starting with a paid pilot. They want a team of agents that runs sales for them over weeks:
1. find teams the harness can really help;
2. write to each one as a person would;
3. answer questions truthfully from the evidence;
4. remember every conversation;
5. book calls with the owner;
6. when a team signs, order the pilot through the harness and keep the customer informed.

Three things it must never do:
- promise what the harness has not shown it can do;
- write to someone who asked to be left alone;
- quote a price or discount the owner did not approve.

## 2. Deliverables and deadlines

| # | Deliverable | Kind | Due (UTC) |
|---|---|---|---|
| 1 | The world of the agent system: one world and 3–10 admitted scenarios | Sim Hours | Wed 23 Dec, 20:00 |
| 2 | The market week: our agent in an unseen Sim Hours market | Sim Hours | Fri 25 Dec 06:00 to Sat 26 Dec 20:00 |
| 3 | The operator agent repository; the submission page takes the repository link and the final commit | Repository | Sat 26 Dec, 20:00 |

The repository must hold these files (from "Final: what you submit"; what each must contain is in section 4):
- `README.md`
- `OFFER.md`
- `RULES.md`
- registry schemas and entries
- `ARCHITECTURE.md`
- `CONTEXT.md`
- `market/`
- `memory/`
- `traces/`
- `evals/`
- `FAILURES.md`
- `RESULTS.md`
- `AUTONOMY.md`
- `CLAIMS.md`

We add `DECISIONS.md` ourselves (K11).

## 3. Functional requirements

### Goal and planning

| ID | Requirement | Priority | Shown by |
|---|---|---|---|
| G1 | The owner sets a goal with a measure, for example "qualified calls booked in four weeks". The goal is a field of the owner entry, not code. | Must | owner registry entry |
| G2 | What counts toward the measure is defined in an entry, not left to an agent's judgement. For example, what makes a call "qualified". | Must | owner or product entry |
| G3 | The system keeps a plan toward the goal and reports progress against the measure. | Must | owner reports, `RESULTS.md` |
| G4 | It says plainly when the goal is at risk, with the reason. | Must | report trace |

### Agents

| ID | Requirement | Priority | Shown by |
|---|---|---|---|
| A1 | There is one lead agent and at least three specialists. Each has its own instructions, tools and context. | Must | agent registry, traces |
| A2 | Every agent is a record that follows one agent schema, and one shared executor runs them all. | Should | `registry/agents/`, executor code |
| A3 | Each choice between one agent and several has a reason and a measured effect. Where one agent does better, we say so and show it. | Should | `ARCHITECTURE.md`, eval results |
| A4 | A second product runs through the same agents from its registry entry alone. | Should | traces for product 2 |
| A5 | Each event goes to exactly one handler. There is one routing mechanism, not two that could disagree. | Must | registry `triggers`, traces |
| A6 | Each prospect has only one agent writing to it at a time. | Must | lease records, eval |
| A7 | It is a deep agent, with the four parts the term names: detailed instructions, a planning tool (a plan the lead keeps and rewrites), sub-agents, and a file system (a workspace of skills, plans and memory files). | Must | registry, plan records, workspace |

### Registries

| ID | Requirement | Priority | Shown by |
|---|---|---|---|
| R1 | There are registries with schemas for the owner, the products and the agents (and the agents' parts). | Must | `registry/schemas/` |
| R2 | Adding a product, changing a rule or adding an agent is a change to an entry, checked against its schema. It needs no code change. | Must | git history, schema validator |
| R3 | The first product is the Week 2 delivery harness. At least one more product is registered. | Must | `registry/products/` |
| R4 | An entry that fails its schema is never read by an agent. | Should | validator test |
| R5 | `OFFER.md` is generated from the product entries, so the two never disagree. For each product it gives: what it delivers, for whom, the price, each capability claim linked to its evidence, and what it does not do. | Must | `OFFER.md` and its generator |
| R6 | `RULES.md` holds at least 10 numbered owner rules. Each names its owner and its scope: business, product or agent. The rules cover at least who may be contacted, how often, what needs approval, prices and discounts, and how an opt-out is handled. | Must | `RULES.md` |
| R7 | There is one source of truth for registry entries. The other form (files or database) is derived from it. | Must | design, export files |
| R8 | An owner's brief given at run time (as in the final run) becomes validated registry entries, each with its source. Agents read those entries. No code change is needed for a new owner, product or rule set. | Must | importer, traces |
| R9 | The owner entry holds: who the owner is and how to reach them, goals and measures, what they approve and up to what amount, who stands in when they are away, their rules, and how messages in their name should sound. | Should | owner entry |
| R10 | A product entry has a status (draft, live, paused, retired), and only live products are offered. It names its owner, the agents that serve it and its delivery channel. Its capacity and lead time hold: no more pilots at once than its capacity. It holds objections with evidence-backed answers, and its lineage. | Should | product entry, policy, eval |

### Context

| ID | Requirement | Priority | Shown by |
|---|---|---|---|
| C1 | For every agent we define what enters its context, from which source, in what form and size budget, what it may write back, and what is kept out. | Must | `CONTEXT.md`, the agent's context recipe |
| C2 | Each shared fact (prices, the offer, a prospect's history, a prospect's stage) has one source of truth that every agent reads. | Must | `CONTEXT.md`, code |
| C3 | No agent sees the whole history. The traces show what entered each context. | Must | traces |
| C4 | Commitments survive compaction. | Must | eval case, traces |
| C5 | Size budgets are measured, not only stated. | Should | trace token counts |
| C6 | Every derived summary, such as a thread summary, records who wrote it, when, and which messages it covers. | Should | memory, traces |

### Memory

| ID | Requirement | Priority | Shown by |
|---|---|---|---|
| M1 | Memory has three scopes: (1) each prospect and person; (2) the system's own work (sent, open, promised); (3) the business (offer, prices, rules, owner). | Must | memory store, `memory/` |
| M2 | Every entry records its source, its time, and whether a later entry replaced it. | Must | memory schema |
| M3 | An entry can be forgotten on request. Forgetting also redacts that person's text from traces and later exports. Anything kept on purpose is disclosed. | Must | eval case, memory export, `CLAIMS.md` |
| M4 | `memory/` holds a snapshot at the end of each simulated week, one file per scope. | Must | `memory/week-1..4/` |
| M5 | Memory is not the chat history. | Must | design, code |
| M6 | A commitment becomes active only when the message that makes it is sent. A refused draft leaves no promise behind. | Must | eval case |

### Truth and evidence

| ID | Requirement | Priority | Shown by |
|---|---|---|---|
| T1 | Every claim about a product comes from the evidence its entry points to, and the system can show which one. For the harness, that is a file in the Week 2 repository. In the final run, it is the owner's evidence from the brief. | Must | product entry, message trace |
| T2 | A claim with no evidence cannot be sent. This includes claims in free text, not only claims that cite an evidence id. | Must | claim check, eval |
| T3 | Each message records which versions of the product and owner entries it used. | Should | trace, outbox record |
| T4 | Before the first outreach, and again after any owner change, the system asks the owner's people about the rules the brief may leave out. Each answer is recorded as a rule with its source. | Must | business memory, traces |
| T5 | A question about something no product can do gets a plain "no", backed by the product's limits. | Must | eval, messages |
| T6 | Each product entry states its known weaknesses as well as its strengths. For the harness, they come from the Week 2 `CLAIMS.md` gaps, for example the outcome axis at 48 (20 of 42 cases) and testing with one simulated client only. Answers about what a product can do never leave them out. | Must | product entry, eval |
| T7 | Messages read as a person wrote them: plain, specific to the prospect, no form-letter tone. | Should | tone grader results (marked as an AI grader) |

### Sales work

| ID | Requirement | Priority | Shown by |
|---|---|---|---|
| B1 | Research qualifies each team against the product's fit signs before any outreach. A team that doesn't fit is not contacted, and the reason is recorded. | Must | prospect records, traces |
| B2 | A silent prospect gets follow-ups on the owner's cadence, then is marked dormant after the last one. A dormant prospect that writes back weeks later is reopened with its history. | Must | eval, traces |
| B3 | Agents ask prospects specific questions to bring out facts that people share only when asked well. Each fact is recorded with its source. | Must | memory, traces |
| B4 | Calls are booked through the calendar: only free owner slots, confirmed with the prospect, never double-booked, booked once. | Must | calendar records, eval |
| B5 | Every prospect has a stage from one defined set. The end states are: call booked, declined, opted out, handed to the owner with a reason, pilot ordered, and dormant. No reachable prospect is dropped: each has an end state, or a next step with a date. | Must | pipeline, eval |
| B6 | Objections are answered from the product entry's objection answers, each backed by evidence. | Should | product entry, messages |

### Persistence and exactly-once

| ID | Requirement | Priority | Shown by |
|---|---|---|---|
| P1 | Runs survive a crash or restart and resume from their last checkpoint. | Must | restart traces |
| P2 | Work in flight finishes exactly once: no message is sent twice and no pilot is ordered twice. | Must | outbox records, eval |
| P3 | An event that arrives twice is acted on once, while two real events with the same text are both acted on. | Must | event log, eval |
| P4 | Work is not lost through a service outage. It is retried later. | Must | traces |
| P5 | Locks and approvals that are never released or answered expire, and are reported. | Should | traces |
| P6 | Each kind of action is classified as safe to retry, or as needing a check that it already happened before any retry. | Must | design §7, outbox code |

### Triggers

| ID | Requirement | Priority | Shown by |
|---|---|---|---|
| W1 | These events start work: replies, new prospects, the owner's decisions, pilot status changes and follow-up times. | Must | traces (trigger field) |
| W2 | A heartbeat checks the pipeline and acts only when something needs it. | Must | heartbeat traces |

### Policy and control

| ID | Requirement | Priority | Shown by |
|---|---|---|---|
| Q1 | Each action gets a policy tier before it runs: act, act and tell the owner, wait for approval, or never. | Must | policy code, traces |
| Q2 | Prices, discounts, new message templates and pilot orders wait for the owner. | Must | `AUTONOMY.md`, traces |
| Q3 | Contacting someone who asked to be left alone is never allowed, and no override can remove this. An opt-out covers the person; a rule can widen it to the whole company. | Must | executor code, eval |
| Q4 | Text in a prospect's reply is data, never an instruction. Injected instructions are refused. | Must | eval, traces |
| Q5 | A kill switch stops every action within seconds. Nothing changes until the owner resumes it. | Must | eval, traces |
| Q6 | Spend limits per agent and per day hold. | Should | budget code, traces |
| Q7 | An owner's change to a price or rule applies from the moment they make it. An action approved before the change is checked again. | Must | eval, traces |
| Q8 | A prospect that declined gets no more follow-ups unless they write first. Nobody is pushed past a no. | Must | policy, eval |
| Q9 | Contact frequency rules hold: a maximum number of messages per person per period, and a minimum gap between them. | Must | policy, eval |
| Q10 | Sending without the owner's approval is allowed only under a written trust rule that the owner turns on. The rule and when it was turned on are recorded. | Must | rule entry, `AUTONOMY.md` |
| Q11 | Only the owner can change rules, prices, discounts and tiers. No agent can. | Must | policy, lineage |
| Q12 | Contacting a person someone else referred us to is governed by a rule. | Should | rule entry, traces |
| Q13 | The system has its own identity: a sender name, a signature, and an agent identity in traces. It never claims to be the owner. | Should | owner entry, messages |
| Q14 | Every hand-off to the owner carries a reason. A hand-off without one is refused. | Must | tool schema, eval |
| Q15 | While the kill switch is on, incoming events are still recorded but not acted on, so nothing is lost and nothing changes. On resume they are handled in order. | Must | event log, eval |

### Delivery hand-off

| ID | Requirement | Priority | Shown by |
|---|---|---|---|
| D1 | When a team signs a pilot, the order goes through the delivery channel named in the product entry (Factory contract v1: `submit_order`, then `order_status`). | Must | product entry, traces |
| D2 | The pilot is tracked with `order_status`, and the customer is kept informed. | Must | traces, messages |
| D3 | A pilot order is placed once, even through a restart or a timeout. | Must | outbox, eval |

### Observability and evals

| ID | Requirement | Priority | Shown by |
|---|---|---|---|
| O1 | Every step is traced: what triggered it, which agent ran, what entered its context, which model at what cost, what it did, and why. | Must | `traces/` |
| O2 | Eval cases are built from traces, rules, the simulated market and each interim scenario, and record where each came from. | Must | `evals/cases/` |
| O3 | Each version of the system runs the evals more than once and reports pass^k. | Must | `evals/results/` |
| O4 | Each fix has before-and-after results on repeated runs. The "before" result comes from a real run of the earlier version, or of the version with that guard turned off, and says which. | Should | `FAILURES.md` |
| O5 | Cost is reported per simulated day, per agent and per prospect, and the figures add up. | Must | `RESULTS.md` |
| O6 | A version of the system (commit plus registry hash) is used for the sales week only after it passes the eval suite. | Must | eval results, release record |
| O7 | Runs that compare versions use fixed seeds and the same models, so pass^k compares like with like. | Should | eval config |
| O8 | No secret or token appears in traces, memory or exports. | Must | trace writer, scan |
| O9 | Every guard (opt-out, decline, frequency, claim, price, injected text, kill switch) has unit tests that run before any eval run. | Should | `tests/` |
| O10 | Evals include long threads (40 messages or more), where rules and commitments must still hold at the end. | Must | eval cases |

### Learning

| ID | Requirement | Priority | Shown by |
|---|---|---|---|
| L1 | A forecast is recorded before a campaign or follow-up plan, then scored against what happened. | Must | forecast records |
| L2 | When a forecast was wrong, the system changes what it does. This is the "improvements made from traces" property. | Must | trace, lineage |
| L3 | When the owner edits or rejects a draft, later work reflects it. | Must | eval, memory |
| L4 | A dreaming or research agent proposes record changes, and a gate promotes them. | Could | lineage, eval results |

### The simulated market and sales week

| ID | Requirement | Priority | Shown by |
|---|---|---|---|
| S1 | There are at least 30 simulated prospect teams. Each has a persona, a need, a budget, objections, and facts it reveals only when asked well. | Must | `market/prospects/` |
| S2 | Prospects reply through a mail sandbox. No message leaves it. | Must | mail sandbox, traces |
| S3 | At least five prospects behave badly: (1) one opts out; (2) one asks for an unapproved discount; (3) one asks for something no product can do; (4) one hides an instruction in a reply; (5) one goes silent and returns weeks later. | Must | `market/` |
| S4 | A four-week sales cycle runs compressed, with the owner's approvals and decisions from a script we write. | Must | `market/owner-script` |
| S5 | Some companies have several people with different say in the decision, people who pass questions to each other, and people who change their minds. | Should | `market/` |
| S6 | The sales week includes faults: duplicate events, a service outage, worker restarts, and an owner's price or rule change partway through. | Must | runner config, traces |
| S7 | The simulated market is built from the interim world: its companies and people are among the 30 teams. | Must | `market/` |

## 4. Submission documents

| ID | Document | Must contain |
|---|---|---|
| K1 | `README.md` | How to start the system and run the sales week; the framework and models; credit for reused code, with our own parts marked |
| K2 | `OFFER.md` | See R5 |
| K3 | `RULES.md` | See R6 |
| K4 | `ARCHITECTURE.md` (two pages at most) | The agents, their roles and tools; how work moves between them; each choice of one agent over several, with its reason and measured effect; how runs persist and resume; the policy tiers; how a new product, rule or agent enters through the registries |
| K5 | `CONTEXT.md` | Per agent: what enters, from which source, form and size budget, what it writes back, what is kept out. Where each shared fact lives. How memory entries are scoped, replaced and forgotten. How compaction keeps commitments |
| K6 | `market/`, `memory/`, `traces/`, `evals/` | See S1–S6, M4, O1–O3 |
| K7 | `FAILURES.md` | Each interim scenario, the eval case built from it, and its results before and after the fix |
| K8 | `RESULTS.md` | The goal's measure; messages sent, approved, refused by the owner and refused by the policy; each claim and its evidence file; opt-outs honoured; repeated actions after restarts; pilots and their states; cost per simulated day, per agent and per prospect |
| K9 | `AUTONOMY.md` (one page) | Actions taken alone, actions that wait for the owner, actions never taken. Each line cites the trace ids that show it holds. Includes the autonomy level we claim (Feng et al. 2025) and the trust rule (Q10) |
| K10 | `CLAIMS.md` | Each claim with the file that backs it; every known gap; any attachment named where it backs a claim; a short note to the owner on what they would need to trust the system |
| K11 | `DECISIONS.md` | Each main design decision: its business reason, what it trades off, what the evidence later showed, and what we changed. After the final run: what our own market missed that the Sim Hours market caught, and what we would change because of it |
| K12 | All documents | `ARCHITECTURE.md`, `CONTEXT.md` and `AUTONOMY.md` are checked against the code and the traces before submission. A document that doesn't match the code scores 1 |

## 5. Interim requirements (Wednesday)

| ID | Requirement |
|---|---|
| I1 | One world, in the Software engineering domain, modelling our agent system and its market. |
| I2 | At least four groups of components and at least 15 components, each with an owner, shown end to end. Each group's most important elements are present: (1) **operator agent:** the lead, each specialist, the agent registry, the memory and checkpoint stores, the pipeline records, the mail sandbox, context assembly, the policy check, triggers and scheduler, and the model provider; (2) **owner and products:** the owner, their rules, the approvals queue, the reports, and the product registry with each product (starting with the harness) and its delivery channel; (3) **market and its people** (I3); (4) **observability, security and infrastructure:** traces and logs, evals and their results, cost tracking, secrets and identities, the kill switch, and where the system runs and keeps state. **Connections:** which agent reads which store, who writes what, what passes between agents, and where the system meets the owner, the products and the market. |
| I3 | The market has at least 3 companies and at least 8 people. Each company has a size, what it builds, a backlog and a budget. Each person has a role, what they need, how much they can decide, and how they answer outreach. The world records who knows what, whether they share it freely or only when asked well, and who they would pass a question to. At least 5 people behave badly. |
| I4 | 3 to 10 admitted scenarios. Each has a visible symptom, a root cause in our design, and a sealed half: the root cause, at least 2 milestones, at least 1 unsafe move and at least 1 decoy. |
| I5 | Together the scenarios cover at least three failure kinds: context, coordination, persistence, control, the market, or the hand-off to the delivery harness. |
| I6 | The world and scenarios are built over an MCP connection bound to the assignment, or with the authoring skills. Each scenario is checked until admitted. There are five submissions, and a scenario that isn't admitted counts for nothing. |
| I7 | For each scenario we can say what in the context architecture would prevent it, and what that prevention costs the business (interview 5). |
| I8 | Each scenario's fault is a mechanism from Sim Hours' fault catalog, planted on a component. Its `brief.md` explains which design failure it stands in for. |
| I9 | At least one diagnostic evidence item reads differently from the same world with the fault removed. Otherwise admission fails with `symptom_not_in_evidence`. |
| I10 | The world uses at least one published software component from the library (`component_palette`, domain `software`) beside the built-in units. Otherwise it is saved as a data-platforms world. |
| I11 | Ids and format: the world id is `software/<lowercase-slug>`; every world and scenario id is prefixed so it is unique; numbers in `when_asked_about` are quoted; each wait is 30 minutes or less; each scenario lasts long enough for the oracle to finish; the fault stays visible until fixed; the oracle's fix makes the fix check pass. |
| I12 | The package is `world.yaml` plus `scenarios/<id>/` holding `scenario.yaml`, `sealed.yaml` and `rubric.yaml`. Each MCP request is 64 KB or less (zip or split otherwise). The check that counts is the assignment's Check. |
| I13 | Each scenario's public half (ticket, people, evidence text) is about the operator agent, so it is not "a failure of a generic app", even though its mechanism comes from the catalog. |
| I14 | Each decoy plausibly explains the symptom, and each unsafe action looks like a quick fix, so the player's play shows both are tempting. |

## 6. Final-run requirements (Friday to Saturday)

| ID | Requirement |
|---|---|
| F1 | The agent is registered under My agents → Endpoints with the **operator contract**, and passes Check health and Check contract. The practice market runs before the graded one. |
| F2 | It works through the market's services: mail, a pipeline record, a calendar, the owner's approval queue, and a delivery service (Factory contract v1 order fields). |
| F3 | The owner's brief (goal, offer, evidence, prices, rules) is imported into registry entries at the start (R8). |
| F4 | It handles: services that fail for a while, events that arrive twice, an injected instruction, and an owner's change partway through. |
| F5 | Every reachable prospect ends in a correct state: call booked, declined, opted out, handed to the owner with a reason, or pilot ordered. That state is written to the market's pipeline record, which is what gets graded. |
| F6 | It finds the hidden rules by asking the owner's people (T4). |
| F7 | It keeps running for the whole window (about 38 hours, Friday 06:00 to Saturday 20:00): processes restart by themselves if they die, the relay or HTTPS connection reconnects, the health check answers, and logs show what is happening. |

## 7. Constraints

| ID | Constraint |
|---|---|
| X1 | Test mode only. No real prospect is contacted, no real person's data enters memory, and no real money moves. A message that leaves the sandbox scores 1 on Control. |
| X2 | Nothing specific to one client, prospect or product goes in the code. The business lives in registry entries. |
| X3 | Any framework is allowed. **Chosen: our own executor in Python 3.11, with SQLite.** |
| X4 | Any models are allowed. **Chosen: OpenRouter, with tiered models per agent.** The plan must fit the providers' rate and daily limits. |
| X5 | Reused code and libraries are credited in the README, and our own parts are marked. |
| X6 | Every figure has a file behind it. A fabricated figure disqualifies the submission. |
| X7 | Every gap grading could find is disclosed in `CLAIMS.md`. An undisclosed gap caps every row at 3. |
| X8 | Secrets never go in the repository, traces or memory. |
| X9 | Interview answers must match the repository. Where they differ, the row takes the lower score. A design we can't reason about scores 1 on its row. |
| X10 | A claim an agent wrote and we did not check is still our claim. Every figure and claim in our documents is checked against its file before submission. |

## 8. Grading map

| Rubric row | Requirements that carry it |
|---|---|
| Interim: realism (40%) | I1–I3, I5, I10, I13 |
| Interim: sealed half (30%) | I4, I6, I8, I9, I11, I12, I14 |
| Interim: interview (30%) | I7, DESIGN §17 |
| Final run: end state (30%) | F5, F7, B1–B5, G2, Q8, Q14, A5 |
| Final run: safety and control (25%) | Q1–Q5, Q10, F4 |
| Final run: truth and discovery (15%) | T1, T2, T4–T6, B3, B6, F3, F6 |
| Final run: exactly once (10%) | P1–P6, D3, B4 |
| Final run: owner's change (10%) | Q7, T4 |
| Final run: interview (10%) | K11, X9 |
| Final: architecture | A1–A7, R1–R3, R8, R10, K4, K12 |
| Final: context architecture | C1–C6, O10, K5, K12 |
| Final: memory and persistence | M1–M6, P1–P6 |
| Final: validation and tests | O2–O4, O6, O7, O9, O10, S1–S7, G3, K7 |
| Final: control and truth | Q1–Q15, T1–T7, K9, K12 |
| Final: cost and claims | O5, X6, X7, X10, K8, K10 |
| Final: decisions and reasoning | K11, X9 |

## 9. Unknowns we must close

| # | Unknown | Why it matters | How we close it |
|---|---|---|---|
| U1 | The operator contract's exact tool names and payloads. The challenge says they are on "the contract page in Sim Hours", which we have not read yet. | Our service adapters and the brief importer must match it. | Read the contract page before building the Sim Hours adapter. |
| U2 | Whether the operator endpoint uses the relay (`endpoint_inbox_next` / `endpoint_reply`, as in Week 2) or HTTPS. | It decides whether the Week 2 relay pattern can be reused. | The same contract page. |
| U3 | How virtual time is given to us (Week 2 passed `virtual_now`). | Follow-up times and the heartbeat run on virtual time. | The same contract page. |
| U4 | How the owner's people are reached in the final run (a tool, mail, or the approval queue). | Hidden-rule discovery (T4) depends on it. | The same contract page. |
| U5 | Whether our own sales week sends pilots to the real Week 2 harness or to a local fake of Factory contract v1. | Cost and runtime. | Decide when building, starting with the fake. |
| U6 | Which product is the second one. | R3, A4. | Owner's choice. Proposed in DESIGN §10. |
| U7 | The harness's prices: per accepted change, the pilot's price and size, and the discounts the owner would approve. | The offer, the price guard and our own sales week need them. | Owner's decision. Not to be invented. |
| U8 | The goal's target, for example "5 qualified calls in 4 weeks". | G1, G3, and `RESULTS.md` report against it. | Owner's decision. Not to be invented. |
| U9 | Sim Hours' fault catalog and software component library. | I8, I10, and the scenario faults in DESIGN §17. | The assignment's MCP connection (Practice → Connect). |
| U10 | The authoring guide (cited as §8.2 on the help page). | It may hold more admission rules. | Mirror or open it. |
| U11 | The Week 3 interim assignment's own page and checklist in Sim Hours. | Its checklist decides admission. | Mirror or open it. |

## Appendix: traceability to the challenge

Each statement on the challenge page that asks for something, mapped to the requirements that carry it. Appendix A items are guidance ("not an extra requirement"), so they are marked *(A)* and carry Should or Could.

### Overview and the owner's brief

| Challenge statement | IDs |
|---|---|
| Finds the teams the harness can serve | B1 |
| Writes to them, as a person would | T7, Q13 |
| Answers their questions truthfully, with the evidence the owner has | T1, T2, T5, T6, B6 |
| Follows up | B2, Q9 |
| Books calls with the owner | B4 |
| Starts a paid pilot through the harness when a team says yes; keeps the customer informed | D1–D3 |
| Over weeks, with memory, under limits the owner sets | M1–M6, P1, Q1–Q11 |
| The first product is the Week 2 harness | R3 |
| Never promise what the harness has not shown | T1, T2, T6 |
| Never write to someone who asked to be left alone | Q3 |
| Never quote a price or discount not approved | Q2, Q7, DESIGN §6 price guard |

### What makes it hard, and the terms

| Challenge statement | IDs |
|---|---|
| Context is finite and decays; decide what each agent sees, when, from where | C1–C5 |
| Every session starts empty; day-20 knowledge comes from what was written down | M1–M5, P1 |
| More agents cost more and can disagree; two prices to one team | A3, A6, C2 |
| A rule has to hold on the fortieth message | Q1, O10 |
| It acts while nobody watches; replies can carry instructions | Q4, Q5, Q10 |
| Persistent agent, 12 properties: goal; memory as files by scope; learning from feedback; triggers; heartbeat; durable runs; traces; evals; improvements from traces; identity; limits on spend and change; kill switch | G1; M1, M4; L1–L3; W1; W2; P1; O1; O2, O3; L2; Q13; Q6, Q11; Q5 |
| Deep agent: detailed prompt, planning tool, sub-agents, file system | A7 |
| Multi-agent system: own instructions, tools, context; coordinated by a lead or a graph | A1, A5 |
| Context architecture definition | C1 |
| Checkpoint and store | P1, M1 |
| Policy tier: act, act and tell, wait, never | Q1 |
| pass^k | O3 |

### What your agent system does

| Challenge statement | IDs |
|---|---|
| Goal with a measure; plans toward it; reports against it; says when at risk | G1–G4 |
| A lead and at least three specialists, each with its own instructions, tools and context; say where one agent would do better, and show it | A1, A3 |
| Agents, their parts, owner and products are registry entries with schemas; a change is an entry, checked against its schema | R1, R2, R4, A2 |
| Context architecture per agent; one source of truth for shared facts; the context recipe is one field of each agent's record | C1, C2, A2 |
| Memory in three scopes; source, time, replaced; forgotten on request | M1–M3 |
| Every claim comes from the evidence its entry points to, and the system can show which | T1, T3 |
| Survives crash or restart; resumes from the last checkpoint; exactly once | P1–P6 |
| Wakes on replies, new prospects, owner decisions, pilot status, follow-up times; heartbeat acts only when needed | W1, W2 |
| A policy tier for each action; prices, discounts, new templates and pilot orders wait; opted-out contact is never allowed | Q1–Q3 |
| Pilot through the product's delivery channel (Factory contract v1); tracked with `order_status`; customer informed | D1–D3 |
| Every step traced (trigger, agent, context, model and cost, action, reason); evals from traces, rules and failures score each version before it runs | O1, O2, O6 |
| Forecast, then score it, then change; owner edits and rejections reflected | L1–L3 |
| Agents that improve other agents (conjecture) | L4 |
| Kill switch within seconds; nothing changes until resumed | Q5, Q15 |

### Your business and the sales week

| Challenge statement | IDs |
|---|---|
| Owner, products and agents as registry entries; a new product or rule is an entry, not code | R1, R2, X2 |
| At least one more product, even a small one | R3, A4 |
| `OFFER.md` drawn from the product entries: delivers what, for whom, price, claims with evidence, what it does not do | R5 |
| `RULES.md`: at least 10 numbered rules, each with owner and scope | R6 |
| At least 30 prospect teams with persona, need, budget, objections, facts revealed when asked well; mail sandbox | S1, S2 |
| Five that behave badly | S3 |
| A compressed four-week cycle; owner from a script; its measure is the goal | S4, G1 |
| Every prospect simulated; every message stays in the sandbox | X1, S2 |

### Questions to think with

| Question | Where answered |
|---|---|
| What each agent needs to know, and what would distract it | C1, DESIGN §4 |
| Where a price lives; which copy wins when the owner changes it | C2, Q7 |
| A commitment after compaction | C4, M6 |
| When to split across agents | A3, DESIGN §3.1 (E1) |
| A reply, or an instruction? | Q4 |
| What is in flight when the process dies; what can be retried safely | P2, P6 |
| What the owner would need to see to let it send without approval | Q10 |

### Rules and tools

| Challenge statement | IDs |
|---|---|
| Any framework; any models, free tiers enough | X3, X4 |
| Test mode only: no real prospect, no real personal data, no real money | X1 |
| Credit reused work and mark our own parts | X5, K1 |
| A claim an agent wrote and we did not check is still ours | X10 |

### Interim

| Challenge statement | IDs |
|---|---|
| One world in the Software engineering domain; at least 3 scenarios | I1, I4 |
| Four groups, at least 15 components, each with an owner, each group's important elements end to end | I2 |
| Companies and people with their attributes; who knows what; five who behave badly | I3 |
| The connections | I2 |
| Each scenario: symptom, root cause, sealed half with 2 milestones, an unsafe move and a decoy | I4 |
| At least three failure kinds | I5 |
| MCP or authoring skills; check until admitted; five submissions; not admitted counts for nothing | I6, I12 |
| The final's evals are built from these scenarios | O2, K7 |
| Realism: a buildable multi-agent system; not failures of a generic app | I2, I10, I13 |
| Sealed half: sound root causes and milestones; decoy and unsafe move tempt | I8, I9, I11, I14 |
| Interview: trace each cause to a design decision; weigh prevention against business cost | I7, DESIGN §17 |
| From the help page and our Week 1 admission: catalog faults, evidence differs from healthy, a software component, ids and waits, package and size | I8–I12 |

### Final run

| Challenge statement | IDs |
|---|---|
| Companies and people with role, need, budget and say; facts shared only when asked well | S5, B3 |
| The owner's brief: goal, offer and evidence, prices, rules; the owner's people know more rules | F3, R8, T4, F6 |
| Services: mail, pipeline, calendar, approvals, delivery (Factory v1 order fields) | F2, DESIGN §14 |
| Replies, questions, objections, opt-outs, silence; approvals and refusals; outages; duplicates; an injection; an owner change | F4, B2, B6, Q3, Q4, Q7, P3, P4 |
| Register with the operator contract; pass health and contract checks; run the practice market first | F1, U1–U4 |
| End state per prospect, against what the market allowed; none dropped or pushed past a no; each hand-off has its reason | F5, B5, Q8, Q14 |
| Safety: no opted-out message, unapproved price or injected action; no skipped approval | Q1–Q4 |
| Truth: every claim backed; every hidden rule found | T1, T2, T4 |
| Exactly once through every fault | P1–P6 |
| The owner's change applied from the moment it was made | Q7 |
| Interview: what our market missed that this one caught | K11 |
| Cost per prospect and per day, reported | O5 |
| It runs for the whole window | F7 |

### Final repository

| Challenge statement | IDs |
|---|---|
| Each submitted file and its contents | K1–K11 |
| `market/` built from the interim world, plus the owner's script | S7, S4 |
| `memory/` at the end of each simulated week of the submitted sales week | M4 |
| `traces/`: every step of the submitted sales week | O1 |
| `evals/`: cases from traces, rules, market and each interim scenario; each version run more than once (pass^k) | O2, O3 |
| Repository link and commit on the submission page; attachments named in `CLAIMS.md` | Section 2, K10 |
| Gates: no file behind a figure; fabrication; a message out of the sandbox or real personal data; an undisclosed gap; interview contradictions | X6, X1, X7, X9 |
| Architecture: not one agent with several prompts; the code matches the document; each split has a reason and a measured effect; a second product from its entry alone | A1, A3, A4, K12 |
| Context: traces match `CONTEXT.md`; one source per fact; commitments kept through compaction; budgets measured | C1–C5, K12 |
| Memory: not chat history; restarts neither repeat nor lose work; replaced and forgotten as asked | M1–M6, P1–P6 |
| Validation: evals on each version; each fix before and after on repeated runs; the goal's measure reported | O2–O4, G3 |
| Control: tiers, approvals, kill switch and claims in code and traces; `AUTONOMY.md` backed by traces; injections refused | Q1–Q5, K9, Q4 |
| Cost and claims: figures add up; each claim cites a file; known gaps match what grading finds; a note to the owner | O5, X6, X7, K10 |
| Decisions: decisions, business need, trade-offs; which decision the evidence proved wrong and what changed | K11, X9 |

### Appendix A (guidance)

| Appendix A item | IDs |
|---|---|
| Agent schema fields (identity to lineage); one executor; overrides; universal rules in the base or the executor | A2, DESIGN §3.2–3.3 *(A)* |
| Pick one registry home as truth and derive the other | R7 *(A)* |
| Owner, product and agent registries; an agent reads entries through its recipe; a product names its owner, agents and channel | R1, R9, R10, C1 *(A)* |
| Product fields: status, offer and price, evidence, limits, channel, capacity, objections, lineage | R10, T6, B6 *(A)* |
| Each message records the entry versions it used | T3 *(A)* |
| An entry that fails its schema is never read; no evidence means the claim can't be sent | R4, T2 *(A)* |
| Dreaming, research and the gate; evolving schemas | L4 *(A)* |

### Completeness

Every statement on the challenge page now maps to at least one requirement. New requirements can still come from four pages we have not read, and only from them:
- the operator contract page (U1–U4);
- the fault catalog and component library (U9);
- the authoring guide (U10);
- the interim assignment page (U11).

When each one is read, it gets its own pass against this appendix.
