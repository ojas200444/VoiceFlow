-- =============================================================================
-- VoiceFlow · Supabase schema
-- Paste this whole file into Supabase → SQL Editor → Run. Safe to re-run.
-- =============================================================================

create extension if not exists pgcrypto;

-- -----------------------------------------------------------------------------
-- 1. Quick voice dictations
-- -----------------------------------------------------------------------------
create table if not exists dictations (
    id                 uuid primary key default gen_random_uuid(),
    created_at         timestamptz not null default now(),
    raw_transcript     text,
    cleaned_text       text not null,
    app_context        varchar(120),          -- e.g. 'WhatsApp', 'Outlook', 'Chrome'
    window_title       text,
    formatting_profile varchar(50),           -- 'messaging' | 'formal_email' | 'technical' | 'general'
    source             varchar(20) default 'desktop',  -- 'desktop' | 'web'
    duration_seconds   numeric(7,2),
    tags               text[] default '{}',
    word_count integer generated always as (
        coalesce(array_length(regexp_split_to_array(nullif(trim(cleaned_text), ''), '\s+'), 1), 0)
    ) stored,
    fts tsvector generated always as (
        to_tsvector('english', coalesce(cleaned_text, '') || ' ' || coalesce(app_context, ''))
    ) stored
);

-- -----------------------------------------------------------------------------
-- 2. Meetings, transcripts & MOMs
-- -----------------------------------------------------------------------------
create table if not exists meetings (
    id                  uuid primary key default gen_random_uuid(),
    created_at          timestamptz not null default now(),
    title               varchar(255) not null,
    attendees           text[] default '{}',
    template_used       varchar(80) default 'standard_mom',
    duration_seconds    integer,
    bookmarks           jsonb default '[]'::jsonb,   -- [{ "t": seconds, "note": "..." }]
    diarized_transcript text,
    mom_markdown        text,
    mom_data            jsonb,                        -- structured MOM (summary, decisions, ...)
    action_items        jsonb default '[]'::jsonb,   -- [{ "item", "owner", "timeline", "done" }]
    tags                text[] default '{}',
    audio_path          text,                         -- only set when you chose "keep recording"
    status              varchar(30) default 'completed', -- recording | processing | completed | failed
    error               text,
    fts tsvector generated always as (
        to_tsvector('english',
            coalesce(title, '') || ' ' || coalesce(diarized_transcript, '') || ' ' || coalesce(mom_markdown, ''))
    ) stored
);

-- -----------------------------------------------------------------------------
-- 3. Custom dictionary
-- -----------------------------------------------------------------------------
create table if not exists custom_dictionary (
    id             uuid primary key default gen_random_uuid(),
    term           varchar(150) unique not null,
    phonetic_hints text[] default '{}',   -- common misrecognitions that should map to 'term'
    category       varchar(50),           -- 'client' | 'product' | 'person' | 'acronym' | 'other'
    notes          text,
    created_at     timestamptz not null default now()
);

-- -----------------------------------------------------------------------------
-- 4. MOM templates (editable from the dashboard)
-- -----------------------------------------------------------------------------
create table if not exists mom_templates (
    slug         varchar(80) primary key,
    name         varchar(120) not null,
    instructions text not null,
    extra_sections text[] default '{}',   -- additional headings this template should add
    created_at   timestamptz not null default now()
);

-- -----------------------------------------------------------------------------
-- 5. App → formatting-profile rules (editable from Settings)
-- -----------------------------------------------------------------------------
create table if not exists app_profiles (
    id         uuid primary key default gen_random_uuid(),
    match      varchar(120) not null,     -- case-insensitive text found in the app name or window title
    profile    varchar(50) not null,      -- messaging | formal_email | technical | general
    priority   integer not null default 100,
    created_at timestamptz not null default now()
);

-- -----------------------------------------------------------------------------
-- Indexes
-- -----------------------------------------------------------------------------
create index if not exists idx_dictations_created_at on dictations (created_at desc);
create index if not exists idx_meetings_created_at   on meetings (created_at desc);
create index if not exists idx_dictations_fts        on dictations using gin (fts);
create index if not exists idx_meetings_fts          on meetings   using gin (fts);

-- -----------------------------------------------------------------------------
-- Security: lock every table. Only the backend (service-role key) can read/write.
-- The browser never talks to these tables directly.
-- -----------------------------------------------------------------------------
alter table dictations        enable row level security;
alter table meetings          enable row level security;
alter table custom_dictionary enable row level security;
alter table mom_templates     enable row level security;
alter table app_profiles      enable row level security;

-- Newer Supabase projects don't grant API roles access to tables created in SQL.
-- Give the backend's service_role key full access (anon/authenticated get nothing).
grant usage on schema public to service_role;
grant all privileges on all tables    in schema public to service_role;
grant all privileges on all sequences in schema public to service_role;
alter default privileges in schema public grant all on tables    to service_role;
alter default privileges in schema public grant all on sequences to service_role;

-- -----------------------------------------------------------------------------
-- Seed data
-- -----------------------------------------------------------------------------
insert into mom_templates (slug, name, instructions, extra_sections) values
('standard_mom', 'Standard MOM',
 'Balanced minutes for any meeting. Be concise and factual. Capture every concrete commitment as an action item.',
 '{}'),
('client_discovery', 'Client Discovery Call',
 'This is a sales / discovery call with a prospective client. Focus on the client''s problems, goals, budget signals, timeline, decision makers and any objections. Action items should include next steps to move the deal forward.',
 '{"Client Pain Points","Budget & Timeline Signals","Objections Raised"}'),
('internal_sync', 'Internal Team Sync',
 'Internal team meeting. Focus on status updates per person, blockers, and who owns what by when. Keep the summary short.',
 '{"Blockers"}'),
('vendor_negotiation', 'Vendor Negotiation',
 'Negotiation with a vendor or supplier. Capture prices, quantities, terms, concessions offered by each side, and open points still to be agreed.',
 '{"Commercial Terms Discussed","Open Points"}')
on conflict do nothing;

insert into app_profiles (match, profile, priority)
select * from (values
    ('whatsapp',        'messaging',    10),
    ('slack',           'messaging',    10),
    ('teams',           'messaging',    20),
    ('telegram',        'messaging',    10),
    ('messages',        'messaging',    30),
    ('outlook',         'formal_email', 10),
    ('gmail',           'formal_email', 10),
    ('mail',            'formal_email', 40),
    ('linkedin',        'formal_email', 30),
    ('code',            'technical',    10),
    ('cursor',          'technical',    10),
    ('terminal',        'technical',    10),
    ('iterm',           'technical',    10),
    ('chatgpt',         'technical',    20),
    ('claude',          'technical',    20),
    ('gemini',          'technical',    20)
) as v(match, profile, priority)
where not exists (select 1 from app_profiles);

-- -----------------------------------------------------------------------------
-- Optional: bucket for recordings you explicitly choose to keep
-- -----------------------------------------------------------------------------
insert into storage.buckets (id, name, public)
values ('recordings', 'recordings', false)
on conflict (id) do nothing;

-- =============================================================================
-- Friends (the same as friends.sql)
-- =============================================================================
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
