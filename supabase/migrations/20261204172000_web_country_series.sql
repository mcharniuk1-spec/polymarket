create or replace view research_ops.web_country_series
with (security_barrier = true) as
select source, kind, key, observed_at,
    jsonb_strip_nulls(jsonb_build_object(
        'country', data->'country',
        'country_name', data->'country_name',
        'indicator_id', data->'indicator_id',
        'series_key', data->'series_key',
        'name', data->'name',
        'region', data->'region',
        'income_group', data->'income_group',
        'value', data->'value',
        'url', data->'url',
        'frequency', data->'frequency',
        'period', data->'period',
        'vintage', data->'vintage',
        'unit', data->'unit',
        'time_basis', data->'time_basis',
        'publisher', data->'publisher',
        'outside_requested_window', data->'outside_requested_window'
    )) as data,
    first_seen_at, last_seen_at
from quant_research.observations
where kind = 'series'
    and source in ('world-bank-country', 'nbu-policy-rate', 'nbu-bank-rates', 'bis-policy-rates', 'world-bank');

revoke all on research_ops.web_country_series from public;
