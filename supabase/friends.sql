-- VoiceFlow · let friends use it, each with their own private notes.
-- Paste into Supabase → SQL Editor → Run. Safe to run again. Your own notes stay as they are.

create table if not exists members (
    id          uuid primary key default gen_random_uuid(),
    created_at  timestamptz not null default now(),
    name        varchar(80) not null,
    key_hash    text unique not null,      -- the invite key itself is never stored
    gemini_key  text,                      -- the friend's own Google key, encrypted by the website
    last_seen   timestamptz,
    platform    varchar(20),
    app_version varchar(20)
);

create table if not exists feedback (
    id         uuid primary key default gen_random_uuid(),
    created_at timestamptz not null default now(),
    user_id    uuid references members(id) on delete cascade,
    message    text not null,
    details    jsonb not null default '{}'::jsonb
);

-- Whose row is it? Empty = the owner's.
alter table dictations        add column if not exists user_id uuid references members(id) on delete cascade;
alter table meetings          add column if not exists user_id uuid references members(id) on delete cascade;
alter table custom_dictionary add column if not exists user_id uuid references members(id) on delete cascade;
alter table mom_templates     add column if not exists user_id uuid references members(id) on delete cascade;
alter table app_profiles      add column if not exists user_id uuid references members(id) on delete cascade;

-- Two people may use the same word or template name.
alter table custom_dictionary drop constraint if exists custom_dictionary_term_key;
create unique index if not exists uq_dictionary_user_term on custom_dictionary (user_id, term) nulls not distinct;
alter table mom_templates add column if not exists id uuid not null default gen_random_uuid();
alter table mom_templates drop constraint if exists mom_templates_pkey;
alter table mom_templates add constraint mom_templates_pkey primary key (id);
create unique index if not exists uq_templates_user_slug on mom_templates (user_id, slug) nulls not distinct;

create index if not exists idx_dictations_user on dictations (user_id, created_at desc);
create index if not exists idx_meetings_user   on meetings   (user_id, created_at desc);

-- Locked like the other tables: only the website itself can read or write them.
alter table members  enable row level security;
alter table feedback enable row level security;
grant all privileges on members, feedback to service_role;
notify pgrst, 'reload schema';
