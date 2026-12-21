-- Read-only size/bloat report. Used by .github/workflows/db-maintenance.yml.
\pset footer off
select pg_size_pretty(pg_database_size(current_database())) as database,
       pg_size_pretty(pg_total_relation_size('listings'))  as listings_total,
       pg_size_pretty(pg_relation_size('listings'))        as listings_heap,
       pg_size_pretty(pg_indexes_size('listings'))         as listings_indexes,
       pg_size_pretty(pg_total_relation_size('listings') - pg_relation_size('listings')
                      - pg_indexes_size('listings'))       as listings_toast_etc;

select relname, n_live_tup, n_dead_tup, n_tup_upd, n_tup_hot_upd,
       last_autovacuum, last_vacuum
from pg_stat_user_tables
order by pg_total_relation_size(relid) desc
limit 8;
