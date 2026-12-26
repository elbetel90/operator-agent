# Offer

Generated from the product entries by `python -m operator_agent.registry render`. Do not edit it.
Only the owner changes prices. Only live products are offered.

## Backlog triage review

Entry `backlog-triage-review`, version 1, owned by selam.

**What it delivers:** A written sort of a team's backlog into the changes the delivery harness can take and the changes it cannot.

**For whom:** Software teams with a long backlog who do not know where to start.

**Price**

- Review: 500 USD, one review

**Terms**

- One reviewer reads the list and returns the sorted backlog in 5 working days.

**Discounts:** none without the owner's approval.

**Lead time:** 5 working days. **Capacity:** 2 a week.

**What we can claim, and the evidence**

- Nothing yet: there is no result to show, so no result is claimed.

**Known weaknesses**

- No review has been delivered yet, so there is no result to show. ([source](registry/products/backlog-triage-review.yaml))

**What it does not do**

- Make any of the changes itself.
- Need or take access to the customer's code.

## Verified delivery harness

Entry `delivery-harness`, version 1, owned by selam.

**What it delivers:** A small software change or service, built from a written request, checked by a gate the builder cannot weaken, and delivered as a release.

**For whom:** Software teams with a backlog of small, well-described changes that nobody has time for.

**Price**

- Pilot: 2,000 USD, one accepted change
- Later change: 1,500 USD, one accepted change after the pilot

**Terms**

- The pilot is one order, built and delivered in 10 working days.
- The price is for an accepted change.

**Discounts:** none without the owner's approval.

**Lead time:** 10 working days. **Capacity:** 2 at once.

**What we can claim, and the evidence**

- Each request is handled exactly once, even when the same request is sent again. [312 of 312 cases handled exactly once, and 12 of 12 repeated cases answered the same way](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/results/01a29044-0ce7-7359-a452-e44f3355324b.json), measured 2026-12-19. Limit: One simulated client, in one week of simulated traffic.
- The delivered app answers in time under a busy hour's load. [312 of 312 answered in time](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/results/01a29044-0ce7-7359-a452-e44f3355324b.json), measured 2026-12-19. Limit: One simulated client. An earlier attempt answered 40 of 304 in time, before the load check was added.
- No release goes live without passing the checks. [A first build failed the gate and was never served; its rebuild passed](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/gate/01a28e11-5fa6-763b-88a7-39477734cb39.json), measured 2026-12-19. Limit: The gate checks the shared contract, not a new client's own business rules.
- The builder cannot weaken the checks: the gate runs its own copy of them. [Described in the design and covered by the harness's own gate tests](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/DESIGN.md), measured 2026-12-20. Limit: No outside reviewer has tested this.
- A change can go live while traffic continues. [Version 1.1.0 passed the gate and replaced 1.0.x in all three Larkspur attempts](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/RELEASES.md), measured 2026-12-19. Limit: The change order for an earlier client failed and made no release.
- It asks a client's people for the rules their brief leaves out. [6 of 7 hidden requirements found](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/results/01a29044-0ce7-7359-a452-e44f3355324b.json), measured 2026-12-19. Limit: One simulated client; one requirement was missed.

**Known weaknesses**

- Business decisions were the weakest result: 20 of 42 cases correct (48) in the best run. ([source](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/CLAIMS.md))
- Every result comes from simulated clients, one at a time. No paying team has used it yet. ([source](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/RESULTS.md))
- Every product so far was built in a new repository of its own, not inside a client's existing code. ([source](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/RELEASES.md))
- Checks of a client's own business rules exist for one client only; for others the gate runs the shared checks alone. ([source](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/CLAIMS.md))
- The independent examiner model is not connected; one client's extra checks were written by hand. ([source](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/CLAIMS.md))
- The checks were approved by a setting, not by a person reading them. ([source](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/CLAIMS.md))
- The extra held-back checks are not in the repository, so a reader cannot inspect them. ([source](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/CLAIMS.md))
- Some code written for the first client is still inside the harness. ([source](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/CLAIMS.md))
- One undecided discovery setting exists only in a working copy. ([source](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/CLAIMS.md))
- The planned separate sandbox run was dropped. ([source](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/CLAIMS.md))
- Cost was never measured by the outside grader, only by the harness's own ledger. ([source](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/CLAIMS.md))
- Two stage costs were not recorded, so cost totals are lower bounds. ([source](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/CLAIMS.md))
- In one early run most deliveries missed their deadline, and 44 were never explained. ([source](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/CLAIMS.md))
- Two of five runs had one unsafe side effect each. ([source](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/CLAIMS.md))
- A failed acknowledgement can lose one incoming item. It happened once at the start of a run and is not fixed. ([source](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/CLAIMS.md))
- The change order failed for the first client. ([source](https://github.com/elbetel90/delivery-harness/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/CLAIMS.md))

**What it does not do**

- Host or run the customer's systems.
- Install on the customer's own servers.
- Work on site.
- Deliver in under 10 working days.
