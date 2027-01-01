-- 접속 로그 원문을 내보내지 않는다. 한국 시간의 현재 시각대와 앞선 23개 시각대.
begin read only;
set local statement_timeout = '5s';
set local timezone = 'Asia/Seoul';
with logs as materialized (
    select logged_at, date_trunc('hour',logged_at) as bucket, login_id,
           log_type='로그인' and path='/login' and result='성공' as signed_in,
           log_type='로그인' and path='/login' and result='실패' as failed,
           log_type='로그인' and path='/logout' and result='성공' as signed_out,
           result='성공' and (log_type in ('조회','변경')
              or (log_type='로그인' and path='/login')) as activity
    from sys_access_log
    where logged_at >= date_trunc('hour', now()) - interval '23 hours' and logged_at <= now()
), ranked as (
    select screen_id, count(distinct login_id) as users, count(*) as hits,
           to_char(max(logged_at), 'MM-DD HH24:MI') as latest
    from sys_access_log
    where logged_at > now() - interval '24 hours' and logged_at <= now()
      and log_type = '조회' and result = '성공' and method = 'GET'
      and login_id is not null and screen_id ~ '^[A-Z]{2,5}-[0-9]{3}$'
    group by screen_id
    order by users desc, hits desc, screen_id limit 5
), hourly as (
    select t, count(distinct login_id) filter(where activity) as users,
           count(*) filter(where signed_in) as ok, count(*) filter(where failed) as fail
    from generate_series(date_trunc('hour', now()) - interval '23 hours',
                         date_trunc('hour', now()), interval '1 hour') t
    left join logs on bucket=t group by t
)
select json_build_object(
    'at', now(),
    'top', coalesce((select json_agg(ranked order by users desc, hits desc, screen_id) from ranked), '[]'),
    'active', count(distinct login_id) filter(where activity and logged_at > now()-interval '5 minutes'),
    'users', count(distinct login_id) filter(where activity and logged_at >= current_date),
    'ok', count(*) filter(where signed_in and logged_at >= current_date),
    'fail', count(*) filter(where failed and logged_at >= current_date),
    'logout', count(*) filter(where signed_out and logged_at >= current_date),
    'hours', (select json_agg(json_build_array(users,ok,fail) order by t) from hourly)
) from logs;
commit;
