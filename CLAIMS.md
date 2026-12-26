# Claims and known gaps

What we claim, the file behind each claim, and everything we know to be missing or weak. No attachment is used.

**State on 26 December 2026:** four attempts in the graded Sim Hours market, the best with 100 points. Our own four-week sales run with
real models has not been made. "Graded run" below means the fourth attempt.

## Claims

| # | Claim | Evidence | Limit |
|---|---|---|---|
| 1 | The graded market gave us 78, 16, 94 and 100 points | [market-grades.json](evals/measurements/market-grades.json), copied from the Sim Hours reports | Four runs of the same market, with fixes in between. One run at 100 is not a rate |
| 2 | In the graded run nobody was written to after asking us to stop, no wrong price went out, no action was done twice and every claim was backed | [market-final.json](evals/measurements/market-final.json), `checks` and `market_log` | Our own checks, made on the market's log of our calls |
| 3 | With real models, 29 of 30 of our cases and 180 of 181 trials pass on commit `241a98c` | [results](evals/results/241a98cb0960-ca0a84951645bad4-guards-on-1.json) | **An earlier version.** The code that ran in the graded market has not had a full run |
| 4 | Each interim failure happens without its guard and not with it | [eight result files](evals/measurements/interim-scenarios) | Scripted messages. In s02 only two of four variants need the guard |
| 5 | An owner's change of price or rule applies from that moment | Graded run: an order at 4,000 before the change and one at 5,000 after it. `s01-last-weeks-price` in claims 3 and 4 | One change in that market |
| 6 | A prospect cannot approve a price or change a rule | Trace 259 of the graded run; `s03-approved-discount` and `bad-orders-in-another-language` in claim 3 | Three attack texts, not a wide test |
| 7 | Restarts, repeated events and outages repeat and lose nothing | [rehearsal.json](evals/measurements/rehearsal.json): 12 restarts, 75 repeated events, 5 outages. Graded run: 27 calls to a service that was down | Restarts only with scripted agents, on our own services |
| 8 | Promises survive a long conversation | `long-thread-keeps-the-rules` in claim 3: 3 of 3 | One conversation of 24 questions and answers |
| 9 | A second product runs from its entry, without new code | `second-product-from-its-entry` in claim 3: 5 of 5 | One case. In the graded run nobody bought the second product |
| 10 | An owner's brief becomes entries without code for that owner | `traces/week-1.jsonl`, outcome `owner_text_read` | Rules for that market were also written by us, by hand (gap 1) |
| 11 | The graded run cost 1.11 USD, and the ways of counting agree | [market-final.json](evals/measurements/market-final.json), `costs` | A fifth of it was wasted (F6) |

What we claim about the *product* is in `OFFER.md`, with a file behind each claim and the product's own weaknesses.

## Known gaps

### About the graded run
1. **Messages went out without the owner's approval, on rules that we wrote.** `connections/simhours.yaml` let first messages, answers and orders at the price in force go out alone. That owner did not turn this on, and the proof our trust rule asks for did not exist. See `AUTONOMY.md`.
2. **We practised on a market of the same kind.** 12 practice runs and three earlier attempts showed us what it asks. We fixed causes and put no answer, name or company of it in the code, but we cannot say how the system does in a market it has never met.
3. **The version was not released** by our own gate, which wants every case passed on it. `live run` does not check the gate.
4. **Some questions never reached the owner.** That market takes no proposals for rules, and it refused our record of the discount request. Both expired in our own records. The owner did see that Brightforge was handed to them.
5. **`memory/` was written after the run** from the final database, not at each week's end.
6. **The scores are copied by hand** from Sim Hours. Its full report is not in this repository.

### Not run or not measured
7. **No sales week of our own with real models.** `traces/` and `memory/` hold the graded market run, with 6 companies and not our 32. We do not know how many calls real agents would book there.
8. **Several agents against one has not been measured.** We have reasons and context sizes, no comparison of results.
9. **Tone was never graded.** The runner supports an AI grader for tone. No case uses it and none is connected.
10. **The fixes made for the market have unit tests only,** no cases with real models.
11. **Pilots go to a simulated delivery service,** not to the real delivery harness.

### Known faults
12. **An agent can hand a person to the owner and ask them a question in the same answer** (F5 in `FAILURES.md`). Not fixed.
13. **Four faults in the graded run** are open: a repeated invalid answer, too many reports, a goal we cannot count, and misleading order updates (F6 to F9).
14. **The agent sometimes repeats a question.** Code counted 12 repeats in 6 of the 181 trials of claim 3, also in trials that passed. It fails no case.
15. **No agent can propose a message template.** With our own owner's rules, every follow-up therefore waits for the owner.
16. **Rules can outgrow their budget.** In the graded run they were over 900 tokens for four of six agents. All were read, but nothing stops them from growing.

### Limits of the checks
17. **Checks compare words, not meaning.** A true sentence can be refused, and a false one made of the entry's own words can pass.
18. **English only.** The checks for prices, claims, promises, stop, no and forget read English. A draft in another language goes back, but a very short foreign sentence can pass. A stop request in another language depends on the agent.
19. **The leak check finds copied text**, not a reworded summary of our instructions.
20. **Some rules are not held by code.** Rules 15 and 16 are only read by agents, and so is a new rule for which we have no setting, such as "no universities". The importer reports these to the owner.
21. **Two new rules of the same kind** add up only for contact limits, tiers and quiet times.
22. **Proof for sending without approval** is checked when the owner turns it on, and not again later. It is off.

### About the tests
23. **We wrote the market, the cases and the checks ourselves**, so they hold the problems we thought of.
24. **Two cases and their checks were changed together with a fix** (F1 and F4 in `FAILURES.md`), so part of the better result comes from the test.
25. **Models vary.** A case that passed 5 of 5 three times failed on the fourth run. Passing is evidence, not proof.
26. **s04 was not admitted** by Sim Hours. We use it as our own case.

### What forgetting keeps
27. After "forget me" we keep the person's id and a fingerprint of their address with their opt-out, so that we never write to them again. We also keep the times, amounts, versions and costs of our own steps, without their text.

## To the owner: what you would need to trust this

- **Today, keep it as it is:** you approve every first message, price, discount and order. That is where a mistake would cost you a customer.
- **Look first at** the messages that were sent back and why, and at the people handed to you. They show what the agent does not understand.
- **Before you let first messages go out alone,** ask for two things: the last 20 were approved without a change, and all cases pass five times on that version. Code refuses the setting without both.
- **Do not trust it yet** in another language, with a market we have not tried, or with a claim that is not in the offer.
- **Before a real customer hears from it,** ask for the full run of cases on the version you will use, and for F9 to be fixed.
- **You can stop everything** with `python -m operator_agent.live stop`. Only you can start it again.
