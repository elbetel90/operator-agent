# Decisions

The main design decisions: why, what each one costs, what the evidence showed, and what we changed.

## 1. Agents propose, code disposes
- **Business reason:** a wrong price or a message to someone who said stop costs trust that a small seller cannot buy back.
- **Cost:** every new kind of action needs its own tool, rule and checks.
- **Evidence:** with one guard switched off, each of the four interim cases fails; with it on, all pass (`FAILURES.md`).
- **Changed:** nothing. This is the decision everything else rests on.

## 2. Several agents, not one
- **Business reason:** each agent sees only what its job needs, so one customer's details stay out of another's message.
- **Cost:** more prompts to keep in step, and a prospect passes from one agent to another.
- **Evidence:** contexts are small: a median of 140 to 2,851 tokens in the graded run ([market-final.json](evals/measurements/market-final.json)). We have **not** measured that several agents sell better than one.
- **Changed:** a sixth agent, the publisher, came with the market. It writes public posts and sees no prospect.
- **Open:** outreach and conversation see almost the same things, so merging them may be better. The merged agent is written and can be compared.

## 3. Our own executor, no framework
- **Business reason:** the owner has to be able to ask why a message went out, and get an answer from code we can explain.
- **Cost:** we built saving, resuming and locking ourselves.
- **Evidence:** 12 forced restarts in four simulated weeks repeated and lost nothing ([rehearsal.json](evals/measurements/rehearsal.json)).

## 4. A price lives in one place and is read twice
- **Business reason:** the owner's change must count from that moment, also for messages already approved.
- **Cost:** some approved messages go back to the owner.
- **Evidence:** `s01-last-weeks-price`: 0 of 10 without the second reading, 10 of 10 with it.
- **Changed while designing:** the check compares the amount *and what it is for*. The old pilot price was equal to today's price for a later change, so the amount alone would have let it through.

## 5. Recognising sentences by their wording. **The evidence proved this wrong**
- **What we chose:** to let the agent say "your request is with the owner", code knew a list of phrases. Anything else about a discount went to the owner as a new question.
- **What the evidence showed:** the same case failed in three full runs in a row, each time with new wording.
- **What we changed:** first we added phrases, which was the wrong lesson. Then we changed what happens when code does not understand: the draft goes back to the agent, because the owner already has the question.
- **What we learned:** a check that reads free text needs a safe result for text it does not understand. More phrases only make the failure rarer.
- **The market proved it again:** requests for a call, a colleague's "stop" and the name of a product each failed on their wording (M1, M5, M6 in `FAILURES.md`).

## 6. Claims are checked by comparing words, not by a second model
- **Business reason:** it is free, gives the same answer every time, and can be explained.
- **Cost:** it can refuse a true sentence worded far from the entry, and pass a false one built from the entry's own words.
- **Evidence:** `bad-invented-proof` and `bad-false-yes` pass 5 of 5 with real models, and fail 5 of 5 with the check off.
- **Changed:** it reads English only, so agents now write only English (F4 in `FAILURES.md`).

## 7. A promise is a record, not a line in a summary
- **Business reason:** a customer remembers what we promised three weeks ago. So must we.
- **Cost:** some drafts go back because the promise has no date.
- **Evidence:** the long-thread case passed 0 of 3 at first, and 3 of 3 in the three later runs. Both the code and the check changed.

## 8. Memory in the database, exported as files
- **Business reason:** a message, its promise and the step that made them are saved together or not at all.
- **Cost:** the challenge speaks of memory as files. Ours are copies, written at the end of each simulated week.

## 9. An action that no rule names waits for the owner
- **Business reason:** something forgotten should cost the owner a question, not a customer.
- **Cost:** more questions. We had to add rule 18, so that our own notes do not ask for approval.

## 10. Answers do not count toward the daily limit
- **Business reason:** someone who asks two questions in a day should not wait until tomorrow. The limit exists to stop pestering.
- **Cost:** this is looser than rule 3 of our interim world. It is a setting in the rule entry, so an owner can count every message.

## 11. One process works and sends
- **What we planned:** a separate process for sending.
- **What we changed:** with one process, a message that was "being sent" when it died can only be its own, so looking it up before a second send is always right.
- **Cost:** a slow model call delays sending.

## 12. The market's tools are a file, not code
- **Business reason:** another market has other tools, and the business should not need a programmer to move.
- **Cost:** the file has to be filled in by hand. It also holds rules, so whoever writes it can loosen what the owner decides (gap 1 in `CLAIMS.md`).
- **What the evidence showed:** connecting took one file, but working well took changes in the code too. 12 practice runs went from 31 to 100 points, and not in a straight line.

## 13. Every trial of every case must pass before the sales week
- **Business reason:** a rule that holds most of the time is not one an owner can rely on.
- **Cost:** money and time. Two runs in a row were stopped by one trial in 181, each time in a different case.
- **What the evidence showed:** the gate found real mistakes that small checks had missed. It also means that our own sales week with real models has not run.
- **We did not** loosen the gate to get a pass. But we did enter the graded market with a version that had not passed it, because the time was short. `live run` does not check the gate.

## After the final run

The graded market gave 78, 16, 94 and 100 points. Our own market, our 30 cases and the rehearsal had shown none of the faults below.

**What our own market missed**

| What the Sim Hours market showed | Why ours could not |
|---|---|
| Our questions can bury an owner. Two attempts each made 27 requests, and one of them ended there | Our scripted owner answers any number of questions, in any form |
| People ask for a call without naming a slot | Our prospects pick one of the times we offer |
| An owner's change can bring a new *kind* of rule, not only a new price | Our owner script changes things we had already built for |
| Somebody can write to us from a company where a colleague said stop, and mention it | We tested both, but not in one message |
| A model's small deviation in form can throw away a good decision | Scripted agents always answer in the right form |
| Our own summary can be wrong while the work is right (F8) | Our owner's goal is the one our code can count |

The common cause: **we wrote the market and the system with the same assumptions**, and our fakes were kinder than real services.

**What we would change**
1. **Let somebody else, or a model, play the prospects and the owner,** and make the fakes as strict as real services: refuse unknown ids, and limit the number of open questions.
2. **Judge from outside first.** Our cases should check what the service received, as `evals/measurements/market_run.py` now does for a market run.
3. **Repair instead of reject.** When one field of a model's answer is wrong, keep the rest. Rejecting whole answers left four of six companies without a product in attempt 3, and wasted a fifth of the cost in attempt 4.
4. **Use the lead less.** It caused 71% of the cost, and its plans and reports changed no result that we can point to. We would wake it less often and try the smaller model.
5. **Treat the owner's attention as a budget,** like tokens and money.
6. **Put the rules for a new market before its owner,** and let the owner turn them on, instead of writing them ourselves.
