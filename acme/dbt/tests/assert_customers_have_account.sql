-- Every billing customer belongs to an account that the CRM sent.
select customer.id, customer.crm_account_id
from {{ ref('stg_customers') }} as customer
left join {{ ref('stg_accounts') }} as account on account.id = customer.crm_account_id
where account.id is null
