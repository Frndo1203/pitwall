-- An invoice is in fct_invoices once.
select id, count(*) as copies from {{ ref('fct_invoices') }} group by id having count(*) > 1
