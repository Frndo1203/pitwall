{{ config(materialized='incremental', unique_key='id') }}

select * from {{ ref('stg_invoices') }}
{% if is_incremental() %}
where updated_at > (select coalesce(max(updated_at), '-infinity') from {{ this }})
{% endif %}
