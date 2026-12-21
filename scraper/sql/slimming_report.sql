-- Read-only input for the Phase 4 slimming proposal.
\pset footer off

-- 1. Indexes on listings: size and how often they are used since the last stats reset.
select s.indexrelname as index,
       pg_size_pretty(pg_relation_size(s.indexrelid)) as size,
       s.idx_scan,
       i.indisunique as is_unique,
       pg_get_indexdef(s.indexrelid) as definition
from pg_stat_user_indexes s
join pg_index i on i.indexrelid = s.indexrelid
where s.relname = 'listings'
order by pg_relation_size(s.indexrelid) desc;

select stats_reset from pg_stat_database where datname = current_database();

-- 2. Average stored size per heavy column (5% block sample).
select round(avg(pg_column_size(facilities)))        as facilities_b,
       round(avg(pg_column_size(quality_flags)))     as quality_flags_b,
       round(avg(pg_column_size(technical_sheet)))   as technical_sheet_b,
       round(avg(pg_column_size(description)))       as description_b,
       round(avg(pg_column_size(location_path)))     as location_path_b,
       round(avg(pg_column_size(l.*)))               as whole_row_b,
       count(*)                                      as sampled_rows
from listings l tablesample system (5);

-- 3. facilities: how many distinct labels exist (lookup-table candidate).
select count(distinct f->>'name') as distinct_facility_names,
       round(avg(jsonb_array_length(facilities)), 1) as avg_per_listing
from listings l tablesample system (5),
     lateral jsonb_array_elements(case when jsonb_typeof(facilities) = 'array'
                                       then facilities else '[]'::jsonb end) f;

-- 4. quality_flags: key frequency (which keys matter, which are noise).
select k as key, count(*) as rows_with_key
from listings l tablesample system (5),
     lateral jsonb_object_keys(case when jsonb_typeof(quality_flags) = 'object'
                                    then quality_flags else '{}'::jsonb end) k
group by k order by 2 desc;

-- 5. technical_sheet: field frequency (what could become typed columns).
select t->>'field' as field, count(*) as rows_with_field
from listings l tablesample system (5),
     lateral jsonb_array_elements(case when jsonb_typeof(technical_sheet) = 'array'
                                       then technical_sheet else '[]'::jsonb end) t
group by 1 order by 2 desc limit 40;
