-- Paper-only research MVP. Provision owner separately; never commit private project values.
create table public.lab_owners (email text primary key check (email=lower(email)));
alter table public.lab_owners enable row level security;
revoke all on public.lab_owners from anon, authenticated;
grant select on public.lab_owners to authenticated;
create policy owner_read on public.lab_owners for select to authenticated using (email=lower(coalesce((select auth.jwt())->>'email','')));
create table public.experiment_runs (
 id uuid primary key default gen_random_uuid(), owner_id uuid not null references auth.users(id),
 created_at timestamptz not null default now(), config jsonb not null, result jsonb not null,
 mode text not null check (mode in ('historical','live')), symbol text not null check (symbol in ('BTCUSDT','ETHUSDT')),
 status text not null default 'complete' check(status in ('complete','failed')),
 check (octet_length(config::text)<16000), check (octet_length(result::text)<1000000)
);
create index runs_owner_created on public.experiment_runs(owner_id,created_at desc);
alter table public.experiment_runs enable row level security;
revoke all on public.experiment_runs from anon,authenticated;
grant select,insert on public.experiment_runs to authenticated;
create policy runs_read on public.experiment_runs for select to authenticated using (owner_id=(select auth.uid()) and exists(select 1 from public.lab_owners));
create policy runs_insert on public.experiment_runs for insert to authenticated with check (owner_id=(select auth.uid()) and exists(select 1 from public.lab_owners));
create table public.ai_request_reservations (
 owner_id uuid not null references auth.users(id), day date not null, slot smallint not null check(slot between 1 and 50),
 created_at timestamptz not null default now(), primary key(owner_id, day, slot), check (day=(created_at at time zone 'UTC')::date)
);
alter table public.ai_request_reservations enable row level security;
revoke all on public.ai_request_reservations from anon,authenticated;
grant select,insert on public.ai_request_reservations to authenticated;
create policy reservation_read on public.ai_request_reservations for select to authenticated using(owner_id=(select auth.uid()) and exists(select 1 from public.lab_owners));
create policy reservation_insert on public.ai_request_reservations for insert to authenticated with check(owner_id=(select auth.uid()) and exists(select 1 from public.lab_owners) and day=(now() at time zone 'UTC')::date);
