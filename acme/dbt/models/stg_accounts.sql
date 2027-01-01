select
    ds,
    id,
    updated_at::timestamptz at time zone 'UTC' as updated_at,
    industry
from {{ source('raw', 'crm__accounts') }}
