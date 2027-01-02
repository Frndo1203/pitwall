-- Every invoice belongs to a customer that billing sent.
select invoice.id, invoice.customer_id
from {{ ref('fct_invoices') }} as invoice
left join {{ ref('stg_customers') }} as customer on customer.id = invoice.customer_id
where customer.id is null
