# Learning log

One section per phase: concepts, decisions and trade-offs, what failed, and the numbers.

## Design (2026-10-25)

### Held-out sets and the first hypothesis

I'll be tuning prompts, rules and tools while looking at incidents, so the incidents I look at stop being a fair test. That is why there is a held-out set I don't look at while iterating, split two ways:

- Variation: same fault template, new parameters (another column, table, day or seed).
- Composition: known pieces combined into a cascade the agent never saw.

Splitting by template matters here because two seeds of the same template are almost the same incident, so a random split would leak dev into test.

First hypothesis: rules and single-call prompts will hold on variation and drop on composition. Example rule, "if `not_null` fails and the source schema changed in the last 24h, it's schema drift". It still works when the renamed column is a different one, because it keys on the type of evidence. It misses rename, then rows going to the DLQ, then the billing vs CRM reconciliation test failing, because no `not_null` ever fires. The rule encoded one symptom path, not the cause.

An agent that actually investigates, following lineage back to the DLQ, should drop less on composition. If it doesn't, the agent isn't adding value over the rules, and Phases 1 and 2 are built to measure exactly that.

## Phase 1, first paid run (2027-01-02)

One training incident (`amount` starts to arrive as text), given to the single agent twice, once per model. Same
prompt, tools, limits and evidence. The bundle hash is the same in both.

| | Haiku 5.5 | Sonnet 5.6 |
|---|---|---|
| L1 diagnosed, L2 right action, L3 resolved | yes, yes, yes | yes, yes, yes |
| Gate | green | green |
| Cost | US$ 0.0079 | US$ 0.0858 |
| Time of the turn | 39 s | 25 s |
| Calls to the model | 9 | 5 |
| Tool calls | 21 | 21 |

What this says: the whole path works with a real model, and the cost is far under the cap. Our ledger and a second
calculation from the usage of each call agree to the last digit. The Console agrees too: US$ 99.90 left of a
credit of US$ 100.

What it does not say:

- One run per model is an example, not a rate. It does not show which model is better.
- This is the easiest fault of the catalog, and the prompt fits it well. It explains the dead-letter queue, says that new
  code does not repair old data, and warns against inventing a value. The success may come from the prompt and not from
  the model. The other faults, in Phase 3, will tell.

Two details. Haiku first cited a code file as evidence, was told that it is not one of the evidence files, and
corrected its answer. And its patch writes the converted row to the queue when another field is broken, while Sonnet's keeps the
row as the source sent it. Both pass the gate, which does not look at that.

**The prompt changed after this run**, before block 9. The facts about the pipeline moved to one file that every agent
gets, so that the team and the single agent know the same. Two things are new: what the three repair actions do is now
with those facts, and a day that only comes when its task runs again is no backfill. Quotes have a limit of 300
characters. So the two runs above do not compare directly with later ones.

## Phase 1, block 9: is the small model enough? (2027-01-02)

Only the first diagnosis of the investigator, 5 times on each of the 3 training incidents. The rule was written before
the runs: fewer than 13 of 15 right, or one answer that is confidently wrong, means that Haiku is not enough. Same code,
prompt and evidence for both models. No run was cut or repeated.

| | Haiku 5.5 | Sonnet 5.6 |
|---|---|---|
| Right (L1 and L2) | 10 of 15 | 15 of 15 |
| Named the right cause and layer (two refused answers of Haiku checked by reading) | 15 of 15 | 15 of 15 |
| Confidently wrong | 0 | 0 |
| First answer accepted | 0 of 15 | 15 of 15 |
| Cost of one turn | US$ 0.005 | US$ 0.077 |
| Time of one turn | 28 s | 23 s |

By the rule, Haiku is not enough with this prompt.

Why it missed 5:

- In all 15 runs its first answer cited a code file as evidence, and was refused. In 2 it cited another code file the
  second time, and the turn was over. The prompt never says that only the evidence files count, and the error names one
  problem at a time.
- In 3 it asked for the replay in words and left `data_backfill` out. One wrote "no backfill is needed beyond the
  replay". Our definition does not say that a replay is a backfill.

So Haiku reasons well enough here, and trips over what we left unsaid. Sonnet reads the same gaps the right way. Both
things are true: the prompt has two holes, and the small model needs them closed.

What this does not say: all three incidents are one fault, and the easiest one. If we now improve the prompt until
Haiku passes on these same 3, the number will look better than the model is. The held-out incidents stay unseen.

After this measurement the shared prompt changed: it now has the two missing definitions. The numbers above belong to
the old prompt. Why it changed, and the rule for measuring Haiku once more, are in DESIGN.md, "Does a team beat one
agent?".

