-- Every invoice received from billing must be in fct_invoices, day by day.
with received as (
    select ds, received from {{ source('raw', '_received') }}
    where source = 'billing' and entity = 'invoices'
),

in_table as (
    select ds, count(*) as invoices from {{ ref('fct_invoices') }} group by ds
)

select
    ds,
    coalesce(received, 0) as received,
    coalesce(invoices, 0) as in_fct_invoices
from received
full outer join in_table using (ds)
where coalesce(received, 0) <> coalesce(invoices, 0)
