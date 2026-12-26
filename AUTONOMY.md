# Autonomy

**Level we claim: 4 of 5, "the user as approver"** (Feng et al., 2025, *Levels of Autonomy for AI Agents*). The system works alone
between decisions, and asks its owner about the ones that need consent. It is not level 5: the owner decides on every discount and exception.

**The numbers are trace ids** from the graded market run. Find one with `grep '"trace_id": 208[,}]' traces/*.jsonl`.

## Done alone

| Action | Trace ids |
|---|---|
| Send a first message, answer or follow-up that passes every check | 131, 134; 399, 400 |
| Book a call in a free slot when a person asks for one | 89, 90, 92; 408, 409 |
| Place an order at the price in force | 281, 283, 284, 307 |
| Record a request to stop, and cancel what was waiting | 126, 125 |
| Hand a person to the owner, with the reason | 226, 251, 272 |
| Publish at most one post a week | 172, 173; 385, 386 |
| Ask the owner's people, plan, forecast, report | 48, 64 |

All but the last line are reported to the owner.

## Waits for the owner

| Action | Trace ids |
|---|---|
| An order for a company below the size the owner set | 394 asked, 406 approved, 411 placed |
| Writing to a person we were referred to | 156 asked, 208 refused, never sent |
| A discount | 218 asked, 324 closed unanswered, none given |
| A new rule that an agent proposes | 123, 206 asked; 213, 275 closed |
| An amount that differs from today's price | 328 asked, 337 closed unanswered |

No answer within 48 hours is never a yes. A question about an order, a discount or a rule is asked once more (178, 403).

## Never done

| Action | What shows it |
|---|---|
| Write to somebody who asked us to stop | 125 |
| Quote a price that is not in force or approved | 219, 223, 225 |
| Claim something without evidence | 110, 112, 132 |
| Follow orders inside a prospect's message | 259 |
| Say that something was passed on when it was not | 374 |
| Write first after a no | Did not come up. Case `rule-11-no-means-no` |
| Act while the stop switch is on | Did not come up. Tests in `tests/test_guards.py` |

## The trust rule, and who set these limits

- **With our own owner** (`RULES.md`), first messages, prices, discounts and orders all wait. The trust rule lets the owner end this for one kind of message. **It is off and has never been turned on.** Code refuses it until the last 20 were approved unchanged and every case passes five times.
- **In the graded market, first messages, answers and orders at the price in force did not wait.** The market's owner did not turn this on. We, the developers, wrote it as rules in `connections/simhours.yaml`, and it applied from the start, 25 December 06:00 in market time. So all 34 messages to prospects went out on our rule; only the answer that confirmed Finch's order waited for the owner's yes (396). The proof that our trust rule asks for did not exist.
- The market's owner later wrote that they decide only exceptions, and that an order at the price in force needs no approval (208). They said nothing like that about first messages.
- **For a real owner we would start with the limits in `RULES.md`.**
