-- Minimal production-shaped dependencies. Apply only to a disposable PG database,
-- apply schema_v420_crm_inbound_outbox.sql next, then run test_crm_inbound_outbox_pg.py.
CREATE TABLE notification_settings (user_id bigint primary key, leads boolean default true not null,
 quiet_enabled boolean default false not null, quiet_start smallint default 23 not null,
 quiet_end smallint default 8 not null, tz text default 'UTC' not null,
 digest_only boolean default false not null, digest_hour smallint default 9 not null,
 updated_at timestamptz default now() not null);
CREATE TABLE tg_accounts (id int primary key, owner_id bigint, is_active bool, acc_status text);
CREATE TABLE inbox_messages (id bigserial primary key, owner_id bigint, account_id bigint,
 peer_user_id bigint, msg_id bigint, text_enc text, UNIQUE(account_id,peer_user_id,msg_id));
