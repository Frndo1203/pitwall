How the pipeline works:
- `extract` asks a source for one day, page by page, and checks each row against a contract. Rows that do not fit wait
  in a dead-letter queue (DLQ).
- `load` puts the day into the `raw` tables. dbt then builds `stg_*` and `fct_*`, and runs the checks.
- The task or check that failed is where the problem was noticed. It may have begun there, or earlier.
