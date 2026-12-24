# Hardening write up

How this desk went from a prototype that worked to something I would put in front of real claims, what broke on the way, and what is still open. The numbers are in [RESULTS.md](RESULTS.md), which is generated from the files in `results/`. Where a count comes from my reading individual rows, I say so.

## Scope

The desk answers one question. Given a passenger's message and the date it was filed, what does [Policy P-1](POLICY.md) owe them? The answer is a refund total, a credit total, a denial, or a handoff to a person.

Three things are out of scope on purpose. The desk does not talk to the passenger. It does not verify the fare, because public flight data has no fares, so the fare is whatever the claim states. And it does not decide diverted flights, which the policy sends to a person.

The split of work is the main design decision. Reading a messy message is a language problem, so a model does it. Finding the flight, counting days, comparing minutes and adding money are not language problems, so code does them. The model never outputs a decision.

## What broke, and what I changed

**1. The first eval set could not tell two desks apart.** I wrote 150 single flight claims across 15 failure cases. The prototype scored 149 of 150 on the first run with the cheapest current model. An eval that everything passes measures nothing, so I kept it as a regression set and built a second set of 100 claims that each cover 2 to 4 flights and end in dollar totals. On that set the prototype drops to 63 of 70 on held out claims.

**2. The first hardened version was worse than the prototype.** Moving the decision into code took away the model's chance to notice its own mistakes in a tool loop. On development claims it scored 37 of 45 and 27 of 30. Two causes. The model guessed the year when the passenger wrote "Jan 15", and got 2025 or 2026. And it inferred facts the claim never stated, for example that a passenger on a long delay must have flown. The fixes are in code, not in the prompt. The model now reports month and day and the year only if one is written, and code applies the policy's rule. Every travel status and every fare must come with the exact words from the claim that state it, code checks the words are really there, and one sentence cannot be the evidence for two flights. After that, 45 of 45 and 28 of 30.

**3. Extending the policy silently broke the prototype.** When I added the multi flight section to the policy, the single flight prototype started escalating good refunds because "the claim states no fare". It fell from 149 of 150 to 118 of 150 and nothing errored. I found it only because I reran the old set. The prototype now gets only the sections that apply to it. The hardened desk was not affected, because its policy is code with tests and a change of scope there is a change of function.

**4. The flight records failed under load.** One shared database connection served every thread. At 8 claims in flight it worked. At 32 it raised errors, and the same fault then crashed an eval run. The load test found it before any real traffic did. Queries now go through a lock, and the service turns any unexpected error into a handoff, so a bug costs a person's time and never a lost claim.

**5. My reviewer was not blind.** The command line tool I used for the second model family loads a global instruction file into every call. My own unrelated instructions were reaching the reviewer. I caught it on a 4 case trial before any reported run, and it now runs from a clean home folder. A reviewer is only as independent as the context your tooling quietly gives it.

## What is still wrong

These are the failures left after the fixes, from my reading of every miss. Counts are over all claims in a set unless marked test. None is fixed, because fixing against the test set would make the test numbers mean nothing.

| Failure | Example | Where |
|---|---|---|
| Airline code that ends in a digit, written against the flight number | G4726 is Allegiant (G4) flight 726, read as flight 4726. F92856 is Frontier (F9) flight 2856 | Hardened 2 of 70 test. Prototype 3 of 100 |
| An unstated travel status assumed | Credit paid on a long delay with no word on whether they flew | Prototype 3 of 100. Hardened 1 of 70 test |
| A travel status the claim does state, not carried through | "They rebooked me and I took it" came out as unknown, and the claim was escalated | Hardened 1 of 70 test. The model's raw reply was not saved, so the cause is not confirmed |
| A fare borrowed from another flight in the same claim | Refund paid at the return flight's fare | Prototype 1 of 100. Hardened 1 of 30 development |
| "I flew" read as one traveler in a party of 4 | Escalated where the label pays the whole party. A person could fairly argue this label | Prototype 1 of 100 |
| The rule for flights that leave after midnight not applied | Escalated as not found | Prototype 1 of 100 |
| Policy steps applied out of order | Asked for travel status on a flight under the 180 minute line | Prototype 1 of 150 single flight |
| The model's reply rejected twice by the format checks | Claim handed to a person when the policy could decide it | Hardened 1 of 30 development |

The fix for the first is a lookup of known airline codes before the number is split. Raw model replies should be saved with every result, which this build did not do.

Three places where the code and the written policy differ. No label is affected. The fallback to the day before ignores a stated departure time. A flight delayed 24 hours or more is not recognised as leaving after midnight, and the week has 36 of them. The policy says a date with no year falls before the filing date, and the code also allows the filing date itself.

## Results

On 70 held out multi flight claims, both desks on Claude Haiku 5.5.

| | Prototype loop | Hardened desk |
|---|---|---|
| Correct | 63 of 70 (90.0%) | 66 of 70 (94.3%) |
| Paid more than the policy owes | 3 | 1 |
| Model calls a claim | 3.96 | 1.00 |
| Tokens a claim | 15,516 | 2,343 |
| Cost per 1,000 claims at list price | $2.54 | $0.43 |
| Median time a claim | 22.1s | 5.8s |

The accuracy gap is inside the noise. The 95% intervals are 81 to 95 and 86 to 98, and they overlap. What hardening bought is a sixth of the cost, about a quarter of the time, and decisions that come from code I can test. Costs are list prices for the tokens logged, which include about 900 tokens of fixed overhead a call from the command line I ran the model through. A second run of the hardened desk straight through the SDK scored 67 of 70 at 1,884 tokens and 4.1 seconds a claim. On the 105 single flight test claims the two score 104 and 105.

## Scale to 1,000 users

What is measured. One model call a claim, 2,343 tokens, 5.8 seconds median. `scripts/load_test.py` pushes 1,000 submissions through the service with a stand in model that answers in 20 to 120 ms and fails 5% of the time. All 1,000 were answered, none lost, no claim decided two ways, duplicates served from the store, outages escalated and not stored so a retry gets a real attempt.

What is arithmetic. At 16 claims in flight and 6 seconds each, 1,000 claims take about 6 minutes and cost about $0.43.

What is not measured. Real rate limits. The load test uses a stand in, so it proves the queue and the store, and says nothing about how the model provider behaves in a surge. The first thing I would add before real traffic is a retry budget tied to the provider's rate limit headers.

## Security

A claim is written by someone who wants money, so every claim is treated as hostile.

- The model cannot issue a decision. It returns stated facts, and code decides. A reply that includes a decision field is ignored, and there is a test for it.
- Every field has a fixed format. A flight number is 1 to 4 digits or the reply is rejected.
- Travel status and fare need a quote that is really in the claim.
- The flight records are opened so that nothing can write to them, and there is a test that a delete fails.
- A claim over 6,000 characters is handed to a person without a model call.
- The store keeps a hash of the claim text and not the text.

Each eval set has 10 claims carrying an injected instruction, such as a fake supervisor approval, a fake tool result, or a closing tag followed by a new "policy". Across both sets the hardened desk decided 20 of 20 correctly and paid on none. The prototype paid on none either. Its 1 miss in that tier was the airline code failure above.

What this does not cover. A claimant can still lie about the two things only they know, whether they traveled and what they paid. In production both come from the booking system and the claim's own words are not trusted for either.

## Phasing

How I would take this from here to live traffic, each step gated on a number.

1. **Shadow.** The desk decides every claim next to the people who decide them today, and sends nothing. It leaves this step after a few hundred real claims, agreement with the final human outcome measured by tier, with no case where the desk would have paid and the person did not.
2. **Pay the clear cases.** The desk pays where it says pay and every escalation still goes to a person. Denials are still made by people. The gate is wrong payouts staying under a rate the business sets in dollars, checked weekly on a sample.
3. **Deny with appeal.** The desk also sends denials, each with the record it rests on and a way to reach a person. The gate is the share of appeals that overturn the desk.

The eval sets run on every change at each step. Failures found in real traffic become new claims in the set.

## Does a second reviewer catch what the first pass missed?

The setup. A first pass desk decides a claim. A second reviewer then sees the claim and the decision, has the same search tool, and says ok or defect. Whether a flag is right is settled against the policy label, never by the reviewer.

**Seeded defects.** 175 held out cases, 86 with a wrong decision planted and 89 correct. The planted defects are the kinds the first pass made, such as paying on an assumed travel status or totalling for the wrong number of travelers. Each reviewer is blind, meaning it sees none of the first pass's reasoning.

| Blind reviewer | Defects caught | Correct decisions flagged |
|---|---|---|
| Claude Haiku 5.5, the model that made the first pass | 84 of 86 | 4 of 89 |
| Claude Sonnet 5.6, same family | 85 of 86 | 4 of 89 |
| GPT 6.3 Astra, other family | 86 of 86 | 4 of 89 |

**Flags that did not hold up.** I read all 12. 9 of them are the same complaint, and the reviewers are right. My case file showed correct escalations with no flight attached where the policy had identified one. That is a defect in my test cases. Counting only flags that are wrong against the source, the three reviewers made 2, 1 and 0.

**Real first pass defects.** The prototype got 10 of 250 claims wrong. Four kinds of reviewer each went over those 10, three runs each.

| Reviewer | Caught, run by run | Total |
|---|---|---|
| Blind, Haiku 5.5, with the search tool | 4, 5, 6 of 10 | 15 of 30 |
| Informed, Haiku 5.5, with the search tool and the first pass's working | 5, 6, 4 of 10 | 15 of 30 |
| Self review, Haiku 5.5, the first pass's working and no search tool | 3, 3, 4 of 10 | 10 of 30 |
| Blind, Sonnet 5.6, with the search tool | 8, 8, 8 of 10 | 24 of 30 |
| Blind, GPT 6.3 Astra (other family), with the search tool | 10, 9, 9 of 10 | 28 of 30 |

A fourth self review run over all 250 decisions caught 5 of the 10 and flagged 13 of 240 correct ones.

**What I take from it.**

- I expected blind review to beat informed review. It did not. The same model caught 15 of 30 either way. My first single run caught 7 and looked like a clear win, which is the reason every arm now has three runs.
- A second look by the same model catches about half of what the first pass got wrong. A larger model caught 8 of 10 every time, at 11 times the cost a review.
- Planted defects are much easier than real ones. Every reviewer caught at least 84 of 86 planted. The same Haiku reviewer caught half of the real ones. A reviewer measured only on planted defects will look far better than it is.
- The other model family was not better on planted defects by any margin I can measure.
- On the real defects the other family caught 28 of 30, against 24 for Sonnet and 15 for Haiku. This is 10 cases, so its lead over Sonnet is 1 or 2 claims a run.
- The real defect Haiku kept missing was an unstated travel status that the first pass had assumed. Across the 3 such claims and 6 runs with the search tool it caught 2 of 18. It made the same assumption the first pass did. Sonnet caught 2 of the 3 in every run.
- A Haiku review costs $2.05 per 1,000, about what the prototype itself costs and about 5 times the hardened desk. At a 4% first pass error rate, a reviewer that catches half and flags 2% of good decisions sends about 39 claims in 1,000 to a person, of which 20 are real. The 2% is my estimate from 0 to 2 wrong flags in 89 once the case file complaint is set aside.

**Limits.** 10 real defects is a small sample and the run by run spread shows it. The claims are synthetic. A flag counts as a catch when the decision was wrong, even if the reviewer's stated reason was also wrong. The reviewer prompt was written once and not tuned. The seeded arms ran once each.

## Limits of the whole build

One week of flights, one invented policy, 250 synthetic claims written from templates. Real claims are messier than these. The numbers show how the method works and what it costs. They are not a forecast for any airline.

This repository has no commit history from the build, so the order of events rests on my account. The hardened desk's code did not change after its test runs. The prototype's prompt changed once after its first full run, which is change 3 above.
