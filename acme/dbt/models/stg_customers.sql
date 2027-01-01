select
    ds,
    id,
    updated_at::timestamptz at time zone 'UTC' as updated_at,
    company_name,
    crm_account_id
from {{ source('raw', 'billing__customers') }}
