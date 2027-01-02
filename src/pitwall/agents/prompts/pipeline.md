How the pipeline works:
- `extract` asks a source for one day, page by page, and checks each row against a contract. Rows that do not fit wait
  in a dead-letter queue (DLQ).
- `load` puts the day into the `raw` tables. dbt then builds `stg_*` and `fct_*`, and runs the checks.
- The task or check that failed is where the problem was noticed. It may have begun there, or earlier.
- Only the evidence files, saved when the task failed, count as evidence. A code file does not.
- `ds` is the day of data that a run works on.
- After a repair is accepted, the new code is in place, the repair actions run in order, and the tables of the day are
  built again. Nothing is asked from a source again unless an action does it. The actions are: `replay_dlq` checks the
  rows that wait in the queue for a day again and loads the ones that pass; `rebuild_day` asks the source for a day of
  one entity again and replaces it; `full_refresh` builds one dbt model from zero.
