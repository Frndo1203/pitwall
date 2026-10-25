# Public evidence: data pipeline failures (research 2026-10-24)

## Repeated faults across sources
1. Partial/silent data loss (green run, wrong data) - Uber D3, Airbyte Zendesk pagination, dbt Cloud write-up, practitioner posts. Uber: partial-data incidents 5x slower to detect.
2. Schema/type change at source - Foidl et al. 2024 (wrong types = 33% of data issues), Fivetran Xero, Uber fare logging.
3. Duplicates from retry/backfill/append - luminousmen, newstack (47x load), dbt append strategy.
4. Late/stale data - Uber, Fullstory, dbt Cloud, dbt incremental max(ts) filter.
5. API pagination changes/bugs - Fivetran Ramp, Xero, WorkRamp; Airbyte Zendesk.
6. Auth/credential expiry - Fivetran Airtable OAuth, BigQuery accessDenied.
7. Timezone/timestamp shift - Sigma Computing.
8. Resource exhaustion - Airflow OOM (Negsignal.SIGKILL / -9), zombies, sensor slot deadlock, BigQuery quota/rate limit.
9. Config/environment error - Yasmin et al. 2024 (top Airflow root cause).

## Cross-layer cascades
- Ingestion drops a page -> all tasks green -> volume drop / wrong dashboard -> stakeholder finds it.
- Retry/append backfill duplicates -> dbt unique test fails / inflated revenue.
- Upstream logging change -> field missing -> metric drift weeks later (Uber: 45 days).
- Pagination change -> loud error or silent loss -> backfill.
- Source outage -> tokens invalidated -> auth fails after recovery -> stale downstream.
- Refactor shifts timestamps -> dashboards off by UTC offset / dedup misfires.
- Stage stops emitting completion signal -> buffered data -> late arrival downstream.
- Late row missed by max(ts) incremental filter -> permanently missing.
- Worker OOM -> zombie -> retry duplicates partial write -> downstream test fails.

## Key sources
- Uber D3: https://www.uber.com/blog/d3-an-automated-system-to-detect-data-drifts/
- Uber DQ: https://www.uber.com/blog/operational-excellence-data-quality/
- Wix AirBot (closest prior art): https://www.wix.engineering/post/when-ai-becomes-your-on-call-teammate-inside-wix-s-airbot-that-saves-675-engineering-hours-a-month
- Foidl et al., Data Pipeline Quality: https://arxiv.org/abs/2309.07067
- Yasmin et al., Airflow challenges: https://arxiv.org/abs/2406.00180
- Monte Carlo 2023 survey (vendor, n=200): https://www.businesswire.com/news/home/20230502005377/en/5435996/Data-Downtime-Nearly-Doubled-Year-Over-Year-Monte-Carlo-Survey-Says
- BigQuery error reference: https://docs.cloud.google.com/bigquery/docs/error-messages
- Composer troubleshooting (zombies/OOM): https://cloud.google.com/composer/docs/composer-3/troubleshooting-dags
- dbt incremental: https://www.getdbt.com/dbt-learn/lessons/incremental/
- OpenRCA: https://iclr.cc/virtual/2025/poster/32093
- RCAEval: https://arxiv.org/abs/2412.17015
- ITBench: https://github.com/itbench-hub/ITBench
- Why agents fail at cloud RCA: https://arxiv.org/abs/2602.09937
- Traversal critique of OpenRCA (evidence must be observable): https://www.traversal.com/blog/openrca-isnt-root-cause-analysis-why-that-matters

## Gaps
- No public benchmark for data-pipeline RCA (dbt/Airflow/warehouse) found.
- Unverified: Gartner $12.9M methodology, dbt 2024 exact percentages, full Wix post.
