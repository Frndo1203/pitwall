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
