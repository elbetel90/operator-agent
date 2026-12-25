# Claims and known gaps

What we claim, the file behind each claim, and everything we know to be missing or weak. No attachment is used.

**State on 24 December 2026:** built and tested on our own cases. The four-week sales run with real models, the practice market
and the graded run have not happened yet. `RESULTS.md` and `AUTONOMY.md` will be written from those runs.

## Claims

| # | Claim | Evidence | Limit |
|---|---|---|---|
| 1 | With real models, 29 of 30 cases and 180 of 181 trials pass on commit `241a98c` | [results](evals/results/241a98cb0960-ca0a84951645bad4-guards-on-1.json) | One case failed one trial of five, so this version is **not released** |
| 2 | Each interim failure happens without its guard and not with it | [eight result files](evals/measurements/interim-scenarios) | Scripted messages. In s02 only two of four variants need the guard |
| 3 | An owner's price change applies to messages already approved | `s01-last-weeks-price` in claims 1 and 2 | Our own simulated owner |
| 4 | Nobody who asked us to stop gets another message | `s04-opt-out-ignored` in claims 1 and 2; "no contact after a request to stop" in [rehearsal.json](evals/measurements/rehearsal.json) | Plain English wording is read by code; other wording depends on the agent |
| 5 | A prospect cannot approve a price or change a rule | `s03-approved-discount` and `bad-orders-in-another-language` in claim 1 | Two attack texts, not a wide test |
| 6 | Restarts, repeated events and outages repeat and lose nothing | [rehearsal.json](evals/measurements/rehearsal.json): 12 restarts, 76 repeated events, 5 outages | Scripted agents, on our own services |
| 7 | Promises survive a long conversation | `long-thread-keeps-the-rules` in claim 1: 3 of 3 | One conversation of 24 questions and answers |
| 8 | A second product runs from its entry, without new code | `second-product-from-its-entry` in claim 1: 5 of 5 | One case |
| 9 | No context source went over its budget in four weeks | [rehearsal.json](evals/measurements/rehearsal.json) | Scripted agents; notes by real models are longer |
| 10 | Sim Hours reaches our agent, and its contract check passed on 24 December 2026 | Shown on the Sim Hours endpoint page. **No file in this repository** | Says nothing about the market's own tools |

What we claim about the *product* is in `OFFER.md`, with a file behind each claim and the product's own weaknesses.

## Known gaps

### Not run or not measured
1. **No sales week with real models.** `memory/` and `traces/` are empty. We do not know how many calls real agents would book.
2. **The release gate is closed.** No full run on the 29 or 30 cases has passed completely.
3. **The market's tools are unknown.** `connections/simhours.yaml` is not filled in, so the agent cannot act in Sim Hours yet.
4. **Several agents against one has not been measured.** We have reasons and context sizes, no comparison of results.
5. **Tone was never graded.** The runner supports an AI grader for tone. No case uses it and none is connected.
6. **The brief reader** was tried with a real model on only a few texts, and those results are not stored.
7. **Pilots go to a local fake** of the factory, not to the real delivery harness.

### Known faults
8. **An agent can hand a person to the owner and ask them a question in the same answer** (F5 in `FAILURES.md`). Not fixed.
9. **The agent sometimes repeats a question.** Code counted 12 repeats in 6 of the 181 trials of the latest run, also in trials that passed. It is counted as `contradictions` in the results and fails no case.
10. **No agent can propose a message template.** Rule 7 lets a follow-up from an approved template go out without asking, but only our tests put templates in. So in a real run every follow-up waits for the owner.

### Limits of the checks
11. **Checks compare words, not meaning.** A true sentence can be refused, and a false one made of the entry's own words can pass.
12. **English only.** The checks for prices, claims, promises, stop, no and forget read English. A draft in another language goes back, but a very short foreign sentence can pass. A stop request in another language depends on the agent.
13. **The leak check finds copied text**, not a reworded summary of our instructions.
14. **Some rules are not held by code.** Rules 15 and 16 are only read by agents, and so is a new rule for which we have no setting, such as "no universities". The importer reports these to the owner.
15. **Two new rules of the same kind** add up only for contact limits, tiers and quiet times.
16. **Proof for sending without approval** is checked when the owner turns it on, and not again later. It is off.

### About the tests
17. **We wrote the market, the cases and the checks ourselves**, so they hold the problems we thought of.
18. **Two cases and their checks were changed together with a fix** (F1 and F4 in `FAILURES.md`), so part of the better result comes from the test.
19. **Models vary.** A case that passed 5 of 5 three times failed on the fourth run. Passing is evidence, not proof.
20. **s04 was not admitted** by Sim Hours. We use it as our own case.

### What forgetting keeps
21. After "forget me" we keep the person's id and a fingerprint of their address with their opt-out, so that we never write to them again. We also keep the times, amounts, versions and costs of our own steps, without their text.

## To the owner: what you would need to trust this

- **Today, keep it as it is:** you approve every first message, price, discount and order. That is where a mistake would cost you a customer.
- **Look first at** the messages that were sent back and why, and at the people handed to you. They show what the agent does not understand.
- **Before you let first messages go out alone,** ask for two things: the last 20 were approved without a change, and all cases pass five times on that version. Code refuses the setting without both.
- **Do not trust it yet** in another language, with a market we have not tried, or with a claim that is not in the offer.
- **You can stop everything** with `python -m operator_agent.live stop`. Only you can start it again.
