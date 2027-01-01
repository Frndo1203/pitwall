select
    ds,
    id,
    updated_at::timestamptz at time zone 'UTC' as updated_at,
    customer_id,
    amount,  -- cents
    currency,
    tax_amount  -- cents
from {{ source('raw', 'billing__invoices') }}
