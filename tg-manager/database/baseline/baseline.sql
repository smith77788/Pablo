--
-- PostgreSQL database dump
--

-- Dumped from database version 16.16 (Ubuntu 16.16-0ubuntu0.24.04.1)
-- Dumped by pg_dump version 16.16 (Ubuntu 16.16-0ubuntu0.24.04.1)

--
-- Name: _account_dropout_capture(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._account_dropout_capture() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF OLD.is_active IS TRUE AND NEW.is_active IS NOT TRUE THEN
        BEGIN
            INSERT INTO account_dropouts (account_id, owner_id, acc_status, status_reason)
            VALUES (NEW.id, NEW.owner_id, NEW.acc_status, NEW.status_reason)
            ON CONFLICT DO NOTHING;
        EXCEPTION WHEN OTHERS THEN
            -- Заявка на уведомление не может стоить деактивации: аккаунт
            -- выключают, потому что Telegram его уже не пускает.
            RAISE WARNING 'account dropout (account %) skipped: %', NEW.id, SQLERRM;
        END;
    END IF;
    RETURN NEW;
END;
$$;

--
-- Name: _advance_account_health_state_revision(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._advance_account_health_state_revision() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF (NEW.owner_id, NEW.tg_user_id, NEW.session_str, NEW.session_fp, NEW.api_id,
        NEW.is_active, NEW.acc_status, NEW.status_reason, NEW.status_checked_at,
        NEW.proxy_id, NEW.shield_paused_until, NEW.cooldown_until)
       IS DISTINCT FROM
       (OLD.owner_id, OLD.tg_user_id, OLD.session_str, OLD.session_fp, OLD.api_id,
        OLD.is_active, OLD.acc_status, OLD.status_reason, OLD.status_checked_at,
        OLD.proxy_id, OLD.shield_paused_until, OLD.cooldown_until) THEN
        NEW.health_state_revision := OLD.health_state_revision + 1;
    ELSE
        NEW.health_state_revision := OLD.health_state_revision;
    END IF;
    RETURN NEW;
END;
$$;

--
-- Name: _crm_stage_history_contact(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._crm_stage_history_contact() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    BEGIN
        IF TG_OP = 'UPDATE' AND NEW.contact_id IS DISTINCT FROM OLD.contact_id THEN
            UPDATE crm_stage_history SET deal_key = NEW.contact_id::text
             WHERE owner_id = NEW.owner_id AND deal_kind = 'contact'
               AND deal_key = OLD.contact_id::text;
        END IF;
        IF TG_OP = 'INSERT' OR NEW.stage IS DISTINCT FROM OLD.stage THEN
            INSERT INTO crm_stage_history
                (owner_id, deal_kind, deal_key, from_stage, to_stage, deal_value, currency)
            VALUES (NEW.owner_id, 'contact', NEW.contact_id::text,
                    CASE WHEN TG_OP = 'UPDATE' THEN COALESCE(OLD.stage, 'lead') END,
                    COALESCE(NEW.stage, 'lead'), NEW.deal_value, COALESCE(NEW.currency, 'USD'));
        END IF;
    EXCEPTION WHEN OTHERS THEN
        -- История не имеет права ронять смену стадии: стадия важнее отчёта.
        RAISE WARNING 'crm_stage_history (contact_crm %) skipped: %', NEW.id, SQLERRM;
    END;
    RETURN NEW;
END;
$$;

--
-- Name: _crm_stage_history_deal(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._crm_stage_history_deal() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF TG_OP = 'INSERT' OR NEW.stage IS DISTINCT FROM OLD.stage THEN
        BEGIN
            INSERT INTO crm_stage_history
                (owner_id, deal_kind, deal_key, from_stage, to_stage, deal_value, currency)
            VALUES (NEW.owner_id, 'deal', NEW.id::text,
                    CASE WHEN TG_OP = 'UPDATE' THEN COALESCE(OLD.stage, 'lead') END,
                    COALESCE(NEW.stage, 'lead'), NEW.value, NEW.currency);
        EXCEPTION WHEN OTHERS THEN
            RAISE WARNING 'crm_stage_history (crm_deals %) skipped: %', NEW.id, SQLERRM;
        END;
    END IF;
    RETURN NEW;
END;
$$;

--
-- Name: _guard_operation_dead_letter_receipt(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._guard_operation_dead_letter_receipt() RETURNS trigger
    LANGUAGE plpgsql
    AS $_$
DECLARE
    source_id INTEGER;
BEGIN
    FOR source_id IN
        SELECT DISTINCT canonical.id
        FROM (
            SELECT CASE WHEN v ~ '^[1-9][0-9]{0,9}$'
                        THEN CASE WHEN v::BIGINT <= 2147483647 THEN v::INTEGER END
                   END AS id
            FROM (VALUES (NEW.params->>'retry_of_op'), (NEW.params->>'cloned_from_op')) s(v)
        ) canonical
        WHERE canonical.id IS NOT NULL
        ORDER BY canonical.id
    LOOP
        -- A marker write is a NO KEY UPDATE: KEY SHARE would let it race.
        -- Lock an exact owned source before inspecting the marker; don't
        -- filter by marker in WHERE or the older version can race its creation.
        IF _lock_dead_letter_receipt_source(source_id, NEW.owner_id, NULL) IS TRUE THEN
            RAISE EXCEPTION USING ERRCODE='23514',
                CONSTRAINT='operation_queue_dead_letter_receipt_ready',
                MESSAGE='Operation receipt is pending; retry or copy not admitted';
        END IF;
    END LOOP;
    RETURN NEW;
END;
$_$;

--
-- Name: _immunity_capture_status(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._immunity_capture_status() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF NEW.acc_status IS DISTINCT FROM OLD.acc_status THEN
        INSERT INTO account_status_events
            (acc_id, owner_id, old_status, new_status, is_death, created_at)
        VALUES
            (NEW.id, NEW.owner_id, OLD.acc_status, NEW.acc_status,
             (NEW.acc_status IN ('banned','spamblock','deactivated','session_expired','frozen')),
             now());
    END IF;
    RETURN NEW;
END;
$$;

--
-- Name: _integration_emit_account_added(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._integration_emit_account_added() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    BEGIN
        IF EXISTS (SELECT 1 FROM webhook_endpoints
                   WHERE owner_id = NEW.owner_id AND is_active) THEN
            INSERT INTO integration_events (owner_id, event, payload)
            VALUES (NEW.owner_id, 'account.added', jsonb_build_object(
                'account_id', NEW.id,
                'phone', NEW.phone,
                'username', NEW.username,
                'status', COALESCE(NEW.acc_status, 'ok')));
        END IF;
    EXCEPTION WHEN OTHERS THEN
        RAISE WARNING 'integration event (account %) skipped: %', NEW.id, SQLERRM;
    END;
    RETURN NEW;
END;
$$;

--
-- Name: _integration_emit_account_status(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._integration_emit_account_status() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF NEW.acc_status IS DISTINCT FROM OLD.acc_status THEN
        BEGIN
            IF EXISTS (SELECT 1 FROM webhook_endpoints
                       WHERE owner_id = NEW.owner_id AND is_active) THEN
                INSERT INTO integration_events (owner_id, event, payload)
                VALUES (NEW.owner_id,
                    CASE WHEN NEW.acc_status IN ('banned', 'spamblock', 'deactivated',
                                                 'session_expired', 'frozen')
                         THEN 'account.lost' ELSE 'account.status_changed' END,
                    jsonb_build_object(
                        'account_id', NEW.id,
                        'phone', NEW.phone,
                        'username', NEW.username,
                        'old_status', OLD.acc_status,
                        'new_status', NEW.acc_status));
            END IF;
        EXCEPTION WHEN OTHERS THEN
            RAISE WARNING 'integration event (account %) skipped: %', NEW.id, SQLERRM;
        END;
    END IF;
    RETURN NEW;
END;
$$;

--
-- Name: _integration_emit_automation(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._integration_emit_automation() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF NEW.event_type <> 'webhook.received' THEN
        BEGIN
            IF EXISTS (SELECT 1 FROM webhook_endpoints
                       WHERE owner_id = NEW.owner_id AND is_active
                         AND (cardinality(events) = 0 OR NEW.event_type = ANY(events))) THEN
                INSERT INTO integration_events (owner_id, event, payload)
                VALUES (NEW.owner_id, NEW.event_type,
                        COALESCE(NEW.data, '{}'::jsonb)
                        || jsonb_strip_nulls(jsonb_build_object(
                               'bot_id', NEW.bot_id, 'chat_id', NEW.chat_id,
                               'automation_event_id', NEW.id)));
            END IF;
        EXCEPTION WHEN OTHERS THEN
            RAISE WARNING 'integration event (automation %) skipped: %', NEW.id, SQLERRM;
        END;
    END IF;
    RETURN NEW;
END;
$$;

--
-- Name: _integration_emit_deal(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._integration_emit_deal() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF TG_OP = 'INSERT'
       OR NEW.stage IS DISTINCT FROM OLD.stage
       OR NEW.value IS DISTINCT FROM OLD.value
       OR NEW.title IS DISTINCT FROM OLD.title THEN
        BEGIN
            IF EXISTS (SELECT 1 FROM webhook_endpoints
                       WHERE owner_id = NEW.owner_id AND is_active
                         AND (cardinality(events) = 0 OR 'deal.updated' = ANY(events))) THEN
                INSERT INTO integration_events (owner_id, event, payload)
                VALUES (NEW.owner_id, 'deal.updated', jsonb_strip_nulls(jsonb_build_object(
                    'deal_id', NEW.id,
                    'title', NEW.title,
                    'contact', NEW.contact,
                    'stage', NEW.stage,
                    'old_stage', CASE WHEN TG_OP = 'UPDATE' THEN OLD.stage END,
                    'value', NEW.value,
                    'created', TG_OP = 'INSERT')));
            END IF;
        EXCEPTION WHEN OTHERS THEN
            RAISE WARNING 'integration event (crm_deals %) skipped: %', NEW.id, SQLERRM;
        END;
    END IF;
    RETURN NEW;
END;
$$;

--
-- Name: _integration_emit_operation(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._integration_emit_operation() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF NEW.status IS DISTINCT FROM OLD.status
       AND NEW.status IN ('done', 'partial', 'failed', 'cancelled') THEN
        BEGIN
            IF EXISTS (SELECT 1 FROM webhook_endpoints
                       WHERE owner_id = NEW.owner_id AND is_active) THEN
                INSERT INTO integration_events (owner_id, event, payload)
                VALUES (NEW.owner_id, 'operation.' || NEW.status, jsonb_build_object(
                    'operation_id', NEW.id,
                    'op_type', NEW.op_type,
                    'status', NEW.status,
                    'total_items', NEW.total_items,
                    'done_items', NEW.done_items,
                    'error', NEW.error_msg,
                    'created_at', NEW.created_at,
                    'finished_at', COALESCE(NEW.finished_at, now())));
            END IF;
        EXCEPTION WHEN OTHERS THEN
            RAISE WARNING 'integration event (operation %) skipped: %', NEW.id, SQLERRM;
        END;
    END IF;
    RETURN NEW;
END;
$$;

--
-- Name: _integration_emit_pipeline(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._integration_emit_pipeline() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF TG_OP = 'INSERT'
       OR NEW.stage IS DISTINCT FROM OLD.stage
       OR NEW.deal_value IS DISTINCT FROM OLD.deal_value
       OR NEW.currency IS DISTINCT FROM OLD.currency THEN
        BEGIN
            IF EXISTS (SELECT 1 FROM webhook_endpoints
                       WHERE owner_id = NEW.owner_id AND is_active
                         AND (cardinality(events) = 0 OR 'pipeline.updated' = ANY(events))) THEN
                INSERT INTO integration_events (owner_id, event, payload)
                VALUES (NEW.owner_id, 'pipeline.updated', jsonb_strip_nulls(jsonb_build_object(
                    'contact_id', NEW.contact_id,
                    'stage', COALESCE(NEW.stage, 'lead'),
                    'old_stage', CASE WHEN TG_OP = 'UPDATE' THEN OLD.stage END,
                    'deal_value', NEW.deal_value,
                    'currency', COALESCE(NEW.currency, 'USD'),
                    'created', TG_OP = 'INSERT')));
            END IF;
        EXCEPTION WHEN OTHERS THEN
            RAISE WARNING 'integration event (contact_crm %) skipped: %', NEW.id, SQLERRM;
        END;
    END IF;
    RETURN NEW;
END;
$$;

--
-- Name: _integration_emit_restriction(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._integration_emit_restriction() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    BEGIN
        IF EXISTS (SELECT 1 FROM webhook_endpoints
                   WHERE owner_id = NEW.owner_id AND is_active) THEN
            INSERT INTO integration_events (owner_id, event, payload)
            VALUES (NEW.owner_id, 'account.restricted', jsonb_build_object(
                'account_id', NEW.account_id,
                'bot_id', NEW.bot_id,
                'kind', NEW.event_type,
                'severity', NEW.severity));
        END IF;
    EXCEPTION WHEN OTHERS THEN
        RAISE WARNING 'integration event (restriction %) skipped: %', NEW.id, SQLERRM;
    END;
    RETURN NEW;
END;
$$;

--
-- Name: _is_cancelled_queue_receipt(jsonb); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._is_cancelled_queue_receipt(receipt jsonb) RETURNS boolean
    LANGUAGE sql IMMUTABLE STRICT
    AS $_$
    SELECT COALESCE(
        jsonb_typeof(receipt) = 'object'
        AND receipt->>'status' = 'cancelled'
        AND jsonb_typeof(receipt->'ok') = 'number' AND receipt->>'ok' ~ '^[0-9]+$'
        AND jsonb_typeof(receipt->'failed') = 'number' AND receipt->>'failed' ~ '^[0-9]+$'
        AND jsonb_typeof(receipt->'total') = 'number' AND receipt->>'total' ~ '^[0-9]+$'
        AND jsonb_typeof(receipt->'summary') = 'string' AND receipt->>'summary' ~ '[^[:space:]]',
        FALSE
    )
$_$;

--
-- Name: _lock_dead_letter_receipt_source(integer, bigint, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._lock_dead_letter_receipt_source(source_id integer, source_owner bigint, source_type text) RETURNS boolean
    LANGUAGE plpgsql
    AS $$
DECLARE
    pending_receipt BOOLEAN;
BEGIN
    SELECT status='failed' AND dead_letter_receipt_due_at IS NOT NULL AND result IS NULL
      INTO pending_receipt
      FROM operation_queue
     WHERE id=source_id AND owner_id=source_owner
       AND (source_type IS NULL OR op_type=source_type)
       FOR SHARE NOWAIT;
    RETURN pending_receipt;
EXCEPTION WHEN lock_not_available THEN
    RAISE EXCEPTION USING ERRCODE='55P03',
        CONSTRAINT='operation_queue_dead_letter_source_busy',
        MESSAGE='Operation receipt source is temporarily busy; retry not admitted';
END;
$$;

--
-- Name: _stamp_cancelled_queue_receipt(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._stamp_cancelled_queue_receipt() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF NEW.status IS DISTINCT FROM 'cancelled'
       OR NEW.finished_at IS NULL
       OR _is_cancelled_queue_receipt(NEW.result) IS NOT TRUE THEN
        NEW.cancel_receipt_confirmed_at := NULL;
    ELSIF TG_OP = 'INSERT' THEN
        NEW.cancel_receipt_confirmed_at := clock_timestamp();
    ELSIF OLD.status = 'cancelled' AND OLD.finished_at IS NOT NULL
          AND _is_cancelled_queue_receipt(OLD.result) IS TRUE THEN
        -- Не приклеиваем отметку к историческим итогам и не двигаем
        -- уже известное время при идемпотентном повторе/уточнении результата.
        -- При исправлении самой отметки остановки пара времён более не подтверждена.
        NEW.cancel_receipt_confirmed_at := CASE
            WHEN NEW.finished_at = OLD.finished_at THEN OLD.cancel_receipt_confirmed_at
            ELSE NULL
        END;
    ELSIF OLD.result IS DISTINCT FROM NEW.result THEN
        NEW.cancel_receipt_confirmed_at := clock_timestamp();
    ELSE
        -- Простая смена статуса при оставшемся от старой попытки итоге.
        NEW.cancel_receipt_confirmed_at := NULL;
    END IF;
    RETURN NEW;
END;
$$;

--
-- Name: capture_resource_selection_invalidation(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.capture_resource_selection_invalidation() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    scope_key TEXT := resource_selection_audit_scope(NEW.action, NEW.target);
BEGIN
    IF scope_key IS NOT NULL THEN
        INSERT INTO resource_selection_invalidations (owner_id, scope, changed_at)
        VALUES (NEW.owner_id, scope_key, GREATEST(NEW.occurred_at, clock_timestamp()))
        ON CONFLICT (owner_id, scope) DO UPDATE
        SET changed_at = GREATEST(resource_selection_invalidations.changed_at, EXCLUDED.changed_at);
    END IF;
    RETURN NULL;
END;
$$;

--
-- Name: direct_invite_append_only(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.direct_invite_append_only() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    -- Удаление самого контракта забирает и его записи: родителя к этому моменту уже нет.
    IF TG_OP = 'DELETE' AND NOT EXISTS (
        SELECT 1 FROM direct_invite_contracts WHERE id = OLD.contract_id) THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'direct_invite_events: записи журнала не меняются и не удаляются';
END;
$$;

--
-- Name: instagram_protect_crm_activity(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.instagram_protect_crm_activity() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    RAISE EXCEPTION 'Instagram CRM activity is append-only';
END;
$$;

--
-- Name: instagram_record_crm_activity(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.instagram_record_crm_activity() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    previous JSONB;
    current_value JSONB := to_jsonb(NEW);
    changed JSONB := '{}'::jsonb;
    field_name TEXT;
BEGIN
    IF TG_OP = 'INSERT' THEN
        changed := jsonb_build_object('created',jsonb_build_object('before',NULL,'after',true));
    ELSE
        previous := to_jsonb(OLD);
        FOREACH field_name IN ARRAY ARRAY['stage','tags','note','opted_out','followup_at','priority','peer_name'] LOOP
            IF previous->field_name IS DISTINCT FROM current_value->field_name THEN
                changed := changed || jsonb_build_object(field_name,jsonb_build_object(
                    'before',previous->field_name,'after',current_value->field_name));
            END IF;
        END LOOP;
    END IF;
    IF changed <> '{}'::jsonb THEN
        INSERT INTO instagram_crm_activity(owner_id,thread_id,actor_id,changes)
        VALUES(NEW.owner_id,NEW.id,NEW.owner_id,changed);
    END IF;
    RETURN NEW;
END;
$$;

--
-- Name: resource_selection_audit_scope(text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.resource_selection_audit_scope(event_action text, event_target text) RETURNS text
    LANGUAGE sql IMMUTABLE STRICT
    AS $_$
    SELECT CASE
        WHEN event_action IN ('channel_restore', 'channel_reconnect')
             AND event_target ~ '^-?[0-9]{1,19}$'
            THEN 'channel:' || event_target
        WHEN event_action = 'restriction_cleanup_disable'
             AND event_target ~ '^(channel|group):-?[0-9]{1,19}$'
            THEN 'channel:' || split_part(event_target, ':', 2)
        WHEN event_action = 'restriction_cleanup_detach'
             AND event_target ~ '^channel:-?[0-9]{1,19} project:[0-9]{1,10}$'
            THEN split_part(event_target, ' ', 2) || ' ' || split_part(event_target, ' ', 1)
        WHEN event_action = 'project_node_detach'
             AND event_target ~ '^project:[0-9]{1,10} node:[0-9]{1,10} channel:-?[0-9]{1,19}$'
            THEN split_part(event_target, ' ', 1) || ' ' || split_part(event_target, ' ', 3)
    END
$_$;

--
-- Name: abuse_reports; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.abuse_reports (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    ref_id text NOT NULL,
    target text NOT NULL,
    category text NOT NULL,
    evidence jsonb DEFAULT '[]'::jsonb NOT NULL,
    context text DEFAULT ''::text NOT NULL,
    recipient text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'draft'::text NOT NULL,
    error text,
    sent_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    channel text DEFAULT 'email'::text NOT NULL,
    api_status text,
    user_confirmed_at timestamp with time zone,
    evidence_fingerprint text,
    op_id bigint
);

--
-- Name: abuse_reports_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.abuse_reports_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: abuse_reports_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.abuse_reports_id_seq OWNED BY public.abuse_reports.id;

--
-- Name: account_business_bot; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_business_bot (
    account_id integer NOT NULL,
    status text NOT NULL,
    reason text,
    can_reply boolean DEFAULT false NOT NULL,
    connection_id text,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    retry_at timestamp with time zone,
    scope text DEFAULT 'all'::text NOT NULL,
    rights jsonb,
    checked_at timestamp with time zone,
    alert text
);

--
-- Name: account_capabilities; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_capabilities (
    account_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    can_invite boolean DEFAULT true,
    can_dm boolean DEFAULT true,
    can_create_channel boolean DEFAULT true,
    can_create_bot boolean DEFAULT true,
    can_set_username boolean DEFAULT true,
    is_premium boolean DEFAULT false,
    has_2fa boolean DEFAULT false,
    daily_dm_limit integer DEFAULT 50,
    daily_invite_limit integer DEFAULT 200,
    last_discovery timestamp with time zone,
    restriction_flags text[],
    meta jsonb DEFAULT '{}'::jsonb
);

--
-- Name: account_daily_stats; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_daily_stats (
    account_id bigint NOT NULL,
    stat_date date DEFAULT CURRENT_DATE NOT NULL,
    actions_ok integer DEFAULT 0,
    actions_fail integer DEFAULT 0,
    flood_events integer DEFAULT 0,
    messages_sent integer DEFAULT 0,
    invites_ok integer DEFAULT 0,
    joins_ok integer DEFAULT 0
);

--
-- Name: account_dropouts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_dropouts (
    id bigint NOT NULL,
    account_id bigint NOT NULL,
    owner_id bigint,
    acc_status text,
    status_reason text,
    detected_at timestamp with time zone DEFAULT now() NOT NULL,
    notified_at timestamp with time zone
);

--
-- Name: account_dropouts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.account_dropouts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: account_dropouts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.account_dropouts_id_seq OWNED BY public.account_dropouts.id;

--
-- Name: account_flood_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_flood_log (
    id bigint NOT NULL,
    account_id bigint NOT NULL,
    operation text,
    flood_seconds integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    action_type text DEFAULT 'default'::text,
    consecutive_count integer DEFAULT 1,
    actual_wait integer,
    operation_id bigint
);

--
-- Name: account_flood_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.account_flood_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: account_flood_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.account_flood_log_id_seq OWNED BY public.account_flood_log.id;

--
-- Name: account_health_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_health_history (
    id bigint NOT NULL,
    account_id integer NOT NULL,
    owner_id bigint NOT NULL,
    health_score numeric(5,2) DEFAULT 0 NOT NULL,
    load_score numeric(5,2) DEFAULT 0 NOT NULL,
    trust_score numeric(5,4) DEFAULT 0 NOT NULL,
    flood_events_7d integer DEFAULT 0 NOT NULL,
    success_ops integer DEFAULT 0 NOT NULL,
    fail_ops integer DEFAULT 0 NOT NULL,
    warmup_state text DEFAULT 'raw'::text NOT NULL,
    suitability jsonb DEFAULT '{}'::jsonb,
    recorded_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: account_health_history_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.account_health_history_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: account_health_history_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.account_health_history_id_seq OWNED BY public.account_health_history.id;

--
-- Name: account_niche_profiles; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_niche_profiles (
    account_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    niche text DEFAULT 'general'::text NOT NULL,
    profile_type text DEFAULT 'reader'::text NOT NULL,
    custom_channels text[] DEFAULT '{}'::text[],
    flood_wait_count integer DEFAULT 0 NOT NULL,
    last_flood_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now()
);

--
-- Name: account_pace_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_pace_events (
    id bigint NOT NULL,
    account_id bigint NOT NULL,
    kind text NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    worker_id text
);

--
-- Name: account_pace_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.account_pace_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: account_pace_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.account_pace_events_id_seq OWNED BY public.account_pace_events.id;

--
-- Name: account_pace_policy; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_pace_policy (
    owner_id bigint NOT NULL,
    preset text DEFAULT 'balanced'::text NOT NULL,
    overrides jsonb DEFAULT '{}'::jsonb NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: account_pacing_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_pacing_state (
    account_id bigint NOT NULL,
    consecutive_floods integer DEFAULT 0 NOT NULL,
    risk_score real DEFAULT 0 NOT NULL,
    action_delays jsonb DEFAULT '{}'::jsonb NOT NULL,
    last_flood_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: account_rehab_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_rehab_events (
    id bigint NOT NULL,
    acc_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    step text NOT NULL,
    outcome text,
    detail text
);

--
-- Name: account_rehab_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.account_rehab_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: account_rehab_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.account_rehab_events_id_seq OWNED BY public.account_rehab_events.id;

--
-- Name: account_rehab_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_rehab_state (
    acc_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    phase text DEFAULT 'appeal'::text NOT NULL,
    kind text,
    attempts integer DEFAULT 0 NOT NULL,
    appeal_count integer DEFAULT 0 NOT NULL,
    warm_cycles integer DEFAULT 0 NOT NULL,
    warm_actions integer DEFAULT 0 NOT NULL,
    note text,
    first_seen timestamp with time zone DEFAULT now() NOT NULL,
    last_action_at timestamp with time zone,
    next_action_at timestamp with time zone DEFAULT now() NOT NULL,
    freed_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    notified_phase text,
    release_at timestamp with time zone,
    relapses integer DEFAULT 0 NOT NULL
);

--
-- Name: account_risk_scores; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_risk_scores (
    account_id bigint NOT NULL,
    risk_score double precision DEFAULT 0.0 NOT NULL,
    ban_probability double precision DEFAULT 0.0 NOT NULL,
    flood_rate_1h double precision DEFAULT 0.0 NOT NULL,
    ops_24h integer DEFAULT 0 NOT NULL,
    last_flood_at timestamp with time zone,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    factors jsonb
);

--
-- Name: account_sales_outcomes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_sales_outcomes (
    owner_id bigint NOT NULL,
    account_id bigint NOT NULL,
    day date DEFAULT CURRENT_DATE NOT NULL,
    status text NOT NULL,
    code text NOT NULL,
    n integer DEFAULT 1 NOT NULL,
    last_reason text,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: account_security_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_security_events (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    account_id bigint,
    kind text NOT NULL,
    detail jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: account_security_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.account_security_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: account_security_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.account_security_events_id_seq OWNED BY public.account_security_events.id;

--
-- Name: account_status_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_status_events (
    id bigint NOT NULL,
    acc_id bigint NOT NULL,
    owner_id bigint,
    old_status text,
    new_status text NOT NULL,
    is_death boolean DEFAULT false NOT NULL,
    reason text,
    source text,
    context jsonb,
    autopsy jsonb,
    signature text,
    processed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: account_status_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.account_status_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: account_status_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.account_status_events_id_seq OWNED BY public.account_status_events.id;

--
-- Name: account_trust_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_trust_history (
    id bigint NOT NULL,
    account_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    trust_score double precision NOT NULL,
    recorded_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: account_trust_history_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.account_trust_history_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: account_trust_history_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.account_trust_history_id_seq OWNED BY public.account_trust_history.id;

--
-- Name: account_usage_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_usage_log (
    id bigint NOT NULL,
    account_id bigint NOT NULL,
    operation_type text NOT NULL,
    success boolean DEFAULT true NOT NULL,
    duration_ms integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: account_usage_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.account_usage_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: account_usage_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.account_usage_log_id_seq OWNED BY public.account_usage_log.id;

--
-- Name: account_warmup_interests; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_warmup_interests (
    account_id bigint NOT NULL,
    channel_ref text NOT NULL,
    source text DEFAULT 'discovery'::text NOT NULL,
    seen_count integer DEFAULT 0 NOT NULL,
    found_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone
);

--
-- Name: account_warmup_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_warmup_log (
    id bigint NOT NULL,
    account_id bigint NOT NULL,
    action_type text NOT NULL,
    target text,
    success boolean NOT NULL,
    error text,
    performed_at timestamp with time zone DEFAULT now()
);

--
-- Name: account_warmup_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.account_warmup_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: account_warmup_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.account_warmup_log_id_seq OWNED BY public.account_warmup_log.id;

--
-- Name: account_warmup_plans; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.account_warmup_plans (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    account_id bigint NOT NULL,
    plan_type text DEFAULT 'standard'::text NOT NULL,
    current_day integer DEFAULT 0,
    target_days integer DEFAULT 14,
    daily_actions integer DEFAULT 5,
    status text DEFAULT 'active'::text,
    started_at timestamp with time zone DEFAULT now(),
    completed_at timestamp with time zone,
    last_action_at timestamp with time zone,
    meta jsonb DEFAULT '{}'::jsonb,
    pause_reason text,
    pause_detail text,
    paused_at timestamp with time zone,
    pause_notified_at timestamp with time zone,
    last_skip_reason text,
    last_skip_at timestamp with time zone
);

--
-- Name: account_warmup_plans_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.account_warmup_plans_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: account_warmup_plans_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.account_warmup_plans_id_seq OWNED BY public.account_warmup_plans.id;

--
-- Name: action_receipts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.action_receipts (
    owner_id bigint NOT NULL,
    action text NOT NULL,
    request_id uuid NOT NULL,
    payload_sha256 text NOT NULL,
    status text NOT NULL,
    stage text NOT NULL,
    result jsonb,
    message text,
    op_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT action_receipts_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'done'::text, 'failed'::text])))
);

--
-- Name: activity_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.activity_log (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    event_type text NOT NULL,
    action text NOT NULL,
    detail text,
    status text DEFAULT 'ok'::text NOT NULL,
    error_msg text,
    duration_ms integer,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: activity_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.activity_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: activity_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.activity_log_id_seq OWNED BY public.activity_log.id;

--
-- Name: ad_advertisers; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ad_advertisers (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    advertiser_username character varying(128) NOT NULL,
    niche character varying(64),
    placements_count integer DEFAULT 0,
    first_seen_at timestamp with time zone DEFAULT now(),
    last_seen_at timestamp with time zone DEFAULT now(),
    kind character varying(16),
    channels_count integer DEFAULT 0,
    total_views bigint DEFAULT 0
);

--
-- Name: ad_advertisers_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.ad_advertisers_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: ad_advertisers_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.ad_advertisers_id_seq OWNED BY public.ad_advertisers.id;

--
-- Name: ad_placements; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ad_placements (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    channel_username character varying(128) NOT NULL,
    channel_title character varying(256),
    subscribers integer DEFAULT 0,
    views_avg integer DEFAULT 0,
    er_rate double precision DEFAULT 0,
    ad_price_est integer DEFAULT 0,
    quality_score double precision DEFAULT 0,
    niches text[] DEFAULT ARRAY[]::text[],
    ad_posts_count integer DEFAULT 0,
    last_ad_seen_at timestamp with time zone,
    last_scanned_at timestamp with time zone DEFAULT now(),
    reach_rate double precision DEFAULT 0,
    engagement_rate double precision DEFAULT 0,
    posts_scanned integer DEFAULT 0,
    posts_per_day double precision DEFAULT 0,
    ads_per_week double precision DEFAULT 0,
    ad_share double precision DEFAULT 0,
    ad_price_rub integer DEFAULT 0,
    fraud_flags text[] DEFAULT ARRAY[]::text[],
    auto_rescan boolean DEFAULT true,
    last_error text,
    added_at timestamp with time zone DEFAULT now()
);

--
-- Name: ad_placements_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.ad_placements_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: ad_placements_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.ad_placements_id_seq OWNED BY public.ad_placements.id;

--
-- Name: ad_posts_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ad_posts_log (
    id bigint NOT NULL,
    placement_id bigint,
    owner_id bigint NOT NULL,
    advertiser_username character varying(128),
    post_text text,
    post_views integer DEFAULT 0,
    detected_at timestamp with time zone DEFAULT now(),
    msg_id bigint,
    post_date timestamp with time zone,
    advertiser_kind character varying(16),
    ad_link text,
    has_erid boolean DEFAULT false,
    confidence smallint DEFAULT 0,
    reasons text[] DEFAULT ARRAY[]::text[],
    post_er double precision DEFAULT 0,
    deleted_at timestamp with time zone
);

--
-- Name: ad_posts_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.ad_posts_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: ad_posts_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.ad_posts_log_id_seq OWNED BY public.ad_posts_log.id;

--
-- Name: adaptive_pacing_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.adaptive_pacing_log (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    operation_id bigint,
    base_delay double precision,
    actual_delay double precision,
    hour_of_day integer,
    day_of_week integer,
    success boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: adaptive_pacing_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.adaptive_pacing_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: adaptive_pacing_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.adaptive_pacing_log_id_seq OWNED BY public.adaptive_pacing_log.id;

--
-- Name: admin_audit_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.admin_audit_log (
    id bigint NOT NULL,
    admin_id bigint NOT NULL,
    action text NOT NULL,
    target_user_id bigint,
    details jsonb DEFAULT '{}'::jsonb,
    created_at timestamp with time zone DEFAULT now(),
    source text DEFAULT 'app'::text NOT NULL
);

--
-- Name: admin_audit_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.admin_audit_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: admin_audit_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.admin_audit_log_id_seq OWNED BY public.admin_audit_log.id;

--
-- Name: admin_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.admin_state (
    admin_id bigint NOT NULL,
    state text NOT NULL,
    data text DEFAULT ''::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: agent_address_chats; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.agent_address_chats (
    bot_id bigint NOT NULL,
    chat_id bigint NOT NULL,
    address_id bigint NOT NULL,
    introduced boolean DEFAULT false NOT NULL,
    invited boolean DEFAULT false NOT NULL,
    window_start timestamp with time zone DEFAULT now() NOT NULL,
    window_count integer DEFAULT 0 NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    last_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: agent_address_consents; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.agent_address_consents (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    address_id bigint,
    purpose text NOT NULL,
    version text NOT NULL,
    granted_at timestamp with time zone DEFAULT now() NOT NULL,
    withdrawn_at timestamp with time zone,
    CONSTRAINT agent_address_consents_purpose_check CHECK ((purpose = ANY (ARRAY['serve'::text, 'history'::text, 'market'::text, 'growth'::text])))
);

--
-- Name: agent_address_consents_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.agent_address_consents_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: agent_address_consents_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.agent_address_consents_id_seq OWNED BY public.agent_address_consents.id;

--
-- Name: agent_address_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.agent_address_messages (
    id bigint NOT NULL,
    address_id bigint NOT NULL,
    chat_id bigint NOT NULL,
    direction text NOT NULL,
    body text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT agent_address_messages_direction_check CHECK ((direction = ANY (ARRAY['in'::text, 'out'::text])))
);

--
-- Name: agent_address_messages_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.agent_address_messages_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: agent_address_messages_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.agent_address_messages_id_seq OWNED BY public.agent_address_messages.id;

--
-- Name: agent_address_reports; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.agent_address_reports (
    address_id bigint NOT NULL,
    reporter_id bigint NOT NULL,
    reason text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: agent_address_requests; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.agent_address_requests (
    id bigint NOT NULL,
    address_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    bot_id bigint NOT NULL,
    chat_id bigint NOT NULL,
    kind text NOT NULL,
    text text NOT NULL,
    terms jsonb DEFAULT '{}'::jsonb NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    decided_at timestamp with time zone,
    CONSTRAINT agent_address_requests_kind_check CHECK ((kind = ANY (ARRAY['deal'::text, 'discount'::text, 'human'::text, 'question'::text]))),
    CONSTRAINT agent_address_requests_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'yes'::text, 'no'::text, 'self'::text, 'expired'::text])))
);

--
-- Name: agent_address_requests_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.agent_address_requests_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: agent_address_requests_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.agent_address_requests_id_seq OWNED BY public.agent_address_requests.id;

--
-- Name: agent_addresses; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.agent_addresses (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    slug text NOT NULL,
    display_name text NOT NULL,
    about text DEFAULT ''::text NOT NULL,
    kind text DEFAULT 'person'::text NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    host_bot_id bigint,
    own_bot_id bigint,
    rules jsonb DEFAULT '{}'::jsonb NOT NULL,
    origin_slug text,
    report_count integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    paused_at timestamp with time zone,
    deleted_at timestamp with time zone,
    CONSTRAINT agent_addresses_kind_check CHECK ((kind = ANY (ARRAY['person'::text, 'business'::text]))),
    CONSTRAINT agent_addresses_status_check CHECK ((status = ANY (ARRAY['active'::text, 'paused'::text, 'suspended'::text, 'deleted'::text])))
);

--
-- Name: agent_addresses_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.agent_addresses_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: agent_addresses_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.agent_addresses_id_seq OWNED BY public.agent_addresses.id;

--
-- Name: agent_deal_offers; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.agent_deal_offers (
    id bigint NOT NULL,
    token text NOT NULL,
    owner_id bigint NOT NULL,
    bot_id bigint NOT NULL,
    product_id bigint NOT NULL,
    qty integer NOT NULL,
    list_cents bigint NOT NULL,
    sealed_cents bigint NOT NULL,
    seal_salt text NOT NULL,
    seal_hash text NOT NULL,
    currency text DEFAULT 'USD'::text NOT NULL,
    caller text NOT NULL,
    status text DEFAULT 'sealed'::text NOT NULL,
    chat_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    decided_at timestamp with time zone,
    claimed_at timestamp with time zone,
    CONSTRAINT agent_deal_offers_qty_check CHECK (((qty >= 1) AND (qty <= 1000))),
    CONSTRAINT agent_deal_offers_status_check CHECK ((status = ANY (ARRAY['sealed'::text, 'matched'::text, 'missed'::text, 'claimed'::text, 'expired'::text])))
);

--
-- Name: agent_deal_offers_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.agent_deal_offers_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: agent_deal_offers_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.agent_deal_offers_id_seq OWNED BY public.agent_deal_offers.id;

--
-- Name: agent_host_bots; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.agent_host_bots (
    bot_id bigint NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    capacity integer DEFAULT 5000 NOT NULL,
    added_by bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT agent_host_bots_capacity_check CHECK ((capacity > 0))
);

--
-- Name: agent_own_bot_claims; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.agent_own_bot_claims (
    owner_id bigint NOT NULL,
    address_id bigint NOT NULL,
    username text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: agent_slug_holds; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.agent_slug_holds (
    slug text NOT NULL,
    owner_id bigint NOT NULL,
    held_until timestamp with time zone NOT NULL
);

--
-- Name: ai_comment_posts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ai_comment_posts (
    owner_id bigint NOT NULL,
    channel_id bigint NOT NULL,
    post_id bigint NOT NULL,
    op_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: ai_reply_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ai_reply_log (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    source text NOT NULL,
    source_id bigint,
    provider text,
    model text,
    user_text text DEFAULT ''::text NOT NULL,
    reply text DEFAULT ''::text NOT NULL,
    guard text,
    guard_detail text,
    rating smallint,
    latency_ms integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ai_reply_log_rating_check CHECK ((rating = ANY (ARRAY['-1'::integer, 1])))
);

--
-- Name: ai_reply_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.ai_reply_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: ai_reply_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.ai_reply_log_id_seq OWNED BY public.ai_reply_log.id;

--
-- Name: ambassador_status; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ambassador_status (
    user_id bigint NOT NULL,
    tier_key text,
    total_commission numeric(12,4) DEFAULT 0,
    paid_commission numeric(12,4) DEFAULT 0,
    last_tier_up_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now()
);

--
-- Name: ambassador_tiers; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ambassador_tiers (
    tier_key text NOT NULL,
    sort_order integer NOT NULL,
    tier_name text NOT NULL,
    tier_emoji text NOT NULL,
    min_active_refs integer DEFAULT 0 NOT NULL,
    min_paid_refs integer DEFAULT 0 NOT NULL,
    reward_days integer DEFAULT 0,
    reward_plan text DEFAULT 'starter'::text,
    commission_pct numeric(5,2) DEFAULT 0,
    badge_label text
);

--
-- Name: anomaly_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.anomaly_events (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    anomaly_type text NOT NULL,
    detector text NOT NULL,
    severity text DEFAULT 'warning'::text NOT NULL,
    title text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    baseline_value double precision,
    anomaly_value double precision,
    deviation_pct double precision,
    affected_count integer DEFAULT 0 NOT NULL,
    target_ids jsonb DEFAULT '[]'::jsonb NOT NULL,
    metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    triggered_recovery boolean DEFAULT false NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    detected_at timestamp with time zone DEFAULT now() NOT NULL,
    resolved_at timestamp with time zone
);

--
-- Name: anomaly_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.anomaly_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: anomaly_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.anomaly_events_id_seq OWNED BY public.anomaly_events.id;

--
-- Name: api_keys; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.api_keys (
    id bigint NOT NULL,
    user_id bigint NOT NULL,
    key_hash text NOT NULL,
    key_prefix text NOT NULL,
    name text DEFAULT 'Default'::text NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_used_at timestamp with time zone,
    requests_total bigint DEFAULT 0 NOT NULL,
    scopes text[] DEFAULT ARRAY['read'::text, 'write'::text] NOT NULL,
    revoked_at timestamp with time zone
);

--
-- Name: api_keys_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.api_keys_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: api_keys_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.api_keys_id_seq OWNED BY public.api_keys.id;

--
-- Name: asset_templates; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.asset_templates (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    asset_type text NOT NULL,
    name text NOT NULL,
    template jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: asset_templates_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.asset_templates_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: asset_templates_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.asset_templates_id_seq OWNED BY public.asset_templates.id;

--
-- Name: audience_dna; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.audience_dna (
    id bigint NOT NULL,
    bot_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    peak_hours integer[] DEFAULT ARRAY[]::integer[],
    peak_days text[] DEFAULT ARRAY[]::text[],
    best_content_types text[] DEFAULT ARRAY[]::text[],
    avg_engagement_rate double precision DEFAULT 0,
    churn_risk_pct double precision DEFAULT 0,
    top_topics text[] DEFAULT ARRAY[]::text[],
    total_users_analyzed integer DEFAULT 0,
    computed_at timestamp with time zone DEFAULT now()
);

--
-- Name: audience_dna_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.audience_dna_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: audience_dna_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.audience_dna_id_seq OWNED BY public.audience_dna.id;

--
-- Name: audience_overlaps; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.audience_overlaps (
    id bigint NOT NULL,
    node_a bigint NOT NULL,
    node_b bigint NOT NULL,
    overlap_pct double precision DEFAULT 0.0 NOT NULL,
    shared_users integer DEFAULT 0 NOT NULL,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT audience_overlaps_check CHECK ((node_a < node_b))
);

--
-- Name: audience_overlaps_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.audience_overlaps_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: audience_overlaps_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.audience_overlaps_id_seq OWNED BY public.audience_overlaps.id;

--
-- Name: auto_funnel_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.auto_funnel_runs (
    id bigint NOT NULL,
    funnel_id bigint NOT NULL,
    bot_id bigint NOT NULL,
    user_id bigint NOT NULL,
    next_step_num integer DEFAULT 1 NOT NULL,
    next_send_at timestamp with time zone NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    last_sent_step integer,
    fail_count integer DEFAULT 0,
    workflow_run_id bigint
);

--
-- Name: auto_funnel_runs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.auto_funnel_runs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: auto_funnel_runs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.auto_funnel_runs_id_seq OWNED BY public.auto_funnel_runs.id;

--
-- Name: auto_funnel_steps; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.auto_funnel_steps (
    id bigint NOT NULL,
    funnel_id bigint NOT NULL,
    step_num integer NOT NULL,
    delay_hours integer DEFAULT 0 NOT NULL,
    message_text text NOT NULL,
    button_text text,
    button_url text
);

--
-- Name: auto_funnel_steps_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.auto_funnel_steps_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: auto_funnel_steps_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.auto_funnel_steps_id_seq OWNED BY public.auto_funnel_steps.id;

--
-- Name: auto_funnels; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.auto_funnels (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    bot_id bigint NOT NULL,
    target_segment text DEFAULT 'all'::text NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: auto_funnels_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.auto_funnels_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: auto_funnels_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.auto_funnels_id_seq OWNED BY public.auto_funnels.id;

--
-- Name: auto_replies; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.auto_replies (
    id integer NOT NULL,
    bot_id bigint NOT NULL,
    trigger_type text NOT NULL,
    keyword text,
    response_text text NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    match_mode text DEFAULT 'contains'::text,
    buttons jsonb,
    reply_delay_sec integer DEFAULT 0,
    active_from_hour integer,
    active_to_hour integer,
    priority integer DEFAULT 0,
    CONSTRAINT auto_replies_trigger_type_check CHECK ((trigger_type = ANY (ARRAY['start'::text, 'keyword'::text, 'any'::text])))
);

--
-- Name: auto_replies_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.auto_replies_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: auto_replies_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.auto_replies_id_seq OWNED BY public.auto_replies.id;

--
-- Name: auto_reply_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.auto_reply_log (
    id bigint NOT NULL,
    bot_id bigint NOT NULL,
    chat_id bigint NOT NULL,
    rule_id integer,
    rule_type text DEFAULT 'auto_reply'::text NOT NULL,
    trigger_type text,
    keyword text,
    fired_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: auto_reply_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.auto_reply_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: auto_reply_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.auto_reply_log_id_seq OWNED BY public.auto_reply_log.id;

--
-- Name: automation_cursors; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.automation_cursors (
    consumer text NOT NULL,
    last_id bigint DEFAULT 0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: automation_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.automation_events (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    event_type text NOT NULL,
    bot_id bigint,
    chat_id bigint,
    data jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: automation_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.automation_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: automation_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.automation_events_id_seq OWNED BY public.automation_events.id;

--
-- Name: automation_rules; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.automation_rules (
    id integer NOT NULL,
    bot_id bigint NOT NULL,
    name text DEFAULT ''::text NOT NULL,
    trigger_type text NOT NULL,
    trigger_value text,
    action_type text NOT NULL,
    action_value text NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT automation_rules_action_type_check CHECK ((action_type = ANY (ARRAY['send_message'::text, 'add_tag'::text, 'remove_tag'::text, 'subscribe_funnel'::text, 'create_deal'::text, 'send_ai_reply'::text]))),
    CONSTRAINT automation_rules_trigger_type_check CHECK ((trigger_type = ANY (ARRAY['message_received'::text, 'user_joined'::text, 'tag_added'::text, 'keyword'::text, 'inactivity'::text])))
);

--
-- Name: automation_rules_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.automation_rules_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: automation_rules_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.automation_rules_id_seq OWNED BY public.automation_rules.id;

--
-- Name: autoreg_device_profiles; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.autoreg_device_profiles (
    owner_id bigint NOT NULL,
    manufacturer text,
    app_version text,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: behavioral_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.behavioral_events (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    entity_type text NOT NULL,
    entity_id bigint NOT NULL,
    event_type text NOT NULL,
    session_id text,
    meta jsonb DEFAULT '{}'::jsonb,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: behavioral_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.behavioral_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: behavioral_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.behavioral_events_id_seq OWNED BY public.behavioral_events.id;

--
-- Name: blind_price_bids; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.blind_price_bids (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    bot_id bigint NOT NULL,
    chat_id bigint NOT NULL,
    product_id bigint NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    bid_cents bigint,
    price_cents bigint,
    currency text DEFAULT 'USD'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    decided_at timestamp with time zone,
    sealed_cents bigint,
    seal_salt text,
    seal_hash text,
    CONSTRAINT blind_price_bids_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'matched'::text, 'missed'::text])))
);

--
-- Name: blind_price_bids_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.blind_price_bids_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: blind_price_bids_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.blind_price_bids_id_seq OWNED BY public.blind_price_bids.id;

--
-- Name: blocked_users; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.blocked_users (
    user_id bigint NOT NULL,
    blocked_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: bm_node_threads; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bm_node_threads (
    id bigint NOT NULL,
    node_id bigint NOT NULL,
    tg_thread_id integer NOT NULL,
    entity_type character varying(32) NOT NULL,
    entity_id bigint NOT NULL,
    topic_name text DEFAULT ''::text NOT NULL,
    status character varying(16) DEFAULT 'open'::character varying NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: bm_node_threads_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bm_node_threads_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bm_node_threads_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bm_node_threads_id_seq OWNED BY public.bm_node_threads.id;

--
-- Name: bm_telegram_nodes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bm_telegram_nodes (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    tg_chat_id bigint NOT NULL,
    node_type character varying(32) NOT NULL,
    name text DEFAULT ''::text NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: bm_telegram_nodes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bm_telegram_nodes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bm_telegram_nodes_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bm_telegram_nodes_id_seq OWNED BY public.bm_telegram_nodes.id;

--
-- Name: booster_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.booster_sessions (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    phone text NOT NULL,
    session_str text NOT NULL,
    proxy text,
    label text,
    status text DEFAULT 'active'::text NOT NULL,
    last_used_at timestamp with time zone,
    added_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT booster_sessions_status_check CHECK ((status = ANY (ARRAY['active'::text, 'invalid'::text, 'banned'::text])))
);

--
-- Name: booster_sessions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.booster_sessions_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: booster_sessions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.booster_sessions_id_seq OWNED BY public.booster_sessions.id;

--
-- Name: bot_admin_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_admin_sessions (
    bot_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    token text NOT NULL,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: bot_deep_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_deep_links (
    id integer NOT NULL,
    bot_id bigint NOT NULL,
    name text NOT NULL,
    start_param text NOT NULL,
    click_count integer DEFAULT 0 NOT NULL,
    unique_users integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: bot_deep_links_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_deep_links_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_deep_links_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_deep_links_id_seq OWNED BY public.bot_deep_links.id;

--
-- Name: bot_flood_config; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_flood_config (
    bot_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    mode text DEFAULT 'off'::text NOT NULL,
    threshold_per_min integer DEFAULT 30 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    rbu_enabled boolean DEFAULT false NOT NULL,
    rbu_blank_description boolean DEFAULT false NOT NULL,
    rbu_description_blanked boolean DEFAULT false NOT NULL,
    rbu_saved_description text
);

--
-- Name: bot_flood_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_flood_events (
    id bigint NOT NULL,
    bot_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    last_at timestamp with time zone DEFAULT now() NOT NULL,
    peak_per_min integer DEFAULT 0 NOT NULL,
    suspected_count integer DEFAULT 0 NOT NULL,
    mode text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'active'::text NOT NULL
);

--
-- Name: bot_flood_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_flood_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_flood_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_flood_events_id_seq OWNED BY public.bot_flood_events.id;

--
-- Name: bot_mesh_hops; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_mesh_hops (
    id bigint NOT NULL,
    task_id text NOT NULL,
    step integer NOT NULL,
    from_bot bigint,
    to_bot bigint,
    capability text,
    outcome text,
    reason text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: bot_mesh_hops_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_mesh_hops_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_mesh_hops_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_mesh_hops_id_seq OWNED BY public.bot_mesh_hops.id;

--
-- Name: bot_mesh_tasks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_mesh_tasks (
    task_id text NOT NULL,
    owner_id bigint NOT NULL,
    origin_bot bigint,
    route jsonb DEFAULT '[]'::jsonb NOT NULL,
    step integer DEFAULT 0 NOT NULL,
    depth integer DEFAULT 0 NOT NULL,
    trace jsonb DEFAULT '[]'::jsonb NOT NULL,
    payload jsonb DEFAULT '{}'::jsonb NOT NULL,
    status text DEFAULT 'running'::text NOT NULL,
    drop_reason text,
    deadline_at timestamp with time zone NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: bot_metrics; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_metrics (
    bot_id bigint NOT NULL,
    ctr double precision DEFAULT 0 NOT NULL,
    conversion_rate double precision DEFAULT 0 NOT NULL,
    retention_d1 double precision DEFAULT 0 NOT NULL,
    retention_d7 double precision DEFAULT 0 NOT NULL,
    score double precision DEFAULT 0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: bot_notify_routes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_notify_routes (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text DEFAULT ''::text NOT NULL,
    chat_id bigint NOT NULL,
    chat_title text DEFAULT ''::text NOT NULL,
    bot_ids bigint[],
    events text[] DEFAULT ARRAY['start'::text, 'join_request'::text] NOT NULL,
    mute_dm boolean DEFAULT false NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    last_error text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    details boolean DEFAULT true NOT NULL
);

--
-- Name: bot_notify_routes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_notify_routes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_notify_routes_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_notify_routes_id_seq OWNED BY public.bot_notify_routes.id;

--
-- Name: bot_routing_weights; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_routing_weights (
    id integer NOT NULL,
    bot_id bigint NOT NULL,
    weight numeric(10,2) DEFAULT 50.0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: bot_routing_weights_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_routing_weights_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_routing_weights_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_routing_weights_id_seq OWNED BY public.bot_routing_weights.id;

--
-- Name: bot_sales_curator_notice; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_sales_curator_notice (
    owner_id bigint NOT NULL,
    notified_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: bot_sales_delivery; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_sales_delivery (
    id bigint NOT NULL,
    persona_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text DEFAULT ''::text NOT NULL,
    price_cents integer DEFAULT 0 NOT NULL,
    eta text DEFAULT ''::text NOT NULL,
    zones text DEFAULT ''::text NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: bot_sales_delivery_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_sales_delivery_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_sales_delivery_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_sales_delivery_id_seq OWNED BY public.bot_sales_delivery.id;

--
-- Name: bot_sales_demand; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_sales_demand (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    persona_id bigint NOT NULL,
    bot_id bigint NOT NULL,
    chat_id bigint NOT NULL,
    phrase text NOT NULL,
    norm text NOT NULL,
    price_cents bigint,
    wants_notify boolean DEFAULT false NOT NULL,
    notified_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: bot_sales_demand_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_sales_demand_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_sales_demand_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_sales_demand_id_seq OWNED BY public.bot_sales_demand.id;

--
-- Name: bot_sales_dialogs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_sales_dialogs (
    id bigint NOT NULL,
    bot_id bigint NOT NULL,
    customer_chat_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    persona_id bigint,
    stage text DEFAULT 'greeting'::text NOT NULL,
    prefs jsonb DEFAULT '{}'::jsonb NOT NULL,
    history jsonb DEFAULT '[]'::jsonb NOT NULL,
    summary text DEFAULT ''::text NOT NULL,
    handed_off boolean DEFAULT false NOT NULL,
    msg_count integer DEFAULT 0 NOT NULL,
    last_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    followup_sent_at timestamp with time zone,
    age_confirmed boolean DEFAULT false NOT NULL,
    handed_off_at timestamp with time zone,
    handoff_reminded_at timestamp with time zone,
    assigned_user_id bigint,
    reminders_off boolean DEFAULT false NOT NULL
);

--
-- Name: bot_sales_dialogs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_sales_dialogs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_sales_dialogs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_sales_dialogs_id_seq OWNED BY public.bot_sales_dialogs.id;

--
-- Name: bot_sales_examples; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_sales_examples (
    id bigint NOT NULL,
    persona_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    user_msg text DEFAULT ''::text NOT NULL,
    assistant_msg text DEFAULT ''::text NOT NULL,
    ord integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: bot_sales_examples_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_sales_examples_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_sales_examples_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_sales_examples_id_seq OWNED BY public.bot_sales_examples.id;

--
-- Name: bot_sales_faq; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_sales_faq (
    id bigint NOT NULL,
    persona_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    question text DEFAULT ''::text NOT NULL,
    answer text DEFAULT ''::text NOT NULL,
    keywords text DEFAULT ''::text NOT NULL,
    priority integer DEFAULT 0 NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: bot_sales_faq_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_sales_faq_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_sales_faq_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_sales_faq_id_seq OWNED BY public.bot_sales_faq.id;

--
-- Name: bot_sales_kb_candidates; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_sales_kb_candidates (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    persona_id bigint NOT NULL,
    kind text NOT NULL,
    question text DEFAULT ''::text NOT NULL,
    answer text DEFAULT ''::text NOT NULL,
    source text NOT NULL,
    dedup_key text NOT NULL,
    status text DEFAULT 'proposed'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    decided_at timestamp with time zone,
    decided_by bigint,
    replay text,
    replay_before text DEFAULT ''::text NOT NULL,
    replay_after text DEFAULT ''::text NOT NULL,
    CONSTRAINT bot_sales_kb_candidates_kind_check CHECK ((kind = ANY (ARRAY['faq'::text, 'gap'::text]))),
    CONSTRAINT bot_sales_kb_candidates_replay_check CHECK ((replay = ANY (ARRAY['win'::text, 'fail'::text]))),
    CONSTRAINT bot_sales_kb_candidates_source_check CHECK ((source = ANY (ARRAY['staff'::text, 'gap'::text, 'import'::text, 'quality'::text, 'site'::text, 'rival'::text]))),
    CONSTRAINT bot_sales_kb_candidates_status_check CHECK ((status = ANY (ARRAY['proposed'::text, 'approved'::text, 'rejected'::text])))
);

--
-- Name: bot_sales_kb_candidates_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_sales_kb_candidates_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_sales_kb_candidates_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_sales_kb_candidates_id_seq OWNED BY public.bot_sales_kb_candidates.id;

--
-- Name: bot_sales_orders; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_sales_orders (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    bot_id bigint NOT NULL,
    persona_id bigint,
    customer_chat_id bigint NOT NULL,
    customer_username text DEFAULT ''::text NOT NULL,
    customer_name text DEFAULT ''::text NOT NULL,
    items jsonb DEFAULT '[]'::jsonb NOT NULL,
    total_cents bigint DEFAULT 0 NOT NULL,
    currency text DEFAULT 'USD'::text NOT NULL,
    status text DEFAULT 'new'::text NOT NULL,
    contact jsonb DEFAULT '{}'::jsonb NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    discount_cents integer DEFAULT 0 NOT NULL,
    promo_code text DEFAULT ''::text NOT NULL,
    invoice_sent_at timestamp with time zone,
    invoice_currency text,
    invoice_amount bigint,
    paid_at timestamp with time zone,
    paid_amount bigint,
    paid_currency text,
    payment_charge_id text,
    stuck_reminded_at timestamp with time zone,
    repeat_sent_at timestamp with time zone,
    stock_taken jsonb DEFAULT '{}'::jsonb NOT NULL,
    wallet_cents bigint DEFAULT 0 NOT NULL
);

--
-- Name: bot_sales_orders_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_sales_orders_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_sales_orders_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_sales_orders_id_seq OWNED BY public.bot_sales_orders.id;

--
-- Name: bot_sales_personas; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_sales_personas (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    bot_id bigint,
    name text NOT NULL,
    role_title text DEFAULT 'менеджер по продажам'::text NOT NULL,
    gender text DEFAULT 'unspecified'::text NOT NULL,
    age integer,
    avatar_emoji text DEFAULT '🧑‍💼'::text NOT NULL,
    personality text DEFAULT ''::text NOT NULL,
    tone text DEFAULT 'friendly'::text NOT NULL,
    formality text DEFAULT 'auto'::text NOT NULL,
    humor_level integer DEFAULT 1 NOT NULL,
    emoji_level text DEFAULT 'medium'::text NOT NULL,
    msg_length text DEFAULT 'medium'::text NOT NULL,
    language text DEFAULT 'ru'::text NOT NULL,
    mirror_language boolean DEFAULT true NOT NULL,
    company_name text DEFAULT ''::text NOT NULL,
    company_about text DEFAULT ''::text NOT NULL,
    product_knowledge text DEFAULT ''::text NOT NULL,
    pricing_policy text DEFAULT ''::text NOT NULL,
    disclose_prices boolean DEFAULT true NOT NULL,
    currency text DEFAULT 'USD'::text NOT NULL,
    can_take_orders boolean DEFAULT true NOT NULL,
    can_consult boolean DEFAULT true NOT NULL,
    can_smalltalk boolean DEFAULT true NOT NULL,
    can_discuss_prefs boolean DEFAULT true NOT NULL,
    proactive_offers boolean DEFAULT true NOT NULL,
    smalltalk_topics text DEFAULT ''::text NOT NULL,
    taboo_topics text DEFAULT ''::text NOT NULL,
    operator_username text DEFAULT ''::text NOT NULL,
    operator_chat_id bigint,
    handoff_triggers text DEFAULT ''::text NOT NULL,
    handoff_message text DEFAULT 'Секунду, подключаю живого специалиста 🙌'::text NOT NULL,
    channels jsonb DEFAULT '[]'::jsonb NOT NULL,
    order_fields jsonb DEFAULT '["Имя", "Телефон", "Адрес доставки"]'::jsonb NOT NULL,
    order_confirm_message text DEFAULT 'Спасибо! Ваш заказ принят, скоро с вами свяжутся ✅'::text NOT NULL,
    greeting text DEFAULT ''::text NOT NULL,
    fallback text DEFAULT 'Дайте секунду, уточню и вернусь с ответом 🙌'::text NOT NULL,
    guardrails text DEFAULT ''::text NOT NULL,
    ai_provider text DEFAULT ''::text NOT NULL,
    model text DEFAULT ''::text NOT NULL,
    max_tokens integer DEFAULT 400 NOT NULL,
    temperature numeric(3,2) DEFAULT 0.7 NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    order_rules text DEFAULT ''::text NOT NULL,
    payment_details text DEFAULT ''::text NOT NULL,
    payment_via_operator boolean DEFAULT false NOT NULL,
    work_start text DEFAULT ''::text NOT NULL,
    work_end text DEFAULT ''::text NOT NULL,
    work_days text DEFAULT ''::text NOT NULL,
    tz_offset integer DEFAULT 0 NOT NULL,
    offhours_message text DEFAULT ''::text NOT NULL,
    sales_intensity text DEFAULT 'balanced'::text NOT NULL,
    scope_guard boolean DEFAULT false NOT NULL,
    greeting_by_time boolean DEFAULT false NOT NULL,
    min_order_total integer DEFAULT 0 NOT NULL,
    free_delivery_threshold integer DEFAULT 0 NOT NULL,
    followup_enabled boolean DEFAULT false NOT NULL,
    followup_delay_min integer DEFAULT 60 NOT NULL,
    followup_message text DEFAULT ''::text NOT NULL,
    rate_limit_per_min integer DEFAULT 0 NOT NULL,
    discount_max_percent integer DEFAULT 0 NOT NULL,
    require_age_confirm boolean DEFAULT false NOT NULL,
    age_confirm_message text DEFAULT ''::text NOT NULL,
    require_payment_proof boolean DEFAULT false NOT NULL,
    notify_channel_chat_id bigint,
    payment_in_chat text DEFAULT ''::text NOT NULL,
    stars_per_unit integer DEFAULT 0 NOT NULL,
    payment_provider_token text,
    repeat_enabled boolean DEFAULT false NOT NULL,
    repeat_after_days integer DEFAULT 14 NOT NULL,
    repeat_message text DEFAULT ''::text NOT NULL,
    share_demand boolean DEFAULT false NOT NULL,
    city text DEFAULT ''::text NOT NULL,
    price_seal boolean DEFAULT true NOT NULL,
    blind_price_enabled boolean DEFAULT false NOT NULL,
    pact_autopropose_enabled boolean DEFAULT false NOT NULL,
    client_profile_enabled boolean DEFAULT false NOT NULL,
    blind_price_sealed boolean DEFAULT false NOT NULL,
    account_id bigint,
    account_all_dms boolean DEFAULT true NOT NULL,
    account_skip_contacts boolean DEFAULT true NOT NULL,
    account_chats jsonb DEFAULT '[]'::jsonb NOT NULL,
    account_listener_set boolean DEFAULT false NOT NULL,
    agent_deals_enabled boolean DEFAULT false NOT NULL,
    handoff_topics text DEFAULT ''::text NOT NULL,
    wallet_enabled boolean DEFAULT false NOT NULL,
    wallet_percent integer DEFAULT 5 NOT NULL,
    wallet_max_percent integer DEFAULT 30 NOT NULL,
    group_buy_enabled boolean DEFAULT false NOT NULL,
    group_buy_percent integer DEFAULT 0 NOT NULL,
    group_buy_size integer DEFAULT 5 NOT NULL,
    group_buy_hours integer DEFAULT 24 NOT NULL
);

--
-- Name: bot_sales_personas_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_sales_personas_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_sales_personas_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_sales_personas_id_seq OWNED BY public.bot_sales_personas.id;

--
-- Name: bot_sales_product_photos; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_sales_product_photos (
    product_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    mime text NOT NULL,
    data bytea NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: bot_sales_products; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_sales_products (
    id bigint NOT NULL,
    persona_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    sku text DEFAULT ''::text NOT NULL,
    price_cents bigint DEFAULT 0 NOT NULL,
    currency text DEFAULT 'USD'::text NOT NULL,
    in_stock boolean DEFAULT true NOT NULL,
    attributes jsonb DEFAULT '{}'::jsonb NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    min_qty integer DEFAULT 1 NOT NULL,
    unit text DEFAULT 'шт'::text NOT NULL,
    stock_qty integer,
    related_skus text DEFAULT ''::text NOT NULL,
    variants jsonb DEFAULT '[]'::jsonb NOT NULL
);

--
-- Name: bot_sales_products_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_sales_products_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_sales_products_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_sales_products_id_seq OWNED BY public.bot_sales_products.id;

--
-- Name: bot_sales_promos; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_sales_promos (
    id bigint NOT NULL,
    persona_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    code text DEFAULT ''::text NOT NULL,
    percent integer DEFAULT 0 NOT NULL,
    min_total_cents integer DEFAULT 0 NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    expires_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: bot_sales_promos_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_sales_promos_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_sales_promos_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_sales_promos_id_seq OWNED BY public.bot_sales_promos.id;

--
-- Name: bot_sales_qc_findings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_sales_qc_findings (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    persona_id bigint,
    dialog_id bigint NOT NULL,
    bot_id bigint NOT NULL,
    customer_chat_id bigint NOT NULL,
    kind text NOT NULL,
    reason text DEFAULT ''::text NOT NULL,
    candidate_id bigint,
    dialog_last_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT bot_sales_qc_findings_kind_check CHECK ((kind = ANY (ARRAY['ok'::text, 'lost'::text, 'wrong'::text, 'unhappy'::text])))
);

--
-- Name: bot_sales_qc_findings_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_sales_qc_findings_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_sales_qc_findings_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_sales_qc_findings_id_seq OWNED BY public.bot_sales_qc_findings.id;

--
-- Name: bot_sales_qc_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_sales_qc_runs (
    owner_id bigint NOT NULL,
    ran_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: bot_seo_suggestions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_seo_suggestions (
    owner_id bigint NOT NULL,
    bot_id bigint NOT NULL,
    name text,
    short_desc text,
    reason text,
    keyword text,
    created_at timestamp with time zone DEFAULT now(),
    applied_at timestamp with time zone
);

--
-- Name: bot_update_offsets; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_update_offsets (
    bot_id bigint NOT NULL,
    last_update_id bigint DEFAULT 0 NOT NULL
);

--
-- Name: bot_user_facts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_user_facts (
    id bigint NOT NULL,
    bot_id bigint NOT NULL,
    user_id bigint NOT NULL,
    fact_key character varying(64) NOT NULL,
    fact_value text NOT NULL,
    confidence double precision DEFAULT 1.0,
    extracted_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now()
);

--
-- Name: bot_user_facts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_user_facts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_user_facts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_user_facts_id_seq OWNED BY public.bot_user_facts.id;

--
-- Name: bot_user_memory; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_user_memory (
    id bigint NOT NULL,
    bot_id bigint NOT NULL,
    user_id bigint NOT NULL,
    role character varying(8) NOT NULL,
    text text NOT NULL,
    metadata jsonb DEFAULT '{}'::jsonb,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: bot_user_memory_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_user_memory_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_user_memory_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_user_memory_id_seq OWNED BY public.bot_user_memory.id;

--
-- Name: bot_users; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_users (
    id integer NOT NULL,
    bot_id bigint NOT NULL,
    user_id bigint NOT NULL,
    username text,
    first_name text,
    last_name text,
    language_code text,
    first_seen timestamp with time zone DEFAULT now() NOT NULL,
    last_seen timestamp with time zone DEFAULT now() NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    is_blocked boolean DEFAULT false NOT NULL,
    phone text,
    suspect boolean DEFAULT false NOT NULL,
    flagged_at timestamp with time zone,
    fields jsonb DEFAULT '{}'::jsonb NOT NULL,
    proven_human boolean DEFAULT false NOT NULL,
    proven_at timestamp with time zone
);

--
-- Name: bot_users_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_users_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_users_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_users_id_seq OWNED BY public.bot_users.id;

--
-- Name: bot_warehouse; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_warehouse (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    bot_username text NOT NULL,
    bot_token_enc text,
    session_path text,
    account_id integer,
    proxy_id integer,
    status text DEFAULT 'aging'::text NOT NULL,
    registered_at timestamp with time zone,
    ready_at timestamp with time zone,
    current_subs integer DEFAULT 0,
    notes text DEFAULT ''::text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: bot_warehouse_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_warehouse_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_warehouse_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_warehouse_id_seq OWNED BY public.bot_warehouse.id;

--
-- Name: bot_widget_votes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_widget_votes (
    widget_row bigint NOT NULL,
    voter_id bigint NOT NULL,
    voter_name text DEFAULT ''::text NOT NULL,
    option smallint NOT NULL,
    voted_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT bot_widget_votes_option_check CHECK (((option >= 0) AND (option <= 9)))
);

--
-- Name: bot_widgets; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bot_widgets (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    bot_id bigint NOT NULL,
    chat_id bigint NOT NULL,
    message_id bigint NOT NULL,
    widget_id text,
    template text DEFAULT 'html'::text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    public_data text DEFAULT ''::text NOT NULL,
    chat_data text DEFAULT ''::text NOT NULL,
    allow_queries boolean DEFAULT false NOT NULL,
    revision integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: bot_widgets_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bot_widgets_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bot_widgets_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bot_widgets_id_seq OWNED BY public.bot_widgets.id;

--
-- Name: botmother_memory; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.botmother_memory (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    kind text DEFAULT 'note'::text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    body text NOT NULL,
    tags text[] DEFAULT ARRAY[]::text[] NOT NULL,
    source text DEFAULT 'manual'::text NOT NULL,
    pinned boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: botmother_memory_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.botmother_memory_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: botmother_memory_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.botmother_memory_id_seq OWNED BY public.botmother_memory.id;

--
-- Name: broadcast_campaign_ops; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.broadcast_campaign_ops (
    campaign_id bigint NOT NULL,
    op_id bigint NOT NULL,
    kind text NOT NULL,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: broadcast_campaigns; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.broadcast_campaigns (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text DEFAULT 'Кампания'::text NOT NULL,
    spec jsonb DEFAULT '{}'::jsonb NOT NULL,
    status text DEFAULT 'running'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: broadcast_campaigns_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.broadcast_campaigns_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: broadcast_campaigns_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.broadcast_campaigns_id_seq OWNED BY public.broadcast_campaigns.id;

--
-- Name: broadcast_delivery_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.broadcast_delivery_log (
    broadcast_id bigint NOT NULL,
    user_id bigint NOT NULL,
    delivered_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: broadcasts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.broadcasts (
    id integer NOT NULL,
    bot_id bigint NOT NULL,
    message_text text NOT NULL,
    total_users integer DEFAULT 0 NOT NULL,
    sent_count integer DEFAULT 0 NOT NULL,
    failed_count integer DEFAULT 0 NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    created_by bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    photo_file_id text,
    target_user_ids jsonb,
    buttons jsonb,
    silent boolean DEFAULT false NOT NULL,
    delivery_log_pruned boolean DEFAULT false NOT NULL,
    status_note text,
    scheduled_id bigint,
    widget_id text
);

--
-- Name: broadcasts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.broadcasts_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: broadcasts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.broadcasts_id_seq OWNED BY public.broadcasts.id;

--
-- Name: bulk_contact_receipts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bulk_contact_receipts (
    owner_id bigint NOT NULL,
    request_id uuid NOT NULL,
    payload_sha256 text NOT NULL,
    result jsonb,
    operation text,
    completed_at timestamp with time zone,
    CONSTRAINT bulk_contact_receipts_operation_check CHECK ((operation = ANY (ARRAY['favorite'::text, 'importance'::text, 'rating'::text])))
);

--
-- Name: bulk_edit_snapshots; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bulk_edit_snapshots (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    op_id bigint,
    entity_type text NOT NULL,
    target_id bigint NOT NULL,
    before jsonb DEFAULT '{}'::jsonb NOT NULL,
    reverted_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: bulk_edit_snapshots_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.bulk_edit_snapshots_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: bulk_edit_snapshots_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.bulk_edit_snapshots_id_seq OWNED BY public.bulk_edit_snapshots.id;

--
-- Name: business_bot_identities; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.business_bot_identities (
    tg_user_id bigint NOT NULL,
    connection_id text,
    first_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: business_connections; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.business_connections (
    connection_id text NOT NULL,
    owner_id bigint NOT NULL,
    user_chat_id bigint,
    can_reply boolean DEFAULT false NOT NULL,
    is_enabled boolean DEFAULT true NOT NULL,
    rights jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    notify_deleted boolean DEFAULT true NOT NULL,
    notify_edited boolean DEFAULT true NOT NULL,
    stale_notified_at timestamp with time zone
);

--
-- Name: campaign_spend; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.campaign_spend (
    owner_id bigint NOT NULL,
    campaign_kind text DEFAULT 'dm'::text NOT NULL,
    campaign_id bigint NOT NULL,
    amount numeric(14,2) DEFAULT 0 NOT NULL,
    currency text DEFAULT 'RUB'::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cb_activity_daily; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_activity_daily (
    community_id bigint NOT NULL,
    day date NOT NULL,
    thread_id bigint DEFAULT 0 NOT NULL,
    messages integer DEFAULT 0 NOT NULL,
    joins integer DEFAULT 0 NOT NULL,
    leaves integer DEFAULT 0 NOT NULL
);

--
-- Name: cb_agent_actions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_agent_actions (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    agent_key text NOT NULL,
    kind text NOT NULL,
    title text NOT NULL,
    body text DEFAULT ''::text NOT NULL,
    payload jsonb DEFAULT '{}'::jsonb NOT NULL,
    status text DEFAULT 'proposed'::text NOT NULL,
    dedup_key text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    decided_at timestamp with time zone,
    decided_by text DEFAULT ''::text NOT NULL,
    result text DEFAULT ''::text NOT NULL,
    CONSTRAINT cb_agent_actions_status_check CHECK ((status = ANY (ARRAY['proposed'::text, 'applied'::text, 'rejected'::text, 'failed'::text])))
);

--
-- Name: cb_agent_actions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_agent_actions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_agent_actions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_agent_actions_id_seq OWNED BY public.cb_agent_actions.id;

--
-- Name: cb_agents; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_agents (
    community_id bigint NOT NULL,
    agent_key text NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    autonomy text DEFAULT 'review'::text NOT NULL,
    every_hours integer DEFAULT 24 NOT NULL,
    settings jsonb DEFAULT '{}'::jsonb NOT NULL,
    last_run_at timestamp with time zone,
    last_result text DEFAULT ''::text NOT NULL,
    CONSTRAINT cb_agents_autonomy_check CHECK ((autonomy = ANY (ARRAY['manual'::text, 'review'::text, 'auto'::text]))),
    CONSTRAINT cb_agents_every_hours_check CHECK (((every_hours >= 1) AND (every_hours <= 720)))
);

--
-- Name: cb_ai_drafts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_ai_drafts (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    kind text NOT NULL,
    section_key text DEFAULT ''::text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    body text NOT NULL,
    sources jsonb DEFAULT '[]'::jsonb NOT NULL,
    fact_check jsonb DEFAULT '{}'::jsonb NOT NULL,
    status text DEFAULT 'draft'::text NOT NULL,
    scheduled_for timestamp with time zone,
    op_id bigint,
    tg_message_id bigint,
    created_by text DEFAULT 'ai'::text NOT NULL,
    dedup_key text,
    error text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    published_at timestamp with time zone,
    CONSTRAINT cb_ai_drafts_status_check CHECK ((status = ANY (ARRAY['draft'::text, 'approved'::text, 'scheduled'::text, 'published'::text, 'rejected'::text, 'failed'::text])))
);

--
-- Name: cb_ai_drafts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_ai_drafts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_ai_drafts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_ai_drafts_id_seq OWNED BY public.cb_ai_drafts.id;

--
-- Name: cb_ai_sources; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_ai_sources (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    url text NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    last_fetch_at timestamp with time zone,
    last_error text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cb_ai_sources_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_ai_sources_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_ai_sources_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_ai_sources_id_seq OWNED BY public.cb_ai_sources.id;

--
-- Name: cb_brain_imported; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_brain_imported (
    id bigint NOT NULL,
    source_id bigint NOT NULL,
    ext_message_id bigint NOT NULL,
    topic_id bigint,
    thread_key text NOT NULL,
    reply_to bigint,
    author_key text DEFAULT ''::text NOT NULL,
    is_post boolean DEFAULT false NOT NULL,
    text text NOT NULL,
    sent_at timestamp with time zone,
    processed_at timestamp with time zone
);

--
-- Name: cb_brain_imported_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_brain_imported_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_brain_imported_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_brain_imported_id_seq OWNED BY public.cb_brain_imported.id;

--
-- Name: cb_brain_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_brain_messages (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    tg_thread_id bigint,
    tg_message_id bigint NOT NULL,
    reply_to bigint,
    author_tg bigint,
    author_name text DEFAULT ''::text NOT NULL,
    text text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    processed_at timestamp with time zone
);

--
-- Name: cb_brain_messages_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_brain_messages_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_brain_messages_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_brain_messages_id_seq OWNED BY public.cb_brain_messages.id;

--
-- Name: cb_brain_sources; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_brain_sources (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    kind text DEFAULT 'export'::text NOT NULL,
    ext_chat_id bigint DEFAULT 0 NOT NULL,
    messages_total integer DEFAULT 0 NOT NULL,
    threads_total integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT cb_brain_sources_kind_check CHECK ((kind = ANY (ARRAY['export'::text, 'account'::text])))
);

--
-- Name: cb_brain_sources_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_brain_sources_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_brain_sources_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_brain_sources_id_seq OWNED BY public.cb_brain_sources.id;

--
-- Name: cb_club_invites; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_club_invites (
    id bigint NOT NULL,
    club_id bigint NOT NULL,
    tg_user_id bigint NOT NULL,
    invite_link text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cb_club_invites_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_club_invites_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_club_invites_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_club_invites_id_seq OWNED BY public.cb_club_invites.id;

--
-- Name: cb_clubs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_clubs (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    tg_chat_id bigint NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    access_rule jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cb_clubs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_clubs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_clubs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_clubs_id_seq OWNED BY public.cb_clubs.id;

--
-- Name: cb_communities; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_communities (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    tg_chat_id bigint NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    template_key text DEFAULT ''::text NOT NULL,
    config jsonb DEFAULT '{}'::jsonb NOT NULL,
    ai_settings jsonb DEFAULT '{}'::jsonb NOT NULL,
    status text DEFAULT 'draft'::text NOT NULL,
    chat_info jsonb DEFAULT '{}'::jsonb NOT NULL,
    last_op_id bigint,
    last_deploy_at timestamp with time zone,
    last_result jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT cb_communities_status_check CHECK ((status = ANY (ARRAY['draft'::text, 'deploying'::text, 'deployed'::text, 'partial'::text, 'failed'::text, 'archived'::text])))
);

--
-- Name: cb_communities_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_communities_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_communities_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_communities_id_seq OWNED BY public.cb_communities.id;

--
-- Name: cb_companies; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_companies (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    name text NOT NULL,
    category text DEFAULT ''::text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    website text DEFAULT ''::text NOT NULL,
    contact_user_id bigint,
    verified boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cb_companies_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_companies_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_companies_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_companies_id_seq OWNED BY public.cb_companies.id;

--
-- Name: cb_connects; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_connects (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    broker_tg bigint NOT NULL,
    a_tg bigint NOT NULL,
    b_tg bigint NOT NULL,
    reason text NOT NULL,
    a_ok boolean,
    b_ok boolean,
    status text DEFAULT 'pending'::text NOT NULL,
    a_result text DEFAULT ''::text NOT NULL,
    b_result text DEFAULT ''::text NOT NULL,
    asked_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    decided_at timestamp with time zone,
    CONSTRAINT cb_connects_a_result_check CHECK ((a_result = ANY (ARRAY[''::text, 'deal'::text, 'useful'::text, 'none'::text]))),
    CONSTRAINT cb_connects_b_result_check CHECK ((b_result = ANY (ARRAY[''::text, 'deal'::text, 'useful'::text, 'none'::text]))),
    CONSTRAINT cb_connects_check CHECK (((a_tg < b_tg) AND (broker_tg <> a_tg) AND (broker_tg <> b_tg))),
    CONSTRAINT cb_connects_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'accepted'::text, 'declined'::text, 'expired'::text, 'undeliverable'::text])))
);

--
-- Name: cb_connects_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_connects_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_connects_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_connects_id_seq OWNED BY public.cb_connects.id;

--
-- Name: cb_core_access; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_core_access (
    community_id bigint NOT NULL,
    tg_user_id bigint NOT NULL,
    until timestamp with time zone NOT NULL,
    auto_renew boolean DEFAULT false NOT NULL,
    remind_stage smallint DEFAULT 0 NOT NULL,
    removed_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cb_core_activity; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_core_activity (
    community_id bigint NOT NULL,
    tg_user_id bigint NOT NULL,
    day date DEFAULT CURRENT_DATE NOT NULL
);

--
-- Name: cb_core_charges; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_core_charges (
    charge_id text NOT NULL,
    community_id bigint NOT NULL,
    invoice_id bigint NOT NULL,
    tg_user_id bigint NOT NULL,
    stars integer NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cb_core_invites; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_core_invites (
    community_id bigint NOT NULL,
    tg_user_id bigint NOT NULL,
    link text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cb_core_invoices; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_core_invoices (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    tg_user_id bigint NOT NULL,
    bot_id bigint NOT NULL,
    kind text NOT NULL,
    stars integer NOT NULL,
    period_days integer DEFAULT 30 NOT NULL,
    subscription boolean DEFAULT false NOT NULL,
    link text DEFAULT ''::text NOT NULL,
    hold_until timestamp with time zone NOT NULL,
    status text DEFAULT 'open'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    paid_at timestamp with time zone,
    CONSTRAINT cb_core_invoices_kind_check CHECK ((kind = ANY (ARRAY['founder'::text, 'join'::text, 'renew'::text]))),
    CONSTRAINT cb_core_invoices_stars_check CHECK ((stars > 0)),
    CONSTRAINT cb_core_invoices_status_check CHECK ((status = ANY (ARRAY['open'::text, 'paid'::text, 'expired'::text])))
);

--
-- Name: cb_core_invoices_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_core_invoices_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_core_invoices_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_core_invoices_id_seq OWNED BY public.cb_core_invoices.id;

--
-- Name: cb_core_newcomers; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_core_newcomers (
    community_id bigint NOT NULL,
    tg_user_id bigint NOT NULL
);

--
-- Name: cb_core_referrals; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_core_referrals (
    community_id bigint NOT NULL,
    invited_tg bigint NOT NULL,
    inviter_tg bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    counted_at timestamp with time zone,
    CONSTRAINT cb_core_referrals_check CHECK ((invited_tg <> inviter_tg))
);

--
-- Name: cb_core_returnees; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_core_returnees (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    who text NOT NULL,
    used_by bigint,
    used_at timestamp with time zone,
    invited_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cb_core_returnees_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_core_returnees_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_core_returnees_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_core_returnees_id_seq OWNED BY public.cb_core_returnees.id;

--
-- Name: cb_core_seats; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_core_seats (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    seat_no integer NOT NULL,
    tg_user_id bigint NOT NULL,
    source text NOT NULL,
    granted_at timestamp with time zone DEFAULT now() NOT NULL,
    revoked_at timestamp with time zone,
    CONSTRAINT cb_core_seats_source_check CHECK ((source = ANY (ARRAY['payment'::text, 'return'::text, 'launch'::text, 'owner'::text, 'invite'::text])))
);

--
-- Name: cb_core_seats_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_core_seats_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_core_seats_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_core_seats_id_seq OWNED BY public.cb_core_seats.id;

--
-- Name: cb_core_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_core_settings (
    community_id bigint NOT NULL,
    enabled boolean DEFAULT false NOT NULL,
    enabled_at timestamp with time zone,
    founder_limit integer DEFAULT 500 NOT NULL,
    label_founder text DEFAULT 'Основатель'::text NOT NULL,
    label_core text DEFAULT 'Ядро'::text NOT NULL,
    label_node text DEFAULT 'Связной'::text NOT NULL,
    label_mod text DEFAULT 'Модератор'::text NOT NULL,
    join_stars integer DEFAULT 0 NOT NULL,
    renew_stars integer DEFAULT 0 NOT NULL,
    period_days integer DEFAULT 30 NOT NULL,
    grace_days integer DEFAULT 5 NOT NULL,
    bot_id bigint,
    autonomy text DEFAULT 'auto'::text NOT NULL,
    status_covers_fee boolean DEFAULT true NOT NULL,
    open_entry boolean DEFAULT true NOT NULL,
    return_former boolean DEFAULT true NOT NULL,
    auto_remove boolean DEFAULT true NOT NULL,
    core_min integer DEFAULT 30 NOT NULL,
    node_min integer DEFAULT 30 NOT NULL,
    gate_link text DEFAULT ''::text NOT NULL,
    invite_seat integer DEFAULT 3 NOT NULL,
    invite_days integer DEFAULT 7 NOT NULL,
    milestones boolean DEFAULT true NOT NULL,
    milestone_done integer DEFAULT 0 NOT NULL,
    promote_engine boolean DEFAULT true NOT NULL,
    scored_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT cb_core_settings_autonomy_check CHECK ((autonomy = ANY (ARRAY['review'::text, 'auto'::text]))),
    CONSTRAINT cb_core_settings_core_min_check CHECK (((core_min >= 5) AND (core_min <= 1000))),
    CONSTRAINT cb_core_settings_founder_limit_check CHECK (((founder_limit >= 0) AND (founder_limit <= 200000))),
    CONSTRAINT cb_core_settings_grace_days_check CHECK (((grace_days >= 1) AND (grace_days <= 60))),
    CONSTRAINT cb_core_settings_invite_days_check CHECK (((invite_days >= 0) AND (invite_days <= 365))),
    CONSTRAINT cb_core_settings_invite_seat_check CHECK (((invite_seat >= 0) AND (invite_seat <= 100))),
    CONSTRAINT cb_core_settings_join_stars_check CHECK (((join_stars >= 0) AND (join_stars <= 10000))),
    CONSTRAINT cb_core_settings_node_min_check CHECK (((node_min >= 5) AND (node_min <= 1000))),
    CONSTRAINT cb_core_settings_period_days_check CHECK (((period_days >= 1) AND (period_days <= 366))),
    CONSTRAINT cb_core_settings_renew_stars_check CHECK (((renew_stars >= 0) AND (renew_stars <= 10000)))
);

--
-- Name: cb_core_statuses; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_core_statuses (
    community_id bigint NOT NULL,
    tg_user_id bigint NOT NULL,
    status text NOT NULL,
    state text NOT NULL,
    score integer DEFAULT 0 NOT NULL,
    evidence jsonb DEFAULT '[]'::jsonb NOT NULL,
    below_since timestamp with time zone,
    notified_at timestamp with time zone,
    decided_by text DEFAULT ''::text NOT NULL,
    decided_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT cb_core_statuses_state_check CHECK ((state = ANY (ARRAY['proposed'::text, 'active'::text, 'rejected'::text, 'lapsed'::text]))),
    CONSTRAINT cb_core_statuses_status_check CHECK ((status = ANY (ARRAY['core'::text, 'node'::text])))
);

--
-- Name: cb_core_tags; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_core_tags (
    community_id bigint NOT NULL,
    tg_user_id bigint NOT NULL,
    tag text DEFAULT ''::text NOT NULL,
    error text DEFAULT ''::text NOT NULL,
    synced_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cb_create_receipts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_create_receipts (
    op_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    account_id bigint,
    title text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'creating'::text NOT NULL,
    tg_chat_id bigint,
    community_id bigint,
    error text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT cb_create_receipts_status_check CHECK ((status = ANY (ARRAY['creating'::text, 'created'::text, 'failed'::text])))
);

--
-- Name: cb_deploy_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_deploy_items (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    item_key text NOT NULL,
    kind text NOT NULL,
    tg_thread_id bigint,
    tg_message_id bigint,
    content_hash text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'claimed'::text NOT NULL,
    error text,
    op_id bigint,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT cb_deploy_items_status_check CHECK ((status = ANY (ARRAY['claimed'::text, 'done'::text, 'failed'::text])))
);

--
-- Name: cb_deploy_items_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_deploy_items_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_deploy_items_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_deploy_items_id_seq OWNED BY public.cb_deploy_items.id;

--
-- Name: cb_disputes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_disputes (
    id bigint NOT NULL,
    order_id bigint NOT NULL,
    community_id bigint NOT NULL,
    opened_by bigint NOT NULL,
    reason text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'open'::text NOT NULL,
    resolution text DEFAULT ''::text NOT NULL,
    resolution_note text DEFAULT ''::text NOT NULL,
    resolved_by text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    resolved_at timestamp with time zone,
    CONSTRAINT cb_disputes_resolution_check CHECK ((resolution = ANY (ARRAY[''::text, 'buyer'::text, 'seller'::text, 'mutual'::text]))),
    CONSTRAINT cb_disputes_status_check CHECK ((status = ANY (ARRAY['open'::text, 'resolved'::text])))
);

--
-- Name: cb_disputes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_disputes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_disputes_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_disputes_id_seq OWNED BY public.cb_disputes.id;

--
-- Name: cb_edges; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_edges (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    src_id bigint NOT NULL,
    dst_id bigint NOT NULL,
    rel text NOT NULL,
    provenance text DEFAULT 'declared'::text NOT NULL,
    weight real DEFAULT 1 NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT cb_edges_provenance_check CHECK ((provenance = ANY (ARRAY['declared'::text, 'verified'::text, 'computed'::text]))),
    CONSTRAINT cb_edges_rel_check CHECK ((rel = ANY (ARRAY['has_skill'::text, 'works_at'::text, 'owns'::text, 'offers'::text, 'needs'::text, 'participates'::text, 'leads'::text, 'collaborated'::text, 'interested_in'::text, 'related'::text])))
);

--
-- Name: cb_edges_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_edges_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_edges_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_edges_id_seq OWNED BY public.cb_edges.id;

--
-- Name: cb_entities; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_entities (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    kind text NOT NULL,
    title text NOT NULL,
    norm text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    attrs jsonb DEFAULT '{}'::jsonb NOT NULL,
    owner_tg_user_id bigint,
    member_id bigint,
    company_id bigint,
    listing_id bigint,
    visibility text DEFAULT 'members'::text NOT NULL,
    provenance text DEFAULT 'declared'::text NOT NULL,
    verified_at timestamp with time zone,
    verify_note text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    confirmed_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT cb_entities_kind_check CHECK ((kind = ANY (ARRAY['member'::text, 'company'::text, 'skill'::text, 'project'::text, 'asset'::text, 'service'::text, 'resource'::text, 'need'::text]))),
    CONSTRAINT cb_entities_provenance_check CHECK ((provenance = ANY (ARRAY['declared'::text, 'verified'::text, 'computed'::text]))),
    CONSTRAINT cb_entities_status_check CHECK ((status = ANY (ARRAY['active'::text, 'archived'::text]))),
    CONSTRAINT cb_entities_visibility_check CHECK ((visibility = ANY (ARRAY['public'::text, 'members'::text, 'admins'::text])))
);

--
-- Name: cb_entities_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_entities_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_entities_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_entities_id_seq OWNED BY public.cb_entities.id;

--
-- Name: cb_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_events (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    kind text NOT NULL,
    section_key text DEFAULT ''::text NOT NULL,
    title text NOT NULL,
    details text DEFAULT ''::text NOT NULL,
    options jsonb DEFAULT '[]'::jsonb NOT NULL,
    starts_at timestamp with time zone,
    status text DEFAULT 'draft'::text NOT NULL,
    tg_message_id bigint,
    op_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT cb_events_kind_check CHECK ((kind = ANY (ARRAY['poll'::text, 'event'::text]))),
    CONSTRAINT cb_events_status_check CHECK ((status = ANY (ARRAY['draft'::text, 'scheduled'::text, 'published'::text, 'failed'::text, 'cancelled'::text])))
);

--
-- Name: cb_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_events_id_seq OWNED BY public.cb_events.id;

--
-- Name: cb_intros; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_intros (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    from_tg bigint NOT NULL,
    to_tg bigint NOT NULL,
    entity_id bigint,
    reason text DEFAULT ''::text NOT NULL,
    origin text DEFAULT 'member'::text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    decided_at timestamp with time zone,
    outcome text DEFAULT ''::text NOT NULL,
    outcome_note text DEFAULT ''::text NOT NULL,
    outcome_at timestamp with time zone,
    delivered_at timestamp with time zone,
    CONSTRAINT cb_intros_check CHECK ((from_tg <> to_tg)),
    CONSTRAINT cb_intros_origin_check CHECK ((origin = ANY (ARRAY['member'::text, 'owner'::text, 'engine'::text]))),
    CONSTRAINT cb_intros_outcome_check CHECK ((outcome = ANY (ARRAY[''::text, 'deal'::text, 'project'::text, 'hire'::text, 'no_result'::text]))),
    CONSTRAINT cb_intros_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'accepted'::text, 'declined'::text, 'expired'::text, 'undeliverable'::text])))
);

--
-- Name: cb_intros_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_intros_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_intros_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_intros_id_seq OWNED BY public.cb_intros.id;

--
-- Name: cb_kb_articles; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_kb_articles (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    section_key text DEFAULT ''::text NOT NULL,
    title text NOT NULL,
    body text NOT NULL,
    tags text[] DEFAULT '{}'::text[] NOT NULL,
    source text DEFAULT 'owner'::text NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    tg_message_id bigint,
    reviewed_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    sources jsonb DEFAULT '[]'::jsonb NOT NULL,
    contributors bigint[] DEFAULT '{}'::bigint[] NOT NULL,
    CONSTRAINT cb_kb_articles_status_check CHECK ((status = ANY (ARRAY['active'::text, 'outdated'::text, 'archived'::text])))
);

--
-- Name: cb_kb_articles_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_kb_articles_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_kb_articles_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_kb_articles_id_seq OWNED BY public.cb_kb_articles.id;

--
-- Name: cb_listings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_listings (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    kind text NOT NULL,
    author_user_id bigint,
    author_name text DEFAULT ''::text NOT NULL,
    title text NOT NULL,
    body text DEFAULT ''::text NOT NULL,
    tags text[] DEFAULT '{}'::text[] NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    reject_reason text DEFAULT ''::text NOT NULL,
    tg_message_id bigint,
    source text DEFAULT 'chat'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    category text DEFAULT ''::text NOT NULL,
    price numeric(14,2),
    currency text DEFAULT 'RUB'::text NOT NULL,
    CONSTRAINT cb_listings_kind_check CHECK ((kind = ANY (ARRAY['offer'::text, 'request'::text, 'service'::text, 'job'::text, 'project'::text, 'partnership'::text]))),
    CONSTRAINT cb_listings_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'approved'::text, 'published'::text, 'rejected'::text, 'closed'::text])))
);

--
-- Name: cb_listings_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_listings_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_listings_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_listings_id_seq OWNED BY public.cb_listings.id;

--
-- Name: cb_members; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_members (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    tg_user_id bigint NOT NULL,
    username text DEFAULT ''::text NOT NULL,
    full_name text DEFAULT ''::text NOT NULL,
    specialization text DEFAULT ''::text NOT NULL,
    interests text[] DEFAULT '{}'::text[] NOT NULL,
    company text DEFAULT ''::text NOT NULL,
    about text DEFAULT ''::text NOT NULL,
    looking_for text DEFAULT ''::text NOT NULL,
    role text DEFAULT 'member'::text NOT NULL,
    verified boolean DEFAULT false NOT NULL,
    verified_at timestamp with time zone,
    verify_note text DEFAULT ''::text NOT NULL,
    reputation integer DEFAULT 0 NOT NULL,
    messages integer DEFAULT 0 NOT NULL,
    in_chat boolean DEFAULT true NOT NULL,
    banned boolean DEFAULT false NOT NULL,
    joined_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    offers text DEFAULT ''::text NOT NULL,
    visibility text DEFAULT 'members'::text NOT NULL,
    open_to_intro boolean DEFAULT false NOT NULL,
    profile_confirmed_at timestamp with time zone,
    CONSTRAINT cb_members_role_check CHECK ((role = ANY (ARRAY['member'::text, 'expert'::text, 'partner'::text, 'moderator'::text, 'admin'::text])))
);

--
-- Name: cb_members_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_members_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_members_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_members_id_seq OWNED BY public.cb_members.id;

--
-- Name: cb_mod_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_mod_log (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    actor text DEFAULT ''::text NOT NULL,
    action text NOT NULL,
    target_user_id bigint,
    details text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cb_mod_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_mod_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_mod_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_mod_log_id_seq OWNED BY public.cb_mod_log.id;

--
-- Name: cb_open_questions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_open_questions (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    tg_thread_id bigint,
    tg_message_id bigint NOT NULL,
    bot_message_id bigint,
    asker_tg bigint NOT NULL,
    asker_name text DEFAULT ''::text NOT NULL,
    question text NOT NULL,
    share_token text NOT NULL,
    invite_link text DEFAULT ''::text NOT NULL,
    called_tg bigint[] DEFAULT '{}'::bigint[] NOT NULL,
    status text DEFAULT 'open'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    closed_at timestamp with time zone,
    CONSTRAINT cb_open_questions_status_check CHECK ((status = ANY (ARRAY['open'::text, 'answered'::text, 'dismissed'::text])))
);

--
-- Name: cb_open_questions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_open_questions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_open_questions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_open_questions_id_seq OWNED BY public.cb_open_questions.id;

--
-- Name: cb_order_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_order_events (
    id bigint NOT NULL,
    order_id bigint NOT NULL,
    actor text NOT NULL,
    from_status text DEFAULT ''::text NOT NULL,
    to_status text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    notified_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cb_order_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_order_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_order_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_order_events_id_seq OWNED BY public.cb_order_events.id;

--
-- Name: cb_orders; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_orders (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    listing_id bigint,
    buyer_tg bigint NOT NULL,
    seller_tg bigint NOT NULL,
    title text NOT NULL,
    details text DEFAULT ''::text NOT NULL,
    price numeric(14,2),
    currency text DEFAULT 'RUB'::text NOT NULL,
    status text DEFAULT 'requested'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone,
    CONSTRAINT cb_orders_check CHECK ((buyer_tg <> seller_tg)),
    CONSTRAINT cb_orders_status_check CHECK ((status = ANY (ARRAY['requested'::text, 'accepted'::text, 'in_progress'::text, 'delivered'::text, 'completed'::text, 'declined'::text, 'cancelled'::text, 'disputed'::text])))
);

--
-- Name: cb_orders_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_orders_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_orders_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_orders_id_seq OWNED BY public.cb_orders.id;

--
-- Name: cb_question_answers; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_question_answers (
    id bigint NOT NULL,
    question_id bigint NOT NULL,
    tg_message_id bigint NOT NULL,
    author_tg bigint NOT NULL,
    author_name text DEFAULT ''::text NOT NULL,
    text text NOT NULL,
    accepted boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cb_question_answers_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_question_answers_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_question_answers_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_question_answers_id_seq OWNED BY public.cb_question_answers.id;

--
-- Name: cb_question_visits; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_question_visits (
    question_id bigint NOT NULL,
    tg_user_id bigint NOT NULL,
    was_member boolean NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cb_reputation_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_reputation_events (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    from_user_id bigint NOT NULL,
    to_user_id bigint NOT NULL,
    delta integer NOT NULL,
    reason text DEFAULT ''::text NOT NULL,
    day date DEFAULT CURRENT_DATE NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cb_reputation_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_reputation_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_reputation_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_reputation_events_id_seq OWNED BY public.cb_reputation_events.id;

--
-- Name: cb_reviews; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_reviews (
    id bigint NOT NULL,
    order_id bigint NOT NULL,
    community_id bigint NOT NULL,
    author_tg bigint NOT NULL,
    target_tg bigint NOT NULL,
    stars smallint NOT NULL,
    body text DEFAULT ''::text NOT NULL,
    hidden boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT cb_reviews_stars_check CHECK (((stars >= 1) AND (stars <= 5)))
);

--
-- Name: cb_reviews_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_reviews_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_reviews_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_reviews_id_seq OWNED BY public.cb_reviews.id;

--
-- Name: cb_templates; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_templates (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    key text NOT NULL,
    title text NOT NULL,
    kind text DEFAULT 'custom'::text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    config jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cb_templates_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_templates_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_templates_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_templates_id_seq OWNED BY public.cb_templates.id;

--
-- Name: cb_translations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_translations (
    key text NOT NULL,
    lang text NOT NULL,
    payload jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cb_venture_applications; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_venture_applications (
    id bigint NOT NULL,
    venture_id bigint NOT NULL,
    role_id bigint NOT NULL,
    tg_user_id bigint NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    decided_at timestamp with time zone,
    CONSTRAINT cb_venture_applications_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'accepted'::text, 'declined'::text, 'withdrawn'::text])))
);

--
-- Name: cb_venture_applications_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_venture_applications_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_venture_applications_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_venture_applications_id_seq OWNED BY public.cb_venture_applications.id;

--
-- Name: cb_venture_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_venture_events (
    id bigint NOT NULL,
    venture_id bigint NOT NULL,
    actor text NOT NULL,
    kind text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cb_venture_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_venture_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_venture_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_venture_events_id_seq OWNED BY public.cb_venture_events.id;

--
-- Name: cb_venture_milestones; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_venture_milestones (
    id bigint NOT NULL,
    venture_id bigint NOT NULL,
    title text NOT NULL,
    due_date date,
    done_at timestamp with time zone,
    evidence text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: cb_venture_milestones_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_venture_milestones_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_venture_milestones_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_venture_milestones_id_seq OWNED BY public.cb_venture_milestones.id;

--
-- Name: cb_venture_roles; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_venture_roles (
    id bigint NOT NULL,
    venture_id bigint NOT NULL,
    title text NOT NULL,
    status text DEFAULT 'open'::text NOT NULL,
    filled_by_tg bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT cb_venture_roles_status_check CHECK ((status = ANY (ARRAY['open'::text, 'filled'::text, 'cancelled'::text])))
);

--
-- Name: cb_venture_roles_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_venture_roles_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_venture_roles_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_venture_roles_id_seq OWNED BY public.cb_venture_roles.id;

--
-- Name: cb_ventures; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_ventures (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    entity_id bigint,
    lead_tg bigint NOT NULL,
    title text NOT NULL,
    problem text DEFAULT ''::text NOT NULL,
    stage text DEFAULT 'idea'::text NOT NULL,
    visibility text DEFAULT 'members'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT cb_ventures_stage_check CHECK ((stage = ANY (ARRAY['idea'::text, 'validation'::text, 'mvp'::text, 'launch'::text, 'growth'::text, 'closed'::text]))),
    CONSTRAINT cb_ventures_visibility_check CHECK ((visibility = ANY (ARRAY['public'::text, 'members'::text, 'admins'::text])))
);

--
-- Name: cb_ventures_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_ventures_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_ventures_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_ventures_id_seq OWNED BY public.cb_ventures.id;

--
-- Name: cb_verifications; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cb_verifications (
    id bigint NOT NULL,
    community_id bigint NOT NULL,
    tg_user_id bigint NOT NULL,
    field text NOT NULL,
    value text DEFAULT ''::text NOT NULL,
    method text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    verified_by text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    revoked_at timestamp with time zone,
    revoke_reason text DEFAULT ''::text NOT NULL,
    CONSTRAINT cb_verifications_field_check CHECK ((field = ANY (ARRAY['identity'::text, 'company'::text, 'role'::text, 'skill'::text, 'other'::text]))),
    CONSTRAINT cb_verifications_method_check CHECK ((method = ANY (ARRAY['document'::text, 'call'::text, 'reference'::text, 'deal_history'::text, 'public_source'::text])))
);

--
-- Name: cb_verifications_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cb_verifications_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cb_verifications_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cb_verifications_id_seq OWNED BY public.cb_verifications.id;

--
-- Name: cf_worker_pool; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cf_worker_pool (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    worker_url text NOT NULL,
    region text DEFAULT 'auto'::text,
    status text DEFAULT 'active'::text,
    assigned_accounts integer DEFAULT 0,
    last_used_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now(),
    fail_streak integer DEFAULT 0 NOT NULL
);

--
-- Name: cf_worker_pool_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cf_worker_pool_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: cf_worker_pool_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cf_worker_pool_id_seq OWNED BY public.cf_worker_pool.id;

--
-- Name: channel_checkups; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.channel_checkups (
    id bigint NOT NULL,
    token text NOT NULL,
    user_id bigint NOT NULL,
    username text NOT NULL,
    report jsonb NOT NULL,
    snapshot jsonb NOT NULL,
    posts jsonb DEFAULT '[]'::jsonb NOT NULL,
    posts_status text DEFAULT 'pending'::text NOT NULL,
    attempts smallint DEFAULT 0 NOT NULL,
    next_try_at timestamp with time zone,
    wants_admin_at timestamp with time zone,
    import_asked_at timestamp with time zone,
    installed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT channel_checkups_posts_status_check CHECK ((posts_status = ANY (ARRAY['pending'::text, 'ready'::text, 'none'::text, 'failed'::text])))
);

--
-- Name: channel_checkups_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.channel_checkups_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: channel_checkups_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.channel_checkups_id_seq OWNED BY public.channel_checkups.id;

--
-- Name: channel_description_intents; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.channel_description_intents (
    owner_id bigint NOT NULL,
    channel_id bigint NOT NULL,
    desired text NOT NULL,
    version bigint NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT channel_description_intents_desired_check CHECK ((char_length(desired) <= 255)),
    CONSTRAINT channel_description_intents_version_check CHECK ((version > 0))
);

--
-- Name: channel_description_plans; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.channel_description_plans (
    owner_id bigint NOT NULL,
    id uuid NOT NULL,
    desired text NOT NULL,
    targets jsonb NOT NULL,
    canary_id bigint NOT NULL,
    valid_until timestamp with time zone NOT NULL,
    canary_receipt jsonb,
    remaining_receipt jsonb,
    CONSTRAINT channel_description_plans_desired_check CHECK ((char_length(desired) <= 255))
);

--
-- Name: channel_description_probe_budget; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.channel_description_probe_budget (
    owner_id bigint NOT NULL,
    bot_id bigint NOT NULL,
    blocked_until timestamp with time zone NOT NULL
);

--
-- Name: channel_dm_routes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.channel_dm_routes (
    bot_id bigint NOT NULL,
    customer_id bigint NOT NULL,
    dm_chat_id bigint NOT NULL,
    topic_id bigint NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: channel_identity_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.channel_identity_history (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    channel_id bigint NOT NULL,
    old_title text NOT NULL,
    new_title text NOT NULL,
    source text NOT NULL,
    operation_id bigint,
    reverted_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT channel_identity_history_new_title_check CHECK (((length(new_title) >= 1) AND (length(new_title) <= 128)))
);

--
-- Name: channel_identity_history_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.channel_identity_history_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: channel_identity_history_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.channel_identity_history_id_seq OWNED BY public.channel_identity_history.id;

--
-- Name: channel_member_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.channel_member_history (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    channel_id bigint NOT NULL,
    members_count integer DEFAULT 0 NOT NULL,
    captured_on date DEFAULT CURRENT_DATE NOT NULL,
    captured_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: channel_member_history_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.channel_member_history_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: channel_member_history_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.channel_member_history_id_seq OWNED BY public.channel_member_history.id;

--
-- Name: channel_members; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.channel_members (
    channel_id bigint NOT NULL,
    user_id bigint NOT NULL,
    joined_at timestamp with time zone DEFAULT now()
);

--
-- Name: channel_scheduled_posts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.channel_scheduled_posts (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    op_id bigint,
    channel_id bigint NOT NULL,
    acc_id bigint NOT NULL,
    slot_at timestamp with time zone NOT NULL,
    scheduled_msg_id bigint,
    text_head text,
    status text DEFAULT 'claimed'::text NOT NULL,
    error text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT channel_scheduled_posts_status_check CHECK ((status = ANY (ARRAY['claimed'::text, 'scheduled'::text, 'failed'::text, 'cancelled'::text])))
);

--
-- Name: channel_scheduled_posts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.channel_scheduled_posts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: channel_scheduled_posts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.channel_scheduled_posts_id_seq OWNED BY public.channel_scheduled_posts.id;

--
-- Name: channel_search_rankings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.channel_search_rankings (
    id bigint NOT NULL,
    keyword_id bigint NOT NULL,
    channel_id bigint NOT NULL,
    "position" integer,
    checked_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: channel_search_rankings_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.channel_search_rankings_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: channel_search_rankings_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.channel_search_rankings_id_seq OWNED BY public.channel_search_rankings.id;

--
-- Name: channel_tracked_keywords; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.channel_tracked_keywords (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    channel_id bigint NOT NULL,
    keyword text NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: channel_tracked_keywords_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.channel_tracked_keywords_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: channel_tracked_keywords_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.channel_tracked_keywords_id_seq OWNED BY public.channel_tracked_keywords.id;

--
-- Name: chat_invite_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.chat_invite_state (
    chat_key text NOT NULL,
    owner_id bigint NOT NULL,
    window_start timestamp with time zone,
    window_count integer DEFAULT 0 NOT NULL,
    paused_until timestamp with time zone,
    pause_reason text,
    invited_total integer DEFAULT 0 NOT NULL,
    joined_total integer DEFAULT 0 NOT NULL,
    left_total integer DEFAULT 0 NOT NULL,
    reported_total integer DEFAULT 0 NOT NULL,
    flood_hits integer DEFAULT 0 NOT NULL,
    liveness_score double precision,
    liveness_checked_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: chat_warmup_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.chat_warmup_log (
    id bigint NOT NULL,
    session_id integer NOT NULL,
    owner_id bigint NOT NULL,
    account_id bigint,
    kind text DEFAULT 'turn'::text NOT NULL,
    status text NOT NULL,
    reason text,
    text text,
    reply_to text,
    repeats integer DEFAULT 1 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: chat_warmup_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.chat_warmup_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: chat_warmup_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.chat_warmup_log_id_seq OWNED BY public.chat_warmup_log.id;

--
-- Name: chat_warmup_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.chat_warmup_sessions (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    chat_ref text NOT NULL,
    chat_id bigint,
    account_ids bigint[] DEFAULT '{}'::bigint[] NOT NULL,
    mode text DEFAULT 'mixed'::text NOT NULL,
    topics text,
    intensity text DEFAULT 'normal'::text NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    last_run_at timestamp with time zone,
    last_speaker bigint,
    last_seen_msg bigint DEFAULT 0 NOT NULL,
    messages_sent integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now(),
    lang text DEFAULT 'ru'::text NOT NULL,
    active_from smallint,
    active_to smallint,
    daily_limit integer DEFAULT 0 NOT NULL,
    per_account_daily integer DEFAULT 0 NOT NULL,
    reply_len text DEFAULT 'short'::text NOT NULL,
    react_pct smallint DEFAULT 28 NOT NULL,
    ends_at timestamp with time zone,
    max_messages integer DEFAULT 0 NOT NULL,
    addressed_acc bigint,
    CONSTRAINT chat_warmup_sessions_active_from_check CHECK (((active_from >= 0) AND (active_from <= 23))),
    CONSTRAINT chat_warmup_sessions_active_to_check CHECK (((active_to >= 0) AND (active_to <= 23))),
    CONSTRAINT chat_warmup_sessions_react_pct_check CHECK (((react_pct >= 0) AND (react_pct <= 60)))
);

--
-- Name: chat_warmup_sessions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.chat_warmup_sessions_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: chat_warmup_sessions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.chat_warmup_sessions_id_seq OWNED BY public.chat_warmup_sessions.id;

--
-- Name: chatlist_folders; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.chatlist_folders (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    acc_id bigint,
    title text NOT NULL,
    chat_ids bigint[] DEFAULT '{}'::bigint[] NOT NULL,
    chat_count integer DEFAULT 0 NOT NULL,
    filter_id integer,
    invite_link text,
    invite_slug text,
    status text DEFAULT 'draft'::text NOT NULL,
    error text,
    instance_id bigint,
    join_count integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: chatlist_folders_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.chatlist_folders_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: chatlist_folders_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.chatlist_folders_id_seq OWNED BY public.chatlist_folders.id;

--
-- Name: client_profile_grants; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.client_profile_grants (
    telegram_user_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    granted_at timestamp with time zone DEFAULT now() NOT NULL,
    revoked_at timestamp with time zone
);

--
-- Name: client_profiles; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.client_profiles (
    telegram_user_id bigint NOT NULL,
    data jsonb DEFAULT '{}'::jsonb NOT NULL,
    editing_until timestamp with time zone,
    editing_bot_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    offered_at timestamp with time zone
);

--
-- Name: clone_adapt_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.clone_adapt_history (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    source_bot_id bigint NOT NULL,
    target_bot_id bigint NOT NULL,
    fields text NOT NULL,
    status text NOT NULL,
    details text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    op_id bigint,
    changes jsonb,
    settings jsonb
);

--
-- Name: clone_adapt_history_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.clone_adapt_history_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: clone_adapt_history_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.clone_adapt_history_id_seq OWNED BY public.clone_adapt_history.id;

--
-- Name: clusters; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.clusters (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: clusters_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.clusters_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: clusters_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.clusters_id_seq OWNED BY public.clusters.id;

--
-- Name: commission_ledger; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.commission_ledger (
    id bigint NOT NULL,
    referrer_id bigint NOT NULL,
    referred_id bigint NOT NULL,
    payment_amount numeric(10,4) NOT NULL,
    commission_pct numeric(5,2) NOT NULL,
    commission_usd numeric(10,4) NOT NULL,
    status text DEFAULT 'pending'::text,
    created_at timestamp with time zone DEFAULT now(),
    paid_at timestamp with time zone
);

--
-- Name: commission_ledger_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.commission_ledger_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: commission_ledger_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.commission_ledger_id_seq OWNED BY public.commission_ledger.id;

--
-- Name: community_channels; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.community_channels (
    id bigint NOT NULL,
    node_id bigint NOT NULL,
    tg_topic_id integer NOT NULL,
    name text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: community_channels_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.community_channels_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: community_channels_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.community_channels_id_seq OWNED BY public.community_channels.id;

--
-- Name: community_node_members; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.community_node_members (
    id bigint NOT NULL,
    node_id bigint NOT NULL,
    account_id bigint NOT NULL,
    role character varying(16) DEFAULT 'member'::character varying NOT NULL,
    joined_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: community_node_members_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.community_node_members_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: community_node_members_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.community_node_members_id_seq OWNED BY public.community_node_members.id;

--
-- Name: community_nodes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.community_nodes (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    tg_chat_id bigint NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: community_nodes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.community_nodes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: community_nodes_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.community_nodes_id_seq OWNED BY public.community_nodes.id;

--
-- Name: competitors; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.competitors (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    username text NOT NULL,
    label text,
    channel_id bigint,
    last_members integer,
    last_checked timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    prev_members integer
);

--
-- Name: competitors_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.competitors_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: competitors_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.competitors_id_seq OWNED BY public.competitors.id;

--
-- Name: compliance_audit; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.compliance_audit (
    id bigint NOT NULL,
    user_id bigint,
    account_id bigint,
    op_type text NOT NULL,
    op_id bigint,
    params_hash text,
    outcome text DEFAULT 'unknown'::text NOT NULL,
    hmac_sig text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: compliance_audit_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.compliance_audit_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: compliance_audit_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.compliance_audit_id_seq OWNED BY public.compliance_audit.id;

--
-- Name: consent_campaign_joins; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.consent_campaign_joins (
    campaign_id bigint NOT NULL,
    user_id bigint NOT NULL,
    approved_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: consent_campaign_recipients; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.consent_campaign_recipients (
    campaign_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    chat_id bigint NOT NULL,
    user_id bigint NOT NULL,
    bot_id bigint NOT NULL
);

--
-- Name: consent_campaigns; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.consent_campaigns (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    chat_id bigint NOT NULL,
    chat_title text,
    link_bot_id bigint NOT NULL,
    invite_link text NOT NULL,
    message_text text NOT NULL,
    op_ids jsonb DEFAULT '[]'::jsonb NOT NULL,
    recipients integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: consent_campaigns_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.consent_campaigns_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: consent_campaigns_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.consent_campaigns_id_seq OWNED BY public.consent_campaigns.id;

--
-- Name: consent_contacts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.consent_contacts (
    owner_id bigint NOT NULL,
    target text NOT NULL,
    source text NOT NULL,
    consented_at timestamp with time zone,
    batch_id text NOT NULL,
    imported_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: contact_bulk_ops; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.contact_bulk_ops (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    op_type text NOT NULL,
    contact_ids uuid[] NOT NULL,
    params jsonb DEFAULT '{}'::jsonb,
    status text DEFAULT 'pending'::text,
    result jsonb DEFAULT '{}'::jsonb,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: contact_bulk_ops_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.contact_bulk_ops_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: contact_bulk_ops_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.contact_bulk_ops_id_seq OWNED BY public.contact_bulk_ops.id;

--
-- Name: contact_conflicts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.contact_conflicts (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    contact_id uuid NOT NULL,
    field_name text NOT NULL,
    source_a_id integer,
    value_a text,
    source_b_id integer,
    value_b text,
    resolution text DEFAULT 'pending'::text,
    resolved_value text,
    resolved_by bigint,
    resolved_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: contact_conflicts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.contact_conflicts_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: contact_conflicts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.contact_conflicts_id_seq OWNED BY public.contact_conflicts.id;

--
-- Name: contact_crm; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.contact_crm (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    contact_id uuid NOT NULL,
    stage text DEFAULT 'lead'::text,
    deal_value real DEFAULT 0,
    currency text DEFAULT 'USD'::text,
    last_interaction_at timestamp with time zone,
    last_interaction_type text,
    last_message_preview text,
    next_reminder_at timestamp with time zone,
    next_reminder_text text,
    assigned_to bigint,
    custom_fields jsonb DEFAULT '{}'::jsonb,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now(),
    reminder_sent_at timestamp with time zone
);

--
-- Name: contact_crm_activity; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.contact_crm_activity (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    contact_id uuid NOT NULL,
    activity_type text NOT NULL,
    description text,
    metadata jsonb DEFAULT '{}'::jsonb,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: contact_crm_activity_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.contact_crm_activity_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: contact_crm_activity_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.contact_crm_activity_id_seq OWNED BY public.contact_crm_activity.id;

--
-- Name: contact_crm_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.contact_crm_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: contact_crm_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.contact_crm_id_seq OWNED BY public.contact_crm.id;

--
-- Name: contact_export_jobs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.contact_export_jobs (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    format text DEFAULT 'csv'::text NOT NULL,
    filter_params jsonb DEFAULT '{}'::jsonb,
    status text DEFAULT 'pending'::text,
    file_url text,
    record_count integer DEFAULT 0,
    created_at timestamp with time zone DEFAULT now(),
    finished_at timestamp with time zone
);

--
-- Name: contact_export_jobs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.contact_export_jobs_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: contact_export_jobs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.contact_export_jobs_id_seq OWNED BY public.contact_export_jobs.id;

--
-- Name: contact_group_members; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.contact_group_members (
    group_id bigint NOT NULL,
    contact_id uuid NOT NULL
);

--
-- Name: contact_groups; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.contact_groups (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    color text,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: contact_groups_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.contact_groups_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: contact_groups_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.contact_groups_id_seq OWNED BY public.contact_groups.id;

--
-- Name: contact_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.contact_history (
    id bigint NOT NULL,
    contact_id uuid NOT NULL,
    owner_id bigint NOT NULL,
    action text NOT NULL,
    field_name text,
    old_value text,
    new_value text,
    source text DEFAULT 'user'::text,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: contact_history_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.contact_history_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: contact_history_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.contact_history_id_seq OWNED BY public.contact_history.id;

--
-- Name: contact_identity_graph; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.contact_identity_graph (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    contact_id uuid NOT NULL,
    identity_type text NOT NULL,
    identity_value text NOT NULL,
    is_primary boolean DEFAULT false,
    confidence real DEFAULT 1.0,
    source text DEFAULT 'sync'::text,
    verified boolean DEFAULT false,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: contact_identity_graph_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.contact_identity_graph_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: contact_identity_graph_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.contact_identity_graph_id_seq OWNED BY public.contact_identity_graph.id;

--
-- Name: contact_opt_out; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.contact_opt_out (
    owner_id bigint NOT NULL,
    target text NOT NULL,
    reason text,
    source text DEFAULT 'manual'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: contact_relationships; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.contact_relationships (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    contact_a_id uuid NOT NULL,
    contact_b_id uuid NOT NULL,
    relationship_type text DEFAULT 'mutual_group'::text NOT NULL,
    strength real DEFAULT 0.5,
    shared_groups text[],
    shared_channels text[],
    shared_accounts integer[],
    metadata jsonb DEFAULT '{}'::jsonb,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now()
);

--
-- Name: contact_relationships_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.contact_relationships_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: contact_relationships_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.contact_relationships_id_seq OWNED BY public.contact_relationships.id;

--
-- Name: contact_smart_tags; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.contact_smart_tags (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    contact_id uuid NOT NULL,
    tag text NOT NULL,
    source text DEFAULT 'rule'::text,
    confidence real DEFAULT 1.0,
    rule_id integer,
    applied_at timestamp with time zone DEFAULT now()
);

--
-- Name: contact_smart_tags_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.contact_smart_tags_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: contact_smart_tags_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.contact_smart_tags_id_seq OWNED BY public.contact_smart_tags.id;

--
-- Name: contact_sources; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.contact_sources (
    id bigint NOT NULL,
    contact_id uuid NOT NULL,
    account_id bigint NOT NULL,
    local_name text,
    first_seen_at timestamp with time zone DEFAULT now(),
    last_synced_at timestamp with time zone,
    status text DEFAULT 'active'::text
);

--
-- Name: contact_sources_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.contact_sources_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: contact_sources_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.contact_sources_id_seq OWNED BY public.contact_sources.id;

--
-- Name: contact_sync_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.contact_sync_log (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    account_id bigint NOT NULL,
    sync_type text NOT NULL,
    contacts_synced integer DEFAULT 0,
    contacts_created integer DEFAULT 0,
    contacts_updated integer DEFAULT 0,
    contacts_merged integer DEFAULT 0,
    duration_ms integer,
    error_message text,
    started_at timestamp with time zone DEFAULT now(),
    finished_at timestamp with time zone
);

--
-- Name: contact_sync_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.contact_sync_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: contact_sync_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.contact_sync_log_id_seq OWNED BY public.contact_sync_log.id;

--
-- Name: contact_sync_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.contact_sync_state (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    account_id integer NOT NULL,
    last_full_sync_at timestamp with time zone,
    last_partial_sync_at timestamp with time zone,
    total_contacts integer DEFAULT 0,
    pending_changes integer DEFAULT 0,
    sync_status text DEFAULT 'idle'::text,
    last_error text,
    sync_config jsonb DEFAULT '{}'::jsonb,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now()
);

--
-- Name: contact_sync_state_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.contact_sync_state_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: contact_sync_state_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.contact_sync_state_id_seq OWNED BY public.contact_sync_state.id;

--
-- Name: contact_versions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.contact_versions (
    id integer NOT NULL,
    contact_id uuid NOT NULL,
    owner_id bigint NOT NULL,
    version_num integer NOT NULL,
    snapshot jsonb NOT NULL,
    changed_fields text[],
    changed_by text DEFAULT 'sync'::text,
    change_summary text,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: contact_versions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.contact_versions_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: contact_versions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.contact_versions_id_seq OWNED BY public.contact_versions.id;

--
-- Name: content_meshes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.content_meshes (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    source_channel text,
    source_account_id bigint,
    last_post_id bigint DEFAULT 0,
    delay_minutes integer DEFAULT 30 NOT NULL,
    append_text text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: content_meshes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.content_meshes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: content_meshes_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.content_meshes_id_seq OWNED BY public.content_meshes.id;

--
-- Name: content_performance; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.content_performance (
    id bigint NOT NULL,
    bot_id bigint NOT NULL,
    message_id bigint,
    content_type character varying(32),
    views integer DEFAULT 0,
    reactions integer DEFAULT 0,
    forwards integer DEFAULT 0,
    replies integer DEFAULT 0,
    publish_hour integer,
    publish_weekday integer,
    engagement_rate double precision GENERATED ALWAYS AS (
CASE
    WHEN (views > 0) THEN (((reactions + forwards))::double precision / (views)::double precision)
    ELSE (0)::double precision
END) STORED,
    published_at timestamp with time zone DEFAULT now()
);

--
-- Name: content_performance_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.content_performance_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: content_performance_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.content_performance_id_seq OWNED BY public.content_performance.id;

--
-- Name: copilot_feedback; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.copilot_feedback (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    action_id text NOT NULL,
    kind text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT copilot_feedback_kind_check CHECK ((kind = ANY (ARRAY['opened'::text, 'applied'::text, 'snoozed'::text])))
);

--
-- Name: copilot_feedback_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.copilot_feedback_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: copilot_feedback_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.copilot_feedback_id_seq OWNED BY public.copilot_feedback.id;

--
-- Name: crm_activity; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_activity (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    deal_id integer,
    note text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: crm_activity_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.crm_activity_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: crm_activity_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.crm_activity_id_seq OWNED BY public.crm_activity.id;

--
-- Name: crm_aftercare_marks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_aftercare_marks (
    owner_id bigint NOT NULL,
    contact_id uuid NOT NULL,
    kind text NOT NULL,
    ref text NOT NULL,
    quote text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT crm_aftercare_marks_kind_check CHECK ((kind = ANY (ARRAY['check'::text, 'review'::text, 'unhappy'::text])))
);

--
-- Name: crm_big_leads; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_big_leads (
    owner_id bigint NOT NULL,
    bot_id bigint NOT NULL,
    chat_id bigint NOT NULL,
    quote text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: crm_contacts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_contacts (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    tg_user_id bigint NOT NULL,
    username text,
    first_name text,
    last_name text,
    phone text,
    tags text[] DEFAULT '{}'::text[],
    notes text,
    source text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: crm_contacts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.crm_contacts_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: crm_contacts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.crm_contacts_id_seq OWNED BY public.crm_contacts.id;

--
-- Name: crm_deals; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_deals (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    title text NOT NULL,
    contact text,
    stage text DEFAULT 'lead'::text NOT NULL,
    value numeric(14,2) DEFAULT 0,
    notes text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    currency text,
    CONSTRAINT crm_deals_stage_check CHECK ((stage = ANY (ARRAY['new'::text, 'contacted'::text, 'qualified'::text, 'won'::text, 'lost'::text])))
);

--
-- Name: crm_deals_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.crm_deals_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: crm_deals_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.crm_deals_id_seq OWNED BY public.crm_deals.id;

--
-- Name: crm_holdout_exposure; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_holdout_exposure (
    owner_id bigint NOT NULL,
    feature text NOT NULL,
    telegram_user_id bigint NOT NULL,
    arm text NOT NULL,
    first_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT crm_holdout_exposure_arm_check CHECK ((arm = ANY (ARRAY['on'::text, 'off'::text])))
);

--
-- Name: crm_inbound_alert_outbox; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_inbound_alert_outbox (
    owner_id bigint NOT NULL,
    pending_count smallint DEFAULT 0 NOT NULL,
    pending_attempts smallint DEFAULT 0 NOT NULL,
    due_at timestamp with time zone,
    last_claim_at timestamp with time zone,
    claim_token uuid,
    claim_authorized boolean DEFAULT false NOT NULL,
    claim_count smallint DEFAULT 0 NOT NULL,
    claim_attempts smallint DEFAULT 0 NOT NULL,
    claim_expires_at timestamp with time zone,
    CONSTRAINT crm_inbound_alert_outbox_check CHECK (((pending_count = 0) = (due_at IS NULL))),
    CONSTRAINT crm_inbound_alert_outbox_check1 CHECK (((claim_token IS NULL) = (claim_count = 0))),
    CONSTRAINT crm_inbound_alert_outbox_check2 CHECK (((claim_token IS NULL) = (claim_expires_at IS NULL))),
    CONSTRAINT crm_inbound_alert_outbox_check3 CHECK (((NOT claim_authorized) OR (claim_token IS NOT NULL))),
    CONSTRAINT crm_inbound_alert_outbox_claim_attempts_check CHECK (((claim_attempts >= 0) AND (claim_attempts <= 3))),
    CONSTRAINT crm_inbound_alert_outbox_claim_count_check CHECK (((claim_count >= 0) AND (claim_count <= 100))),
    CONSTRAINT crm_inbound_alert_outbox_owner_id_check CHECK ((owner_id > 0)),
    CONSTRAINT crm_inbound_alert_outbox_pending_attempts_check CHECK (((pending_attempts >= 0) AND (pending_attempts <= 3))),
    CONSTRAINT crm_inbound_alert_outbox_pending_count_check CHECK (((pending_count >= 0) AND (pending_count <= 100)))
);

--
-- Name: crm_life_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_life_events (
    owner_id bigint NOT NULL,
    contact_id uuid NOT NULL,
    kind text NOT NULL,
    month integer NOT NULL,
    day integer NOT NULL,
    quote text,
    noted_year integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT crm_life_events_day_check CHECK (((day >= 1) AND (day <= 31))),
    CONSTRAINT crm_life_events_kind_check CHECK ((kind = ANY (ARRAY['birthday'::text, 'anniversary'::text]))),
    CONSTRAINT crm_life_events_month_check CHECK (((month >= 1) AND (month <= 12)))
);

--
-- Name: crm_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_links (
    endpoint_id bigint NOT NULL,
    local_key text NOT NULL,
    owner_id bigint NOT NULL,
    contact_ext_id text,
    deal_ext_id text,
    last_stage text,
    last_price numeric(14,2),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: crm_morning_plans; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_morning_plans (
    owner_id bigint NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    sent_on date,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: crm_pace_snaps; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_pace_snaps (
    owner_id bigint NOT NULL,
    month date NOT NULL,
    currency text DEFAULT ''::text NOT NULL,
    estimate bigint NOT NULL,
    made_day integer NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: crm_promise_scans; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_promise_scans (
    owner_id bigint NOT NULL,
    contact_id uuid NOT NULL,
    scanned_until timestamp with time zone NOT NULL,
    scanned_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: crm_promises; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_promises (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    contact_id uuid NOT NULL,
    who text NOT NULL,
    text text NOT NULL,
    due_at timestamp with time zone,
    status text DEFAULT 'open'::text NOT NULL,
    source text DEFAULT 'manual'::text NOT NULL,
    quote text,
    fingerprint text NOT NULL,
    notified_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT crm_promises_source_check CHECK ((source = ANY (ARRAY['manual'::text, 'ai'::text]))),
    CONSTRAINT crm_promises_status_check CHECK ((status = ANY (ARRAY['open'::text, 'check'::text, 'done'::text, 'cancelled'::text]))),
    CONSTRAINT crm_promises_who_check CHECK ((who = ANY (ARRAY['us'::text, 'client'::text])))
);

--
-- Name: crm_promises_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.crm_promises_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: crm_promises_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.crm_promises_id_seq OWNED BY public.crm_promises.id;

--
-- Name: crm_reply_nudges; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_reply_nudges (
    owner_id bigint NOT NULL,
    source text NOT NULL,
    conv_id bigint NOT NULL,
    last_in_at timestamp with time zone NOT NULL,
    sent_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT crm_reply_nudges_source_check CHECK ((source = ANY (ARRAY['relay'::text, 'vault'::text])))
);

--
-- Name: crm_sales_books; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_sales_books (
    owner_id bigint NOT NULL,
    month date NOT NULL,
    sent_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: crm_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_settings (
    owner_id bigint NOT NULL,
    reply_target_min integer DEFAULT 15 NOT NULL,
    minute_cost numeric,
    minute_cost_currency text,
    minutes_per_reply numeric DEFAULT 2 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    reply_nudge boolean DEFAULT true NOT NULL,
    holdout_pct integer DEFAULT 10 NOT NULL,
    unhappy_alert boolean DEFAULT true NOT NULL,
    sales_book boolean DEFAULT true NOT NULL,
    CONSTRAINT crm_settings_holdout_pct_check CHECK (((holdout_pct >= 0) AND (holdout_pct <= 30))),
    CONSTRAINT crm_settings_minute_cost_check CHECK (((minute_cost IS NULL) OR (minute_cost >= (0)::numeric))),
    CONSTRAINT crm_settings_minutes_per_reply_check CHECK (((minutes_per_reply > (0)::numeric) AND (minutes_per_reply <= (120)::numeric))),
    CONSTRAINT crm_settings_reply_target_min_check CHECK (((reply_target_min >= 1) AND (reply_target_min <= 1440)))
);

--
-- Name: crm_sites; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_sites (
    owner_id bigint NOT NULL,
    slug text NOT NULL,
    published boolean DEFAULT false NOT NULL,
    published_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: crm_stage_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_stage_history (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    deal_kind text NOT NULL,
    deal_key text NOT NULL,
    from_stage text,
    to_stage text NOT NULL,
    deal_value numeric(14,2),
    currency text,
    changed_at timestamp with time zone DEFAULT now() NOT NULL,
    backfilled boolean DEFAULT false NOT NULL,
    CONSTRAINT crm_stage_history_deal_kind_check CHECK ((deal_kind = ANY (ARRAY['contact'::text, 'deal'::text])))
);

--
-- Name: crm_stage_history_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.crm_stage_history_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: crm_stage_history_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.crm_stage_history_id_seq OWNED BY public.crm_stage_history.id;

--
-- Name: crm_step_templates; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_step_templates (
    owner_id bigint NOT NULL,
    situation text NOT NULL,
    action text NOT NULL,
    message text NOT NULL,
    uses integer DEFAULT 1 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: crm_weekly_digests; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_weekly_digests (
    owner_id bigint NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    sent_week date,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    mentor boolean DEFAULT true NOT NULL
);

--
-- Name: crm_wishes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crm_wishes (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    contact_id uuid NOT NULL,
    item text NOT NULL,
    kind text DEFAULT 'other'::text NOT NULL,
    want_price numeric,
    notify boolean DEFAULT false NOT NULL,
    quote text,
    status text DEFAULT 'open'::text NOT NULL,
    fingerprint text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT crm_wishes_kind_check CHECK ((kind = ANY (ARRAY['missing'::text, 'variant'::text, 'price'::text, 'other'::text]))),
    CONSTRAINT crm_wishes_status_check CHECK ((status = ANY (ARRAY['open'::text, 'done'::text, 'dropped'::text])))
);

--
-- Name: crm_wishes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.crm_wishes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: crm_wishes_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.crm_wishes_id_seq OWNED BY public.crm_wishes.id;

--
-- Name: crosspost_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crosspost_links (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    source_channel_id bigint NOT NULL,
    target_channel_id bigint NOT NULL,
    account_id bigint,
    enabled boolean DEFAULT true NOT NULL,
    last_msg_id bigint DEFAULT 0 NOT NULL,
    forwarded_total bigint DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_run_at timestamp with time zone
);

--
-- Name: crosspost_links_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.crosspost_links_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: crosspost_links_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.crosspost_links_id_seq OWNED BY public.crosspost_links.id;

--
-- Name: daughter_groups; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.daughter_groups (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    mother_ref text NOT NULL,
    group_ref text NOT NULL,
    channel_id bigint NOT NULL,
    access_hash bigint DEFAULT 0 NOT NULL,
    creator_account_id bigint NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    burn_reason text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    burned_at timestamp with time zone
);

--
-- Name: daughter_groups_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.daughter_groups_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: daughter_groups_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.daughter_groups_id_seq OWNED BY public.daughter_groups.id;

--
-- Name: deal_pact_drafts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.deal_pact_drafts (
    token text NOT NULL,
    owner_id bigint NOT NULL,
    item text,
    qty integer,
    unit_cents bigint,
    total_cents bigint,
    currency text,
    due_date date,
    quote text,
    answer text,
    used_at timestamp with time zone,
    used_by bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT deal_pact_drafts_answer_check CHECK ((answer = ANY (ARRAY['y'::text, 'n'::text])))
);

--
-- Name: deal_pacts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.deal_pacts (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    contact_id uuid NOT NULL,
    peer_user_id bigint,
    source text DEFAULT 'vault'::text NOT NULL,
    quote text NOT NULL,
    quote_at timestamp with time zone,
    who text DEFAULT 'client'::text NOT NULL,
    qty integer,
    unit_cents bigint,
    total_cents bigint,
    currency text,
    due_date date,
    status text DEFAULT 'proposed'::text NOT NULL,
    token text NOT NULL,
    fingerprint text NOT NULL,
    sent_bot_id bigint,
    owner_confirmed_at timestamp with time zone,
    sent_at timestamp with time zone,
    client_confirmed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    us_promise_id bigint,
    CONSTRAINT deal_pacts_source_check CHECK ((source = ANY (ARRAY['bot'::text, 'relay'::text, 'vault'::text, 'manual'::text]))),
    CONSTRAINT deal_pacts_status_check CHECK ((status = ANY (ARRAY['proposed'::text, 'confirmed'::text, 'sent'::text, 'agreed'::text, 'declined'::text, 'dismissed'::text]))),
    CONSTRAINT deal_pacts_who_check CHECK ((who = ANY (ARRAY['us'::text, 'client'::text])))
);

--
-- Name: deal_pacts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.deal_pacts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: deal_pacts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.deal_pacts_id_seq OWNED BY public.deal_pacts.id;

--
-- Name: deep_link_visits; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.deep_link_visits (
    id integer NOT NULL,
    link_id integer NOT NULL,
    user_id bigint NOT NULL,
    visited_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: deep_link_visits_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.deep_link_visits_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: deep_link_visits_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.deep_link_visits_id_seq OWNED BY public.deep_link_visits.id;

--
-- Name: deploy_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.deploy_log (
    id bigint NOT NULL,
    build text NOT NULL,
    commit_sha text,
    commit_msg text,
    branch text,
    notified boolean DEFAULT false,
    deployed_at timestamp with time zone DEFAULT now()
);

--
-- Name: deploy_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.deploy_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: deploy_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.deploy_log_id_seq OWNED BY public.deploy_log.id;

--
-- Name: device_pairings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.device_pairings (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    code text,
    code_expires_at timestamp with time zone,
    token_fp text,
    device_label text DEFAULT ''::text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    paired_at timestamp with time zone,
    last_seen_at timestamp with time zone,
    revoked_at timestamp with time zone
);

--
-- Name: device_pairings_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.device_pairings_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: device_pairings_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.device_pairings_id_seq OWNED BY public.device_pairings.id;

--
-- Name: direct_invite_contracts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.direct_invite_contracts (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    intent_key text NOT NULL,
    digest text NOT NULL,
    body text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: direct_invite_contracts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.direct_invite_contracts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: direct_invite_contracts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.direct_invite_contracts_id_seq OWNED BY public.direct_invite_contracts.id;

--
-- Name: direct_invite_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.direct_invite_events (
    contract_id bigint NOT NULL,
    seq integer NOT NULL,
    kind text NOT NULL,
    at bigint NOT NULL,
    body text NOT NULL,
    prev_hash text NOT NULL,
    hash text NOT NULL
);

--
-- Name: discovered_bots; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.discovered_bots (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    acc_id bigint,
    username text NOT NULL,
    linked_bot_id bigint,
    first_seen timestamp with time zone DEFAULT now() NOT NULL,
    last_seen timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: discovered_bots_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.discovered_bots_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: discovered_bots_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.discovered_bots_id_seq OWNED BY public.discovered_bots.id;

--
-- Name: dm_campaign_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.dm_campaign_log (
    id bigint NOT NULL,
    campaign_id bigint NOT NULL,
    account_id integer,
    tg_user_id bigint NOT NULL,
    status text DEFAULT 'sent'::text,
    error_msg text,
    sent_at timestamp with time zone DEFAULT now(),
    username text
);

--
-- Name: dm_campaign_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.dm_campaign_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: dm_campaign_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.dm_campaign_log_id_seq OWNED BY public.dm_campaign_log.id;

--
-- Name: dm_campaigns; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.dm_campaigns (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    text_template text NOT NULL,
    target_type text DEFAULT 'bot_users'::text NOT NULL,
    target_id bigint,
    status text DEFAULT 'draft'::text,
    sent_count integer DEFAULT 0,
    fail_count integer DEFAULT 0,
    total_targets integer DEFAULT 0,
    created_at timestamp with time zone DEFAULT now(),
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    params jsonb DEFAULT '{}'::jsonb
);

--
-- Name: dm_campaigns_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.dm_campaigns_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: dm_campaigns_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.dm_campaigns_id_seq OWNED BY public.dm_campaigns.id;

--
-- Name: ecosystem_bots; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ecosystem_bots (
    ecosystem_id bigint NOT NULL,
    bot_id bigint NOT NULL,
    added_at timestamp with time zone DEFAULT now()
);

--
-- Name: ecosystem_channels; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ecosystem_channels (
    ecosystem_id bigint NOT NULL,
    channel_id bigint NOT NULL,
    added_at timestamp with time zone DEFAULT now()
);

--
-- Name: ecosystem_dna; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ecosystem_dna (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    dna_type text NOT NULL,
    description text DEFAULT ''::text,
    template_data jsonb DEFAULT '{}'::jsonb NOT NULL,
    is_public boolean DEFAULT false,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: ecosystem_dna_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.ecosystem_dna_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: ecosystem_dna_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.ecosystem_dna_id_seq OWNED BY public.ecosystem_dna.id;

--
-- Name: ecosystem_drift_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ecosystem_drift_log (
    id bigint NOT NULL,
    ecosystem_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    drift_type text NOT NULL,
    object_type text,
    object_id bigint,
    description text NOT NULL,
    suggested_fix text,
    auto_fixable boolean DEFAULT false,
    resolved boolean DEFAULT false,
    resolved_at timestamp with time zone,
    detected_at timestamp with time zone DEFAULT now()
);

--
-- Name: ecosystem_drift_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.ecosystem_drift_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: ecosystem_drift_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.ecosystem_drift_log_id_seq OWNED BY public.ecosystem_drift_log.id;

--
-- Name: ecosystem_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ecosystem_events (
    id bigint NOT NULL,
    ecosystem_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    event_type text NOT NULL,
    severity text DEFAULT 'info'::text,
    title text NOT NULL,
    details jsonb DEFAULT '{}'::jsonb,
    object_type text,
    object_id bigint,
    occurred_at timestamp with time zone DEFAULT now()
);

--
-- Name: ecosystem_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.ecosystem_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: ecosystem_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.ecosystem_events_id_seq OWNED BY public.ecosystem_events.id;

--
-- Name: ecosystem_global_presence; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ecosystem_global_presence (
    ecosystem_id bigint NOT NULL,
    plan_id bigint NOT NULL,
    added_at timestamp with time zone DEFAULT now()
);

--
-- Name: ecosystem_members; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ecosystem_members (
    id bigint NOT NULL,
    ecosystem_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    object_type text NOT NULL,
    object_id bigint NOT NULL,
    role text DEFAULT 'member'::text,
    added_at timestamp with time zone DEFAULT now()
);

--
-- Name: ecosystem_members_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.ecosystem_members_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: ecosystem_members_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.ecosystem_members_id_seq OWNED BY public.ecosystem_members.id;

--
-- Name: ecosystems; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ecosystems (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    description text DEFAULT ''::text,
    ecosystem_type text DEFAULT 'custom'::text,
    status text DEFAULT 'active'::text,
    health_score double precision DEFAULT 1.0,
    stability_score double precision DEFAULT 1.0,
    reliability_score double precision DEFAULT 1.0,
    recovery_score double precision DEFAULT 1.0,
    growth_score double precision DEFAULT 0.0,
    pressure_score integer DEFAULT 0,
    risk_level text DEFAULT 'low'::text,
    region text,
    meta jsonb DEFAULT '{}'::jsonb,
    dna_id bigint,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now()
);

--
-- Name: ecosystems_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.ecosystems_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: ecosystems_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.ecosystems_id_seq OWNED BY public.ecosystems.id;

--
-- Name: entity_behavioral_score; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.entity_behavioral_score (
    owner_id bigint NOT NULL,
    entity_type text NOT NULL,
    entity_id bigint NOT NULL,
    attention_score numeric(5,2) DEFAULT 0 NOT NULL,
    habit_score numeric(5,2) DEFAULT 0 NOT NULL,
    ecosystem_score numeric(5,2) DEFAULT 0 NOT NULL,
    decay_rate numeric(5,4) DEFAULT 0 NOT NULL,
    last_reentry_at timestamp with time zone,
    reentry_count integer DEFAULT 0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: entity_follow_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.entity_follow_events (
    id bigint NOT NULL,
    follow_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    entity_id bigint NOT NULL,
    change_type text NOT NULL,
    old_username text,
    new_username text,
    old_name text,
    new_name text,
    detected_at timestamp with time zone DEFAULT now() NOT NULL,
    notified boolean DEFAULT false NOT NULL
);

--
-- Name: entity_follow_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.entity_follow_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: entity_follow_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.entity_follow_events_id_seq OWNED BY public.entity_follow_events.id;

--
-- Name: entity_follows; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.entity_follows (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    entity_id bigint NOT NULL,
    entity_type text NOT NULL,
    label text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_checked_at timestamp with time zone,
    CONSTRAINT entity_follows_entity_type_check CHECK ((entity_type = ANY (ARRAY['user'::text, 'bot'::text, 'channel'::text, 'group'::text, 'supergroup'::text])))
);

--
-- Name: entity_follows_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.entity_follows_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: entity_follows_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.entity_follows_id_seq OWNED BY public.entity_follows.id;

--
-- Name: entity_last_known; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.entity_last_known (
    entity_id bigint NOT NULL,
    entity_type text NOT NULL,
    username text,
    display_name text,
    first_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: entity_name_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.entity_name_history (
    id bigint NOT NULL,
    entity_id bigint NOT NULL,
    entity_type text NOT NULL,
    username text,
    display_name text,
    seen_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT entity_name_history_entity_type_check CHECK ((entity_type = ANY (ARRAY['user'::text, 'bot'::text, 'channel'::text, 'group'::text, 'supergroup'::text])))
);

--
-- Name: entity_name_history_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.entity_name_history_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: entity_name_history_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.entity_name_history_id_seq OWNED BY public.entity_name_history.id;

--
-- Name: entity_radar_stats; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.entity_radar_stats (
    entity_id bigint NOT NULL,
    entity_type text NOT NULL,
    first_seen_at timestamp with time zone NOT NULL,
    last_seen_at timestamp with time zone NOT NULL,
    distinct_chats integer DEFAULT 0 NOT NULL,
    total_sightings integer DEFAULT 0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: error_reports; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.error_reports (
    id integer NOT NULL,
    user_id bigint NOT NULL,
    description text NOT NULL,
    screenshot_id text,
    screenshot_path text,
    device_info jsonb,
    context jsonb,
    status character varying(20) DEFAULT 'new'::character varying NOT NULL,
    assignee_id bigint,
    notes text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: error_reports_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.error_reports_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: error_reports_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.error_reports_id_seq OWNED BY public.error_reports.id;

--
-- Name: executor_lease; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.executor_lease (
    id smallint DEFAULT 1 NOT NULL,
    worker_id text NOT NULL,
    role text DEFAULT 'all'::text NOT NULL,
    acquired_at timestamp with time zone DEFAULT now() NOT NULL,
    renewed_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    CONSTRAINT executor_lease_id_check CHECK ((id = 1))
);

--
-- Name: experiment_assignments; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.experiment_assignments (
    id integer NOT NULL,
    bot_id bigint NOT NULL,
    user_id bigint NOT NULL,
    experiment_id integer NOT NULL,
    variant_id integer NOT NULL,
    converted boolean DEFAULT false NOT NULL,
    assigned_at timestamp with time zone DEFAULT now() NOT NULL,
    converted_at timestamp with time zone
);

--
-- Name: experiment_assignments_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.experiment_assignments_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: experiment_assignments_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.experiment_assignments_id_seq OWNED BY public.experiment_assignments.id;

--
-- Name: experiment_variants; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.experiment_variants (
    id integer NOT NULL,
    experiment_id integer NOT NULL,
    name text NOT NULL,
    content text NOT NULL,
    weight integer DEFAULT 50 NOT NULL,
    impressions integer DEFAULT 0 NOT NULL,
    conversions integer DEFAULT 0 NOT NULL
);

--
-- Name: experiment_variants_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.experiment_variants_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: experiment_variants_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.experiment_variants_id_seq OWNED BY public.experiment_variants.id;

--
-- Name: experiments; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.experiments (
    id integer NOT NULL,
    bot_id bigint NOT NULL,
    name text NOT NULL,
    experiment_type text DEFAULT 'start_message'::text NOT NULL,
    status text DEFAULT 'draft'::text NOT NULL,
    winner_variant_id integer,
    min_sample_size integer DEFAULT 100 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    started_at timestamp with time zone,
    ended_at timestamp with time zone,
    CONSTRAINT experiments_experiment_type_check CHECK ((experiment_type = ANY (ARRAY['start_message'::text, 'auto_reply'::text, 'funnel'::text]))),
    CONSTRAINT experiments_status_check CHECK ((status = ANY (ARRAY['draft'::text, 'active'::text, 'paused'::text, 'completed'::text])))
);

--
-- Name: experiments_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.experiments_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: experiments_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.experiments_id_seq OWNED BY public.experiments.id;

--
-- Name: factory_launch_receipts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.factory_launch_receipts (
    owner_id bigint NOT NULL,
    request_id uuid NOT NULL,
    op_type text NOT NULL,
    payload_sha256 text NOT NULL,
    op_id integer,
    resource_count integer NOT NULL,
    CONSTRAINT factory_launch_receipts_op_type_check CHECK ((op_type = ANY (ARRAY['bulk_create_channels'::text, 'bot_factory'::text])))
);

--
-- Name: farm_account_pace; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.farm_account_pace (
    acc_id bigint NOT NULL,
    kind text NOT NULL,
    owner_id bigint NOT NULL,
    day date DEFAULT CURRENT_DATE NOT NULL,
    done_today integer DEFAULT 0 NOT NULL,
    learned_cap integer,
    flood_until timestamp with time zone,
    last_action_at timestamp with time zone,
    exhausted boolean DEFAULT false NOT NULL,
    CONSTRAINT farm_account_pace_kind_check CHECK ((kind = ANY (ARRAY['channel'::text, 'group'::text, 'bot'::text, 'transfer'::text])))
);

--
-- Name: farm_catalogue_bookmarks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.farm_catalogue_bookmarks (
    owner_id bigint NOT NULL,
    resource_id bigint NOT NULL,
    pinned_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: farm_create_jobs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.farm_create_jobs (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    kind text NOT NULL,
    requested integer NOT NULL,
    profile_id bigint,
    account_ids bigint[] DEFAULT '{}'::bigint[] NOT NULL,
    title_base text DEFAULT ''::text NOT NULL,
    daily_cap integer DEFAULT 25 NOT NULL,
    concurrency integer DEFAULT 5 NOT NULL,
    make_public boolean DEFAULT false NOT NULL,
    with_discussion boolean DEFAULT false NOT NULL,
    with_avatar boolean DEFAULT true NOT NULL,
    created_count integer DEFAULT 0 NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    review_id text,
    resource_description text,
    resource_short_info text,
    CONSTRAINT farm_create_jobs_concurrency_check CHECK (((concurrency >= 1) AND (concurrency <= 50))),
    CONSTRAINT farm_create_jobs_daily_cap_check CHECK (((daily_cap >= 1) AND (daily_cap <= 200))),
    CONSTRAINT farm_create_jobs_kind_check CHECK ((kind = ANY (ARRAY['channel'::text, 'group'::text, 'bot'::text]))),
    CONSTRAINT farm_create_jobs_requested_check CHECK ((requested > 0)),
    CONSTRAINT farm_create_jobs_status_check CHECK ((status = ANY (ARRAY['active'::text, 'paused'::text, 'done'::text, 'cancelled'::text])))
);

--
-- Name: farm_create_jobs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.farm_create_jobs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: farm_create_jobs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.farm_create_jobs_id_seq OWNED BY public.farm_create_jobs.id;

--
-- Name: farm_digest_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.farm_digest_log (
    owner_id bigint NOT NULL,
    day date NOT NULL,
    sent_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: farm_order_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.farm_order_items (
    id bigint NOT NULL,
    order_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    resource_id bigint NOT NULL,
    recipient_id bigint,
    status text DEFAULT 'planned'::text NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    next_attempt_at timestamp with time zone DEFAULT now() NOT NULL,
    invite_link text,
    error text,
    started_at timestamp with time zone,
    transferred_at timestamp with time zone,
    confirmed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT farm_order_items_status_check CHECK ((status = ANY (ARRAY['planned'::text, 'awaiting_join'::text, 'transferring'::text, 'transferred'::text, 'confirmed'::text, 'failed'::text, 'released'::text])))
);

--
-- Name: farm_order_items_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.farm_order_items_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: farm_order_items_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.farm_order_items_id_seq OWNED BY public.farm_order_items.id;

--
-- Name: farm_order_recipients; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.farm_order_recipients (
    id bigint NOT NULL,
    order_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    username text NOT NULL,
    tg_user_id bigint,
    quota integer DEFAULT 0 NOT NULL,
    is_full boolean DEFAULT false NOT NULL,
    last_received_at timestamp with time zone
);

--
-- Name: farm_order_recipients_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.farm_order_recipients_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: farm_order_recipients_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.farm_order_recipients_id_seq OWNED BY public.farm_order_recipients.id;

--
-- Name: farm_orders; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.farm_orders (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    kind text NOT NULL,
    quantity integer NOT NULL,
    min_age_days integer DEFAULT 21 NOT NULL,
    pace text DEFAULT 'careful'::text NOT NULL,
    per_recipient_cap integer DEFAULT 450 NOT NULL,
    auto_fill boolean DEFAULT true NOT NULL,
    status text DEFAULT 'running'::text NOT NULL,
    stop_reason text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    only_ready boolean DEFAULT false NOT NULL,
    CONSTRAINT farm_orders_kind_check CHECK ((kind = ANY (ARRAY['channel'::text, 'group'::text, 'bot'::text]))),
    CONSTRAINT farm_orders_min_age_days_check CHECK ((min_age_days >= 21)),
    CONSTRAINT farm_orders_pace_check CHECK ((pace = ANY (ARRAY['careful'::text, 'normal'::text, 'fast'::text]))),
    CONSTRAINT farm_orders_quantity_check CHECK ((quantity > 0)),
    CONSTRAINT farm_orders_status_check CHECK ((status = ANY (ARRAY['running'::text, 'paused'::text, 'stopped'::text, 'done'::text, 'cancelled'::text])))
);

--
-- Name: farm_orders_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.farm_orders_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: farm_orders_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.farm_orders_id_seq OWNED BY public.farm_orders.id;

--
-- Name: farm_post_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.farm_post_log (
    id bigint NOT NULL,
    resource_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    slot_at timestamp with time zone NOT NULL,
    posted_at timestamp with time zone,
    source text DEFAULT ''::text NOT NULL,
    msg_id bigint,
    text_head text,
    ok boolean,
    error text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    scheduled boolean DEFAULT false NOT NULL,
    scheduled_msg_id bigint
);

--
-- Name: farm_post_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.farm_post_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: farm_post_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.farm_post_log_id_seq OWNED BY public.farm_post_log.id;

--
-- Name: farm_profiles; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.farm_profiles (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    preset text DEFAULT 'medium'::text NOT NULL,
    topic text DEFAULT ''::text NOT NULL,
    ai_prompt text DEFAULT ''::text NOT NULL,
    ai_share smallint DEFAULT 50 NOT NULL,
    activity text DEFAULT 'normal'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    schedule_days smallint DEFAULT 0 NOT NULL,
    purpose text,
    language text DEFAULT 'ru'::text NOT NULL,
    backup_admin boolean,
    CONSTRAINT farm_profiles_activity_check CHECK ((activity = ANY (ARRAY['off'::text, 'low'::text, 'normal'::text, 'high'::text]))),
    CONSTRAINT farm_profiles_ai_share_check CHECK (((ai_share >= 0) AND (ai_share <= 100))),
    CONSTRAINT farm_profiles_preset_check CHECK ((preset = ANY (ARRAY['slow'::text, 'medium'::text, 'fast'::text]))),
    CONSTRAINT farm_profiles_schedule_days_check CHECK (((schedule_days >= 0) AND (schedule_days <= 60)))
);

--
-- Name: farm_profiles_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.farm_profiles_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: farm_profiles_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.farm_profiles_id_seq OWNED BY public.farm_profiles.id;

--
-- Name: farm_resources; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.farm_resources (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    kind text NOT NULL,
    status text DEFAULT 'creating'::text NOT NULL,
    job_id bigint,
    job_slot integer,
    profile_id bigint,
    creator_acc_id bigint,
    tg_id bigint,
    access_hash bigint,
    title text DEFAULT ''::text NOT NULL,
    username text,
    bot_token_enc text,
    bot_username text,
    about text DEFAULT ''::text NOT NULL,
    invite_link text,
    decorated boolean DEFAULT false NOT NULL,
    discussion_tg_id bigint,
    backup_acc_id bigint,
    member_acc_ids bigint[] DEFAULT '{}'::bigint[] NOT NULL,
    target_members integer DEFAULT 0 NOT NULL,
    host_resource_id bigint,
    alive_checked_at timestamp with time zone,
    readiness smallint DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    ready_at timestamp with time zone,
    next_post_at timestamp with time zone,
    last_post_at timestamp with time zone,
    posts_total integer DEFAULT 0 NOT NULL,
    post_fail_streak integer DEFAULT 0 NOT NULL,
    last_error text,
    order_id bigint,
    recipient text,
    transferred_at timestamp with time zone,
    confirmed_at timestamp with time zone,
    creator_left boolean DEFAULT false NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT farm_resources_kind_check CHECK ((kind = ANY (ARRAY['channel'::text, 'group'::text, 'bot'::text]))),
    CONSTRAINT farm_resources_status_check CHECK ((status = ANY (ARRAY['creating'::text, 'warming'::text, 'ready'::text, 'reserved'::text, 'transferring'::text, 'transferred'::text, 'confirmed'::text, 'failed'::text])))
);

--
-- Name: farm_resources_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.farm_resources_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: farm_resources_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.farm_resources_id_seq OWNED BY public.farm_resources.id;

--
-- Name: farm_templates; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.farm_templates (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    profile_id bigint NOT NULL,
    body text NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    used_count integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: farm_templates_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.farm_templates_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: farm_templates_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.farm_templates_id_seq OWNED BY public.farm_templates.id;

--
-- Name: fleet_pacing_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.fleet_pacing_events (
    id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    action_type text DEFAULT ''::text NOT NULL,
    ok boolean DEFAULT false NOT NULL,
    flood boolean DEFAULT false NOT NULL,
    ban boolean DEFAULT false NOT NULL,
    worker_id text
);

--
-- Name: fleet_pacing_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.fleet_pacing_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: fleet_pacing_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.fleet_pacing_events_id_seq OWNED BY public.fleet_pacing_events.id;

--
-- Name: fleet_safety; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.fleet_safety (
    owner_id bigint NOT NULL,
    careful boolean DEFAULT false NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    careful_strength text DEFAULT 'normal'::text NOT NULL,
    daily_dm_cap integer DEFAULT 0 NOT NULL,
    radar boolean DEFAULT true NOT NULL,
    warm_paths boolean DEFAULT true NOT NULL,
    camouflage boolean DEFAULT true NOT NULL
);

--
-- Name: flow_definitions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.flow_definitions (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text DEFAULT ''::text NOT NULL,
    graph jsonb DEFAULT '{"edges": [], "nodes": []}'::jsonb NOT NULL,
    is_active boolean DEFAULT false NOT NULL,
    revision integer DEFAULT 1 NOT NULL,
    inbound_token text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: flow_definitions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.flow_definitions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: flow_definitions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.flow_definitions_id_seq OWNED BY public.flow_definitions.id;

--
-- Name: flow_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.flow_runs (
    id bigint NOT NULL,
    flow_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    status text DEFAULT 'running'::text NOT NULL,
    trigger_node text DEFAULT ''::text NOT NULL,
    trigger_kind text DEFAULT ''::text NOT NULL,
    trigger_event_id bigint,
    is_test boolean DEFAULT false NOT NULL,
    graph_snapshot jsonb DEFAULT '{}'::jsonb NOT NULL,
    queue jsonb DEFAULT '[]'::jsonb NOT NULL,
    ctx jsonb DEFAULT '{}'::jsonb NOT NULL,
    node_log jsonb DEFAULT '[]'::jsonb NOT NULL,
    steps integer DEFAULT 0 NOT NULL,
    error text,
    next_run_at timestamp with time zone,
    claimed_until timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    CONSTRAINT flow_runs_status_check CHECK ((status = ANY (ARRAY['running'::text, 'waiting'::text, 'done'::text, 'failed'::text, 'cancelled'::text])))
);

--
-- Name: flow_runs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.flow_runs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: flow_runs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.flow_runs_id_seq OWNED BY public.flow_runs.id;

--
-- Name: free_op_usage; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.free_op_usage (
    owner_id bigint NOT NULL,
    month date NOT NULL,
    used integer DEFAULT 0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: funnel_steps; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.funnel_steps (
    id integer NOT NULL,
    funnel_id integer NOT NULL,
    step_order integer NOT NULL,
    message_text text NOT NULL,
    delay_minutes integer DEFAULT 0 NOT NULL
);

--
-- Name: funnel_steps_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.funnel_steps_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: funnel_steps_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.funnel_steps_id_seq OWNED BY public.funnel_steps.id;

--
-- Name: funnel_subscriptions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.funnel_subscriptions (
    id bigint NOT NULL,
    funnel_id integer NOT NULL,
    user_id bigint NOT NULL,
    current_step integer DEFAULT 0 NOT NULL,
    next_send_at timestamp with time zone DEFAULT now() NOT NULL,
    completed boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone,
    conversion_recorded boolean DEFAULT false,
    dropped boolean DEFAULT false NOT NULL,
    workflow_run_id bigint
);

--
-- Name: funnel_subscriptions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.funnel_subscriptions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: funnel_subscriptions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.funnel_subscriptions_id_seq OWNED BY public.funnel_subscriptions.id;

--
-- Name: funnels; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.funnels (
    id integer NOT NULL,
    bot_id bigint NOT NULL,
    name text NOT NULL,
    trigger_type text NOT NULL,
    keyword text,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    entered_count integer DEFAULT 0 NOT NULL,
    completed_count integer DEFAULT 0 NOT NULL,
    dropped_count integer DEFAULT 0 NOT NULL,
    CONSTRAINT funnels_trigger_type_check CHECK ((trigger_type = ANY (ARRAY['start'::text, 'keyword'::text, 'join'::text])))
);

--
-- Name: funnels_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.funnels_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: funnels_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.funnels_id_seq OWNED BY public.funnels.id;

--
-- Name: fx_rates; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.fx_rates (
    currency text NOT NULL,
    rub_per_unit numeric NOT NULL,
    fetched_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT fx_rates_rub_per_unit_check CHECK ((rub_per_unit > (0)::numeric))
);

--
-- Name: geo_channel_series; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.geo_channel_series (
    owner_id bigint NOT NULL,
    family text NOT NULL,
    anchor_id integer NOT NULL,
    revision text NOT NULL,
    waves jsonb NOT NULL,
    status text NOT NULL,
    cursor integer DEFAULT 0 NOT NULL,
    current_op_id bigint,
    due_at timestamp with time zone DEFAULT now() NOT NULL,
    reason text,
    CONSTRAINT geo_channel_series_status_check CHECK ((status = ANY (ARRAY['active'::text, 'held'::text, 'stopped'::text, 'done'::text])))
);

--
-- Name: geo_project_bindings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.geo_project_bindings (
    project_id bigint NOT NULL,
    address text NOT NULL,
    kind text NOT NULL,
    source text NOT NULL,
    target_id integer,
    object_id bigint,
    last_state text,
    last_stage text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT geo_project_bindings_check CHECK ((num_nonnulls(target_id, object_id) = 1)),
    CONSTRAINT geo_project_bindings_kind_check CHECK ((kind = ANY (ARRAY['channel'::text, 'group'::text, 'bot'::text]))),
    CONSTRAINT geo_project_bindings_source_check CHECK ((source = ANY (ARRAY['launch'::text, 'adopt'::text, 'import'::text])))
);

--
-- Name: geo_project_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.geo_project_events (
    id bigint NOT NULL,
    project_id bigint NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    stage text NOT NULL,
    address text,
    source text NOT NULL,
    text text NOT NULL,
    detail jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT geo_project_events_stage_check CHECK ((stage = ANY (ARRAY['intent'::text, 'approval'::text, 'queued'::text, 'partial'::text, 'error'::text, 'unknown'::text, 'actual'::text, 'void'::text])))
);

--
-- Name: geo_project_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.geo_project_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: geo_project_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.geo_project_events_id_seq OWNED BY public.geo_project_events.id;

--
-- Name: geo_project_plans; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.geo_project_plans (
    id bigint NOT NULL,
    project_id bigint NOT NULL,
    version_no integer NOT NULL,
    digest text NOT NULL,
    facts jsonb NOT NULL,
    addresses jsonb NOT NULL,
    status text DEFAULT 'approved'::text NOT NULL,
    void_reason text,
    gp_plan_ids integer[] DEFAULT '{}'::integer[] NOT NULL,
    approved_at timestamp with time zone DEFAULT now() NOT NULL,
    launched_at timestamp with time zone,
    edits jsonb DEFAULT '[]'::jsonb NOT NULL,
    CONSTRAINT geo_project_plans_status_check CHECK ((status = ANY (ARRAY['approved'::text, 'launched'::text, 'void'::text])))
);

--
-- Name: geo_project_plans_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.geo_project_plans_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: geo_project_plans_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.geo_project_plans_id_seq OWNED BY public.geo_project_plans.id;

--
-- Name: geo_project_versions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.geo_project_versions (
    project_id bigint NOT NULL,
    version_no integer NOT NULL,
    design jsonb NOT NULL,
    digest text NOT NULL,
    source text DEFAULT 'edit'::text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    restored_from integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: geo_projects; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.geo_projects (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    head_no integer DEFAULT 1 NOT NULL,
    request_key text NOT NULL,
    archived_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: geo_projects_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.geo_projects_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: geo_projects_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.geo_projects_id_seq OWNED BY public.geo_projects.id;

--
-- Name: ghost_action_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ghost_action_log (
    id bigint NOT NULL,
    ghost_profile_id bigint NOT NULL,
    account_id bigint NOT NULL,
    action_type text NOT NULL,
    target text,
    result text NOT NULL,
    error_msg text,
    executed_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: ghost_action_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.ghost_action_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: ghost_action_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.ghost_action_log_id_seq OWNED BY public.ghost_action_log.id;

--
-- Name: ghost_profiles; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ghost_profiles (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    account_id bigint NOT NULL,
    personality text DEFAULT 'ghost'::text NOT NULL,
    active_hours_start integer DEFAULT 9 NOT NULL,
    active_hours_end integer DEFAULT 23 NOT NULL,
    daily_cap integer DEFAULT 8 NOT NULL,
    cooldown_minutes integer DEFAULT 60 NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: ghost_profiles_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.ghost_profiles_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: ghost_profiles_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.ghost_profiles_id_seq OWNED BY public.ghost_profiles.id;

--
-- Name: gift_inventory; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.gift_inventory (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    account_id bigint NOT NULL,
    gift_id text NOT NULL,
    gift_type text NOT NULL,
    slug text,
    stars_cost integer,
    is_transferable boolean DEFAULT true,
    is_premium boolean DEFAULT false,
    is_unique boolean DEFAULT false,
    is_limited boolean DEFAULT false,
    limited_count integer,
    first_owner boolean DEFAULT false,
    generation integer,
    added_at timestamp with time zone DEFAULT now(),
    last_seen_at timestamp with time zone DEFAULT now()
);

--
-- Name: gift_inventory_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.gift_inventory_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: gift_inventory_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.gift_inventory_id_seq OWNED BY public.gift_inventory.id;

--
-- Name: gift_recipients; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.gift_recipients (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    username text,
    user_id bigint,
    is_main_admin boolean DEFAULT false,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now()
);

--
-- Name: gift_recipients_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.gift_recipients_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: gift_recipients_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.gift_recipients_id_seq OWNED BY public.gift_recipients.id;

--
-- Name: gift_transfer_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.gift_transfer_items (
    id bigint NOT NULL,
    plan_id bigint NOT NULL,
    inventory_id bigint NOT NULL,
    account_id bigint NOT NULL,
    gift_id text NOT NULL,
    gift_type text NOT NULL,
    stars_cost integer DEFAULT 0,
    status text DEFAULT 'pending'::text NOT NULL,
    error_message text,
    error_code text,
    is_retryable boolean DEFAULT true,
    retry_count integer DEFAULT 0,
    max_retries integer DEFAULT 3,
    transferred_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now()
);

--
-- Name: gift_transfer_items_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.gift_transfer_items_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: gift_transfer_items_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.gift_transfer_items_id_seq OWNED BY public.gift_transfer_items.id;

--
-- Name: gift_transfer_ops; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.gift_transfer_ops (
    id bigint NOT NULL,
    plan_id bigint NOT NULL,
    operation_id bigint NOT NULL,
    total_items integer DEFAULT 0,
    transferred integer DEFAULT 0,
    failed integer DEFAULT 0,
    skipped integer DEFAULT 0,
    pending_confirmation integer DEFAULT 0,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now(),
    completed_at timestamp with time zone
);

--
-- Name: gift_transfer_ops_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.gift_transfer_ops_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: gift_transfer_ops_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.gift_transfer_ops_id_seq OWNED BY public.gift_transfer_ops.id;

--
-- Name: gift_transfer_plans; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.gift_transfer_plans (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text,
    recipient_username text,
    recipient_user_id bigint,
    recipient_name text,
    payment_source text NOT NULL,
    payment_method_id bigint,
    status text DEFAULT 'pending'::text NOT NULL,
    total_gifts integer DEFAULT 0,
    selected_gifts integer DEFAULT 0,
    estimated_cost bigint DEFAULT 0,
    actual_cost bigint DEFAULT 0,
    error_message text,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now(),
    completed_at timestamp with time zone
);

--
-- Name: gift_transfer_plans_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.gift_transfer_plans_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: gift_transfer_plans_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.gift_transfer_plans_id_seq OWNED BY public.gift_transfer_plans.id;

--
-- Name: gift_transfer_reports; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.gift_transfer_reports (
    id bigint NOT NULL,
    plan_id bigint NOT NULL,
    operation_id bigint,
    owner_id bigint NOT NULL,
    total_gifts_found integer DEFAULT 0,
    total_selected integer DEFAULT 0,
    transferred integer DEFAULT 0,
    failed integer DEFAULT 0,
    skipped integer DEFAULT 0,
    pending_confirmation integer DEFAULT 0,
    total_cost bigint DEFAULT 0,
    currency text DEFAULT 'stars'::text,
    recipient_username text,
    recipient_user_id bigint,
    recipient_name text,
    accounts_used integer DEFAULT 0,
    accounts_data jsonb,
    error_summary jsonb,
    retryable_failures jsonb,
    non_retryable jsonb,
    next_actions jsonb,
    created_at timestamp with time zone DEFAULT now(),
    completed_at timestamp with time zone
);

--
-- Name: gift_transfer_reports_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.gift_transfer_reports_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: gift_transfer_reports_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.gift_transfer_reports_id_seq OWNED BY public.gift_transfer_reports.id;

--
-- Name: global_presence_plans; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.global_presence_plans (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    asset_type text DEFAULT 'channel'::text NOT NULL,
    template_id integer,
    name_pattern text NOT NULL,
    username_pattern text,
    geo_selection jsonb DEFAULT '{}'::jsonb NOT NULL,
    account_selection jsonb DEFAULT '{}'::jsonb NOT NULL,
    safety_settings jsonb DEFAULT '{"safe_mode": true}'::jsonb NOT NULL,
    status text DEFAULT 'draft'::text NOT NULL,
    op_id integer,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now(),
    ecosystem_id bigint,
    project_name text,
    roles jsonb,
    levels jsonb,
    name_pool jsonb,
    username_pool jsonb,
    about_pool jsonb,
    avatar_style text,
    plan_seed bigint
);

--
-- Name: global_presence_plans_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.global_presence_plans_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: global_presence_plans_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.global_presence_plans_id_seq OWNED BY public.global_presence_plans.id;

--
-- Name: global_presence_targets; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.global_presence_targets (
    id integer NOT NULL,
    plan_id integer NOT NULL,
    country text,
    country_code text,
    region text,
    city text,
    city_slug text,
    language text,
    timezone text,
    asset_type text DEFAULT 'channel'::text NOT NULL,
    planned_name text,
    planned_username text,
    selected_account_id integer,
    status text DEFAULT 'pending'::text NOT NULL,
    result_asset_id bigint,
    error_message text,
    retryable boolean DEFAULT true,
    created_at timestamp with time zone DEFAULT now(),
    role text,
    level text,
    planned_about text,
    avatar_seed bigint,
    avatar_style text,
    final_username text,
    avatar_applied boolean DEFAULT false NOT NULL
);

--
-- Name: global_presence_targets_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.global_presence_targets_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: global_presence_targets_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.global_presence_targets_id_seq OWNED BY public.global_presence_targets.id;

--
-- Name: graph_edges; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.graph_edges (
    id bigint NOT NULL,
    from_node bigint NOT NULL,
    to_node bigint NOT NULL,
    edge_type text NOT NULL,
    weight double precision DEFAULT 1.0 NOT NULL,
    first_seen timestamp with time zone DEFAULT now() NOT NULL,
    last_seen timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: graph_edges_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.graph_edges_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: graph_edges_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.graph_edges_id_seq OWNED BY public.graph_edges.id;

--
-- Name: graph_nodes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.graph_nodes (
    id bigint NOT NULL,
    entity_id text NOT NULL,
    entity_type text DEFAULT 'channel'::text NOT NULL,
    title text,
    username text,
    member_count integer DEFAULT 0 NOT NULL,
    first_seen timestamp with time zone DEFAULT now() NOT NULL,
    last_seen timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: graph_nodes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.graph_nodes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: graph_nodes_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.graph_nodes_id_seq OWNED BY public.graph_nodes.id;

--
-- Name: growth_actions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.growth_actions (
    id bigint NOT NULL,
    goal_id bigint,
    owner_id bigint NOT NULL,
    action_type character varying(64),
    description text,
    outcome character varying(32),
    delta_value bigint DEFAULT 0,
    executed_at timestamp with time zone DEFAULT now()
);

--
-- Name: growth_actions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.growth_actions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: growth_actions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.growth_actions_id_seq OWNED BY public.growth_actions.id;

--
-- Name: growth_asset_goals; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.growth_asset_goals (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    asset_kind text NOT NULL,
    asset_id bigint NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    baseline integer NOT NULL,
    target integer NOT NULL,
    started_on date DEFAULT CURRENT_DATE NOT NULL,
    deadline date NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    reached_on date,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT growth_asset_goals_asset_kind_check CHECK ((asset_kind = ANY (ARRAY['channel'::text, 'bot'::text]))),
    CONSTRAINT growth_asset_goals_status_check CHECK ((status = ANY (ARRAY['active'::text, 'done'::text, 'archived'::text])))
);

--
-- Name: growth_asset_goals_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.growth_asset_goals_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: growth_asset_goals_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.growth_asset_goals_id_seq OWNED BY public.growth_asset_goals.id;

--
-- Name: growth_content_seeds; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.growth_content_seeds (
    id integer NOT NULL,
    content_type text NOT NULL,
    title text NOT NULL,
    template text NOT NULL,
    deployed_count integer DEFAULT 0,
    is_active boolean DEFAULT true,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: growth_content_seeds_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.growth_content_seeds_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: growth_content_seeds_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.growth_content_seeds_id_seq OWNED BY public.growth_content_seeds.id;

--
-- Name: growth_goals; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.growth_goals (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    description text NOT NULL,
    target_metric character varying(64) NOT NULL,
    target_value bigint NOT NULL,
    current_value bigint DEFAULT 0,
    deadline_at timestamp with time zone,
    status character varying(20) DEFAULT 'active'::character varying,
    strategy character varying(32) DEFAULT 'balanced'::character varying,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now(),
    target_entity_type character varying(20) DEFAULT 'bot'::character varying,
    target_entity_id bigint,
    target_entity_label text
);

--
-- Name: growth_goals_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.growth_goals_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: growth_goals_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.growth_goals_id_seq OWNED BY public.growth_goals.id;

--
-- Name: growth_reports; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.growth_reports (
    id bigint NOT NULL,
    goal_id bigint,
    owner_id bigint NOT NULL,
    report_date date DEFAULT CURRENT_DATE,
    progress_pct double precision DEFAULT 0,
    actions_count integer DEFAULT 0,
    delta_value bigint DEFAULT 0,
    ai_commentary text,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: growth_reports_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.growth_reports_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: growth_reports_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.growth_reports_id_seq OWNED BY public.growth_reports.id;

--
-- Name: growth_schedule; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.growth_schedule (
    id integer NOT NULL,
    user_id bigint NOT NULL,
    seed_id integer,
    interval_h integer DEFAULT 24 NOT NULL,
    next_run_at timestamp with time zone DEFAULT now() NOT NULL,
    last_run_at timestamp with time zone,
    total_sent integer DEFAULT 0,
    is_active boolean DEFAULT true,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: growth_schedule_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.growth_schedule_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: growth_schedule_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.growth_schedule_id_seq OWNED BY public.growth_schedule.id;

--
-- Name: growth_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.growth_settings (
    user_id bigint NOT NULL,
    watermark_enabled boolean DEFAULT false,
    updated_at timestamp with time zone DEFAULT now()
);

--
-- Name: guard_captcha_pending; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.guard_captcha_pending (
    chat_id bigint NOT NULL,
    user_id bigint NOT NULL,
    captcha_msg_id bigint DEFAULT 0,
    expires_at timestamp with time zone NOT NULL,
    action text DEFAULT 'kick'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: guard_chats; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.guard_chats (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    chat_id bigint NOT NULL,
    title text DEFAULT ''::text,
    username text DEFAULT ''::text,
    is_active boolean DEFAULT true NOT NULL,
    settings jsonb DEFAULT '{}'::jsonb NOT NULL,
    added_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: guard_chats_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.guard_chats_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: guard_chats_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.guard_chats_id_seq OWNED BY public.guard_chats.id;

--
-- Name: guard_service_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.guard_service_messages (
    chat_id bigint NOT NULL,
    message_id bigint NOT NULL,
    sent_at timestamp with time zone NOT NULL,
    CONSTRAINT guard_service_messages_message_id_check CHECK ((message_id > 0))
);

--
-- Name: guard_warnings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.guard_warnings (
    chat_id bigint NOT NULL,
    user_id bigint NOT NULL,
    warns integer DEFAULT 0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: host_offerings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.host_offerings (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    kind text DEFAULT 'server'::text NOT NULL,
    title text NOT NULL,
    description text,
    specs jsonb,
    region text,
    price_usd numeric(12,2) DEFAULT 0 NOT NULL,
    period text DEFAULT 'month'::text NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    allow_device_compute boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now()
);

--
-- Name: host_offerings_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.host_offerings_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: host_offerings_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.host_offerings_id_seq OWNED BY public.host_offerings.id;

--
-- Name: host_rentals; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.host_rentals (
    id bigint NOT NULL,
    offering_id bigint NOT NULL,
    tenant_id bigint NOT NULL,
    provider_id bigint NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    period text DEFAULT 'month'::text NOT NULL,
    units integer DEFAULT 1 NOT NULL,
    price_usd numeric(12,2) DEFAULT 0 NOT NULL,
    started_at timestamp with time zone,
    ends_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now()
);

--
-- Name: host_rentals_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.host_rentals_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: host_rentals_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.host_rentals_id_seq OWNED BY public.host_rentals.id;

--
-- Name: host_server_access; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.host_server_access (
    user_id bigint NOT NULL,
    purchased_at timestamp with time zone DEFAULT now(),
    payment_ref text,
    granted_by bigint
);

--
-- Name: immunity_policy; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.immunity_policy (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    op_type text,
    signature text,
    action text NOT NULL,
    reason text NOT NULL,
    until timestamp with time zone NOT NULL,
    auto boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: immunity_policy_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.immunity_policy_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: immunity_policy_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.immunity_policy_id_seq OWNED BY public.immunity_policy.id;

--
-- Name: immunity_rules; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.immunity_rules (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    match jsonb NOT NULL,
    action text DEFAULT 'throttle'::text NOT NULL,
    source text DEFAULT 'manual'::text NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    cooldown_sec integer DEFAULT 3600 NOT NULL,
    note text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: immunity_rules_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.immunity_rules_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: immunity_rules_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.immunity_rules_id_seq OWNED BY public.immunity_rules.id;

--
-- Name: immunity_signatures; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.immunity_signatures (
    signature text NOT NULL,
    owner_id bigint NOT NULL,
    deaths_1h integer DEFAULT 0 NOT NULL,
    deaths_24h integer DEFAULT 0 NOT NULL,
    exposures_24h integer DEFAULT 0 NOT NULL,
    death_rate numeric DEFAULT 0 NOT NULL,
    threat_level text DEFAULT 'calm'::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: inactivity_alerts_sent; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.inactivity_alerts_sent (
    id bigint NOT NULL,
    bot_id bigint NOT NULL,
    chat_id bigint NOT NULL,
    rule_id bigint NOT NULL,
    sent_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: inactivity_alerts_sent_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.inactivity_alerts_sent_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: inactivity_alerts_sent_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.inactivity_alerts_sent_id_seq OWNED BY public.inactivity_alerts_sent.id;

--
-- Name: inbox_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.inbox_messages (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    account_id bigint NOT NULL,
    peer_user_id bigint NOT NULL,
    peer_name text,
    peer_username text,
    msg_id bigint NOT NULL,
    text_enc text,
    msg_date timestamp with time zone DEFAULT now() NOT NULL,
    is_read boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    crm_inbound_alert_processed boolean DEFAULT false NOT NULL
);

--
-- Name: inbox_messages_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.inbox_messages_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: inbox_messages_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.inbox_messages_id_seq OWNED BY public.inbox_messages.id;

--
-- Name: infra_memory_accounts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.infra_memory_accounts (
    account_id bigint NOT NULL,
    action_type text NOT NULL,
    successes integer DEFAULT 0 NOT NULL,
    failures integer DEFAULT 0 NOT NULL,
    last_success_at timestamp with time zone,
    last_failure_at timestamp with time zone,
    last_errors text[] DEFAULT '{}'::text[] NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    avg_duration_s double precision DEFAULT 0 NOT NULL
);

--
-- Name: infra_memory_proxies; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.infra_memory_proxies (
    proxy_url text NOT NULL,
    action_type text NOT NULL,
    successes integer DEFAULT 0 NOT NULL,
    failures integer DEFAULT 0 NOT NULL,
    avg_latency_ms double precision DEFAULT 0 NOT NULL,
    last_success_at timestamp with time zone,
    last_failure_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: infra_pressure_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.infra_pressure_cache (
    owner_id bigint NOT NULL,
    pressure_score integer DEFAULT 0 NOT NULL,
    breakdown text DEFAULT '{}'::text NOT NULL,
    computed_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: infrastructure_alerts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.infrastructure_alerts (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    alert_type text DEFAULT 'general'::text NOT NULL,
    severity text DEFAULT 'warning'::text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    target_type text,
    target_id bigint,
    metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    first_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    resolved_at timestamp with time zone
);

--
-- Name: infrastructure_alerts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.infrastructure_alerts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: infrastructure_alerts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.infrastructure_alerts_id_seq OWNED BY public.infrastructure_alerts.id;

--
-- Name: instagram_accounts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.instagram_accounts (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    kind text NOT NULL,
    username text NOT NULL,
    instagram_id text,
    token_enc text,
    status text DEFAULT 'active'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    token_issued_at timestamp with time zone,
    token_expires_at timestamp with time zone,
    token_refreshed_at timestamp with time zone,
    CONSTRAINT instagram_accounts_check CHECK (((kind <> 'professional'::text) OR (instagram_id IS NOT NULL))),
    CONSTRAINT instagram_accounts_kind_check CHECK ((kind = ANY (ARRAY['personal'::text, 'professional'::text]))),
    CONSTRAINT instagram_accounts_status_check CHECK ((status = ANY (ARRAY['active'::text, 'disconnected'::text])))
);

--
-- Name: instagram_accounts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.instagram_accounts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: instagram_accounts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.instagram_accounts_id_seq OWNED BY public.instagram_accounts.id;

--
-- Name: instagram_contact_segments; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.instagram_contact_segments (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    filters jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT instagram_contact_segments_filters_check CHECK ((jsonb_typeof(filters) = 'object'::text)),
    CONSTRAINT instagram_contact_segments_name_check CHECK (((char_length(name) >= 1) AND (char_length(name) <= 80)))
);

--
-- Name: instagram_contact_segments_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.instagram_contact_segments_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: instagram_contact_segments_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.instagram_contact_segments_id_seq OWNED BY public.instagram_contact_segments.id;

--
-- Name: instagram_crm_activity; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.instagram_crm_activity (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    thread_id bigint NOT NULL,
    actor_id bigint NOT NULL,
    changes jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: instagram_crm_activity_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.instagram_crm_activity_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: instagram_crm_activity_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.instagram_crm_activity_id_seq OWNED BY public.instagram_crm_activity.id;

--
-- Name: instagram_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.instagram_messages (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    thread_id bigint NOT NULL,
    remote_id text,
    request_id text,
    direction text NOT NULL,
    text_enc text NOT NULL,
    status text NOT NULL,
    error text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    media_enc text,
    CONSTRAINT instagram_messages_direction_check CHECK ((direction = ANY (ARRAY['incoming'::text, 'outgoing'::text]))),
    CONSTRAINT instagram_messages_status_check CHECK ((status = ANY (ARRAY['received'::text, 'sending'::text, 'sent'::text, 'failed'::text, 'unknown'::text])))
);

--
-- Name: instagram_messages_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.instagram_messages_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: instagram_messages_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.instagram_messages_id_seq OWNED BY public.instagram_messages.id;

--
-- Name: instagram_oauth_states; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.instagram_oauth_states (
    state_hash text NOT NULL,
    browser_hash text NOT NULL,
    owner_id bigint NOT NULL,
    client_id text NOT NULL,
    redirect_uri text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone DEFAULT (now() + '00:10:00'::interval) NOT NULL,
    used_at timestamp with time zone,
    CONSTRAINT instagram_oauth_states_browser_hash_check CHECK ((browser_hash ~ '^[a-f0-9]{64}$'::text)),
    CONSTRAINT instagram_oauth_states_state_hash_check CHECK ((state_hash ~ '^[a-f0-9]{64}$'::text))
);

--
-- Name: instagram_sync_requests; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.instagram_sync_requests (
    owner_id bigint NOT NULL,
    request_id text NOT NULL,
    account_id bigint NOT NULL,
    op_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: instagram_sync_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.instagram_sync_runs (
    op_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    account_id bigint NOT NULL,
    imported integer DEFAULT 0 NOT NULL,
    existing integer DEFAULT 0 NOT NULL,
    skipped integer DEFAULT 0 NOT NULL,
    errors integer DEFAULT 0 NOT NULL,
    conversations integer DEFAULT 0 NOT NULL,
    status text DEFAULT 'running'::text NOT NULL,
    summary text DEFAULT ''::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: instagram_sync_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.instagram_sync_state (
    owner_id bigint NOT NULL,
    account_id bigint NOT NULL,
    cursor_enc text NOT NULL,
    finished_cycle boolean DEFAULT false NOT NULL,
    last_sync_at timestamp with time zone,
    last_op_id bigint,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: instagram_templates; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.instagram_templates (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    text_enc text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT instagram_templates_name_check CHECK (((length(name) >= 1) AND (length(name) <= 100)))
);

--
-- Name: instagram_templates_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.instagram_templates_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: instagram_templates_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.instagram_templates_id_seq OWNED BY public.instagram_templates.id;

--
-- Name: instagram_threads; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.instagram_threads (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    account_id bigint NOT NULL,
    peer_id text,
    peer_username text DEFAULT ''::text NOT NULL,
    peer_name text DEFAULT ''::text NOT NULL,
    stage text DEFAULT 'lead'::text NOT NULL,
    tags text[] DEFAULT '{}'::text[] NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    opted_out boolean DEFAULT false NOT NULL,
    last_incoming_at timestamp with time zone,
    last_at timestamp with time zone DEFAULT now() NOT NULL,
    unread integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    followup_at timestamp with time zone,
    priority text DEFAULT 'normal'::text NOT NULL,
    CONSTRAINT instagram_threads_priority_check CHECK ((priority = ANY (ARRAY['low'::text, 'normal'::text, 'high'::text]))),
    CONSTRAINT instagram_threads_stage_check CHECK ((stage = ANY (ARRAY['lead'::text, 'contact'::text, 'proposal'::text, 'negotiation'::text, 'won'::text, 'lost'::text]))),
    CONSTRAINT instagram_threads_unread_check CHECK ((unread >= 0))
);

--
-- Name: instagram_threads_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.instagram_threads_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: instagram_threads_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.instagram_threads_id_seq OWNED BY public.instagram_threads.id;

--
-- Name: integration_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.integration_events (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    event text NOT NULL,
    payload jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    fanned_out_at timestamp with time zone
);

--
-- Name: integration_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.integration_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: integration_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.integration_events_id_seq OWNED BY public.integration_events.id;

--
-- Name: intent_operation_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.intent_operation_links (
    intent_id bigint NOT NULL,
    op_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: intents; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.intents (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    intent_type text NOT NULL,
    description text NOT NULL,
    status text DEFAULT 'draft'::text NOT NULL,
    plan jsonb DEFAULT '{}'::jsonb NOT NULL,
    strategy text DEFAULT 'balanced'::text NOT NULL,
    forecast jsonb DEFAULT '{}'::jsonb NOT NULL,
    feedback jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now(),
    executed_at timestamp with time zone,
    completed_at timestamp with time zone
);

--
-- Name: intents_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.intents_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: intents_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.intents_id_seq OWNED BY public.intents.id;

--
-- Name: invite_overflow_channels; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.invite_overflow_channels (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    chain_key text NOT NULL,
    channel_ref text NOT NULL,
    channel_id bigint,
    status text DEFAULT 'active'::text NOT NULL,
    prepared boolean DEFAULT false NOT NULL,
    invited_ok integer DEFAULT 0 NOT NULL,
    reason text DEFAULT ''::text NOT NULL,
    op_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: invite_overflow_channels_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.invite_overflow_channels_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: invite_overflow_channels_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.invite_overflow_channels_id_seq OWNED BY public.invite_overflow_channels.id;

--
-- Name: invite_target_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.invite_target_log (
    owner_id bigint NOT NULL,
    group_key text NOT NULL,
    target text NOT NULL,
    op_id bigint,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: keyword_hits; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.keyword_hits (
    id bigint NOT NULL,
    watcher_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    chat_ref text,
    message_id bigint NOT NULL,
    from_user_id bigint,
    from_username text,
    matched_keyword text,
    text text,
    caught_at timestamp with time zone DEFAULT now(),
    delivered boolean DEFAULT false
);

--
-- Name: keyword_hits_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.keyword_hits_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: keyword_hits_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.keyword_hits_id_seq OWNED BY public.keyword_hits.id;

--
-- Name: keyword_stats; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.keyword_stats (
    id integer NOT NULL,
    bot_id bigint NOT NULL,
    keyword text NOT NULL,
    count integer DEFAULT 1 NOT NULL,
    last_seen timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: keyword_stats_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.keyword_stats_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: keyword_stats_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.keyword_stats_id_seq OWNED BY public.keyword_stats.id;

--
-- Name: keyword_watchers; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.keyword_watchers (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    account_id bigint NOT NULL,
    chat_ref text NOT NULL,
    chat_title text,
    keywords jsonb DEFAULT '[]'::jsonb NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    last_msg_id bigint DEFAULT 0,
    hits_count integer DEFAULT 0,
    created_at timestamp with time zone DEFAULT now(),
    last_checked_at timestamp with time zone,
    last_error text
);

--
-- Name: keyword_watchers_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.keyword_watchers_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: keyword_watchers_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.keyword_watchers_id_seq OWNED BY public.keyword_watchers.id;

--
-- Name: lead_actions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.lead_actions (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    lead_id bigint NOT NULL,
    action text NOT NULL,
    via text DEFAULT ''::text NOT NULL,
    ok boolean DEFAULT true NOT NULL,
    detail text DEFAULT ''::text NOT NULL,
    op_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: lead_actions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.lead_actions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: lead_actions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.lead_actions_id_seq OWNED BY public.lead_actions.id;

--
-- Name: lead_batches; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.lead_batches (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    lead_ids bigint[] NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: lead_batches_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.lead_batches_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: lead_batches_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.lead_batches_id_seq OWNED BY public.lead_batches.id;

--
-- Name: lead_templates; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.lead_templates (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    title text NOT NULL,
    body text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: lead_templates_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.lead_templates_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: lead_templates_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.lead_templates_id_seq OWNED BY public.lead_templates.id;

--
-- Name: linked_platform_users; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.linked_platform_users (
    owner_id_a bigint NOT NULL,
    owner_id_b bigint NOT NULL,
    link_type text DEFAULT 'shared_phone'::text NOT NULL,
    linked_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT linked_platform_users_check CHECK ((owner_id_a < owner_id_b))
);

--
-- Name: llm_cooldowns; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.llm_cooldowns (
    key text NOT NULL,
    until timestamp with time zone NOT NULL,
    reason text DEFAULT ''::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: llm_owner_usage; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.llm_owner_usage (
    day date NOT NULL,
    owner_id bigint NOT NULL,
    task text NOT NULL,
    calls integer DEFAULT 0 NOT NULL,
    ok integer DEFAULT 0 NOT NULL,
    input_tokens bigint DEFAULT 0 NOT NULL,
    output_tokens bigint DEFAULT 0 NOT NULL
);

--
-- Name: llm_usage; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.llm_usage (
    day date NOT NULL,
    provider text NOT NULL,
    calls integer DEFAULT 0 NOT NULL,
    ok integer DEFAULT 0 NOT NULL,
    limited integer DEFAULT 0 NOT NULL
);

--
-- Name: managed_bots; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.managed_bots (
    id integer NOT NULL,
    token text NOT NULL,
    bot_id bigint NOT NULL,
    username text,
    first_name text,
    is_active boolean DEFAULT true NOT NULL,
    added_by bigint NOT NULL,
    added_at timestamp with time zone DEFAULT now() NOT NULL,
    relay_enabled boolean DEFAULT false NOT NULL,
    bot_role text DEFAULT 'general'::text NOT NULL,
    cluster text DEFAULT 'default'::text,
    swarm_weight double precision DEFAULT 1.0 NOT NULL,
    swarm_enabled boolean DEFAULT false NOT NULL,
    note text,
    acc_id integer,
    created_via text DEFAULT 'manual'::text,
    last_error text,
    last_error_at timestamp with time zone,
    fail_streak integer DEFAULT 0 NOT NULL,
    last_ok_at timestamp with time zone,
    dead_notified_at timestamp with time zone,
    b2b_enabled boolean DEFAULT false NOT NULL,
    b2b_checked_at timestamp with time zone,
    profile_checked_at timestamp with time zone,
    use_webhook boolean DEFAULT false,
    deleted_at timestamp with time zone,
    extra_username text,
    extra_username_verified boolean DEFAULT false NOT NULL,
    extra_username_checked_at timestamp with time zone,
    webhook_failed_at timestamp with time zone,
    cleanup_paused boolean DEFAULT false NOT NULL,
    tg_blocked_at timestamp with time zone,
    tg_block_reason text,
    CONSTRAINT managed_bots_bot_role_check CHECK ((bot_role = ANY (ARRAY['entry'::text, 'conversion'::text, 'retention'::text, 'general'::text])))
);

--
-- Name: managed_bots_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.managed_bots_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: managed_bots_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.managed_bots_id_seq OWNED BY public.managed_bots.id;

--
-- Name: managed_channels; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.managed_channels (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    acc_id integer NOT NULL,
    channel_id bigint NOT NULL,
    title text,
    username text,
    added_at timestamp with time zone DEFAULT now(),
    access_hash bigint DEFAULT 0 NOT NULL,
    about text,
    last_drift_check timestamp with time zone,
    type text,
    members_count integer DEFAULT 0 NOT NULL,
    avg_views integer DEFAULT 0 NOT NULL,
    influence numeric(8,2) DEFAULT 0 NOT NULL,
    is_admin boolean,
    is_creator boolean,
    gone_streak integer DEFAULT 0 NOT NULL,
    tg_blocked_at timestamp with time zone,
    tg_block_reason text,
    tg_replaced_by bigint,
    tg_partial_reason text,
    tg_search_hidden_at timestamp with time zone,
    tg_seen_at timestamp with time zone
);

--
-- Name: managed_channels_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.managed_channels_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: managed_channels_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.managed_channels_id_seq OWNED BY public.managed_channels.id;

--
-- Name: media_uploads; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.media_uploads (
    token text NOT NULL,
    owner_id bigint NOT NULL,
    mime text NOT NULL,
    size_bytes integer NOT NULL,
    data bytea NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    content_sha256 bytea
);

--
-- Name: memory_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.memory_settings (
    bot_id bigint NOT NULL,
    enabled boolean DEFAULT true,
    max_history_days integer DEFAULT 90,
    auto_extract_facts boolean DEFAULT true,
    updated_at timestamp with time zone DEFAULT now()
);

--
-- Name: mesh_queue; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mesh_queue (
    id bigint NOT NULL,
    mesh_id bigint NOT NULL,
    target_id bigint NOT NULL,
    source_msg_id bigint NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    scheduled_at timestamp with time zone NOT NULL,
    sent_at timestamp with time zone,
    error_msg text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: mesh_queue_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.mesh_queue_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: mesh_queue_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.mesh_queue_id_seq OWNED BY public.mesh_queue.id;

--
-- Name: mesh_targets; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mesh_targets (
    id bigint NOT NULL,
    mesh_id bigint NOT NULL,
    target_channel text NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    added_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: mesh_targets_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.mesh_targets_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: mesh_targets_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.mesh_targets_id_seq OWNED BY public.mesh_targets.id;

--
-- Name: message_templates; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.message_templates (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    text text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: message_templates_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.message_templates_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: message_templates_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.message_templates_id_seq OWNED BY public.message_templates.id;

--
-- Name: mirror_bots; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mirror_bots (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    bot_id bigint NOT NULL,
    username text,
    first_name text,
    token_enc text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: mirror_bots_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.mirror_bots_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: mirror_bots_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.mirror_bots_id_seq OWNED BY public.mirror_bots.id;

--
-- Name: mp_audit_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mp_audit_log (
    id bigint NOT NULL,
    entity_type text NOT NULL,
    entity_id bigint,
    action text NOT NULL,
    actor_id bigint,
    meta jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: mp_audit_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.mp_audit_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: mp_audit_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.mp_audit_log_id_seq OWNED BY public.mp_audit_log.id;

--
-- Name: mp_credits; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mp_credits (
    user_id bigint NOT NULL,
    cents bigint DEFAULT 0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT mp_credits_cents_check CHECK ((cents >= 0))
);

--
-- Name: mp_favorites; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mp_favorites (
    user_id bigint NOT NULL,
    service_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: mp_order_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mp_order_messages (
    id bigint NOT NULL,
    order_id bigint NOT NULL,
    author_id bigint,
    role text NOT NULL,
    body text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: mp_order_messages_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.mp_order_messages_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: mp_order_messages_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.mp_order_messages_id_seq OWNED BY public.mp_order_messages.id;

--
-- Name: mp_orders; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mp_orders (
    id bigint NOT NULL,
    buyer_id bigint NOT NULL,
    service_id bigint NOT NULL,
    provider_id bigint NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    qty integer DEFAULT 1 NOT NULL,
    delivery_mode text DEFAULT 'manual'::text NOT NULL,
    unit_price_cents bigint DEFAULT 0 NOT NULL,
    provider_cents bigint DEFAULT 0 NOT NULL,
    platform_cents bigint DEFAULT 0 NOT NULL,
    total_cents bigint DEFAULT 0 NOT NULL,
    currency text DEFAULT 'USD'::text NOT NULL,
    pay_method text DEFAULT 'stars'::text NOT NULL,
    checkout_ref text DEFAULT ''::text NOT NULL,
    params jsonb DEFAULT '{}'::jsonb NOT NULL,
    pay_amount bigint DEFAULT 0 NOT NULL,
    pay_ref text NOT NULL,
    charge_id text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'awaiting_payment'::text NOT NULL,
    buyer_note text DEFAULT ''::text NOT NULL,
    delivery_enc text DEFAULT ''::text NOT NULL,
    dispute_reason text DEFAULT ''::text NOT NULL,
    resolution text DEFAULT ''::text NOT NULL,
    expires_at timestamp with time zone,
    paid_at timestamp with time zone,
    delivered_at timestamp with time zone,
    release_at timestamp with time zone,
    completed_at timestamp with time zone,
    buyer_seen_at timestamp with time zone,
    provider_seen_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: mp_orders_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.mp_orders_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: mp_orders_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.mp_orders_id_seq OWNED BY public.mp_orders.id;

--
-- Name: mp_payouts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mp_payouts (
    id bigint NOT NULL,
    provider_id bigint NOT NULL,
    amount_cents bigint NOT NULL,
    method text DEFAULT 'usdt_trc20'::text NOT NULL,
    wallet text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    admin_note text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    processed_at timestamp with time zone,
    processed_by bigint,
    CONSTRAINT mp_payouts_amount_cents_check CHECK ((amount_cents > 0))
);

--
-- Name: mp_payouts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.mp_payouts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: mp_payouts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.mp_payouts_id_seq OWNED BY public.mp_payouts.id;

--
-- Name: mp_provider_api_keys; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mp_provider_api_keys (
    id bigint NOT NULL,
    provider_id bigint NOT NULL,
    key_prefix text NOT NULL,
    key_hash text NOT NULL,
    scopes text DEFAULT 'catalog,orders'::text NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    last_used_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    revoked_at timestamp with time zone
);

--
-- Name: mp_provider_api_keys_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.mp_provider_api_keys_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: mp_provider_api_keys_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.mp_provider_api_keys_id_seq OWNED BY public.mp_provider_api_keys.id;

--
-- Name: mp_providers; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mp_providers (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    slug text NOT NULL,
    name text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    category text DEFAULT 'other'::text NOT NULL,
    website text DEFAULT ''::text NOT NULL,
    contact text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    verified_at timestamp with time zone,
    verified_by bigint,
    reject_reason text DEFAULT ''::text NOT NULL,
    rating numeric(3,2) DEFAULT 0 NOT NULL,
    success_rate numeric(5,2) DEFAULT 0 NOT NULL,
    total_orders integer DEFAULT 0 NOT NULL,
    api_base_url text DEFAULT ''::text NOT NULL,
    webhook_url text DEFAULT ''::text NOT NULL,
    webhook_secret_enc text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: mp_providers_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.mp_providers_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: mp_providers_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.mp_providers_id_seq OWNED BY public.mp_providers.id;

--
-- Name: mp_reviews; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mp_reviews (
    order_id bigint NOT NULL,
    buyer_id bigint NOT NULL,
    service_id bigint NOT NULL,
    provider_id bigint NOT NULL,
    rating integer NOT NULL,
    body text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT mp_reviews_rating_check CHECK (((rating >= 1) AND (rating <= 5)))
);

--
-- Name: mp_services; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mp_services (
    id bigint NOT NULL,
    provider_id bigint NOT NULL,
    external_id text DEFAULT ''::text NOT NULL,
    category text DEFAULT 'other'::text NOT NULL,
    resource_kind text DEFAULT ''::text NOT NULL,
    title text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    price_cents bigint DEFAULT 0 NOT NULL,
    currency text DEFAULT 'USD'::text NOT NULL,
    unit text DEFAULT 'unit'::text NOT NULL,
    min_qty integer DEFAULT 1 NOT NULL,
    max_qty integer DEFAULT 1000000 NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    stock integer DEFAULT '-1'::integer NOT NULL,
    sla_hours integer DEFAULT 24 NOT NULL,
    params_schema jsonb DEFAULT '[]'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    delivery_mode text DEFAULT 'manual'::text NOT NULL,
    sold_count integer DEFAULT 0 NOT NULL,
    rating numeric(3,2) DEFAULT 0 NOT NULL,
    reviews_count integer DEFAULT 0 NOT NULL,
    cover text DEFAULT ''::text NOT NULL
);

--
-- Name: mp_services_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.mp_services_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: mp_services_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.mp_services_id_seq OWNED BY public.mp_services.id;

--
-- Name: mp_stock_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mp_stock_items (
    id bigint NOT NULL,
    service_id bigint NOT NULL,
    payload_enc text NOT NULL,
    payload_fp text NOT NULL,
    status text DEFAULT 'free'::text NOT NULL,
    order_id bigint,
    reserved_until timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    sold_at timestamp with time zone
);

--
-- Name: mp_stock_items_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.mp_stock_items_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: mp_stock_items_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.mp_stock_items_id_seq OWNED BY public.mp_stock_items.id;

--
-- Name: narrative_campaigns; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.narrative_campaigns (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    topic character varying(256) NOT NULL,
    core_message text NOT NULL,
    campaign_type character varying(32) DEFAULT 'trend'::character varying,
    spread_hours integer DEFAULT 4,
    posts_total integer DEFAULT 0,
    posts_published integer DEFAULT 0,
    status character varying(20) DEFAULT 'draft'::character varying,
    created_at timestamp with time zone DEFAULT now(),
    started_at timestamp with time zone,
    completed_at timestamp with time zone
);

--
-- Name: narrative_campaigns_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.narrative_campaigns_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: narrative_campaigns_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.narrative_campaigns_id_seq OWNED BY public.narrative_campaigns.id;

--
-- Name: narrative_posts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.narrative_posts (
    id bigint NOT NULL,
    campaign_id bigint,
    owner_id bigint NOT NULL,
    channel_username character varying(128) NOT NULL,
    bot_id bigint,
    angle character varying(64),
    content text NOT NULL,
    scheduled_at timestamp with time zone NOT NULL,
    published_at timestamp with time zone,
    status character varying(20) DEFAULT 'pending'::character varying,
    error_text text,
    channel_id bigint,
    acc_id integer
);

--
-- Name: narrative_posts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.narrative_posts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: narrative_posts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.narrative_posts_id_seq OWNED BY public.narrative_posts.id;

--
-- Name: network_edges; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.network_edges (
    id integer NOT NULL,
    instance_id integer,
    source_node_id integer,
    target_node_id integer,
    edge_type text DEFAULT 'admin'::text NOT NULL,
    config jsonb DEFAULT '{}'::jsonb,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: network_edges_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.network_edges_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: network_edges_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.network_edges_id_seq OWNED BY public.network_edges.id;

--
-- Name: network_instances; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.network_instances (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    template_id integer,
    name text NOT NULL,
    status text DEFAULT 'draft'::text,
    nodes jsonb DEFAULT '[]'::jsonb NOT NULL,
    edges jsonb DEFAULT '[]'::jsonb NOT NULL,
    stats jsonb DEFAULT '{}'::jsonb,
    created_at timestamp with time zone DEFAULT now(),
    launched_at timestamp with time zone,
    description text
);

--
-- Name: network_instances_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.network_instances_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: network_instances_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.network_instances_id_seq OWNED BY public.network_instances.id;

--
-- Name: network_nodes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.network_nodes (
    id integer NOT NULL,
    instance_id integer,
    node_type text NOT NULL,
    ref_id bigint,
    label text,
    config jsonb DEFAULT '{}'::jsonb,
    status text DEFAULT 'pending'::text,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: network_nodes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.network_nodes_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: network_nodes_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.network_nodes_id_seq OWNED BY public.network_nodes.id;

--
-- Name: network_templates; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.network_templates (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    description text,
    template_type text DEFAULT 'channel_group'::text NOT NULL,
    nodes jsonb DEFAULT '[]'::jsonb NOT NULL,
    edges jsonb DEFAULT '[]'::jsonb NOT NULL,
    settings jsonb DEFAULT '{}'::jsonb,
    is_active boolean DEFAULT true,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now()
);

--
-- Name: network_templates_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.network_templates_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: network_templates_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.network_templates_id_seq OWNED BY public.network_templates.id;

--
-- Name: niche_asset_actions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.niche_asset_actions (
    id bigint NOT NULL,
    asset_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    op_id bigint,
    acc_id bigint,
    kind text NOT NULL,
    status text DEFAULT 'ok'::text NOT NULL,
    detail text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: niche_asset_actions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.niche_asset_actions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: niche_asset_actions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.niche_asset_actions_id_seq OWNED BY public.niche_asset_actions.id;

--
-- Name: niche_assets; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.niche_assets (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    campaign_id bigint,
    tg_id bigint NOT NULL,
    access_hash bigint DEFAULT 0 NOT NULL,
    kind text DEFAULT 'group'::text NOT NULL,
    username text DEFAULT ''::text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    members integer DEFAULT 0 NOT NULL,
    source text DEFAULT 'search'::text NOT NULL,
    keyword text DEFAULT ''::text NOT NULL,
    linked_chat_id bigint,
    score integer DEFAULT 0 NOT NULL,
    status text DEFAULT 'found'::text NOT NULL,
    skip_reason text DEFAULT ''::text NOT NULL,
    joined_acc_id bigint,
    joined_at timestamp with time zone,
    last_action_at timestamp with time zone,
    actions_done integer DEFAULT 0 NOT NULL,
    found_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT niche_assets_kind_check CHECK ((kind = ANY (ARRAY['group'::text, 'channel'::text]))),
    CONSTRAINT niche_assets_status_check CHECK ((status = ANY (ARRAY['found'::text, 'skipped'::text, 'joined'::text, 'failed'::text, 'banned'::text, 'left'::text])))
);

--
-- Name: niche_assets_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.niche_assets_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: niche_assets_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.niche_assets_id_seq OWNED BY public.niche_assets.id;

--
-- Name: niche_campaigns; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.niche_campaigns (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    niche text NOT NULL,
    geo text DEFAULT ''::text NOT NULL,
    keywords text[] DEFAULT '{}'::text[] NOT NULL,
    promo_text text DEFAULT ''::text NOT NULL,
    promo_link text DEFAULT ''::text NOT NULL,
    tone text DEFAULT 'neutral'::text NOT NULL,
    min_members integer DEFAULT 100 NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    last_scan_at timestamp with time zone,
    CONSTRAINT niche_campaigns_status_check CHECK ((status = ANY (ARRAY['active'::text, 'paused'::text, 'archived'::text])))
);

--
-- Name: niche_campaigns_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.niche_campaigns_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: niche_campaigns_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.niche_campaigns_id_seq OWNED BY public.niche_campaigns.id;

--
-- Name: niche_growth_targets; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.niche_growth_targets (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    group_id bigint NOT NULL,
    title text,
    joined_at timestamp with time zone DEFAULT now() NOT NULL,
    keyword text,
    niche text,
    username text,
    members integer,
    acc_id bigint,
    msg_id bigint,
    outcome text,
    outcome_note text,
    posted_at timestamp with time zone,
    checked_at timestamp with time zone,
    alive boolean,
    views integer
);

--
-- Name: niche_growth_targets_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.niche_growth_targets_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: niche_growth_targets_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.niche_growth_targets_id_seq OWNED BY public.niche_growth_targets.id;

--
-- Name: notary_observations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.notary_observations (
    id bigint NOT NULL,
    watch_id bigint NOT NULL,
    observed_at timestamp with time zone DEFAULT now() NOT NULL,
    state text NOT NULL,
    views integer,
    acc_id bigint,
    geo text,
    detail text,
    sig text
);

--
-- Name: notary_observations_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.notary_observations_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: notary_observations_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.notary_observations_id_seq OWNED BY public.notary_observations.id;

--
-- Name: notary_watches; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.notary_watches (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    channel_ref text NOT NULL,
    channel_title text,
    msg_id bigint,
    advertiser text,
    price_paid numeric(12,2),
    currency text DEFAULT 'USD'::text,
    promised_from timestamp with time zone DEFAULT now() NOT NULL,
    promised_until timestamp with time zone NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    verdict text,
    first_seen_at timestamp with time zone,
    last_seen_at timestamp with time zone,
    absent_since timestamp with time zone,
    views_first integer,
    views_last integer,
    checks_done integer DEFAULT 0 NOT NULL,
    next_check_at timestamp with time zone DEFAULT now() NOT NULL,
    cert_sig text,
    cert_issued_at timestamp with time zone,
    note text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: notary_watches_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.notary_watches_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: notary_watches_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.notary_watches_id_seq OWNED BY public.notary_watches.id;

--
-- Name: notification_dedup; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.notification_dedup (
    user_id bigint NOT NULL,
    dedup_key text NOT NULL,
    last_sent timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: notification_feed; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.notification_feed (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    pref text DEFAULT ''::text NOT NULL,
    text text DEFAULT ''::text NOT NULL,
    dedup_key text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    read_at timestamp with time zone,
    link jsonb,
    live_key text,
    tg_message_id bigint,
    updated_at timestamp with time zone
);

--
-- Name: notification_feed_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.notification_feed_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: notification_feed_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.notification_feed_id_seq OWNED BY public.notification_feed.id;

--
-- Name: notification_held; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.notification_held (
    id bigint NOT NULL,
    user_id bigint NOT NULL,
    pref text NOT NULL,
    text text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: notification_held_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.notification_held_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: notification_held_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.notification_held_id_seq OWNED BY public.notification_held.id;

--
-- Name: notification_outbox; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.notification_outbox (
    id bigint NOT NULL,
    user_id bigint NOT NULL,
    pref text DEFAULT ''::text NOT NULL,
    text text NOT NULL,
    reply_markup text,
    attempts integer DEFAULT 0 NOT NULL,
    last_error text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    next_attempt_at timestamp with time zone DEFAULT now() NOT NULL,
    due_at timestamp with time zone,
    project_key text,
    project_title text,
    topic text
);

--
-- Name: notification_outbox_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.notification_outbox_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: notification_outbox_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.notification_outbox_id_seq OWNED BY public.notification_outbox.id;

--
-- Name: notification_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.notification_settings (
    user_id bigint NOT NULL,
    new_user boolean DEFAULT true NOT NULL,
    flood_warning boolean DEFAULT true NOT NULL,
    position_change boolean DEFAULT true NOT NULL,
    op_complete boolean DEFAULT true NOT NULL,
    restriction boolean DEFAULT true NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    quiet_enabled boolean DEFAULT false NOT NULL,
    quiet_start smallint DEFAULT 23 NOT NULL,
    quiet_end smallint DEFAULT 8 NOT NULL,
    tz text DEFAULT 'Europe/Moscow'::text NOT NULL,
    leads boolean DEFAULT true NOT NULL,
    reports boolean DEFAULT true NOT NULL,
    advice boolean DEFAULT true NOT NULL,
    digest_only boolean DEFAULT false NOT NULL,
    digest_hour smallint DEFAULT 9 NOT NULL,
    last_digest_at timestamp with time zone,
    crm_inbound boolean DEFAULT false NOT NULL,
    deploy boolean DEFAULT true NOT NULL,
    CONSTRAINT notification_settings_digest_hour_check CHECK (((digest_hour >= 0) AND (digest_hour <= 23))),
    CONSTRAINT notification_settings_quiet_end_check CHECK (((quiet_end >= 0) AND (quiet_end <= 23))),
    CONSTRAINT notification_settings_quiet_start_check CHECK (((quiet_start >= 0) AND (quiet_start <= 23)))
);

--
-- Name: notification_topic_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.notification_topic_settings (
    owner_id bigint NOT NULL,
    mode text DEFAULT 'off'::text NOT NULL,
    group_chat_id bigint,
    group_title text DEFAULT ''::text NOT NULL,
    per_project boolean DEFAULT true NOT NULL,
    last_error text,
    last_error_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    categories text[],
    CONSTRAINT notification_topic_settings_mode_check CHECK ((mode = ANY (ARRAY['off'::text, 'dm'::text, 'group'::text])))
);

--
-- Name: notification_topic_threads; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.notification_topic_threads (
    owner_id bigint NOT NULL,
    chat_id bigint NOT NULL,
    topic_key text NOT NULL,
    thread_id bigint NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: observation_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.observation_state (
    keyword_id integer NOT NULL,
    entity_id text NOT NULL,
    account_id integer NOT NULL,
    last_rank integer,
    last_found boolean DEFAULT false NOT NULL,
    last_snapshot_id uuid,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: onboarding_goals; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.onboarding_goals (
    owner_id bigint NOT NULL,
    goal text NOT NULL,
    chosen_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT onboarding_goals_goal_check CHECK ((goal = ANY (ARRAY['sell_bot'::text, 'crm'::text, 'outreach'::text])))
);

--
-- Name: onboarding_progress; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.onboarding_progress (
    owner_id bigint NOT NULL,
    activated_at timestamp with time zone DEFAULT now() NOT NULL,
    first_result_op_id bigint,
    first_result_op_type text,
    first_result_label text,
    first_result_ok integer
);

--
-- Name: onboarding_step_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.onboarding_step_log (
    owner_id bigint NOT NULL,
    step_id text NOT NULL,
    goal text,
    done_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: op_circuit_breaker; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.op_circuit_breaker (
    owner_id bigint NOT NULL,
    failures integer DEFAULT 0 NOT NULL,
    tripped_at timestamp with time zone,
    cooldown_until timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: op_telemetry; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.op_telemetry (
    id bigint NOT NULL,
    account_id bigint NOT NULL,
    owner_id bigint,
    op_type text NOT NULL,
    outcome text NOT NULL,
    flood_wait_s integer DEFAULT 0 NOT NULL,
    duration_ms integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT op_telemetry_outcome_check CHECK ((outcome = ANY (ARRAY['success'::text, 'flood_wait'::text, 'ban'::text, 'error'::text])))
);

--
-- Name: op_telemetry_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.op_telemetry_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: op_telemetry_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.op_telemetry_id_seq OWNED BY public.op_telemetry.id;

--
-- Name: operation_audit; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.operation_audit (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    operation_id bigint,
    account_id bigint,
    action text NOT NULL,
    target text,
    result text NOT NULL,
    error_msg text,
    flood_wait_s integer,
    duration_ms integer,
    occurred_at timestamp with time zone DEFAULT now()
);

--
-- Name: operation_audit_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.operation_audit_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: operation_audit_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.operation_audit_id_seq OWNED BY public.operation_audit.id;

--
-- Name: operation_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.operation_log (
    id integer NOT NULL,
    op_id integer NOT NULL,
    step_num integer NOT NULL,
    target text,
    status text,
    message text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    acc_id bigint,
    outcome text
);

--
-- Name: operation_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.operation_log_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: operation_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.operation_log_id_seq OWNED BY public.operation_log.id;

--
-- Name: operation_queue; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.operation_queue (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    op_type text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    params jsonb DEFAULT '{}'::jsonb NOT NULL,
    result jsonb,
    total_items integer DEFAULT 0,
    done_items integer DEFAULT 0,
    error_msg text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    scheduled_for timestamp with time zone,
    retry_count integer DEFAULT 0,
    max_retries integer DEFAULT 3,
    last_error text,
    requires_approval boolean DEFAULT false,
    approved_at timestamp with time zone,
    approved_by bigint,
    template_id integer,
    notified_at timestamp with time zone,
    label text,
    adaptive_delay double precision,
    hour_of_day integer,
    revive_count integer DEFAULT 0 NOT NULL,
    acct_wait_since timestamp with time zone,
    journal_pruned boolean DEFAULT false NOT NULL,
    pause_requested boolean DEFAULT false NOT NULL,
    revive_mark integer DEFAULT 0 NOT NULL,
    revive_total integer DEFAULT 0 NOT NULL,
    claimed_by text,
    cancel_receipt_confirmed_at timestamp with time zone,
    dead_letter_receipt_due_at timestamp with time zone
);

--
-- Name: operation_queue_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.operation_queue_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: operation_queue_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.operation_queue_id_seq OWNED BY public.operation_queue.id;

--
-- Name: organism_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.organism_events (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    kind text NOT NULL,
    payload jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: organism_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.organism_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: organism_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.organism_events_id_seq OWNED BY public.organism_events.id;

--
-- Name: organism_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.organism_state (
    owner_id bigint NOT NULL,
    key text NOT NULL,
    value jsonb DEFAULT '{}'::jsonb NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: owner_guard; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.owner_guard (
    owner_id bigint NOT NULL,
    pin_hash text,
    failed_attempts integer DEFAULT 0 NOT NULL,
    locked_until timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: owner_money_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.owner_money_settings (
    owner_id bigint NOT NULL,
    currency text DEFAULT 'RUB'::text NOT NULL,
    manual_rates jsonb DEFAULT '{}'::jsonb NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: owner_safeword; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.owner_safeword (
    owner_id bigint NOT NULL,
    phrase text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: owner_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.owner_sessions (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    sid text NOT NULL,
    kind text DEFAULT 'telegram'::text NOT NULL,
    device_fp text NOT NULL,
    device_label text DEFAULT ''::text NOT NULL,
    user_agent text DEFAULT ''::text NOT NULL,
    ip text DEFAULT ''::text NOT NULL,
    country text DEFAULT ''::text NOT NULL,
    pairing_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    revoked_at timestamp with time zone,
    pin_ok_until timestamp with time zone
);

--
-- Name: owner_sessions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.owner_sessions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: owner_sessions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.owner_sessions_id_seq OWNED BY public.owner_sessions.id;

--
-- Name: pact_word_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.pact_word_links (
    owner_id bigint NOT NULL,
    token text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: parsed_audiences; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.parsed_audiences (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    source_type text NOT NULL,
    source_id bigint,
    source_title text,
    source_username text,
    parse_run_id bigint,
    tg_user_id bigint NOT NULL,
    username text,
    first_name text,
    last_name text,
    phone text,
    is_premium boolean DEFAULT false,
    is_bot boolean DEFAULT false,
    is_active boolean,
    last_seen_days integer,
    geo_country text,
    geo_city text,
    parsed_at timestamp with time zone DEFAULT now(),
    meta jsonb DEFAULT '{}'::jsonb,
    gender text
);

--
-- Name: parsed_audiences_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.parsed_audiences_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: parsed_audiences_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.parsed_audiences_id_seq OWNED BY public.parsed_audiences.id;

--
-- Name: parser_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.parser_runs (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    source_type text NOT NULL,
    source_ref text NOT NULL,
    source_id bigint,
    parse_type text NOT NULL,
    account_id bigint,
    status text DEFAULT 'pending'::text,
    total_found integer DEFAULT 0,
    total_saved integer DEFAULT 0,
    total_skipped integer DEFAULT 0,
    started_at timestamp with time zone DEFAULT now(),
    finished_at timestamp with time zone,
    error text,
    meta jsonb DEFAULT '{}'::jsonb
);

--
-- Name: parser_runs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.parser_runs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: parser_runs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.parser_runs_id_seq OWNED BY public.parser_runs.id;

--
-- Name: payments; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.payments (
    id integer NOT NULL,
    user_id bigint NOT NULL,
    plan text NOT NULL,
    period_months integer DEFAULT 1 NOT NULL,
    currency text NOT NULL,
    amount_crypto numeric(18,6) NOT NULL,
    amount_usd numeric(10,2) NOT NULL,
    wallet_address text NOT NULL,
    tx_hash text,
    status text DEFAULT 'pending'::text NOT NULL,
    reference text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone DEFAULT (now() + '00:30:00'::interval) NOT NULL,
    confirmed_at timestamp with time zone,
    tier text,
    recurring_of text,
    recurring_canceled_at timestamp with time zone,
    CONSTRAINT payments_currency_check CHECK (((currency = ANY (ARRAY['TON'::text, 'USDT_TRC20'::text, 'XTR'::text])) OR ((wallet_address = 'telegram_card'::text) AND (currency ~ '^[A-Z]{3}$'::text)))),
    CONSTRAINT payments_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'confirming'::text, 'confirmed'::text, 'expired'::text, 'failed'::text])))
);

--
-- Name: payments_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.payments_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: payments_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.payments_id_seq OWNED BY public.payments.id;

--
-- Name: payout_requests; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.payout_requests (
    id integer NOT NULL,
    user_id bigint NOT NULL,
    amount_usd numeric(10,4) NOT NULL,
    method text DEFAULT 'usdt_trc20'::text,
    wallet text,
    status text DEFAULT 'pending'::text,
    admin_note text,
    created_at timestamp with time zone DEFAULT now(),
    processed_at timestamp with time zone
);

--
-- Name: payout_requests_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.payout_requests_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: payout_requests_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.payout_requests_id_seq OWNED BY public.payout_requests.id;

--
-- Name: persona_memory; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.persona_memory (
    id bigint NOT NULL,
    persona_id bigint,
    owner_id bigint NOT NULL,
    event_type character varying(32),
    content text,
    entity character varying(255),
    sentiment character varying(16),
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: persona_memory_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.persona_memory_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: persona_memory_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.persona_memory_id_seq OWNED BY public.persona_memory.id;

--
-- Name: persona_peers; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.persona_peers (
    id bigint NOT NULL,
    persona_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    peer_tg_id bigint NOT NULL,
    peer_name character varying(80) DEFAULT ''::character varying NOT NULL,
    last_where character varying(255) DEFAULT ''::character varying NOT NULL,
    lines text[] DEFAULT '{}'::text[] NOT NULL,
    exchanges integer DEFAULT 0 NOT NULL,
    notes text DEFAULT ''::text NOT NULL,
    notes_at timestamp with time zone,
    notes_exchanges integer DEFAULT 0 NOT NULL,
    first_seen timestamp with time zone DEFAULT now() NOT NULL,
    last_seen timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: persona_peers_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.persona_peers_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: persona_peers_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.persona_peers_id_seq OWNED BY public.persona_peers.id;

--
-- Name: persona_profiles; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.persona_profiles (
    id bigint NOT NULL,
    account_id bigint,
    owner_id bigint NOT NULL,
    persona_name character varying(64) NOT NULL,
    bio text,
    age integer DEFAULT 25,
    interests text[] DEFAULT ARRAY[]::text[],
    speech_style character varying(32) DEFAULT 'neutral'::character varying,
    tone character varying(32) DEFAULT 'positive'::character varying,
    niche character varying(64),
    backstory text,
    is_active boolean DEFAULT true,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now(),
    gender character varying(8) DEFAULT ''::character varying NOT NULL,
    city character varying(64),
    occupation character varying(96),
    emoji_level character varying(8) DEFAULT 'rare'::character varying NOT NULL,
    literacy character varying(8) DEFAULT 'casual'::character varying NOT NULL,
    taboo_topics text,
    sample_messages text[] DEFAULT ARRAY[]::text[] NOT NULL,
    memory_enabled boolean DEFAULT true NOT NULL,
    self_facts text,
    self_facts_at timestamp with time zone,
    ai_provider character varying(32) DEFAULT ''::character varying NOT NULL,
    ai_model character varying(96) DEFAULT ''::character varying NOT NULL,
    creativity smallint DEFAULT 60 NOT NULL,
    quality character varying(8) DEFAULT 'fast'::character varying NOT NULL,
    split_messages boolean DEFAULT true NOT NULL,
    sleep_from smallint,
    sleep_to smallint,
    utc_offset smallint
);

--
-- Name: persona_profiles_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.persona_profiles_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: persona_profiles_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.persona_profiles_id_seq OWNED BY public.persona_profiles.id;

--
-- Name: phone_owner_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.phone_owner_links (
    phone text NOT NULL,
    owner_id bigint NOT NULL,
    linked_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: platform_admin_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.platform_admin_sessions (
    user_id bigint NOT NULL,
    granted_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL
);

--
-- Name: platform_proxy_pool; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.platform_proxy_pool (
    id integer NOT NULL,
    proxy_url text NOT NULL,
    proxy_type text DEFAULT 'socks5'::text NOT NULL,
    is_valid boolean DEFAULT true NOT NULL,
    latency_ms integer,
    fail_count integer DEFAULT 0 NOT NULL,
    success_count integer DEFAULT 0 NOT NULL,
    last_check timestamp with time zone DEFAULT now(),
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: platform_proxy_pool_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.platform_proxy_pool_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: platform_proxy_pool_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.platform_proxy_pool_id_seq OWNED BY public.platform_proxy_pool.id;

--
-- Name: platform_referral_codes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.platform_referral_codes (
    user_id bigint NOT NULL,
    code character varying(20) NOT NULL,
    created_at timestamp with time zone DEFAULT now(),
    total_clicks integer DEFAULT 0
);

--
-- Name: platform_referrals; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.platform_referrals (
    id bigint NOT NULL,
    referrer_id bigint NOT NULL,
    referred_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now(),
    activated_at timestamp with time zone,
    paid_at timestamp with time zone,
    welcome_bonus_given boolean DEFAULT false
);

--
-- Name: platform_referrals_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.platform_referrals_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: platform_referrals_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.platform_referrals_id_seq OWNED BY public.platform_referrals.id;

--
-- Name: platform_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.platform_settings (
    key text NOT NULL,
    value text NOT NULL,
    updated_at timestamp with time zone DEFAULT now()
);

--
-- Name: platform_users; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.platform_users (
    user_id bigint NOT NULL,
    username text,
    first_name text,
    first_seen timestamp with time zone DEFAULT now() NOT NULL,
    last_active timestamp with time zone DEFAULT now() NOT NULL,
    is_blocked boolean DEFAULT false NOT NULL,
    last_seen timestamp with time zone DEFAULT now(),
    registered_at timestamp with time zone DEFAULT now(),
    current_plan text DEFAULT 'free'::text,
    plan_expires_at timestamp with time zone,
    is_banned boolean DEFAULT false,
    ban_reason text,
    banned_at timestamp with time zone,
    referrer_id bigint,
    notes text,
    last_upsell_at timestamp with time zone,
    trial_started_at timestamp with time zone DEFAULT now(),
    ai_autopilot boolean DEFAULT false,
    settings_json text
);

--
-- Name: position_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.position_history (
    id integer NOT NULL,
    bot_id integer NOT NULL,
    keyword text NOT NULL,
    "position" integer,
    checked_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: position_history_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.position_history_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: position_history_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.position_history_id_seq OWNED BY public.position_history.id;

--
-- Name: post_templates; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.post_templates (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    title text NOT NULL,
    content text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: post_templates_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.post_templates_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: post_templates_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.post_templates_id_seq OWNED BY public.post_templates.id;

--
-- Name: presence_packs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.presence_packs (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    description text,
    target_url text,
    target_label text,
    bot_id bigint,
    bot_username text,
    channel_ids jsonb DEFAULT '[]'::jsonb,
    group_ids jsonb DEFAULT '[]'::jsonb,
    seed_posted boolean DEFAULT false,
    bot_promoted boolean DEFAULT false,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: presence_packs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.presence_packs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: presence_packs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.presence_packs_id_seq OWNED BY public.presence_packs.id;

--
-- Name: private_factory_lease_wait; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.private_factory_lease_wait (
    op_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    wake_deadline timestamp with time zone NOT NULL
);

--
-- Name: process_heartbeats; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.process_heartbeats (
    worker_id text NOT NULL,
    role text DEFAULT 'all'::text NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: project_create_receipts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.project_create_receipts (
    node_id bigint NOT NULL,
    project_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    op_id bigint NOT NULL,
    account_id bigint NOT NULL,
    target_id bigint NOT NULL,
    title text NOT NULL,
    username text,
    access_hash bigint DEFAULT 0 NOT NULL,
    asset_type text NOT NULL
);

--
-- Name: promo_logs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.promo_logs (
    id bigint NOT NULL,
    order_id integer,
    owner_id bigint NOT NULL,
    level text DEFAULT 'INFO'::text NOT NULL,
    event text NOT NULL,
    message text NOT NULL,
    meta jsonb DEFAULT '{}'::jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: promo_logs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.promo_logs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: promo_logs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.promo_logs_id_seq OWNED BY public.promo_logs.id;

--
-- Name: promo_orders; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.promo_orders (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    keyword text NOT NULL,
    target_position integer DEFAULT 1 NOT NULL,
    bot_id integer,
    status text DEFAULT 'waiting'::text NOT NULL,
    smm_panel_id integer,
    smm_order_id text,
    target_subs integer,
    current_subs integer DEFAULT 0,
    last_position integer,
    notify_on_top boolean DEFAULT true,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone
);

--
-- Name: promo_orders_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.promo_orders_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: promo_orders_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.promo_orders_id_seq OWNED BY public.promo_orders.id;

--
-- Name: proxy_health_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.proxy_health_log (
    id bigint NOT NULL,
    proxy_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    checked_at timestamp with time zone DEFAULT now(),
    is_reachable boolean NOT NULL,
    latency_ms integer,
    dc_id integer,
    error text
);

--
-- Name: proxy_health_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.proxy_health_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: proxy_health_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.proxy_health_log_id_seq OWNED BY public.proxy_health_log.id;

--
-- Name: proxy_outages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.proxy_outages (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    proxy_id bigint NOT NULL,
    accounts integer DEFAULT 0 NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    ended_at timestamp with time zone
);

--
-- Name: proxy_outages_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.proxy_outages_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: proxy_outages_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.proxy_outages_id_seq OWNED BY public.proxy_outages.id;

--
-- Name: proxy_performance; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.proxy_performance (
    id bigint NOT NULL,
    proxy_url text NOT NULL,
    test_type text DEFAULT 'connectivity'::text NOT NULL,
    latency_ms integer,
    success boolean DEFAULT true NOT NULL,
    error_msg text,
    tested_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: proxy_performance_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.proxy_performance_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: proxy_performance_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.proxy_performance_id_seq OWNED BY public.proxy_performance.id;

--
-- Name: proxy_quality_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.proxy_quality_log (
    id bigint NOT NULL,
    proxy_id bigint NOT NULL,
    latency_ms integer,
    success boolean NOT NULL,
    error_msg text,
    checked_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: proxy_quality_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.proxy_quality_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: proxy_quality_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.proxy_quality_log_id_seq OWNED BY public.proxy_quality_log.id;

--
-- Name: ranking_alerts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ranking_alerts (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    keyword_id integer,
    bot_id bigint,
    keyword text NOT NULL,
    old_position integer,
    new_position integer,
    alert_type text NOT NULL,
    created_at timestamp with time zone DEFAULT now(),
    acknowledged boolean DEFAULT false
);

--
-- Name: ranking_alerts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.ranking_alerts_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: ranking_alerts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.ranking_alerts_id_seq OWNED BY public.ranking_alerts.id;

--
-- Name: recovery_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.recovery_events (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    recovery_type text NOT NULL,
    target_type text NOT NULL,
    target_id bigint,
    trigger text DEFAULT 'auto'::text NOT NULL,
    action text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    severity text DEFAULT 'info'::text NOT NULL,
    details jsonb DEFAULT '{}'::jsonb NOT NULL,
    outcome jsonb DEFAULT '{}'::jsonb NOT NULL,
    started_at timestamp with time zone,
    completed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: recovery_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.recovery_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: recovery_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.recovery_events_id_seq OWNED BY public.recovery_events.id;

--
-- Name: referral_commissions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.referral_commissions (
    id bigint NOT NULL,
    referrer_id bigint NOT NULL,
    referred_id bigint NOT NULL,
    payment_ref text NOT NULL,
    paid_months integer NOT NULL,
    days integer NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: referral_commissions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.referral_commissions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: referral_commissions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.referral_commissions_id_seq OWNED BY public.referral_commissions.id;

--
-- Name: referral_conversions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.referral_conversions (
    id bigint NOT NULL,
    bot_id bigint NOT NULL,
    referrer_id bigint NOT NULL,
    referred_id bigint NOT NULL,
    conversion_type text DEFAULT 'funnel_complete'::text NOT NULL,
    funnel_id integer,
    meta jsonb DEFAULT '{}'::jsonb,
    occurred_at timestamp with time zone DEFAULT now()
);

--
-- Name: referral_conversions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.referral_conversions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: referral_conversions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.referral_conversions_id_seq OWNED BY public.referral_conversions.id;

--
-- Name: referral_rewards; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.referral_rewards (
    id bigint NOT NULL,
    user_id bigint NOT NULL,
    level character varying(20) NOT NULL,
    plan character varying(20) NOT NULL,
    days integer NOT NULL,
    given_at timestamp with time zone DEFAULT now()
);

--
-- Name: referral_rewards_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.referral_rewards_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: referral_rewards_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.referral_rewards_id_seq OWNED BY public.referral_rewards.id;

--
-- Name: referrals; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.referrals (
    id integer NOT NULL,
    bot_id bigint NOT NULL,
    referrer_user_id bigint NOT NULL,
    referred_user_id bigint NOT NULL,
    deep_link_id integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: referrals_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.referrals_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: referrals_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.referrals_id_seq OWNED BY public.referrals.id;

--
-- Name: reg_check_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.reg_check_cache (
    entity_id bigint NOT NULL,
    entity_type text NOT NULL,
    entity_name text,
    username text,
    reg_date timestamp with time zone,
    method text DEFAULT 'id_interpolation'::text NOT NULL,
    checked_by bigint,
    checked_at timestamp with time zone DEFAULT now() NOT NULL,
    participants_count integer,
    verified boolean DEFAULT false,
    scam boolean DEFAULT false,
    fake boolean DEFAULT false,
    premium boolean DEFAULT false,
    about text,
    confidence_lo timestamp with time zone,
    confidence_hi timestamp with time zone,
    dc_id smallint,
    is_fragment boolean DEFAULT false,
    confidence_score numeric(3,2),
    oldest_photo_id bigint,
    first_spotted_at timestamp with time zone
);

--
-- Name: reg_check_views; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.reg_check_views (
    owner_id bigint NOT NULL,
    entity_id bigint NOT NULL,
    entity_type text NOT NULL,
    checked_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: rehab_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rehab_settings (
    owner_id bigint NOT NULL,
    paused boolean DEFAULT false NOT NULL,
    auto_appeal boolean DEFAULT true NOT NULL,
    pace text DEFAULT 'normal'::text NOT NULL,
    max_rechecks integer DEFAULT 8 NOT NULL,
    rest_hours integer DEFAULT 24 NOT NULL,
    notify_freed boolean DEFAULT true NOT NULL,
    notify_stuck boolean DEFAULT true NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: relay_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.relay_messages (
    id bigint NOT NULL,
    session_id bigint NOT NULL,
    direction text NOT NULL,
    text text NOT NULL,
    forwarded_msg_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    recipient_id bigint,
    CONSTRAINT relay_messages_direction_check CHECK ((direction = ANY (ARRAY['in'::text, 'out'::text])))
);

--
-- Name: relay_messages_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.relay_messages_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: relay_messages_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.relay_messages_id_seq OWNED BY public.relay_messages.id;

--
-- Name: relay_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.relay_sessions (
    id bigint NOT NULL,
    bot_id bigint NOT NULL,
    user_id bigint NOT NULL,
    username text,
    first_name text,
    last_activity timestamp with time zone DEFAULT now() NOT NULL,
    messages_count integer DEFAULT 0 NOT NULL
);

--
-- Name: relay_sessions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.relay_sessions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: relay_sessions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.relay_sessions_id_seq OWNED BY public.relay_sessions.id;

--
-- Name: removed_channels; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.removed_channels (
    owner_id bigint NOT NULL,
    channel_id bigint NOT NULL,
    reason text NOT NULL,
    detail text DEFAULT ''::text NOT NULL,
    acc_id integer,
    title text,
    username text,
    type text,
    access_hash bigint DEFAULT 0 NOT NULL,
    removed_at timestamp with time zone DEFAULT now() NOT NULL,
    catalog_metadata jsonb,
    CONSTRAINT removed_channels_reason_check CHECK ((reason = ANY (ARRAY['owner'::text, 'gone'::text])))
);

--
-- Name: resource_activity_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.resource_activity_log (
    id integer NOT NULL,
    session_id integer NOT NULL,
    account_id bigint NOT NULL,
    action_type text NOT NULL,
    resource_ref text,
    success boolean DEFAULT false NOT NULL,
    error text,
    performed_at timestamp with time zone DEFAULT now()
);

--
-- Name: resource_activity_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.resource_activity_log_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: resource_activity_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.resource_activity_log_id_seq OWNED BY public.resource_activity_log.id;

--
-- Name: resource_activity_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.resource_activity_sessions (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    name text,
    account_ids bigint[] DEFAULT '{}'::bigint[] NOT NULL,
    resource_refs text[] DEFAULT '{}'::text[] NOT NULL,
    profile_type text DEFAULT 'mixed'::text NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    current_day integer DEFAULT 0 NOT NULL,
    target_days integer DEFAULT 14 NOT NULL,
    daily_actions integer DEFAULT 8 NOT NULL,
    last_run_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: resource_activity_sessions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.resource_activity_sessions_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: resource_activity_sessions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.resource_activity_sessions_id_seq OWNED BY public.resource_activity_sessions.id;

--
-- Name: resource_selection_invalidations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.resource_selection_invalidations (
    owner_id bigint NOT NULL,
    scope text NOT NULL,
    changed_at timestamp with time zone NOT NULL
);

--
-- Name: restriction_alert_cooldown; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.restriction_alert_cooldown (
    owner_id bigint NOT NULL,
    event_type text NOT NULL,
    entity_id bigint DEFAULT 0 NOT NULL,
    last_alerted timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: restriction_cleanup_receipts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.restriction_cleanup_receipts (
    operation_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    confirmation_id text NOT NULL,
    request_scope jsonb NOT NULL,
    response jsonb NOT NULL
);

--
-- Name: restriction_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.restriction_events (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    account_id bigint,
    bot_id bigint,
    event_type text NOT NULL,
    severity text DEFAULT 'warning'::text NOT NULL,
    details jsonb,
    alerted_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: restriction_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.restriction_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: restriction_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.restriction_events_id_seq OWNED BY public.restriction_events.id;

--
-- Name: rl_draft_versions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rl_draft_versions (
    draft_id bigint NOT NULL,
    version integer NOT NULL,
    body text NOT NULL,
    proofs jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: rl_drafts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rl_drafts (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    ref bigint NOT NULL,
    status text DEFAULT 'draft'::text NOT NULL,
    version integer DEFAULT 1 NOT NULL,
    approval_hash text,
    context_hash text,
    publish_after timestamp with time zone,
    msg_id bigint,
    note text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT rl_drafts_status_check CHECK ((status = ANY (ARRAY['draft'::text, 'approved'::text, 'sending'::text, 'published'::text, 'scheduled'::text, 'unknown'::text, 'refused'::text, 'withdrawn'::text])))
);

--
-- Name: rl_drafts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.rl_drafts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: rl_drafts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.rl_drafts_id_seq OWNED BY public.rl_drafts.id;

--
-- Name: rl_fact_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rl_fact_events (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    origin text NOT NULL,
    ref bigint NOT NULL,
    field text NOT NULL,
    value jsonb,
    outcome text NOT NULL,
    source text NOT NULL,
    reason text DEFAULT ''::text NOT NULL,
    at timestamp with time zone NOT NULL
);

--
-- Name: rl_fact_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.rl_fact_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: rl_fact_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.rl_fact_events_id_seq OWNED BY public.rl_fact_events.id;

--
-- Name: rl_facts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rl_facts (
    owner_id bigint NOT NULL,
    origin text NOT NULL,
    ref bigint NOT NULL,
    field text NOT NULL,
    value jsonb,
    outcome text NOT NULL,
    source text NOT NULL,
    reason text DEFAULT ''::text NOT NULL,
    at timestamp with time zone NOT NULL,
    CONSTRAINT rl_facts_origin_check CHECK ((origin = ANY (ARRAY['farm'::text, 'channel'::text, 'bot'::text]))),
    CONSTRAINT rl_facts_outcome_check CHECK ((outcome = ANY (ARRAY['attempting'::text, 'confirmed'::text, 'recorded'::text, 'refused'::text, 'unknown'::text])))
);

--
-- Name: rl_requests; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rl_requests (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    origin text NOT NULL,
    ref bigint NOT NULL,
    kind text NOT NULL,
    want jsonb DEFAULT '{}'::jsonb NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    not_before timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    CONSTRAINT rl_requests_kind_check CHECK ((kind = ANY (ARRAY['verify'::text, 'repair'::text]))),
    CONSTRAINT rl_requests_origin_check CHECK ((origin = ANY (ARRAY['farm'::text, 'channel'::text, 'bot'::text]))),
    CONSTRAINT rl_requests_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'running'::text, 'done'::text, 'partial'::text, 'failed'::text, 'unknown'::text, 'cancelled'::text])))
);

--
-- Name: rl_requests_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.rl_requests_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: rl_requests_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.rl_requests_id_seq OWNED BY public.rl_requests.id;

--
-- Name: rl_revisions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rl_revisions (
    owner_id bigint NOT NULL,
    origin text NOT NULL,
    ref bigint NOT NULL,
    rev integer NOT NULL,
    layer jsonb NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT rl_revisions_origin_check CHECK ((origin = ANY (ARRAY['farm'::text, 'channel'::text, 'bot'::text, 'farm_profile'::text]))),
    CONSTRAINT rl_revisions_rev_check CHECK ((rev > 0))
);

--
-- Name: routing_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.routing_log (
    id integer NOT NULL,
    from_bot_id bigint NOT NULL,
    to_bot_id bigint,
    user_id bigint NOT NULL,
    decision text NOT NULL,
    system_mode text,
    score_from real,
    score_to real,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: routing_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.routing_log_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: routing_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.routing_log_id_seq OWNED BY public.routing_log.id;

--
-- Name: routing_rules; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.routing_rules (
    id integer NOT NULL,
    source_bot_id bigint,
    target_bot_id bigint,
    trigger_event text NOT NULL,
    keyword text,
    weight double precision DEFAULT 1.0 NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: routing_rules_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.routing_rules_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: routing_rules_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.routing_rules_id_seq OWNED BY public.routing_rules.id;

--
-- Name: sales_evening; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sales_evening (
    owner_id bigint NOT NULL,
    sent_on date,
    muted boolean DEFAULT false NOT NULL
);

--
-- Name: sales_forgotten; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sales_forgotten (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    peer_id bigint NOT NULL,
    account_id bigint,
    access_hash bigint,
    username text DEFAULT ''::text NOT NULL,
    name text DEFAULT ''::text NOT NULL,
    ask_enc text NOT NULL,
    asked_at timestamp with time zone NOT NULL,
    status text DEFAULT 'new'::text NOT NULL,
    acted_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT sales_forgotten_status_check CHECK ((status = ANY (ARRAY['new'::text, 'sending'::text, 'sent'::text, 'skipped'::text])))
);

--
-- Name: sales_forgotten_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.sales_forgotten_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: sales_forgotten_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.sales_forgotten_id_seq OWNED BY public.sales_forgotten.id;

--
-- Name: sales_gift_claims; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sales_gift_claims (
    token text NOT NULL,
    order_id bigint NOT NULL,
    bot_id bigint NOT NULL,
    recipient_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    claimed_at timestamp with time zone,
    done_at timestamp with time zone
);

--
-- Name: sales_group_cards; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sales_group_cards (
    inline_message_id text NOT NULL,
    group_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: sales_group_members; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sales_group_members (
    id bigint NOT NULL,
    group_id bigint NOT NULL,
    chat_id bigint NOT NULL,
    username text DEFAULT ''::text NOT NULL,
    name text DEFAULT ''::text NOT NULL,
    invited_by bigint,
    order_id bigint,
    joined_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: sales_group_members_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.sales_group_members_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: sales_group_members_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.sales_group_members_id_seq OWNED BY public.sales_group_members.id;

--
-- Name: sales_groups; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sales_groups (
    id bigint NOT NULL,
    token text NOT NULL,
    owner_id bigint NOT NULL,
    bot_id bigint NOT NULL,
    persona_id bigint NOT NULL,
    product_id bigint NOT NULL,
    product_name text NOT NULL,
    creator_chat_id bigint NOT NULL,
    price_cents bigint NOT NULL,
    max_percent integer NOT NULL,
    size integer NOT NULL,
    status text DEFAULT 'open'::text NOT NULL,
    closes_at timestamp with time zone NOT NULL,
    closed_at timestamp with time zone,
    reminded_at timestamp with time zone,
    settled_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT sales_groups_status_check CHECK ((status = ANY (ARRAY['open'::text, 'won'::text, 'expired'::text])))
);

--
-- Name: sales_groups_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.sales_groups_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: sales_groups_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.sales_groups_id_seq OWNED BY public.sales_groups.id;

--
-- Name: sales_product_cards; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sales_product_cards (
    inline_message_id text NOT NULL,
    product_id bigint NOT NULL,
    sharer_chat_id bigint DEFAULT 0 NOT NULL,
    shown text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: sales_shop_notes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sales_shop_notes (
    person_id bigint NOT NULL,
    message_id bigint NOT NULL,
    bot_id bigint NOT NULL,
    customer_chat_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: sales_shops; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sales_shops (
    persona_id bigint NOT NULL,
    token text NOT NULL,
    title text NOT NULL,
    channel text DEFAULT ''::text NOT NULL,
    channel_ok boolean DEFAULT false NOT NULL,
    opens integer DEFAULT 0 NOT NULL,
    next_sync_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: sales_team; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sales_team (
    owner_id bigint NOT NULL,
    user_id bigint NOT NULL,
    role text NOT NULL,
    name text DEFAULT ''::text NOT NULL,
    on_shift boolean DEFAULT true NOT NULL,
    added_by bigint,
    added_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT sales_team_check CHECK ((owner_id <> user_id)),
    CONSTRAINT sales_team_role_check CHECK ((role = ANY (ARRAY['admin'::text, 'manager'::text, 'operator'::text])))
);

--
-- Name: sales_team_invites; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sales_team_invites (
    code text NOT NULL,
    owner_id bigint NOT NULL,
    role text NOT NULL,
    created_by bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone DEFAULT (now() + '7 days'::interval) NOT NULL,
    used_by bigint,
    used_at timestamp with time zone,
    CONSTRAINT sales_team_invites_role_check CHECK ((role = ANY (ARRAY['admin'::text, 'manager'::text, 'operator'::text])))
);

--
-- Name: sales_wallet_moves; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sales_wallet_moves (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    bot_id bigint NOT NULL,
    chat_id bigint NOT NULL,
    order_id bigint NOT NULL,
    kind text NOT NULL,
    cents bigint NOT NULL,
    currency text NOT NULL,
    notified_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT sales_wallet_moves_kind_check CHECK ((kind = ANY (ARRAY['earn'::text, 'spend'::text])))
);

--
-- Name: sales_wallet_moves_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.sales_wallet_moves_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: sales_wallet_moves_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.sales_wallet_moves_id_seq OWNED BY public.sales_wallet_moves.id;

--
-- Name: saved_segments; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.saved_segments (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    filters jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: saved_segments_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.saved_segments_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: saved_segments_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.saved_segments_id_seq OWNED BY public.saved_segments.id;

--
-- Name: saved_views; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.saved_views (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    kind text NOT NULL,
    name text NOT NULL,
    params jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: saved_views_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.saved_views_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: saved_views_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.saved_views_id_seq OWNED BY public.saved_views.id;

--
-- Name: scheduled_broadcasts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.scheduled_broadcasts (
    id integer NOT NULL,
    bot_id bigint NOT NULL,
    message_text text NOT NULL,
    execute_at timestamp with time zone NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    created_by bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    repeat_interval_min integer DEFAULT 0,
    claimed_at timestamp with time zone,
    broadcast_id bigint
);

--
-- Name: scheduled_broadcasts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.scheduled_broadcasts_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: scheduled_broadcasts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.scheduled_broadcasts_id_seq OWNED BY public.scheduled_broadcasts.id;

--
-- Name: search_alert_cooldown; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.search_alert_cooldown (
    keyword_id integer NOT NULL,
    entity_id text NOT NULL,
    event_type text NOT NULL,
    last_alerted timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: search_change_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.search_change_events (
    id bigint NOT NULL,
    run_id uuid NOT NULL,
    snapshot_id uuid NOT NULL,
    keyword_id integer NOT NULL,
    entity_id text NOT NULL,
    account_id integer NOT NULL,
    event_type text NOT NULL,
    old_rank integer,
    new_rank integer,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    confirmed boolean DEFAULT false NOT NULL,
    confirmed_at timestamp with time zone,
    confirming_snapshot_id uuid,
    alerted boolean DEFAULT false NOT NULL,
    alerted_at timestamp with time zone,
    CONSTRAINT search_change_events_event_type_check CHECK ((event_type = ANY (ARRAY['APPEARED'::text, 'DISAPPEARED'::text, 'POSITION_CHANGED'::text])))
);

--
-- Name: search_change_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.search_change_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: search_change_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.search_change_events_id_seq OWNED BY public.search_change_events.id;

--
-- Name: search_keywords; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.search_keywords (
    id integer NOT NULL,
    bot_id integer NOT NULL,
    owner_id bigint NOT NULL,
    keyword text NOT NULL,
    region text DEFAULT 'all'::text,
    is_active boolean DEFAULT true,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: search_keywords_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.search_keywords_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: search_keywords_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.search_keywords_id_seq OWNED BY public.search_keywords.id;

--
-- Name: search_memory; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.search_memory (
    owner_id bigint NOT NULL,
    keyword text NOT NULL,
    search_count integer DEFAULT 1 NOT NULL,
    last_searched timestamp with time zone DEFAULT now() NOT NULL,
    first_searched timestamp with time zone DEFAULT now() NOT NULL,
    affinity_score numeric(5,2) DEFAULT 0 NOT NULL
);

--
-- Name: search_observations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.search_observations (
    id bigint NOT NULL,
    snapshot_id uuid NOT NULL,
    entity_id text NOT NULL,
    found boolean NOT NULL,
    rank integer,
    observed_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: search_observations_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.search_observations_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: search_observations_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.search_observations_id_seq OWNED BY public.search_observations.id;

--
-- Name: search_rankings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.search_rankings (
    id integer NOT NULL,
    keyword_id integer NOT NULL,
    bot_id bigint NOT NULL,
    "position" integer,
    checked_at timestamp with time zone DEFAULT now()
);

--
-- Name: search_rankings_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.search_rankings_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: search_rankings_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.search_rankings_id_seq OWNED BY public.search_rankings.id;

--
-- Name: search_snapshots; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.search_snapshots (
    snapshot_id uuid DEFAULT gen_random_uuid() NOT NULL,
    run_id uuid NOT NULL,
    keyword_id integer NOT NULL,
    account_id integer NOT NULL,
    keyword text NOT NULL,
    results jsonb NOT NULL,
    result_count integer NOT NULL,
    truncated boolean DEFAULT false NOT NULL,
    search_limit integer DEFAULT 20 NOT NULL,
    captured_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: secret_answers; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.secret_answers (
    id bigint NOT NULL,
    round_id bigint NOT NULL,
    user_id bigint NOT NULL,
    name text DEFAULT ''::text NOT NULL,
    body_enc text DEFAULT ''::text NOT NULL,
    done boolean DEFAULT false NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: secret_answers_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.secret_answers_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: secret_answers_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.secret_answers_id_seq OWNED BY public.secret_answers.id;

--
-- Name: secret_cards; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.secret_cards (
    inline_message_id text NOT NULL,
    round_id bigint NOT NULL
);

--
-- Name: secret_matches; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.secret_matches (
    round_id bigint NOT NULL,
    pair_key text NOT NULL
);

--
-- Name: secret_rounds; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.secret_rounds (
    id bigint NOT NULL,
    token text NOT NULL,
    kind text NOT NULL,
    title text NOT NULL,
    options jsonb DEFAULT '[]'::jsonb NOT NULL,
    creator_id bigint NOT NULL,
    status text DEFAULT 'open'::text NOT NULL,
    result jsonb,
    used_at timestamp with time zone,
    closes_at timestamp with time zone,
    closed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT secret_rounds_kind_check CHECK ((kind = ANY (ARRAY['choice'::text, 'if'::text, 'match'::text]))),
    CONSTRAINT secret_rounds_status_check CHECK ((status = ANY (ARRAY['open'::text, 'closed'::text])))
);

--
-- Name: secret_rounds_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.secret_rounds_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: secret_rounds_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.secret_rounds_id_seq OWNED BY public.secret_rounds.id;

--
-- Name: security_violations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.security_violations (
    id bigint NOT NULL,
    user_id bigint NOT NULL,
    attempt_type text NOT NULL,
    details jsonb,
    ip_address text,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: security_violations_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.security_violations_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: security_violations_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.security_violations_id_seq OWNED BY public.security_violations.id;

--
-- Name: seen_entities; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.seen_entities (
    entity_id bigint NOT NULL,
    entity_type text NOT NULL,
    chat_id bigint DEFAULT 0 NOT NULL,
    seen_at timestamp with time zone DEFAULT now() NOT NULL,
    first_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    sighting_count integer DEFAULT 1 NOT NULL,
    CONSTRAINT seen_entities_entity_type_check CHECK ((entity_type = ANY (ARRAY['user'::text, 'bot'::text, 'channel'::text, 'group'::text, 'supergroup'::text])))
);

--
-- Name: self_promo_campaigns; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.self_promo_campaigns (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    title text NOT NULL,
    target_kind text NOT NULL,
    target_ref bigint,
    target_url text NOT NULL,
    body text NOT NULL,
    button_text text DEFAULT ''::text NOT NULL,
    bot_ids bigint[] DEFAULT '{}'::bigint[] NOT NULL,
    channel_ids bigint[] DEFAULT '{}'::bigint[] NOT NULL,
    segment text DEFAULT 'all'::text NOT NULL,
    skip_target_audience boolean DEFAULT true NOT NULL,
    cooldown_days integer DEFAULT 7 NOT NULL,
    auto_days integer DEFAULT 0 NOT NULL,
    next_auto_at timestamp with time zone,
    deep_link_id integer,
    status text DEFAULT 'active'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    last_run_at timestamp with time zone,
    CONSTRAINT self_promo_campaigns_auto_days_check CHECK (((auto_days >= 0) AND (auto_days <= 90))),
    CONSTRAINT self_promo_campaigns_cooldown_days_check CHECK (((cooldown_days >= 0) AND (cooldown_days <= 90))),
    CONSTRAINT self_promo_campaigns_status_check CHECK ((status = ANY (ARRAY['active'::text, 'paused'::text, 'archived'::text]))),
    CONSTRAINT self_promo_campaigns_target_kind_check CHECK ((target_kind = ANY (ARRAY['bot'::text, 'channel'::text, 'link'::text])))
);

--
-- Name: self_promo_campaigns_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.self_promo_campaigns_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: self_promo_campaigns_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.self_promo_campaigns_id_seq OWNED BY public.self_promo_campaigns.id;

--
-- Name: self_promo_launches; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.self_promo_launches (
    id bigint NOT NULL,
    campaign_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    trigger text DEFAULT 'manual'::text NOT NULL,
    recipients integer DEFAULT 0 NOT NULL,
    channel_posts integer DEFAULT 0 NOT NULL,
    broadcast_ids bigint[] DEFAULT '{}'::bigint[] NOT NULL,
    op_ids bigint[] DEFAULT '{}'::bigint[] NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: self_promo_launches_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.self_promo_launches_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: self_promo_launches_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.self_promo_launches_id_seq OWNED BY public.self_promo_launches.id;

--
-- Name: self_promo_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.self_promo_runs (
    id bigint NOT NULL,
    template_id integer,
    run_type text DEFAULT 'channel_post'::text NOT NULL,
    initiated_by bigint NOT NULL,
    sent integer DEFAULT 0,
    failed integer DEFAULT 0,
    status text DEFAULT 'running'::text,
    created_at timestamp with time zone DEFAULT now(),
    completed_at timestamp with time zone
);

--
-- Name: self_promo_runs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.self_promo_runs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: self_promo_runs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.self_promo_runs_id_seq OWNED BY public.self_promo_runs.id;

--
-- Name: self_promo_sends; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.self_promo_sends (
    campaign_id bigint NOT NULL,
    user_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    bot_id bigint NOT NULL,
    launch_id bigint,
    sent_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: self_promo_templates; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.self_promo_templates (
    id integer NOT NULL,
    style text DEFAULT 'direct'::text NOT NULL,
    title text NOT NULL,
    content text NOT NULL,
    cta_text text,
    cta_url text,
    add_referral boolean DEFAULT true,
    is_active boolean DEFAULT true,
    use_count integer DEFAULT 0,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: self_promo_templates_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.self_promo_templates_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: self_promo_templates_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.self_promo_templates_id_seq OWNED BY public.self_promo_templates.id;

--
-- Name: seller_public; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.seller_public (
    owner_id bigint NOT NULL,
    published boolean DEFAULT false NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    in_search boolean DEFAULT false NOT NULL,
    join_lead boolean DEFAULT false NOT NULL
);

--
-- Name: seo_ai_suggestions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.seo_ai_suggestions (
    owner_id bigint NOT NULL,
    chan_id bigint NOT NULL,
    title text,
    about text,
    username text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: seo_score_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.seo_score_history (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    entity_type text DEFAULT 'bot'::text NOT NULL,
    entity_id bigint NOT NULL,
    score integer NOT NULL,
    tips_json text,
    checked_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: seo_score_history_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.seo_score_history_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: seo_score_history_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.seo_score_history_id_seq OWNED BY public.seo_score_history.id;

--
-- Name: sheets_connections; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sheets_connections (
    owner_id bigint NOT NULL,
    client_email text NOT NULL,
    credentials_enc text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: shield_actions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.shield_actions (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    account_id bigint NOT NULL,
    action character varying(16) NOT NULL,
    risk_score double precision,
    ban_probability double precision,
    note text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: shield_actions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.shield_actions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: shield_actions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.shield_actions_id_seq OWNED BY public.shield_actions.id;

--
-- Name: shield_configs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.shield_configs (
    owner_id bigint NOT NULL,
    risk_threshold double precision DEFAULT 0.7,
    ban_prob_threshold double precision DEFAULT 0.5,
    auto_pause boolean DEFAULT true,
    notify_admin boolean DEFAULT true,
    cool_duration_hours integer DEFAULT 24,
    updated_at timestamp with time zone DEFAULT now(),
    preset text,
    pause_risk_threshold double precision,
    pause_ban_threshold double precision,
    cool_hours integer,
    response_mode text,
    exempt_account_ids bigint[],
    guard_sessions boolean DEFAULT false NOT NULL,
    guard_twofa boolean DEFAULT true NOT NULL,
    guard_reserve boolean DEFAULT false NOT NULL,
    guard_reset boolean DEFAULT true NOT NULL
);

--
-- Name: short_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.short_links (
    code text NOT NULL,
    owner_id bigint NOT NULL,
    target_url text NOT NULL,
    title text,
    clicks bigint DEFAULT 0 NOT NULL,
    disabled boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_click_at timestamp with time zone,
    expires_at timestamp with time zone,
    tags text
);

--
-- Name: showcase_layers; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.showcase_layers (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    mother_ref text NOT NULL,
    channel_id bigint NOT NULL,
    access_hash bigint DEFAULT 0 NOT NULL,
    showcase_ref text NOT NULL,
    creator_account_id bigint,
    status text DEFAULT 'active'::text NOT NULL,
    last_wave_at timestamp with time zone,
    waves_released integer DEFAULT 0 NOT NULL,
    active_link text,
    active_link_limit integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    burned_at timestamp with time zone,
    burn_reason text
);

--
-- Name: showcase_layers_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.showcase_layers_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: showcase_layers_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.showcase_layers_id_seq OWNED BY public.showcase_layers.id;

--
-- Name: smart_tag_rules; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.smart_tag_rules (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    rule_type text DEFAULT 'field_match'::text NOT NULL,
    conditions jsonb DEFAULT '{}'::jsonb NOT NULL,
    tag text NOT NULL,
    is_active boolean DEFAULT true,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: smart_tag_rules_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.smart_tag_rules_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: smart_tag_rules_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.smart_tag_rules_id_seq OWNED BY public.smart_tag_rules.id;

--
-- Name: smm_panels; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.smm_panels (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    api_url text NOT NULL,
    api_key_enc text NOT NULL,
    service_id text DEFAULT ''::text,
    is_active boolean DEFAULT true,
    balance numeric(10,2) DEFAULT 0,
    last_checked timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: smm_panels_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.smm_panels_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: smm_panels_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.smm_panels_id_seq OWNED BY public.smm_panels.id;

--
-- Name: sp_branches; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sp_branches (
    project_id bigint NOT NULL,
    name text NOT NULL,
    head_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: sp_fact_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sp_fact_log (
    id bigint NOT NULL,
    project_id bigint NOT NULL,
    key text NOT NULL,
    action text NOT NULL,
    value text DEFAULT ''::text NOT NULL,
    source text DEFAULT ''::text NOT NULL,
    ref text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT sp_fact_log_action_check CHECK ((action = ANY (ARRAY['set'::text, 'confirm'::text, 'delete'::text])))
);

--
-- Name: sp_fact_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.sp_fact_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: sp_fact_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.sp_fact_log_id_seq OWNED BY public.sp_fact_log.id;

--
-- Name: sp_facts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sp_facts (
    project_id bigint NOT NULL,
    key text NOT NULL,
    value text NOT NULL,
    source text NOT NULL,
    ref text DEFAULT ''::text NOT NULL,
    valid_days integer DEFAULT 0 NOT NULL,
    checked_on date DEFAULT CURRENT_DATE NOT NULL,
    revision integer DEFAULT 1 NOT NULL,
    CONSTRAINT sp_facts_source_check CHECK ((source = ANY (ARRAY['owner'::text, 'document'::text, 'url'::text, 'guess'::text, 'ai'::text])))
);

--
-- Name: sp_projects; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sp_projects (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    kind text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    community_id bigint,
    synced_version bigint,
    synced_config jsonb,
    synced_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT sp_projects_kind_check CHECK ((kind = ANY (ARRAY['community'::text, 'workbench'::text]))),
    CONSTRAINT sp_projects_status_check CHECK ((status = ANY (ARRAY['active'::text, 'archived'::text])))
);

--
-- Name: sp_projects_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.sp_projects_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: sp_projects_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.sp_projects_id_seq OWNED BY public.sp_projects.id;

--
-- Name: sp_rejections; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sp_rejections (
    project_id bigint NOT NULL,
    ident text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: sp_versions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sp_versions (
    id bigint NOT NULL,
    project_id bigint NOT NULL,
    parent_id bigint,
    merged_id bigint,
    model jsonb NOT NULL,
    digest text NOT NULL,
    source text NOT NULL,
    reason text DEFAULT ''::text NOT NULL,
    changes jsonb DEFAULT '[]'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: sp_versions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.sp_versions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: sp_versions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.sp_versions_id_seq OWNED BY public.sp_versions.id;

--
-- Name: stars_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.stars_events (
    id bigint NOT NULL,
    experiment_id bigint,
    bot_id bigint NOT NULL,
    user_id bigint NOT NULL,
    variant character varying(2) NOT NULL,
    event_type character varying(16) NOT NULL,
    stars_amount integer DEFAULT 0,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: stars_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.stars_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: stars_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.stars_events_id_seq OWNED BY public.stars_events.id;

--
-- Name: stars_experiments; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.stars_experiments (
    id bigint NOT NULL,
    bot_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name character varying(128) NOT NULL,
    content_type character varying(64) DEFAULT 'message'::character varying,
    price_a integer NOT NULL,
    price_b integer NOT NULL,
    impressions_a integer DEFAULT 0,
    conversions_a integer DEFAULT 0,
    revenue_a integer DEFAULT 0,
    impressions_b integer DEFAULT 0,
    conversions_b integer DEFAULT 0,
    revenue_b integer DEFAULT 0,
    status character varying(16) DEFAULT 'active'::character varying,
    winner character varying(2),
    significance double precision,
    created_at timestamp with time zone DEFAULT now(),
    completed_at timestamp with time zone
);

--
-- Name: stars_experiments_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.stars_experiments_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: stars_experiments_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.stars_experiments_id_seq OWNED BY public.stars_experiments.id;

--
-- Name: stars_transactions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.stars_transactions (
    id bigint NOT NULL,
    bot_id bigint NOT NULL,
    user_id bigint NOT NULL,
    stars_amount integer NOT NULL,
    description text,
    transaction_id character varying(128),
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: stars_transactions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.stars_transactions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: stars_transactions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.stars_transactions_id_seq OWNED BY public.stars_transactions.id;

--
-- Name: strike_access; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.strike_access (
    user_id bigint NOT NULL,
    purchased_at timestamp with time zone DEFAULT now(),
    payment_ref text,
    granted_by bigint,
    mode text DEFAULT 'normal'::text
);

--
-- Name: strike_appeals; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.strike_appeals (
    id text NOT NULL,
    owner_id bigint NOT NULL,
    account_id bigint,
    reason text,
    status text DEFAULT 'submitted'::text NOT NULL,
    emails_sent integer DEFAULT 0 NOT NULL,
    details text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: strike_email_accounts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.strike_email_accounts (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    email text NOT NULL,
    smtp_host text NOT NULL,
    smtp_port integer DEFAULT 587 NOT NULL,
    smtp_pass text NOT NULL,
    display_name text,
    is_active boolean DEFAULT true NOT NULL,
    fail_count integer DEFAULT 0 NOT NULL,
    last_used_at timestamp with time zone,
    added_at timestamp with time zone DEFAULT now() NOT NULL,
    auth_type text DEFAULT 'password'::text NOT NULL,
    oauth_provider text,
    oauth_refresh_token text,
    oauth_access_token text,
    oauth_expires_at timestamp with time zone,
    oauth_scopes text[] DEFAULT '{}'::text[]
);

--
-- Name: strike_email_accounts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.strike_email_accounts_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: strike_email_accounts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.strike_email_accounts_id_seq OWNED BY public.strike_email_accounts.id;

--
-- Name: strike_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.strike_history (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    target text NOT NULL,
    reason text DEFAULT 'spam'::text NOT NULL,
    preset text,
    accounts_used integer DEFAULT 0,
    peer_reported integer DEFAULT 0,
    msgs_reported integer DEFAULT 0,
    pinned_reported integer DEFAULT 0,
    admins_reported integer DEFAULT 0,
    network_nodes integer DEFAULT 0,
    network_reports integer DEFAULT 0,
    blocked integer DEFAULT 0,
    verified_down boolean,
    duration_s double precision DEFAULT 0,
    abuse_form_ok boolean DEFAULT false,
    spambot_escalation text DEFAULT 'skipped'::text,
    created_at timestamp with time zone DEFAULT now(),
    msgs_fetched integer DEFAULT 0,
    accounts_ok integer DEFAULT 0,
    accounts_flood integer DEFAULT 0,
    accounts_banned integer DEFAULT 0,
    accounts_failed integer DEFAULT 0,
    infra_domains integer DEFAULT 0,
    infra_apwg_sent integer DEFAULT 0,
    infra_registrar_sent integer DEFAULT 0
);

--
-- Name: strike_history_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.strike_history_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: strike_history_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.strike_history_id_seq OWNED BY public.strike_history.id;

--
-- Name: strike_reports; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.strike_reports (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    target text NOT NULL,
    category text NOT NULL,
    tg_reports_sent integer DEFAULT 0 NOT NULL,
    emails_sent integer DEFAULT 0 NOT NULL,
    total_reports integer DEFAULT 0 NOT NULL,
    details jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: strike_reports_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.strike_reports_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: strike_reports_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.strike_reports_id_seq OWNED BY public.strike_reports.id;

--
-- Name: subscription_gate_channels; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.subscription_gate_channels (
    id integer NOT NULL,
    channel_username text NOT NULL,
    channel_title text DEFAULT ''::text NOT NULL,
    added_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: subscription_gate_channels_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.subscription_gate_channels_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: subscription_gate_channels_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.subscription_gate_channels_id_seq OWNED BY public.subscription_gate_channels.id;

--
-- Name: subscription_trials; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.subscription_trials (
    owner_id bigint NOT NULL,
    granted_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    days integer NOT NULL,
    account_tg_user_ids bigint[] DEFAULT '{}'::bigint[] NOT NULL
);

--
-- Name: subscriptions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.subscriptions (
    id integer NOT NULL,
    user_id bigint NOT NULL,
    plan text NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    tier text,
    CONSTRAINT subscriptions_plan_check CHECK ((plan = ANY (ARRAY['free'::text, 'paid'::text, 'starter'::text, 'pro'::text, 'enterprise'::text])))
);

--
-- Name: subscriptions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.subscriptions_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: subscriptions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.subscriptions_id_seq OWNED BY public.subscriptions.id;

--
-- Name: system_health_snapshots; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.system_health_snapshots (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    health_score integer DEFAULT 0 NOT NULL,
    accounts_ready integer DEFAULT 0 NOT NULL,
    accounts_total integer DEFAULT 0 NOT NULL,
    accounts_in_cooldown integer DEFAULT 0 NOT NULL,
    avg_trust_score double precision DEFAULT 0 NOT NULL,
    ops_pending integer DEFAULT 0 NOT NULL,
    ops_running integer DEFAULT 0 NOT NULL,
    ops_failed_24h integer DEFAULT 0 NOT NULL,
    ops_done_24h integer DEFAULT 0 NOT NULL,
    proxies_healthy integer DEFAULT 0 NOT NULL,
    proxies_total integer DEFAULT 0 NOT NULL,
    active_alerts integer DEFAULT 0 NOT NULL,
    active_anomalies integer DEFAULT 0 NOT NULL,
    active_recoveries integer DEFAULT 0 NOT NULL,
    components jsonb DEFAULT '{}'::jsonb NOT NULL,
    snapshot_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: system_health_snapshots_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.system_health_snapshots_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: system_health_snapshots_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.system_health_snapshots_id_seq OWNED BY public.system_health_snapshots.id;

--
-- Name: system_mode; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.system_mode (
    id integer DEFAULT 1 NOT NULL,
    mode text DEFAULT 'manual'::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT system_mode_mode_check CHECK ((mode = ANY (ARRAY['manual'::text, 'assisted'::text, 'autopilot'::text, 'growth'::text, 'experiment'::text, 'stability'::text])))
);

--
-- Name: tg_accounts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.tg_accounts (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    phone text NOT NULL,
    session_str text NOT NULL,
    tg_user_id bigint,
    first_name text DEFAULT ''::text,
    username text DEFAULT ''::text,
    added_at timestamp with time zone DEFAULT now(),
    last_used timestamp with time zone,
    is_active boolean DEFAULT true,
    device_model text,
    system_version text,
    app_version text,
    trust_score double precision DEFAULT 1.0 NOT NULL,
    flood_count_7d integer DEFAULT 0 NOT NULL,
    cooldown_until timestamp with time zone,
    last_flood_at timestamp with time zone,
    account_notes text,
    cluster text,
    proxy_id integer,
    last_low_trust_alert timestamp with time zone,
    added_by bigint,
    acc_status text DEFAULT 'active'::text,
    status_checked_at timestamp with time zone,
    status_reason text,
    last_real_check_at timestamp with time zone,
    real_check_status text,
    lang_code text DEFAULT 'ru'::text,
    system_lang_code text DEFAULT 'ru-RU'::text,
    last_warmup_at timestamp with time zone,
    warmup_level text,
    tags text[] DEFAULT '{}'::text[],
    pool text,
    labels text[] DEFAULT '{}'::text[],
    warnings text[] DEFAULT '{}'::text[],
    project text,
    cooldown_cleared_at timestamp with time zone,
    in_operation boolean DEFAULT false,
    session_fp text,
    stage text,
    cf_relay_url text,
    is_premium boolean,
    has_photo boolean,
    profile_checked_at timestamp with time zone,
    gender text,
    op_lease_until timestamp with time zone,
    op_lease_owner text,
    session_conflict_at timestamp with time zone,
    api_id bigint,
    listener_enabled boolean DEFAULT false NOT NULL,
    readiness_level text,
    risk_cleared_at timestamp with time zone,
    shield_paused_until timestamp with time zone,
    twofa_enc text,
    last_spambot_check_at timestamp with time zone,
    foreign_sessions integer DEFAULT 0 NOT NULL,
    foreign_session_hashes bigint[],
    sessions_checked_at timestamp with time zone,
    twofa_on boolean,
    own_session_at timestamp with time zone,
    reserve_session_enc text,
    reserve_auth_hash bigint,
    reserve_made_at timestamp with time zone,
    reserve_checked_at timestamp with time zone,
    trusted_session_hashes bigint[],
    service_seen_msg_id bigint,
    login_code_read_at timestamp with time zone,
    twofa_reset_until timestamp with time zone,
    twofa_mismatch_at timestamp with time zone,
    recovery_email_fp text,
    health_state_revision bigint DEFAULT 0 NOT NULL,
    listener_state text,
    listener_reason text,
    listener_state_at timestamp with time zone,
    listener_connected_at timestamp with time zone
);

--
-- Name: tg_accounts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.tg_accounts_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: tg_accounts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.tg_accounts_id_seq OWNED BY public.tg_accounts.id;

--
-- Name: tg_block_waves; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.tg_block_waves (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    detected_at timestamp with time zone DEFAULT now() NOT NULL,
    blocked_channels integer DEFAULT 0 NOT NULL,
    lost_channels integer DEFAULT 0 NOT NULL,
    dead_bots integer DEFAULT 0 NOT NULL,
    total integer DEFAULT 0 NOT NULL,
    names jsonb DEFAULT '[]'::jsonb NOT NULL
);

--
-- Name: tg_block_waves_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.tg_block_waves_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: tg_block_waves_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.tg_block_waves_id_seq OWNED BY public.tg_block_waves.id;

--
-- Name: tg_channels; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.tg_channels (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    title text,
    username text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    is_private boolean DEFAULT false
);

--
-- Name: tg_cloud_blobs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.tg_cloud_blobs (
    locator text NOT NULL,
    owner_id bigint NOT NULL,
    data bytea NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: tg_cloud_chunk_locs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.tg_cloud_chunk_locs (
    id bigint NOT NULL,
    chunk_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    replica integer DEFAULT 0 NOT NULL,
    acc_id bigint,
    channel_id bigint,
    message_id bigint,
    locator text NOT NULL,
    status text DEFAULT 'stored'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: tg_cloud_chunk_locs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.tg_cloud_chunk_locs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: tg_cloud_chunk_locs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.tg_cloud_chunk_locs_id_seq OWNED BY public.tg_cloud_chunk_locs.id;

--
-- Name: tg_cloud_chunks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.tg_cloud_chunks (
    id bigint NOT NULL,
    file_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    ord integer NOT NULL,
    size_bytes bigint DEFAULT 0 NOT NULL,
    sha256 text DEFAULT ''::text NOT NULL,
    acc_id bigint,
    channel_id bigint,
    message_id bigint,
    locator text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL
);

--
-- Name: tg_cloud_chunks_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.tg_cloud_chunks_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: tg_cloud_chunks_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.tg_cloud_chunks_id_seq OWNED BY public.tg_cloud_chunks.id;

--
-- Name: tg_cloud_files; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.tg_cloud_files (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text DEFAULT ''::text NOT NULL,
    size_bytes bigint DEFAULT 0 NOT NULL,
    chunk_count integer DEFAULT 0 NOT NULL,
    sha256 text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: tg_cloud_files_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.tg_cloud_files_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: tg_cloud_files_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.tg_cloud_files_id_seq OWNED BY public.tg_cloud_files.id;

--
-- Name: tg_cloud_quota; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.tg_cloud_quota (
    owner_id bigint NOT NULL,
    limit_bytes bigint DEFAULT 0 NOT NULL,
    used_bytes bigint DEFAULT 0 NOT NULL,
    paid boolean DEFAULT false NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: tg_cloud_storekeepers; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.tg_cloud_storekeepers (
    acc_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    channel_id bigint NOT NULL,
    access_hash bigint DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: tracked_keywords; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.tracked_keywords (
    id integer NOT NULL,
    bot_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    keyword text NOT NULL,
    is_active boolean DEFAULT true,
    created_at timestamp with time zone DEFAULT now(),
    notify_enabled boolean DEFAULT true NOT NULL,
    region text DEFAULT 'ru'::text NOT NULL
);

--
-- Name: tracked_keywords_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.tracked_keywords_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: tracked_keywords_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.tracked_keywords_id_seq OWNED BY public.tracked_keywords.id;

--
-- Name: ui_screen_panels; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ui_screen_panels (
    owner_id bigint NOT NULL,
    screen text NOT NULL,
    buttons jsonb DEFAULT '[]'::jsonb NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: unified_contacts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.unified_contacts (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    owner_id bigint NOT NULL,
    telegram_user_id bigint,
    username text,
    first_name text,
    last_name text,
    patronymic text,
    display_name text,
    phones jsonb DEFAULT '[]'::jsonb,
    emails jsonb DEFAULT '[]'::jsonb,
    company text,
    "position" text,
    websites jsonb DEFAULT '[]'::jsonb,
    addresses jsonb DEFAULT '[]'::jsonb,
    birthday date,
    notes text DEFAULT ''::text,
    tags text[] DEFAULT '{}'::text[],
    color_label text,
    is_favorite boolean DEFAULT false,
    is_premium boolean DEFAULT false,
    custom_avatar_url text,
    importance_level integer DEFAULT 0,
    user_rating integer DEFAULT 0,
    custom_fields jsonb DEFAULT '{}'::jsonb,
    discovered_at timestamp with time zone DEFAULT now(),
    last_synced_at timestamp with time zone,
    last_changed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now(),
    trust_score real DEFAULT 1.0,
    merge_confidence real,
    persona_type text DEFAULT 'personal'::text,
    identity_hash text,
    digital_footprint jsonb DEFAULT '{}'::jsonb,
    last_active_at timestamp with time zone,
    source_accounts_count integer DEFAULT 1,
    is_verified boolean DEFAULT false,
    is_mutual boolean DEFAULT false,
    registered_estimate date,
    last_seen_type text,
    last_seen_at timestamp with time zone,
    gender text,
    excluded boolean DEFAULT false NOT NULL,
    excluded_at timestamp with time zone
);

--
-- Name: user_activity; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.user_activity (
    id integer NOT NULL,
    bot_id bigint NOT NULL,
    user_id bigint NOT NULL,
    message_count integer DEFAULT 1 NOT NULL,
    last_seen timestamp with time zone DEFAULT now() NOT NULL,
    first_seen timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: user_activity_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.user_activity_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: user_activity_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.user_activity_id_seq OWNED BY public.user_activity.id;

--
-- Name: user_leads; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.user_leads (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    tg_user_id bigint NOT NULL,
    username text,
    first_name text,
    last_name text,
    language_code text,
    is_premium boolean DEFAULT false NOT NULL,
    source_kind text DEFAULT 'start'::text NOT NULL,
    source_bot_id bigint DEFAULT 0 NOT NULL,
    source_chat_id bigint DEFAULT 0 NOT NULL,
    source_title text DEFAULT ''::text NOT NULL,
    contact_id uuid,
    status text DEFAULT 'new'::text NOT NULL,
    events integer DEFAULT 1 NOT NULL,
    first_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_event_at timestamp with time zone DEFAULT now() NOT NULL,
    last_action text,
    last_action_at timestamp with time zone,
    tg_phone text,
    phone_state text,
    phone_checked_at timestamp with time zone,
    replies integer DEFAULT 0 NOT NULL,
    last_inbound_at timestamp with time zone
);

--
-- Name: user_leads_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.user_leads_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: user_leads_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.user_leads_id_seq OWNED BY public.user_leads.id;

--
-- Name: user_payment_methods; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.user_payment_methods (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    method_type text NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: user_payment_methods_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.user_payment_methods_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: user_payment_methods_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.user_payment_methods_id_seq OWNED BY public.user_payment_methods.id;

--
-- Name: user_proxies; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.user_proxies (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    label text,
    proxy_url text NOT NULL,
    proxy_type text DEFAULT 'socks5'::text,
    is_active boolean DEFAULT true,
    last_check timestamp with time zone,
    is_alive boolean,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    geo_country text,
    geo_city text,
    latency_avg_ms integer,
    success_rate numeric(5,2) DEFAULT 100,
    last_checked_at timestamp with time zone,
    dc_affinity integer,
    consecutive_failures integer DEFAULT 0,
    proxy_fp text,
    is_backup boolean DEFAULT false,
    dead_notified_at timestamp with time zone
);

--
-- Name: user_proxies_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.user_proxies_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: user_proxies_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.user_proxies_id_seq OWNED BY public.user_proxies.id;

--
-- Name: user_tags; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.user_tags (
    id integer NOT NULL,
    bot_id bigint NOT NULL,
    user_id bigint NOT NULL,
    tag text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: user_tags_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.user_tags_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: user_tags_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.user_tags_id_seq OWNED BY public.user_tags.id;

--
-- Name: va_admin_drafts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.va_admin_drafts (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    channel_id bigint NOT NULL,
    pillar text,
    body text NOT NULL,
    reasons jsonb DEFAULT '[]'::jsonb NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    is_intro boolean DEFAULT false NOT NULL,
    op_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    decided_at timestamp with time zone,
    reject_reason text,
    media_id bigint,
    CONSTRAINT va_admin_drafts_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'published'::text, 'rejected'::text, 'expired'::text, 'failed'::text])))
);

--
-- Name: va_admin_drafts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.va_admin_drafts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: va_admin_drafts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.va_admin_drafts_id_seq OWNED BY public.va_admin_drafts.id;

--
-- Name: va_admin_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.va_admin_events (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    channel_id bigint NOT NULL,
    kind text NOT NULL,
    text text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: va_admin_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.va_admin_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: va_admin_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.va_admin_events_id_seq OWNED BY public.va_admin_events.id;

--
-- Name: va_admin_plan; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.va_admin_plan (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    channel_id bigint NOT NULL,
    slot_at timestamp with time zone NOT NULL,
    pillar text DEFAULT ''::text NOT NULL,
    topic text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'planned'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    body text,
    written_at timestamp with time zone,
    write_attempts integer DEFAULT 0 NOT NULL,
    CONSTRAINT va_admin_plan_status_check CHECK ((status = ANY (ARRAY['planned'::text, 'done'::text, 'skipped'::text])))
);

--
-- Name: va_admin_plan_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.va_admin_plan_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: va_admin_plan_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.va_admin_plan_id_seq OWNED BY public.va_admin_plan.id;

--
-- Name: va_channel_admin; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.va_channel_admin (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    channel_id bigint NOT NULL,
    enabled boolean DEFAULT false NOT NULL,
    topic text DEFAULT ''::text NOT NULL,
    audience text DEFAULT ''::text NOT NULL,
    tone text DEFAULT ''::text NOT NULL,
    notes text DEFAULT ''::text NOT NULL,
    project_info text DEFAULT ''::text NOT NULL,
    lead_contact text DEFAULT ''::text NOT NULL,
    brief jsonb DEFAULT '{}'::jsonb NOT NULL,
    posts_per_day integer DEFAULT 2 NOT NULL,
    window_start integer DEFAULT 9 NOT NULL,
    window_end integer DEFAULT 21 NOT NULL,
    tz_offset integer DEFAULT 3 NOT NULL,
    publish_mode text DEFAULT 'auto'::text NOT NULL,
    intro_pending boolean DEFAULT true NOT NULL,
    next_post_at timestamp with time zone,
    last_post_at timestamp with time zone,
    last_error text,
    fail_streak integer DEFAULT 0 NOT NULL,
    setup_done boolean DEFAULT false NOT NULL,
    last_op_id bigint,
    alerted_at timestamp with time zone,
    auto_tune boolean DEFAULT true NOT NULL,
    members_count integer,
    last_stats_at timestamp with time zone,
    last_report_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    business jsonb DEFAULT '{}'::jsonb NOT NULL,
    lang text DEFAULT ''::text NOT NULL,
    cross_promote boolean DEFAULT true NOT NULL,
    CONSTRAINT va_channel_admin_posts_per_day_check CHECK (((posts_per_day >= 1) AND (posts_per_day <= 12))),
    CONSTRAINT va_channel_admin_publish_mode_check CHECK ((publish_mode = ANY (ARRAY['review'::text, 'auto'::text]))),
    CONSTRAINT va_channel_admin_tz_offset_check CHECK (((tz_offset >= '-12'::integer) AND (tz_offset <= 14))),
    CONSTRAINT va_channel_admin_window_end_check CHECK (((window_end >= 1) AND (window_end <= 24))),
    CONSTRAINT va_channel_admin_window_start_check CHECK (((window_start >= 0) AND (window_start <= 23)))
);

--
-- Name: va_channel_admin_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.va_channel_admin_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: va_channel_admin_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.va_channel_admin_id_seq OWNED BY public.va_channel_admin.id;

--
-- Name: va_channel_brain; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.va_channel_brain (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    channel_key text NOT NULL,
    brand_rules jsonb DEFAULT '{}'::jsonb NOT NULL,
    pillars jsonb DEFAULT '[]'::jsonb NOT NULL,
    mix_weights jsonb DEFAULT '{}'::jsonb NOT NULL,
    autonomy_mode text DEFAULT 'manual'::text NOT NULL,
    max_streak integer DEFAULT 2 NOT NULL,
    dup_threshold real DEFAULT 0.6 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT va_channel_brain_autonomy_mode_check CHECK ((autonomy_mode = ANY (ARRAY['manual'::text, 'semi'::text, 'autonomous'::text])))
);

--
-- Name: va_channel_brain_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.va_channel_brain_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: va_channel_brain_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.va_channel_brain_id_seq OWNED BY public.va_channel_brain.id;

--
-- Name: va_channel_posts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.va_channel_posts (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    channel_key text NOT NULL,
    op_id bigint,
    pillar text,
    body text DEFAULT ''::text NOT NULL,
    published_at timestamp with time zone DEFAULT now() NOT NULL,
    msg_id bigint,
    views integer,
    forwards integer,
    reactions integer,
    stats_at timestamp with time zone,
    learning_views bigint,
    learning_reactions bigint,
    learning_forwards bigint,
    learning_sampled_at timestamp with time zone,
    learned_at timestamp with time zone
);

--
-- Name: va_channel_posts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.va_channel_posts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: va_channel_posts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.va_channel_posts_id_seq OWNED BY public.va_channel_posts.id;

--
-- Name: va_channel_stats; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.va_channel_stats (
    owner_id bigint NOT NULL,
    channel_id bigint NOT NULL,
    day date NOT NULL,
    members_count integer NOT NULL
);

--
-- Name: va_learning_decisions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.va_learning_decisions (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    channel_id bigint NOT NULL,
    old_weights jsonb NOT NULL,
    new_weights jsonb NOT NULL,
    post_ids bigint[] NOT NULL,
    explanation text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    reverted_at timestamp with time zone
);

--
-- Name: va_learning_decisions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.va_learning_decisions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: va_learning_decisions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.va_learning_decisions_id_seq OWNED BY public.va_learning_decisions.id;

--
-- Name: va_media; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.va_media (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    channel_id bigint NOT NULL,
    file_id text NOT NULL,
    file_unique_id text NOT NULL,
    description text NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    selected_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: va_media_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.va_media_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: va_media_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.va_media_id_seq OWNED BY public.va_media.id;

--
-- Name: va_network_strategy; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.va_network_strategy (
    owner_id bigint NOT NULL,
    settings jsonb DEFAULT '{}'::jsonb NOT NULL,
    revision integer DEFAULT 1 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT va_network_strategy_settings_check CHECK ((jsonb_typeof(settings) = 'object'::text))
);

--
-- Name: va_news_inbox; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.va_news_inbox (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    channel_id bigint NOT NULL,
    signal_hash text NOT NULL,
    source_username text NOT NULL,
    source_message_id bigint,
    published_at timestamp with time zone NOT NULL,
    source_text text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    draft_id bigint,
    claimed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT va_news_inbox_attempts_check CHECK (((attempts >= 0) AND (attempts <= 5))),
    CONSTRAINT va_news_inbox_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'drafting'::text, 'drafted'::text, 'expired'::text])))
);

--
-- Name: va_news_inbox_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.va_news_inbox_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: va_news_inbox_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.va_news_inbox_id_seq OWNED BY public.va_news_inbox.id;

--
-- Name: va_reference_channels; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.va_reference_channels (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    channel_id bigint NOT NULL,
    ref_username text NOT NULL,
    kind text DEFAULT 'competitor'::text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    error text,
    stats jsonb DEFAULT '{}'::jsonb NOT NULL,
    lessons jsonb DEFAULT '{}'::jsonb NOT NULL,
    attempted_at timestamp with time zone,
    analyzed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    focus text DEFAULT ''::text NOT NULL,
    peer_id bigint,
    peer_hash bigint,
    CONSTRAINT va_reference_channels_kind_check CHECK ((kind = ANY (ARRAY['competitor'::text, 'own'::text, 'example'::text]))),
    CONSTRAINT va_reference_channels_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'ready'::text, 'error'::text])))
);

--
-- Name: va_reference_channels_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.va_reference_channels_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: va_reference_channels_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.va_reference_channels_id_seq OWNED BY public.va_reference_channels.id;

--
-- Name: va_tracked_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.va_tracked_links (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    channel_id bigint NOT NULL,
    target_channel_id bigint NOT NULL,
    link text,
    pillar text,
    op_id bigint,
    joins integer DEFAULT 0 NOT NULL,
    requests integer DEFAULT 0 NOT NULL,
    checked_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: va_tracked_links_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.va_tracked_links_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: va_tracked_links_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.va_tracked_links_id_seq OWNED BY public.va_tracked_links.id;

--
-- Name: vault_chat_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.vault_chat_state (
    owner_id bigint NOT NULL,
    chat_id bigint NOT NULL,
    pinned boolean DEFAULT false NOT NULL,
    archived boolean DEFAULT false NOT NULL,
    muted boolean DEFAULT false NOT NULL,
    read_at timestamp with time zone,
    handled_at timestamp with time zone,
    purchased_at timestamp with time zone,
    note text,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: vault_intent_hits; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.vault_intent_hits (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    rule_id bigint NOT NULL,
    chat_id bigint,
    peer_name text,
    text_preview text,
    stage_to text,
    tags_added text[],
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: vault_intent_hits_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.vault_intent_hits_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: vault_intent_hits_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.vault_intent_hits_id_seq OWNED BY public.vault_intent_hits.id;

--
-- Name: vault_intent_rules; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.vault_intent_rules (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    phrase text NOT NULL,
    stage text,
    tag text,
    notify boolean DEFAULT true NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    hits integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: vault_intent_rules_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.vault_intent_rules_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: vault_intent_rules_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.vault_intent_rules_id_seq OWNED BY public.vault_intent_rules.id;

--
-- Name: vault_key_check; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.vault_key_check (
    id integer DEFAULT 1 NOT NULL,
    canary text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT vault_key_check_single_row CHECK ((id = 1))
);

--
-- Name: vault_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.vault_messages (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    connection_id text,
    chat_id bigint NOT NULL,
    msg_id bigint NOT NULL,
    direction text DEFAULT 'in'::text NOT NULL,
    peer_user_id bigint,
    peer_name text,
    peer_username text,
    text_enc text,
    media_type text,
    media_file_id text,
    media_unique_id text,
    media_size bigint,
    media_mime text,
    media_name text,
    msg_date timestamp with time zone,
    is_deleted boolean DEFAULT false NOT NULL,
    deleted_at timestamp with time zone,
    is_edited boolean DEFAULT false NOT NULL,
    edited_at timestamp with time zone,
    edit_history jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: vault_messages_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.vault_messages_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: vault_messages_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.vault_messages_id_seq OWNED BY public.vault_messages.id;

--
-- Name: vault_nudges; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.vault_nudges (
    owner_id bigint NOT NULL,
    sent_count integer DEFAULT 0 NOT NULL,
    last_sent_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: virtual_managers; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.virtual_managers (
    owner_id bigint NOT NULL,
    account_id bigint NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: virtual_state_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.virtual_state_history (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    entity_type text NOT NULL,
    entity_id text NOT NULL,
    state_key text NOT NULL,
    from_value text,
    to_value text NOT NULL,
    reason text,
    confidence real,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: virtual_state_history_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.virtual_state_history_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: virtual_state_history_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.virtual_state_history_id_seq OWNED BY public.virtual_state_history.id;

--
-- Name: virtual_states; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.virtual_states (
    owner_id bigint NOT NULL,
    entity_type text NOT NULL,
    entity_id text NOT NULL,
    state_key text NOT NULL,
    value text NOT NULL,
    confidence real DEFAULT 0.5 NOT NULL,
    source text,
    expires_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: visibility_alert_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.visibility_alert_settings (
    owner_id bigint NOT NULL,
    drop_threshold integer DEFAULT 10,
    rise_threshold integer DEFAULT 5,
    alerts_enabled boolean DEFAULT true,
    auto_reoptimize boolean DEFAULT false
);

--
-- Name: vlayer_rules; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.vlayer_rules (
    owner_id bigint NOT NULL,
    rules jsonb DEFAULT '{}'::jsonb NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: warmup_session_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.warmup_session_log (
    id integer NOT NULL,
    session_id integer NOT NULL,
    account_id bigint NOT NULL,
    action_type text NOT NULL,
    target text,
    success boolean DEFAULT false NOT NULL,
    error text,
    performed_at timestamp with time zone DEFAULT now()
);

--
-- Name: warmup_session_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.warmup_session_log_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: warmup_session_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.warmup_session_log_id_seq OWNED BY public.warmup_session_log.id;

--
-- Name: warmup_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.warmup_sessions (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    name text,
    account_ids bigint[] DEFAULT '{}'::bigint[] NOT NULL,
    target_type text DEFAULT 'infra'::text NOT NULL,
    target_refs text[] DEFAULT '{}'::text[] NOT NULL,
    plan_type text DEFAULT 'standard'::text NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    current_day integer DEFAULT 0 NOT NULL,
    target_days integer DEFAULT 14 NOT NULL,
    daily_actions integer DEFAULT 10 NOT NULL,
    started_at timestamp with time zone DEFAULT now(),
    last_run_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: warmup_sessions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.warmup_sessions_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: warmup_sessions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.warmup_sessions_id_seq OWNED BY public.warmup_sessions.id;

--
-- Name: webhook_deliveries; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.webhook_deliveries (
    id bigint NOT NULL,
    endpoint_id bigint NOT NULL,
    event_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    event text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    next_attempt_at timestamp with time zone DEFAULT now() NOT NULL,
    last_status_code integer,
    last_error text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    delivered_at timestamp with time zone
);

--
-- Name: webhook_deliveries_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.webhook_deliveries_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: webhook_deliveries_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.webhook_deliveries_id_seq OWNED BY public.webhook_deliveries.id;

--
-- Name: webhook_endpoints; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.webhook_endpoints (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    kind text DEFAULT 'http'::text NOT NULL,
    name text DEFAULT ''::text NOT NULL,
    url text,
    spreadsheet_id text,
    sheet_name text,
    secret_enc text,
    events text[] DEFAULT '{}'::text[] NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    disabled_reason text,
    consecutive_failures integer DEFAULT 0 NOT NULL,
    last_success_at timestamp with time zone,
    last_failure_at timestamp with time zone,
    last_error text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    crm_config jsonb DEFAULT '{}'::jsonb NOT NULL,
    inbound_token text,
    inbound_secret_enc text,
    last_inbound_at timestamp with time zone,
    CONSTRAINT webhook_endpoints_kind_chk CHECK ((kind = ANY (ARRAY['http'::text, 'sheets'::text, 'amocrm'::text, 'bitrix24'::text])))
);

--
-- Name: webhook_endpoints_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.webhook_endpoints_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: webhook_endpoints_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.webhook_endpoints_id_seq OWNED BY public.webhook_endpoints.id;

--
-- Name: workflow_definitions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.workflow_definitions (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    description text,
    steps jsonb DEFAULT '[]'::jsonb NOT NULL,
    is_active boolean DEFAULT true,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now(),
    bot_id bigint,
    trigger_type text,
    trigger_value text,
    allow_reentry boolean DEFAULT false NOT NULL,
    goal_type text,
    goal_value text,
    legacy_kind text,
    legacy_id bigint,
    send_window text,
    max_per_day integer,
    inbound_token text,
    draft_steps jsonb,
    steps_version integer DEFAULT 1 NOT NULL,
    published_at timestamp with time zone,
    bot_ids bigint[]
);

--
-- Name: workflow_definitions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.workflow_definitions_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: workflow_definitions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.workflow_definitions_id_seq OWNED BY public.workflow_definitions.id;

--
-- Name: workflow_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.workflow_runs (
    id integer NOT NULL,
    owner_id bigint NOT NULL,
    workflow_id integer,
    status text DEFAULT 'pending'::text,
    input_data jsonb DEFAULT '{}'::jsonb,
    output_data jsonb DEFAULT '{}'::jsonb,
    current_step integer DEFAULT 0,
    total_steps integer DEFAULT 0,
    error_message text,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now(),
    bot_id bigint,
    chat_id bigint,
    steps_snapshot jsonb,
    vars jsonb DEFAULT '{}'::jsonb NOT NULL,
    next_run_at timestamp with time zone,
    exec_seq integer DEFAULT 0 NOT NULL,
    wait_kind text,
    wait_until timestamp with time zone,
    claimed_until timestamp with time zone,
    fail_count integer DEFAULT 0 NOT NULL,
    trigger_event_id bigint,
    source text,
    goal_reached_at timestamp with time zone,
    steps_version integer
);

--
-- Name: workflow_runs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.workflow_runs_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: workflow_runs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.workflow_runs_id_seq OWNED BY public.workflow_runs.id;

--
-- Name: workflow_step_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.workflow_step_log (
    id bigint NOT NULL,
    run_id bigint NOT NULL,
    workflow_id bigint NOT NULL,
    owner_id bigint NOT NULL,
    step_idx integer NOT NULL,
    step_type text NOT NULL,
    outcome text NOT NULL,
    detail text,
    amount bigint,
    currency text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: workflow_step_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.workflow_step_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: workflow_step_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.workflow_step_log_id_seq OWNED BY public.workflow_step_log.id;

--
-- Name: workspace_create_receipts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.workspace_create_receipts (
    owner_id bigint NOT NULL,
    request_id uuid NOT NULL,
    payload_sha256 text NOT NULL,
    workspace_id bigint
);

--
-- Name: workspace_invites; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.workspace_invites (
    id bigint NOT NULL,
    workspace_id bigint NOT NULL,
    invite_code text NOT NULL,
    created_by bigint NOT NULL,
    uses_left integer DEFAULT 1,
    expires_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now()
);

--
-- Name: workspace_invites_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.workspace_invites_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: workspace_invites_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.workspace_invites_id_seq OWNED BY public.workspace_invites.id;

--
-- Name: workspace_members; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.workspace_members (
    id bigint NOT NULL,
    workspace_id bigint NOT NULL,
    user_id bigint NOT NULL,
    role text DEFAULT 'member'::text NOT NULL,
    invited_by bigint,
    joined_at timestamp with time zone DEFAULT now()
);

--
-- Name: workspace_members_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.workspace_members_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: workspace_members_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.workspace_members_id_seq OWNED BY public.workspace_members.id;

--
-- Name: workspaces; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.workspaces (
    id bigint NOT NULL,
    owner_id bigint NOT NULL,
    name text NOT NULL,
    description text,
    plan text DEFAULT 'enterprise'::text,
    is_active boolean DEFAULT true,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now()
);

--
-- Name: workspaces_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.workspaces_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

--
-- Name: workspaces_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.workspaces_id_seq OWNED BY public.workspaces.id;

--
-- Name: abuse_reports id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.abuse_reports ALTER COLUMN id SET DEFAULT nextval('public.abuse_reports_id_seq'::regclass);

--
-- Name: account_dropouts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_dropouts ALTER COLUMN id SET DEFAULT nextval('public.account_dropouts_id_seq'::regclass);

--
-- Name: account_flood_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_flood_log ALTER COLUMN id SET DEFAULT nextval('public.account_flood_log_id_seq'::regclass);

--
-- Name: account_health_history id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_health_history ALTER COLUMN id SET DEFAULT nextval('public.account_health_history_id_seq'::regclass);

--
-- Name: account_pace_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_pace_events ALTER COLUMN id SET DEFAULT nextval('public.account_pace_events_id_seq'::regclass);

--
-- Name: account_rehab_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_rehab_events ALTER COLUMN id SET DEFAULT nextval('public.account_rehab_events_id_seq'::regclass);

--
-- Name: account_security_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_security_events ALTER COLUMN id SET DEFAULT nextval('public.account_security_events_id_seq'::regclass);

--
-- Name: account_status_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_status_events ALTER COLUMN id SET DEFAULT nextval('public.account_status_events_id_seq'::regclass);

--
-- Name: account_trust_history id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_trust_history ALTER COLUMN id SET DEFAULT nextval('public.account_trust_history_id_seq'::regclass);

--
-- Name: account_usage_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_usage_log ALTER COLUMN id SET DEFAULT nextval('public.account_usage_log_id_seq'::regclass);

--
-- Name: account_warmup_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_warmup_log ALTER COLUMN id SET DEFAULT nextval('public.account_warmup_log_id_seq'::regclass);

--
-- Name: account_warmup_plans id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_warmup_plans ALTER COLUMN id SET DEFAULT nextval('public.account_warmup_plans_id_seq'::regclass);

--
-- Name: activity_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.activity_log ALTER COLUMN id SET DEFAULT nextval('public.activity_log_id_seq'::regclass);

--
-- Name: ad_advertisers id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ad_advertisers ALTER COLUMN id SET DEFAULT nextval('public.ad_advertisers_id_seq'::regclass);

--
-- Name: ad_placements id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ad_placements ALTER COLUMN id SET DEFAULT nextval('public.ad_placements_id_seq'::regclass);

--
-- Name: ad_posts_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ad_posts_log ALTER COLUMN id SET DEFAULT nextval('public.ad_posts_log_id_seq'::regclass);

--
-- Name: adaptive_pacing_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.adaptive_pacing_log ALTER COLUMN id SET DEFAULT nextval('public.adaptive_pacing_log_id_seq'::regclass);

--
-- Name: admin_audit_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_audit_log ALTER COLUMN id SET DEFAULT nextval('public.admin_audit_log_id_seq'::regclass);

--
-- Name: agent_address_consents id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_address_consents ALTER COLUMN id SET DEFAULT nextval('public.agent_address_consents_id_seq'::regclass);

--
-- Name: agent_address_messages id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_address_messages ALTER COLUMN id SET DEFAULT nextval('public.agent_address_messages_id_seq'::regclass);

--
-- Name: agent_address_requests id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_address_requests ALTER COLUMN id SET DEFAULT nextval('public.agent_address_requests_id_seq'::regclass);

--
-- Name: agent_addresses id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_addresses ALTER COLUMN id SET DEFAULT nextval('public.agent_addresses_id_seq'::regclass);

--
-- Name: agent_deal_offers id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_deal_offers ALTER COLUMN id SET DEFAULT nextval('public.agent_deal_offers_id_seq'::regclass);

--
-- Name: ai_reply_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ai_reply_log ALTER COLUMN id SET DEFAULT nextval('public.ai_reply_log_id_seq'::regclass);

--
-- Name: anomaly_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.anomaly_events ALTER COLUMN id SET DEFAULT nextval('public.anomaly_events_id_seq'::regclass);

--
-- Name: api_keys id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_keys ALTER COLUMN id SET DEFAULT nextval('public.api_keys_id_seq'::regclass);

--
-- Name: asset_templates id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.asset_templates ALTER COLUMN id SET DEFAULT nextval('public.asset_templates_id_seq'::regclass);

--
-- Name: audience_dna id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audience_dna ALTER COLUMN id SET DEFAULT nextval('public.audience_dna_id_seq'::regclass);

--
-- Name: audience_overlaps id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audience_overlaps ALTER COLUMN id SET DEFAULT nextval('public.audience_overlaps_id_seq'::regclass);

--
-- Name: auto_funnel_runs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auto_funnel_runs ALTER COLUMN id SET DEFAULT nextval('public.auto_funnel_runs_id_seq'::regclass);

--
-- Name: auto_funnel_steps id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auto_funnel_steps ALTER COLUMN id SET DEFAULT nextval('public.auto_funnel_steps_id_seq'::regclass);

--
-- Name: auto_funnels id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auto_funnels ALTER COLUMN id SET DEFAULT nextval('public.auto_funnels_id_seq'::regclass);

--
-- Name: auto_replies id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auto_replies ALTER COLUMN id SET DEFAULT nextval('public.auto_replies_id_seq'::regclass);

--
-- Name: auto_reply_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auto_reply_log ALTER COLUMN id SET DEFAULT nextval('public.auto_reply_log_id_seq'::regclass);

--
-- Name: automation_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.automation_events ALTER COLUMN id SET DEFAULT nextval('public.automation_events_id_seq'::regclass);

--
-- Name: automation_rules id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.automation_rules ALTER COLUMN id SET DEFAULT nextval('public.automation_rules_id_seq'::regclass);

--
-- Name: behavioral_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.behavioral_events ALTER COLUMN id SET DEFAULT nextval('public.behavioral_events_id_seq'::regclass);

--
-- Name: blind_price_bids id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.blind_price_bids ALTER COLUMN id SET DEFAULT nextval('public.blind_price_bids_id_seq'::regclass);

--
-- Name: bm_node_threads id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bm_node_threads ALTER COLUMN id SET DEFAULT nextval('public.bm_node_threads_id_seq'::regclass);

--
-- Name: bm_telegram_nodes id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bm_telegram_nodes ALTER COLUMN id SET DEFAULT nextval('public.bm_telegram_nodes_id_seq'::regclass);

--
-- Name: booster_sessions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.booster_sessions ALTER COLUMN id SET DEFAULT nextval('public.booster_sessions_id_seq'::regclass);

--
-- Name: bot_deep_links id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_deep_links ALTER COLUMN id SET DEFAULT nextval('public.bot_deep_links_id_seq'::regclass);

--
-- Name: bot_flood_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_flood_events ALTER COLUMN id SET DEFAULT nextval('public.bot_flood_events_id_seq'::regclass);

--
-- Name: bot_mesh_hops id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_mesh_hops ALTER COLUMN id SET DEFAULT nextval('public.bot_mesh_hops_id_seq'::regclass);

--
-- Name: bot_notify_routes id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_notify_routes ALTER COLUMN id SET DEFAULT nextval('public.bot_notify_routes_id_seq'::regclass);

--
-- Name: bot_routing_weights id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_routing_weights ALTER COLUMN id SET DEFAULT nextval('public.bot_routing_weights_id_seq'::regclass);

--
-- Name: bot_sales_delivery id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_delivery ALTER COLUMN id SET DEFAULT nextval('public.bot_sales_delivery_id_seq'::regclass);

--
-- Name: bot_sales_demand id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_demand ALTER COLUMN id SET DEFAULT nextval('public.bot_sales_demand_id_seq'::regclass);

--
-- Name: bot_sales_dialogs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_dialogs ALTER COLUMN id SET DEFAULT nextval('public.bot_sales_dialogs_id_seq'::regclass);

--
-- Name: bot_sales_examples id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_examples ALTER COLUMN id SET DEFAULT nextval('public.bot_sales_examples_id_seq'::regclass);

--
-- Name: bot_sales_faq id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_faq ALTER COLUMN id SET DEFAULT nextval('public.bot_sales_faq_id_seq'::regclass);

--
-- Name: bot_sales_kb_candidates id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_kb_candidates ALTER COLUMN id SET DEFAULT nextval('public.bot_sales_kb_candidates_id_seq'::regclass);

--
-- Name: bot_sales_orders id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_orders ALTER COLUMN id SET DEFAULT nextval('public.bot_sales_orders_id_seq'::regclass);

--
-- Name: bot_sales_personas id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_personas ALTER COLUMN id SET DEFAULT nextval('public.bot_sales_personas_id_seq'::regclass);

--
-- Name: bot_sales_products id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_products ALTER COLUMN id SET DEFAULT nextval('public.bot_sales_products_id_seq'::regclass);

--
-- Name: bot_sales_promos id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_promos ALTER COLUMN id SET DEFAULT nextval('public.bot_sales_promos_id_seq'::regclass);

--
-- Name: bot_sales_qc_findings id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_qc_findings ALTER COLUMN id SET DEFAULT nextval('public.bot_sales_qc_findings_id_seq'::regclass);

--
-- Name: bot_user_facts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_user_facts ALTER COLUMN id SET DEFAULT nextval('public.bot_user_facts_id_seq'::regclass);

--
-- Name: bot_user_memory id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_user_memory ALTER COLUMN id SET DEFAULT nextval('public.bot_user_memory_id_seq'::regclass);

--
-- Name: bot_users id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_users ALTER COLUMN id SET DEFAULT nextval('public.bot_users_id_seq'::regclass);

--
-- Name: bot_warehouse id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_warehouse ALTER COLUMN id SET DEFAULT nextval('public.bot_warehouse_id_seq'::regclass);

--
-- Name: bot_widgets id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_widgets ALTER COLUMN id SET DEFAULT nextval('public.bot_widgets_id_seq'::regclass);

--
-- Name: botmother_memory id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.botmother_memory ALTER COLUMN id SET DEFAULT nextval('public.botmother_memory_id_seq'::regclass);

--
-- Name: broadcast_campaigns id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.broadcast_campaigns ALTER COLUMN id SET DEFAULT nextval('public.broadcast_campaigns_id_seq'::regclass);

--
-- Name: broadcasts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.broadcasts ALTER COLUMN id SET DEFAULT nextval('public.broadcasts_id_seq'::regclass);

--
-- Name: bulk_edit_snapshots id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bulk_edit_snapshots ALTER COLUMN id SET DEFAULT nextval('public.bulk_edit_snapshots_id_seq'::regclass);

--
-- Name: cb_agent_actions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_agent_actions ALTER COLUMN id SET DEFAULT nextval('public.cb_agent_actions_id_seq'::regclass);

--
-- Name: cb_ai_drafts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_ai_drafts ALTER COLUMN id SET DEFAULT nextval('public.cb_ai_drafts_id_seq'::regclass);

--
-- Name: cb_ai_sources id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_ai_sources ALTER COLUMN id SET DEFAULT nextval('public.cb_ai_sources_id_seq'::regclass);

--
-- Name: cb_brain_imported id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_brain_imported ALTER COLUMN id SET DEFAULT nextval('public.cb_brain_imported_id_seq'::regclass);

--
-- Name: cb_brain_messages id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_brain_messages ALTER COLUMN id SET DEFAULT nextval('public.cb_brain_messages_id_seq'::regclass);

--
-- Name: cb_brain_sources id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_brain_sources ALTER COLUMN id SET DEFAULT nextval('public.cb_brain_sources_id_seq'::regclass);

--
-- Name: cb_club_invites id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_club_invites ALTER COLUMN id SET DEFAULT nextval('public.cb_club_invites_id_seq'::regclass);

--
-- Name: cb_clubs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_clubs ALTER COLUMN id SET DEFAULT nextval('public.cb_clubs_id_seq'::regclass);

--
-- Name: cb_communities id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_communities ALTER COLUMN id SET DEFAULT nextval('public.cb_communities_id_seq'::regclass);

--
-- Name: cb_companies id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_companies ALTER COLUMN id SET DEFAULT nextval('public.cb_companies_id_seq'::regclass);

--
-- Name: cb_connects id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_connects ALTER COLUMN id SET DEFAULT nextval('public.cb_connects_id_seq'::regclass);

--
-- Name: cb_core_invoices id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_invoices ALTER COLUMN id SET DEFAULT nextval('public.cb_core_invoices_id_seq'::regclass);

--
-- Name: cb_core_returnees id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_returnees ALTER COLUMN id SET DEFAULT nextval('public.cb_core_returnees_id_seq'::regclass);

--
-- Name: cb_core_seats id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_seats ALTER COLUMN id SET DEFAULT nextval('public.cb_core_seats_id_seq'::regclass);

--
-- Name: cb_deploy_items id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_deploy_items ALTER COLUMN id SET DEFAULT nextval('public.cb_deploy_items_id_seq'::regclass);

--
-- Name: cb_disputes id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_disputes ALTER COLUMN id SET DEFAULT nextval('public.cb_disputes_id_seq'::regclass);

--
-- Name: cb_edges id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_edges ALTER COLUMN id SET DEFAULT nextval('public.cb_edges_id_seq'::regclass);

--
-- Name: cb_entities id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_entities ALTER COLUMN id SET DEFAULT nextval('public.cb_entities_id_seq'::regclass);

--
-- Name: cb_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_events ALTER COLUMN id SET DEFAULT nextval('public.cb_events_id_seq'::regclass);

--
-- Name: cb_intros id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_intros ALTER COLUMN id SET DEFAULT nextval('public.cb_intros_id_seq'::regclass);

--
-- Name: cb_kb_articles id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_kb_articles ALTER COLUMN id SET DEFAULT nextval('public.cb_kb_articles_id_seq'::regclass);

--
-- Name: cb_listings id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_listings ALTER COLUMN id SET DEFAULT nextval('public.cb_listings_id_seq'::regclass);

--
-- Name: cb_members id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_members ALTER COLUMN id SET DEFAULT nextval('public.cb_members_id_seq'::regclass);

--
-- Name: cb_mod_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_mod_log ALTER COLUMN id SET DEFAULT nextval('public.cb_mod_log_id_seq'::regclass);

--
-- Name: cb_open_questions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_open_questions ALTER COLUMN id SET DEFAULT nextval('public.cb_open_questions_id_seq'::regclass);

--
-- Name: cb_order_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_order_events ALTER COLUMN id SET DEFAULT nextval('public.cb_order_events_id_seq'::regclass);

--
-- Name: cb_orders id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_orders ALTER COLUMN id SET DEFAULT nextval('public.cb_orders_id_seq'::regclass);

--
-- Name: cb_question_answers id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_question_answers ALTER COLUMN id SET DEFAULT nextval('public.cb_question_answers_id_seq'::regclass);

--
-- Name: cb_reputation_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_reputation_events ALTER COLUMN id SET DEFAULT nextval('public.cb_reputation_events_id_seq'::regclass);

--
-- Name: cb_reviews id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_reviews ALTER COLUMN id SET DEFAULT nextval('public.cb_reviews_id_seq'::regclass);

--
-- Name: cb_templates id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_templates ALTER COLUMN id SET DEFAULT nextval('public.cb_templates_id_seq'::regclass);

--
-- Name: cb_venture_applications id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_venture_applications ALTER COLUMN id SET DEFAULT nextval('public.cb_venture_applications_id_seq'::regclass);

--
-- Name: cb_venture_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_venture_events ALTER COLUMN id SET DEFAULT nextval('public.cb_venture_events_id_seq'::regclass);

--
-- Name: cb_venture_milestones id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_venture_milestones ALTER COLUMN id SET DEFAULT nextval('public.cb_venture_milestones_id_seq'::regclass);

--
-- Name: cb_venture_roles id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_venture_roles ALTER COLUMN id SET DEFAULT nextval('public.cb_venture_roles_id_seq'::regclass);

--
-- Name: cb_ventures id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_ventures ALTER COLUMN id SET DEFAULT nextval('public.cb_ventures_id_seq'::regclass);

--
-- Name: cb_verifications id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_verifications ALTER COLUMN id SET DEFAULT nextval('public.cb_verifications_id_seq'::regclass);

--
-- Name: cf_worker_pool id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cf_worker_pool ALTER COLUMN id SET DEFAULT nextval('public.cf_worker_pool_id_seq'::regclass);

--
-- Name: channel_checkups id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_checkups ALTER COLUMN id SET DEFAULT nextval('public.channel_checkups_id_seq'::regclass);

--
-- Name: channel_identity_history id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_identity_history ALTER COLUMN id SET DEFAULT nextval('public.channel_identity_history_id_seq'::regclass);

--
-- Name: channel_member_history id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_member_history ALTER COLUMN id SET DEFAULT nextval('public.channel_member_history_id_seq'::regclass);

--
-- Name: channel_scheduled_posts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_scheduled_posts ALTER COLUMN id SET DEFAULT nextval('public.channel_scheduled_posts_id_seq'::regclass);

--
-- Name: channel_search_rankings id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_search_rankings ALTER COLUMN id SET DEFAULT nextval('public.channel_search_rankings_id_seq'::regclass);

--
-- Name: channel_tracked_keywords id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_tracked_keywords ALTER COLUMN id SET DEFAULT nextval('public.channel_tracked_keywords_id_seq'::regclass);

--
-- Name: chat_warmup_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_warmup_log ALTER COLUMN id SET DEFAULT nextval('public.chat_warmup_log_id_seq'::regclass);

--
-- Name: chat_warmup_sessions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_warmup_sessions ALTER COLUMN id SET DEFAULT nextval('public.chat_warmup_sessions_id_seq'::regclass);

--
-- Name: chatlist_folders id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chatlist_folders ALTER COLUMN id SET DEFAULT nextval('public.chatlist_folders_id_seq'::regclass);

--
-- Name: clone_adapt_history id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.clone_adapt_history ALTER COLUMN id SET DEFAULT nextval('public.clone_adapt_history_id_seq'::regclass);

--
-- Name: clusters id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.clusters ALTER COLUMN id SET DEFAULT nextval('public.clusters_id_seq'::regclass);

--
-- Name: commission_ledger id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.commission_ledger ALTER COLUMN id SET DEFAULT nextval('public.commission_ledger_id_seq'::regclass);

--
-- Name: community_channels id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.community_channels ALTER COLUMN id SET DEFAULT nextval('public.community_channels_id_seq'::regclass);

--
-- Name: community_node_members id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.community_node_members ALTER COLUMN id SET DEFAULT nextval('public.community_node_members_id_seq'::regclass);

--
-- Name: community_nodes id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.community_nodes ALTER COLUMN id SET DEFAULT nextval('public.community_nodes_id_seq'::regclass);

--
-- Name: competitors id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.competitors ALTER COLUMN id SET DEFAULT nextval('public.competitors_id_seq'::regclass);

--
-- Name: compliance_audit id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.compliance_audit ALTER COLUMN id SET DEFAULT nextval('public.compliance_audit_id_seq'::regclass);

--
-- Name: consent_campaigns id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.consent_campaigns ALTER COLUMN id SET DEFAULT nextval('public.consent_campaigns_id_seq'::regclass);

--
-- Name: contact_bulk_ops id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_bulk_ops ALTER COLUMN id SET DEFAULT nextval('public.contact_bulk_ops_id_seq'::regclass);

--
-- Name: contact_conflicts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_conflicts ALTER COLUMN id SET DEFAULT nextval('public.contact_conflicts_id_seq'::regclass);

--
-- Name: contact_crm id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_crm ALTER COLUMN id SET DEFAULT nextval('public.contact_crm_id_seq'::regclass);

--
-- Name: contact_crm_activity id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_crm_activity ALTER COLUMN id SET DEFAULT nextval('public.contact_crm_activity_id_seq'::regclass);

--
-- Name: contact_export_jobs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_export_jobs ALTER COLUMN id SET DEFAULT nextval('public.contact_export_jobs_id_seq'::regclass);

--
-- Name: contact_groups id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_groups ALTER COLUMN id SET DEFAULT nextval('public.contact_groups_id_seq'::regclass);

--
-- Name: contact_history id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_history ALTER COLUMN id SET DEFAULT nextval('public.contact_history_id_seq'::regclass);

--
-- Name: contact_identity_graph id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_identity_graph ALTER COLUMN id SET DEFAULT nextval('public.contact_identity_graph_id_seq'::regclass);

--
-- Name: contact_relationships id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_relationships ALTER COLUMN id SET DEFAULT nextval('public.contact_relationships_id_seq'::regclass);

--
-- Name: contact_smart_tags id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_smart_tags ALTER COLUMN id SET DEFAULT nextval('public.contact_smart_tags_id_seq'::regclass);

--
-- Name: contact_sources id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_sources ALTER COLUMN id SET DEFAULT nextval('public.contact_sources_id_seq'::regclass);

--
-- Name: contact_sync_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_sync_log ALTER COLUMN id SET DEFAULT nextval('public.contact_sync_log_id_seq'::regclass);

--
-- Name: contact_sync_state id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_sync_state ALTER COLUMN id SET DEFAULT nextval('public.contact_sync_state_id_seq'::regclass);

--
-- Name: contact_versions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_versions ALTER COLUMN id SET DEFAULT nextval('public.contact_versions_id_seq'::regclass);

--
-- Name: content_meshes id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.content_meshes ALTER COLUMN id SET DEFAULT nextval('public.content_meshes_id_seq'::regclass);

--
-- Name: content_performance id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.content_performance ALTER COLUMN id SET DEFAULT nextval('public.content_performance_id_seq'::regclass);

--
-- Name: copilot_feedback id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.copilot_feedback ALTER COLUMN id SET DEFAULT nextval('public.copilot_feedback_id_seq'::regclass);

--
-- Name: crm_activity id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_activity ALTER COLUMN id SET DEFAULT nextval('public.crm_activity_id_seq'::regclass);

--
-- Name: crm_contacts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_contacts ALTER COLUMN id SET DEFAULT nextval('public.crm_contacts_id_seq'::regclass);

--
-- Name: crm_deals id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_deals ALTER COLUMN id SET DEFAULT nextval('public.crm_deals_id_seq'::regclass);

--
-- Name: crm_promises id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_promises ALTER COLUMN id SET DEFAULT nextval('public.crm_promises_id_seq'::regclass);

--
-- Name: crm_stage_history id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_stage_history ALTER COLUMN id SET DEFAULT nextval('public.crm_stage_history_id_seq'::regclass);

--
-- Name: crm_wishes id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_wishes ALTER COLUMN id SET DEFAULT nextval('public.crm_wishes_id_seq'::regclass);

--
-- Name: crosspost_links id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crosspost_links ALTER COLUMN id SET DEFAULT nextval('public.crosspost_links_id_seq'::regclass);

--
-- Name: daughter_groups id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.daughter_groups ALTER COLUMN id SET DEFAULT nextval('public.daughter_groups_id_seq'::regclass);

--
-- Name: deal_pacts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.deal_pacts ALTER COLUMN id SET DEFAULT nextval('public.deal_pacts_id_seq'::regclass);

--
-- Name: deep_link_visits id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.deep_link_visits ALTER COLUMN id SET DEFAULT nextval('public.deep_link_visits_id_seq'::regclass);

--
-- Name: deploy_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.deploy_log ALTER COLUMN id SET DEFAULT nextval('public.deploy_log_id_seq'::regclass);

--
-- Name: device_pairings id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.device_pairings ALTER COLUMN id SET DEFAULT nextval('public.device_pairings_id_seq'::regclass);

--
-- Name: direct_invite_contracts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.direct_invite_contracts ALTER COLUMN id SET DEFAULT nextval('public.direct_invite_contracts_id_seq'::regclass);

--
-- Name: discovered_bots id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.discovered_bots ALTER COLUMN id SET DEFAULT nextval('public.discovered_bots_id_seq'::regclass);

--
-- Name: dm_campaign_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.dm_campaign_log ALTER COLUMN id SET DEFAULT nextval('public.dm_campaign_log_id_seq'::regclass);

--
-- Name: dm_campaigns id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.dm_campaigns ALTER COLUMN id SET DEFAULT nextval('public.dm_campaigns_id_seq'::regclass);

--
-- Name: ecosystem_dna id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ecosystem_dna ALTER COLUMN id SET DEFAULT nextval('public.ecosystem_dna_id_seq'::regclass);

--
-- Name: ecosystem_drift_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ecosystem_drift_log ALTER COLUMN id SET DEFAULT nextval('public.ecosystem_drift_log_id_seq'::regclass);

--
-- Name: ecosystem_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ecosystem_events ALTER COLUMN id SET DEFAULT nextval('public.ecosystem_events_id_seq'::regclass);

--
-- Name: ecosystem_members id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ecosystem_members ALTER COLUMN id SET DEFAULT nextval('public.ecosystem_members_id_seq'::regclass);

--
-- Name: ecosystems id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ecosystems ALTER COLUMN id SET DEFAULT nextval('public.ecosystems_id_seq'::regclass);

--
-- Name: entity_follow_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.entity_follow_events ALTER COLUMN id SET DEFAULT nextval('public.entity_follow_events_id_seq'::regclass);

--
-- Name: entity_follows id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.entity_follows ALTER COLUMN id SET DEFAULT nextval('public.entity_follows_id_seq'::regclass);

--
-- Name: entity_name_history id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.entity_name_history ALTER COLUMN id SET DEFAULT nextval('public.entity_name_history_id_seq'::regclass);

--
-- Name: error_reports id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.error_reports ALTER COLUMN id SET DEFAULT nextval('public.error_reports_id_seq'::regclass);

--
-- Name: experiment_assignments id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.experiment_assignments ALTER COLUMN id SET DEFAULT nextval('public.experiment_assignments_id_seq'::regclass);

--
-- Name: experiment_variants id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.experiment_variants ALTER COLUMN id SET DEFAULT nextval('public.experiment_variants_id_seq'::regclass);

--
-- Name: experiments id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.experiments ALTER COLUMN id SET DEFAULT nextval('public.experiments_id_seq'::regclass);

--
-- Name: farm_create_jobs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_create_jobs ALTER COLUMN id SET DEFAULT nextval('public.farm_create_jobs_id_seq'::regclass);

--
-- Name: farm_order_items id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_order_items ALTER COLUMN id SET DEFAULT nextval('public.farm_order_items_id_seq'::regclass);

--
-- Name: farm_order_recipients id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_order_recipients ALTER COLUMN id SET DEFAULT nextval('public.farm_order_recipients_id_seq'::regclass);

--
-- Name: farm_orders id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_orders ALTER COLUMN id SET DEFAULT nextval('public.farm_orders_id_seq'::regclass);

--
-- Name: farm_post_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_post_log ALTER COLUMN id SET DEFAULT nextval('public.farm_post_log_id_seq'::regclass);

--
-- Name: farm_profiles id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_profiles ALTER COLUMN id SET DEFAULT nextval('public.farm_profiles_id_seq'::regclass);

--
-- Name: farm_resources id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_resources ALTER COLUMN id SET DEFAULT nextval('public.farm_resources_id_seq'::regclass);

--
-- Name: farm_templates id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_templates ALTER COLUMN id SET DEFAULT nextval('public.farm_templates_id_seq'::regclass);

--
-- Name: fleet_pacing_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fleet_pacing_events ALTER COLUMN id SET DEFAULT nextval('public.fleet_pacing_events_id_seq'::regclass);

--
-- Name: flow_definitions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.flow_definitions ALTER COLUMN id SET DEFAULT nextval('public.flow_definitions_id_seq'::regclass);

--
-- Name: flow_runs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.flow_runs ALTER COLUMN id SET DEFAULT nextval('public.flow_runs_id_seq'::regclass);

--
-- Name: funnel_steps id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.funnel_steps ALTER COLUMN id SET DEFAULT nextval('public.funnel_steps_id_seq'::regclass);

--
-- Name: funnel_subscriptions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.funnel_subscriptions ALTER COLUMN id SET DEFAULT nextval('public.funnel_subscriptions_id_seq'::regclass);

--
-- Name: funnels id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.funnels ALTER COLUMN id SET DEFAULT nextval('public.funnels_id_seq'::regclass);

--
-- Name: geo_project_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geo_project_events ALTER COLUMN id SET DEFAULT nextval('public.geo_project_events_id_seq'::regclass);

--
-- Name: geo_project_plans id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geo_project_plans ALTER COLUMN id SET DEFAULT nextval('public.geo_project_plans_id_seq'::regclass);

--
-- Name: geo_projects id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geo_projects ALTER COLUMN id SET DEFAULT nextval('public.geo_projects_id_seq'::regclass);

--
-- Name: ghost_action_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ghost_action_log ALTER COLUMN id SET DEFAULT nextval('public.ghost_action_log_id_seq'::regclass);

--
-- Name: ghost_profiles id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ghost_profiles ALTER COLUMN id SET DEFAULT nextval('public.ghost_profiles_id_seq'::regclass);

--
-- Name: gift_inventory id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_inventory ALTER COLUMN id SET DEFAULT nextval('public.gift_inventory_id_seq'::regclass);

--
-- Name: gift_recipients id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_recipients ALTER COLUMN id SET DEFAULT nextval('public.gift_recipients_id_seq'::regclass);

--
-- Name: gift_transfer_items id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_transfer_items ALTER COLUMN id SET DEFAULT nextval('public.gift_transfer_items_id_seq'::regclass);

--
-- Name: gift_transfer_ops id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_transfer_ops ALTER COLUMN id SET DEFAULT nextval('public.gift_transfer_ops_id_seq'::regclass);

--
-- Name: gift_transfer_plans id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_transfer_plans ALTER COLUMN id SET DEFAULT nextval('public.gift_transfer_plans_id_seq'::regclass);

--
-- Name: gift_transfer_reports id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_transfer_reports ALTER COLUMN id SET DEFAULT nextval('public.gift_transfer_reports_id_seq'::regclass);

--
-- Name: global_presence_plans id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.global_presence_plans ALTER COLUMN id SET DEFAULT nextval('public.global_presence_plans_id_seq'::regclass);

--
-- Name: global_presence_targets id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.global_presence_targets ALTER COLUMN id SET DEFAULT nextval('public.global_presence_targets_id_seq'::regclass);

--
-- Name: graph_edges id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.graph_edges ALTER COLUMN id SET DEFAULT nextval('public.graph_edges_id_seq'::regclass);

--
-- Name: graph_nodes id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.graph_nodes ALTER COLUMN id SET DEFAULT nextval('public.graph_nodes_id_seq'::regclass);

--
-- Name: growth_actions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_actions ALTER COLUMN id SET DEFAULT nextval('public.growth_actions_id_seq'::regclass);

--
-- Name: growth_asset_goals id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_asset_goals ALTER COLUMN id SET DEFAULT nextval('public.growth_asset_goals_id_seq'::regclass);

--
-- Name: growth_content_seeds id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_content_seeds ALTER COLUMN id SET DEFAULT nextval('public.growth_content_seeds_id_seq'::regclass);

--
-- Name: growth_goals id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_goals ALTER COLUMN id SET DEFAULT nextval('public.growth_goals_id_seq'::regclass);

--
-- Name: growth_reports id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_reports ALTER COLUMN id SET DEFAULT nextval('public.growth_reports_id_seq'::regclass);

--
-- Name: growth_schedule id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_schedule ALTER COLUMN id SET DEFAULT nextval('public.growth_schedule_id_seq'::regclass);

--
-- Name: guard_chats id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.guard_chats ALTER COLUMN id SET DEFAULT nextval('public.guard_chats_id_seq'::regclass);

--
-- Name: host_offerings id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.host_offerings ALTER COLUMN id SET DEFAULT nextval('public.host_offerings_id_seq'::regclass);

--
-- Name: host_rentals id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.host_rentals ALTER COLUMN id SET DEFAULT nextval('public.host_rentals_id_seq'::regclass);

--
-- Name: immunity_policy id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.immunity_policy ALTER COLUMN id SET DEFAULT nextval('public.immunity_policy_id_seq'::regclass);

--
-- Name: immunity_rules id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.immunity_rules ALTER COLUMN id SET DEFAULT nextval('public.immunity_rules_id_seq'::regclass);

--
-- Name: inactivity_alerts_sent id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.inactivity_alerts_sent ALTER COLUMN id SET DEFAULT nextval('public.inactivity_alerts_sent_id_seq'::regclass);

--
-- Name: inbox_messages id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.inbox_messages ALTER COLUMN id SET DEFAULT nextval('public.inbox_messages_id_seq'::regclass);

--
-- Name: infrastructure_alerts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.infrastructure_alerts ALTER COLUMN id SET DEFAULT nextval('public.infrastructure_alerts_id_seq'::regclass);

--
-- Name: instagram_accounts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_accounts ALTER COLUMN id SET DEFAULT nextval('public.instagram_accounts_id_seq'::regclass);

--
-- Name: instagram_contact_segments id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_contact_segments ALTER COLUMN id SET DEFAULT nextval('public.instagram_contact_segments_id_seq'::regclass);

--
-- Name: instagram_crm_activity id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_crm_activity ALTER COLUMN id SET DEFAULT nextval('public.instagram_crm_activity_id_seq'::regclass);

--
-- Name: instagram_messages id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_messages ALTER COLUMN id SET DEFAULT nextval('public.instagram_messages_id_seq'::regclass);

--
-- Name: instagram_templates id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_templates ALTER COLUMN id SET DEFAULT nextval('public.instagram_templates_id_seq'::regclass);

--
-- Name: instagram_threads id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_threads ALTER COLUMN id SET DEFAULT nextval('public.instagram_threads_id_seq'::regclass);

--
-- Name: integration_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_events ALTER COLUMN id SET DEFAULT nextval('public.integration_events_id_seq'::regclass);

--
-- Name: intents id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.intents ALTER COLUMN id SET DEFAULT nextval('public.intents_id_seq'::regclass);

--
-- Name: invite_overflow_channels id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.invite_overflow_channels ALTER COLUMN id SET DEFAULT nextval('public.invite_overflow_channels_id_seq'::regclass);

--
-- Name: keyword_hits id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.keyword_hits ALTER COLUMN id SET DEFAULT nextval('public.keyword_hits_id_seq'::regclass);

--
-- Name: keyword_stats id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.keyword_stats ALTER COLUMN id SET DEFAULT nextval('public.keyword_stats_id_seq'::regclass);

--
-- Name: keyword_watchers id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.keyword_watchers ALTER COLUMN id SET DEFAULT nextval('public.keyword_watchers_id_seq'::regclass);

--
-- Name: lead_actions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_actions ALTER COLUMN id SET DEFAULT nextval('public.lead_actions_id_seq'::regclass);

--
-- Name: lead_batches id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_batches ALTER COLUMN id SET DEFAULT nextval('public.lead_batches_id_seq'::regclass);

--
-- Name: lead_templates id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_templates ALTER COLUMN id SET DEFAULT nextval('public.lead_templates_id_seq'::regclass);

--
-- Name: managed_bots id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_bots ALTER COLUMN id SET DEFAULT nextval('public.managed_bots_id_seq'::regclass);

--
-- Name: managed_channels id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_channels ALTER COLUMN id SET DEFAULT nextval('public.managed_channels_id_seq'::regclass);

--
-- Name: mesh_queue id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mesh_queue ALTER COLUMN id SET DEFAULT nextval('public.mesh_queue_id_seq'::regclass);

--
-- Name: mesh_targets id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mesh_targets ALTER COLUMN id SET DEFAULT nextval('public.mesh_targets_id_seq'::regclass);

--
-- Name: message_templates id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.message_templates ALTER COLUMN id SET DEFAULT nextval('public.message_templates_id_seq'::regclass);

--
-- Name: mirror_bots id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mirror_bots ALTER COLUMN id SET DEFAULT nextval('public.mirror_bots_id_seq'::regclass);

--
-- Name: mp_audit_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_audit_log ALTER COLUMN id SET DEFAULT nextval('public.mp_audit_log_id_seq'::regclass);

--
-- Name: mp_order_messages id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_order_messages ALTER COLUMN id SET DEFAULT nextval('public.mp_order_messages_id_seq'::regclass);

--
-- Name: mp_orders id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_orders ALTER COLUMN id SET DEFAULT nextval('public.mp_orders_id_seq'::regclass);

--
-- Name: mp_payouts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_payouts ALTER COLUMN id SET DEFAULT nextval('public.mp_payouts_id_seq'::regclass);

--
-- Name: mp_provider_api_keys id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_provider_api_keys ALTER COLUMN id SET DEFAULT nextval('public.mp_provider_api_keys_id_seq'::regclass);

--
-- Name: mp_providers id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_providers ALTER COLUMN id SET DEFAULT nextval('public.mp_providers_id_seq'::regclass);

--
-- Name: mp_services id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_services ALTER COLUMN id SET DEFAULT nextval('public.mp_services_id_seq'::regclass);

--
-- Name: mp_stock_items id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_stock_items ALTER COLUMN id SET DEFAULT nextval('public.mp_stock_items_id_seq'::regclass);

--
-- Name: narrative_campaigns id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.narrative_campaigns ALTER COLUMN id SET DEFAULT nextval('public.narrative_campaigns_id_seq'::regclass);

--
-- Name: narrative_posts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.narrative_posts ALTER COLUMN id SET DEFAULT nextval('public.narrative_posts_id_seq'::regclass);

--
-- Name: network_edges id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.network_edges ALTER COLUMN id SET DEFAULT nextval('public.network_edges_id_seq'::regclass);

--
-- Name: network_instances id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.network_instances ALTER COLUMN id SET DEFAULT nextval('public.network_instances_id_seq'::regclass);

--
-- Name: network_nodes id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.network_nodes ALTER COLUMN id SET DEFAULT nextval('public.network_nodes_id_seq'::regclass);

--
-- Name: network_templates id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.network_templates ALTER COLUMN id SET DEFAULT nextval('public.network_templates_id_seq'::regclass);

--
-- Name: niche_asset_actions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.niche_asset_actions ALTER COLUMN id SET DEFAULT nextval('public.niche_asset_actions_id_seq'::regclass);

--
-- Name: niche_assets id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.niche_assets ALTER COLUMN id SET DEFAULT nextval('public.niche_assets_id_seq'::regclass);

--
-- Name: niche_campaigns id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.niche_campaigns ALTER COLUMN id SET DEFAULT nextval('public.niche_campaigns_id_seq'::regclass);

--
-- Name: niche_growth_targets id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.niche_growth_targets ALTER COLUMN id SET DEFAULT nextval('public.niche_growth_targets_id_seq'::regclass);

--
-- Name: notary_observations id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notary_observations ALTER COLUMN id SET DEFAULT nextval('public.notary_observations_id_seq'::regclass);

--
-- Name: notary_watches id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notary_watches ALTER COLUMN id SET DEFAULT nextval('public.notary_watches_id_seq'::regclass);

--
-- Name: notification_feed id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notification_feed ALTER COLUMN id SET DEFAULT nextval('public.notification_feed_id_seq'::regclass);

--
-- Name: notification_held id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notification_held ALTER COLUMN id SET DEFAULT nextval('public.notification_held_id_seq'::regclass);

--
-- Name: notification_outbox id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notification_outbox ALTER COLUMN id SET DEFAULT nextval('public.notification_outbox_id_seq'::regclass);

--
-- Name: op_telemetry id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.op_telemetry ALTER COLUMN id SET DEFAULT nextval('public.op_telemetry_id_seq'::regclass);

--
-- Name: operation_audit id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.operation_audit ALTER COLUMN id SET DEFAULT nextval('public.operation_audit_id_seq'::regclass);

--
-- Name: operation_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.operation_log ALTER COLUMN id SET DEFAULT nextval('public.operation_log_id_seq'::regclass);

--
-- Name: operation_queue id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.operation_queue ALTER COLUMN id SET DEFAULT nextval('public.operation_queue_id_seq'::regclass);

--
-- Name: organism_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organism_events ALTER COLUMN id SET DEFAULT nextval('public.organism_events_id_seq'::regclass);

--
-- Name: owner_sessions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.owner_sessions ALTER COLUMN id SET DEFAULT nextval('public.owner_sessions_id_seq'::regclass);

--
-- Name: parsed_audiences id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.parsed_audiences ALTER COLUMN id SET DEFAULT nextval('public.parsed_audiences_id_seq'::regclass);

--
-- Name: parser_runs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.parser_runs ALTER COLUMN id SET DEFAULT nextval('public.parser_runs_id_seq'::regclass);

--
-- Name: payments id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.payments ALTER COLUMN id SET DEFAULT nextval('public.payments_id_seq'::regclass);

--
-- Name: payout_requests id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.payout_requests ALTER COLUMN id SET DEFAULT nextval('public.payout_requests_id_seq'::regclass);

--
-- Name: persona_memory id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.persona_memory ALTER COLUMN id SET DEFAULT nextval('public.persona_memory_id_seq'::regclass);

--
-- Name: persona_peers id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.persona_peers ALTER COLUMN id SET DEFAULT nextval('public.persona_peers_id_seq'::regclass);

--
-- Name: persona_profiles id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.persona_profiles ALTER COLUMN id SET DEFAULT nextval('public.persona_profiles_id_seq'::regclass);

--
-- Name: platform_proxy_pool id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_proxy_pool ALTER COLUMN id SET DEFAULT nextval('public.platform_proxy_pool_id_seq'::regclass);

--
-- Name: platform_referrals id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_referrals ALTER COLUMN id SET DEFAULT nextval('public.platform_referrals_id_seq'::regclass);

--
-- Name: position_history id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.position_history ALTER COLUMN id SET DEFAULT nextval('public.position_history_id_seq'::regclass);

--
-- Name: post_templates id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.post_templates ALTER COLUMN id SET DEFAULT nextval('public.post_templates_id_seq'::regclass);

--
-- Name: presence_packs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.presence_packs ALTER COLUMN id SET DEFAULT nextval('public.presence_packs_id_seq'::regclass);

--
-- Name: promo_logs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.promo_logs ALTER COLUMN id SET DEFAULT nextval('public.promo_logs_id_seq'::regclass);

--
-- Name: promo_orders id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.promo_orders ALTER COLUMN id SET DEFAULT nextval('public.promo_orders_id_seq'::regclass);

--
-- Name: proxy_health_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.proxy_health_log ALTER COLUMN id SET DEFAULT nextval('public.proxy_health_log_id_seq'::regclass);

--
-- Name: proxy_outages id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.proxy_outages ALTER COLUMN id SET DEFAULT nextval('public.proxy_outages_id_seq'::regclass);

--
-- Name: proxy_performance id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.proxy_performance ALTER COLUMN id SET DEFAULT nextval('public.proxy_performance_id_seq'::regclass);

--
-- Name: proxy_quality_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.proxy_quality_log ALTER COLUMN id SET DEFAULT nextval('public.proxy_quality_log_id_seq'::regclass);

--
-- Name: ranking_alerts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ranking_alerts ALTER COLUMN id SET DEFAULT nextval('public.ranking_alerts_id_seq'::regclass);

--
-- Name: recovery_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.recovery_events ALTER COLUMN id SET DEFAULT nextval('public.recovery_events_id_seq'::regclass);

--
-- Name: referral_commissions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.referral_commissions ALTER COLUMN id SET DEFAULT nextval('public.referral_commissions_id_seq'::regclass);

--
-- Name: referral_conversions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.referral_conversions ALTER COLUMN id SET DEFAULT nextval('public.referral_conversions_id_seq'::regclass);

--
-- Name: referral_rewards id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.referral_rewards ALTER COLUMN id SET DEFAULT nextval('public.referral_rewards_id_seq'::regclass);

--
-- Name: referrals id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.referrals ALTER COLUMN id SET DEFAULT nextval('public.referrals_id_seq'::regclass);

--
-- Name: relay_messages id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relay_messages ALTER COLUMN id SET DEFAULT nextval('public.relay_messages_id_seq'::regclass);

--
-- Name: relay_sessions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relay_sessions ALTER COLUMN id SET DEFAULT nextval('public.relay_sessions_id_seq'::regclass);

--
-- Name: resource_activity_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.resource_activity_log ALTER COLUMN id SET DEFAULT nextval('public.resource_activity_log_id_seq'::regclass);

--
-- Name: resource_activity_sessions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.resource_activity_sessions ALTER COLUMN id SET DEFAULT nextval('public.resource_activity_sessions_id_seq'::regclass);

--
-- Name: restriction_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.restriction_events ALTER COLUMN id SET DEFAULT nextval('public.restriction_events_id_seq'::regclass);

--
-- Name: rl_drafts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rl_drafts ALTER COLUMN id SET DEFAULT nextval('public.rl_drafts_id_seq'::regclass);

--
-- Name: rl_fact_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rl_fact_events ALTER COLUMN id SET DEFAULT nextval('public.rl_fact_events_id_seq'::regclass);

--
-- Name: rl_requests id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rl_requests ALTER COLUMN id SET DEFAULT nextval('public.rl_requests_id_seq'::regclass);

--
-- Name: routing_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.routing_log ALTER COLUMN id SET DEFAULT nextval('public.routing_log_id_seq'::regclass);

--
-- Name: routing_rules id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.routing_rules ALTER COLUMN id SET DEFAULT nextval('public.routing_rules_id_seq'::regclass);

--
-- Name: sales_forgotten id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_forgotten ALTER COLUMN id SET DEFAULT nextval('public.sales_forgotten_id_seq'::regclass);

--
-- Name: sales_group_members id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_group_members ALTER COLUMN id SET DEFAULT nextval('public.sales_group_members_id_seq'::regclass);

--
-- Name: sales_groups id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_groups ALTER COLUMN id SET DEFAULT nextval('public.sales_groups_id_seq'::regclass);

--
-- Name: sales_wallet_moves id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_wallet_moves ALTER COLUMN id SET DEFAULT nextval('public.sales_wallet_moves_id_seq'::regclass);

--
-- Name: saved_segments id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.saved_segments ALTER COLUMN id SET DEFAULT nextval('public.saved_segments_id_seq'::regclass);

--
-- Name: saved_views id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.saved_views ALTER COLUMN id SET DEFAULT nextval('public.saved_views_id_seq'::regclass);

--
-- Name: scheduled_broadcasts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scheduled_broadcasts ALTER COLUMN id SET DEFAULT nextval('public.scheduled_broadcasts_id_seq'::regclass);

--
-- Name: search_change_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_change_events ALTER COLUMN id SET DEFAULT nextval('public.search_change_events_id_seq'::regclass);

--
-- Name: search_keywords id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_keywords ALTER COLUMN id SET DEFAULT nextval('public.search_keywords_id_seq'::regclass);

--
-- Name: search_observations id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_observations ALTER COLUMN id SET DEFAULT nextval('public.search_observations_id_seq'::regclass);

--
-- Name: search_rankings id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_rankings ALTER COLUMN id SET DEFAULT nextval('public.search_rankings_id_seq'::regclass);

--
-- Name: secret_answers id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.secret_answers ALTER COLUMN id SET DEFAULT nextval('public.secret_answers_id_seq'::regclass);

--
-- Name: secret_rounds id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.secret_rounds ALTER COLUMN id SET DEFAULT nextval('public.secret_rounds_id_seq'::regclass);

--
-- Name: security_violations id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.security_violations ALTER COLUMN id SET DEFAULT nextval('public.security_violations_id_seq'::regclass);

--
-- Name: self_promo_campaigns id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.self_promo_campaigns ALTER COLUMN id SET DEFAULT nextval('public.self_promo_campaigns_id_seq'::regclass);

--
-- Name: self_promo_launches id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.self_promo_launches ALTER COLUMN id SET DEFAULT nextval('public.self_promo_launches_id_seq'::regclass);

--
-- Name: self_promo_runs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.self_promo_runs ALTER COLUMN id SET DEFAULT nextval('public.self_promo_runs_id_seq'::regclass);

--
-- Name: self_promo_templates id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.self_promo_templates ALTER COLUMN id SET DEFAULT nextval('public.self_promo_templates_id_seq'::regclass);

--
-- Name: seo_score_history id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.seo_score_history ALTER COLUMN id SET DEFAULT nextval('public.seo_score_history_id_seq'::regclass);

--
-- Name: shield_actions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.shield_actions ALTER COLUMN id SET DEFAULT nextval('public.shield_actions_id_seq'::regclass);

--
-- Name: showcase_layers id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.showcase_layers ALTER COLUMN id SET DEFAULT nextval('public.showcase_layers_id_seq'::regclass);

--
-- Name: smart_tag_rules id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.smart_tag_rules ALTER COLUMN id SET DEFAULT nextval('public.smart_tag_rules_id_seq'::regclass);

--
-- Name: smm_panels id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.smm_panels ALTER COLUMN id SET DEFAULT nextval('public.smm_panels_id_seq'::regclass);

--
-- Name: sp_fact_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sp_fact_log ALTER COLUMN id SET DEFAULT nextval('public.sp_fact_log_id_seq'::regclass);

--
-- Name: sp_projects id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sp_projects ALTER COLUMN id SET DEFAULT nextval('public.sp_projects_id_seq'::regclass);

--
-- Name: sp_versions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sp_versions ALTER COLUMN id SET DEFAULT nextval('public.sp_versions_id_seq'::regclass);

--
-- Name: stars_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.stars_events ALTER COLUMN id SET DEFAULT nextval('public.stars_events_id_seq'::regclass);

--
-- Name: stars_experiments id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.stars_experiments ALTER COLUMN id SET DEFAULT nextval('public.stars_experiments_id_seq'::regclass);

--
-- Name: stars_transactions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.stars_transactions ALTER COLUMN id SET DEFAULT nextval('public.stars_transactions_id_seq'::regclass);

--
-- Name: strike_email_accounts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.strike_email_accounts ALTER COLUMN id SET DEFAULT nextval('public.strike_email_accounts_id_seq'::regclass);

--
-- Name: strike_history id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.strike_history ALTER COLUMN id SET DEFAULT nextval('public.strike_history_id_seq'::regclass);

--
-- Name: strike_reports id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.strike_reports ALTER COLUMN id SET DEFAULT nextval('public.strike_reports_id_seq'::regclass);

--
-- Name: subscription_gate_channels id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscription_gate_channels ALTER COLUMN id SET DEFAULT nextval('public.subscription_gate_channels_id_seq'::regclass);

--
-- Name: subscriptions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscriptions ALTER COLUMN id SET DEFAULT nextval('public.subscriptions_id_seq'::regclass);

--
-- Name: system_health_snapshots id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.system_health_snapshots ALTER COLUMN id SET DEFAULT nextval('public.system_health_snapshots_id_seq'::regclass);

--
-- Name: tg_accounts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_accounts ALTER COLUMN id SET DEFAULT nextval('public.tg_accounts_id_seq'::regclass);

--
-- Name: tg_block_waves id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_block_waves ALTER COLUMN id SET DEFAULT nextval('public.tg_block_waves_id_seq'::regclass);

--
-- Name: tg_cloud_chunk_locs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_cloud_chunk_locs ALTER COLUMN id SET DEFAULT nextval('public.tg_cloud_chunk_locs_id_seq'::regclass);

--
-- Name: tg_cloud_chunks id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_cloud_chunks ALTER COLUMN id SET DEFAULT nextval('public.tg_cloud_chunks_id_seq'::regclass);

--
-- Name: tg_cloud_files id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_cloud_files ALTER COLUMN id SET DEFAULT nextval('public.tg_cloud_files_id_seq'::regclass);

--
-- Name: tracked_keywords id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tracked_keywords ALTER COLUMN id SET DEFAULT nextval('public.tracked_keywords_id_seq'::regclass);

--
-- Name: user_activity id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_activity ALTER COLUMN id SET DEFAULT nextval('public.user_activity_id_seq'::regclass);

--
-- Name: user_leads id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_leads ALTER COLUMN id SET DEFAULT nextval('public.user_leads_id_seq'::regclass);

--
-- Name: user_payment_methods id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_payment_methods ALTER COLUMN id SET DEFAULT nextval('public.user_payment_methods_id_seq'::regclass);

--
-- Name: user_proxies id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_proxies ALTER COLUMN id SET DEFAULT nextval('public.user_proxies_id_seq'::regclass);

--
-- Name: user_tags id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_tags ALTER COLUMN id SET DEFAULT nextval('public.user_tags_id_seq'::regclass);

--
-- Name: va_admin_drafts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_admin_drafts ALTER COLUMN id SET DEFAULT nextval('public.va_admin_drafts_id_seq'::regclass);

--
-- Name: va_admin_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_admin_events ALTER COLUMN id SET DEFAULT nextval('public.va_admin_events_id_seq'::regclass);

--
-- Name: va_admin_plan id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_admin_plan ALTER COLUMN id SET DEFAULT nextval('public.va_admin_plan_id_seq'::regclass);

--
-- Name: va_channel_admin id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_channel_admin ALTER COLUMN id SET DEFAULT nextval('public.va_channel_admin_id_seq'::regclass);

--
-- Name: va_channel_brain id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_channel_brain ALTER COLUMN id SET DEFAULT nextval('public.va_channel_brain_id_seq'::regclass);

--
-- Name: va_channel_posts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_channel_posts ALTER COLUMN id SET DEFAULT nextval('public.va_channel_posts_id_seq'::regclass);

--
-- Name: va_learning_decisions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_learning_decisions ALTER COLUMN id SET DEFAULT nextval('public.va_learning_decisions_id_seq'::regclass);

--
-- Name: va_media id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_media ALTER COLUMN id SET DEFAULT nextval('public.va_media_id_seq'::regclass);

--
-- Name: va_news_inbox id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_news_inbox ALTER COLUMN id SET DEFAULT nextval('public.va_news_inbox_id_seq'::regclass);

--
-- Name: va_reference_channels id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_reference_channels ALTER COLUMN id SET DEFAULT nextval('public.va_reference_channels_id_seq'::regclass);

--
-- Name: va_tracked_links id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_tracked_links ALTER COLUMN id SET DEFAULT nextval('public.va_tracked_links_id_seq'::regclass);

--
-- Name: vault_intent_hits id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vault_intent_hits ALTER COLUMN id SET DEFAULT nextval('public.vault_intent_hits_id_seq'::regclass);

--
-- Name: vault_intent_rules id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vault_intent_rules ALTER COLUMN id SET DEFAULT nextval('public.vault_intent_rules_id_seq'::regclass);

--
-- Name: vault_messages id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vault_messages ALTER COLUMN id SET DEFAULT nextval('public.vault_messages_id_seq'::regclass);

--
-- Name: virtual_state_history id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.virtual_state_history ALTER COLUMN id SET DEFAULT nextval('public.virtual_state_history_id_seq'::regclass);

--
-- Name: warmup_session_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.warmup_session_log ALTER COLUMN id SET DEFAULT nextval('public.warmup_session_log_id_seq'::regclass);

--
-- Name: warmup_sessions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.warmup_sessions ALTER COLUMN id SET DEFAULT nextval('public.warmup_sessions_id_seq'::regclass);

--
-- Name: webhook_deliveries id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.webhook_deliveries ALTER COLUMN id SET DEFAULT nextval('public.webhook_deliveries_id_seq'::regclass);

--
-- Name: webhook_endpoints id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.webhook_endpoints ALTER COLUMN id SET DEFAULT nextval('public.webhook_endpoints_id_seq'::regclass);

--
-- Name: workflow_definitions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workflow_definitions ALTER COLUMN id SET DEFAULT nextval('public.workflow_definitions_id_seq'::regclass);

--
-- Name: workflow_runs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workflow_runs ALTER COLUMN id SET DEFAULT nextval('public.workflow_runs_id_seq'::regclass);

--
-- Name: workflow_step_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workflow_step_log ALTER COLUMN id SET DEFAULT nextval('public.workflow_step_log_id_seq'::regclass);

--
-- Name: workspace_invites id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workspace_invites ALTER COLUMN id SET DEFAULT nextval('public.workspace_invites_id_seq'::regclass);

--
-- Name: workspace_members id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workspace_members ALTER COLUMN id SET DEFAULT nextval('public.workspace_members_id_seq'::regclass);

--
-- Name: workspaces id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workspaces ALTER COLUMN id SET DEFAULT nextval('public.workspaces_id_seq'::regclass);

--
-- Name: abuse_reports abuse_reports_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.abuse_reports
    ADD CONSTRAINT abuse_reports_pkey PRIMARY KEY (id);

--
-- Name: account_business_bot account_business_bot_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_business_bot
    ADD CONSTRAINT account_business_bot_pkey PRIMARY KEY (account_id);

--
-- Name: account_capabilities account_capabilities_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_capabilities
    ADD CONSTRAINT account_capabilities_pkey PRIMARY KEY (account_id);

--
-- Name: account_daily_stats account_daily_stats_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_daily_stats
    ADD CONSTRAINT account_daily_stats_pkey PRIMARY KEY (account_id, stat_date);

--
-- Name: account_dropouts account_dropouts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_dropouts
    ADD CONSTRAINT account_dropouts_pkey PRIMARY KEY (id);

--
-- Name: account_flood_log account_flood_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_flood_log
    ADD CONSTRAINT account_flood_log_pkey PRIMARY KEY (id);

--
-- Name: account_health_history account_health_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_health_history
    ADD CONSTRAINT account_health_history_pkey PRIMARY KEY (id);

--
-- Name: account_niche_profiles account_niche_profiles_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_niche_profiles
    ADD CONSTRAINT account_niche_profiles_pkey PRIMARY KEY (account_id);

--
-- Name: account_pace_events account_pace_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_pace_events
    ADD CONSTRAINT account_pace_events_pkey PRIMARY KEY (id);

--
-- Name: account_pace_policy account_pace_policy_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_pace_policy
    ADD CONSTRAINT account_pace_policy_pkey PRIMARY KEY (owner_id);

--
-- Name: account_pacing_state account_pacing_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_pacing_state
    ADD CONSTRAINT account_pacing_state_pkey PRIMARY KEY (account_id);

--
-- Name: account_rehab_events account_rehab_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_rehab_events
    ADD CONSTRAINT account_rehab_events_pkey PRIMARY KEY (id);

--
-- Name: account_rehab_state account_rehab_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_rehab_state
    ADD CONSTRAINT account_rehab_state_pkey PRIMARY KEY (acc_id);

--
-- Name: account_risk_scores account_risk_scores_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_risk_scores
    ADD CONSTRAINT account_risk_scores_pkey PRIMARY KEY (account_id);

--
-- Name: account_sales_outcomes account_sales_outcomes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_sales_outcomes
    ADD CONSTRAINT account_sales_outcomes_pkey PRIMARY KEY (owner_id, account_id, day, status, code);

--
-- Name: account_security_events account_security_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_security_events
    ADD CONSTRAINT account_security_events_pkey PRIMARY KEY (id);

--
-- Name: account_status_events account_status_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_status_events
    ADD CONSTRAINT account_status_events_pkey PRIMARY KEY (id);

--
-- Name: account_trust_history account_trust_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_trust_history
    ADD CONSTRAINT account_trust_history_pkey PRIMARY KEY (id);

--
-- Name: account_usage_log account_usage_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_usage_log
    ADD CONSTRAINT account_usage_log_pkey PRIMARY KEY (id);

--
-- Name: account_warmup_interests account_warmup_interests_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_warmup_interests
    ADD CONSTRAINT account_warmup_interests_pkey PRIMARY KEY (account_id, channel_ref);

--
-- Name: account_warmup_log account_warmup_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_warmup_log
    ADD CONSTRAINT account_warmup_log_pkey PRIMARY KEY (id);

--
-- Name: account_warmup_plans account_warmup_plans_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_warmup_plans
    ADD CONSTRAINT account_warmup_plans_pkey PRIMARY KEY (id);

--
-- Name: action_receipts action_receipts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.action_receipts
    ADD CONSTRAINT action_receipts_pkey PRIMARY KEY (owner_id, action, request_id);

--
-- Name: activity_log activity_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.activity_log
    ADD CONSTRAINT activity_log_pkey PRIMARY KEY (id);

--
-- Name: ad_advertisers ad_advertisers_owner_id_advertiser_username_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ad_advertisers
    ADD CONSTRAINT ad_advertisers_owner_id_advertiser_username_key UNIQUE (owner_id, advertiser_username);

--
-- Name: ad_advertisers ad_advertisers_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ad_advertisers
    ADD CONSTRAINT ad_advertisers_pkey PRIMARY KEY (id);

--
-- Name: ad_placements ad_placements_owner_id_channel_username_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ad_placements
    ADD CONSTRAINT ad_placements_owner_id_channel_username_key UNIQUE (owner_id, channel_username);

--
-- Name: ad_placements ad_placements_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ad_placements
    ADD CONSTRAINT ad_placements_pkey PRIMARY KEY (id);

--
-- Name: ad_posts_log ad_posts_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ad_posts_log
    ADD CONSTRAINT ad_posts_log_pkey PRIMARY KEY (id);

--
-- Name: adaptive_pacing_log adaptive_pacing_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.adaptive_pacing_log
    ADD CONSTRAINT adaptive_pacing_log_pkey PRIMARY KEY (id);

--
-- Name: admin_audit_log admin_audit_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_audit_log
    ADD CONSTRAINT admin_audit_log_pkey PRIMARY KEY (id);

--
-- Name: admin_state admin_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.admin_state
    ADD CONSTRAINT admin_state_pkey PRIMARY KEY (admin_id);

--
-- Name: agent_address_chats agent_address_chats_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_address_chats
    ADD CONSTRAINT agent_address_chats_pkey PRIMARY KEY (bot_id, chat_id);

--
-- Name: agent_address_consents agent_address_consents_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_address_consents
    ADD CONSTRAINT agent_address_consents_pkey PRIMARY KEY (id);

--
-- Name: agent_address_messages agent_address_messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_address_messages
    ADD CONSTRAINT agent_address_messages_pkey PRIMARY KEY (id);

--
-- Name: agent_address_reports agent_address_reports_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_address_reports
    ADD CONSTRAINT agent_address_reports_pkey PRIMARY KEY (address_id, reporter_id);

--
-- Name: agent_address_requests agent_address_requests_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_address_requests
    ADD CONSTRAINT agent_address_requests_pkey PRIMARY KEY (id);

--
-- Name: agent_addresses agent_addresses_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_addresses
    ADD CONSTRAINT agent_addresses_pkey PRIMARY KEY (id);

--
-- Name: agent_deal_offers agent_deal_offers_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_deal_offers
    ADD CONSTRAINT agent_deal_offers_pkey PRIMARY KEY (id);

--
-- Name: agent_deal_offers agent_deal_offers_token_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_deal_offers
    ADD CONSTRAINT agent_deal_offers_token_key UNIQUE (token);

--
-- Name: agent_host_bots agent_host_bots_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_host_bots
    ADD CONSTRAINT agent_host_bots_pkey PRIMARY KEY (bot_id);

--
-- Name: agent_own_bot_claims agent_own_bot_claims_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_own_bot_claims
    ADD CONSTRAINT agent_own_bot_claims_pkey PRIMARY KEY (owner_id, address_id);

--
-- Name: agent_slug_holds agent_slug_holds_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_slug_holds
    ADD CONSTRAINT agent_slug_holds_pkey PRIMARY KEY (slug);

--
-- Name: ai_comment_posts ai_comment_posts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ai_comment_posts
    ADD CONSTRAINT ai_comment_posts_pkey PRIMARY KEY (owner_id, channel_id, post_id);

--
-- Name: ai_reply_log ai_reply_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ai_reply_log
    ADD CONSTRAINT ai_reply_log_pkey PRIMARY KEY (id);

--
-- Name: ambassador_status ambassador_status_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ambassador_status
    ADD CONSTRAINT ambassador_status_pkey PRIMARY KEY (user_id);

--
-- Name: ambassador_tiers ambassador_tiers_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ambassador_tiers
    ADD CONSTRAINT ambassador_tiers_pkey PRIMARY KEY (tier_key);

--
-- Name: anomaly_events anomaly_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.anomaly_events
    ADD CONSTRAINT anomaly_events_pkey PRIMARY KEY (id);

--
-- Name: api_keys api_keys_key_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_keys
    ADD CONSTRAINT api_keys_key_hash_key UNIQUE (key_hash);

--
-- Name: api_keys api_keys_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_keys
    ADD CONSTRAINT api_keys_pkey PRIMARY KEY (id);

--
-- Name: asset_templates asset_templates_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.asset_templates
    ADD CONSTRAINT asset_templates_pkey PRIMARY KEY (id);

--
-- Name: audience_dna audience_dna_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audience_dna
    ADD CONSTRAINT audience_dna_pkey PRIMARY KEY (id);

--
-- Name: audience_overlaps audience_overlaps_node_a_node_b_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audience_overlaps
    ADD CONSTRAINT audience_overlaps_node_a_node_b_key UNIQUE (node_a, node_b);

--
-- Name: audience_overlaps audience_overlaps_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audience_overlaps
    ADD CONSTRAINT audience_overlaps_pkey PRIMARY KEY (id);

--
-- Name: auto_funnel_runs auto_funnel_runs_funnel_id_user_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auto_funnel_runs
    ADD CONSTRAINT auto_funnel_runs_funnel_id_user_id_key UNIQUE (funnel_id, user_id);

--
-- Name: auto_funnel_runs auto_funnel_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auto_funnel_runs
    ADD CONSTRAINT auto_funnel_runs_pkey PRIMARY KEY (id);

--
-- Name: auto_funnel_steps auto_funnel_steps_funnel_id_step_num_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auto_funnel_steps
    ADD CONSTRAINT auto_funnel_steps_funnel_id_step_num_key UNIQUE (funnel_id, step_num);

--
-- Name: auto_funnel_steps auto_funnel_steps_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auto_funnel_steps
    ADD CONSTRAINT auto_funnel_steps_pkey PRIMARY KEY (id);

--
-- Name: auto_funnels auto_funnels_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auto_funnels
    ADD CONSTRAINT auto_funnels_pkey PRIMARY KEY (id);

--
-- Name: auto_replies auto_replies_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auto_replies
    ADD CONSTRAINT auto_replies_pkey PRIMARY KEY (id);

--
-- Name: auto_reply_log auto_reply_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auto_reply_log
    ADD CONSTRAINT auto_reply_log_pkey PRIMARY KEY (id);

--
-- Name: automation_cursors automation_cursors_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.automation_cursors
    ADD CONSTRAINT automation_cursors_pkey PRIMARY KEY (consumer);

--
-- Name: automation_events automation_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.automation_events
    ADD CONSTRAINT automation_events_pkey PRIMARY KEY (id);

--
-- Name: automation_rules automation_rules_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.automation_rules
    ADD CONSTRAINT automation_rules_pkey PRIMARY KEY (id);

--
-- Name: autoreg_device_profiles autoreg_device_profiles_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.autoreg_device_profiles
    ADD CONSTRAINT autoreg_device_profiles_pkey PRIMARY KEY (owner_id);

--
-- Name: behavioral_events behavioral_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.behavioral_events
    ADD CONSTRAINT behavioral_events_pkey PRIMARY KEY (id);

--
-- Name: blind_price_bids blind_price_bids_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.blind_price_bids
    ADD CONSTRAINT blind_price_bids_pkey PRIMARY KEY (id);

--
-- Name: blocked_users blocked_users_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.blocked_users
    ADD CONSTRAINT blocked_users_pkey PRIMARY KEY (user_id);

--
-- Name: bm_node_threads bm_node_threads_node_id_entity_type_entity_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bm_node_threads
    ADD CONSTRAINT bm_node_threads_node_id_entity_type_entity_id_key UNIQUE (node_id, entity_type, entity_id);

--
-- Name: bm_node_threads bm_node_threads_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bm_node_threads
    ADD CONSTRAINT bm_node_threads_pkey PRIMARY KEY (id);

--
-- Name: bm_telegram_nodes bm_telegram_nodes_owner_id_tg_chat_id_node_type_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bm_telegram_nodes
    ADD CONSTRAINT bm_telegram_nodes_owner_id_tg_chat_id_node_type_key UNIQUE (owner_id, tg_chat_id, node_type);

--
-- Name: bm_telegram_nodes bm_telegram_nodes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bm_telegram_nodes
    ADD CONSTRAINT bm_telegram_nodes_pkey PRIMARY KEY (id);

--
-- Name: booster_sessions booster_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.booster_sessions
    ADD CONSTRAINT booster_sessions_pkey PRIMARY KEY (id);

--
-- Name: bot_admin_sessions bot_admin_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_admin_sessions
    ADD CONSTRAINT bot_admin_sessions_pkey PRIMARY KEY (bot_id);

--
-- Name: bot_admin_sessions bot_admin_sessions_token_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_admin_sessions
    ADD CONSTRAINT bot_admin_sessions_token_key UNIQUE (token);

--
-- Name: bot_deep_links bot_deep_links_bot_id_start_param_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_deep_links
    ADD CONSTRAINT bot_deep_links_bot_id_start_param_key UNIQUE (bot_id, start_param);

--
-- Name: bot_deep_links bot_deep_links_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_deep_links
    ADD CONSTRAINT bot_deep_links_pkey PRIMARY KEY (id);

--
-- Name: bot_flood_config bot_flood_config_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_flood_config
    ADD CONSTRAINT bot_flood_config_pkey PRIMARY KEY (bot_id);

--
-- Name: bot_flood_events bot_flood_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_flood_events
    ADD CONSTRAINT bot_flood_events_pkey PRIMARY KEY (id);

--
-- Name: bot_mesh_hops bot_mesh_hops_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_mesh_hops
    ADD CONSTRAINT bot_mesh_hops_pkey PRIMARY KEY (id);

--
-- Name: bot_mesh_tasks bot_mesh_tasks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_mesh_tasks
    ADD CONSTRAINT bot_mesh_tasks_pkey PRIMARY KEY (task_id);

--
-- Name: bot_metrics bot_metrics_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_metrics
    ADD CONSTRAINT bot_metrics_pkey PRIMARY KEY (bot_id);

--
-- Name: bot_notify_routes bot_notify_routes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_notify_routes
    ADD CONSTRAINT bot_notify_routes_pkey PRIMARY KEY (id);

--
-- Name: bot_routing_weights bot_routing_weights_bot_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_routing_weights
    ADD CONSTRAINT bot_routing_weights_bot_id_key UNIQUE (bot_id);

--
-- Name: bot_routing_weights bot_routing_weights_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_routing_weights
    ADD CONSTRAINT bot_routing_weights_pkey PRIMARY KEY (id);

--
-- Name: bot_sales_curator_notice bot_sales_curator_notice_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_curator_notice
    ADD CONSTRAINT bot_sales_curator_notice_pkey PRIMARY KEY (owner_id);

--
-- Name: bot_sales_delivery bot_sales_delivery_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_delivery
    ADD CONSTRAINT bot_sales_delivery_pkey PRIMARY KEY (id);

--
-- Name: bot_sales_demand bot_sales_demand_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_demand
    ADD CONSTRAINT bot_sales_demand_pkey PRIMARY KEY (id);

--
-- Name: bot_sales_dialogs bot_sales_dialogs_bot_id_customer_chat_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_dialogs
    ADD CONSTRAINT bot_sales_dialogs_bot_id_customer_chat_id_key UNIQUE (bot_id, customer_chat_id);

--
-- Name: bot_sales_dialogs bot_sales_dialogs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_dialogs
    ADD CONSTRAINT bot_sales_dialogs_pkey PRIMARY KEY (id);

--
-- Name: bot_sales_examples bot_sales_examples_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_examples
    ADD CONSTRAINT bot_sales_examples_pkey PRIMARY KEY (id);

--
-- Name: bot_sales_faq bot_sales_faq_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_faq
    ADD CONSTRAINT bot_sales_faq_pkey PRIMARY KEY (id);

--
-- Name: bot_sales_kb_candidates bot_sales_kb_candidates_persona_id_dedup_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_kb_candidates
    ADD CONSTRAINT bot_sales_kb_candidates_persona_id_dedup_key_key UNIQUE (persona_id, dedup_key);

--
-- Name: bot_sales_kb_candidates bot_sales_kb_candidates_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_kb_candidates
    ADD CONSTRAINT bot_sales_kb_candidates_pkey PRIMARY KEY (id);

--
-- Name: bot_sales_orders bot_sales_orders_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_orders
    ADD CONSTRAINT bot_sales_orders_pkey PRIMARY KEY (id);

--
-- Name: bot_sales_personas bot_sales_personas_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_personas
    ADD CONSTRAINT bot_sales_personas_pkey PRIMARY KEY (id);

--
-- Name: bot_sales_product_photos bot_sales_product_photos_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_product_photos
    ADD CONSTRAINT bot_sales_product_photos_pkey PRIMARY KEY (product_id);

--
-- Name: bot_sales_products bot_sales_products_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_products
    ADD CONSTRAINT bot_sales_products_pkey PRIMARY KEY (id);

--
-- Name: bot_sales_promos bot_sales_promos_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_promos
    ADD CONSTRAINT bot_sales_promos_pkey PRIMARY KEY (id);

--
-- Name: bot_sales_qc_findings bot_sales_qc_findings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_qc_findings
    ADD CONSTRAINT bot_sales_qc_findings_pkey PRIMARY KEY (id);

--
-- Name: bot_sales_qc_runs bot_sales_qc_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_qc_runs
    ADD CONSTRAINT bot_sales_qc_runs_pkey PRIMARY KEY (owner_id);

--
-- Name: bot_seo_suggestions bot_seo_suggestions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_seo_suggestions
    ADD CONSTRAINT bot_seo_suggestions_pkey PRIMARY KEY (owner_id, bot_id);

--
-- Name: bot_update_offsets bot_update_offsets_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_update_offsets
    ADD CONSTRAINT bot_update_offsets_pkey PRIMARY KEY (bot_id);

--
-- Name: bot_user_facts bot_user_facts_bot_id_user_id_fact_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_user_facts
    ADD CONSTRAINT bot_user_facts_bot_id_user_id_fact_key_key UNIQUE (bot_id, user_id, fact_key);

--
-- Name: bot_user_facts bot_user_facts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_user_facts
    ADD CONSTRAINT bot_user_facts_pkey PRIMARY KEY (id);

--
-- Name: bot_user_memory bot_user_memory_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_user_memory
    ADD CONSTRAINT bot_user_memory_pkey PRIMARY KEY (id);

--
-- Name: bot_users bot_users_bot_id_user_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_users
    ADD CONSTRAINT bot_users_bot_id_user_id_key UNIQUE (bot_id, user_id);

--
-- Name: bot_users bot_users_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_users
    ADD CONSTRAINT bot_users_pkey PRIMARY KEY (id);

--
-- Name: bot_warehouse bot_warehouse_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_warehouse
    ADD CONSTRAINT bot_warehouse_pkey PRIMARY KEY (id);

--
-- Name: bot_widget_votes bot_widget_votes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_widget_votes
    ADD CONSTRAINT bot_widget_votes_pkey PRIMARY KEY (widget_row, voter_id);

--
-- Name: bot_widgets bot_widgets_bot_id_chat_id_message_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_widgets
    ADD CONSTRAINT bot_widgets_bot_id_chat_id_message_id_key UNIQUE (bot_id, chat_id, message_id);

--
-- Name: bot_widgets bot_widgets_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_widgets
    ADD CONSTRAINT bot_widgets_pkey PRIMARY KEY (id);

--
-- Name: botmother_memory botmother_memory_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.botmother_memory
    ADD CONSTRAINT botmother_memory_pkey PRIMARY KEY (id);

--
-- Name: broadcast_campaign_ops broadcast_campaign_ops_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.broadcast_campaign_ops
    ADD CONSTRAINT broadcast_campaign_ops_pkey PRIMARY KEY (campaign_id, op_id);

--
-- Name: broadcast_campaigns broadcast_campaigns_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.broadcast_campaigns
    ADD CONSTRAINT broadcast_campaigns_pkey PRIMARY KEY (id);

--
-- Name: broadcast_delivery_log broadcast_delivery_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.broadcast_delivery_log
    ADD CONSTRAINT broadcast_delivery_log_pkey PRIMARY KEY (broadcast_id, user_id);

--
-- Name: broadcasts broadcasts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.broadcasts
    ADD CONSTRAINT broadcasts_pkey PRIMARY KEY (id);

--
-- Name: bulk_contact_receipts bulk_contact_receipts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bulk_contact_receipts
    ADD CONSTRAINT bulk_contact_receipts_pkey PRIMARY KEY (owner_id, request_id);

--
-- Name: bulk_edit_snapshots bulk_edit_snapshots_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bulk_edit_snapshots
    ADD CONSTRAINT bulk_edit_snapshots_pkey PRIMARY KEY (id);

--
-- Name: business_bot_identities business_bot_identities_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.business_bot_identities
    ADD CONSTRAINT business_bot_identities_pkey PRIMARY KEY (tg_user_id);

--
-- Name: business_connections business_connections_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.business_connections
    ADD CONSTRAINT business_connections_pkey PRIMARY KEY (connection_id);

--
-- Name: campaign_spend campaign_spend_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.campaign_spend
    ADD CONSTRAINT campaign_spend_pkey PRIMARY KEY (owner_id, campaign_kind, campaign_id);

--
-- Name: cb_activity_daily cb_activity_daily_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_activity_daily
    ADD CONSTRAINT cb_activity_daily_pkey PRIMARY KEY (community_id, day, thread_id);

--
-- Name: cb_agent_actions cb_agent_actions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_agent_actions
    ADD CONSTRAINT cb_agent_actions_pkey PRIMARY KEY (id);

--
-- Name: cb_agents cb_agents_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_agents
    ADD CONSTRAINT cb_agents_pkey PRIMARY KEY (community_id, agent_key);

--
-- Name: cb_ai_drafts cb_ai_drafts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_ai_drafts
    ADD CONSTRAINT cb_ai_drafts_pkey PRIMARY KEY (id);

--
-- Name: cb_ai_sources cb_ai_sources_community_id_url_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_ai_sources
    ADD CONSTRAINT cb_ai_sources_community_id_url_key UNIQUE (community_id, url);

--
-- Name: cb_ai_sources cb_ai_sources_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_ai_sources
    ADD CONSTRAINT cb_ai_sources_pkey PRIMARY KEY (id);

--
-- Name: cb_brain_imported cb_brain_imported_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_brain_imported
    ADD CONSTRAINT cb_brain_imported_pkey PRIMARY KEY (id);

--
-- Name: cb_brain_imported cb_brain_imported_source_id_ext_message_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_brain_imported
    ADD CONSTRAINT cb_brain_imported_source_id_ext_message_id_key UNIQUE (source_id, ext_message_id);

--
-- Name: cb_brain_messages cb_brain_messages_community_id_tg_message_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_brain_messages
    ADD CONSTRAINT cb_brain_messages_community_id_tg_message_id_key UNIQUE (community_id, tg_message_id);

--
-- Name: cb_brain_messages cb_brain_messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_brain_messages
    ADD CONSTRAINT cb_brain_messages_pkey PRIMARY KEY (id);

--
-- Name: cb_brain_sources cb_brain_sources_community_id_ext_chat_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_brain_sources
    ADD CONSTRAINT cb_brain_sources_community_id_ext_chat_id_key UNIQUE (community_id, ext_chat_id);

--
-- Name: cb_brain_sources cb_brain_sources_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_brain_sources
    ADD CONSTRAINT cb_brain_sources_pkey PRIMARY KEY (id);

--
-- Name: cb_club_invites cb_club_invites_club_id_tg_user_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_club_invites
    ADD CONSTRAINT cb_club_invites_club_id_tg_user_id_key UNIQUE (club_id, tg_user_id);

--
-- Name: cb_club_invites cb_club_invites_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_club_invites
    ADD CONSTRAINT cb_club_invites_pkey PRIMARY KEY (id);

--
-- Name: cb_clubs cb_clubs_community_id_tg_chat_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_clubs
    ADD CONSTRAINT cb_clubs_community_id_tg_chat_id_key UNIQUE (community_id, tg_chat_id);

--
-- Name: cb_clubs cb_clubs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_clubs
    ADD CONSTRAINT cb_clubs_pkey PRIMARY KEY (id);

--
-- Name: cb_communities cb_communities_owner_id_tg_chat_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_communities
    ADD CONSTRAINT cb_communities_owner_id_tg_chat_id_key UNIQUE (owner_id, tg_chat_id);

--
-- Name: cb_communities cb_communities_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_communities
    ADD CONSTRAINT cb_communities_pkey PRIMARY KEY (id);

--
-- Name: cb_companies cb_companies_community_id_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_companies
    ADD CONSTRAINT cb_companies_community_id_name_key UNIQUE (community_id, name);

--
-- Name: cb_companies cb_companies_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_companies
    ADD CONSTRAINT cb_companies_pkey PRIMARY KEY (id);

--
-- Name: cb_connects cb_connects_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_connects
    ADD CONSTRAINT cb_connects_pkey PRIMARY KEY (id);

--
-- Name: cb_core_access cb_core_access_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_access
    ADD CONSTRAINT cb_core_access_pkey PRIMARY KEY (community_id, tg_user_id);

--
-- Name: cb_core_activity cb_core_activity_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_activity
    ADD CONSTRAINT cb_core_activity_pkey PRIMARY KEY (community_id, tg_user_id, day);

--
-- Name: cb_core_charges cb_core_charges_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_charges
    ADD CONSTRAINT cb_core_charges_pkey PRIMARY KEY (charge_id);

--
-- Name: cb_core_invites cb_core_invites_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_invites
    ADD CONSTRAINT cb_core_invites_pkey PRIMARY KEY (community_id, tg_user_id);

--
-- Name: cb_core_invoices cb_core_invoices_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_invoices
    ADD CONSTRAINT cb_core_invoices_pkey PRIMARY KEY (id);

--
-- Name: cb_core_newcomers cb_core_newcomers_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_newcomers
    ADD CONSTRAINT cb_core_newcomers_pkey PRIMARY KEY (community_id, tg_user_id);

--
-- Name: cb_core_referrals cb_core_referrals_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_referrals
    ADD CONSTRAINT cb_core_referrals_pkey PRIMARY KEY (community_id, invited_tg);

--
-- Name: cb_core_returnees cb_core_returnees_community_id_who_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_returnees
    ADD CONSTRAINT cb_core_returnees_community_id_who_key UNIQUE (community_id, who);

--
-- Name: cb_core_returnees cb_core_returnees_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_returnees
    ADD CONSTRAINT cb_core_returnees_pkey PRIMARY KEY (id);

--
-- Name: cb_core_seats cb_core_seats_community_id_seat_no_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_seats
    ADD CONSTRAINT cb_core_seats_community_id_seat_no_key UNIQUE (community_id, seat_no);

--
-- Name: cb_core_seats cb_core_seats_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_seats
    ADD CONSTRAINT cb_core_seats_pkey PRIMARY KEY (id);

--
-- Name: cb_core_settings cb_core_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_settings
    ADD CONSTRAINT cb_core_settings_pkey PRIMARY KEY (community_id);

--
-- Name: cb_core_statuses cb_core_statuses_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_statuses
    ADD CONSTRAINT cb_core_statuses_pkey PRIMARY KEY (community_id, tg_user_id, status);

--
-- Name: cb_core_tags cb_core_tags_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_tags
    ADD CONSTRAINT cb_core_tags_pkey PRIMARY KEY (community_id, tg_user_id);

--
-- Name: cb_create_receipts cb_create_receipts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_create_receipts
    ADD CONSTRAINT cb_create_receipts_pkey PRIMARY KEY (op_id);

--
-- Name: cb_deploy_items cb_deploy_items_community_id_item_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_deploy_items
    ADD CONSTRAINT cb_deploy_items_community_id_item_key_key UNIQUE (community_id, item_key);

--
-- Name: cb_deploy_items cb_deploy_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_deploy_items
    ADD CONSTRAINT cb_deploy_items_pkey PRIMARY KEY (id);

--
-- Name: cb_disputes cb_disputes_order_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_disputes
    ADD CONSTRAINT cb_disputes_order_id_key UNIQUE (order_id);

--
-- Name: cb_disputes cb_disputes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_disputes
    ADD CONSTRAINT cb_disputes_pkey PRIMARY KEY (id);

--
-- Name: cb_edges cb_edges_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_edges
    ADD CONSTRAINT cb_edges_pkey PRIMARY KEY (id);

--
-- Name: cb_edges cb_edges_src_id_dst_id_rel_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_edges
    ADD CONSTRAINT cb_edges_src_id_dst_id_rel_key UNIQUE (src_id, dst_id, rel);

--
-- Name: cb_entities cb_entities_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_entities
    ADD CONSTRAINT cb_entities_pkey PRIMARY KEY (id);

--
-- Name: cb_events cb_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_events
    ADD CONSTRAINT cb_events_pkey PRIMARY KEY (id);

--
-- Name: cb_intros cb_intros_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_intros
    ADD CONSTRAINT cb_intros_pkey PRIMARY KEY (id);

--
-- Name: cb_kb_articles cb_kb_articles_community_id_title_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_kb_articles
    ADD CONSTRAINT cb_kb_articles_community_id_title_key UNIQUE (community_id, title);

--
-- Name: cb_kb_articles cb_kb_articles_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_kb_articles
    ADD CONSTRAINT cb_kb_articles_pkey PRIMARY KEY (id);

--
-- Name: cb_listings cb_listings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_listings
    ADD CONSTRAINT cb_listings_pkey PRIMARY KEY (id);

--
-- Name: cb_members cb_members_community_id_tg_user_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_members
    ADD CONSTRAINT cb_members_community_id_tg_user_id_key UNIQUE (community_id, tg_user_id);

--
-- Name: cb_members cb_members_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_members
    ADD CONSTRAINT cb_members_pkey PRIMARY KEY (id);

--
-- Name: cb_mod_log cb_mod_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_mod_log
    ADD CONSTRAINT cb_mod_log_pkey PRIMARY KEY (id);

--
-- Name: cb_open_questions cb_open_questions_community_id_tg_message_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_open_questions
    ADD CONSTRAINT cb_open_questions_community_id_tg_message_id_key UNIQUE (community_id, tg_message_id);

--
-- Name: cb_open_questions cb_open_questions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_open_questions
    ADD CONSTRAINT cb_open_questions_pkey PRIMARY KEY (id);

--
-- Name: cb_open_questions cb_open_questions_share_token_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_open_questions
    ADD CONSTRAINT cb_open_questions_share_token_key UNIQUE (share_token);

--
-- Name: cb_order_events cb_order_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_order_events
    ADD CONSTRAINT cb_order_events_pkey PRIMARY KEY (id);

--
-- Name: cb_orders cb_orders_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_orders
    ADD CONSTRAINT cb_orders_pkey PRIMARY KEY (id);

--
-- Name: cb_question_answers cb_question_answers_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_question_answers
    ADD CONSTRAINT cb_question_answers_pkey PRIMARY KEY (id);

--
-- Name: cb_question_answers cb_question_answers_question_id_tg_message_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_question_answers
    ADD CONSTRAINT cb_question_answers_question_id_tg_message_id_key UNIQUE (question_id, tg_message_id);

--
-- Name: cb_question_visits cb_question_visits_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_question_visits
    ADD CONSTRAINT cb_question_visits_pkey PRIMARY KEY (question_id, tg_user_id);

--
-- Name: cb_reputation_events cb_reputation_events_community_id_from_user_id_to_user_id_d_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_reputation_events
    ADD CONSTRAINT cb_reputation_events_community_id_from_user_id_to_user_id_d_key UNIQUE (community_id, from_user_id, to_user_id, day);

--
-- Name: cb_reputation_events cb_reputation_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_reputation_events
    ADD CONSTRAINT cb_reputation_events_pkey PRIMARY KEY (id);

--
-- Name: cb_reviews cb_reviews_order_id_author_tg_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_reviews
    ADD CONSTRAINT cb_reviews_order_id_author_tg_key UNIQUE (order_id, author_tg);

--
-- Name: cb_reviews cb_reviews_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_reviews
    ADD CONSTRAINT cb_reviews_pkey PRIMARY KEY (id);

--
-- Name: cb_templates cb_templates_owner_id_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_templates
    ADD CONSTRAINT cb_templates_owner_id_key_key UNIQUE (owner_id, key);

--
-- Name: cb_templates cb_templates_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_templates
    ADD CONSTRAINT cb_templates_pkey PRIMARY KEY (id);

--
-- Name: cb_translations cb_translations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_translations
    ADD CONSTRAINT cb_translations_pkey PRIMARY KEY (key);

--
-- Name: cb_venture_applications cb_venture_applications_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_venture_applications
    ADD CONSTRAINT cb_venture_applications_pkey PRIMARY KEY (id);

--
-- Name: cb_venture_events cb_venture_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_venture_events
    ADD CONSTRAINT cb_venture_events_pkey PRIMARY KEY (id);

--
-- Name: cb_venture_milestones cb_venture_milestones_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_venture_milestones
    ADD CONSTRAINT cb_venture_milestones_pkey PRIMARY KEY (id);

--
-- Name: cb_venture_roles cb_venture_roles_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_venture_roles
    ADD CONSTRAINT cb_venture_roles_pkey PRIMARY KEY (id);

--
-- Name: cb_ventures cb_ventures_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_ventures
    ADD CONSTRAINT cb_ventures_pkey PRIMARY KEY (id);

--
-- Name: cb_verifications cb_verifications_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_verifications
    ADD CONSTRAINT cb_verifications_pkey PRIMARY KEY (id);

--
-- Name: cf_worker_pool cf_worker_pool_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cf_worker_pool
    ADD CONSTRAINT cf_worker_pool_pkey PRIMARY KEY (id);

--
-- Name: channel_checkups channel_checkups_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_checkups
    ADD CONSTRAINT channel_checkups_pkey PRIMARY KEY (id);

--
-- Name: channel_checkups channel_checkups_token_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_checkups
    ADD CONSTRAINT channel_checkups_token_key UNIQUE (token);

--
-- Name: channel_description_intents channel_description_intents_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_description_intents
    ADD CONSTRAINT channel_description_intents_pkey PRIMARY KEY (owner_id, channel_id);

--
-- Name: channel_description_plans channel_description_plans_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_description_plans
    ADD CONSTRAINT channel_description_plans_pkey PRIMARY KEY (owner_id, id);

--
-- Name: channel_description_probe_budget channel_description_probe_budget_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_description_probe_budget
    ADD CONSTRAINT channel_description_probe_budget_pkey PRIMARY KEY (owner_id, bot_id);

--
-- Name: channel_dm_routes channel_dm_routes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_dm_routes
    ADD CONSTRAINT channel_dm_routes_pkey PRIMARY KEY (bot_id, customer_id);

--
-- Name: channel_identity_history channel_identity_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_identity_history
    ADD CONSTRAINT channel_identity_history_pkey PRIMARY KEY (id);

--
-- Name: channel_member_history channel_member_history_owner_id_channel_id_captured_on_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_member_history
    ADD CONSTRAINT channel_member_history_owner_id_channel_id_captured_on_key UNIQUE (owner_id, channel_id, captured_on);

--
-- Name: channel_member_history channel_member_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_member_history
    ADD CONSTRAINT channel_member_history_pkey PRIMARY KEY (id);

--
-- Name: channel_members channel_members_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_members
    ADD CONSTRAINT channel_members_pkey PRIMARY KEY (channel_id, user_id);

--
-- Name: channel_scheduled_posts channel_scheduled_posts_owner_id_channel_id_slot_at_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_scheduled_posts
    ADD CONSTRAINT channel_scheduled_posts_owner_id_channel_id_slot_at_key UNIQUE (owner_id, channel_id, slot_at);

--
-- Name: channel_scheduled_posts channel_scheduled_posts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_scheduled_posts
    ADD CONSTRAINT channel_scheduled_posts_pkey PRIMARY KEY (id);

--
-- Name: channel_search_rankings channel_search_rankings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_search_rankings
    ADD CONSTRAINT channel_search_rankings_pkey PRIMARY KEY (id);

--
-- Name: channel_tracked_keywords channel_tracked_keywords_channel_id_keyword_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_tracked_keywords
    ADD CONSTRAINT channel_tracked_keywords_channel_id_keyword_key UNIQUE (channel_id, keyword);

--
-- Name: channel_tracked_keywords channel_tracked_keywords_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_tracked_keywords
    ADD CONSTRAINT channel_tracked_keywords_pkey PRIMARY KEY (id);

--
-- Name: chat_invite_state chat_invite_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_invite_state
    ADD CONSTRAINT chat_invite_state_pkey PRIMARY KEY (owner_id, chat_key);

--
-- Name: chat_warmup_log chat_warmup_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_warmup_log
    ADD CONSTRAINT chat_warmup_log_pkey PRIMARY KEY (id);

--
-- Name: chat_warmup_sessions chat_warmup_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_warmup_sessions
    ADD CONSTRAINT chat_warmup_sessions_pkey PRIMARY KEY (id);

--
-- Name: chatlist_folders chatlist_folders_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chatlist_folders
    ADD CONSTRAINT chatlist_folders_pkey PRIMARY KEY (id);

--
-- Name: client_profile_grants client_profile_grants_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.client_profile_grants
    ADD CONSTRAINT client_profile_grants_pkey PRIMARY KEY (telegram_user_id, owner_id);

--
-- Name: client_profiles client_profiles_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.client_profiles
    ADD CONSTRAINT client_profiles_pkey PRIMARY KEY (telegram_user_id);

--
-- Name: clone_adapt_history clone_adapt_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.clone_adapt_history
    ADD CONSTRAINT clone_adapt_history_pkey PRIMARY KEY (id);

--
-- Name: clusters clusters_owner_id_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.clusters
    ADD CONSTRAINT clusters_owner_id_name_key UNIQUE (owner_id, name);

--
-- Name: clusters clusters_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.clusters
    ADD CONSTRAINT clusters_pkey PRIMARY KEY (id);

--
-- Name: commission_ledger commission_ledger_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.commission_ledger
    ADD CONSTRAINT commission_ledger_pkey PRIMARY KEY (id);

--
-- Name: community_channels community_channels_node_id_tg_topic_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.community_channels
    ADD CONSTRAINT community_channels_node_id_tg_topic_id_key UNIQUE (node_id, tg_topic_id);

--
-- Name: community_channels community_channels_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.community_channels
    ADD CONSTRAINT community_channels_pkey PRIMARY KEY (id);

--
-- Name: community_node_members community_node_members_node_id_account_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.community_node_members
    ADD CONSTRAINT community_node_members_node_id_account_id_key UNIQUE (node_id, account_id);

--
-- Name: community_node_members community_node_members_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.community_node_members
    ADD CONSTRAINT community_node_members_pkey PRIMARY KEY (id);

--
-- Name: community_nodes community_nodes_owner_id_tg_chat_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.community_nodes
    ADD CONSTRAINT community_nodes_owner_id_tg_chat_id_key UNIQUE (owner_id, tg_chat_id);

--
-- Name: community_nodes community_nodes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.community_nodes
    ADD CONSTRAINT community_nodes_pkey PRIMARY KEY (id);

--
-- Name: competitors competitors_owner_id_username_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.competitors
    ADD CONSTRAINT competitors_owner_id_username_key UNIQUE (owner_id, username);

--
-- Name: competitors competitors_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.competitors
    ADD CONSTRAINT competitors_pkey PRIMARY KEY (id);

--
-- Name: compliance_audit compliance_audit_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.compliance_audit
    ADD CONSTRAINT compliance_audit_pkey PRIMARY KEY (id);

--
-- Name: consent_campaign_joins consent_campaign_joins_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.consent_campaign_joins
    ADD CONSTRAINT consent_campaign_joins_pkey PRIMARY KEY (campaign_id, user_id);

--
-- Name: consent_campaign_recipients consent_campaign_recipients_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.consent_campaign_recipients
    ADD CONSTRAINT consent_campaign_recipients_pkey PRIMARY KEY (owner_id, chat_id, user_id);

--
-- Name: consent_campaigns consent_campaigns_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.consent_campaigns
    ADD CONSTRAINT consent_campaigns_pkey PRIMARY KEY (id);

--
-- Name: consent_contacts consent_contacts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.consent_contacts
    ADD CONSTRAINT consent_contacts_pkey PRIMARY KEY (owner_id, target);

--
-- Name: contact_bulk_ops contact_bulk_ops_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_bulk_ops
    ADD CONSTRAINT contact_bulk_ops_pkey PRIMARY KEY (id);

--
-- Name: contact_conflicts contact_conflicts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_conflicts
    ADD CONSTRAINT contact_conflicts_pkey PRIMARY KEY (id);

--
-- Name: contact_crm_activity contact_crm_activity_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_crm_activity
    ADD CONSTRAINT contact_crm_activity_pkey PRIMARY KEY (id);

--
-- Name: contact_crm contact_crm_owner_id_contact_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_crm
    ADD CONSTRAINT contact_crm_owner_id_contact_id_key UNIQUE (owner_id, contact_id);

--
-- Name: contact_crm contact_crm_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_crm
    ADD CONSTRAINT contact_crm_pkey PRIMARY KEY (id);

--
-- Name: contact_export_jobs contact_export_jobs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_export_jobs
    ADD CONSTRAINT contact_export_jobs_pkey PRIMARY KEY (id);

--
-- Name: contact_group_members contact_group_members_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_group_members
    ADD CONSTRAINT contact_group_members_pkey PRIMARY KEY (group_id, contact_id);

--
-- Name: contact_groups contact_groups_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_groups
    ADD CONSTRAINT contact_groups_pkey PRIMARY KEY (id);

--
-- Name: contact_history contact_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_history
    ADD CONSTRAINT contact_history_pkey PRIMARY KEY (id);

--
-- Name: contact_identity_graph contact_identity_graph_owner_id_contact_id_identity_type_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_identity_graph
    ADD CONSTRAINT contact_identity_graph_owner_id_contact_id_identity_type_id_key UNIQUE (owner_id, contact_id, identity_type, identity_value);

--
-- Name: contact_identity_graph contact_identity_graph_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_identity_graph
    ADD CONSTRAINT contact_identity_graph_pkey PRIMARY KEY (id);

--
-- Name: contact_opt_out contact_opt_out_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_opt_out
    ADD CONSTRAINT contact_opt_out_pkey PRIMARY KEY (owner_id, target);

--
-- Name: contact_relationships contact_relationships_owner_id_contact_a_id_contact_b_id_re_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_relationships
    ADD CONSTRAINT contact_relationships_owner_id_contact_a_id_contact_b_id_re_key UNIQUE (owner_id, contact_a_id, contact_b_id, relationship_type);

--
-- Name: contact_relationships contact_relationships_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_relationships
    ADD CONSTRAINT contact_relationships_pkey PRIMARY KEY (id);

--
-- Name: contact_smart_tags contact_smart_tags_owner_id_contact_id_tag_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_smart_tags
    ADD CONSTRAINT contact_smart_tags_owner_id_contact_id_tag_key UNIQUE (owner_id, contact_id, tag);

--
-- Name: contact_smart_tags contact_smart_tags_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_smart_tags
    ADD CONSTRAINT contact_smart_tags_pkey PRIMARY KEY (id);

--
-- Name: contact_sources contact_sources_contact_id_account_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_sources
    ADD CONSTRAINT contact_sources_contact_id_account_id_key UNIQUE (contact_id, account_id);

--
-- Name: contact_sources contact_sources_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_sources
    ADD CONSTRAINT contact_sources_pkey PRIMARY KEY (id);

--
-- Name: contact_sync_log contact_sync_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_sync_log
    ADD CONSTRAINT contact_sync_log_pkey PRIMARY KEY (id);

--
-- Name: contact_sync_state contact_sync_state_owner_id_account_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_sync_state
    ADD CONSTRAINT contact_sync_state_owner_id_account_id_key UNIQUE (owner_id, account_id);

--
-- Name: contact_sync_state contact_sync_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_sync_state
    ADD CONSTRAINT contact_sync_state_pkey PRIMARY KEY (id);

--
-- Name: contact_versions contact_versions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_versions
    ADD CONSTRAINT contact_versions_pkey PRIMARY KEY (id);

--
-- Name: content_meshes content_meshes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.content_meshes
    ADD CONSTRAINT content_meshes_pkey PRIMARY KEY (id);

--
-- Name: content_performance content_performance_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.content_performance
    ADD CONSTRAINT content_performance_pkey PRIMARY KEY (id);

--
-- Name: copilot_feedback copilot_feedback_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.copilot_feedback
    ADD CONSTRAINT copilot_feedback_pkey PRIMARY KEY (id);

--
-- Name: crm_activity crm_activity_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_activity
    ADD CONSTRAINT crm_activity_pkey PRIMARY KEY (id);

--
-- Name: crm_aftercare_marks crm_aftercare_marks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_aftercare_marks
    ADD CONSTRAINT crm_aftercare_marks_pkey PRIMARY KEY (owner_id, contact_id, kind, ref);

--
-- Name: crm_big_leads crm_big_leads_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_big_leads
    ADD CONSTRAINT crm_big_leads_pkey PRIMARY KEY (owner_id, bot_id, chat_id);

--
-- Name: crm_contacts crm_contacts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_contacts
    ADD CONSTRAINT crm_contacts_pkey PRIMARY KEY (id);

--
-- Name: crm_deals crm_deals_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_deals
    ADD CONSTRAINT crm_deals_pkey PRIMARY KEY (id);

--
-- Name: crm_holdout_exposure crm_holdout_exposure_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_holdout_exposure
    ADD CONSTRAINT crm_holdout_exposure_pkey PRIMARY KEY (owner_id, feature, telegram_user_id);

--
-- Name: crm_inbound_alert_outbox crm_inbound_alert_outbox_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_inbound_alert_outbox
    ADD CONSTRAINT crm_inbound_alert_outbox_pkey PRIMARY KEY (owner_id);

--
-- Name: crm_life_events crm_life_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_life_events
    ADD CONSTRAINT crm_life_events_pkey PRIMARY KEY (owner_id, contact_id, kind);

--
-- Name: crm_links crm_links_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_links
    ADD CONSTRAINT crm_links_pkey PRIMARY KEY (endpoint_id, local_key);

--
-- Name: crm_morning_plans crm_morning_plans_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_morning_plans
    ADD CONSTRAINT crm_morning_plans_pkey PRIMARY KEY (owner_id);

--
-- Name: crm_pace_snaps crm_pace_snaps_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_pace_snaps
    ADD CONSTRAINT crm_pace_snaps_pkey PRIMARY KEY (owner_id, month, currency);

--
-- Name: crm_promise_scans crm_promise_scans_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_promise_scans
    ADD CONSTRAINT crm_promise_scans_pkey PRIMARY KEY (owner_id, contact_id);

--
-- Name: crm_promises crm_promises_owner_id_contact_id_fingerprint_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_promises
    ADD CONSTRAINT crm_promises_owner_id_contact_id_fingerprint_key UNIQUE (owner_id, contact_id, fingerprint);

--
-- Name: crm_promises crm_promises_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_promises
    ADD CONSTRAINT crm_promises_pkey PRIMARY KEY (id);

--
-- Name: crm_reply_nudges crm_reply_nudges_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_reply_nudges
    ADD CONSTRAINT crm_reply_nudges_pkey PRIMARY KEY (owner_id, source, conv_id);

--
-- Name: crm_sales_books crm_sales_books_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_sales_books
    ADD CONSTRAINT crm_sales_books_pkey PRIMARY KEY (owner_id, month);

--
-- Name: crm_settings crm_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_settings
    ADD CONSTRAINT crm_settings_pkey PRIMARY KEY (owner_id);

--
-- Name: crm_sites crm_sites_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_sites
    ADD CONSTRAINT crm_sites_pkey PRIMARY KEY (owner_id);

--
-- Name: crm_sites crm_sites_slug_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_sites
    ADD CONSTRAINT crm_sites_slug_key UNIQUE (slug);

--
-- Name: crm_stage_history crm_stage_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_stage_history
    ADD CONSTRAINT crm_stage_history_pkey PRIMARY KEY (id);

--
-- Name: crm_step_templates crm_step_templates_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_step_templates
    ADD CONSTRAINT crm_step_templates_pkey PRIMARY KEY (owner_id, situation);

--
-- Name: crm_weekly_digests crm_weekly_digests_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_weekly_digests
    ADD CONSTRAINT crm_weekly_digests_pkey PRIMARY KEY (owner_id);

--
-- Name: crm_wishes crm_wishes_owner_id_contact_id_fingerprint_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_wishes
    ADD CONSTRAINT crm_wishes_owner_id_contact_id_fingerprint_key UNIQUE (owner_id, contact_id, fingerprint);

--
-- Name: crm_wishes crm_wishes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_wishes
    ADD CONSTRAINT crm_wishes_pkey PRIMARY KEY (id);

--
-- Name: crosspost_links crosspost_links_owner_id_source_channel_id_target_channel_i_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crosspost_links
    ADD CONSTRAINT crosspost_links_owner_id_source_channel_id_target_channel_i_key UNIQUE (owner_id, source_channel_id, target_channel_id);

--
-- Name: crosspost_links crosspost_links_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crosspost_links
    ADD CONSTRAINT crosspost_links_pkey PRIMARY KEY (id);

--
-- Name: daughter_groups daughter_groups_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.daughter_groups
    ADD CONSTRAINT daughter_groups_pkey PRIMARY KEY (id);

--
-- Name: deal_pact_drafts deal_pact_drafts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.deal_pact_drafts
    ADD CONSTRAINT deal_pact_drafts_pkey PRIMARY KEY (token);

--
-- Name: deal_pacts deal_pacts_owner_id_contact_id_fingerprint_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.deal_pacts
    ADD CONSTRAINT deal_pacts_owner_id_contact_id_fingerprint_key UNIQUE (owner_id, contact_id, fingerprint);

--
-- Name: deal_pacts deal_pacts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.deal_pacts
    ADD CONSTRAINT deal_pacts_pkey PRIMARY KEY (id);

--
-- Name: deal_pacts deal_pacts_token_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.deal_pacts
    ADD CONSTRAINT deal_pacts_token_key UNIQUE (token);

--
-- Name: deep_link_visits deep_link_visits_link_id_user_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.deep_link_visits
    ADD CONSTRAINT deep_link_visits_link_id_user_id_key UNIQUE (link_id, user_id);

--
-- Name: deep_link_visits deep_link_visits_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.deep_link_visits
    ADD CONSTRAINT deep_link_visits_pkey PRIMARY KEY (id);

--
-- Name: deploy_log deploy_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.deploy_log
    ADD CONSTRAINT deploy_log_pkey PRIMARY KEY (id);

--
-- Name: device_pairings device_pairings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.device_pairings
    ADD CONSTRAINT device_pairings_pkey PRIMARY KEY (id);

--
-- Name: direct_invite_contracts direct_invite_contracts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.direct_invite_contracts
    ADD CONSTRAINT direct_invite_contracts_pkey PRIMARY KEY (id);

--
-- Name: direct_invite_events direct_invite_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.direct_invite_events
    ADD CONSTRAINT direct_invite_events_pkey PRIMARY KEY (contract_id, seq);

--
-- Name: discovered_bots discovered_bots_owner_id_username_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.discovered_bots
    ADD CONSTRAINT discovered_bots_owner_id_username_key UNIQUE (owner_id, username);

--
-- Name: discovered_bots discovered_bots_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.discovered_bots
    ADD CONSTRAINT discovered_bots_pkey PRIMARY KEY (id);

--
-- Name: dm_campaign_log dm_campaign_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.dm_campaign_log
    ADD CONSTRAINT dm_campaign_log_pkey PRIMARY KEY (id);

--
-- Name: dm_campaigns dm_campaigns_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.dm_campaigns
    ADD CONSTRAINT dm_campaigns_pkey PRIMARY KEY (id);

--
-- Name: ecosystem_bots ecosystem_bots_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ecosystem_bots
    ADD CONSTRAINT ecosystem_bots_pkey PRIMARY KEY (ecosystem_id, bot_id);

--
-- Name: ecosystem_channels ecosystem_channels_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ecosystem_channels
    ADD CONSTRAINT ecosystem_channels_pkey PRIMARY KEY (ecosystem_id, channel_id);

--
-- Name: ecosystem_dna ecosystem_dna_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ecosystem_dna
    ADD CONSTRAINT ecosystem_dna_pkey PRIMARY KEY (id);

--
-- Name: ecosystem_drift_log ecosystem_drift_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ecosystem_drift_log
    ADD CONSTRAINT ecosystem_drift_log_pkey PRIMARY KEY (id);

--
-- Name: ecosystem_events ecosystem_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ecosystem_events
    ADD CONSTRAINT ecosystem_events_pkey PRIMARY KEY (id);

--
-- Name: ecosystem_global_presence ecosystem_global_presence_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ecosystem_global_presence
    ADD CONSTRAINT ecosystem_global_presence_pkey PRIMARY KEY (ecosystem_id, plan_id);

--
-- Name: ecosystem_members ecosystem_members_ecosystem_id_object_type_object_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ecosystem_members
    ADD CONSTRAINT ecosystem_members_ecosystem_id_object_type_object_id_key UNIQUE (ecosystem_id, object_type, object_id);

--
-- Name: ecosystem_members ecosystem_members_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ecosystem_members
    ADD CONSTRAINT ecosystem_members_pkey PRIMARY KEY (id);

--
-- Name: ecosystems ecosystems_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ecosystems
    ADD CONSTRAINT ecosystems_pkey PRIMARY KEY (id);

--
-- Name: entity_behavioral_score entity_behavioral_score_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.entity_behavioral_score
    ADD CONSTRAINT entity_behavioral_score_pkey PRIMARY KEY (owner_id, entity_type, entity_id);

--
-- Name: entity_follow_events entity_follow_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.entity_follow_events
    ADD CONSTRAINT entity_follow_events_pkey PRIMARY KEY (id);

--
-- Name: entity_follows entity_follows_owner_id_entity_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.entity_follows
    ADD CONSTRAINT entity_follows_owner_id_entity_id_key UNIQUE (owner_id, entity_id);

--
-- Name: entity_follows entity_follows_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.entity_follows
    ADD CONSTRAINT entity_follows_pkey PRIMARY KEY (id);

--
-- Name: entity_last_known entity_last_known_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.entity_last_known
    ADD CONSTRAINT entity_last_known_pkey PRIMARY KEY (entity_id);

--
-- Name: entity_name_history entity_name_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.entity_name_history
    ADD CONSTRAINT entity_name_history_pkey PRIMARY KEY (id);

--
-- Name: entity_radar_stats entity_radar_stats_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.entity_radar_stats
    ADD CONSTRAINT entity_radar_stats_pkey PRIMARY KEY (entity_id);

--
-- Name: error_reports error_reports_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.error_reports
    ADD CONSTRAINT error_reports_pkey PRIMARY KEY (id);

--
-- Name: executor_lease executor_lease_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.executor_lease
    ADD CONSTRAINT executor_lease_pkey PRIMARY KEY (id);

--
-- Name: experiment_assignments experiment_assignments_bot_id_user_id_experiment_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.experiment_assignments
    ADD CONSTRAINT experiment_assignments_bot_id_user_id_experiment_id_key UNIQUE (bot_id, user_id, experiment_id);

--
-- Name: experiment_assignments experiment_assignments_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.experiment_assignments
    ADD CONSTRAINT experiment_assignments_pkey PRIMARY KEY (id);

--
-- Name: experiment_variants experiment_variants_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.experiment_variants
    ADD CONSTRAINT experiment_variants_pkey PRIMARY KEY (id);

--
-- Name: experiments experiments_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.experiments
    ADD CONSTRAINT experiments_pkey PRIMARY KEY (id);

--
-- Name: factory_launch_receipts factory_launch_receipts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.factory_launch_receipts
    ADD CONSTRAINT factory_launch_receipts_pkey PRIMARY KEY (owner_id, request_id);

--
-- Name: farm_account_pace farm_account_pace_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_account_pace
    ADD CONSTRAINT farm_account_pace_pkey PRIMARY KEY (acc_id, kind);

--
-- Name: farm_catalogue_bookmarks farm_catalogue_bookmarks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_catalogue_bookmarks
    ADD CONSTRAINT farm_catalogue_bookmarks_pkey PRIMARY KEY (owner_id, resource_id);

--
-- Name: farm_create_jobs farm_create_jobs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_create_jobs
    ADD CONSTRAINT farm_create_jobs_pkey PRIMARY KEY (id);

--
-- Name: farm_digest_log farm_digest_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_digest_log
    ADD CONSTRAINT farm_digest_log_pkey PRIMARY KEY (owner_id, day);

--
-- Name: farm_order_items farm_order_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_order_items
    ADD CONSTRAINT farm_order_items_pkey PRIMARY KEY (id);

--
-- Name: farm_order_recipients farm_order_recipients_order_id_username_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_order_recipients
    ADD CONSTRAINT farm_order_recipients_order_id_username_key UNIQUE (order_id, username);

--
-- Name: farm_order_recipients farm_order_recipients_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_order_recipients
    ADD CONSTRAINT farm_order_recipients_pkey PRIMARY KEY (id);

--
-- Name: farm_orders farm_orders_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_orders
    ADD CONSTRAINT farm_orders_pkey PRIMARY KEY (id);

--
-- Name: farm_post_log farm_post_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_post_log
    ADD CONSTRAINT farm_post_log_pkey PRIMARY KEY (id);

--
-- Name: farm_post_log farm_post_log_resource_id_slot_at_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_post_log
    ADD CONSTRAINT farm_post_log_resource_id_slot_at_key UNIQUE (resource_id, slot_at);

--
-- Name: farm_profiles farm_profiles_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_profiles
    ADD CONSTRAINT farm_profiles_pkey PRIMARY KEY (id);

--
-- Name: farm_resources farm_resources_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_resources
    ADD CONSTRAINT farm_resources_pkey PRIMARY KEY (id);

--
-- Name: farm_templates farm_templates_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_templates
    ADD CONSTRAINT farm_templates_pkey PRIMARY KEY (id);

--
-- Name: fleet_pacing_events fleet_pacing_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fleet_pacing_events
    ADD CONSTRAINT fleet_pacing_events_pkey PRIMARY KEY (id);

--
-- Name: fleet_safety fleet_safety_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fleet_safety
    ADD CONSTRAINT fleet_safety_pkey PRIMARY KEY (owner_id);

--
-- Name: flow_definitions flow_definitions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.flow_definitions
    ADD CONSTRAINT flow_definitions_pkey PRIMARY KEY (id);

--
-- Name: flow_runs flow_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.flow_runs
    ADD CONSTRAINT flow_runs_pkey PRIMARY KEY (id);

--
-- Name: free_op_usage free_op_usage_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.free_op_usage
    ADD CONSTRAINT free_op_usage_pkey PRIMARY KEY (owner_id, month);

--
-- Name: funnel_steps funnel_steps_funnel_id_step_order_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.funnel_steps
    ADD CONSTRAINT funnel_steps_funnel_id_step_order_key UNIQUE (funnel_id, step_order);

--
-- Name: funnel_steps funnel_steps_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.funnel_steps
    ADD CONSTRAINT funnel_steps_pkey PRIMARY KEY (id);

--
-- Name: funnel_subscriptions funnel_subscriptions_funnel_id_user_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.funnel_subscriptions
    ADD CONSTRAINT funnel_subscriptions_funnel_id_user_id_key UNIQUE (funnel_id, user_id);

--
-- Name: funnel_subscriptions funnel_subscriptions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.funnel_subscriptions
    ADD CONSTRAINT funnel_subscriptions_pkey PRIMARY KEY (id);

--
-- Name: funnels funnels_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.funnels
    ADD CONSTRAINT funnels_pkey PRIMARY KEY (id);

--
-- Name: fx_rates fx_rates_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fx_rates
    ADD CONSTRAINT fx_rates_pkey PRIMARY KEY (currency);

--
-- Name: geo_channel_series geo_channel_series_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geo_channel_series
    ADD CONSTRAINT geo_channel_series_pkey PRIMARY KEY (owner_id, family);

--
-- Name: geo_project_bindings geo_project_bindings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geo_project_bindings
    ADD CONSTRAINT geo_project_bindings_pkey PRIMARY KEY (project_id, address);

--
-- Name: geo_project_events geo_project_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geo_project_events
    ADD CONSTRAINT geo_project_events_pkey PRIMARY KEY (id);

--
-- Name: geo_project_plans geo_project_plans_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geo_project_plans
    ADD CONSTRAINT geo_project_plans_pkey PRIMARY KEY (id);

--
-- Name: geo_project_versions geo_project_versions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geo_project_versions
    ADD CONSTRAINT geo_project_versions_pkey PRIMARY KEY (project_id, version_no);

--
-- Name: geo_projects geo_projects_owner_id_request_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geo_projects
    ADD CONSTRAINT geo_projects_owner_id_request_key_key UNIQUE (owner_id, request_key);

--
-- Name: geo_projects geo_projects_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geo_projects
    ADD CONSTRAINT geo_projects_pkey PRIMARY KEY (id);

--
-- Name: ghost_action_log ghost_action_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ghost_action_log
    ADD CONSTRAINT ghost_action_log_pkey PRIMARY KEY (id);

--
-- Name: ghost_profiles ghost_profiles_owner_id_account_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ghost_profiles
    ADD CONSTRAINT ghost_profiles_owner_id_account_id_key UNIQUE (owner_id, account_id);

--
-- Name: ghost_profiles ghost_profiles_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ghost_profiles
    ADD CONSTRAINT ghost_profiles_pkey PRIMARY KEY (id);

--
-- Name: gift_inventory gift_inventory_account_id_gift_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_inventory
    ADD CONSTRAINT gift_inventory_account_id_gift_id_key UNIQUE (account_id, gift_id);

--
-- Name: gift_inventory gift_inventory_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_inventory
    ADD CONSTRAINT gift_inventory_pkey PRIMARY KEY (id);

--
-- Name: gift_recipients gift_recipients_owner_id_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_recipients
    ADD CONSTRAINT gift_recipients_owner_id_name_key UNIQUE (owner_id, name);

--
-- Name: gift_recipients gift_recipients_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_recipients
    ADD CONSTRAINT gift_recipients_pkey PRIMARY KEY (id);

--
-- Name: gift_transfer_items gift_transfer_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_transfer_items
    ADD CONSTRAINT gift_transfer_items_pkey PRIMARY KEY (id);

--
-- Name: gift_transfer_items gift_transfer_items_plan_id_inventory_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_transfer_items
    ADD CONSTRAINT gift_transfer_items_plan_id_inventory_id_key UNIQUE (plan_id, inventory_id);

--
-- Name: gift_transfer_ops gift_transfer_ops_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_transfer_ops
    ADD CONSTRAINT gift_transfer_ops_pkey PRIMARY KEY (id);

--
-- Name: gift_transfer_plans gift_transfer_plans_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_transfer_plans
    ADD CONSTRAINT gift_transfer_plans_pkey PRIMARY KEY (id);

--
-- Name: gift_transfer_reports gift_transfer_reports_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_transfer_reports
    ADD CONSTRAINT gift_transfer_reports_pkey PRIMARY KEY (id);

--
-- Name: global_presence_plans global_presence_plans_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.global_presence_plans
    ADD CONSTRAINT global_presence_plans_pkey PRIMARY KEY (id);

--
-- Name: global_presence_targets global_presence_targets_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.global_presence_targets
    ADD CONSTRAINT global_presence_targets_pkey PRIMARY KEY (id);

--
-- Name: graph_edges graph_edges_from_node_to_node_edge_type_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.graph_edges
    ADD CONSTRAINT graph_edges_from_node_to_node_edge_type_key UNIQUE (from_node, to_node, edge_type);

--
-- Name: graph_edges graph_edges_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.graph_edges
    ADD CONSTRAINT graph_edges_pkey PRIMARY KEY (id);

--
-- Name: graph_nodes graph_nodes_entity_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.graph_nodes
    ADD CONSTRAINT graph_nodes_entity_id_key UNIQUE (entity_id);

--
-- Name: graph_nodes graph_nodes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.graph_nodes
    ADD CONSTRAINT graph_nodes_pkey PRIMARY KEY (id);

--
-- Name: growth_actions growth_actions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_actions
    ADD CONSTRAINT growth_actions_pkey PRIMARY KEY (id);

--
-- Name: growth_asset_goals growth_asset_goals_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_asset_goals
    ADD CONSTRAINT growth_asset_goals_pkey PRIMARY KEY (id);

--
-- Name: growth_content_seeds growth_content_seeds_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_content_seeds
    ADD CONSTRAINT growth_content_seeds_pkey PRIMARY KEY (id);

--
-- Name: growth_goals growth_goals_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_goals
    ADD CONSTRAINT growth_goals_pkey PRIMARY KEY (id);

--
-- Name: growth_reports growth_reports_goal_id_report_date_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_reports
    ADD CONSTRAINT growth_reports_goal_id_report_date_key UNIQUE (goal_id, report_date);

--
-- Name: growth_reports growth_reports_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_reports
    ADD CONSTRAINT growth_reports_pkey PRIMARY KEY (id);

--
-- Name: growth_schedule growth_schedule_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_schedule
    ADD CONSTRAINT growth_schedule_pkey PRIMARY KEY (id);

--
-- Name: growth_settings growth_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_settings
    ADD CONSTRAINT growth_settings_pkey PRIMARY KEY (user_id);

--
-- Name: guard_captcha_pending guard_captcha_pending_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.guard_captcha_pending
    ADD CONSTRAINT guard_captcha_pending_pkey PRIMARY KEY (chat_id, user_id);

--
-- Name: guard_chats guard_chats_chat_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.guard_chats
    ADD CONSTRAINT guard_chats_chat_id_key UNIQUE (chat_id);

--
-- Name: guard_chats guard_chats_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.guard_chats
    ADD CONSTRAINT guard_chats_pkey PRIMARY KEY (id);

--
-- Name: guard_service_messages guard_service_messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.guard_service_messages
    ADD CONSTRAINT guard_service_messages_pkey PRIMARY KEY (chat_id, message_id);

--
-- Name: guard_warnings guard_warnings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.guard_warnings
    ADD CONSTRAINT guard_warnings_pkey PRIMARY KEY (chat_id, user_id);

--
-- Name: host_offerings host_offerings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.host_offerings
    ADD CONSTRAINT host_offerings_pkey PRIMARY KEY (id);

--
-- Name: host_rentals host_rentals_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.host_rentals
    ADD CONSTRAINT host_rentals_pkey PRIMARY KEY (id);

--
-- Name: host_server_access host_server_access_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.host_server_access
    ADD CONSTRAINT host_server_access_pkey PRIMARY KEY (user_id);

--
-- Name: immunity_policy immunity_policy_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.immunity_policy
    ADD CONSTRAINT immunity_policy_pkey PRIMARY KEY (id);

--
-- Name: immunity_rules immunity_rules_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.immunity_rules
    ADD CONSTRAINT immunity_rules_pkey PRIMARY KEY (id);

--
-- Name: immunity_signatures immunity_signatures_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.immunity_signatures
    ADD CONSTRAINT immunity_signatures_pkey PRIMARY KEY (signature, owner_id);

--
-- Name: inactivity_alerts_sent inactivity_alerts_sent_bot_id_chat_id_rule_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.inactivity_alerts_sent
    ADD CONSTRAINT inactivity_alerts_sent_bot_id_chat_id_rule_id_key UNIQUE (bot_id, chat_id, rule_id);

--
-- Name: inactivity_alerts_sent inactivity_alerts_sent_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.inactivity_alerts_sent
    ADD CONSTRAINT inactivity_alerts_sent_pkey PRIMARY KEY (id);

--
-- Name: inbox_messages inbox_messages_account_id_peer_user_id_msg_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.inbox_messages
    ADD CONSTRAINT inbox_messages_account_id_peer_user_id_msg_id_key UNIQUE (account_id, peer_user_id, msg_id);

--
-- Name: inbox_messages inbox_messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.inbox_messages
    ADD CONSTRAINT inbox_messages_pkey PRIMARY KEY (id);

--
-- Name: infra_memory_accounts infra_memory_accounts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.infra_memory_accounts
    ADD CONSTRAINT infra_memory_accounts_pkey PRIMARY KEY (account_id, action_type);

--
-- Name: infra_memory_proxies infra_memory_proxies_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.infra_memory_proxies
    ADD CONSTRAINT infra_memory_proxies_pkey PRIMARY KEY (proxy_url, action_type);

--
-- Name: infra_pressure_cache infra_pressure_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.infra_pressure_cache
    ADD CONSTRAINT infra_pressure_cache_pkey PRIMARY KEY (owner_id);

--
-- Name: infrastructure_alerts infrastructure_alerts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.infrastructure_alerts
    ADD CONSTRAINT infrastructure_alerts_pkey PRIMARY KEY (id);

--
-- Name: instagram_accounts instagram_accounts_instagram_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_accounts
    ADD CONSTRAINT instagram_accounts_instagram_id_key UNIQUE (instagram_id);

--
-- Name: instagram_accounts instagram_accounts_owner_id_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_accounts
    ADD CONSTRAINT instagram_accounts_owner_id_id_key UNIQUE (owner_id, id);

--
-- Name: instagram_accounts instagram_accounts_owner_id_username_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_accounts
    ADD CONSTRAINT instagram_accounts_owner_id_username_key UNIQUE (owner_id, username);

--
-- Name: instagram_accounts instagram_accounts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_accounts
    ADD CONSTRAINT instagram_accounts_pkey PRIMARY KEY (id);

--
-- Name: instagram_contact_segments instagram_contact_segments_owner_id_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_contact_segments
    ADD CONSTRAINT instagram_contact_segments_owner_id_id_key UNIQUE (owner_id, id);

--
-- Name: instagram_contact_segments instagram_contact_segments_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_contact_segments
    ADD CONSTRAINT instagram_contact_segments_pkey PRIMARY KEY (id);

--
-- Name: instagram_crm_activity instagram_crm_activity_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_crm_activity
    ADD CONSTRAINT instagram_crm_activity_pkey PRIMARY KEY (id);

--
-- Name: instagram_messages instagram_messages_owner_id_request_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_messages
    ADD CONSTRAINT instagram_messages_owner_id_request_id_key UNIQUE (owner_id, request_id);

--
-- Name: instagram_messages instagram_messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_messages
    ADD CONSTRAINT instagram_messages_pkey PRIMARY KEY (id);

--
-- Name: instagram_messages instagram_messages_remote_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_messages
    ADD CONSTRAINT instagram_messages_remote_id_key UNIQUE (remote_id);

--
-- Name: instagram_oauth_states instagram_oauth_states_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_oauth_states
    ADD CONSTRAINT instagram_oauth_states_pkey PRIMARY KEY (state_hash);

--
-- Name: instagram_sync_requests instagram_sync_requests_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_sync_requests
    ADD CONSTRAINT instagram_sync_requests_pkey PRIMARY KEY (owner_id, request_id);

--
-- Name: instagram_sync_runs instagram_sync_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_sync_runs
    ADD CONSTRAINT instagram_sync_runs_pkey PRIMARY KEY (op_id);

--
-- Name: instagram_sync_state instagram_sync_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_sync_state
    ADD CONSTRAINT instagram_sync_state_pkey PRIMARY KEY (owner_id, account_id);

--
-- Name: instagram_templates instagram_templates_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_templates
    ADD CONSTRAINT instagram_templates_pkey PRIMARY KEY (id);

--
-- Name: instagram_threads instagram_threads_account_id_peer_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_threads
    ADD CONSTRAINT instagram_threads_account_id_peer_id_key UNIQUE (account_id, peer_id);

--
-- Name: instagram_threads instagram_threads_owner_id_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_threads
    ADD CONSTRAINT instagram_threads_owner_id_id_key UNIQUE (owner_id, id);

--
-- Name: instagram_threads instagram_threads_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_threads
    ADD CONSTRAINT instagram_threads_pkey PRIMARY KEY (id);

--
-- Name: integration_events integration_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_events
    ADD CONSTRAINT integration_events_pkey PRIMARY KEY (id);

--
-- Name: intent_operation_links intent_operation_links_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.intent_operation_links
    ADD CONSTRAINT intent_operation_links_pkey PRIMARY KEY (intent_id, op_id);

--
-- Name: intents intents_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.intents
    ADD CONSTRAINT intents_pkey PRIMARY KEY (id);

--
-- Name: invite_overflow_channels invite_overflow_channels_owner_id_chain_key_channel_ref_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.invite_overflow_channels
    ADD CONSTRAINT invite_overflow_channels_owner_id_chain_key_channel_ref_key UNIQUE (owner_id, chain_key, channel_ref);

--
-- Name: invite_overflow_channels invite_overflow_channels_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.invite_overflow_channels
    ADD CONSTRAINT invite_overflow_channels_pkey PRIMARY KEY (id);

--
-- Name: invite_target_log invite_target_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.invite_target_log
    ADD CONSTRAINT invite_target_log_pkey PRIMARY KEY (owner_id, group_key, target);

--
-- Name: keyword_hits keyword_hits_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.keyword_hits
    ADD CONSTRAINT keyword_hits_pkey PRIMARY KEY (id);

--
-- Name: keyword_hits keyword_hits_watcher_id_message_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.keyword_hits
    ADD CONSTRAINT keyword_hits_watcher_id_message_id_key UNIQUE (watcher_id, message_id);

--
-- Name: keyword_stats keyword_stats_bot_id_keyword_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.keyword_stats
    ADD CONSTRAINT keyword_stats_bot_id_keyword_key UNIQUE (bot_id, keyword);

--
-- Name: keyword_stats keyword_stats_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.keyword_stats
    ADD CONSTRAINT keyword_stats_pkey PRIMARY KEY (id);

--
-- Name: keyword_watchers keyword_watchers_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.keyword_watchers
    ADD CONSTRAINT keyword_watchers_pkey PRIMARY KEY (id);

--
-- Name: lead_actions lead_actions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_actions
    ADD CONSTRAINT lead_actions_pkey PRIMARY KEY (id);

--
-- Name: lead_batches lead_batches_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_batches
    ADD CONSTRAINT lead_batches_pkey PRIMARY KEY (id);

--
-- Name: lead_templates lead_templates_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_templates
    ADD CONSTRAINT lead_templates_pkey PRIMARY KEY (id);

--
-- Name: linked_platform_users linked_platform_users_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.linked_platform_users
    ADD CONSTRAINT linked_platform_users_pkey PRIMARY KEY (owner_id_a, owner_id_b);

--
-- Name: llm_cooldowns llm_cooldowns_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.llm_cooldowns
    ADD CONSTRAINT llm_cooldowns_pkey PRIMARY KEY (key);

--
-- Name: llm_owner_usage llm_owner_usage_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.llm_owner_usage
    ADD CONSTRAINT llm_owner_usage_pkey PRIMARY KEY (day, owner_id, task);

--
-- Name: llm_usage llm_usage_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.llm_usage
    ADD CONSTRAINT llm_usage_pkey PRIMARY KEY (day, provider);

--
-- Name: managed_bots managed_bots_bot_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_bots
    ADD CONSTRAINT managed_bots_bot_id_key UNIQUE (bot_id);

--
-- Name: managed_bots managed_bots_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_bots
    ADD CONSTRAINT managed_bots_pkey PRIMARY KEY (id);

--
-- Name: managed_bots managed_bots_token_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_bots
    ADD CONSTRAINT managed_bots_token_key UNIQUE (token);

--
-- Name: managed_channels managed_channels_owner_id_channel_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_channels
    ADD CONSTRAINT managed_channels_owner_id_channel_id_key UNIQUE (owner_id, channel_id);

--
-- Name: managed_channels managed_channels_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.managed_channels
    ADD CONSTRAINT managed_channels_pkey PRIMARY KEY (id);

--
-- Name: media_uploads media_uploads_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.media_uploads
    ADD CONSTRAINT media_uploads_pkey PRIMARY KEY (token);

--
-- Name: memory_settings memory_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.memory_settings
    ADD CONSTRAINT memory_settings_pkey PRIMARY KEY (bot_id);

--
-- Name: mesh_queue mesh_queue_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mesh_queue
    ADD CONSTRAINT mesh_queue_pkey PRIMARY KEY (id);

--
-- Name: mesh_targets mesh_targets_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mesh_targets
    ADD CONSTRAINT mesh_targets_pkey PRIMARY KEY (id);

--
-- Name: message_templates message_templates_owner_id_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.message_templates
    ADD CONSTRAINT message_templates_owner_id_name_key UNIQUE (owner_id, name);

--
-- Name: message_templates message_templates_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.message_templates
    ADD CONSTRAINT message_templates_pkey PRIMARY KEY (id);

--
-- Name: mirror_bots mirror_bots_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mirror_bots
    ADD CONSTRAINT mirror_bots_pkey PRIMARY KEY (id);

--
-- Name: mp_audit_log mp_audit_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_audit_log
    ADD CONSTRAINT mp_audit_log_pkey PRIMARY KEY (id);

--
-- Name: mp_credits mp_credits_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_credits
    ADD CONSTRAINT mp_credits_pkey PRIMARY KEY (user_id);

--
-- Name: mp_favorites mp_favorites_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_favorites
    ADD CONSTRAINT mp_favorites_pkey PRIMARY KEY (user_id, service_id);

--
-- Name: mp_order_messages mp_order_messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_order_messages
    ADD CONSTRAINT mp_order_messages_pkey PRIMARY KEY (id);

--
-- Name: mp_orders mp_orders_pay_ref_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_orders
    ADD CONSTRAINT mp_orders_pay_ref_key UNIQUE (pay_ref);

--
-- Name: mp_orders mp_orders_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_orders
    ADD CONSTRAINT mp_orders_pkey PRIMARY KEY (id);

--
-- Name: mp_payouts mp_payouts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_payouts
    ADD CONSTRAINT mp_payouts_pkey PRIMARY KEY (id);

--
-- Name: mp_provider_api_keys mp_provider_api_keys_key_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_provider_api_keys
    ADD CONSTRAINT mp_provider_api_keys_key_hash_key UNIQUE (key_hash);

--
-- Name: mp_provider_api_keys mp_provider_api_keys_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_provider_api_keys
    ADD CONSTRAINT mp_provider_api_keys_pkey PRIMARY KEY (id);

--
-- Name: mp_providers mp_providers_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_providers
    ADD CONSTRAINT mp_providers_pkey PRIMARY KEY (id);

--
-- Name: mp_providers mp_providers_slug_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_providers
    ADD CONSTRAINT mp_providers_slug_key UNIQUE (slug);

--
-- Name: mp_reviews mp_reviews_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_reviews
    ADD CONSTRAINT mp_reviews_pkey PRIMARY KEY (order_id);

--
-- Name: mp_services mp_services_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_services
    ADD CONSTRAINT mp_services_pkey PRIMARY KEY (id);

--
-- Name: mp_stock_items mp_stock_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_stock_items
    ADD CONSTRAINT mp_stock_items_pkey PRIMARY KEY (id);

--
-- Name: narrative_campaigns narrative_campaigns_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.narrative_campaigns
    ADD CONSTRAINT narrative_campaigns_pkey PRIMARY KEY (id);

--
-- Name: narrative_posts narrative_posts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.narrative_posts
    ADD CONSTRAINT narrative_posts_pkey PRIMARY KEY (id);

--
-- Name: network_edges network_edges_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.network_edges
    ADD CONSTRAINT network_edges_pkey PRIMARY KEY (id);

--
-- Name: network_instances network_instances_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.network_instances
    ADD CONSTRAINT network_instances_pkey PRIMARY KEY (id);

--
-- Name: network_nodes network_nodes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.network_nodes
    ADD CONSTRAINT network_nodes_pkey PRIMARY KEY (id);

--
-- Name: network_templates network_templates_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.network_templates
    ADD CONSTRAINT network_templates_pkey PRIMARY KEY (id);

--
-- Name: niche_asset_actions niche_asset_actions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.niche_asset_actions
    ADD CONSTRAINT niche_asset_actions_pkey PRIMARY KEY (id);

--
-- Name: niche_assets niche_assets_owner_id_tg_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.niche_assets
    ADD CONSTRAINT niche_assets_owner_id_tg_id_key UNIQUE (owner_id, tg_id);

--
-- Name: niche_assets niche_assets_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.niche_assets
    ADD CONSTRAINT niche_assets_pkey PRIMARY KEY (id);

--
-- Name: niche_campaigns niche_campaigns_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.niche_campaigns
    ADD CONSTRAINT niche_campaigns_pkey PRIMARY KEY (id);

--
-- Name: niche_growth_targets niche_growth_targets_owner_id_group_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.niche_growth_targets
    ADD CONSTRAINT niche_growth_targets_owner_id_group_id_key UNIQUE (owner_id, group_id);

--
-- Name: niche_growth_targets niche_growth_targets_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.niche_growth_targets
    ADD CONSTRAINT niche_growth_targets_pkey PRIMARY KEY (id);

--
-- Name: notary_observations notary_observations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notary_observations
    ADD CONSTRAINT notary_observations_pkey PRIMARY KEY (id);

--
-- Name: notary_watches notary_watches_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notary_watches
    ADD CONSTRAINT notary_watches_pkey PRIMARY KEY (id);

--
-- Name: notification_dedup notification_dedup_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notification_dedup
    ADD CONSTRAINT notification_dedup_pkey PRIMARY KEY (user_id, dedup_key);

--
-- Name: notification_feed notification_feed_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notification_feed
    ADD CONSTRAINT notification_feed_pkey PRIMARY KEY (id);

--
-- Name: notification_held notification_held_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notification_held
    ADD CONSTRAINT notification_held_pkey PRIMARY KEY (id);

--
-- Name: notification_outbox notification_outbox_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notification_outbox
    ADD CONSTRAINT notification_outbox_pkey PRIMARY KEY (id);

--
-- Name: notification_settings notification_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notification_settings
    ADD CONSTRAINT notification_settings_pkey PRIMARY KEY (user_id);

--
-- Name: notification_topic_settings notification_topic_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notification_topic_settings
    ADD CONSTRAINT notification_topic_settings_pkey PRIMARY KEY (owner_id);

--
-- Name: notification_topic_threads notification_topic_threads_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notification_topic_threads
    ADD CONSTRAINT notification_topic_threads_pkey PRIMARY KEY (owner_id, chat_id, topic_key);

--
-- Name: observation_state observation_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.observation_state
    ADD CONSTRAINT observation_state_pkey PRIMARY KEY (keyword_id, entity_id, account_id);

--
-- Name: onboarding_goals onboarding_goals_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.onboarding_goals
    ADD CONSTRAINT onboarding_goals_pkey PRIMARY KEY (owner_id);

--
-- Name: onboarding_progress onboarding_progress_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.onboarding_progress
    ADD CONSTRAINT onboarding_progress_pkey PRIMARY KEY (owner_id);

--
-- Name: onboarding_step_log onboarding_step_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.onboarding_step_log
    ADD CONSTRAINT onboarding_step_log_pkey PRIMARY KEY (owner_id, step_id);

--
-- Name: op_circuit_breaker op_circuit_breaker_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.op_circuit_breaker
    ADD CONSTRAINT op_circuit_breaker_pkey PRIMARY KEY (owner_id);

--
-- Name: op_telemetry op_telemetry_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.op_telemetry
    ADD CONSTRAINT op_telemetry_pkey PRIMARY KEY (id);

--
-- Name: operation_audit operation_audit_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.operation_audit
    ADD CONSTRAINT operation_audit_pkey PRIMARY KEY (id);

--
-- Name: operation_log operation_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.operation_log
    ADD CONSTRAINT operation_log_pkey PRIMARY KEY (id);

--
-- Name: operation_queue operation_queue_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.operation_queue
    ADD CONSTRAINT operation_queue_pkey PRIMARY KEY (id);

--
-- Name: organism_events organism_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organism_events
    ADD CONSTRAINT organism_events_pkey PRIMARY KEY (id);

--
-- Name: organism_state organism_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organism_state
    ADD CONSTRAINT organism_state_pkey PRIMARY KEY (owner_id, key);

--
-- Name: owner_guard owner_guard_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.owner_guard
    ADD CONSTRAINT owner_guard_pkey PRIMARY KEY (owner_id);

--
-- Name: owner_money_settings owner_money_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.owner_money_settings
    ADD CONSTRAINT owner_money_settings_pkey PRIMARY KEY (owner_id);

--
-- Name: owner_safeword owner_safeword_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.owner_safeword
    ADD CONSTRAINT owner_safeword_pkey PRIMARY KEY (owner_id);

--
-- Name: owner_sessions owner_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.owner_sessions
    ADD CONSTRAINT owner_sessions_pkey PRIMARY KEY (id);

--
-- Name: owner_sessions owner_sessions_sid_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.owner_sessions
    ADD CONSTRAINT owner_sessions_sid_key UNIQUE (sid);

--
-- Name: pact_word_links pact_word_links_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.pact_word_links
    ADD CONSTRAINT pact_word_links_pkey PRIMARY KEY (owner_id);

--
-- Name: pact_word_links pact_word_links_token_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.pact_word_links
    ADD CONSTRAINT pact_word_links_token_key UNIQUE (token);

--
-- Name: parsed_audiences parsed_audiences_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.parsed_audiences
    ADD CONSTRAINT parsed_audiences_pkey PRIMARY KEY (id);

--
-- Name: parser_runs parser_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.parser_runs
    ADD CONSTRAINT parser_runs_pkey PRIMARY KEY (id);

--
-- Name: payments payments_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.payments
    ADD CONSTRAINT payments_pkey PRIMARY KEY (id);

--
-- Name: payments payments_reference_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.payments
    ADD CONSTRAINT payments_reference_key UNIQUE (reference);

--
-- Name: payout_requests payout_requests_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.payout_requests
    ADD CONSTRAINT payout_requests_pkey PRIMARY KEY (id);

--
-- Name: persona_memory persona_memory_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.persona_memory
    ADD CONSTRAINT persona_memory_pkey PRIMARY KEY (id);

--
-- Name: persona_peers persona_peers_persona_id_peer_tg_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.persona_peers
    ADD CONSTRAINT persona_peers_persona_id_peer_tg_id_key UNIQUE (persona_id, peer_tg_id);

--
-- Name: persona_peers persona_peers_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.persona_peers
    ADD CONSTRAINT persona_peers_pkey PRIMARY KEY (id);

--
-- Name: persona_profiles persona_profiles_account_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.persona_profiles
    ADD CONSTRAINT persona_profiles_account_id_key UNIQUE (account_id);

--
-- Name: persona_profiles persona_profiles_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.persona_profiles
    ADD CONSTRAINT persona_profiles_pkey PRIMARY KEY (id);

--
-- Name: phone_owner_links phone_owner_links_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.phone_owner_links
    ADD CONSTRAINT phone_owner_links_pkey PRIMARY KEY (phone, owner_id);

--
-- Name: platform_admin_sessions platform_admin_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_admin_sessions
    ADD CONSTRAINT platform_admin_sessions_pkey PRIMARY KEY (user_id);

--
-- Name: platform_proxy_pool platform_proxy_pool_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_proxy_pool
    ADD CONSTRAINT platform_proxy_pool_pkey PRIMARY KEY (id);

--
-- Name: platform_proxy_pool platform_proxy_pool_proxy_url_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_proxy_pool
    ADD CONSTRAINT platform_proxy_pool_proxy_url_key UNIQUE (proxy_url);

--
-- Name: platform_referral_codes platform_referral_codes_code_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_referral_codes
    ADD CONSTRAINT platform_referral_codes_code_key UNIQUE (code);

--
-- Name: platform_referral_codes platform_referral_codes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_referral_codes
    ADD CONSTRAINT platform_referral_codes_pkey PRIMARY KEY (user_id);

--
-- Name: platform_referrals platform_referrals_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_referrals
    ADD CONSTRAINT platform_referrals_pkey PRIMARY KEY (id);

--
-- Name: platform_referrals platform_referrals_referrer_id_referred_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_referrals
    ADD CONSTRAINT platform_referrals_referrer_id_referred_id_key UNIQUE (referrer_id, referred_id);

--
-- Name: platform_settings platform_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_settings
    ADD CONSTRAINT platform_settings_pkey PRIMARY KEY (key);

--
-- Name: platform_users platform_users_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_users
    ADD CONSTRAINT platform_users_pkey PRIMARY KEY (user_id);

--
-- Name: position_history position_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.position_history
    ADD CONSTRAINT position_history_pkey PRIMARY KEY (id);

--
-- Name: post_templates post_templates_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.post_templates
    ADD CONSTRAINT post_templates_pkey PRIMARY KEY (id);

--
-- Name: presence_packs presence_packs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.presence_packs
    ADD CONSTRAINT presence_packs_pkey PRIMARY KEY (id);

--
-- Name: private_factory_lease_wait private_factory_lease_wait_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.private_factory_lease_wait
    ADD CONSTRAINT private_factory_lease_wait_pkey PRIMARY KEY (op_id);

--
-- Name: process_heartbeats process_heartbeats_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.process_heartbeats
    ADD CONSTRAINT process_heartbeats_pkey PRIMARY KEY (worker_id);

--
-- Name: project_create_receipts project_create_receipts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_create_receipts
    ADD CONSTRAINT project_create_receipts_pkey PRIMARY KEY (node_id);

--
-- Name: promo_logs promo_logs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.promo_logs
    ADD CONSTRAINT promo_logs_pkey PRIMARY KEY (id);

--
-- Name: promo_orders promo_orders_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.promo_orders
    ADD CONSTRAINT promo_orders_pkey PRIMARY KEY (id);

--
-- Name: proxy_health_log proxy_health_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.proxy_health_log
    ADD CONSTRAINT proxy_health_log_pkey PRIMARY KEY (id);

--
-- Name: proxy_outages proxy_outages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.proxy_outages
    ADD CONSTRAINT proxy_outages_pkey PRIMARY KEY (id);

--
-- Name: proxy_performance proxy_performance_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.proxy_performance
    ADD CONSTRAINT proxy_performance_pkey PRIMARY KEY (id);

--
-- Name: proxy_quality_log proxy_quality_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.proxy_quality_log
    ADD CONSTRAINT proxy_quality_log_pkey PRIMARY KEY (id);

--
-- Name: ranking_alerts ranking_alerts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ranking_alerts
    ADD CONSTRAINT ranking_alerts_pkey PRIMARY KEY (id);

--
-- Name: recovery_events recovery_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.recovery_events
    ADD CONSTRAINT recovery_events_pkey PRIMARY KEY (id);

--
-- Name: referral_commissions referral_commissions_payment_ref_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.referral_commissions
    ADD CONSTRAINT referral_commissions_payment_ref_key UNIQUE (payment_ref);

--
-- Name: referral_commissions referral_commissions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.referral_commissions
    ADD CONSTRAINT referral_commissions_pkey PRIMARY KEY (id);

--
-- Name: referral_conversions referral_conversions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.referral_conversions
    ADD CONSTRAINT referral_conversions_pkey PRIMARY KEY (id);

--
-- Name: referral_rewards referral_rewards_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.referral_rewards
    ADD CONSTRAINT referral_rewards_pkey PRIMARY KEY (id);

--
-- Name: referral_rewards referral_rewards_user_id_level_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.referral_rewards
    ADD CONSTRAINT referral_rewards_user_id_level_key UNIQUE (user_id, level);

--
-- Name: referrals referrals_bot_id_referred_user_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.referrals
    ADD CONSTRAINT referrals_bot_id_referred_user_id_key UNIQUE (bot_id, referred_user_id);

--
-- Name: referrals referrals_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.referrals
    ADD CONSTRAINT referrals_pkey PRIMARY KEY (id);

--
-- Name: reg_check_cache reg_check_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.reg_check_cache
    ADD CONSTRAINT reg_check_cache_pkey PRIMARY KEY (entity_id, entity_type);

--
-- Name: reg_check_views reg_check_views_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.reg_check_views
    ADD CONSTRAINT reg_check_views_pkey PRIMARY KEY (owner_id, entity_id, entity_type);

--
-- Name: rehab_settings rehab_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rehab_settings
    ADD CONSTRAINT rehab_settings_pkey PRIMARY KEY (owner_id);

--
-- Name: relay_messages relay_messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relay_messages
    ADD CONSTRAINT relay_messages_pkey PRIMARY KEY (id);

--
-- Name: relay_sessions relay_sessions_bot_id_user_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relay_sessions
    ADD CONSTRAINT relay_sessions_bot_id_user_id_key UNIQUE (bot_id, user_id);

--
-- Name: relay_sessions relay_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relay_sessions
    ADD CONSTRAINT relay_sessions_pkey PRIMARY KEY (id);

--
-- Name: removed_channels removed_channels_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.removed_channels
    ADD CONSTRAINT removed_channels_pkey PRIMARY KEY (owner_id, channel_id);

--
-- Name: resource_activity_log resource_activity_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.resource_activity_log
    ADD CONSTRAINT resource_activity_log_pkey PRIMARY KEY (id);

--
-- Name: resource_activity_sessions resource_activity_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.resource_activity_sessions
    ADD CONSTRAINT resource_activity_sessions_pkey PRIMARY KEY (id);

--
-- Name: resource_selection_invalidations resource_selection_invalidations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.resource_selection_invalidations
    ADD CONSTRAINT resource_selection_invalidations_pkey PRIMARY KEY (owner_id, scope);

--
-- Name: restriction_alert_cooldown restriction_alert_cooldown_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.restriction_alert_cooldown
    ADD CONSTRAINT restriction_alert_cooldown_pkey PRIMARY KEY (owner_id, event_type, entity_id);

--
-- Name: restriction_cleanup_receipts restriction_cleanup_receipts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.restriction_cleanup_receipts
    ADD CONSTRAINT restriction_cleanup_receipts_pkey PRIMARY KEY (operation_id, owner_id, confirmation_id);

--
-- Name: restriction_events restriction_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.restriction_events
    ADD CONSTRAINT restriction_events_pkey PRIMARY KEY (id);

--
-- Name: rl_draft_versions rl_draft_versions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rl_draft_versions
    ADD CONSTRAINT rl_draft_versions_pkey PRIMARY KEY (draft_id, version);

--
-- Name: rl_drafts rl_drafts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rl_drafts
    ADD CONSTRAINT rl_drafts_pkey PRIMARY KEY (id);

--
-- Name: rl_fact_events rl_fact_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rl_fact_events
    ADD CONSTRAINT rl_fact_events_pkey PRIMARY KEY (id);

--
-- Name: rl_facts rl_facts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rl_facts
    ADD CONSTRAINT rl_facts_pkey PRIMARY KEY (owner_id, origin, ref, field);

--
-- Name: rl_requests rl_requests_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rl_requests
    ADD CONSTRAINT rl_requests_pkey PRIMARY KEY (id);

--
-- Name: rl_revisions rl_revisions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rl_revisions
    ADD CONSTRAINT rl_revisions_pkey PRIMARY KEY (owner_id, origin, ref, rev);

--
-- Name: routing_log routing_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.routing_log
    ADD CONSTRAINT routing_log_pkey PRIMARY KEY (id);

--
-- Name: routing_rules routing_rules_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.routing_rules
    ADD CONSTRAINT routing_rules_pkey PRIMARY KEY (id);

--
-- Name: sales_evening sales_evening_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_evening
    ADD CONSTRAINT sales_evening_pkey PRIMARY KEY (owner_id);

--
-- Name: sales_forgotten sales_forgotten_owner_id_peer_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_forgotten
    ADD CONSTRAINT sales_forgotten_owner_id_peer_id_key UNIQUE (owner_id, peer_id);

--
-- Name: sales_forgotten sales_forgotten_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_forgotten
    ADD CONSTRAINT sales_forgotten_pkey PRIMARY KEY (id);

--
-- Name: sales_gift_claims sales_gift_claims_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_gift_claims
    ADD CONSTRAINT sales_gift_claims_pkey PRIMARY KEY (token);

--
-- Name: sales_group_cards sales_group_cards_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_group_cards
    ADD CONSTRAINT sales_group_cards_pkey PRIMARY KEY (inline_message_id);

--
-- Name: sales_group_members sales_group_members_group_id_chat_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_group_members
    ADD CONSTRAINT sales_group_members_group_id_chat_id_key UNIQUE (group_id, chat_id);

--
-- Name: sales_group_members sales_group_members_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_group_members
    ADD CONSTRAINT sales_group_members_pkey PRIMARY KEY (id);

--
-- Name: sales_groups sales_groups_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_groups
    ADD CONSTRAINT sales_groups_pkey PRIMARY KEY (id);

--
-- Name: sales_groups sales_groups_token_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_groups
    ADD CONSTRAINT sales_groups_token_key UNIQUE (token);

--
-- Name: sales_product_cards sales_product_cards_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_product_cards
    ADD CONSTRAINT sales_product_cards_pkey PRIMARY KEY (inline_message_id);

--
-- Name: sales_shop_notes sales_shop_notes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_shop_notes
    ADD CONSTRAINT sales_shop_notes_pkey PRIMARY KEY (person_id, message_id);

--
-- Name: sales_shops sales_shops_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_shops
    ADD CONSTRAINT sales_shops_pkey PRIMARY KEY (persona_id);

--
-- Name: sales_shops sales_shops_token_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_shops
    ADD CONSTRAINT sales_shops_token_key UNIQUE (token);

--
-- Name: sales_team_invites sales_team_invites_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_team_invites
    ADD CONSTRAINT sales_team_invites_pkey PRIMARY KEY (code);

--
-- Name: sales_team sales_team_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_team
    ADD CONSTRAINT sales_team_pkey PRIMARY KEY (owner_id, user_id);

--
-- Name: sales_wallet_moves sales_wallet_moves_order_id_kind_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_wallet_moves
    ADD CONSTRAINT sales_wallet_moves_order_id_kind_key UNIQUE (order_id, kind);

--
-- Name: sales_wallet_moves sales_wallet_moves_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_wallet_moves
    ADD CONSTRAINT sales_wallet_moves_pkey PRIMARY KEY (id);

--
-- Name: saved_segments saved_segments_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.saved_segments
    ADD CONSTRAINT saved_segments_pkey PRIMARY KEY (id);

--
-- Name: saved_views saved_views_owner_id_kind_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.saved_views
    ADD CONSTRAINT saved_views_owner_id_kind_name_key UNIQUE (owner_id, kind, name);

--
-- Name: saved_views saved_views_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.saved_views
    ADD CONSTRAINT saved_views_pkey PRIMARY KEY (id);

--
-- Name: scheduled_broadcasts scheduled_broadcasts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scheduled_broadcasts
    ADD CONSTRAINT scheduled_broadcasts_pkey PRIMARY KEY (id);

--
-- Name: search_alert_cooldown search_alert_cooldown_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_alert_cooldown
    ADD CONSTRAINT search_alert_cooldown_pkey PRIMARY KEY (keyword_id, entity_id, event_type);

--
-- Name: search_change_events search_change_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_change_events
    ADD CONSTRAINT search_change_events_pkey PRIMARY KEY (id);

--
-- Name: search_keywords search_keywords_bot_id_keyword_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_keywords
    ADD CONSTRAINT search_keywords_bot_id_keyword_key UNIQUE (bot_id, keyword);

--
-- Name: search_keywords search_keywords_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_keywords
    ADD CONSTRAINT search_keywords_pkey PRIMARY KEY (id);

--
-- Name: search_memory search_memory_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_memory
    ADD CONSTRAINT search_memory_pkey PRIMARY KEY (owner_id, keyword);

--
-- Name: search_observations search_observations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_observations
    ADD CONSTRAINT search_observations_pkey PRIMARY KEY (id);

--
-- Name: search_rankings search_rankings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_rankings
    ADD CONSTRAINT search_rankings_pkey PRIMARY KEY (id);

--
-- Name: search_snapshots search_snapshots_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_snapshots
    ADD CONSTRAINT search_snapshots_pkey PRIMARY KEY (snapshot_id);

--
-- Name: secret_answers secret_answers_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.secret_answers
    ADD CONSTRAINT secret_answers_pkey PRIMARY KEY (id);

--
-- Name: secret_answers secret_answers_round_id_user_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.secret_answers
    ADD CONSTRAINT secret_answers_round_id_user_id_key UNIQUE (round_id, user_id);

--
-- Name: secret_cards secret_cards_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.secret_cards
    ADD CONSTRAINT secret_cards_pkey PRIMARY KEY (inline_message_id);

--
-- Name: secret_matches secret_matches_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.secret_matches
    ADD CONSTRAINT secret_matches_pkey PRIMARY KEY (round_id, pair_key);

--
-- Name: secret_rounds secret_rounds_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.secret_rounds
    ADD CONSTRAINT secret_rounds_pkey PRIMARY KEY (id);

--
-- Name: secret_rounds secret_rounds_token_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.secret_rounds
    ADD CONSTRAINT secret_rounds_token_key UNIQUE (token);

--
-- Name: security_violations security_violations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.security_violations
    ADD CONSTRAINT security_violations_pkey PRIMARY KEY (id);

--
-- Name: seen_entities seen_entities_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.seen_entities
    ADD CONSTRAINT seen_entities_pkey PRIMARY KEY (entity_id, chat_id);

--
-- Name: self_promo_campaigns self_promo_campaigns_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.self_promo_campaigns
    ADD CONSTRAINT self_promo_campaigns_pkey PRIMARY KEY (id);

--
-- Name: self_promo_launches self_promo_launches_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.self_promo_launches
    ADD CONSTRAINT self_promo_launches_pkey PRIMARY KEY (id);

--
-- Name: self_promo_runs self_promo_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.self_promo_runs
    ADD CONSTRAINT self_promo_runs_pkey PRIMARY KEY (id);

--
-- Name: self_promo_sends self_promo_sends_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.self_promo_sends
    ADD CONSTRAINT self_promo_sends_pkey PRIMARY KEY (campaign_id, user_id);

--
-- Name: self_promo_templates self_promo_templates_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.self_promo_templates
    ADD CONSTRAINT self_promo_templates_pkey PRIMARY KEY (id);

--
-- Name: seller_public seller_public_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.seller_public
    ADD CONSTRAINT seller_public_pkey PRIMARY KEY (owner_id);

--
-- Name: seo_ai_suggestions seo_ai_suggestions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.seo_ai_suggestions
    ADD CONSTRAINT seo_ai_suggestions_pkey PRIMARY KEY (owner_id, chan_id);

--
-- Name: seo_score_history seo_score_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.seo_score_history
    ADD CONSTRAINT seo_score_history_pkey PRIMARY KEY (id);

--
-- Name: sheets_connections sheets_connections_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sheets_connections
    ADD CONSTRAINT sheets_connections_pkey PRIMARY KEY (owner_id);

--
-- Name: shield_actions shield_actions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.shield_actions
    ADD CONSTRAINT shield_actions_pkey PRIMARY KEY (id);

--
-- Name: shield_configs shield_configs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.shield_configs
    ADD CONSTRAINT shield_configs_pkey PRIMARY KEY (owner_id);

--
-- Name: short_links short_links_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.short_links
    ADD CONSTRAINT short_links_pkey PRIMARY KEY (code);

--
-- Name: showcase_layers showcase_layers_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.showcase_layers
    ADD CONSTRAINT showcase_layers_pkey PRIMARY KEY (id);

--
-- Name: smart_tag_rules smart_tag_rules_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.smart_tag_rules
    ADD CONSTRAINT smart_tag_rules_pkey PRIMARY KEY (id);

--
-- Name: smm_panels smm_panels_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.smm_panels
    ADD CONSTRAINT smm_panels_pkey PRIMARY KEY (id);

--
-- Name: sp_branches sp_branches_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sp_branches
    ADD CONSTRAINT sp_branches_pkey PRIMARY KEY (project_id, name);

--
-- Name: sp_fact_log sp_fact_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sp_fact_log
    ADD CONSTRAINT sp_fact_log_pkey PRIMARY KEY (id);

--
-- Name: sp_facts sp_facts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sp_facts
    ADD CONSTRAINT sp_facts_pkey PRIMARY KEY (project_id, key);

--
-- Name: sp_projects sp_projects_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sp_projects
    ADD CONSTRAINT sp_projects_pkey PRIMARY KEY (id);

--
-- Name: sp_rejections sp_rejections_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sp_rejections
    ADD CONSTRAINT sp_rejections_pkey PRIMARY KEY (project_id, ident);

--
-- Name: sp_versions sp_versions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sp_versions
    ADD CONSTRAINT sp_versions_pkey PRIMARY KEY (id);

--
-- Name: stars_events stars_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.stars_events
    ADD CONSTRAINT stars_events_pkey PRIMARY KEY (id);

--
-- Name: stars_experiments stars_experiments_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.stars_experiments
    ADD CONSTRAINT stars_experiments_pkey PRIMARY KEY (id);

--
-- Name: stars_transactions stars_transactions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.stars_transactions
    ADD CONSTRAINT stars_transactions_pkey PRIMARY KEY (id);

--
-- Name: strike_access strike_access_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.strike_access
    ADD CONSTRAINT strike_access_pkey PRIMARY KEY (user_id);

--
-- Name: strike_appeals strike_appeals_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.strike_appeals
    ADD CONSTRAINT strike_appeals_pkey PRIMARY KEY (id);

--
-- Name: strike_email_accounts strike_email_accounts_owner_id_email_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.strike_email_accounts
    ADD CONSTRAINT strike_email_accounts_owner_id_email_key UNIQUE (owner_id, email);

--
-- Name: strike_email_accounts strike_email_accounts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.strike_email_accounts
    ADD CONSTRAINT strike_email_accounts_pkey PRIMARY KEY (id);

--
-- Name: strike_history strike_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.strike_history
    ADD CONSTRAINT strike_history_pkey PRIMARY KEY (id);

--
-- Name: strike_reports strike_reports_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.strike_reports
    ADD CONSTRAINT strike_reports_pkey PRIMARY KEY (id);

--
-- Name: subscription_gate_channels subscription_gate_channels_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscription_gate_channels
    ADD CONSTRAINT subscription_gate_channels_pkey PRIMARY KEY (id);

--
-- Name: subscription_trials subscription_trials_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscription_trials
    ADD CONSTRAINT subscription_trials_pkey PRIMARY KEY (owner_id);

--
-- Name: subscriptions subscriptions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscriptions
    ADD CONSTRAINT subscriptions_pkey PRIMARY KEY (id);

--
-- Name: subscriptions subscriptions_user_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscriptions
    ADD CONSTRAINT subscriptions_user_id_key UNIQUE (user_id);

--
-- Name: system_health_snapshots system_health_snapshots_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.system_health_snapshots
    ADD CONSTRAINT system_health_snapshots_pkey PRIMARY KEY (id);

--
-- Name: system_mode system_mode_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.system_mode
    ADD CONSTRAINT system_mode_pkey PRIMARY KEY (id);

--
-- Name: tg_accounts tg_accounts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_accounts
    ADD CONSTRAINT tg_accounts_pkey PRIMARY KEY (id);

--
-- Name: tg_block_waves tg_block_waves_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_block_waves
    ADD CONSTRAINT tg_block_waves_pkey PRIMARY KEY (id);

--
-- Name: tg_channels tg_channels_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_channels
    ADD CONSTRAINT tg_channels_pkey PRIMARY KEY (id);

--
-- Name: tg_cloud_blobs tg_cloud_blobs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_cloud_blobs
    ADD CONSTRAINT tg_cloud_blobs_pkey PRIMARY KEY (locator);

--
-- Name: tg_cloud_chunk_locs tg_cloud_chunk_locs_chunk_id_locator_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_cloud_chunk_locs
    ADD CONSTRAINT tg_cloud_chunk_locs_chunk_id_locator_key UNIQUE (chunk_id, locator);

--
-- Name: tg_cloud_chunk_locs tg_cloud_chunk_locs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_cloud_chunk_locs
    ADD CONSTRAINT tg_cloud_chunk_locs_pkey PRIMARY KEY (id);

--
-- Name: tg_cloud_chunks tg_cloud_chunks_file_id_ord_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_cloud_chunks
    ADD CONSTRAINT tg_cloud_chunks_file_id_ord_key UNIQUE (file_id, ord);

--
-- Name: tg_cloud_chunks tg_cloud_chunks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_cloud_chunks
    ADD CONSTRAINT tg_cloud_chunks_pkey PRIMARY KEY (id);

--
-- Name: tg_cloud_files tg_cloud_files_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_cloud_files
    ADD CONSTRAINT tg_cloud_files_pkey PRIMARY KEY (id);

--
-- Name: tg_cloud_quota tg_cloud_quota_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_cloud_quota
    ADD CONSTRAINT tg_cloud_quota_pkey PRIMARY KEY (owner_id);

--
-- Name: tg_cloud_storekeepers tg_cloud_storekeepers_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_cloud_storekeepers
    ADD CONSTRAINT tg_cloud_storekeepers_pkey PRIMARY KEY (acc_id);

--
-- Name: tracked_keywords tracked_keywords_bot_id_keyword_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tracked_keywords
    ADD CONSTRAINT tracked_keywords_bot_id_keyword_key UNIQUE (bot_id, keyword);

--
-- Name: tracked_keywords tracked_keywords_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tracked_keywords
    ADD CONSTRAINT tracked_keywords_pkey PRIMARY KEY (id);

--
-- Name: ui_screen_panels ui_screen_panels_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ui_screen_panels
    ADD CONSTRAINT ui_screen_panels_pkey PRIMARY KEY (owner_id, screen);

--
-- Name: unified_contacts unified_contacts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.unified_contacts
    ADD CONSTRAINT unified_contacts_pkey PRIMARY KEY (id);

--
-- Name: user_activity user_activity_bot_id_user_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_activity
    ADD CONSTRAINT user_activity_bot_id_user_id_key UNIQUE (bot_id, user_id);

--
-- Name: user_activity user_activity_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_activity
    ADD CONSTRAINT user_activity_pkey PRIMARY KEY (id);

--
-- Name: user_leads user_leads_owner_id_tg_user_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_leads
    ADD CONSTRAINT user_leads_owner_id_tg_user_id_key UNIQUE (owner_id, tg_user_id);

--
-- Name: user_leads user_leads_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_leads
    ADD CONSTRAINT user_leads_pkey PRIMARY KEY (id);

--
-- Name: user_payment_methods user_payment_methods_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_payment_methods
    ADD CONSTRAINT user_payment_methods_pkey PRIMARY KEY (id);

--
-- Name: user_proxies user_proxies_owner_id_proxy_url_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_proxies
    ADD CONSTRAINT user_proxies_owner_id_proxy_url_key UNIQUE (owner_id, proxy_url);

--
-- Name: user_proxies user_proxies_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_proxies
    ADD CONSTRAINT user_proxies_pkey PRIMARY KEY (id);

--
-- Name: user_tags user_tags_bot_id_user_id_tag_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_tags
    ADD CONSTRAINT user_tags_bot_id_user_id_tag_key UNIQUE (bot_id, user_id, tag);

--
-- Name: user_tags user_tags_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_tags
    ADD CONSTRAINT user_tags_pkey PRIMARY KEY (id);

--
-- Name: va_admin_drafts va_admin_drafts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_admin_drafts
    ADD CONSTRAINT va_admin_drafts_pkey PRIMARY KEY (id);

--
-- Name: va_admin_events va_admin_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_admin_events
    ADD CONSTRAINT va_admin_events_pkey PRIMARY KEY (id);

--
-- Name: va_admin_plan va_admin_plan_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_admin_plan
    ADD CONSTRAINT va_admin_plan_pkey PRIMARY KEY (id);

--
-- Name: va_channel_admin va_channel_admin_owner_id_channel_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_channel_admin
    ADD CONSTRAINT va_channel_admin_owner_id_channel_id_key UNIQUE (owner_id, channel_id);

--
-- Name: va_channel_admin va_channel_admin_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_channel_admin
    ADD CONSTRAINT va_channel_admin_pkey PRIMARY KEY (id);

--
-- Name: va_channel_brain va_channel_brain_owner_id_channel_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_channel_brain
    ADD CONSTRAINT va_channel_brain_owner_id_channel_key_key UNIQUE (owner_id, channel_key);

--
-- Name: va_channel_brain va_channel_brain_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_channel_brain
    ADD CONSTRAINT va_channel_brain_pkey PRIMARY KEY (id);

--
-- Name: va_channel_posts va_channel_posts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_channel_posts
    ADD CONSTRAINT va_channel_posts_pkey PRIMARY KEY (id);

--
-- Name: va_channel_stats va_channel_stats_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_channel_stats
    ADD CONSTRAINT va_channel_stats_pkey PRIMARY KEY (owner_id, channel_id, day);

--
-- Name: va_learning_decisions va_learning_decisions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_learning_decisions
    ADD CONSTRAINT va_learning_decisions_pkey PRIMARY KEY (id);

--
-- Name: va_media va_media_owner_id_channel_id_file_unique_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_media
    ADD CONSTRAINT va_media_owner_id_channel_id_file_unique_id_key UNIQUE (owner_id, channel_id, file_unique_id);

--
-- Name: va_media va_media_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_media
    ADD CONSTRAINT va_media_pkey PRIMARY KEY (id);

--
-- Name: va_network_strategy va_network_strategy_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_network_strategy
    ADD CONSTRAINT va_network_strategy_pkey PRIMARY KEY (owner_id);

--
-- Name: va_news_inbox va_news_inbox_owner_id_channel_id_signal_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_news_inbox
    ADD CONSTRAINT va_news_inbox_owner_id_channel_id_signal_hash_key UNIQUE (owner_id, channel_id, signal_hash);

--
-- Name: va_news_inbox va_news_inbox_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_news_inbox
    ADD CONSTRAINT va_news_inbox_pkey PRIMARY KEY (id);

--
-- Name: va_reference_channels va_reference_channels_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_reference_channels
    ADD CONSTRAINT va_reference_channels_pkey PRIMARY KEY (id);

--
-- Name: va_tracked_links va_tracked_links_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_tracked_links
    ADD CONSTRAINT va_tracked_links_pkey PRIMARY KEY (id);

--
-- Name: vault_chat_state vault_chat_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vault_chat_state
    ADD CONSTRAINT vault_chat_state_pkey PRIMARY KEY (owner_id, chat_id);

--
-- Name: vault_intent_hits vault_intent_hits_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vault_intent_hits
    ADD CONSTRAINT vault_intent_hits_pkey PRIMARY KEY (id);

--
-- Name: vault_intent_rules vault_intent_rules_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vault_intent_rules
    ADD CONSTRAINT vault_intent_rules_pkey PRIMARY KEY (id);

--
-- Name: vault_key_check vault_key_check_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vault_key_check
    ADD CONSTRAINT vault_key_check_pkey PRIMARY KEY (id);

--
-- Name: vault_messages vault_messages_owner_id_chat_id_msg_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vault_messages
    ADD CONSTRAINT vault_messages_owner_id_chat_id_msg_id_key UNIQUE (owner_id, chat_id, msg_id);

--
-- Name: vault_messages vault_messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vault_messages
    ADD CONSTRAINT vault_messages_pkey PRIMARY KEY (id);

--
-- Name: vault_nudges vault_nudges_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vault_nudges
    ADD CONSTRAINT vault_nudges_pkey PRIMARY KEY (owner_id);

--
-- Name: virtual_managers virtual_managers_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.virtual_managers
    ADD CONSTRAINT virtual_managers_pkey PRIMARY KEY (owner_id);

--
-- Name: virtual_state_history virtual_state_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.virtual_state_history
    ADD CONSTRAINT virtual_state_history_pkey PRIMARY KEY (id);

--
-- Name: virtual_states virtual_states_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.virtual_states
    ADD CONSTRAINT virtual_states_pkey PRIMARY KEY (owner_id, entity_type, entity_id, state_key);

--
-- Name: visibility_alert_settings visibility_alert_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.visibility_alert_settings
    ADD CONSTRAINT visibility_alert_settings_pkey PRIMARY KEY (owner_id);

--
-- Name: vlayer_rules vlayer_rules_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vlayer_rules
    ADD CONSTRAINT vlayer_rules_pkey PRIMARY KEY (owner_id);

--
-- Name: warmup_session_log warmup_session_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.warmup_session_log
    ADD CONSTRAINT warmup_session_log_pkey PRIMARY KEY (id);

--
-- Name: warmup_sessions warmup_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.warmup_sessions
    ADD CONSTRAINT warmup_sessions_pkey PRIMARY KEY (id);

--
-- Name: webhook_deliveries webhook_deliveries_once; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.webhook_deliveries
    ADD CONSTRAINT webhook_deliveries_once UNIQUE (endpoint_id, event_id);

--
-- Name: webhook_deliveries webhook_deliveries_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.webhook_deliveries
    ADD CONSTRAINT webhook_deliveries_pkey PRIMARY KEY (id);

--
-- Name: webhook_endpoints webhook_endpoints_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.webhook_endpoints
    ADD CONSTRAINT webhook_endpoints_pkey PRIMARY KEY (id);

--
-- Name: workflow_definitions workflow_definitions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workflow_definitions
    ADD CONSTRAINT workflow_definitions_pkey PRIMARY KEY (id);

--
-- Name: workflow_runs workflow_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workflow_runs
    ADD CONSTRAINT workflow_runs_pkey PRIMARY KEY (id);

--
-- Name: workflow_step_log workflow_step_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workflow_step_log
    ADD CONSTRAINT workflow_step_log_pkey PRIMARY KEY (id);

--
-- Name: workspace_create_receipts workspace_create_receipts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workspace_create_receipts
    ADD CONSTRAINT workspace_create_receipts_pkey PRIMARY KEY (owner_id, request_id);

--
-- Name: workspace_invites workspace_invites_invite_code_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workspace_invites
    ADD CONSTRAINT workspace_invites_invite_code_key UNIQUE (invite_code);

--
-- Name: workspace_invites workspace_invites_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workspace_invites
    ADD CONSTRAINT workspace_invites_pkey PRIMARY KEY (id);

--
-- Name: workspace_members workspace_members_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workspace_members
    ADD CONSTRAINT workspace_members_pkey PRIMARY KEY (id);

--
-- Name: workspace_members workspace_members_workspace_id_user_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workspace_members
    ADD CONSTRAINT workspace_members_workspace_id_user_id_key UNIQUE (workspace_id, user_id);

--
-- Name: workspaces workspaces_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workspaces
    ADD CONSTRAINT workspaces_pkey PRIMARY KEY (id);

--
-- Name: agent_address_chats_addr; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX agent_address_chats_addr ON public.agent_address_chats USING btree (address_id);

--
-- Name: agent_address_consents_addr; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX agent_address_consents_addr ON public.agent_address_consents USING btree (address_id, purpose);

--
-- Name: agent_address_messages_chat; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX agent_address_messages_chat ON public.agent_address_messages USING btree (address_id, chat_id, id);

--
-- Name: agent_address_requests_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX agent_address_requests_owner ON public.agent_address_requests USING btree (owner_id, status);

--
-- Name: agent_addresses_own_bot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX agent_addresses_own_bot ON public.agent_addresses USING btree (own_bot_id) WHERE (own_bot_id IS NOT NULL);

--
-- Name: agent_addresses_own_bot_live; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX agent_addresses_own_bot_live ON public.agent_addresses USING btree (own_bot_id) WHERE ((own_bot_id IS NOT NULL) AND (status <> 'deleted'::text));

--
-- Name: agent_addresses_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX agent_addresses_owner ON public.agent_addresses USING btree (owner_id);

--
-- Name: agent_addresses_slug_live; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX agent_addresses_slug_live ON public.agent_addresses USING btree (slug) WHERE (status <> 'deleted'::text);

--
-- Name: agent_deal_offers_caller; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX agent_deal_offers_caller ON public.agent_deal_offers USING btree (bot_id, caller, product_id, created_at DESC);

--
-- Name: agent_deal_offers_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX agent_deal_offers_owner ON public.agent_deal_offers USING btree (owner_id, created_at DESC);

--
-- Name: api_keys_hash_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX api_keys_hash_idx ON public.api_keys USING btree (key_hash) WHERE (is_active = true);

--
-- Name: api_keys_user_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX api_keys_user_idx ON public.api_keys USING btree (user_id) WHERE (is_active = true);

--
-- Name: audience_overlaps_a_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX audience_overlaps_a_idx ON public.audience_overlaps USING btree (node_a);

--
-- Name: audience_overlaps_b_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX audience_overlaps_b_idx ON public.audience_overlaps USING btree (node_b);

--
-- Name: auto_funnel_runs_funnel_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX auto_funnel_runs_funnel_idx ON public.auto_funnel_runs USING btree (funnel_id);

--
-- Name: auto_funnel_runs_pending_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX auto_funnel_runs_pending_idx ON public.auto_funnel_runs USING btree (next_send_at) WHERE (status = 'active'::text);

--
-- Name: auto_funnel_steps_funnel_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX auto_funnel_steps_funnel_idx ON public.auto_funnel_steps USING btree (funnel_id);

--
-- Name: auto_funnels_owner_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX auto_funnels_owner_idx ON public.auto_funnels USING btree (owner_id);

--
-- Name: blind_price_bids_chat; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX blind_price_bids_chat ON public.blind_price_bids USING btree (bot_id, chat_id, created_at DESC);

--
-- Name: blind_price_bids_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX blind_price_bids_owner ON public.blind_price_bids USING btree (owner_id, product_id, created_at);

--
-- Name: booster_sessions_owner_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX booster_sessions_owner_idx ON public.booster_sessions USING btree (owner_id);

--
-- Name: bot_warehouse_owner_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX bot_warehouse_owner_idx ON public.bot_warehouse USING btree (owner_id);

--
-- Name: bot_warehouse_status_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX bot_warehouse_status_idx ON public.bot_warehouse USING btree (status);

--
-- Name: bsd_owner_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX bsd_owner_idx ON public.bot_sales_dialogs USING btree (owner_id);

--
-- Name: bso_bot_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX bso_bot_idx ON public.bot_sales_orders USING btree (bot_id);

--
-- Name: bso_owner_bot_created_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX bso_owner_bot_created_idx ON public.bot_sales_orders USING btree (owner_id, bot_id, created_at DESC, id DESC);

--
-- Name: bso_owner_created_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX bso_owner_created_idx ON public.bot_sales_orders USING btree (owner_id, created_at DESC, id DESC);

--
-- Name: bso_owner_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX bso_owner_idx ON public.bot_sales_orders USING btree (owner_id);

--
-- Name: bso_status_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX bso_status_idx ON public.bot_sales_orders USING btree (status);

--
-- Name: bsp_account_active_uniq; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX bsp_account_active_uniq ON public.bot_sales_personas USING btree (account_id) WHERE ((account_id IS NOT NULL) AND is_active);

--
-- Name: bsp_bot_active_uniq; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX bsp_bot_active_uniq ON public.bot_sales_personas USING btree (bot_id) WHERE ((bot_id IS NOT NULL) AND is_active);

--
-- Name: bsp_owner_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX bsp_owner_idx ON public.bot_sales_personas USING btree (owner_id);

--
-- Name: bsp_prod_persona_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX bsp_prod_persona_idx ON public.bot_sales_products USING btree (persona_id);

--
-- Name: client_profile_grants_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX client_profile_grants_owner ON public.client_profile_grants USING btree (owner_id) WHERE (revoked_at IS NULL);

--
-- Name: clone_adapt_history_created_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX clone_adapt_history_created_idx ON public.clone_adapt_history USING btree (created_at DESC);

--
-- Name: clone_adapt_history_owner_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX clone_adapt_history_owner_idx ON public.clone_adapt_history USING btree (owner_id);

--
-- Name: clone_adapt_history_owner_op_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX clone_adapt_history_owner_op_idx ON public.clone_adapt_history USING btree (owner_id, op_id);

--
-- Name: commission_ledger_referrer_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX commission_ledger_referrer_idx ON public.commission_ledger USING btree (referrer_id, status);

--
-- Name: compliance_audit_created_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX compliance_audit_created_idx ON public.compliance_audit USING btree (created_at DESC);

--
-- Name: compliance_audit_op_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX compliance_audit_op_idx ON public.compliance_audit USING btree (op_id) WHERE (op_id IS NOT NULL);

--
-- Name: compliance_audit_user_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX compliance_audit_user_idx ON public.compliance_audit USING btree (user_id, created_at DESC);

--
-- Name: content_meshes_enabled_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX content_meshes_enabled_idx ON public.content_meshes USING btree (enabled) WHERE (enabled = true);

--
-- Name: content_meshes_owner_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX content_meshes_owner_idx ON public.content_meshes USING btree (owner_id);

--
-- Name: copilot_feedback_owner_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX copilot_feedback_owner_idx ON public.copilot_feedback USING btree (owner_id, created_at DESC);

--
-- Name: crm_aftercare_marks_recent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX crm_aftercare_marks_recent ON public.crm_aftercare_marks USING btree (owner_id, kind, created_at);

--
-- Name: crm_inbound_alert_due_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX crm_inbound_alert_due_idx ON public.crm_inbound_alert_outbox USING btree (due_at, owner_id) WHERE (pending_count > 0);

--
-- Name: deal_pact_drafts_owner_open; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX deal_pact_drafts_owner_open ON public.deal_pact_drafts USING btree (owner_id, created_at) WHERE (used_at IS NULL);

--
-- Name: deal_pacts_contact; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX deal_pacts_contact ON public.deal_pacts USING btree (owner_id, contact_id);

--
-- Name: deal_pacts_owner_agreed; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX deal_pacts_owner_agreed ON public.deal_pacts USING btree (owner_id) WHERE (status = 'agreed'::text);

--
-- Name: geo_project_events_project; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX geo_project_events_project ON public.geo_project_events USING btree (project_id, id DESC);

--
-- Name: geo_project_plans_one_approval; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX geo_project_plans_one_approval ON public.geo_project_plans USING btree (project_id) WHERE (status = 'approved'::text);

--
-- Name: geo_project_plans_project; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX geo_project_plans_project ON public.geo_project_plans USING btree (project_id, id DESC);

--
-- Name: ghost_action_log_executed_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ghost_action_log_executed_idx ON public.ghost_action_log USING btree (executed_at DESC);

--
-- Name: ghost_action_log_profile_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ghost_action_log_profile_idx ON public.ghost_action_log USING btree (ghost_profile_id);

--
-- Name: ghost_profiles_account_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ghost_profiles_account_idx ON public.ghost_profiles USING btree (account_id);

--
-- Name: ghost_profiles_enabled_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ghost_profiles_enabled_idx ON public.ghost_profiles USING btree (enabled) WHERE (enabled = true);

--
-- Name: ghost_profiles_owner_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ghost_profiles_owner_idx ON public.ghost_profiles USING btree (owner_id);

--
-- Name: graph_edges_from_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX graph_edges_from_idx ON public.graph_edges USING btree (from_node);

--
-- Name: graph_edges_to_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX graph_edges_to_idx ON public.graph_edges USING btree (to_node);

--
-- Name: graph_nodes_entity_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX graph_nodes_entity_idx ON public.graph_nodes USING btree (entity_id);

--
-- Name: graph_nodes_type_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX graph_nodes_type_idx ON public.graph_nodes USING btree (entity_type);

--
-- Name: growth_schedule_active_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX growth_schedule_active_idx ON public.growth_schedule USING btree (is_active, next_run_at) WHERE (is_active = true);

--
-- Name: guard_service_messages_chat_time_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX guard_service_messages_chat_time_idx ON public.guard_service_messages USING btree (chat_id, sent_at DESC);

--
-- Name: guard_service_messages_expiry_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX guard_service_messages_expiry_idx ON public.guard_service_messages USING btree (sent_at);

--
-- Name: idx_abuse_reports_dup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_abuse_reports_dup ON public.abuse_reports USING btree (owner_id, evidence_fingerprint) WHERE (evidence_fingerprint IS NOT NULL);

--
-- Name: idx_abuse_reports_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_abuse_reports_owner ON public.abuse_reports USING btree (owner_id, created_at DESC);

--
-- Name: idx_account_business_bot_alert; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_account_business_bot_alert ON public.account_business_bot USING btree (account_id) WHERE (alert IS NOT NULL);

--
-- Name: idx_account_business_bot_conn; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_account_business_bot_conn ON public.account_business_bot USING btree (connection_id) WHERE (connection_id IS NOT NULL);

--
-- Name: idx_account_business_bot_retry; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_account_business_bot_retry ON public.account_business_bot USING btree (retry_at) WHERE (retry_at IS NOT NULL);

--
-- Name: idx_account_dropouts_one_open; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_account_dropouts_one_open ON public.account_dropouts USING btree (account_id) WHERE (notified_at IS NULL);

--
-- Name: idx_account_dropouts_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_account_dropouts_pending ON public.account_dropouts USING btree (owner_id, detected_at DESC) WHERE (notified_at IS NULL);

--
-- Name: idx_account_pace_events_acc_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_account_pace_events_acc_at ON public.account_pace_events USING btree (account_id, at);

--
-- Name: idx_account_pace_events_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_account_pace_events_at ON public.account_pace_events USING btree (at);

--
-- Name: idx_account_rehab_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_account_rehab_due ON public.account_rehab_state USING btree (next_action_at) WHERE (phase = ANY (ARRAY['appeal'::text, 'warming'::text, 'recheck'::text]));

--
-- Name: idx_account_sales_outcomes_owner_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_account_sales_outcomes_owner_day ON public.account_sales_outcomes USING btree (owner_id, day);

--
-- Name: idx_account_security_events_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_account_security_events_owner ON public.account_security_events USING btree (owner_id, created_at DESC);

--
-- Name: idx_action_receipts_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_action_receipts_pending ON public.action_receipts USING btree (updated_at) WHERE (status = 'pending'::text);

--
-- Name: idx_activity_log_errors; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_activity_log_errors ON public.activity_log USING btree (status, occurred_at DESC) WHERE (status = 'error'::text);

--
-- Name: idx_activity_log_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_activity_log_owner ON public.activity_log USING btree (owner_id, occurred_at DESC);

--
-- Name: idx_activity_log_recent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_activity_log_recent ON public.activity_log USING btree (occurred_at DESC);

--
-- Name: idx_ad_advertisers_owner_seen; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ad_advertisers_owner_seen ON public.ad_advertisers USING btree (owner_id, last_seen_at DESC);

--
-- Name: idx_ad_placements_niche; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ad_placements_niche ON public.ad_placements USING gin (niches);

--
-- Name: idx_ad_placements_owner_score; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ad_placements_owner_score ON public.ad_placements USING btree (owner_id, quality_score DESC);

--
-- Name: idx_ad_placements_rescan; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ad_placements_rescan ON public.ad_placements USING btree (last_scanned_at) WHERE auto_rescan;

--
-- Name: idx_ad_posts_owner_adv; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ad_posts_owner_adv ON public.ad_posts_log USING btree (owner_id, advertiser_username);

--
-- Name: idx_ad_posts_owner_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ad_posts_owner_date ON public.ad_posts_log USING btree (owner_id, post_date DESC);

--
-- Name: idx_ad_posts_placement; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ad_posts_placement ON public.ad_posts_log USING btree (placement_id, detected_at DESC);

--
-- Name: idx_admin_audit_action; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_admin_audit_action ON public.admin_audit_log USING btree (action);

--
-- Name: idx_admin_audit_admin_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_admin_audit_admin_id ON public.admin_audit_log USING btree (admin_id);

--
-- Name: idx_admin_audit_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_admin_audit_created ON public.admin_audit_log USING btree (created_at DESC);

--
-- Name: idx_admin_audit_target; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_admin_audit_target ON public.admin_audit_log USING btree (target_user_id);

--
-- Name: idx_ai_comment_posts_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ai_comment_posts_created ON public.ai_comment_posts USING btree (created_at);

--
-- Name: idx_ai_reply_log_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ai_reply_log_created ON public.ai_reply_log USING btree (created_at);

--
-- Name: idx_ai_reply_log_owner_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ai_reply_log_owner_created ON public.ai_reply_log USING btree (owner_id, created_at DESC, id DESC);

--
-- Name: idx_anomaly_events_detected; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_anomaly_events_detected ON public.anomaly_events USING btree (detected_at);

--
-- Name: idx_anomaly_events_owner_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_anomaly_events_owner_active ON public.anomaly_events USING btree (owner_id, is_active, detected_at DESC);

--
-- Name: idx_anomaly_events_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_anomaly_events_type ON public.anomaly_events USING btree (owner_id, anomaly_type, detected_at DESC);

--
-- Name: idx_ase_acc; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ase_acc ON public.account_status_events USING btree (acc_id, created_at DESC);

--
-- Name: idx_ase_death_sig; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ase_death_sig ON public.account_status_events USING btree (signature, created_at DESC) WHERE is_death;

--
-- Name: idx_ase_owner_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ase_owner_created ON public.account_status_events USING btree (owner_id, created_at DESC);

--
-- Name: idx_ase_unprocessed; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ase_unprocessed ON public.account_status_events USING btree (created_at) WHERE (processed_at IS NULL);

--
-- Name: idx_asset_templates_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_asset_templates_owner ON public.asset_templates USING btree (owner_id, asset_type, created_at DESC);

--
-- Name: idx_audience_dna_bot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_audience_dna_bot ON public.audience_dna USING btree (bot_id, computed_at DESC);

--
-- Name: idx_auto_funnel_runs_workflow_run; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_auto_funnel_runs_workflow_run ON public.auto_funnel_runs USING btree (workflow_run_id) WHERE (workflow_run_id IS NOT NULL);

--
-- Name: idx_auto_replies_bot_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_auto_replies_bot_active ON public.auto_replies USING btree (bot_id) WHERE (is_active = true);

--
-- Name: idx_auto_reply_log_bot_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_auto_reply_log_bot_id ON public.auto_reply_log USING btree (bot_id, fired_at DESC);

--
-- Name: idx_auto_reply_log_chat_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_auto_reply_log_chat_id ON public.auto_reply_log USING btree (bot_id, chat_id, fired_at DESC);

--
-- Name: idx_automation_events_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_automation_events_created ON public.automation_events USING btree (created_at);

--
-- Name: idx_automation_events_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_automation_events_owner ON public.automation_events USING btree (owner_id, id);

--
-- Name: idx_automation_rules_bot_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_automation_rules_bot_active ON public.automation_rules USING btree (bot_id) WHERE (is_active = true);

--
-- Name: idx_bas_token; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bas_token ON public.bot_admin_sessions USING btree (token);

--
-- Name: idx_bdl_broadcast_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bdl_broadcast_id ON public.broadcast_delivery_log USING btree (broadcast_id);

--
-- Name: idx_be_owner_entity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_be_owner_entity ON public.behavioral_events USING btree (owner_id, entity_type, entity_id);

--
-- Name: idx_be_owner_occurred; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_be_owner_occurred ON public.behavioral_events USING btree (owner_id, occurred_at DESC);

--
-- Name: idx_be_owner_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_be_owner_type ON public.behavioral_events USING btree (owner_id, event_type, occurred_at DESC);

--
-- Name: idx_behav_events_occurred; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_behav_events_occurred ON public.behavioral_events USING btree (occurred_at);

--
-- Name: idx_bes_owner_entity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bes_owner_entity ON public.bulk_edit_snapshots USING btree (owner_id, entity_type, created_at DESC);

--
-- Name: idx_bes_owner_op; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bes_owner_op ON public.bulk_edit_snapshots USING btree (owner_id, op_id);

--
-- Name: idx_bizconn_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bizconn_owner ON public.business_connections USING btree (owner_id);

--
-- Name: idx_bm_nodes_chat; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bm_nodes_chat ON public.bm_telegram_nodes USING btree (tg_chat_id);

--
-- Name: idx_bm_nodes_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bm_nodes_owner ON public.bm_telegram_nodes USING btree (owner_id);

--
-- Name: idx_bm_threads_entity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bm_threads_entity ON public.bm_node_threads USING btree (entity_type, entity_id);

--
-- Name: idx_bm_threads_lookup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bm_threads_lookup ON public.bm_node_threads USING btree (node_id, tg_thread_id);

--
-- Name: idx_bm_threads_node; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bm_threads_node ON public.bm_node_threads USING btree (node_id, status);

--
-- Name: idx_bot_deep_links_bot_param; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_deep_links_bot_param ON public.bot_deep_links USING btree (bot_id, start_param);

--
-- Name: idx_bot_flood_events_bot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_flood_events_bot ON public.bot_flood_events USING btree (bot_id, status);

--
-- Name: idx_bot_mesh_hops_task; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_mesh_hops_task ON public.bot_mesh_hops USING btree (task_id, created_at);

--
-- Name: idx_bot_mesh_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_mesh_owner ON public.bot_mesh_tasks USING btree (owner_id, created_at DESC);

--
-- Name: idx_bot_notify_routes_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_notify_routes_owner ON public.bot_notify_routes USING btree (owner_id);

--
-- Name: idx_bot_sales_delivery_persona; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_sales_delivery_persona ON public.bot_sales_delivery USING btree (persona_id);

--
-- Name: idx_bot_sales_examples_persona; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_sales_examples_persona ON public.bot_sales_examples USING btree (persona_id);

--
-- Name: idx_bot_sales_faq_persona; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_sales_faq_persona ON public.bot_sales_faq USING btree (persona_id);

--
-- Name: idx_bot_sales_orders_customer; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_sales_orders_customer ON public.bot_sales_orders USING btree (owner_id, customer_chat_id);

--
-- Name: idx_bot_sales_promos_persona; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_sales_promos_persona ON public.bot_sales_promos USING btree (persona_id);

--
-- Name: idx_bot_user_facts_lookup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_user_facts_lookup ON public.bot_user_facts USING btree (bot_id, user_id);

--
-- Name: idx_bot_user_memory_lookup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_user_memory_lookup ON public.bot_user_memory USING btree (bot_id, user_id, created_at DESC);

--
-- Name: idx_bot_users_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_users_active ON public.bot_users USING btree (bot_id, is_active);

--
-- Name: idx_bot_users_active_bot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_users_active_bot ON public.bot_users USING btree (bot_id, is_active) WHERE (is_active = true);

--
-- Name: idx_bot_users_bot_first_seen; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_users_bot_first_seen ON public.bot_users USING btree (bot_id, first_seen DESC);

--
-- Name: idx_bot_users_bot_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_users_bot_id ON public.bot_users USING btree (bot_id);

--
-- Name: idx_bot_users_bot_last_seen; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_users_bot_last_seen ON public.bot_users USING btree (bot_id, last_seen DESC NULLS LAST, user_id);

--
-- Name: idx_bot_users_phone; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_users_phone ON public.bot_users USING btree (phone) WHERE (phone IS NOT NULL);

--
-- Name: idx_bot_users_suspect; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_users_suspect ON public.bot_users USING btree (bot_id) WHERE suspect;

--
-- Name: idx_bot_users_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_users_user_id ON public.bot_users USING btree (user_id);

--
-- Name: idx_bot_warehouse_owner_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_warehouse_owner_status ON public.bot_warehouse USING btree (owner_id, status);

--
-- Name: idx_bot_widgets_bot_widget; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_widgets_bot_widget ON public.bot_widgets USING btree (bot_id, widget_id) WHERE (widget_id IS NOT NULL);

--
-- Name: idx_bot_widgets_owner_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bot_widgets_owner_created ON public.bot_widgets USING btree (owner_id, created_at DESC);

--
-- Name: idx_botmother_memory_owner_kind; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_botmother_memory_owner_kind ON public.botmother_memory USING btree (owner_id, kind);

--
-- Name: idx_botmother_memory_owner_updated; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_botmother_memory_owner_updated ON public.botmother_memory USING btree (owner_id, updated_at DESC);

--
-- Name: idx_botmother_memory_tags; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_botmother_memory_tags ON public.botmother_memory USING gin (tags);

--
-- Name: idx_bots_broken; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bots_broken ON public.managed_bots USING btree (added_by) WHERE (fail_streak > 0);

--
-- Name: idx_broadcast_campaign_ops_op; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_broadcast_campaign_ops_op ON public.broadcast_campaign_ops USING btree (op_id);

--
-- Name: idx_broadcast_campaigns_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_broadcast_campaigns_owner ON public.broadcast_campaigns USING btree (owner_id, created_at DESC);

--
-- Name: idx_broadcasts_bot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_broadcasts_bot ON public.broadcasts USING btree (bot_id);

--
-- Name: idx_broadcasts_bot_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_broadcasts_bot_created ON public.broadcasts USING btree (bot_id, created_at DESC);

--
-- Name: idx_broadcasts_scheduled_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_broadcasts_scheduled_id ON public.broadcasts USING btree (scheduled_id) WHERE (scheduled_id IS NOT NULL);

--
-- Name: idx_broadcasts_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_broadcasts_status ON public.broadcasts USING btree (status);

--
-- Name: idx_bsd_handed_off; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bsd_handed_off ON public.bot_sales_dialogs USING btree (handed_off_at) WHERE handed_off;

--
-- Name: idx_bsdemand_chat; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bsdemand_chat ON public.bot_sales_demand USING btree (bot_id, chat_id, created_at DESC);

--
-- Name: idx_bsdemand_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bsdemand_owner ON public.bot_sales_demand USING btree (owner_id, created_at DESC);

--
-- Name: idx_bsdemand_wait; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bsdemand_wait ON public.bot_sales_demand USING btree (persona_id) WHERE (wants_notify AND (notified_at IS NULL));

--
-- Name: idx_bsk_cand_open; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bsk_cand_open ON public.bot_sales_kb_candidates USING btree (owner_id, created_at) WHERE (status = 'proposed'::text);

--
-- Name: idx_bsp_share_demand; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bsp_share_demand ON public.bot_sales_personas USING btree (city) WHERE share_demand;

--
-- Name: idx_bsqc_dialog; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bsqc_dialog ON public.bot_sales_qc_findings USING btree (dialog_id, dialog_last_at);

--
-- Name: idx_bsqc_owner_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bsqc_owner_day ON public.bot_sales_qc_findings USING btree (owner_id, created_at);

--
-- Name: idx_bulk_contact_receipts_recent_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bulk_contact_receipts_recent_owner ON public.bulk_contact_receipts USING btree (owner_id, completed_at DESC, request_id DESC) WHERE ((completed_at IS NOT NULL) AND (result IS NOT NULL) AND (operation IS NOT NULL));

--
-- Name: idx_bulk_ops_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bulk_ops_owner ON public.contact_bulk_ops USING btree (owner_id, status);

--
-- Name: idx_business_bot_identities_conn; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_business_bot_identities_conn ON public.business_bot_identities USING btree (connection_id) WHERE (connection_id IS NOT NULL);

--
-- Name: idx_cb_agent_actions_open; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_agent_actions_open ON public.cb_agent_actions USING btree (community_id, status, created_at DESC);

--
-- Name: idx_cb_ai_drafts_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_ai_drafts_status ON public.cb_ai_drafts USING btree (community_id, status, created_at DESC);

--
-- Name: idx_cb_brain_imported_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_brain_imported_pending ON public.cb_brain_imported USING btree (source_id, processed_at, thread_key);

--
-- Name: idx_cb_brain_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_brain_pending ON public.cb_brain_messages USING btree (community_id, processed_at, created_at);

--
-- Name: idx_cb_communities_chat; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_communities_chat ON public.cb_communities USING btree (tg_chat_id);

--
-- Name: idx_cb_connects_broker; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_connects_broker ON public.cb_connects USING btree (community_id, broker_tg, created_at DESC);

--
-- Name: idx_cb_core_access_until; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_core_access_until ON public.cb_core_access USING btree (until) WHERE (removed_at IS NULL);

--
-- Name: idx_cb_core_charges_comm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_core_charges_comm ON public.cb_core_charges USING btree (community_id, created_at DESC);

--
-- Name: idx_cb_core_invites_link; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_core_invites_link ON public.cb_core_invites USING btree (link);

--
-- Name: idx_cb_core_referrals_inviter; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_core_referrals_inviter ON public.cb_core_referrals USING btree (community_id, inviter_tg);

--
-- Name: idx_cb_create_receipts_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_create_receipts_owner ON public.cb_create_receipts USING btree (owner_id, created_at DESC);

--
-- Name: idx_cb_edges_comm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_edges_comm ON public.cb_edges USING btree (community_id, rel);

--
-- Name: idx_cb_edges_dst; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_edges_dst ON public.cb_edges USING btree (dst_id);

--
-- Name: idx_cb_entities_kind; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_entities_kind ON public.cb_entities USING btree (community_id, kind, status);

--
-- Name: idx_cb_entities_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_entities_owner ON public.cb_entities USING btree (community_id, owner_tg_user_id);

--
-- Name: idx_cb_intros_to; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_intros_to ON public.cb_intros USING btree (community_id, to_tg, status);

--
-- Name: idx_cb_listings_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_listings_status ON public.cb_listings USING btree (community_id, status, kind);

--
-- Name: idx_cb_members_spec; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_members_spec ON public.cb_members USING btree (community_id, lower(specialization));

--
-- Name: idx_cb_mod_log_comm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_mod_log_comm ON public.cb_mod_log USING btree (community_id, created_at DESC);

--
-- Name: idx_cb_open_questions_list; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_open_questions_list ON public.cb_open_questions USING btree (community_id, status, created_at DESC);

--
-- Name: idx_cb_order_events; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_order_events ON public.cb_order_events USING btree (order_id, id);

--
-- Name: idx_cb_orders_seller; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_orders_seller ON public.cb_orders USING btree (community_id, seller_tg, status);

--
-- Name: idx_cb_orders_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_orders_status ON public.cb_orders USING btree (community_id, status, updated_at DESC);

--
-- Name: idx_cb_reviews_target; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_reviews_target ON public.cb_reviews USING btree (community_id, target_tg);

--
-- Name: idx_cb_translations_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_translations_created ON public.cb_translations USING btree (created_at);

--
-- Name: idx_cb_venture_events; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_venture_events ON public.cb_venture_events USING btree (venture_id, id);

--
-- Name: idx_cb_ventures; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cb_ventures ON public.cb_ventures USING btree (community_id, stage, updated_at DESC);

--
-- Name: idx_cf_worker_pool_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cf_worker_pool_owner ON public.cf_worker_pool USING btree (owner_id);

--
-- Name: idx_cg_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cg_owner ON public.contact_groups USING btree (owner_id);

--
-- Name: idx_ch_contact; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ch_contact ON public.contact_history USING btree (contact_id);

--
-- Name: idx_ch_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ch_owner ON public.contact_history USING btree (owner_id);

--
-- Name: idx_change_events_keyword; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_change_events_keyword ON public.search_change_events USING btree (keyword_id, occurred_at DESC);

--
-- Name: idx_change_events_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_change_events_pending ON public.search_change_events USING btree (confirmed, occurred_at) WHERE (confirmed = false);

--
-- Name: idx_channel_checkups_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_channel_checkups_created ON public.channel_checkups USING btree (created_at);

--
-- Name: idx_channel_checkups_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_channel_checkups_pending ON public.channel_checkups USING btree (next_try_at) WHERE (posts_status = 'pending'::text);

--
-- Name: idx_channel_checkups_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_channel_checkups_user ON public.channel_checkups USING btree (user_id, created_at DESC);

--
-- Name: idx_channel_checkups_waiting; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_channel_checkups_waiting ON public.channel_checkups USING btree (wants_admin_at) WHERE ((wants_admin_at IS NOT NULL) AND (installed_at IS NULL));

--
-- Name: idx_channel_identity_history_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_channel_identity_history_owner ON public.channel_identity_history USING btree (owner_id, channel_id, created_at DESC);

--
-- Name: idx_channel_members_channel; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_channel_members_channel ON public.channel_members USING btree (channel_id);

--
-- Name: idx_channel_members_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_channel_members_user ON public.channel_members USING btree (user_id);

--
-- Name: idx_channel_scheduled_posts_op; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_channel_scheduled_posts_op ON public.channel_scheduled_posts USING btree (op_id) WHERE (op_id IS NOT NULL);

--
-- Name: idx_channel_scheduled_posts_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_channel_scheduled_posts_owner ON public.channel_scheduled_posts USING btree (owner_id, channel_id, slot_at);

--
-- Name: idx_chat_warmup_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_warmup_active ON public.chat_warmup_sessions USING btree (status) WHERE (status = 'active'::text);

--
-- Name: idx_chat_warmup_log_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_warmup_log_created ON public.chat_warmup_log USING btree (created_at);

--
-- Name: idx_chat_warmup_log_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_warmup_log_owner ON public.chat_warmup_log USING btree (owner_id, created_at DESC);

--
-- Name: idx_chat_warmup_log_session; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_warmup_log_session ON public.chat_warmup_log USING btree (session_id, created_at DESC);

--
-- Name: idx_chat_warmup_log_session_ok; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_warmup_log_session_ok ON public.chat_warmup_log USING btree (session_id, created_at) WHERE (status = 'ok'::text);

--
-- Name: idx_chat_warmup_owner_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_warmup_owner_status ON public.chat_warmup_sessions USING btree (owner_id, status);

--
-- Name: idx_chatlist_folders_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chatlist_folders_owner ON public.chatlist_folders USING btree (owner_id, created_at DESC);

--
-- Name: idx_chkw_channel; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chkw_channel ON public.channel_tracked_keywords USING btree (channel_id);

--
-- Name: idx_chkw_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chkw_owner ON public.channel_tracked_keywords USING btree (owner_id);

--
-- Name: idx_chrank_keyword; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chrank_keyword ON public.channel_search_rankings USING btree (keyword_id, checked_at DESC);

--
-- Name: idx_clusters_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_clusters_owner ON public.clusters USING btree (owner_id);

--
-- Name: idx_cmh_owner_channel; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cmh_owner_channel ON public.channel_member_history USING btree (owner_id, channel_id, captured_on DESC);

--
-- Name: idx_community_channels_node; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_community_channels_node ON public.community_channels USING btree (node_id);

--
-- Name: idx_community_members_node; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_community_members_node ON public.community_node_members USING btree (node_id, role);

--
-- Name: idx_community_nodes_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_community_nodes_owner ON public.community_nodes USING btree (owner_id, is_active);

--
-- Name: idx_competitors_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_competitors_owner ON public.competitors USING btree (owner_id);

--
-- Name: idx_consent_campaign_recipients_campaign; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_consent_campaign_recipients_campaign ON public.consent_campaign_recipients USING btree (campaign_id);

--
-- Name: idx_consent_campaigns_link; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_consent_campaigns_link ON public.consent_campaigns USING btree (invite_link);

--
-- Name: idx_consent_campaigns_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_consent_campaigns_owner ON public.consent_campaigns USING btree (owner_id, created_at DESC);

--
-- Name: idx_consent_contacts_batch; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_consent_contacts_batch ON public.consent_contacts USING btree (owner_id, batch_id);

--
-- Name: idx_contact_conflicts_contact; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contact_conflicts_contact ON public.contact_conflicts USING btree (contact_id);

--
-- Name: idx_contact_conflicts_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contact_conflicts_owner ON public.contact_conflicts USING btree (owner_id);

--
-- Name: idx_contact_conflicts_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contact_conflicts_pending ON public.contact_conflicts USING btree (owner_id, resolution) WHERE (resolution = 'pending'::text);

--
-- Name: idx_contact_crm_contact; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contact_crm_contact ON public.contact_crm USING btree (contact_id);

--
-- Name: idx_contact_crm_reminder; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contact_crm_reminder ON public.contact_crm USING btree (owner_id, next_reminder_at) WHERE (next_reminder_at IS NOT NULL);

--
-- Name: idx_contact_crm_reminder_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contact_crm_reminder_due ON public.contact_crm USING btree (next_reminder_at) WHERE (next_reminder_at IS NOT NULL);

--
-- Name: idx_contact_crm_stage; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contact_crm_stage ON public.contact_crm USING btree (owner_id, stage);

--
-- Name: idx_contact_group_members_contact; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contact_group_members_contact ON public.contact_group_members USING btree (contact_id);

--
-- Name: idx_contact_rel_a; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contact_rel_a ON public.contact_relationships USING btree (contact_a_id);

--
-- Name: idx_contact_rel_b; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contact_rel_b ON public.contact_relationships USING btree (contact_b_id);

--
-- Name: idx_contact_rel_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contact_rel_owner ON public.contact_relationships USING btree (owner_id);

--
-- Name: idx_contact_versions_contact; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contact_versions_contact ON public.contact_versions USING btree (contact_id);

--
-- Name: idx_contact_versions_num; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_contact_versions_num ON public.contact_versions USING btree (contact_id, version_num);

--
-- Name: idx_contact_versions_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contact_versions_owner ON public.contact_versions USING btree (owner_id);

--
-- Name: idx_content_perf_bot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_content_perf_bot ON public.content_performance USING btree (bot_id, published_at DESC);

--
-- Name: idx_content_perf_engagement; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_content_perf_engagement ON public.content_performance USING btree (bot_id, engagement_rate DESC);

--
-- Name: idx_crm_activity_contact; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_crm_activity_contact ON public.contact_crm_activity USING btree (contact_id);

--
-- Name: idx_crm_activity_deal; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_crm_activity_deal ON public.crm_activity USING btree (deal_id);

--
-- Name: idx_crm_activity_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_crm_activity_owner ON public.contact_crm_activity USING btree (owner_id);

--
-- Name: idx_crm_contacts_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_crm_contacts_owner ON public.crm_contacts USING btree (owner_id);

--
-- Name: idx_crm_contacts_owner_user; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_crm_contacts_owner_user ON public.crm_contacts USING btree (owner_id, tg_user_id);

--
-- Name: idx_crm_deals_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_crm_deals_owner ON public.crm_deals USING btree (owner_id);

--
-- Name: idx_crm_deals_stage; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_crm_deals_stage ON public.crm_deals USING btree (owner_id, stage);

--
-- Name: idx_crm_holdout_exposure_first; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_crm_holdout_exposure_first ON public.crm_holdout_exposure USING btree (owner_id, feature, first_at);

--
-- Name: idx_crm_links_deal; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_crm_links_deal ON public.crm_links USING btree (endpoint_id, deal_ext_id) WHERE (deal_ext_id IS NOT NULL);

--
-- Name: idx_crm_promises_contact; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_crm_promises_contact ON public.crm_promises USING btree (owner_id, contact_id);

--
-- Name: idx_crm_promises_open_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_crm_promises_open_due ON public.crm_promises USING btree (due_at) WHERE (status = 'open'::text);

--
-- Name: idx_crm_reply_nudges_sent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_crm_reply_nudges_sent ON public.crm_reply_nudges USING btree (sent_at);

--
-- Name: idx_crm_stage_history_deal; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_crm_stage_history_deal ON public.crm_stage_history USING btree (owner_id, deal_kind, deal_key, changed_at);

--
-- Name: idx_crm_stage_history_owner_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_crm_stage_history_owner_time ON public.crm_stage_history USING btree (owner_id, changed_at);

--
-- Name: idx_crm_wishes_owner_item; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_crm_wishes_owner_item ON public.crm_wishes USING btree (owner_id, item) WHERE (status = 'open'::text);

--
-- Name: idx_crosspost_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_crosspost_owner ON public.crosspost_links USING btree (owner_id, enabled);

--
-- Name: idx_cs_account; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cs_account ON public.contact_sources USING btree (account_id);

--
-- Name: idx_cs_contact; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cs_contact ON public.contact_sources USING btree (contact_id);

--
-- Name: idx_csl_account; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_csl_account ON public.contact_sync_log USING btree (account_id);

--
-- Name: idx_csl_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_csl_owner ON public.contact_sync_log USING btree (owner_id);

--
-- Name: idx_daughter_groups_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_daughter_groups_active ON public.daughter_groups USING btree (owner_id, mother_ref, status);

--
-- Name: idx_deep_link_visits_link; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_deep_link_visits_link ON public.deep_link_visits USING btree (link_id);

--
-- Name: idx_deep_link_visits_link_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_deep_link_visits_link_user ON public.deep_link_visits USING btree (link_id, user_id);

--
-- Name: idx_deep_links_bot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_deep_links_bot ON public.bot_deep_links USING btree (bot_id);

--
-- Name: idx_device_pairings_code; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_device_pairings_code ON public.device_pairings USING btree (code) WHERE (code IS NOT NULL);

--
-- Name: idx_device_pairings_fp; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_device_pairings_fp ON public.device_pairings USING btree (token_fp) WHERE (token_fp IS NOT NULL);

--
-- Name: idx_device_pairings_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_device_pairings_owner ON public.device_pairings USING btree (owner_id);

--
-- Name: idx_direct_invite_contracts_intent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_direct_invite_contracts_intent ON public.direct_invite_contracts USING btree (owner_id, intent_key, id DESC);

--
-- Name: idx_direct_invite_contracts_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_direct_invite_contracts_owner ON public.direct_invite_contracts USING btree (owner_id, id DESC);

--
-- Name: idx_discovered_bots_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_discovered_bots_owner ON public.discovered_bots USING btree (owner_id, last_seen DESC);

--
-- Name: idx_dl_build; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_dl_build ON public.deploy_log USING btree (build);

--
-- Name: idx_dm_campaign_log_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_dm_campaign_log_user ON public.dm_campaign_log USING btree (tg_user_id, sent_at);

--
-- Name: idx_dm_campaigns_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_dm_campaigns_owner ON public.dm_campaigns USING btree (owner_id, status);

--
-- Name: idx_dm_log_campaign; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_dm_log_campaign ON public.dm_campaign_log USING btree (campaign_id);

--
-- Name: idx_dm_log_dedup_uid; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_dm_log_dedup_uid ON public.dm_campaign_log USING btree (campaign_id, tg_user_id) WHERE ((status = 'sent'::text) AND (tg_user_id <> 0));

--
-- Name: idx_dm_log_dedup_uname; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_dm_log_dedup_uname ON public.dm_campaign_log USING btree (campaign_id, lower(username)) WHERE ((status = 'sent'::text) AND (tg_user_id = 0));

--
-- Name: idx_eco_dna_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_eco_dna_owner ON public.ecosystem_dna USING btree (owner_id);

--
-- Name: idx_eco_drift_eco; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_eco_drift_eco ON public.ecosystem_drift_log USING btree (ecosystem_id, detected_at DESC);

--
-- Name: idx_eco_drift_unresolved; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_eco_drift_unresolved ON public.ecosystem_drift_log USING btree (ecosystem_id, resolved);

--
-- Name: idx_eco_events_eco; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_eco_events_eco ON public.ecosystem_events USING btree (ecosystem_id, occurred_at DESC);

--
-- Name: idx_eco_events_own; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_eco_events_own ON public.ecosystem_events USING btree (owner_id, occurred_at DESC);

--
-- Name: idx_eco_members_eco; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_eco_members_eco ON public.ecosystem_members USING btree (ecosystem_id);

--
-- Name: idx_eco_members_obj; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_eco_members_obj ON public.ecosystem_members USING btree (owner_id, object_type, object_id);

--
-- Name: idx_ecosystem_global_presence_plan; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ecosystem_global_presence_plan ON public.ecosystem_global_presence USING btree (plan_id, ecosystem_id);

--
-- Name: idx_ecosystems_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ecosystems_owner ON public.ecosystems USING btree (owner_id);

--
-- Name: idx_ecosystems_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ecosystems_status ON public.ecosystems USING btree (owner_id, status);

--
-- Name: idx_entity_follows_check; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_entity_follows_check ON public.entity_follows USING btree (last_checked_at NULLS FIRST);

--
-- Name: idx_entity_follows_entity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_entity_follows_entity ON public.entity_follows USING btree (entity_id);

--
-- Name: idx_entity_follows_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_entity_follows_owner ON public.entity_follows USING btree (owner_id);

--
-- Name: idx_entity_radar_chats; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_entity_radar_chats ON public.entity_radar_stats USING btree (distinct_chats DESC);

--
-- Name: idx_entity_radar_first; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_entity_radar_first ON public.entity_radar_stats USING btree (first_seen_at);

--
-- Name: idx_error_reports_new; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_error_reports_new ON public.error_reports USING btree (created_at DESC) WHERE ((status)::text = ANY ((ARRAY['new'::character varying, 'viewing'::character varying])::text[]));

--
-- Name: idx_error_reports_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_error_reports_status ON public.error_reports USING btree (status, created_at DESC);

--
-- Name: idx_error_reports_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_error_reports_user ON public.error_reports USING btree (user_id, created_at DESC);

--
-- Name: idx_exp_assignments_bot_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_exp_assignments_bot_user ON public.experiment_assignments USING btree (bot_id, user_id);

--
-- Name: idx_exp_assignments_bot_user_exp; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_exp_assignments_bot_user_exp ON public.experiment_assignments USING btree (bot_id, user_id, experiment_id);

--
-- Name: idx_exp_assignments_variant_converted; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_exp_assignments_variant_converted ON public.experiment_assignments USING btree (variant_id, converted);

--
-- Name: idx_experiment_assignments_experiment; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_experiment_assignments_experiment ON public.experiment_assignments USING btree (experiment_id);

--
-- Name: idx_experiment_variants_experiment; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_experiment_variants_experiment ON public.experiment_variants USING btree (experiment_id);

--
-- Name: idx_experiments_active_sweep; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_experiments_active_sweep ON public.experiments USING btree (status, started_at) WHERE (status = 'active'::text);

--
-- Name: idx_export_jobs_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_export_jobs_owner ON public.contact_export_jobs USING btree (owner_id, status);

--
-- Name: idx_factory_launch_receipts_op; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_factory_launch_receipts_op ON public.factory_launch_receipts USING btree (op_id) WHERE (op_id IS NOT NULL);

--
-- Name: idx_farm_account_pace_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_farm_account_pace_owner ON public.farm_account_pace USING btree (owner_id);

--
-- Name: idx_farm_catalogue_bookmarks_owner_order; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_farm_catalogue_bookmarks_owner_order ON public.farm_catalogue_bookmarks USING btree (owner_id, pinned_at DESC, resource_id DESC);

--
-- Name: idx_farm_create_jobs_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_farm_create_jobs_owner ON public.farm_create_jobs USING btree (owner_id, status);

--
-- Name: idx_farm_order_items_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_farm_order_items_due ON public.farm_order_items USING btree (order_id, status, next_attempt_at);

--
-- Name: idx_farm_orders_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_farm_orders_owner ON public.farm_orders USING btree (owner_id, status);

--
-- Name: idx_farm_post_log_resource_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_farm_post_log_resource_day ON public.farm_post_log USING btree (resource_id, posted_at) WHERE ok;

--
-- Name: idx_farm_post_log_scheduled_ahead; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_farm_post_log_scheduled_ahead ON public.farm_post_log USING btree (resource_id, slot_at) WHERE (scheduled AND ok);

--
-- Name: idx_farm_profiles_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_farm_profiles_owner ON public.farm_profiles USING btree (owner_id);

--
-- Name: idx_farm_resources_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_farm_resources_due ON public.farm_resources USING btree (next_post_at) WHERE (status = ANY (ARRAY['warming'::text, 'ready'::text, 'reserved'::text]));

--
-- Name: idx_farm_resources_owner_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_farm_resources_owner_status ON public.farm_resources USING btree (owner_id, status, created_at);

--
-- Name: idx_farm_templates_profile; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_farm_templates_profile ON public.farm_templates USING btree (profile_id);

--
-- Name: idx_fleet_pacing_events_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_fleet_pacing_events_created ON public.fleet_pacing_events USING btree (created_at);

--
-- Name: idx_flood_log_account; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_flood_log_account ON public.account_flood_log USING btree (account_id, created_at DESC);

--
-- Name: idx_flood_log_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_flood_log_created ON public.account_flood_log USING btree (created_at);

--
-- Name: idx_flow_definitions_inbound; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_flow_definitions_inbound ON public.flow_definitions USING btree (inbound_token) WHERE (inbound_token IS NOT NULL);

--
-- Name: idx_flow_definitions_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_flow_definitions_owner ON public.flow_definitions USING btree (owner_id, id DESC);

--
-- Name: idx_flow_runs_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_flow_runs_due ON public.flow_runs USING btree (next_run_at) WHERE (status = ANY (ARRAY['running'::text, 'waiting'::text]));

--
-- Name: idx_flow_runs_event_once; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_flow_runs_event_once ON public.flow_runs USING btree (flow_id, trigger_node, trigger_event_id) WHERE (trigger_event_id IS NOT NULL);

--
-- Name: idx_flow_runs_flow; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_flow_runs_flow ON public.flow_runs USING btree (flow_id, id DESC);

--
-- Name: idx_follow_events_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_follow_events_owner ON public.entity_follow_events USING btree (owner_id, detected_at DESC);

--
-- Name: idx_follow_events_unnotified; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_follow_events_unnotified ON public.entity_follow_events USING btree (notified) WHERE (NOT notified);

--
-- Name: idx_funnel_steps_funnel; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_funnel_steps_funnel ON public.funnel_steps USING btree (funnel_id);

--
-- Name: idx_funnel_steps_funnel_order; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_funnel_steps_funnel_order ON public.funnel_steps USING btree (funnel_id, step_order);

--
-- Name: idx_funnel_subs_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_funnel_subs_active ON public.funnel_subscriptions USING btree (next_send_at) WHERE ((completed = false) AND (dropped = false));

--
-- Name: idx_funnel_subs_dropped; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_funnel_subs_dropped ON public.funnel_subscriptions USING btree (funnel_id, dropped) WHERE (dropped = true);

--
-- Name: idx_funnel_subs_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_funnel_subs_due ON public.funnel_subscriptions USING btree (next_send_at) WHERE (completed = false);

--
-- Name: idx_funnel_subs_funnel_completed; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_funnel_subs_funnel_completed ON public.funnel_subscriptions USING btree (funnel_id, completed) WHERE (completed = false);

--
-- Name: idx_funnel_subs_funnel_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_funnel_subs_funnel_user ON public.funnel_subscriptions USING btree (funnel_id, user_id);

--
-- Name: idx_funnel_subs_next_send; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_funnel_subs_next_send ON public.funnel_subscriptions USING btree (next_send_at) WHERE ((completed = false) AND ((dropped IS NULL) OR (dropped = false)));

--
-- Name: idx_funnel_subs_workflow_run; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_funnel_subs_workflow_run ON public.funnel_subscriptions USING btree (workflow_run_id) WHERE (workflow_run_id IS NOT NULL);

--
-- Name: idx_funnels_bot_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_funnels_bot_active ON public.funnels USING btree (bot_id) WHERE (is_active = true);

--
-- Name: idx_geo_channel_series_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_geo_channel_series_due ON public.geo_channel_series USING btree (due_at, owner_id, family) WHERE (status = 'active'::text);

--
-- Name: idx_ghost_action_log_profile_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ghost_action_log_profile_time ON public.ghost_action_log USING btree (ghost_profile_id, executed_at DESC);

--
-- Name: idx_gift_inventory_account; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gift_inventory_account ON public.gift_inventory USING btree (account_id);

--
-- Name: idx_gift_inventory_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gift_inventory_owner ON public.gift_inventory USING btree (owner_id);

--
-- Name: idx_gift_inventory_transferable; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gift_inventory_transferable ON public.gift_inventory USING btree (owner_id, is_transferable);

--
-- Name: idx_gift_recipients_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gift_recipients_owner ON public.gift_recipients USING btree (owner_id);

--
-- Name: idx_gift_transfer_items_account; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gift_transfer_items_account ON public.gift_transfer_items USING btree (account_id);

--
-- Name: idx_gift_transfer_items_inventory; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gift_transfer_items_inventory ON public.gift_transfer_items USING btree (inventory_id);

--
-- Name: idx_gift_transfer_items_plan; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gift_transfer_items_plan ON public.gift_transfer_items USING btree (plan_id);

--
-- Name: idx_gift_transfer_items_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gift_transfer_items_status ON public.gift_transfer_items USING btree (plan_id, status);

--
-- Name: idx_gift_transfer_ops_operation; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gift_transfer_ops_operation ON public.gift_transfer_ops USING btree (operation_id);

--
-- Name: idx_gift_transfer_ops_plan; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gift_transfer_ops_plan ON public.gift_transfer_ops USING btree (plan_id);

--
-- Name: idx_gift_transfer_plans_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gift_transfer_plans_owner ON public.gift_transfer_plans USING btree (owner_id);

--
-- Name: idx_gift_transfer_plans_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gift_transfer_plans_status ON public.gift_transfer_plans USING btree (owner_id, status);

--
-- Name: idx_gift_transfer_reports_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gift_transfer_reports_owner ON public.gift_transfer_reports USING btree (owner_id);

--
-- Name: idx_gift_transfer_reports_plan; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gift_transfer_reports_plan ON public.gift_transfer_reports USING btree (plan_id);

--
-- Name: idx_gp_plans_ecosystem; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gp_plans_ecosystem ON public.global_presence_plans USING btree (ecosystem_id) WHERE (ecosystem_id IS NOT NULL);

--
-- Name: idx_gpp_owner_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gpp_owner_status ON public.global_presence_plans USING btree (owner_id, status, created_at DESC);

--
-- Name: idx_gpt_done_assets; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gpt_done_assets ON public.global_presence_targets USING btree (plan_id, asset_type) WHERE (status = 'done'::text);

--
-- Name: idx_gpt_final_username; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gpt_final_username ON public.global_presence_targets USING btree (final_username) WHERE (final_username IS NOT NULL);

--
-- Name: idx_gpt_plan_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gpt_plan_pending ON public.global_presence_targets USING btree (plan_id, id) WHERE (status = 'pending'::text);

--
-- Name: idx_gpt_plan_role; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gpt_plan_role ON public.global_presence_targets USING btree (plan_id, role);

--
-- Name: idx_gpt_plan_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gpt_plan_status ON public.global_presence_targets USING btree (plan_id, status);

--
-- Name: idx_growth_actions_goal; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_growth_actions_goal ON public.growth_actions USING btree (goal_id, executed_at DESC);

--
-- Name: idx_growth_asset_goals_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_growth_asset_goals_owner ON public.growth_asset_goals USING btree (owner_id, deadline);

--
-- Name: idx_growth_goals_owner_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_growth_goals_owner_active ON public.growth_goals USING btree (owner_id) WHERE ((status)::text = 'active'::text);

--
-- Name: idx_growth_goals_updated; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_growth_goals_updated ON public.growth_goals USING btree (updated_at NULLS FIRST) WHERE ((status)::text = 'active'::text);

--
-- Name: idx_guard_captcha_expires; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_guard_captcha_expires ON public.guard_captcha_pending USING btree (expires_at);

--
-- Name: idx_guard_chats_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_guard_chats_owner ON public.guard_chats USING btree (owner_id);

--
-- Name: idx_health_hist_account; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_health_hist_account ON public.account_health_history USING btree (account_id, recorded_at DESC);

--
-- Name: idx_health_hist_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_health_hist_owner ON public.account_health_history USING btree (owner_id, recorded_at DESC);

--
-- Name: idx_health_snapshots_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_health_snapshots_at ON public.system_health_snapshots USING btree (snapshot_at);

--
-- Name: idx_host_offerings_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_host_offerings_active ON public.host_offerings USING btree (is_active, kind);

--
-- Name: idx_host_offerings_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_host_offerings_owner ON public.host_offerings USING btree (owner_id);

--
-- Name: idx_host_rentals_provider; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_host_rentals_provider ON public.host_rentals USING btree (provider_id, status);

--
-- Name: idx_host_rentals_tenant; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_host_rentals_tenant ON public.host_rentals USING btree (tenant_id, status);

--
-- Name: idx_identity_contact; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_identity_contact ON public.contact_identity_graph USING btree (contact_id);

--
-- Name: idx_identity_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_identity_type ON public.contact_identity_graph USING btree (owner_id, identity_type);

--
-- Name: idx_impolicy_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_impolicy_active ON public.immunity_policy USING btree (owner_id, until);

--
-- Name: idx_imrules_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_imrules_owner ON public.immunity_rules USING btree (owner_id, enabled);

--
-- Name: idx_imsig_threat; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_imsig_threat ON public.immunity_signatures USING btree (owner_id, threat_level, updated_at DESC);

--
-- Name: idx_inactivity_alerts_bot_rule; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_inactivity_alerts_bot_rule ON public.inactivity_alerts_sent USING btree (bot_id, rule_id, sent_at DESC);

--
-- Name: idx_inbox_messages_owner_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_inbox_messages_owner_date ON public.inbox_messages USING btree (owner_id, msg_date DESC);

--
-- Name: idx_inbox_messages_owner_peer; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_inbox_messages_owner_peer ON public.inbox_messages USING btree (owner_id, peer_user_id, msg_date DESC);

--
-- Name: idx_infra_alerts_first_seen; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_infra_alerts_first_seen ON public.infrastructure_alerts USING btree (first_seen_at);

--
-- Name: idx_infra_memory_accounts_account; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_infra_memory_accounts_account ON public.infra_memory_accounts USING btree (account_id);

--
-- Name: idx_infra_memory_accounts_updated; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_infra_memory_accounts_updated ON public.infra_memory_accounts USING btree (updated_at);

--
-- Name: idx_infra_memory_proxies_updated; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_infra_memory_proxies_updated ON public.infra_memory_proxies USING btree (updated_at);

--
-- Name: idx_infrastructure_alerts_owner_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_infrastructure_alerts_owner_active ON public.infrastructure_alerts USING btree (owner_id, is_active, first_seen_at DESC);

--
-- Name: idx_integration_events_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_integration_events_created ON public.integration_events USING btree (created_at);

--
-- Name: idx_integration_events_unfanned; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_integration_events_unfanned ON public.integration_events USING btree (id) WHERE (fanned_out_at IS NULL);

--
-- Name: idx_intent_hits_owner_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_intent_hits_owner_time ON public.vault_intent_hits USING btree (owner_id, created_at DESC);

--
-- Name: idx_intent_hits_rule; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_intent_hits_rule ON public.vault_intent_hits USING btree (rule_id, created_at DESC);

--
-- Name: idx_invite_overflow_owner_channel; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_invite_overflow_owner_channel ON public.invite_overflow_channels USING btree (owner_id, channel_id);

--
-- Name: idx_invite_target_log_owner_group; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_invite_target_log_owner_group ON public.invite_target_log USING btree (owner_id, group_key);

--
-- Name: idx_iol_op_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_iol_op_id ON public.intent_operation_links USING btree (op_id);

--
-- Name: idx_keyword_stats_bot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_keyword_stats_bot ON public.keyword_stats USING btree (bot_id, count DESC);

--
-- Name: idx_keywords_bot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_keywords_bot ON public.tracked_keywords USING btree (bot_id);

--
-- Name: idx_keywords_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_keywords_owner ON public.tracked_keywords USING btree (owner_id);

--
-- Name: idx_kw_hits_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_kw_hits_owner ON public.keyword_hits USING btree (owner_id, caught_at DESC);

--
-- Name: idx_kw_watchers_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_kw_watchers_active ON public.keyword_watchers USING btree (status) WHERE (status = 'active'::text);

--
-- Name: idx_kw_watchers_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_kw_watchers_owner ON public.keyword_watchers USING btree (owner_id, status);

--
-- Name: idx_lead_actions_lead; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_lead_actions_lead ON public.lead_actions USING btree (lead_id, created_at DESC);

--
-- Name: idx_lead_actions_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_lead_actions_owner ON public.lead_actions USING btree (owner_id, created_at DESC);

--
-- Name: idx_lead_batches_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_lead_batches_created ON public.lead_batches USING btree (created_at);

--
-- Name: idx_lead_templates_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_lead_templates_owner ON public.lead_templates USING btree (owner_id, id);

--
-- Name: idx_linked_users_a; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_linked_users_a ON public.linked_platform_users USING btree (owner_id_a);

--
-- Name: idx_linked_users_b; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_linked_users_b ON public.linked_platform_users USING btree (owner_id_b);

--
-- Name: idx_llm_cooldowns_until; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_llm_cooldowns_until ON public.llm_cooldowns USING btree (until);

--
-- Name: idx_llm_owner_usage_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_llm_owner_usage_day ON public.llm_owner_usage USING btree (day);

--
-- Name: idx_llm_owner_usage_owner_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_llm_owner_usage_owner_day ON public.llm_owner_usage USING btree (owner_id, day DESC);

--
-- Name: idx_llm_usage_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_llm_usage_day ON public.llm_usage USING btree (day);

--
-- Name: idx_managed_bots_acc_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_managed_bots_acc_id ON public.managed_bots USING btree (acc_id);

--
-- Name: idx_managed_bots_added_by; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_managed_bots_added_by ON public.managed_bots USING btree (added_by);

--
-- Name: idx_managed_bots_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_managed_bots_owner ON public.managed_bots USING btree (added_by, added_at DESC);

--
-- Name: idx_managed_bots_profile_checked; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_managed_bots_profile_checked ON public.managed_bots USING btree (profile_checked_at NULLS FIRST) WHERE (is_active = true);

--
-- Name: idx_managed_channels_acc; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_managed_channels_acc ON public.managed_channels USING btree (acc_id);

--
-- Name: idx_managed_channels_influence; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_managed_channels_influence ON public.managed_channels USING btree (owner_id, influence DESC);

--
-- Name: idx_managed_channels_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_managed_channels_owner ON public.managed_channels USING btree (owner_id);

--
-- Name: idx_managed_channels_owner_admin; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_managed_channels_owner_admin ON public.managed_channels USING btree (owner_id, is_admin);

--
-- Name: idx_managed_channels_tg_blocked; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_managed_channels_tg_blocked ON public.managed_channels USING btree (owner_id, tg_blocked_at) WHERE (tg_blocked_at IS NOT NULL);

--
-- Name: idx_managed_channels_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_managed_channels_type ON public.managed_channels USING btree (owner_id, type);

--
-- Name: idx_media_uploads_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_media_uploads_created ON public.media_uploads USING btree (created_at);

--
-- Name: idx_media_uploads_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_media_uploads_owner ON public.media_uploads USING btree (owner_id, created_at);

--
-- Name: idx_mesh_queue_pending_mesh; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_mesh_queue_pending_mesh ON public.mesh_queue USING btree (mesh_id, target_id, source_msg_id) WHERE (status = 'pending'::text);

--
-- Name: idx_mirror_bots_bot_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_mirror_bots_bot_id ON public.mirror_bots USING btree (bot_id);

--
-- Name: idx_name_history_entity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_name_history_entity ON public.entity_name_history USING btree (entity_id, seen_at DESC);

--
-- Name: idx_name_history_username; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_name_history_username ON public.entity_name_history USING btree (username) WHERE (username IS NOT NULL);

--
-- Name: idx_narrative_campaigns_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_narrative_campaigns_owner ON public.narrative_campaigns USING btree (owner_id, status);

--
-- Name: idx_narrative_campaigns_owner_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_narrative_campaigns_owner_time ON public.narrative_campaigns USING btree (owner_id, created_at DESC);

--
-- Name: idx_narrative_posts_campaign; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_narrative_posts_campaign ON public.narrative_posts USING btree (campaign_id, status);

--
-- Name: idx_narrative_posts_channel; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_narrative_posts_channel ON public.narrative_posts USING btree (channel_id);

--
-- Name: idx_narrative_posts_scheduled; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_narrative_posts_scheduled ON public.narrative_posts USING btree (scheduled_at) WHERE ((status)::text = 'pending'::text);

--
-- Name: idx_network_edges_instance; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_network_edges_instance ON public.network_edges USING btree (instance_id);

--
-- Name: idx_network_instances_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_network_instances_owner ON public.network_instances USING btree (owner_id, created_at DESC);

--
-- Name: idx_network_nodes_instance; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_network_nodes_instance ON public.network_nodes USING btree (instance_id);

--
-- Name: idx_niche_actions_asset; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_niche_actions_asset ON public.niche_asset_actions USING btree (asset_id, created_at DESC);

--
-- Name: idx_niche_actions_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_niche_actions_owner ON public.niche_asset_actions USING btree (owner_id, created_at DESC);

--
-- Name: idx_niche_assets_campaign; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_niche_assets_campaign ON public.niche_assets USING btree (campaign_id, status, score DESC);

--
-- Name: idx_niche_assets_owner_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_niche_assets_owner_status ON public.niche_assets USING btree (owner_id, status);

--
-- Name: idx_niche_campaigns_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_niche_campaigns_owner ON public.niche_campaigns USING btree (owner_id, created_at DESC);

--
-- Name: idx_niche_growth_targets_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_niche_growth_targets_owner ON public.niche_growth_targets USING btree (owner_id);

--
-- Name: idx_niche_growth_targets_owner_kw; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_niche_growth_targets_owner_kw ON public.niche_growth_targets USING btree (owner_id, keyword);

--
-- Name: idx_niche_profiles_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_niche_profiles_owner ON public.account_niche_profiles USING btree (owner_id);

--
-- Name: idx_notary_obs_watch; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_notary_obs_watch ON public.notary_observations USING btree (watch_id, observed_at);

--
-- Name: idx_notary_watches_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_notary_watches_due ON public.notary_watches USING btree (next_check_at) WHERE (status = 'active'::text);

--
-- Name: idx_notary_watches_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_notary_watches_owner ON public.notary_watches USING btree (owner_id, created_at DESC);

--
-- Name: idx_notification_dedup_sent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_notification_dedup_sent ON public.notification_dedup USING btree (last_sent);

--
-- Name: idx_notification_feed_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_notification_feed_created ON public.notification_feed USING btree (created_at);

--
-- Name: idx_notification_feed_live; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_notification_feed_live ON public.notification_feed USING btree (owner_id, live_key) WHERE (live_key IS NOT NULL);

--
-- Name: idx_notification_feed_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_notification_feed_owner ON public.notification_feed USING btree (owner_id, created_at DESC);

--
-- Name: idx_notification_feed_unread; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_notification_feed_unread ON public.notification_feed USING btree (owner_id) WHERE (read_at IS NULL);

--
-- Name: idx_notification_held_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_notification_held_user ON public.notification_held USING btree (user_id, id);

--
-- Name: idx_notification_outbox_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_notification_outbox_due ON public.notification_outbox USING btree (next_attempt_at);

--
-- Name: idx_notification_outbox_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_notification_outbox_user ON public.notification_outbox USING btree (user_id);

--
-- Name: idx_obs_state_keyword; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_obs_state_keyword ON public.observation_state USING btree (keyword_id);

--
-- Name: idx_observation_state_account; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_observation_state_account ON public.observation_state USING btree (account_id);

--
-- Name: idx_observations_entity_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_observations_entity_time ON public.search_observations USING btree (entity_id, observed_at DESC);

--
-- Name: idx_observations_snapshot_entity; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_observations_snapshot_entity ON public.search_observations USING btree (snapshot_id, entity_id);

--
-- Name: idx_onboarding_step_log_start; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_onboarding_step_log_start ON public.onboarding_step_log USING btree (done_at) WHERE (step_id = 'start'::text);

--
-- Name: idx_op_audit_account_action; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_op_audit_account_action ON public.operation_audit USING btree (account_id, action, occurred_at DESC);

--
-- Name: idx_op_audit_op; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_op_audit_op ON public.operation_audit USING btree (operation_id, occurred_at DESC);

--
-- Name: idx_op_audit_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_op_audit_owner ON public.operation_audit USING btree (owner_id, occurred_at DESC);

--
-- Name: idx_op_circuit_breaker_open; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_op_circuit_breaker_open ON public.op_circuit_breaker USING btree (cooldown_until) WHERE (tripped_at IS NOT NULL);

--
-- Name: idx_op_log_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_op_log_created ON public.operation_log USING btree (created_at);

--
-- Name: idx_op_log_op; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_op_log_op ON public.operation_log USING btree (op_id);

--
-- Name: idx_op_log_op_outcome; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_op_log_op_outcome ON public.operation_log USING btree (op_id, outcome);

--
-- Name: idx_op_queue_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_op_queue_active ON public.operation_queue USING btree (owner_id, created_at DESC) WHERE (status = ANY (ARRAY['pending'::text, 'running'::text]));

--
-- Name: idx_op_queue_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_op_queue_owner ON public.operation_queue USING btree (owner_id, status);

--
-- Name: idx_op_queue_owner_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_op_queue_owner_created ON public.operation_queue USING btree (owner_id, created_at DESC);

--
-- Name: idx_op_queue_owner_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_op_queue_owner_status ON public.operation_queue USING btree (owner_id, status, created_at DESC);

--
-- Name: idx_op_queue_scheduled; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_op_queue_scheduled ON public.operation_queue USING btree (scheduled_for) WHERE ((scheduled_for IS NOT NULL) AND (status = 'pending'::text));

--
-- Name: idx_op_queue_status_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_op_queue_status_created ON public.operation_queue USING btree (status, created_at) WHERE (status = ANY (ARRAY['pending'::text, 'running'::text]));

--
-- Name: idx_operation_audit_account; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_operation_audit_account ON public.operation_audit USING btree (account_id, action);

--
-- Name: idx_operation_audit_occurred; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_operation_audit_occurred ON public.operation_audit USING btree (occurred_at);

--
-- Name: idx_operation_log_target_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_operation_log_target_created ON public.operation_log USING btree (target, created_at);

--
-- Name: idx_operation_queue_cancel_orphans; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_operation_queue_cancel_orphans ON public.operation_queue USING btree (finished_at) WHERE ((status = 'cancelled'::text) AND (result IS NULL));

--
-- Name: idx_operation_queue_notified; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_operation_queue_notified ON public.operation_queue USING btree (notified_at) WHERE (notified_at IS NOT NULL);

--
-- Name: idx_operation_queue_pause_requested; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_operation_queue_pause_requested ON public.operation_queue USING btree (id) WHERE (pause_requested AND (status = 'pending'::text));

--
-- Name: idx_operation_queue_running_claimed; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_operation_queue_running_claimed ON public.operation_queue USING btree (claimed_by) WHERE (status = 'running'::text);

--
-- Name: idx_operation_queue_scheduled; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_operation_queue_scheduled ON public.operation_queue USING btree (scheduled_for) WHERE (status = 'pending'::text);

--
-- Name: idx_opq_approval; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_opq_approval ON public.operation_queue USING btree (requires_approval, status) WHERE (requires_approval = true);

--
-- Name: idx_org_events_kind; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_org_events_kind ON public.organism_events USING btree (owner_id, kind, created_at DESC);

--
-- Name: idx_org_events_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_org_events_owner ON public.organism_events USING btree (owner_id, created_at DESC);

--
-- Name: idx_owner_sessions_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_owner_sessions_owner ON public.owner_sessions USING btree (owner_id, last_seen_at DESC);

--
-- Name: idx_owner_sessions_revoked; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_owner_sessions_revoked ON public.owner_sessions USING btree (revoked_at) WHERE (revoked_at IS NOT NULL);

--
-- Name: idx_pacing_log_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_pacing_log_owner ON public.adaptive_pacing_log USING btree (owner_id, created_at);

--
-- Name: idx_parsed_audience_dedup; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_parsed_audience_dedup ON public.parsed_audiences USING btree (owner_id, source_id, tg_user_id);

--
-- Name: idx_parsed_audience_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_parsed_audience_owner ON public.parsed_audiences USING btree (owner_id, parsed_at DESC);

--
-- Name: idx_parser_runs_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_parser_runs_owner ON public.parser_runs USING btree (owner_id, started_at DESC);

--
-- Name: idx_payments_reference; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_payments_reference ON public.payments USING btree (reference);

--
-- Name: idx_payments_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_payments_status ON public.payments USING btree (status);

--
-- Name: idx_payments_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_payments_user ON public.payments USING btree (user_id);

--
-- Name: idx_persona_memory_persona_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_persona_memory_persona_time ON public.persona_memory USING btree (persona_id, created_at DESC);

--
-- Name: idx_persona_peers_recent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_persona_peers_recent ON public.persona_peers USING btree (persona_id, last_seen DESC);

--
-- Name: idx_persona_profiles_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_persona_profiles_owner ON public.persona_profiles USING btree (owner_id) WHERE (is_active = true);

--
-- Name: idx_phone_owner_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_phone_owner_owner ON public.phone_owner_links USING btree (owner_id);

--
-- Name: idx_phone_owner_phone; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_phone_owner_phone ON public.phone_owner_links USING btree (phone);

--
-- Name: idx_plat_ref_referred; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_plat_ref_referred ON public.platform_referrals USING btree (referred_id);

--
-- Name: idx_plat_ref_referrer; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_plat_ref_referrer ON public.platform_referrals USING btree (referrer_id);

--
-- Name: idx_platform_admin_sessions_alive; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_platform_admin_sessions_alive ON public.platform_admin_sessions USING btree (expires_at);

--
-- Name: idx_platform_proxy_valid; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_platform_proxy_valid ON public.platform_proxy_pool USING btree (is_valid, latency_ms);

--
-- Name: idx_platform_referrals_referrer; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_platform_referrals_referrer ON public.platform_referrals USING btree (referrer_id, created_at DESC);

--
-- Name: idx_platform_users_is_banned; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_platform_users_is_banned ON public.platform_users USING btree (is_banned);

--
-- Name: idx_platform_users_last_seen; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_platform_users_last_seen ON public.platform_users USING btree (last_seen DESC);

--
-- Name: idx_platform_users_plan; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_platform_users_plan ON public.platform_users USING btree (current_plan);

--
-- Name: idx_platform_users_plan_expires; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_platform_users_plan_expires ON public.platform_users USING btree (plan_expires_at);

--
-- Name: idx_platform_users_registered; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_platform_users_registered ON public.platform_users USING btree (registered_at DESC);

--
-- Name: idx_platform_users_seen; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_platform_users_seen ON public.platform_users USING btree (first_seen);

--
-- Name: idx_platform_users_uid; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_platform_users_uid ON public.platform_users USING btree (user_id);

--
-- Name: idx_pos_hist_bot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_pos_hist_bot ON public.position_history USING btree (bot_id, keyword, checked_at DESC);

--
-- Name: idx_post_templates_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_post_templates_owner ON public.post_templates USING btree (owner_id);

--
-- Name: idx_pp_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_pp_owner ON public.presence_packs USING btree (owner_id);

--
-- Name: idx_private_factory_lease_wait_deadline; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_private_factory_lease_wait_deadline ON public.private_factory_lease_wait USING btree (wake_deadline, op_id);

--
-- Name: idx_process_heartbeats_seen; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_process_heartbeats_seen ON public.process_heartbeats USING btree (last_seen);

--
-- Name: idx_project_create_receipts_op; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_project_create_receipts_op ON public.project_create_receipts USING btree (op_id);

--
-- Name: idx_promo_logs_owner_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_promo_logs_owner_time ON public.promo_logs USING btree (owner_id, created_at DESC);

--
-- Name: idx_promo_orders_owner_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_promo_orders_owner_status ON public.promo_orders USING btree (owner_id, status, created_at DESC);

--
-- Name: idx_proxies_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_proxies_active ON public.user_proxies USING btree (is_active) WHERE is_active;

--
-- Name: idx_proxies_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_proxies_owner ON public.user_proxies USING btree (owner_id);

--
-- Name: idx_proxy_health_checked; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_proxy_health_checked ON public.proxy_health_log USING btree (checked_at);

--
-- Name: idx_proxy_health_proxy; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_proxy_health_proxy ON public.proxy_health_log USING btree (proxy_id, checked_at DESC);

--
-- Name: idx_proxy_outages_open; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_proxy_outages_open ON public.proxy_outages USING btree (proxy_id) WHERE (ended_at IS NULL);

--
-- Name: idx_proxy_outages_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_proxy_outages_owner ON public.proxy_outages USING btree (owner_id, started_at DESC);

--
-- Name: idx_proxy_perf_url; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_proxy_perf_url ON public.proxy_performance USING btree (proxy_url, tested_at);

--
-- Name: idx_proxy_quality_proxy; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_proxy_quality_proxy ON public.proxy_quality_log USING btree (proxy_id, checked_at DESC);

--
-- Name: idx_proxy_quality_recent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_proxy_quality_recent ON public.proxy_quality_log USING btree (checked_at DESC);

--
-- Name: idx_ract_log_session; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ract_log_session ON public.resource_activity_log USING btree (session_id);

--
-- Name: idx_ract_sessions_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ract_sessions_owner ON public.resource_activity_sessions USING btree (owner_id);

--
-- Name: idx_ract_sessions_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ract_sessions_status ON public.resource_activity_sessions USING btree (status);

--
-- Name: idx_ranking_alerts_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ranking_alerts_owner ON public.ranking_alerts USING btree (owner_id, created_at DESC);

--
-- Name: idx_ranking_alerts_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ranking_alerts_pending ON public.ranking_alerts USING btree (owner_id) WHERE (acknowledged = false);

--
-- Name: idx_rankings_bot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rankings_bot ON public.search_rankings USING btree (bot_id, checked_at DESC);

--
-- Name: idx_rankings_keyword; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rankings_keyword ON public.search_rankings USING btree (keyword_id, checked_at DESC);

--
-- Name: idx_recovery_events_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_recovery_events_created ON public.recovery_events USING btree (created_at);

--
-- Name: idx_recovery_events_owner_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_recovery_events_owner_created ON public.recovery_events USING btree (owner_id, created_at DESC);

--
-- Name: idx_recovery_events_owner_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_recovery_events_owner_status ON public.recovery_events USING btree (owner_id, status);

--
-- Name: idx_ref_conv_occurred; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ref_conv_occurred ON public.referral_conversions USING btree (occurred_at);

--
-- Name: idx_ref_conv_referrer; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ref_conv_referrer ON public.referral_conversions USING btree (referrer_id, bot_id);

--
-- Name: idx_referral_commissions_referrer; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_referral_commissions_referrer ON public.referral_commissions USING btree (referrer_id, created_at DESC);

--
-- Name: idx_referrals_bot_referrer; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_referrals_bot_referrer ON public.referrals USING btree (bot_id, referrer_user_id);

--
-- Name: idx_reg_check_cache_checked_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_reg_check_cache_checked_at ON public.reg_check_cache USING btree (checked_at DESC);

--
-- Name: idx_reg_check_views_owner_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_reg_check_views_owner_time ON public.reg_check_views USING btree (owner_id, checked_at DESC);

--
-- Name: idx_rehab_events_acc; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rehab_events_acc ON public.account_rehab_events USING btree (acc_id, at DESC);

--
-- Name: idx_rehab_unannounced; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rehab_unannounced ON public.account_rehab_state USING btree (owner_id) WHERE (phase = ANY (ARRAY['freed'::text, 'stuck'::text]));

--
-- Name: idx_relay_messages_fwd; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_relay_messages_fwd ON public.relay_messages USING btree (forwarded_msg_id) WHERE (forwarded_msg_id IS NOT NULL);

--
-- Name: idx_relay_messages_session; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_relay_messages_session ON public.relay_messages USING btree (session_id, created_at DESC);

--
-- Name: idx_relay_sessions_bot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_relay_sessions_bot ON public.relay_sessions USING btree (bot_id, last_activity DESC);

--
-- Name: idx_resource_activity_log_performed; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_resource_activity_log_performed ON public.resource_activity_log USING btree (performed_at);

--
-- Name: idx_restriction_events_account_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_restriction_events_account_created ON public.restriction_events USING btree (account_id, created_at);

--
-- Name: idx_restriction_events_bot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_restriction_events_bot ON public.restriction_events USING btree (bot_id) WHERE (bot_id IS NOT NULL);

--
-- Name: idx_restriction_events_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_restriction_events_created ON public.restriction_events USING btree (created_at);

--
-- Name: idx_restriction_events_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_restriction_events_owner ON public.restriction_events USING btree (owner_id, created_at DESC);

--
-- Name: idx_restriction_events_owner_recent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_restriction_events_owner_recent ON public.restriction_events USING btree (owner_id, created_at DESC) WHERE (severity = ANY (ARRAY['critical'::text, 'warning'::text]));

--
-- Name: idx_rl_drafts_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rl_drafts_owner ON public.rl_drafts USING btree (owner_id, updated_at DESC);

--
-- Name: idx_rl_drafts_ready; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rl_drafts_ready ON public.rl_drafts USING btree (ref, publish_after) WHERE (status = 'approved'::text);

--
-- Name: idx_rl_fact_events_resource; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rl_fact_events_resource ON public.rl_fact_events USING btree (owner_id, origin, ref, id DESC);

--
-- Name: idx_rl_requests_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rl_requests_due ON public.rl_requests USING btree (owner_id, not_before) WHERE (status = ANY (ARRAY['pending'::text, 'running'::text]));

--
-- Name: idx_routing_log_from_bot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_routing_log_from_bot ON public.routing_log USING btree (from_bot_id, created_at);

--
-- Name: idx_sales_gift_waiting; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_sales_gift_waiting ON public.sales_gift_claims USING btree (bot_id, recipient_id) WHERE ((claimed_at IS NOT NULL) AND (done_at IS NULL));

--
-- Name: idx_sales_team_invites_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_sales_team_invites_owner ON public.sales_team_invites USING btree (owner_id);

--
-- Name: idx_sales_team_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_sales_team_user ON public.sales_team USING btree (user_id);

--
-- Name: idx_saved_segments_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_saved_segments_owner ON public.saved_segments USING btree (owner_id, created_at DESC);

--
-- Name: idx_scheduled_bot_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_scheduled_bot_id ON public.scheduled_broadcasts USING btree (bot_id);

--
-- Name: idx_scheduled_broadcasts_processing; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_scheduled_broadcasts_processing ON public.scheduled_broadcasts USING btree (claimed_at) WHERE (status = 'processing'::text);

--
-- Name: idx_scheduled_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_scheduled_status ON public.scheduled_broadcasts USING btree (status);

--
-- Name: idx_search_kw_bot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_search_kw_bot ON public.search_keywords USING btree (bot_id);

--
-- Name: idx_search_kw_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_search_kw_owner ON public.search_keywords USING btree (owner_id);

--
-- Name: idx_search_memory_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_search_memory_owner ON public.search_memory USING btree (owner_id, affinity_score DESC);

--
-- Name: idx_search_rankings_checked; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_search_rankings_checked ON public.search_rankings USING btree (checked_at);

--
-- Name: idx_search_snapshots_account; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_search_snapshots_account ON public.search_snapshots USING btree (account_id);

--
-- Name: idx_search_snapshots_checked; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_search_snapshots_checked ON public.search_snapshots USING btree (captured_at);

--
-- Name: idx_security_violations_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_security_violations_created ON public.security_violations USING btree (created_at DESC);

--
-- Name: idx_security_violations_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_security_violations_type ON public.security_violations USING btree (attempt_type);

--
-- Name: idx_security_violations_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_security_violations_user ON public.security_violations USING btree (user_id);

--
-- Name: idx_seen_entities_chat; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_seen_entities_chat ON public.seen_entities USING btree (chat_id);

--
-- Name: idx_seen_entities_entity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_seen_entities_entity ON public.seen_entities USING btree (entity_id);

--
-- Name: idx_seen_entities_last; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_seen_entities_last ON public.seen_entities USING btree (last_seen_at);

--
-- Name: idx_self_promo_campaigns_auto; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_self_promo_campaigns_auto ON public.self_promo_campaigns USING btree (next_auto_at) WHERE ((auto_days > 0) AND (status = 'active'::text));

--
-- Name: idx_self_promo_campaigns_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_self_promo_campaigns_owner ON public.self_promo_campaigns USING btree (owner_id, created_at DESC);

--
-- Name: idx_self_promo_launches_campaign; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_self_promo_launches_campaign ON public.self_promo_launches USING btree (campaign_id, created_at DESC);

--
-- Name: idx_self_promo_sends_launch; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_self_promo_sends_launch ON public.self_promo_sends USING btree (launch_id);

--
-- Name: idx_self_promo_sends_owner_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_self_promo_sends_owner_user ON public.self_promo_sends USING btree (owner_id, user_id, sent_at DESC);

--
-- Name: idx_seo_score_history_entity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_seo_score_history_entity ON public.seo_score_history USING btree (owner_id, entity_type, entity_id, checked_at DESC);

--
-- Name: idx_shield_actions_account; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_shield_actions_account ON public.shield_actions USING btree (account_id, created_at DESC);

--
-- Name: idx_shield_actions_owner_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_shield_actions_owner_time ON public.shield_actions USING btree (owner_id, created_at DESC);

--
-- Name: idx_short_links_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_short_links_owner ON public.short_links USING btree (owner_id, created_at DESC);

--
-- Name: idx_showcase_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_showcase_due ON public.showcase_layers USING btree (last_wave_at) WHERE (status = 'active'::text);

--
-- Name: idx_showcase_owner_mother; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_showcase_owner_mother ON public.showcase_layers USING btree (owner_id, mother_ref, status);

--
-- Name: idx_smart_tag_rules_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_smart_tag_rules_owner ON public.smart_tag_rules USING btree (owner_id);

--
-- Name: idx_smart_tags_contact; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_smart_tags_contact ON public.contact_smart_tags USING btree (contact_id);

--
-- Name: idx_smart_tags_tag; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_smart_tags_tag ON public.contact_smart_tags USING btree (owner_id, tag);

--
-- Name: idx_snapshots_keyword_account; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_snapshots_keyword_account ON public.search_snapshots USING btree (keyword_id, account_id, captured_at DESC);

--
-- Name: idx_snapshots_keyword_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_snapshots_keyword_time ON public.search_snapshots USING btree (keyword_id, captured_at DESC);

--
-- Name: idx_snapshots_run; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_snapshots_run ON public.search_snapshots USING btree (run_id);

--
-- Name: idx_sp_branches_head; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_sp_branches_head ON public.sp_branches USING btree (head_id);

--
-- Name: idx_sp_fact_log; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_sp_fact_log ON public.sp_fact_log USING btree (project_id, key, id DESC);

--
-- Name: idx_sp_projects_community; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_sp_projects_community ON public.sp_projects USING btree (community_id) WHERE (community_id IS NOT NULL);

--
-- Name: idx_sp_projects_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_sp_projects_owner ON public.sp_projects USING btree (owner_id, status, updated_at DESC);

--
-- Name: idx_sp_versions_project; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_sp_versions_project ON public.sp_versions USING btree (project_id, id DESC);

--
-- Name: idx_stars_events_exp; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_stars_events_exp ON public.stars_events USING btree (experiment_id, created_at DESC);

--
-- Name: idx_stars_experiments_bot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_stars_experiments_bot ON public.stars_experiments USING btree (bot_id, status);

--
-- Name: idx_stars_transactions_bot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_stars_transactions_bot ON public.stars_transactions USING btree (bot_id, created_at DESC);

--
-- Name: idx_strike_appeals_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_strike_appeals_owner ON public.strike_appeals USING btree (owner_id, created_at DESC);

--
-- Name: idx_strike_email_oauth; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_strike_email_oauth ON public.strike_email_accounts USING btree (owner_id, oauth_provider) WHERE (auth_type = 'oauth'::text);

--
-- Name: idx_strike_email_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_strike_email_owner ON public.strike_email_accounts USING btree (owner_id, is_active);

--
-- Name: idx_strike_history_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_strike_history_owner ON public.strike_history USING btree (owner_id, created_at);

--
-- Name: idx_strike_history_target; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_strike_history_target ON public.strike_history USING btree (target, created_at);

--
-- Name: idx_strike_reports_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_strike_reports_owner ON public.strike_reports USING btree (owner_id, created_at DESC);

--
-- Name: idx_strike_reports_target; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_strike_reports_target ON public.strike_reports USING btree (target, created_at DESC);

--
-- Name: idx_subscription_trials_tg_ids; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_subscription_trials_tg_ids ON public.subscription_trials USING gin (account_tg_user_ids);

--
-- Name: idx_subscriptions_plan_lookup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_subscriptions_plan_lookup ON public.subscriptions USING btree (user_id, is_active, expires_at) WHERE (is_active = true);

--
-- Name: idx_subscriptions_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_subscriptions_user ON public.subscriptions USING btree (user_id);

--
-- Name: idx_sync_state_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_sync_state_owner ON public.contact_sync_state USING btree (owner_id);

--
-- Name: idx_system_health_snapshots_owner_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_system_health_snapshots_owner_time ON public.system_health_snapshots USING btree (owner_id, snapshot_at DESC);

--
-- Name: idx_templates_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_templates_owner ON public.message_templates USING btree (owner_id);

--
-- Name: idx_tg_acc_owner_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_acc_owner_active ON public.tg_accounts USING btree (owner_id, is_active, trust_score DESC NULLS LAST);

--
-- Name: idx_tg_accounts_cf_relay; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_cf_relay ON public.tg_accounts USING btree (cf_relay_url) WHERE (cf_relay_url IS NOT NULL);

--
-- Name: idx_tg_accounts_cluster; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_cluster ON public.tg_accounts USING btree (owner_id, cluster) WHERE (cluster IS NOT NULL);

--
-- Name: idx_tg_accounts_cooldown; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_cooldown ON public.tg_accounts USING btree (owner_id, cooldown_until) WHERE (cooldown_until IS NOT NULL);

--
-- Name: idx_tg_accounts_cooldown_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_cooldown_active ON public.tg_accounts USING btree (cooldown_until);

--
-- Name: idx_tg_accounts_cooldown_cleared; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_cooldown_cleared ON public.tg_accounts USING btree (owner_id, cooldown_cleared_at) WHERE (cooldown_cleared_at IS NOT NULL);

--
-- Name: idx_tg_accounts_in_operation; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_in_operation ON public.tg_accounts USING btree (in_operation) WHERE (in_operation = true);

--
-- Name: idx_tg_accounts_last_used; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_last_used ON public.tg_accounts USING btree (owner_id, last_used DESC NULLS LAST) WHERE (is_active = true);

--
-- Name: idx_tg_accounts_lease; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_lease ON public.tg_accounts USING btree (op_lease_until) WHERE (in_operation = true);

--
-- Name: idx_tg_accounts_lease_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_lease_owner ON public.tg_accounts USING btree (op_lease_owner) WHERE (in_operation = true);

--
-- Name: idx_tg_accounts_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_owner ON public.tg_accounts USING btree (owner_id);

--
-- Name: idx_tg_accounts_owner_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_owner_active ON public.tg_accounts USING btree (owner_id, is_active);

--
-- Name: idx_tg_accounts_phone_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_tg_accounts_phone_owner ON public.tg_accounts USING btree (owner_id, phone);

--
-- Name: idx_tg_accounts_pool; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_pool ON public.tg_accounts USING btree (owner_id, pool) WHERE (pool IS NOT NULL);

--
-- Name: idx_tg_accounts_profile_checked; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_profile_checked ON public.tg_accounts USING btree (profile_checked_at);

--
-- Name: idx_tg_accounts_proxy; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_proxy ON public.tg_accounts USING btree (proxy_id) WHERE (proxy_id IS NOT NULL);

--
-- Name: idx_tg_accounts_session_conflict; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_session_conflict ON public.tg_accounts USING btree (owner_id) WHERE (session_conflict_at IS NOT NULL);

--
-- Name: idx_tg_accounts_session_fp; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_session_fp ON public.tg_accounts USING btree (session_fp);

--
-- Name: idx_tg_accounts_shield_paused; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_shield_paused ON public.tg_accounts USING btree (shield_paused_until) WHERE (shield_paused_until IS NOT NULL);

--
-- Name: idx_tg_accounts_stage; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_stage ON public.tg_accounts USING btree (owner_id, stage) WHERE (stage IS NOT NULL);

--
-- Name: idx_tg_accounts_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_status ON public.tg_accounts USING btree (owner_id, acc_status);

--
-- Name: idx_tg_accounts_tags; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_tags ON public.tg_accounts USING gin (tags) WHERE (array_length(tags, 1) > 0);

--
-- Name: idx_tg_accounts_trust; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_accounts_trust ON public.tg_accounts USING btree (owner_id, is_active, trust_score DESC) WHERE (is_active = true);

--
-- Name: idx_tg_block_waves_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_block_waves_owner ON public.tg_block_waves USING btree (owner_id, detected_at DESC);

--
-- Name: idx_tg_channels_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_channels_owner ON public.tg_channels USING btree (owner_id);

--
-- Name: idx_tg_channels_private; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_channels_private ON public.tg_channels USING btree (owner_id, is_private) WHERE (is_private = true);

--
-- Name: idx_tg_cloud_chunks_file; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_cloud_chunks_file ON public.tg_cloud_chunks USING btree (file_id, ord);

--
-- Name: idx_tg_cloud_files_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_cloud_files_owner ON public.tg_cloud_files USING btree (owner_id, id DESC);

--
-- Name: idx_tg_cloud_locs_acc; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_cloud_locs_acc ON public.tg_cloud_chunk_locs USING btree (acc_id) WHERE (acc_id IS NOT NULL);

--
-- Name: idx_tg_cloud_locs_chunk; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_cloud_locs_chunk ON public.tg_cloud_chunk_locs USING btree (chunk_id, status);

--
-- Name: idx_tg_cloud_storekeepers_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_tg_cloud_storekeepers_owner ON public.tg_cloud_storekeepers USING btree (owner_id);

--
-- Name: idx_trust_history_account; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_trust_history_account ON public.account_trust_history USING btree (account_id, recorded_at DESC);

--
-- Name: idx_trust_history_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_trust_history_owner ON public.account_trust_history USING btree (owner_id, recorded_at DESC);

--
-- Name: idx_uc_excluded; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_uc_excluded ON public.unified_contacts USING btree (owner_id) WHERE excluded;

--
-- Name: idx_uc_favorite; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_uc_favorite ON public.unified_contacts USING btree (owner_id, is_favorite) WHERE (is_favorite = true);

--
-- Name: idx_uc_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_uc_owner ON public.unified_contacts USING btree (owner_id);

--
-- Name: idx_uc_owner_name; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_uc_owner_name ON public.unified_contacts USING btree (owner_id, first_name, id);

--
-- Name: idx_uc_phone; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_uc_phone ON public.unified_contacts USING gin (phones);

--
-- Name: idx_uc_registered_est; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_uc_registered_est ON public.unified_contacts USING btree (owner_id, registered_estimate);

--
-- Name: idx_uc_tags; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_uc_tags ON public.unified_contacts USING gin (tags);

--
-- Name: idx_uc_tg_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_uc_tg_user ON public.unified_contacts USING btree (owner_id, telegram_user_id);

--
-- Name: idx_uc_username; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_uc_username ON public.unified_contacts USING btree (owner_id, username);

--
-- Name: idx_unified_contacts_gender; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_unified_contacts_gender ON public.unified_contacts USING btree (owner_id, gender);

--
-- Name: idx_usage_log_account; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_usage_log_account ON public.account_usage_log USING btree (account_id, created_at);

--
-- Name: idx_usage_log_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_usage_log_type ON public.account_usage_log USING btree (operation_type, created_at);

--
-- Name: idx_user_activity_bot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_user_activity_bot ON public.user_activity USING btree (bot_id);

--
-- Name: idx_user_activity_last_seen; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_user_activity_last_seen ON public.user_activity USING btree (bot_id, last_seen);

--
-- Name: idx_user_leads_owner_recent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_user_leads_owner_recent ON public.user_leads USING btree (owner_id, last_event_at DESC);

--
-- Name: idx_user_leads_phone_checked; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_user_leads_phone_checked ON public.user_leads USING btree (owner_id, phone_checked_at) WHERE (phone_checked_at IS NOT NULL);

--
-- Name: idx_user_pm_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_user_pm_owner ON public.user_payment_methods USING btree (owner_id, method_type);

--
-- Name: idx_user_proxies_owner_backup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_user_proxies_owner_backup ON public.user_proxies USING btree (owner_id) WHERE ((is_backup = true) AND (is_active = true));

--
-- Name: idx_user_proxies_owner_fp; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_user_proxies_owner_fp ON public.user_proxies USING btree (owner_id, proxy_fp) WHERE (proxy_fp IS NOT NULL);

--
-- Name: idx_user_tags_bot_tag; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_user_tags_bot_tag ON public.user_tags USING btree (bot_id, tag);

--
-- Name: idx_user_tags_bot_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_user_tags_bot_user ON public.user_tags USING btree (bot_id, user_id);

--
-- Name: idx_va_admin_drafts_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_va_admin_drafts_created ON public.va_admin_drafts USING btree (created_at);

--
-- Name: idx_va_admin_drafts_owner_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_va_admin_drafts_owner_status ON public.va_admin_drafts USING btree (owner_id, status, created_at DESC);

--
-- Name: idx_va_admin_events_channel; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_va_admin_events_channel ON public.va_admin_events USING btree (owner_id, channel_id, created_at DESC);

--
-- Name: idx_va_admin_events_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_va_admin_events_created ON public.va_admin_events USING btree (created_at);

--
-- Name: idx_va_admin_plan_channel; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_va_admin_plan_channel ON public.va_admin_plan USING btree (owner_id, channel_id, status, slot_at);

--
-- Name: idx_va_admin_plan_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_va_admin_plan_created ON public.va_admin_plan USING btree (created_at);

--
-- Name: idx_va_admin_plan_unwritten; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_va_admin_plan_unwritten ON public.va_admin_plan USING btree (slot_at) WHERE ((status = 'planned'::text) AND (body IS NULL));

--
-- Name: idx_va_channel_admin_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_va_channel_admin_due ON public.va_channel_admin USING btree (next_post_at) WHERE enabled;

--
-- Name: idx_va_channel_brain_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_va_channel_brain_owner ON public.va_channel_brain USING btree (owner_id);

--
-- Name: idx_va_channel_posts_owner_recent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_va_channel_posts_owner_recent ON public.va_channel_posts USING btree (owner_id, published_at DESC);

--
-- Name: idx_va_channel_posts_published_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_va_channel_posts_published_at ON public.va_channel_posts USING btree (published_at);

--
-- Name: idx_va_channel_posts_recent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_va_channel_posts_recent ON public.va_channel_posts USING btree (owner_id, channel_key, published_at DESC);

--
-- Name: idx_va_learning_decisions_channel; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_va_learning_decisions_channel ON public.va_learning_decisions USING btree (owner_id, channel_id, id DESC);

--
-- Name: idx_va_media_channel; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_va_media_channel ON public.va_media USING btree (owner_id, channel_id, selected_at) WHERE enabled;

--
-- Name: idx_va_news_inbox_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_va_news_inbox_pending ON public.va_news_inbox USING btree (owner_id, channel_id, published_at, id) WHERE (status = ANY (ARRAY['pending'::text, 'drafting'::text]));

--
-- Name: idx_va_posts_unlearned; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_va_posts_unlearned ON public.va_channel_posts USING btree (owner_id, channel_key, published_at) WHERE ((learning_sampled_at IS NOT NULL) AND (learned_at IS NULL));

--
-- Name: idx_va_reference_channels_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_va_reference_channels_due ON public.va_reference_channels USING btree (attempted_at NULLS FIRST);

--
-- Name: idx_va_tracked_links_channel; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_va_tracked_links_channel ON public.va_tracked_links USING btree (owner_id, channel_id, created_at DESC);

--
-- Name: idx_va_tracked_links_target; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_va_tracked_links_target ON public.va_tracked_links USING btree (owner_id, target_channel_id, created_at DESC);

--
-- Name: idx_vault_deleted; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_vault_deleted ON public.vault_messages USING btree (owner_id, deleted_at DESC) WHERE is_deleted;

--
-- Name: idx_vault_edited; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_vault_edited ON public.vault_messages USING btree (owner_id, edited_at DESC) WHERE is_edited;

--
-- Name: idx_vault_intent_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_vault_intent_owner ON public.vault_intent_rules USING btree (owner_id, is_active);

--
-- Name: idx_vault_owner_chat; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_vault_owner_chat ON public.vault_messages USING btree (owner_id, chat_id, msg_date);

--
-- Name: idx_vault_owner_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_vault_owner_date ON public.vault_messages USING btree (owner_id, msg_date DESC);

--
-- Name: idx_vstate_hist_entity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_vstate_hist_entity ON public.virtual_state_history USING btree (owner_id, entity_type, entity_id, state_key, created_at);

--
-- Name: idx_vstates_expiry; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_vstates_expiry ON public.virtual_states USING btree (expires_at) WHERE (expires_at IS NOT NULL);

--
-- Name: idx_vstates_owner_key; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_vstates_owner_key ON public.virtual_states USING btree (owner_id, entity_type, state_key, value);

--
-- Name: idx_warmup_account; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_warmup_account ON public.account_warmup_plans USING btree (account_id);

--
-- Name: idx_warmup_interests_acc; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_warmup_interests_acc ON public.account_warmup_interests USING btree (account_id, last_seen_at DESC NULLS LAST, found_at DESC);

--
-- Name: idx_warmup_log_acc; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_warmup_log_acc ON public.account_warmup_log USING btree (account_id, performed_at DESC);

--
-- Name: idx_warmup_log_performed; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_warmup_log_performed ON public.account_warmup_log USING btree (performed_at);

--
-- Name: idx_warmup_pause_unnotified; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_warmup_pause_unnotified ON public.account_warmup_plans USING btree (owner_id) WHERE ((status = 'paused'::text) AND (pause_notified_at IS NULL));

--
-- Name: idx_warmup_session_log_performed; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_warmup_session_log_performed ON public.warmup_session_log USING btree (performed_at);

--
-- Name: idx_warmup_session_log_sid; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_warmup_session_log_sid ON public.warmup_session_log USING btree (session_id);

--
-- Name: idx_warmup_sessions_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_warmup_sessions_owner ON public.warmup_sessions USING btree (owner_id);

--
-- Name: idx_warmup_sessions_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_warmup_sessions_status ON public.warmup_sessions USING btree (status);

--
-- Name: idx_webhook_deliveries_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_webhook_deliveries_due ON public.webhook_deliveries USING btree (next_attempt_at) WHERE (status = 'pending'::text);

--
-- Name: idx_webhook_deliveries_endpoint; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_webhook_deliveries_endpoint ON public.webhook_deliveries USING btree (endpoint_id, created_at DESC);

--
-- Name: idx_webhook_deliveries_event; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_webhook_deliveries_event ON public.webhook_deliveries USING btree (event_id);

--
-- Name: idx_webhook_endpoints_owner_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_webhook_endpoints_owner_active ON public.webhook_endpoints USING btree (owner_id) WHERE is_active;

--
-- Name: idx_workflow_definitions_bot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_workflow_definitions_bot ON public.workflow_definitions USING btree (bot_id) WHERE (bot_id IS NOT NULL);

--
-- Name: idx_workflow_definitions_goal; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_workflow_definitions_goal ON public.workflow_definitions USING btree (owner_id) WHERE (goal_type IS NOT NULL);

--
-- Name: idx_workflow_definitions_inbound_token; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_workflow_definitions_inbound_token ON public.workflow_definitions USING btree (inbound_token) WHERE (inbound_token IS NOT NULL);

--
-- Name: idx_workflow_definitions_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_workflow_definitions_owner ON public.workflow_definitions USING btree (owner_id, name);

--
-- Name: idx_workflow_definitions_trigger; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_workflow_definitions_trigger ON public.workflow_definitions USING btree (owner_id, trigger_type) WHERE (is_active AND (trigger_type IS NOT NULL));

--
-- Name: idx_workflow_runs_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_workflow_runs_due ON public.workflow_runs USING btree (next_run_at) WHERE (status = 'running'::text);

--
-- Name: idx_workflow_runs_owner_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_workflow_runs_owner_status ON public.workflow_runs USING btree (owner_id, status);

--
-- Name: idx_workflow_runs_person; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_workflow_runs_person ON public.workflow_runs USING btree (bot_id, chat_id);

--
-- Name: idx_workflow_runs_wait_until; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_workflow_runs_wait_until ON public.workflow_runs USING btree (wait_until) WHERE (status = 'waiting'::text);

--
-- Name: idx_workflow_runs_waiting; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_workflow_runs_waiting ON public.workflow_runs USING btree (bot_id, chat_id) WHERE (status = 'waiting'::text);

--
-- Name: idx_workflow_runs_workflow; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_workflow_runs_workflow ON public.workflow_runs USING btree (workflow_id, started_at DESC);

--
-- Name: idx_workflow_step_log_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_workflow_step_log_created ON public.workflow_step_log USING btree (created_at);

--
-- Name: idx_workflow_step_log_run; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_workflow_step_log_run ON public.workflow_step_log USING btree (run_id, id);

--
-- Name: idx_workflow_step_log_wf; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_workflow_step_log_wf ON public.workflow_step_log USING btree (workflow_id, step_idx);

--
-- Name: idx_workspace_create_receipts_workspace; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_workspace_create_receipts_workspace ON public.workspace_create_receipts USING btree (workspace_id) WHERE (workspace_id IS NOT NULL);

--
-- Name: idx_ws_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ws_owner ON public.workspaces USING btree (owner_id);

--
-- Name: idx_wsinv_code; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_wsinv_code ON public.workspace_invites USING btree (invite_code);

--
-- Name: idx_wsm_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_wsm_user ON public.workspace_members USING btree (user_id);

--
-- Name: idx_wsm_ws; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_wsm_ws ON public.workspace_members USING btree (workspace_id);

--
-- Name: instagram_contact_segments_owner_name; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX instagram_contact_segments_owner_name ON public.instagram_contact_segments USING btree (owner_id, lower(name));

--
-- Name: instagram_crm_activity_thread; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX instagram_crm_activity_thread ON public.instagram_crm_activity USING btree (owner_id, thread_id, id DESC);

--
-- Name: instagram_manual_contact_identity; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX instagram_manual_contact_identity ON public.instagram_threads USING btree (account_id, lower(peer_username)) WHERE (peer_id IS NULL);

--
-- Name: instagram_messages_thread_activity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX instagram_messages_thread_activity ON public.instagram_messages USING btree (owner_id, thread_id, created_at DESC, id DESC);

--
-- Name: instagram_oauth_states_owner_expiry; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX instagram_oauth_states_owner_expiry ON public.instagram_oauth_states USING btree (owner_id, expires_at);

--
-- Name: instagram_templates_owner_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX instagram_templates_owner_id ON public.instagram_templates USING btree (owner_id, id);

--
-- Name: instagram_templates_owner_name; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX instagram_templates_owner_name ON public.instagram_templates USING btree (owner_id, lower(name));

--
-- Name: instagram_threads_followup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX instagram_threads_followup ON public.instagram_threads USING btree (owner_id, followup_at, id) WHERE (followup_at IS NOT NULL);

--
-- Name: instagram_threads_owner_activity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX instagram_threads_owner_activity ON public.instagram_threads USING btree (owner_id, last_at DESC, id DESC);

--
-- Name: instagram_threads_tags; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX instagram_threads_tags ON public.instagram_threads USING gin (tags);

--
-- Name: intents_owner_status_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX intents_owner_status_idx ON public.intents USING btree (owner_id, status, created_at DESC);

--
-- Name: ix_strike_history_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_strike_history_owner ON public.strike_history USING btree (owner_id, created_at DESC);

--
-- Name: mesh_queue_mesh_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mesh_queue_mesh_idx ON public.mesh_queue USING btree (mesh_id);

--
-- Name: mesh_queue_pending_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mesh_queue_pending_idx ON public.mesh_queue USING btree (scheduled_at) WHERE (status = 'pending'::text);

--
-- Name: mesh_targets_mesh_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mesh_targets_mesh_idx ON public.mesh_targets USING btree (mesh_id);

--
-- Name: mp_api_keys_provider_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_api_keys_provider_idx ON public.mp_provider_api_keys USING btree (provider_id);

--
-- Name: mp_audit_created_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_audit_created_idx ON public.mp_audit_log USING btree (created_at DESC);

--
-- Name: mp_audit_entity_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_audit_entity_idx ON public.mp_audit_log USING btree (entity_type, entity_id);

--
-- Name: mp_order_messages_order_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_order_messages_order_idx ON public.mp_order_messages USING btree (order_id, id);

--
-- Name: mp_orders_buyer_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_orders_buyer_idx ON public.mp_orders USING btree (buyer_id, created_at DESC);

--
-- Name: mp_orders_charge_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_orders_charge_idx ON public.mp_orders USING btree (charge_id) WHERE (charge_id <> ''::text);

--
-- Name: mp_orders_checkout_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_orders_checkout_idx ON public.mp_orders USING btree (checkout_ref);

--
-- Name: mp_orders_provider_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_orders_provider_idx ON public.mp_orders USING btree (provider_id, created_at DESC);

--
-- Name: mp_orders_status_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_orders_status_idx ON public.mp_orders USING btree (status);

--
-- Name: mp_payouts_provider_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_payouts_provider_idx ON public.mp_payouts USING btree (provider_id, created_at DESC);

--
-- Name: mp_payouts_status_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_payouts_status_idx ON public.mp_payouts USING btree (status);

--
-- Name: mp_providers_category_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_providers_category_idx ON public.mp_providers USING btree (category);

--
-- Name: mp_providers_owner_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_providers_owner_idx ON public.mp_providers USING btree (owner_id);

--
-- Name: mp_providers_status_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_providers_status_idx ON public.mp_providers USING btree (status);

--
-- Name: mp_reviews_service_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_reviews_service_idx ON public.mp_reviews USING btree (service_id, created_at DESC);

--
-- Name: mp_services_active_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_services_active_idx ON public.mp_services USING btree (is_active);

--
-- Name: mp_services_category_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_services_category_idx ON public.mp_services USING btree (category);

--
-- Name: mp_services_kind_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_services_kind_idx ON public.mp_services USING btree (resource_kind);

--
-- Name: mp_services_provider_ext_uniq; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX mp_services_provider_ext_uniq ON public.mp_services USING btree (provider_id, external_id) WHERE (external_id <> ''::text);

--
-- Name: mp_services_provider_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_services_provider_idx ON public.mp_services USING btree (provider_id);

--
-- Name: mp_stock_fp_live_uniq; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX mp_stock_fp_live_uniq ON public.mp_stock_items USING btree (service_id, payload_fp) WHERE (status = ANY (ARRAY['free'::text, 'reserved'::text]));

--
-- Name: mp_stock_order_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_stock_order_idx ON public.mp_stock_items USING btree (order_id);

--
-- Name: mp_stock_service_status_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mp_stock_service_status_idx ON public.mp_stock_items USING btree (service_id, status);

--
-- Name: op_telemetry_account_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX op_telemetry_account_idx ON public.op_telemetry USING btree (account_id, created_at DESC);

--
-- Name: op_telemetry_created_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX op_telemetry_created_idx ON public.op_telemetry USING btree (created_at DESC);

--
-- Name: op_telemetry_type_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX op_telemetry_type_idx ON public.op_telemetry USING btree (op_type, created_at DESC);

--
-- Name: operation_queue_geo_sync; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX operation_queue_geo_sync ON public.operation_queue USING btree (owner_id, id DESC) WHERE (op_type = 'geo_sync'::text);

--
-- Name: payout_requests_user_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX payout_requests_user_idx ON public.payout_requests USING btree (user_id, status);

--
-- Name: promo_logs_created_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX promo_logs_created_idx ON public.promo_logs USING btree (created_at DESC);

--
-- Name: promo_logs_order_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX promo_logs_order_idx ON public.promo_logs USING btree (order_id);

--
-- Name: promo_logs_owner_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX promo_logs_owner_idx ON public.promo_logs USING btree (owner_id);

--
-- Name: promo_orders_owner_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX promo_orders_owner_idx ON public.promo_orders USING btree (owner_id);

--
-- Name: promo_orders_status_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX promo_orders_status_idx ON public.promo_orders USING btree (status);

--
-- Name: sales_group_cards_group; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX sales_group_cards_group ON public.sales_group_cards USING btree (group_id);

--
-- Name: sales_groups_open; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX sales_groups_open ON public.sales_groups USING btree (closes_at) WHERE (settled_at IS NULL);

--
-- Name: sales_groups_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX sales_groups_owner ON public.sales_groups USING btree (owner_id, created_at);

--
-- Name: sales_product_cards_product; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX sales_product_cards_product ON public.sales_product_cards USING btree (product_id);

--
-- Name: sales_shops_sync; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX sales_shops_sync ON public.sales_shops USING btree (next_sync_at) WHERE (channel <> ''::text);

--
-- Name: sales_wallet_moves_who; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX sales_wallet_moves_who ON public.sales_wallet_moves USING btree (bot_id, chat_id);

--
-- Name: secret_cards_round; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX secret_cards_round ON public.secret_cards USING btree (round_id);

--
-- Name: secret_rounds_creator; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX secret_rounds_creator ON public.secret_rounds USING btree (creator_id, created_at);

--
-- Name: secret_rounds_open; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX secret_rounds_open ON public.secret_rounds USING btree (closes_at) WHERE (status = 'open'::text);

--
-- Name: self_promo_runs_user_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX self_promo_runs_user_idx ON public.self_promo_runs USING btree (initiated_by, created_at DESC);

--
-- Name: self_promo_templates_active_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX self_promo_templates_active_idx ON public.self_promo_templates USING btree (is_active);

--
-- Name: smm_panels_owner_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX smm_panels_owner_idx ON public.smm_panels USING btree (owner_id);

--
-- Name: uq_ad_posts_placement_msg; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_ad_posts_placement_msg ON public.ad_posts_log USING btree (placement_id, msg_id) WHERE (msg_id IS NOT NULL);

--
-- Name: uq_bot_mesh_hop_step; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_bot_mesh_hop_step ON public.bot_mesh_hops USING btree (task_id, step, to_bot);

--
-- Name: uq_bot_sales_orders_charge; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_bot_sales_orders_charge ON public.bot_sales_orders USING btree (payment_charge_id) WHERE ((payment_charge_id IS NOT NULL) AND (payment_charge_id <> ''::text));

--
-- Name: uq_cb_agent_actions_dedup; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_cb_agent_actions_dedup ON public.cb_agent_actions USING btree (community_id, agent_key, dedup_key) WHERE (dedup_key IS NOT NULL);

--
-- Name: uq_cb_ai_drafts_dedup; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_cb_ai_drafts_dedup ON public.cb_ai_drafts USING btree (community_id, dedup_key) WHERE (dedup_key IS NOT NULL);

--
-- Name: uq_cb_connects_pair; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_cb_connects_pair ON public.cb_connects USING btree (community_id, a_tg, b_tg) WHERE (status = ANY (ARRAY['pending'::text, 'accepted'::text]));

--
-- Name: uq_cb_core_invoices_open; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_cb_core_invoices_open ON public.cb_core_invoices USING btree (community_id, tg_user_id) WHERE (status = 'open'::text);

--
-- Name: uq_cb_core_seats_live; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_cb_core_seats_live ON public.cb_core_seats USING btree (community_id, tg_user_id) WHERE (revoked_at IS NULL);

--
-- Name: uq_cb_entities; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_cb_entities ON public.cb_entities USING btree (community_id, kind, norm, COALESCE(owner_tg_user_id, (0)::bigint));

--
-- Name: uq_cb_intros_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_cb_intros_pending ON public.cb_intros USING btree (community_id, from_tg, to_tg) WHERE (status = 'pending'::text);

--
-- Name: uq_cb_orders_open; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_cb_orders_open ON public.cb_orders USING btree (listing_id, buyer_tg) WHERE ((listing_id IS NOT NULL) AND (status = ANY (ARRAY['requested'::text, 'accepted'::text, 'in_progress'::text, 'delivered'::text, 'disputed'::text])));

--
-- Name: uq_cb_venture_app_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_cb_venture_app_pending ON public.cb_venture_applications USING btree (role_id, tg_user_id) WHERE (status = 'pending'::text);

--
-- Name: uq_cb_verifications_live; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_cb_verifications_live ON public.cb_verifications USING btree (community_id, tg_user_id, field, lower(value)) WHERE (revoked_at IS NULL);

--
-- Name: uq_cf_worker_pool_owner_url; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_cf_worker_pool_owner_url ON public.cf_worker_pool USING btree (owner_id, worker_url);

--
-- Name: uq_farm_job_review; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_farm_job_review ON public.farm_create_jobs USING btree (owner_id, review_id) WHERE (review_id IS NOT NULL);

--
-- Name: uq_farm_order_items_live_resource; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_farm_order_items_live_resource ON public.farm_order_items USING btree (resource_id) WHERE (status = ANY (ARRAY['planned'::text, 'awaiting_join'::text, 'transferring'::text, 'transferred'::text, 'confirmed'::text]));

--
-- Name: uq_farm_resources_job_slot; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_farm_resources_job_slot ON public.farm_resources USING btree (job_id, job_slot) WHERE (job_id IS NOT NULL);

--
-- Name: uq_farm_resources_tg; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_farm_resources_tg ON public.farm_resources USING btree (owner_id, kind, tg_id) WHERE (tg_id IS NOT NULL);

--
-- Name: uq_growth_asset_goals_one_active; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_growth_asset_goals_one_active ON public.growth_asset_goals USING btree (owner_id, asset_kind, asset_id) WHERE (status = 'active'::text);

--
-- Name: uq_managed_bots_extra_username; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_managed_bots_extra_username ON public.managed_bots USING btree (lower(extra_username)) WHERE (extra_username IS NOT NULL);

--
-- Name: uq_mirror_bots_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_mirror_bots_owner ON public.mirror_bots USING btree (owner_id);

--
-- Name: uq_payments_card_charge; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_payments_card_charge ON public.payments USING btree (tx_hash) WHERE ((wallet_address = 'telegram_card'::text) AND (tx_hash IS NOT NULL));

--
-- Name: uq_payments_xtr_charge; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_payments_xtr_charge ON public.payments USING btree (tx_hash) WHERE ((currency = 'XTR'::text) AND (tx_hash IS NOT NULL));

--
-- Name: uq_rl_requests_live; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_rl_requests_live ON public.rl_requests USING btree (owner_id, origin, ref, kind) WHERE (status = ANY (ARRAY['pending'::text, 'running'::text]));

--
-- Name: uq_va_reference_channels; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_va_reference_channels ON public.va_reference_channels USING btree (owner_id, channel_id, lower(ref_username));

--
-- Name: uq_webhook_endpoints_inbound_token; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_webhook_endpoints_inbound_token ON public.webhook_endpoints USING btree (inbound_token) WHERE (inbound_token IS NOT NULL);

--
-- Name: uq_webhook_endpoints_owner_crm; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_webhook_endpoints_owner_crm ON public.webhook_endpoints USING btree (owner_id, kind) WHERE (kind = ANY (ARRAY['amocrm'::text, 'bitrix24'::text]));

--
-- Name: uq_workflow_definitions_legacy; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_workflow_definitions_legacy ON public.workflow_definitions USING btree (legacy_kind, legacy_id) WHERE (legacy_kind IS NOT NULL);

--
-- Name: uq_workflow_runs_live; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_workflow_runs_live ON public.workflow_runs USING btree (workflow_id, bot_id, chat_id) WHERE ((status = ANY (ARRAY['running'::text, 'waiting'::text])) AND (chat_id IS NOT NULL));

--
-- Name: instagram_threads instagram_crm_activity_capture; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER instagram_crm_activity_capture AFTER INSERT OR UPDATE ON public.instagram_threads FOR EACH ROW EXECUTE FUNCTION public.instagram_record_crm_activity();

--
-- Name: instagram_crm_activity instagram_crm_activity_immutable; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER instagram_crm_activity_immutable BEFORE DELETE OR UPDATE ON public.instagram_crm_activity FOR EACH ROW EXECUTE FUNCTION public.instagram_protect_crm_activity();

--
-- Name: tg_accounts trg_account_dropout_capture; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_account_dropout_capture AFTER UPDATE OF is_active ON public.tg_accounts FOR EACH ROW EXECUTE FUNCTION public._account_dropout_capture();

--
-- Name: tg_accounts trg_advance_account_health_state_revision; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_advance_account_health_state_revision BEFORE UPDATE OF owner_id, tg_user_id, session_str, session_fp, api_id, is_active, acc_status, status_reason, status_checked_at, proxy_id, shield_paused_until, cooldown_until, health_state_revision ON public.tg_accounts FOR EACH ROW EXECUTE FUNCTION public._advance_account_health_state_revision();

--
-- Name: contact_crm trg_crm_stage_history_contact; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_crm_stage_history_contact AFTER INSERT OR UPDATE OF stage, contact_id ON public.contact_crm FOR EACH ROW EXECUTE FUNCTION public._crm_stage_history_contact();

--
-- Name: crm_deals trg_crm_stage_history_deal; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_crm_stage_history_deal AFTER INSERT OR UPDATE OF stage ON public.crm_deals FOR EACH ROW EXECUTE FUNCTION public._crm_stage_history_deal();

--
-- Name: direct_invite_events trg_direct_invite_append_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_direct_invite_append_only BEFORE DELETE OR UPDATE ON public.direct_invite_events FOR EACH ROW EXECUTE FUNCTION public.direct_invite_append_only();

--
-- Name: operation_queue trg_guard_operation_dead_letter_receipt; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_guard_operation_dead_letter_receipt BEFORE INSERT ON public.operation_queue FOR EACH ROW WHEN (((new.params ? 'retry_of_op'::text) OR (new.params ? 'cloned_from_op'::text))) EXECUTE FUNCTION public._guard_operation_dead_letter_receipt();

--
-- Name: tg_accounts trg_immunity_capture_status; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_immunity_capture_status AFTER UPDATE OF acc_status ON public.tg_accounts FOR EACH ROW EXECUTE FUNCTION public._immunity_capture_status();

--
-- Name: tg_accounts trg_integration_emit_account_added; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_integration_emit_account_added AFTER INSERT ON public.tg_accounts FOR EACH ROW EXECUTE FUNCTION public._integration_emit_account_added();

--
-- Name: tg_accounts trg_integration_emit_account_status; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_integration_emit_account_status AFTER UPDATE OF acc_status ON public.tg_accounts FOR EACH ROW EXECUTE FUNCTION public._integration_emit_account_status();

--
-- Name: automation_events trg_integration_emit_automation; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_integration_emit_automation AFTER INSERT ON public.automation_events FOR EACH ROW EXECUTE FUNCTION public._integration_emit_automation();

--
-- Name: crm_deals trg_integration_emit_deal; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_integration_emit_deal AFTER INSERT OR UPDATE OF stage, value, title ON public.crm_deals FOR EACH ROW EXECUTE FUNCTION public._integration_emit_deal();

--
-- Name: operation_queue trg_integration_emit_operation; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_integration_emit_operation AFTER UPDATE OF status ON public.operation_queue FOR EACH ROW EXECUTE FUNCTION public._integration_emit_operation();

--
-- Name: contact_crm trg_integration_emit_pipeline; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_integration_emit_pipeline AFTER INSERT OR UPDATE OF stage, deal_value, currency ON public.contact_crm FOR EACH ROW EXECUTE FUNCTION public._integration_emit_pipeline();

--
-- Name: restriction_events trg_integration_emit_restriction; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_integration_emit_restriction AFTER INSERT ON public.restriction_events FOR EACH ROW EXECUTE FUNCTION public._integration_emit_restriction();

--
-- Name: operation_audit trg_resource_selection_invalidation; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_resource_selection_invalidation AFTER INSERT ON public.operation_audit FOR EACH ROW WHEN (((new.result = 'success'::text) AND (new.action = ANY (ARRAY['channel_restore'::text, 'channel_reconnect'::text, 'restriction_cleanup_disable'::text, 'restriction_cleanup_detach'::text, 'project_node_detach'::text])))) EXECUTE FUNCTION public.capture_resource_selection_invalidation();

--
-- Name: operation_queue trg_stamp_cancelled_queue_receipt; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_stamp_cancelled_queue_receipt BEFORE INSERT OR UPDATE OF status, result, finished_at, cancel_receipt_confirmed_at ON public.operation_queue FOR EACH ROW EXECUTE FUNCTION public._stamp_cancelled_queue_receipt();

--
-- Name: account_business_bot account_business_bot_account_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_business_bot
    ADD CONSTRAINT account_business_bot_account_id_fkey FOREIGN KEY (account_id) REFERENCES public.tg_accounts(id) ON DELETE CASCADE;

--
-- Name: account_flood_log account_flood_log_account_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_flood_log
    ADD CONSTRAINT account_flood_log_account_id_fkey FOREIGN KEY (account_id) REFERENCES public.tg_accounts(id) ON DELETE CASCADE;

--
-- Name: account_health_history account_health_history_account_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_health_history
    ADD CONSTRAINT account_health_history_account_id_fkey FOREIGN KEY (account_id) REFERENCES public.tg_accounts(id) ON DELETE CASCADE;

--
-- Name: account_trust_history account_trust_history_account_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.account_trust_history
    ADD CONSTRAINT account_trust_history_account_id_fkey FOREIGN KEY (account_id) REFERENCES public.tg_accounts(id) ON DELETE CASCADE;

--
-- Name: ad_posts_log ad_posts_log_placement_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ad_posts_log
    ADD CONSTRAINT ad_posts_log_placement_id_fkey FOREIGN KEY (placement_id) REFERENCES public.ad_placements(id) ON DELETE CASCADE;

--
-- Name: agent_address_chats agent_address_chats_address_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_address_chats
    ADD CONSTRAINT agent_address_chats_address_id_fkey FOREIGN KEY (address_id) REFERENCES public.agent_addresses(id) ON DELETE CASCADE;

--
-- Name: agent_address_consents agent_address_consents_address_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_address_consents
    ADD CONSTRAINT agent_address_consents_address_id_fkey FOREIGN KEY (address_id) REFERENCES public.agent_addresses(id) ON DELETE CASCADE;

--
-- Name: agent_address_messages agent_address_messages_address_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_address_messages
    ADD CONSTRAINT agent_address_messages_address_id_fkey FOREIGN KEY (address_id) REFERENCES public.agent_addresses(id) ON DELETE CASCADE;

--
-- Name: agent_address_reports agent_address_reports_address_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_address_reports
    ADD CONSTRAINT agent_address_reports_address_id_fkey FOREIGN KEY (address_id) REFERENCES public.agent_addresses(id) ON DELETE CASCADE;

--
-- Name: agent_address_requests agent_address_requests_address_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_address_requests
    ADD CONSTRAINT agent_address_requests_address_id_fkey FOREIGN KEY (address_id) REFERENCES public.agent_addresses(id) ON DELETE CASCADE;

--
-- Name: agent_own_bot_claims agent_own_bot_claims_address_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_own_bot_claims
    ADD CONSTRAINT agent_own_bot_claims_address_id_fkey FOREIGN KEY (address_id) REFERENCES public.agent_addresses(id) ON DELETE CASCADE;

--
-- Name: ambassador_status ambassador_status_tier_key_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ambassador_status
    ADD CONSTRAINT ambassador_status_tier_key_fkey FOREIGN KEY (tier_key) REFERENCES public.ambassador_tiers(tier_key);

--
-- Name: audience_overlaps audience_overlaps_node_a_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audience_overlaps
    ADD CONSTRAINT audience_overlaps_node_a_fkey FOREIGN KEY (node_a) REFERENCES public.graph_nodes(id) ON DELETE CASCADE;

--
-- Name: audience_overlaps audience_overlaps_node_b_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audience_overlaps
    ADD CONSTRAINT audience_overlaps_node_b_fkey FOREIGN KEY (node_b) REFERENCES public.graph_nodes(id) ON DELETE CASCADE;

--
-- Name: auto_funnel_runs auto_funnel_runs_funnel_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auto_funnel_runs
    ADD CONSTRAINT auto_funnel_runs_funnel_id_fkey FOREIGN KEY (funnel_id) REFERENCES public.auto_funnels(id) ON DELETE CASCADE;

--
-- Name: auto_funnel_steps auto_funnel_steps_funnel_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auto_funnel_steps
    ADD CONSTRAINT auto_funnel_steps_funnel_id_fkey FOREIGN KEY (funnel_id) REFERENCES public.auto_funnels(id) ON DELETE CASCADE;

--
-- Name: auto_replies auto_replies_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auto_replies
    ADD CONSTRAINT auto_replies_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE CASCADE;

--
-- Name: automation_rules automation_rules_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.automation_rules
    ADD CONSTRAINT automation_rules_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE CASCADE;

--
-- Name: bm_node_threads bm_node_threads_node_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bm_node_threads
    ADD CONSTRAINT bm_node_threads_node_id_fkey FOREIGN KEY (node_id) REFERENCES public.bm_telegram_nodes(id) ON DELETE CASCADE;

--
-- Name: bot_deep_links bot_deep_links_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_deep_links
    ADD CONSTRAINT bot_deep_links_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE CASCADE;

--
-- Name: bot_flood_config bot_flood_config_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_flood_config
    ADD CONSTRAINT bot_flood_config_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE CASCADE;

--
-- Name: bot_mesh_hops bot_mesh_hops_task_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_mesh_hops
    ADD CONSTRAINT bot_mesh_hops_task_id_fkey FOREIGN KEY (task_id) REFERENCES public.bot_mesh_tasks(task_id) ON DELETE CASCADE;

--
-- Name: bot_metrics bot_metrics_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_metrics
    ADD CONSTRAINT bot_metrics_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE CASCADE;

--
-- Name: bot_routing_weights bot_routing_weights_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_routing_weights
    ADD CONSTRAINT bot_routing_weights_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE CASCADE;

--
-- Name: bot_sales_demand bot_sales_demand_persona_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_demand
    ADD CONSTRAINT bot_sales_demand_persona_id_fkey FOREIGN KEY (persona_id) REFERENCES public.bot_sales_personas(id) ON DELETE CASCADE;

--
-- Name: bot_sales_dialogs bot_sales_dialogs_persona_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_dialogs
    ADD CONSTRAINT bot_sales_dialogs_persona_id_fkey FOREIGN KEY (persona_id) REFERENCES public.bot_sales_personas(id) ON DELETE SET NULL;

--
-- Name: bot_sales_kb_candidates bot_sales_kb_candidates_persona_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_kb_candidates
    ADD CONSTRAINT bot_sales_kb_candidates_persona_id_fkey FOREIGN KEY (persona_id) REFERENCES public.bot_sales_personas(id) ON DELETE CASCADE;

--
-- Name: bot_sales_orders bot_sales_orders_persona_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_orders
    ADD CONSTRAINT bot_sales_orders_persona_id_fkey FOREIGN KEY (persona_id) REFERENCES public.bot_sales_personas(id) ON DELETE SET NULL;

--
-- Name: bot_sales_product_photos bot_sales_product_photos_product_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_product_photos
    ADD CONSTRAINT bot_sales_product_photos_product_id_fkey FOREIGN KEY (product_id) REFERENCES public.bot_sales_products(id) ON DELETE CASCADE;

--
-- Name: bot_sales_products bot_sales_products_persona_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_products
    ADD CONSTRAINT bot_sales_products_persona_id_fkey FOREIGN KEY (persona_id) REFERENCES public.bot_sales_personas(id) ON DELETE CASCADE;

--
-- Name: bot_sales_qc_findings bot_sales_qc_findings_persona_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_sales_qc_findings
    ADD CONSTRAINT bot_sales_qc_findings_persona_id_fkey FOREIGN KEY (persona_id) REFERENCES public.bot_sales_personas(id) ON DELETE CASCADE;

--
-- Name: bot_update_offsets bot_update_offsets_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_update_offsets
    ADD CONSTRAINT bot_update_offsets_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE CASCADE;

--
-- Name: bot_users bot_users_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_users
    ADD CONSTRAINT bot_users_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE CASCADE;

--
-- Name: bot_widget_votes bot_widget_votes_widget_row_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_widget_votes
    ADD CONSTRAINT bot_widget_votes_widget_row_fkey FOREIGN KEY (widget_row) REFERENCES public.bot_widgets(id) ON DELETE CASCADE;

--
-- Name: bot_widgets bot_widgets_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bot_widgets
    ADD CONSTRAINT bot_widgets_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE CASCADE;

--
-- Name: broadcast_campaign_ops broadcast_campaign_ops_campaign_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.broadcast_campaign_ops
    ADD CONSTRAINT broadcast_campaign_ops_campaign_id_fkey FOREIGN KEY (campaign_id) REFERENCES public.broadcast_campaigns(id) ON DELETE CASCADE;

--
-- Name: broadcasts broadcasts_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.broadcasts
    ADD CONSTRAINT broadcasts_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE CASCADE;

--
-- Name: bulk_contact_receipts bulk_contact_receipts_owner_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bulk_contact_receipts
    ADD CONSTRAINT bulk_contact_receipts_owner_id_fkey FOREIGN KEY (owner_id) REFERENCES public.platform_users(user_id) ON DELETE CASCADE;

--
-- Name: cb_activity_daily cb_activity_daily_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_activity_daily
    ADD CONSTRAINT cb_activity_daily_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_agent_actions cb_agent_actions_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_agent_actions
    ADD CONSTRAINT cb_agent_actions_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_agents cb_agents_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_agents
    ADD CONSTRAINT cb_agents_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_ai_drafts cb_ai_drafts_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_ai_drafts
    ADD CONSTRAINT cb_ai_drafts_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_ai_sources cb_ai_sources_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_ai_sources
    ADD CONSTRAINT cb_ai_sources_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_brain_imported cb_brain_imported_source_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_brain_imported
    ADD CONSTRAINT cb_brain_imported_source_id_fkey FOREIGN KEY (source_id) REFERENCES public.cb_brain_sources(id) ON DELETE CASCADE;

--
-- Name: cb_brain_messages cb_brain_messages_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_brain_messages
    ADD CONSTRAINT cb_brain_messages_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_brain_sources cb_brain_sources_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_brain_sources
    ADD CONSTRAINT cb_brain_sources_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_club_invites cb_club_invites_club_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_club_invites
    ADD CONSTRAINT cb_club_invites_club_id_fkey FOREIGN KEY (club_id) REFERENCES public.cb_clubs(id) ON DELETE CASCADE;

--
-- Name: cb_clubs cb_clubs_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_clubs
    ADD CONSTRAINT cb_clubs_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_companies cb_companies_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_companies
    ADD CONSTRAINT cb_companies_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_connects cb_connects_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_connects
    ADD CONSTRAINT cb_connects_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_core_access cb_core_access_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_access
    ADD CONSTRAINT cb_core_access_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_core_activity cb_core_activity_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_activity
    ADD CONSTRAINT cb_core_activity_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_core_charges cb_core_charges_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_charges
    ADD CONSTRAINT cb_core_charges_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_core_charges cb_core_charges_invoice_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_charges
    ADD CONSTRAINT cb_core_charges_invoice_id_fkey FOREIGN KEY (invoice_id) REFERENCES public.cb_core_invoices(id) ON DELETE CASCADE;

--
-- Name: cb_core_invites cb_core_invites_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_invites
    ADD CONSTRAINT cb_core_invites_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_core_invoices cb_core_invoices_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_invoices
    ADD CONSTRAINT cb_core_invoices_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_core_newcomers cb_core_newcomers_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_newcomers
    ADD CONSTRAINT cb_core_newcomers_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_core_referrals cb_core_referrals_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_referrals
    ADD CONSTRAINT cb_core_referrals_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_core_returnees cb_core_returnees_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_returnees
    ADD CONSTRAINT cb_core_returnees_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_core_seats cb_core_seats_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_seats
    ADD CONSTRAINT cb_core_seats_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_core_settings cb_core_settings_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_settings
    ADD CONSTRAINT cb_core_settings_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_core_statuses cb_core_statuses_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_statuses
    ADD CONSTRAINT cb_core_statuses_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_core_tags cb_core_tags_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_core_tags
    ADD CONSTRAINT cb_core_tags_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_deploy_items cb_deploy_items_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_deploy_items
    ADD CONSTRAINT cb_deploy_items_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_disputes cb_disputes_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_disputes
    ADD CONSTRAINT cb_disputes_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_disputes cb_disputes_order_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_disputes
    ADD CONSTRAINT cb_disputes_order_id_fkey FOREIGN KEY (order_id) REFERENCES public.cb_orders(id) ON DELETE CASCADE;

--
-- Name: cb_edges cb_edges_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_edges
    ADD CONSTRAINT cb_edges_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_edges cb_edges_dst_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_edges
    ADD CONSTRAINT cb_edges_dst_id_fkey FOREIGN KEY (dst_id) REFERENCES public.cb_entities(id) ON DELETE CASCADE;

--
-- Name: cb_edges cb_edges_src_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_edges
    ADD CONSTRAINT cb_edges_src_id_fkey FOREIGN KEY (src_id) REFERENCES public.cb_entities(id) ON DELETE CASCADE;

--
-- Name: cb_entities cb_entities_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_entities
    ADD CONSTRAINT cb_entities_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_entities cb_entities_company_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_entities
    ADD CONSTRAINT cb_entities_company_id_fkey FOREIGN KEY (company_id) REFERENCES public.cb_companies(id) ON DELETE CASCADE;

--
-- Name: cb_entities cb_entities_listing_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_entities
    ADD CONSTRAINT cb_entities_listing_id_fkey FOREIGN KEY (listing_id) REFERENCES public.cb_listings(id) ON DELETE CASCADE;

--
-- Name: cb_entities cb_entities_member_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_entities
    ADD CONSTRAINT cb_entities_member_id_fkey FOREIGN KEY (member_id) REFERENCES public.cb_members(id) ON DELETE CASCADE;

--
-- Name: cb_events cb_events_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_events
    ADD CONSTRAINT cb_events_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_intros cb_intros_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_intros
    ADD CONSTRAINT cb_intros_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_intros cb_intros_entity_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_intros
    ADD CONSTRAINT cb_intros_entity_id_fkey FOREIGN KEY (entity_id) REFERENCES public.cb_entities(id) ON DELETE SET NULL;

--
-- Name: cb_kb_articles cb_kb_articles_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_kb_articles
    ADD CONSTRAINT cb_kb_articles_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_listings cb_listings_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_listings
    ADD CONSTRAINT cb_listings_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_members cb_members_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_members
    ADD CONSTRAINT cb_members_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_mod_log cb_mod_log_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_mod_log
    ADD CONSTRAINT cb_mod_log_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_open_questions cb_open_questions_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_open_questions
    ADD CONSTRAINT cb_open_questions_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_order_events cb_order_events_order_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_order_events
    ADD CONSTRAINT cb_order_events_order_id_fkey FOREIGN KEY (order_id) REFERENCES public.cb_orders(id) ON DELETE CASCADE;

--
-- Name: cb_orders cb_orders_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_orders
    ADD CONSTRAINT cb_orders_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_orders cb_orders_listing_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_orders
    ADD CONSTRAINT cb_orders_listing_id_fkey FOREIGN KEY (listing_id) REFERENCES public.cb_listings(id) ON DELETE SET NULL;

--
-- Name: cb_question_answers cb_question_answers_question_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_question_answers
    ADD CONSTRAINT cb_question_answers_question_id_fkey FOREIGN KEY (question_id) REFERENCES public.cb_open_questions(id) ON DELETE CASCADE;

--
-- Name: cb_question_visits cb_question_visits_question_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_question_visits
    ADD CONSTRAINT cb_question_visits_question_id_fkey FOREIGN KEY (question_id) REFERENCES public.cb_open_questions(id) ON DELETE CASCADE;

--
-- Name: cb_reputation_events cb_reputation_events_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_reputation_events
    ADD CONSTRAINT cb_reputation_events_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_reviews cb_reviews_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_reviews
    ADD CONSTRAINT cb_reviews_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_reviews cb_reviews_order_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_reviews
    ADD CONSTRAINT cb_reviews_order_id_fkey FOREIGN KEY (order_id) REFERENCES public.cb_orders(id) ON DELETE CASCADE;

--
-- Name: cb_venture_applications cb_venture_applications_role_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_venture_applications
    ADD CONSTRAINT cb_venture_applications_role_id_fkey FOREIGN KEY (role_id) REFERENCES public.cb_venture_roles(id) ON DELETE CASCADE;

--
-- Name: cb_venture_applications cb_venture_applications_venture_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_venture_applications
    ADD CONSTRAINT cb_venture_applications_venture_id_fkey FOREIGN KEY (venture_id) REFERENCES public.cb_ventures(id) ON DELETE CASCADE;

--
-- Name: cb_venture_events cb_venture_events_venture_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_venture_events
    ADD CONSTRAINT cb_venture_events_venture_id_fkey FOREIGN KEY (venture_id) REFERENCES public.cb_ventures(id) ON DELETE CASCADE;

--
-- Name: cb_venture_milestones cb_venture_milestones_venture_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_venture_milestones
    ADD CONSTRAINT cb_venture_milestones_venture_id_fkey FOREIGN KEY (venture_id) REFERENCES public.cb_ventures(id) ON DELETE CASCADE;

--
-- Name: cb_venture_roles cb_venture_roles_venture_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_venture_roles
    ADD CONSTRAINT cb_venture_roles_venture_id_fkey FOREIGN KEY (venture_id) REFERENCES public.cb_ventures(id) ON DELETE CASCADE;

--
-- Name: cb_ventures cb_ventures_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_ventures
    ADD CONSTRAINT cb_ventures_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: cb_ventures cb_ventures_entity_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_ventures
    ADD CONSTRAINT cb_ventures_entity_id_fkey FOREIGN KEY (entity_id) REFERENCES public.cb_entities(id) ON DELETE SET NULL;

--
-- Name: cb_verifications cb_verifications_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cb_verifications
    ADD CONSTRAINT cb_verifications_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE CASCADE;

--
-- Name: channel_description_intents channel_description_intents_owner_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_description_intents
    ADD CONSTRAINT channel_description_intents_owner_id_fkey FOREIGN KEY (owner_id) REFERENCES public.platform_users(user_id) ON DELETE CASCADE;

--
-- Name: channel_description_plans channel_description_plans_owner_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_description_plans
    ADD CONSTRAINT channel_description_plans_owner_id_fkey FOREIGN KEY (owner_id) REFERENCES public.platform_users(user_id) ON DELETE CASCADE;

--
-- Name: channel_description_probe_budget channel_description_probe_budget_owner_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_description_probe_budget
    ADD CONSTRAINT channel_description_probe_budget_owner_id_fkey FOREIGN KEY (owner_id) REFERENCES public.platform_users(user_id) ON DELETE CASCADE;

--
-- Name: channel_search_rankings channel_search_rankings_keyword_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.channel_search_rankings
    ADD CONSTRAINT channel_search_rankings_keyword_id_fkey FOREIGN KEY (keyword_id) REFERENCES public.channel_tracked_keywords(id) ON DELETE CASCADE;

--
-- Name: community_channels community_channels_node_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.community_channels
    ADD CONSTRAINT community_channels_node_id_fkey FOREIGN KEY (node_id) REFERENCES public.community_nodes(id) ON DELETE CASCADE;

--
-- Name: community_node_members community_node_members_node_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.community_node_members
    ADD CONSTRAINT community_node_members_node_id_fkey FOREIGN KEY (node_id) REFERENCES public.community_nodes(id) ON DELETE CASCADE;

--
-- Name: consent_campaign_joins consent_campaign_joins_campaign_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.consent_campaign_joins
    ADD CONSTRAINT consent_campaign_joins_campaign_id_fkey FOREIGN KEY (campaign_id) REFERENCES public.consent_campaigns(id) ON DELETE CASCADE;

--
-- Name: consent_campaign_recipients consent_campaign_recipients_campaign_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.consent_campaign_recipients
    ADD CONSTRAINT consent_campaign_recipients_campaign_id_fkey FOREIGN KEY (campaign_id) REFERENCES public.consent_campaigns(id) ON DELETE CASCADE;

--
-- Name: contact_conflicts contact_conflicts_contact_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_conflicts
    ADD CONSTRAINT contact_conflicts_contact_id_fkey FOREIGN KEY (contact_id) REFERENCES public.unified_contacts(id) ON DELETE CASCADE;

--
-- Name: contact_crm_activity contact_crm_activity_contact_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_crm_activity
    ADD CONSTRAINT contact_crm_activity_contact_id_fkey FOREIGN KEY (contact_id) REFERENCES public.unified_contacts(id) ON DELETE CASCADE;

--
-- Name: contact_crm contact_crm_contact_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_crm
    ADD CONSTRAINT contact_crm_contact_id_fkey FOREIGN KEY (contact_id) REFERENCES public.unified_contacts(id) ON DELETE CASCADE;

--
-- Name: contact_group_members contact_group_members_contact_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_group_members
    ADD CONSTRAINT contact_group_members_contact_id_fkey FOREIGN KEY (contact_id) REFERENCES public.unified_contacts(id) ON DELETE CASCADE;

--
-- Name: contact_group_members contact_group_members_group_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_group_members
    ADD CONSTRAINT contact_group_members_group_id_fkey FOREIGN KEY (group_id) REFERENCES public.contact_groups(id) ON DELETE CASCADE;

--
-- Name: contact_history contact_history_contact_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_history
    ADD CONSTRAINT contact_history_contact_id_fkey FOREIGN KEY (contact_id) REFERENCES public.unified_contacts(id) ON DELETE CASCADE;

--
-- Name: contact_identity_graph contact_identity_graph_contact_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_identity_graph
    ADD CONSTRAINT contact_identity_graph_contact_id_fkey FOREIGN KEY (contact_id) REFERENCES public.unified_contacts(id) ON DELETE CASCADE;

--
-- Name: contact_relationships contact_relationships_contact_a_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_relationships
    ADD CONSTRAINT contact_relationships_contact_a_id_fkey FOREIGN KEY (contact_a_id) REFERENCES public.unified_contacts(id) ON DELETE CASCADE;

--
-- Name: contact_relationships contact_relationships_contact_b_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_relationships
    ADD CONSTRAINT contact_relationships_contact_b_id_fkey FOREIGN KEY (contact_b_id) REFERENCES public.unified_contacts(id) ON DELETE CASCADE;

--
-- Name: contact_smart_tags contact_smart_tags_contact_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_smart_tags
    ADD CONSTRAINT contact_smart_tags_contact_id_fkey FOREIGN KEY (contact_id) REFERENCES public.unified_contacts(id) ON DELETE CASCADE;

--
-- Name: contact_sources contact_sources_contact_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_sources
    ADD CONSTRAINT contact_sources_contact_id_fkey FOREIGN KEY (contact_id) REFERENCES public.unified_contacts(id) ON DELETE CASCADE;

--
-- Name: contact_versions contact_versions_contact_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contact_versions
    ADD CONSTRAINT contact_versions_contact_id_fkey FOREIGN KEY (contact_id) REFERENCES public.unified_contacts(id) ON DELETE CASCADE;

--
-- Name: crm_activity crm_activity_deal_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_activity
    ADD CONSTRAINT crm_activity_deal_id_fkey FOREIGN KEY (deal_id) REFERENCES public.crm_deals(id) ON DELETE CASCADE;

--
-- Name: crm_inbound_alert_outbox crm_inbound_alert_outbox_owner_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_inbound_alert_outbox
    ADD CONSTRAINT crm_inbound_alert_outbox_owner_id_fkey FOREIGN KEY (owner_id) REFERENCES public.notification_settings(user_id) ON DELETE CASCADE;

--
-- Name: crm_links crm_links_endpoint_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_links
    ADD CONSTRAINT crm_links_endpoint_id_fkey FOREIGN KEY (endpoint_id) REFERENCES public.webhook_endpoints(id) ON DELETE CASCADE;

--
-- Name: crm_promise_scans crm_promise_scans_contact_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_promise_scans
    ADD CONSTRAINT crm_promise_scans_contact_id_fkey FOREIGN KEY (contact_id) REFERENCES public.unified_contacts(id) ON DELETE CASCADE;

--
-- Name: crm_promises crm_promises_contact_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_promises
    ADD CONSTRAINT crm_promises_contact_id_fkey FOREIGN KEY (contact_id) REFERENCES public.unified_contacts(id) ON DELETE CASCADE;

--
-- Name: crm_wishes crm_wishes_contact_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crm_wishes
    ADD CONSTRAINT crm_wishes_contact_id_fkey FOREIGN KEY (contact_id) REFERENCES public.unified_contacts(id) ON DELETE CASCADE;

--
-- Name: deal_pacts deal_pacts_contact_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.deal_pacts
    ADD CONSTRAINT deal_pacts_contact_id_fkey FOREIGN KEY (contact_id) REFERENCES public.unified_contacts(id) ON DELETE CASCADE;

--
-- Name: deep_link_visits deep_link_visits_link_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.deep_link_visits
    ADD CONSTRAINT deep_link_visits_link_id_fkey FOREIGN KEY (link_id) REFERENCES public.bot_deep_links(id) ON DELETE CASCADE;

--
-- Name: direct_invite_events direct_invite_events_contract_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.direct_invite_events
    ADD CONSTRAINT direct_invite_events_contract_id_fkey FOREIGN KEY (contract_id) REFERENCES public.direct_invite_contracts(id) ON DELETE CASCADE;

--
-- Name: dm_campaign_log dm_campaign_log_campaign_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.dm_campaign_log
    ADD CONSTRAINT dm_campaign_log_campaign_id_fkey FOREIGN KEY (campaign_id) REFERENCES public.dm_campaigns(id) ON DELETE CASCADE;

--
-- Name: ecosystem_members ecosystem_members_ecosystem_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ecosystem_members
    ADD CONSTRAINT ecosystem_members_ecosystem_id_fkey FOREIGN KEY (ecosystem_id) REFERENCES public.ecosystems(id) ON DELETE CASCADE;

--
-- Name: entity_follow_events entity_follow_events_follow_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.entity_follow_events
    ADD CONSTRAINT entity_follow_events_follow_id_fkey FOREIGN KEY (follow_id) REFERENCES public.entity_follows(id) ON DELETE CASCADE;

--
-- Name: experiment_assignments experiment_assignments_experiment_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.experiment_assignments
    ADD CONSTRAINT experiment_assignments_experiment_id_fkey FOREIGN KEY (experiment_id) REFERENCES public.experiments(id) ON DELETE CASCADE;

--
-- Name: experiment_assignments experiment_assignments_variant_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.experiment_assignments
    ADD CONSTRAINT experiment_assignments_variant_id_fkey FOREIGN KEY (variant_id) REFERENCES public.experiment_variants(id) ON DELETE CASCADE;

--
-- Name: experiment_variants experiment_variants_experiment_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.experiment_variants
    ADD CONSTRAINT experiment_variants_experiment_id_fkey FOREIGN KEY (experiment_id) REFERENCES public.experiments(id) ON DELETE CASCADE;

--
-- Name: experiments experiments_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.experiments
    ADD CONSTRAINT experiments_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE CASCADE;

--
-- Name: factory_launch_receipts factory_launch_receipts_op_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.factory_launch_receipts
    ADD CONSTRAINT factory_launch_receipts_op_id_fkey FOREIGN KEY (op_id) REFERENCES public.operation_queue(id) ON DELETE SET NULL;

--
-- Name: factory_launch_receipts factory_launch_receipts_owner_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.factory_launch_receipts
    ADD CONSTRAINT factory_launch_receipts_owner_id_fkey FOREIGN KEY (owner_id) REFERENCES public.platform_users(user_id) ON DELETE CASCADE;

--
-- Name: farm_catalogue_bookmarks farm_catalogue_bookmarks_resource_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_catalogue_bookmarks
    ADD CONSTRAINT farm_catalogue_bookmarks_resource_id_fkey FOREIGN KEY (resource_id) REFERENCES public.farm_resources(id) ON DELETE CASCADE;

--
-- Name: farm_create_jobs farm_create_jobs_profile_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_create_jobs
    ADD CONSTRAINT farm_create_jobs_profile_id_fkey FOREIGN KEY (profile_id) REFERENCES public.farm_profiles(id) ON DELETE SET NULL;

--
-- Name: farm_order_items farm_order_items_order_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_order_items
    ADD CONSTRAINT farm_order_items_order_id_fkey FOREIGN KEY (order_id) REFERENCES public.farm_orders(id) ON DELETE CASCADE;

--
-- Name: farm_order_items farm_order_items_recipient_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_order_items
    ADD CONSTRAINT farm_order_items_recipient_id_fkey FOREIGN KEY (recipient_id) REFERENCES public.farm_order_recipients(id) ON DELETE SET NULL;

--
-- Name: farm_order_items farm_order_items_resource_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_order_items
    ADD CONSTRAINT farm_order_items_resource_id_fkey FOREIGN KEY (resource_id) REFERENCES public.farm_resources(id) ON DELETE CASCADE;

--
-- Name: farm_order_recipients farm_order_recipients_order_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_order_recipients
    ADD CONSTRAINT farm_order_recipients_order_id_fkey FOREIGN KEY (order_id) REFERENCES public.farm_orders(id) ON DELETE CASCADE;

--
-- Name: farm_post_log farm_post_log_resource_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_post_log
    ADD CONSTRAINT farm_post_log_resource_id_fkey FOREIGN KEY (resource_id) REFERENCES public.farm_resources(id) ON DELETE CASCADE;

--
-- Name: farm_resources farm_resources_job_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_resources
    ADD CONSTRAINT farm_resources_job_id_fkey FOREIGN KEY (job_id) REFERENCES public.farm_create_jobs(id) ON DELETE SET NULL;

--
-- Name: farm_resources farm_resources_profile_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_resources
    ADD CONSTRAINT farm_resources_profile_id_fkey FOREIGN KEY (profile_id) REFERENCES public.farm_profiles(id) ON DELETE SET NULL;

--
-- Name: farm_templates farm_templates_profile_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.farm_templates
    ADD CONSTRAINT farm_templates_profile_id_fkey FOREIGN KEY (profile_id) REFERENCES public.farm_profiles(id) ON DELETE CASCADE;

--
-- Name: flow_runs flow_runs_flow_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.flow_runs
    ADD CONSTRAINT flow_runs_flow_id_fkey FOREIGN KEY (flow_id) REFERENCES public.flow_definitions(id) ON DELETE CASCADE;

--
-- Name: funnel_steps funnel_steps_funnel_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.funnel_steps
    ADD CONSTRAINT funnel_steps_funnel_id_fkey FOREIGN KEY (funnel_id) REFERENCES public.funnels(id) ON DELETE CASCADE;

--
-- Name: funnel_subscriptions funnel_subscriptions_funnel_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.funnel_subscriptions
    ADD CONSTRAINT funnel_subscriptions_funnel_id_fkey FOREIGN KEY (funnel_id) REFERENCES public.funnels(id) ON DELETE CASCADE;

--
-- Name: funnels funnels_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.funnels
    ADD CONSTRAINT funnels_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE CASCADE;

--
-- Name: geo_channel_series geo_channel_series_anchor_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geo_channel_series
    ADD CONSTRAINT geo_channel_series_anchor_id_fkey FOREIGN KEY (anchor_id) REFERENCES public.global_presence_plans(id) ON DELETE CASCADE;

--
-- Name: geo_project_bindings geo_project_bindings_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geo_project_bindings
    ADD CONSTRAINT geo_project_bindings_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.geo_projects(id) ON DELETE CASCADE;

--
-- Name: geo_project_events geo_project_events_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geo_project_events
    ADD CONSTRAINT geo_project_events_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.geo_projects(id) ON DELETE CASCADE;

--
-- Name: geo_project_plans geo_project_plans_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geo_project_plans
    ADD CONSTRAINT geo_project_plans_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.geo_projects(id) ON DELETE CASCADE;

--
-- Name: geo_project_versions geo_project_versions_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geo_project_versions
    ADD CONSTRAINT geo_project_versions_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.geo_projects(id) ON DELETE CASCADE;

--
-- Name: ghost_action_log ghost_action_log_ghost_profile_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ghost_action_log
    ADD CONSTRAINT ghost_action_log_ghost_profile_id_fkey FOREIGN KEY (ghost_profile_id) REFERENCES public.ghost_profiles(id) ON DELETE CASCADE;

--
-- Name: gift_inventory gift_inventory_account_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_inventory
    ADD CONSTRAINT gift_inventory_account_id_fkey FOREIGN KEY (account_id) REFERENCES public.tg_accounts(id) ON DELETE CASCADE;

--
-- Name: gift_inventory gift_inventory_owner_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_inventory
    ADD CONSTRAINT gift_inventory_owner_id_fkey FOREIGN KEY (owner_id) REFERENCES public.platform_users(user_id) ON DELETE CASCADE;

--
-- Name: gift_recipients gift_recipients_owner_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_recipients
    ADD CONSTRAINT gift_recipients_owner_id_fkey FOREIGN KEY (owner_id) REFERENCES public.platform_users(user_id) ON DELETE CASCADE;

--
-- Name: gift_transfer_items gift_transfer_items_account_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_transfer_items
    ADD CONSTRAINT gift_transfer_items_account_id_fkey FOREIGN KEY (account_id) REFERENCES public.tg_accounts(id) ON DELETE CASCADE;

--
-- Name: gift_transfer_items gift_transfer_items_inventory_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_transfer_items
    ADD CONSTRAINT gift_transfer_items_inventory_id_fkey FOREIGN KEY (inventory_id) REFERENCES public.gift_inventory(id) ON DELETE CASCADE;

--
-- Name: gift_transfer_items gift_transfer_items_plan_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_transfer_items
    ADD CONSTRAINT gift_transfer_items_plan_id_fkey FOREIGN KEY (plan_id) REFERENCES public.gift_transfer_plans(id) ON DELETE CASCADE;

--
-- Name: gift_transfer_ops gift_transfer_ops_operation_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_transfer_ops
    ADD CONSTRAINT gift_transfer_ops_operation_id_fkey FOREIGN KEY (operation_id) REFERENCES public.operation_queue(id) ON DELETE CASCADE;

--
-- Name: gift_transfer_ops gift_transfer_ops_plan_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_transfer_ops
    ADD CONSTRAINT gift_transfer_ops_plan_id_fkey FOREIGN KEY (plan_id) REFERENCES public.gift_transfer_plans(id) ON DELETE CASCADE;

--
-- Name: gift_transfer_plans gift_transfer_plans_owner_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_transfer_plans
    ADD CONSTRAINT gift_transfer_plans_owner_id_fkey FOREIGN KEY (owner_id) REFERENCES public.platform_users(user_id) ON DELETE CASCADE;

--
-- Name: gift_transfer_reports gift_transfer_reports_owner_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_transfer_reports
    ADD CONSTRAINT gift_transfer_reports_owner_id_fkey FOREIGN KEY (owner_id) REFERENCES public.platform_users(user_id) ON DELETE CASCADE;

--
-- Name: gift_transfer_reports gift_transfer_reports_plan_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gift_transfer_reports
    ADD CONSTRAINT gift_transfer_reports_plan_id_fkey FOREIGN KEY (plan_id) REFERENCES public.gift_transfer_plans(id) ON DELETE CASCADE;

--
-- Name: global_presence_targets global_presence_targets_plan_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.global_presence_targets
    ADD CONSTRAINT global_presence_targets_plan_id_fkey FOREIGN KEY (plan_id) REFERENCES public.global_presence_plans(id) ON DELETE CASCADE;

--
-- Name: graph_edges graph_edges_from_node_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.graph_edges
    ADD CONSTRAINT graph_edges_from_node_fkey FOREIGN KEY (from_node) REFERENCES public.graph_nodes(id) ON DELETE CASCADE;

--
-- Name: graph_edges graph_edges_to_node_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.graph_edges
    ADD CONSTRAINT graph_edges_to_node_fkey FOREIGN KEY (to_node) REFERENCES public.graph_nodes(id) ON DELETE CASCADE;

--
-- Name: growth_actions growth_actions_goal_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_actions
    ADD CONSTRAINT growth_actions_goal_id_fkey FOREIGN KEY (goal_id) REFERENCES public.growth_goals(id) ON DELETE CASCADE;

--
-- Name: growth_reports growth_reports_goal_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_reports
    ADD CONSTRAINT growth_reports_goal_id_fkey FOREIGN KEY (goal_id) REFERENCES public.growth_goals(id) ON DELETE CASCADE;

--
-- Name: growth_schedule growth_schedule_seed_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_schedule
    ADD CONSTRAINT growth_schedule_seed_id_fkey FOREIGN KEY (seed_id) REFERENCES public.growth_content_seeds(id) ON DELETE CASCADE;

--
-- Name: host_rentals host_rentals_offering_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.host_rentals
    ADD CONSTRAINT host_rentals_offering_id_fkey FOREIGN KEY (offering_id) REFERENCES public.host_offerings(id) ON DELETE CASCADE;

--
-- Name: instagram_crm_activity instagram_crm_activity_owner_id_thread_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_crm_activity
    ADD CONSTRAINT instagram_crm_activity_owner_id_thread_id_fkey FOREIGN KEY (owner_id, thread_id) REFERENCES public.instagram_threads(owner_id, id);

--
-- Name: instagram_messages instagram_messages_owner_id_thread_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_messages
    ADD CONSTRAINT instagram_messages_owner_id_thread_id_fkey FOREIGN KEY (owner_id, thread_id) REFERENCES public.instagram_threads(owner_id, id);

--
-- Name: instagram_sync_requests instagram_sync_requests_owner_id_account_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_sync_requests
    ADD CONSTRAINT instagram_sync_requests_owner_id_account_id_fkey FOREIGN KEY (owner_id, account_id) REFERENCES public.instagram_accounts(owner_id, id);

--
-- Name: instagram_sync_runs instagram_sync_runs_owner_id_account_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_sync_runs
    ADD CONSTRAINT instagram_sync_runs_owner_id_account_id_fkey FOREIGN KEY (owner_id, account_id) REFERENCES public.instagram_accounts(owner_id, id);

--
-- Name: instagram_sync_state instagram_sync_state_owner_id_account_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_sync_state
    ADD CONSTRAINT instagram_sync_state_owner_id_account_id_fkey FOREIGN KEY (owner_id, account_id) REFERENCES public.instagram_accounts(owner_id, id);

--
-- Name: instagram_threads instagram_threads_owner_id_account_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.instagram_threads
    ADD CONSTRAINT instagram_threads_owner_id_account_id_fkey FOREIGN KEY (owner_id, account_id) REFERENCES public.instagram_accounts(owner_id, id);

--
-- Name: keyword_hits keyword_hits_watcher_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.keyword_hits
    ADD CONSTRAINT keyword_hits_watcher_id_fkey FOREIGN KEY (watcher_id) REFERENCES public.keyword_watchers(id) ON DELETE CASCADE;

--
-- Name: keyword_stats keyword_stats_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.keyword_stats
    ADD CONSTRAINT keyword_stats_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE CASCADE;

--
-- Name: lead_actions lead_actions_lead_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lead_actions
    ADD CONSTRAINT lead_actions_lead_id_fkey FOREIGN KEY (lead_id) REFERENCES public.user_leads(id) ON DELETE CASCADE;

--
-- Name: mesh_queue mesh_queue_mesh_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mesh_queue
    ADD CONSTRAINT mesh_queue_mesh_id_fkey FOREIGN KEY (mesh_id) REFERENCES public.content_meshes(id) ON DELETE CASCADE;

--
-- Name: mesh_queue mesh_queue_target_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mesh_queue
    ADD CONSTRAINT mesh_queue_target_id_fkey FOREIGN KEY (target_id) REFERENCES public.mesh_targets(id) ON DELETE CASCADE;

--
-- Name: mesh_targets mesh_targets_mesh_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mesh_targets
    ADD CONSTRAINT mesh_targets_mesh_id_fkey FOREIGN KEY (mesh_id) REFERENCES public.content_meshes(id) ON DELETE CASCADE;

--
-- Name: mp_favorites mp_favorites_service_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_favorites
    ADD CONSTRAINT mp_favorites_service_id_fkey FOREIGN KEY (service_id) REFERENCES public.mp_services(id) ON DELETE CASCADE;

--
-- Name: mp_order_messages mp_order_messages_order_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_order_messages
    ADD CONSTRAINT mp_order_messages_order_id_fkey FOREIGN KEY (order_id) REFERENCES public.mp_orders(id) ON DELETE CASCADE;

--
-- Name: mp_orders mp_orders_provider_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_orders
    ADD CONSTRAINT mp_orders_provider_id_fkey FOREIGN KEY (provider_id) REFERENCES public.mp_providers(id);

--
-- Name: mp_orders mp_orders_service_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_orders
    ADD CONSTRAINT mp_orders_service_id_fkey FOREIGN KEY (service_id) REFERENCES public.mp_services(id);

--
-- Name: mp_payouts mp_payouts_provider_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_payouts
    ADD CONSTRAINT mp_payouts_provider_id_fkey FOREIGN KEY (provider_id) REFERENCES public.mp_providers(id);

--
-- Name: mp_provider_api_keys mp_provider_api_keys_provider_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_provider_api_keys
    ADD CONSTRAINT mp_provider_api_keys_provider_id_fkey FOREIGN KEY (provider_id) REFERENCES public.mp_providers(id) ON DELETE CASCADE;

--
-- Name: mp_reviews mp_reviews_order_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_reviews
    ADD CONSTRAINT mp_reviews_order_id_fkey FOREIGN KEY (order_id) REFERENCES public.mp_orders(id) ON DELETE CASCADE;

--
-- Name: mp_services mp_services_provider_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_services
    ADD CONSTRAINT mp_services_provider_id_fkey FOREIGN KEY (provider_id) REFERENCES public.mp_providers(id) ON DELETE CASCADE;

--
-- Name: mp_stock_items mp_stock_items_service_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mp_stock_items
    ADD CONSTRAINT mp_stock_items_service_id_fkey FOREIGN KEY (service_id) REFERENCES public.mp_services(id) ON DELETE CASCADE;

--
-- Name: narrative_posts narrative_posts_campaign_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.narrative_posts
    ADD CONSTRAINT narrative_posts_campaign_id_fkey FOREIGN KEY (campaign_id) REFERENCES public.narrative_campaigns(id) ON DELETE CASCADE;

--
-- Name: network_edges network_edges_instance_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.network_edges
    ADD CONSTRAINT network_edges_instance_id_fkey FOREIGN KEY (instance_id) REFERENCES public.network_instances(id) ON DELETE CASCADE;

--
-- Name: network_edges network_edges_source_node_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.network_edges
    ADD CONSTRAINT network_edges_source_node_id_fkey FOREIGN KEY (source_node_id) REFERENCES public.network_nodes(id);

--
-- Name: network_edges network_edges_target_node_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.network_edges
    ADD CONSTRAINT network_edges_target_node_id_fkey FOREIGN KEY (target_node_id) REFERENCES public.network_nodes(id);

--
-- Name: network_instances network_instances_template_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.network_instances
    ADD CONSTRAINT network_instances_template_id_fkey FOREIGN KEY (template_id) REFERENCES public.network_templates(id);

--
-- Name: network_nodes network_nodes_instance_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.network_nodes
    ADD CONSTRAINT network_nodes_instance_id_fkey FOREIGN KEY (instance_id) REFERENCES public.network_instances(id) ON DELETE CASCADE;

--
-- Name: niche_asset_actions niche_asset_actions_asset_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.niche_asset_actions
    ADD CONSTRAINT niche_asset_actions_asset_id_fkey FOREIGN KEY (asset_id) REFERENCES public.niche_assets(id) ON DELETE CASCADE;

--
-- Name: niche_assets niche_assets_campaign_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.niche_assets
    ADD CONSTRAINT niche_assets_campaign_id_fkey FOREIGN KEY (campaign_id) REFERENCES public.niche_campaigns(id) ON DELETE SET NULL;

--
-- Name: notary_observations notary_observations_watch_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notary_observations
    ADD CONSTRAINT notary_observations_watch_id_fkey FOREIGN KEY (watch_id) REFERENCES public.notary_watches(id) ON DELETE CASCADE;

--
-- Name: observation_state observation_state_account_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.observation_state
    ADD CONSTRAINT observation_state_account_id_fkey FOREIGN KEY (account_id) REFERENCES public.tg_accounts(id) ON DELETE CASCADE;

--
-- Name: observation_state observation_state_keyword_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.observation_state
    ADD CONSTRAINT observation_state_keyword_id_fkey FOREIGN KEY (keyword_id) REFERENCES public.tracked_keywords(id) ON DELETE CASCADE;

--
-- Name: operation_log operation_log_op_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.operation_log
    ADD CONSTRAINT operation_log_op_id_fkey FOREIGN KEY (op_id) REFERENCES public.operation_queue(id) ON DELETE CASCADE;

--
-- Name: persona_memory persona_memory_persona_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.persona_memory
    ADD CONSTRAINT persona_memory_persona_id_fkey FOREIGN KEY (persona_id) REFERENCES public.persona_profiles(id) ON DELETE CASCADE;

--
-- Name: persona_peers persona_peers_persona_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.persona_peers
    ADD CONSTRAINT persona_peers_persona_id_fkey FOREIGN KEY (persona_id) REFERENCES public.persona_profiles(id) ON DELETE CASCADE;

--
-- Name: phone_owner_links phone_owner_links_owner_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.phone_owner_links
    ADD CONSTRAINT phone_owner_links_owner_id_fkey FOREIGN KEY (owner_id) REFERENCES public.platform_users(user_id) ON DELETE CASCADE;

--
-- Name: platform_referral_codes platform_referral_codes_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_referral_codes
    ADD CONSTRAINT platform_referral_codes_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.platform_users(user_id);

--
-- Name: platform_referrals platform_referrals_referred_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_referrals
    ADD CONSTRAINT platform_referrals_referred_id_fkey FOREIGN KEY (referred_id) REFERENCES public.platform_users(user_id);

--
-- Name: platform_referrals platform_referrals_referrer_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_referrals
    ADD CONSTRAINT platform_referrals_referrer_id_fkey FOREIGN KEY (referrer_id) REFERENCES public.platform_users(user_id);

--
-- Name: platform_users platform_users_referrer_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.platform_users
    ADD CONSTRAINT platform_users_referrer_id_fkey FOREIGN KEY (referrer_id) REFERENCES public.platform_users(user_id) ON DELETE SET NULL;

--
-- Name: private_factory_lease_wait private_factory_lease_wait_op_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.private_factory_lease_wait
    ADD CONSTRAINT private_factory_lease_wait_op_id_fkey FOREIGN KEY (op_id) REFERENCES public.operation_queue(id) ON DELETE CASCADE;

--
-- Name: project_create_receipts project_create_receipts_node_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_create_receipts
    ADD CONSTRAINT project_create_receipts_node_id_fkey FOREIGN KEY (node_id) REFERENCES public.network_nodes(id) ON DELETE CASCADE;

--
-- Name: project_create_receipts project_create_receipts_op_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_create_receipts
    ADD CONSTRAINT project_create_receipts_op_id_fkey FOREIGN KEY (op_id) REFERENCES public.operation_queue(id) ON DELETE CASCADE;

--
-- Name: ranking_alerts ranking_alerts_keyword_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ranking_alerts
    ADD CONSTRAINT ranking_alerts_keyword_id_fkey FOREIGN KEY (keyword_id) REFERENCES public.tracked_keywords(id) ON DELETE CASCADE;

--
-- Name: referral_rewards referral_rewards_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.referral_rewards
    ADD CONSTRAINT referral_rewards_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.platform_users(user_id);

--
-- Name: referrals referrals_deep_link_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.referrals
    ADD CONSTRAINT referrals_deep_link_id_fkey FOREIGN KEY (deep_link_id) REFERENCES public.bot_deep_links(id) ON DELETE SET NULL;

--
-- Name: relay_messages relay_messages_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relay_messages
    ADD CONSTRAINT relay_messages_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.relay_sessions(id) ON DELETE CASCADE;

--
-- Name: relay_sessions relay_sessions_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relay_sessions
    ADD CONSTRAINT relay_sessions_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE CASCADE;

--
-- Name: resource_activity_log resource_activity_log_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.resource_activity_log
    ADD CONSTRAINT resource_activity_log_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.resource_activity_sessions(id) ON DELETE CASCADE;

--
-- Name: restriction_cleanup_receipts restriction_cleanup_receipts_operation_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.restriction_cleanup_receipts
    ADD CONSTRAINT restriction_cleanup_receipts_operation_id_fkey FOREIGN KEY (operation_id) REFERENCES public.operation_queue(id) ON DELETE CASCADE;

--
-- Name: restriction_events restriction_events_account_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.restriction_events
    ADD CONSTRAINT restriction_events_account_id_fkey FOREIGN KEY (account_id) REFERENCES public.tg_accounts(id) ON DELETE SET NULL;

--
-- Name: restriction_events restriction_events_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.restriction_events
    ADD CONSTRAINT restriction_events_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE SET NULL;

--
-- Name: rl_draft_versions rl_draft_versions_draft_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rl_draft_versions
    ADD CONSTRAINT rl_draft_versions_draft_id_fkey FOREIGN KEY (draft_id) REFERENCES public.rl_drafts(id) ON DELETE CASCADE;

--
-- Name: rl_drafts rl_drafts_ref_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rl_drafts
    ADD CONSTRAINT rl_drafts_ref_fkey FOREIGN KEY (ref) REFERENCES public.farm_resources(id) ON DELETE CASCADE;

--
-- Name: routing_rules routing_rules_source_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.routing_rules
    ADD CONSTRAINT routing_rules_source_bot_id_fkey FOREIGN KEY (source_bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE CASCADE;

--
-- Name: routing_rules routing_rules_target_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.routing_rules
    ADD CONSTRAINT routing_rules_target_bot_id_fkey FOREIGN KEY (target_bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE CASCADE;

--
-- Name: sales_gift_claims sales_gift_claims_order_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_gift_claims
    ADD CONSTRAINT sales_gift_claims_order_id_fkey FOREIGN KEY (order_id) REFERENCES public.bot_sales_orders(id) ON DELETE CASCADE;

--
-- Name: sales_group_cards sales_group_cards_group_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_group_cards
    ADD CONSTRAINT sales_group_cards_group_id_fkey FOREIGN KEY (group_id) REFERENCES public.sales_groups(id) ON DELETE CASCADE;

--
-- Name: sales_group_members sales_group_members_group_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_group_members
    ADD CONSTRAINT sales_group_members_group_id_fkey FOREIGN KEY (group_id) REFERENCES public.sales_groups(id) ON DELETE CASCADE;

--
-- Name: sales_groups sales_groups_persona_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_groups
    ADD CONSTRAINT sales_groups_persona_id_fkey FOREIGN KEY (persona_id) REFERENCES public.bot_sales_personas(id) ON DELETE CASCADE;

--
-- Name: sales_product_cards sales_product_cards_product_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_product_cards
    ADD CONSTRAINT sales_product_cards_product_id_fkey FOREIGN KEY (product_id) REFERENCES public.bot_sales_products(id) ON DELETE CASCADE;

--
-- Name: sales_shops sales_shops_persona_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_shops
    ADD CONSTRAINT sales_shops_persona_id_fkey FOREIGN KEY (persona_id) REFERENCES public.bot_sales_personas(id) ON DELETE CASCADE;

--
-- Name: sales_wallet_moves sales_wallet_moves_order_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sales_wallet_moves
    ADD CONSTRAINT sales_wallet_moves_order_id_fkey FOREIGN KEY (order_id) REFERENCES public.bot_sales_orders(id) ON DELETE CASCADE;

--
-- Name: scheduled_broadcasts scheduled_broadcasts_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scheduled_broadcasts
    ADD CONSTRAINT scheduled_broadcasts_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE CASCADE;

--
-- Name: search_alert_cooldown search_alert_cooldown_keyword_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_alert_cooldown
    ADD CONSTRAINT search_alert_cooldown_keyword_id_fkey FOREIGN KEY (keyword_id) REFERENCES public.tracked_keywords(id) ON DELETE CASCADE;

--
-- Name: search_change_events search_change_events_keyword_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_change_events
    ADD CONSTRAINT search_change_events_keyword_id_fkey FOREIGN KEY (keyword_id) REFERENCES public.tracked_keywords(id) ON DELETE CASCADE;

--
-- Name: search_observations search_observations_snapshot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_observations
    ADD CONSTRAINT search_observations_snapshot_id_fkey FOREIGN KEY (snapshot_id) REFERENCES public.search_snapshots(snapshot_id) ON DELETE CASCADE;

--
-- Name: search_rankings search_rankings_keyword_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_rankings
    ADD CONSTRAINT search_rankings_keyword_id_fkey FOREIGN KEY (keyword_id) REFERENCES public.tracked_keywords(id) ON DELETE CASCADE;

--
-- Name: search_snapshots search_snapshots_account_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_snapshots
    ADD CONSTRAINT search_snapshots_account_id_fkey FOREIGN KEY (account_id) REFERENCES public.tg_accounts(id) ON DELETE CASCADE;

--
-- Name: search_snapshots search_snapshots_keyword_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_snapshots
    ADD CONSTRAINT search_snapshots_keyword_id_fkey FOREIGN KEY (keyword_id) REFERENCES public.tracked_keywords(id) ON DELETE CASCADE;

--
-- Name: secret_answers secret_answers_round_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.secret_answers
    ADD CONSTRAINT secret_answers_round_id_fkey FOREIGN KEY (round_id) REFERENCES public.secret_rounds(id) ON DELETE CASCADE;

--
-- Name: secret_cards secret_cards_round_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.secret_cards
    ADD CONSTRAINT secret_cards_round_id_fkey FOREIGN KEY (round_id) REFERENCES public.secret_rounds(id) ON DELETE CASCADE;

--
-- Name: secret_matches secret_matches_round_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.secret_matches
    ADD CONSTRAINT secret_matches_round_id_fkey FOREIGN KEY (round_id) REFERENCES public.secret_rounds(id) ON DELETE CASCADE;

--
-- Name: self_promo_launches self_promo_launches_campaign_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.self_promo_launches
    ADD CONSTRAINT self_promo_launches_campaign_id_fkey FOREIGN KEY (campaign_id) REFERENCES public.self_promo_campaigns(id) ON DELETE CASCADE;

--
-- Name: self_promo_runs self_promo_runs_template_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.self_promo_runs
    ADD CONSTRAINT self_promo_runs_template_id_fkey FOREIGN KEY (template_id) REFERENCES public.self_promo_templates(id) ON DELETE SET NULL;

--
-- Name: self_promo_sends self_promo_sends_campaign_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.self_promo_sends
    ADD CONSTRAINT self_promo_sends_campaign_id_fkey FOREIGN KEY (campaign_id) REFERENCES public.self_promo_campaigns(id) ON DELETE CASCADE;

--
-- Name: sp_branches sp_branches_head_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sp_branches
    ADD CONSTRAINT sp_branches_head_id_fkey FOREIGN KEY (head_id) REFERENCES public.sp_versions(id) ON DELETE CASCADE;

--
-- Name: sp_branches sp_branches_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sp_branches
    ADD CONSTRAINT sp_branches_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.sp_projects(id) ON DELETE CASCADE;

--
-- Name: sp_fact_log sp_fact_log_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sp_fact_log
    ADD CONSTRAINT sp_fact_log_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.sp_projects(id) ON DELETE CASCADE;

--
-- Name: sp_facts sp_facts_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sp_facts
    ADD CONSTRAINT sp_facts_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.sp_projects(id) ON DELETE CASCADE;

--
-- Name: sp_projects sp_projects_community_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sp_projects
    ADD CONSTRAINT sp_projects_community_id_fkey FOREIGN KEY (community_id) REFERENCES public.cb_communities(id) ON DELETE SET NULL;

--
-- Name: sp_rejections sp_rejections_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sp_rejections
    ADD CONSTRAINT sp_rejections_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.sp_projects(id) ON DELETE CASCADE;

--
-- Name: sp_versions sp_versions_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sp_versions
    ADD CONSTRAINT sp_versions_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.sp_projects(id) ON DELETE CASCADE;

--
-- Name: stars_events stars_events_experiment_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.stars_events
    ADD CONSTRAINT stars_events_experiment_id_fkey FOREIGN KEY (experiment_id) REFERENCES public.stars_experiments(id) ON DELETE CASCADE;

--
-- Name: tg_accounts tg_accounts_added_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_accounts
    ADD CONSTRAINT tg_accounts_added_by_fkey FOREIGN KEY (added_by) REFERENCES public.platform_users(user_id) ON DELETE SET NULL;

--
-- Name: tg_accounts tg_accounts_proxy_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_accounts
    ADD CONSTRAINT tg_accounts_proxy_id_fkey FOREIGN KEY (proxy_id) REFERENCES public.user_proxies(id) ON DELETE SET NULL;

--
-- Name: tg_cloud_chunk_locs tg_cloud_chunk_locs_chunk_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_cloud_chunk_locs
    ADD CONSTRAINT tg_cloud_chunk_locs_chunk_id_fkey FOREIGN KEY (chunk_id) REFERENCES public.tg_cloud_chunks(id) ON DELETE CASCADE;

--
-- Name: tg_cloud_chunks tg_cloud_chunks_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tg_cloud_chunks
    ADD CONSTRAINT tg_cloud_chunks_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.tg_cloud_files(id) ON DELETE CASCADE;

--
-- Name: user_activity user_activity_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_activity
    ADD CONSTRAINT user_activity_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE CASCADE;

--
-- Name: user_tags user_tags_bot_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_tags
    ADD CONSTRAINT user_tags_bot_id_fkey FOREIGN KEY (bot_id) REFERENCES public.managed_bots(bot_id) ON DELETE CASCADE;

--
-- Name: va_admin_drafts va_admin_drafts_media_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.va_admin_drafts
    ADD CONSTRAINT va_admin_drafts_media_id_fkey FOREIGN KEY (media_id) REFERENCES public.va_media(id);

--
-- Name: vault_intent_hits vault_intent_hits_rule_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.vault_intent_hits
    ADD CONSTRAINT vault_intent_hits_rule_id_fkey FOREIGN KEY (rule_id) REFERENCES public.vault_intent_rules(id) ON DELETE CASCADE;

--
-- Name: warmup_session_log warmup_session_log_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.warmup_session_log
    ADD CONSTRAINT warmup_session_log_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.warmup_sessions(id) ON DELETE CASCADE;

--
-- Name: webhook_deliveries webhook_deliveries_endpoint_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.webhook_deliveries
    ADD CONSTRAINT webhook_deliveries_endpoint_id_fkey FOREIGN KEY (endpoint_id) REFERENCES public.webhook_endpoints(id) ON DELETE CASCADE;

--
-- Name: webhook_deliveries webhook_deliveries_event_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.webhook_deliveries
    ADD CONSTRAINT webhook_deliveries_event_id_fkey FOREIGN KEY (event_id) REFERENCES public.integration_events(id) ON DELETE CASCADE;

--
-- Name: workflow_runs workflow_runs_workflow_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workflow_runs
    ADD CONSTRAINT workflow_runs_workflow_id_fkey FOREIGN KEY (workflow_id) REFERENCES public.workflow_definitions(id) ON DELETE SET NULL;

--
-- Name: workspace_create_receipts workspace_create_receipts_owner_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workspace_create_receipts
    ADD CONSTRAINT workspace_create_receipts_owner_id_fkey FOREIGN KEY (owner_id) REFERENCES public.platform_users(user_id) ON DELETE CASCADE;

--
-- Name: workspace_create_receipts workspace_create_receipts_workspace_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workspace_create_receipts
    ADD CONSTRAINT workspace_create_receipts_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES public.workspaces(id) ON DELETE SET NULL;

--
-- Name: workspace_invites workspace_invites_workspace_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workspace_invites
    ADD CONSTRAINT workspace_invites_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES public.workspaces(id) ON DELETE CASCADE;

--
-- Name: workspace_members workspace_members_invited_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workspace_members
    ADD CONSTRAINT workspace_members_invited_by_fkey FOREIGN KEY (invited_by) REFERENCES public.platform_users(user_id);

--
-- Name: workspace_members workspace_members_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workspace_members
    ADD CONSTRAINT workspace_members_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.platform_users(user_id) ON DELETE CASCADE;

--
-- Name: workspace_members workspace_members_workspace_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workspace_members
    ADD CONSTRAINT workspace_members_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES public.workspaces(id) ON DELETE CASCADE;

--
-- Name: workspaces workspaces_owner_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workspaces
    ADD CONSTRAINT workspaces_owner_id_fkey FOREIGN KEY (owner_id) REFERENCES public.platform_users(user_id) ON DELETE CASCADE;

--
-- PostgreSQL database dump complete
--
