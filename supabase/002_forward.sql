-- Scheduler-only forward research. The public client has read-only access under owner RLS.
create extension if not exists pg_cron;
create extension if not exists pg_net with schema extensions;
create schema if not exists lab_internal;
revoke all on schema lab_internal from public, anon, authenticated;

create table public.forward_sessions (
 id uuid primary key default gen_random_uuid(),
 owner_id uuid not null references auth.users(id),
 started_at timestamptz not null default now(),
 ends_at timestamptz not null,
 status text not null default 'running' check(status in ('running','complete','stopped')),
 state jsonb not null default '{}',
 updated_at timestamptz not null default now(),
 ai_reserved integer not null default 0 check(ai_reserved between 0 and 336),
 last_ai_window bigint,
 check(ends_at > started_at and ends_at <= started_at+interval '7 days'),
 check(octet_length(state::text)<100000)
);
create unique index one_forward_session on public.forward_sessions(owner_id) where status='running';
create table public.forward_batches (
 id uuid primary key default gen_random_uuid(),
 session_id uuid not null references public.forward_sessions(id),
 scheduled_at timestamptz not null,
 request_id bigint,
 status text not null default 'pending' check(status in ('pending','complete','failed')),
 ai_reserved boolean not null default false,
 result jsonb,
 error text,
 unique(session_id,scheduled_at),
 check(result is null or octet_length(result::text)<150000)
);
alter table public.forward_sessions enable row level security;
alter table public.forward_batches enable row level security;
revoke all on public.forward_sessions,public.forward_batches from anon,authenticated;
grant select on public.forward_sessions,public.forward_batches to authenticated;
create policy forward_owner_read on public.forward_sessions for select to authenticated using(owner_id=(select auth.uid()) and exists(select 1 from public.lab_owners));
create policy batch_owner_read on public.forward_batches for select to authenticated using(exists(select 1 from public.forward_sessions s where s.id=session_id));
create index forward_batches_recent on public.forward_batches(session_id,scheduled_at desc);

create function lab_internal.forward_tick() returns void language plpgsql security invoker set search_path = '' as $$
declare
 s public.forward_sessions%rowtype;
 b public.forward_batches%rowtype;
 resp record;
 payload jsonb;
 secret text;
 ready boolean;
 ai_slot smallint;
 current_window bigint;
 minute_slot timestamptz := date_trunc('minute',now());
 utc_day date := (now() at time zone 'UTC')::date;
 deadline timestamptz;
begin
 if not pg_try_advisory_xact_lock(682451139) then return; end if;
 select * into s from public.forward_sessions where status='running' order by started_at limit 1 for update;
 if not found then
   perform cron.unschedule('ai-scalping-forward-seven-day') where exists(select 1 from cron.job where jobname='ai-scalping-forward-seven-day');
   return;
 end if;
 -- Reconcile the previous actual workload. Late or failed results never replay an AI slot.
 select * into b from public.forward_batches where session_id=s.id and status='pending' order by scheduled_at limit 1;
 if found then
   select status_code,content,timed_out into resp from net._http_response where id=b.request_id;
   if found then
     if resp.status_code=200 and not coalesce(resp.timed_out,false) then
       begin
         payload:=resp.content::jsonb;
         if payload->>'batch_id' is distinct from b.id::text or jsonb_typeof(payload->'state') is distinct from 'object' or jsonb_typeof(payload->'quotes') is distinct from 'array' then raise exception 'invalid checkpoint';end if;
         update public.forward_batches set status='complete',result=payload-'state' where id=b.id;
         update public.forward_sessions set state=payload->'state',updated_at=now() where id=s.id returning * into s;
       exception when others then
         update public.forward_batches set status='failed',error='invalid checkpoint' where id=b.id;
       end;
     else update public.forward_batches set status='failed',error=case when resp.timed_out then 'timeout' else 'HTTP '||coalesce(resp.status_code::text,'unknown') end where id=b.id;
     end if;
   elsif b.scheduled_at < now()-interval '2 minutes' then
     update public.forward_batches set status='failed',error='missing response' where id=b.id;
   else return;
   end if;
 end if;
 if now()>=s.ends_at then
   update public.forward_sessions set status='complete',updated_at=now() where id=s.id;
   perform cron.unschedule('ai-scalping-forward-seven-day') where exists(select 1 from cron.job where jobname='ai-scalping-forward-seven-day');
   return;
 end if;
 -- Stop before consuming the free project storage allocation.
 if pg_database_size(current_database()) > 350000000 then
   update public.forward_sessions set status='stopped',updated_at=now() where id=s.id;
   perform cron.unschedule('ai-scalping-forward-seven-day') where exists(select 1 from cron.job where jobname='ai-scalping-forward-seven-day');
   return;
 end if;
 if exists(select 1 from public.forward_batches where session_id=s.id and scheduled_at=minute_slot) then return; end if;
 select decrypted_secret into secret from vault.decrypted_secrets where name='scalping_forward_scheduler_secret';
 if secret is null then raise exception 'scheduler secret missing';end if;
 current_window:=floor(extract(epoch from now())/1800)::bigint;
 deadline:=least(s.ends_at,minute_slot+interval '57 seconds');
 if deadline<=now()+interval '5 seconds' then return; end if;
 ready:=false;
 -- Reserve one slot per 30-minute window, at most 48/day and 336 globally.
 if s.ai_reserved<336 and not coalesce((s.state->>'ai_blocked')::boolean,false)
 and s.state->'weights' is not null and s.state->'weights'<>'null'::jsonb
 and (s.last_ai_window is null or s.last_ai_window<current_window)
 and deadline>now()+interval '25 seconds' then
   select n into ai_slot from generate_series(1,50) n
   where not exists(select 1 from public.ai_request_reservations r where r.owner_id=s.owner_id and r.day=utc_day and r.slot=n) order by n limit 1;
   if ai_slot is not null and (select count(*) from public.forward_batches fb where fb.session_id=s.id and fb.ai_reserved and (fb.scheduled_at at time zone 'UTC')::date=utc_day)<48 then
     insert into public.ai_request_reservations(owner_id,day,slot) values(s.owner_id,utc_day,ai_slot) on conflict do nothing;
     if found then
       ready:=true;
       update public.forward_sessions set ai_reserved=ai_reserved+1,last_ai_window=current_window where id=s.id;
     end if;
   end if;
 end if;
 insert into public.forward_batches(session_id,scheduled_at,ai_reserved) values(s.id,minute_slot,ready) returning * into b;
 update public.forward_batches set request_id=net.http_post(
   url:='https://ai-scalping-research-lab-worker.onrender.com/forward-tick',
   headers:=jsonb_build_object('Content-Type','application/json','Authorization','Bearer '||secret),
   body:=jsonb_build_object('batch_id',b.id,'state',s.state,'allow_ai',ready,'deadline_ms',floor(extract(epoch from deadline)*1000)::bigint,'final',s.ends_at<=minute_slot+interval '1 minute'),
   timeout_milliseconds:=55000
 ) where id=b.id;
end;
$$;
revoke all on function lab_internal.forward_tick() from public,anon,authenticated;
