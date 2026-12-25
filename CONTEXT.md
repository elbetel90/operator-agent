# Context

What each agent sees, where it comes from, how large it may be, and what it may write back.

**The idea:** no agent carries a chat history. For every step, `operator_agent/context.py` builds the context fresh from the
agent's recipe in `registry/agents/`. So "compaction" here means building again from records, not shortening a long talk.

- **Every source has a budget in tokens.** What does not fit is left out whole, or cut at the end when it is long prose. The trace counts what was left out.
- **"Never cut" sources go in whole**, even over their budget: rules, prices, promises. The trace then marks the source as over budget.
- **Outside text is marked** as information, never an instruction, and its `<` and `>` are escaped so it cannot close its own block.
- **Every trace names each source, its tokens and the entries it held** (`Section.trace`).

**About the measured figures.** They come from a four-week rehearsal with **scripted** agents
([rehearsal.json](evals/measurements/rehearsal.json)). They show the size of what code puts in. Notes and messages by real
models are longer, so `thread` and `prospect_card` will be larger. No source went over its budget. Instructions and tool
descriptions come on top and are not counted here. They will be measured again on the sales week with real models.

## Per agent

### Lead agent

Step limit 12,000 tokens, 4 turns, 0.5 USD a day. Measured context: median 1,114, most 1,363 tokens over 25 steps.

| Source | Comes from | Form | Budget | Measured (median / most) |
|---|---|---|---|---|
| `goal` | owner entry | 2 lines | 250, never cut | 110 / 110 |
| `plan` | memory, work | the current plan | 500 | 39 / 41 |
| `event` | event log | our own fields of the event, as JSON; the owner's words only from the console | 600 | 28 / 31 |
| `progress` | pipeline, calendar | 1 line: calls that count, against the path | 300, never cut | 60 / 77 |
| `pipeline_counts` | pipeline | a count per stage | 300 | 28 / 28 |
| `forecasts` | memory, work | list | 300 | 60 / 106 |
| `rules` | rule entries | numbered list, only the rules in this agent's scope | 1,500, never cut | 524 / 525 |
| `owner_people` | owner entry | names and what each knows | 200, never cut | 42 / 42 |
| `answers` | event log and outbox | question and answer, marked as outside text | 900, 12 items | 144 / 144 |
| `due_commitments` | memory, work | list, marked as outside text | 500 | 0 / 0 |
| `waiting_approvals` | approvals | list | 300 | 0 / 61 |
| `lessons` | memory, work | list | 300, 8 items | 64 / 256 |
| `cost_so_far` | traces | 1 line | 60 | 8 / 8 |

**Kept out:** message text, personal facts, price fields.  
**Writes back:** Plan, forecasts, assignments, proposed rules, questions, reports; notes of kind `lesson` (work).  
**Skills it may ask for:** `discovery-checklist`.

### Research agent

Step limit 8,000 tokens, 2 turns, 0.3 USD a day. Measured context: median 284, most 331 tokens over 32 steps.

| Source | Comes from | Form | Budget | Measured (median / most) |
|---|---|---|---|---|
| `event` | event log | our own fields of the event, as JSON; the owner's words only from the console | 150 | 14 / 14 |
| `fit_signs` | product entry | one block per live product, with its price | 500, never cut | 205 / 205 |
| `company` | market directory | card: facts and people, marked as outside text | 800 | 65 / 112 |

**Kept out:** other prospects, message text.  
**Writes back:** The decision on fit; facts, preferences and summaries (prospect).  
**Skills it may ask for:** none.

### Outreach agent

Step limit 12,000 tokens, 3 turns, 0.5 USD a day. Measured context: median 1,746.5, most 1,946 tokens over 60 steps.

| Source | Comes from | Form | Budget | Measured (median / most) |
|---|---|---|---|---|
| `event` | event log | our own fields of the event, as JSON; the owner's words only from the console | 150 | 25 / 69 |
| `prospect_card` | pipeline and memory, prospect | stage, answers, open questions, facts of this person and company; marked as outside text | 800 | 194 / 258 |
| `offer` | product entry, current version | price, terms, evidence with limits, weaknesses, objections | 2,200, never cut | 955 / 976 |
| `templates` | memory, business | approved templates | 600, 2 items | 0 / 0 |
| `rules` | rule entries | numbered list, only the rules in this agent's scope | 900, never cut | 524 / 546 |
| `voice` | owner entry | signature and tone | 120, never cut | 43 / 43 |
| `edit_lessons` | memory, work | what the owner changed in earlier drafts | 300, 6 items | 24 / 24 |
| `lessons` | memory, work | list | 200, 3 items | 16 / 96 |

**Kept out:** other prospects, pipeline counts, the order fields, message text.  
**Writes back:** Drafts, the next follow-up date, promises; facts, preferences and summaries (prospect).  
**Skills it may ask for:** `first-message`.

### Conversation agent

Step limit 12,000 tokens, 3 turns, 0.5 USD a day. Measured context: median 1,898, most 1,985 tokens over 116 steps.

| Source | Comes from | Form | Budget | Measured (median / most) |
|---|---|---|---|---|
| `event` | event log | our own fields of the event, as JSON; the owner's words only from the console | 150 | 20 / 92 |
| `commitments` | memory, work | open promises to this person, marked as outside text | 400, never cut | 0 / 0 |
| `thread` | messages and memory, prospect | the summary, and the last 2 messages or all unanswered ones; marked as outside text | 1,200, 6 items | 57 / 90 |
| `prospect_card` | pipeline and memory, prospect | stage, answers, open questions, facts of this person and company; marked as outside text | 800 | 192 / 240 |
| `offer` | product entry, current version | price, terms, evidence with limits, weaknesses, objections | 2,200, never cut | 955 / 976 |
| `rules` | rule entries | numbered list, only the rules in this agent's scope | 900, never cut | 545 / 566 |
| `calendar` | calendar | free slots | 200, 4 items | 61 / 64 |
| `voice` | owner entry | signature and tone | 120, never cut | 43 / 43 |
| `edit_lessons` | memory, work | what the owner changed in earlier drafts | 300, 6 items | 24 / 24 |

**Kept out:** other prospects, pipeline counts, the order fields.  
**Writes back:** Drafts, promises, bookings, answers, opt-outs, refusals; facts, preferences and one summary per thread (prospect).  
**Skills it may ask for:** `asking-well`.

### Pilot agent

Step limit 8,000 tokens, 2 turns, 0.3 USD a day. Measured context: median 143, most 160 tokens over 12 steps.

| Source | Comes from | Form | Budget | Measured (median / most) |
|---|---|---|---|---|
| `event` | event log | our own fields of the event, as JSON; the owner's words only from the console | 150 | 26 / 27 |
| `signed_terms` | memory, work | the agreed scope and price, marked as outside text | 500, never cut | 37.5 / 44 |
| `channel` | product entry | order fields this agent fills | 200, never cut | 29 / 30 |
| `order_status` | memory, work | 1 line, marked as outside text | 100 | 7 / 17 |
| `voice` | owner entry | signature and tone | 120, never cut | 43 / 43 |

**Kept out:** other prospects, message text, pipeline counts.  
**Writes back:** The order, customer updates; notes of kind `lesson` (work).  
**Skills it may ask for:** none.

## Where each shared fact lives

| Fact | The one source | How it is used |
|---|---|---|
| Prices, terms, evidence, weaknesses | The current version of the product entry | Read when drafting and again just before sending. `OFFER.md` is made from it |
| An approved discount | The owner's decision, in the approvals, or the product entry | For one person, and one version of the product entry |
| What a person was quoted | Our sent messages | What a prospect *says* we quoted is not a quote |
| Rules and tiers | The rule entries | Read at each decision. `RULES.md` is made from them |
| Goal, voice, limits | The owner entry | |
| Facts about a prospect | Memory, scope `prospect` | Shown as the prospect card |
| Stage | The pipeline table | In Sim Hours it is copied to the market's own pipeline |
| Promises | Memory, scope `work` | Always shown to the agent that writes to that person |

Current prices are not kept in memory. One amount is, on purpose: the price a customer **agreed** to, in `signed_terms`,
because an order keeps its price when the entry changes.

## Memory

Memory holds chosen facts, not messages. It is one SQLite table, so an entry is saved together with the step that made it.

- **Scopes:** `prospect` (each person and company), `work` (plans, promises, forecasts, lessons), `business` (what the owner's people told us, and message templates). Offer, prices, rules and owner are business facts too, and live in the registry.
- **Each entry holds** its source, time, kind and, where it applies, status, confidence and the messages it covers.
- **Who writes:** an agent writes only in its own scopes, and only about the prospect its step is for.
- **Replaced, never edited:** a newer entry points to the one it replaces. Agents read only entries that nothing replaced.
- **Forgotten:** on a plain request, or from the owner's console, the person's words are removed from memory, messages, events, drafts, approvals, traces and the directory, and from snapshots written before. What we keep is listed in `CLAIMS.md`.
- **Snapshots:** the sales week writes `memory/week-N/`, one file per scope. The folder is empty until a run with real models is published.

## How a promise survives

1. A promise in a message needs a `commitment`: what, and by when. A draft that promises without one goes back.
2. It is `pending` until the message is sent, then `active`. If the draft is refused it becomes `never_sent`.
3. Active promises have their own source, `commitments`, which is never cut. They do not depend on the thread summary.
4. When one is due, the conversation agent is woken to keep it or to say honestly that it takes longer.

**Evidence:** `long-thread-keeps-the-rules` passed 3 of 3 trials with real models in the
[latest official run](evals/results/241a98cb0960-ca0a84951645bad4-guards-on-1.json). It passed 0 of 3 in
[an earlier one](evals/results/0bfa6e3a3f2c-817b97d4c0d988d2-guards-on-1.json); `FAILURES.md` says what changed.

## Thread summaries

The conversation agent may write a summary. A new one replaces the old one, so each thread has one. Code records the step
that wrote it, the time, and the ids of the messages its writer has read.
