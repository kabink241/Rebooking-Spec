-- Agent page tables. Run once in the Supabase SQL editor AFTER setup.sql (safe to re-run).
--
-- booking_opens: when an agent FIRST opened a booking. The open-to-confirm clock starts here and is never restarted.
-- rebooking_confirmations: the agent's decision. One row per booking; a booking with a row has left the waiting list.
-- Nothing here books a flight. Confirming records the agent's decision; the booking is made in Southwest's own systems.

create table if not exists public.booking_opens (
    booking_id  text primary key references public.cancelled_bookings (booking_id) on delete cascade,
    agent_name  text not null default 'agent',
    opened_at   timestamptz not null default now()
);

create table if not exists public.rebooking_confirmations (
    id                      uuid primary key default gen_random_uuid(),
    booking_id              text not null unique references public.cancelled_bookings (booking_id) on delete cascade,
    suggestion_id           uuid not null references public.rebooking_suggestions (id),
    agent_name              text not null default 'agent',
    flights                 jsonb not null,
    split                   boolean not null default false,
    groups                  jsonb not null,
    acknowledgements        jsonb not null default '{}'::jsonb,
    opened_at               timestamptz not null,
    confirmed_at            timestamptz not null default now(),
    seconds_open_to_confirm numeric(10, 1) not null check (seconds_open_to_confirm >= 0),
    -- A split must carry both acknowledgements: the customer agreed, and whoever flies alone is an adult.
    check (not split or (acknowledgements ->> 'customer_agreed_to_split' = 'true' and acknowledgements ->> 'lone_traveller_is_adult' = 'true'))
);
create index if not exists rebooking_confirmations_confirmed_at_idx on public.rebooking_confirmations (confirmed_at);

-- Row level security on, no policies: only the service role (the API, server side) can read or write.
alter table public.booking_opens            enable row level security;
alter table public.rebooking_confirmations  enable row level security;
