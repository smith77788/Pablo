from typing import Optional
import sys
import dataclasses


def _build_fallback_callback_data():
    class _FallbackCallbackData:
        def __init_subclass__(cls, prefix: str = "", **kwargs):
            super().__init_subclass__(**kwargs)
            cls._prefix = prefix
            if not dataclasses.is_dataclass(cls):
                dataclasses.dataclass(cls)

        def pack(self, **kwargs) -> str:
            fields = dataclasses.fields(type(self))
            parts = [type(self)._prefix]
            for f in fields:
                val = getattr(self, f.name)
                if val is not None:
                    parts.append(str(val))
            return ":".join(parts)

        @classmethod
        def unpack(cls, data: str):
            parts = data.split(":")
            kwargs = {}
            fields = dataclasses.fields(cls)
            for i, f in enumerate(fields):
                if i + 1 < len(parts):
                    val = parts[i + 1]
                    if f.type is int:
                        val = int(val)
                    kwargs[f.name] = val
            return cls(**kwargs)

        @classmethod
        def filter(cls, *args, **kwargs):
            return lambda c: True

    return _FallbackCallbackData


try:
    from aiogram.filters.callback_data import CallbackData as _AiogramCb

    class _TestSubclass(_AiogramCb, prefix="__compat_test"):
        _test_field: str = ""

    CallbackData = _AiogramCb
except (TypeError, ModuleNotFoundError):
    CallbackData = _build_fallback_callback_data()


class BotCb(CallbackData, prefix="bot"):
    action: str
    bot_id: int = 0
    page: int = 0


class EditCb(CallbackData, prefix="edit"):
    action: str
    bot_id: int


class AudCb(CallbackData, prefix="aud"):
    action: str
    bot_id: int
    target_id: int = 0


class WebhookCb(CallbackData, prefix="wh"):
    action: str
    bot_id: int


class BroadcastCb(CallbackData, prefix="bc"):
    action: str
    bot_id: int
    broadcast_id: int = 0
    lang: Optional[str] = None


class BulkCb(CallbackData, prefix="bulk"):
    action: str


class CommandsCb(CallbackData, prefix="cmd"):
    action: str
    bot_id: int


class TemplateCb(CallbackData, prefix="tpl"):
    action: str
    bot_id: int = 0
    template_id: int = 0


class ScheduleCb(CallbackData, prefix="sch"):
    action: str
    bot_id: int
    schedule_id: int = 0


class MultigeoCb(CallbackData, prefix="mg"):
    action: str
    bot_id: int
    lang: Optional[str] = None


class AutoReplyCb(CallbackData, prefix="ar"):
    action: str
    bot_id: int
    reply_id: int = 0
    target_bot_id: int = 0


class RelayCb(CallbackData, prefix="rl"):
    action: str
    bot_id: int
    session_id: int = 0
    template_id: int = 0


class FunnelCb(CallbackData, prefix="fn"):
    action: str
    bot_id: int = 0
    funnel_id: int = 0
    step: int = 0
    target_bot_id: int = 0


class StatsCb(CallbackData, prefix="st"):
    action: str
    bot_id: int


class NoteCb(CallbackData, prefix="note"):
    action: str
    bot_id: int


class SnoozeCb(CallbackData, prefix="snz"):
    """Заглушить подсказку организма из самого уведомления.

    action: mute — на период `code` (см. brain.SNOOZE_PRESETS); off — навсегда.
    sid — id подсказки (vault_off, bans, gov_red …).
    """
    action: str
    sid: str
    code: str = ""


class VaultCb(CallbackData, prefix="vlt"):
    """Хранилище в боте: список диалогов и карточка диалога.

    a: list | open | msgs | reply | done | buy | pin | arch | mute | cancel | how
    c — chat_id диалога (0 для списка); f — папка списка; p — страница.
    """
    a: str
    c: int = 0
    f: str = "all"
    p: int = 0


class SwarmCb(CallbackData, prefix="sw"):
    action: str
    bot_id: int = 0


class CrmCb(CallbackData, prefix="crm"):
    action: str
    bot_id: int = 0
    user_id: int = 0
    tag: Optional[str] = None
    deal_id: int = 0


class AutoCb(CallbackData, prefix="au"):
    action: str
    bot_id: int = 0
    rule_id: int = 0


class ExperimentCb(CallbackData, prefix="exp"):
    action: str
    bot_id: int = 0
    exp_id: int = 0
    variant_id: int = 0


class DeepLinkCb(CallbackData, prefix="dl"):
    action: str
    bot_id: int = 0
    link_id: int = 0


class EngageCb(CallbackData, prefix="eng"):
    action: str
    bot_id: int = 0


class SeoCb(CallbackData, prefix="seo"):
    action: str
    bot_id: int = 0
    chan_id: int = 0  # channel/group ID from managed_channels
    acc_id: int = 0  # account to use for Telethon edits
    etype: Optional[str] = None  # 'bot' | 'channel' | 'group'


class NetworkCb(CallbackData, prefix="net"):
    action: str
    bot_id: int = 0
    page: int = 0


class ClusterCb(CallbackData, prefix="cl"):
    action: str
    cluster: Optional[str] = None
    bot_id: int = 0


class SubCb(CallbackData, prefix="sub"):
    action: str
    plan: Optional[str] = None
    months: int = 1
    currency: Optional[str] = None
    # Тариф по объёму флота (services/tiers.py): start / pro / business.
    tier: Optional[str] = None


class AiCb(CallbackData, prefix="ai"):
    action: str
    bot_id: int = 0
    memory_id: int = 0


class NetBcCb(CallbackData, prefix="nbc"):
    action: str
    bot_id: int = 0
    segment: str = "all"
    lang: Optional[str] = None
    cluster_name: Optional[str] = None


class AccCb(CallbackData, prefix="acc"):
    action: str
    acc_id: int = 0
    chat_id: int = 0
    page: int = 0


class RankCb(CallbackData, prefix="rank"):
    action: str
    bot_id: int = 0
    keyword_id: int = 0


class ChanCb(CallbackData, prefix="chan"):
    action: str
    acc_id: int = 0
    channel_id: int = 0
    page: int = 0


class ContactInvCb(CallbackData, prefix="cinv"):
    action: str
    acc_id: int = 0
    channel_id: int = 0
    page: int = 0


class RefCb(CallbackData, prefix="ref"):
    action: str  # "menu", "leaderboard"


class BmCb(CallbackData, prefix="bm"):
    action: str
    sub: Optional[str] = None
    page: int = 0
    op_id: int = 0


# Navigation-only origin for the notification screens; legacy page=0 is Home.
NOTIFY_SETTINGS_ORIGIN = 1


class CapCb(CallbackData, prefix="cap"):
    """Кнопка «остальное не поместилось» в срезанном списке выбора.

    Одна на все экраны: обработчик в bot/handlers/picker_cap_notice.py просто
    объясняет, сколько скрыто и где смотреть полный список. Нажатие ничего не
    меняет — это подпись, которой в клавиатуре больше негде стоять.
    """

    total: int = 0
    shown: int = 0
    what: str = "acc"


class AssetTplCb(CallbackData, prefix="atpl"):
    action: str
    tpl_id: int = 0
    asset_type: Optional[str] = None


class GroupFCb(CallbackData, prefix="grpf"):
    action: str
    acc_id: int = 0
    group_id: int = 0
    page: int = 0


class MassOpCb(CallbackData, prefix="mop"):
    action: str
    op_type: Optional[str] = None
    op_id: int = 0
    page: int = 0


class BotFactCb(CallbackData, prefix="btf"):
    action: str
    bot_id: int = 0
    page: int = 0


class ChanFactCb(CallbackData, prefix="chanf"):
    action: str
    acc_id: int = 0
    channel_id: int = 0
    page: int = 0


class MassPubCb(CallbackData, prefix="mpub"):
    action: str
    target_type: Optional[str] = None
    target_id: int = 0
    page: int = 0


class CompCb(CallbackData, prefix="comp"):
    action: str
    comp_id: int = 0
    page: int = 0


class VisCb(CallbackData, prefix="vis"):
    action: str
    bot_id: int = 0
    kw_id: int = 0
    page: int = 0


class HealthCb(CallbackData, prefix="hlth"):
    action: str
    acc_id: int = 0
    page: int = 0


class ProxyCb(CallbackData, prefix="prx"):
    action: str
    proxy_id: int = 0
    page: int = 0


class ClustMCb(CallbackData, prefix="clm"):
    action: str
    cluster_name: Optional[str] = None
    bot_id: int = 0
    page: int = 0


class GeoPresenceCb(CallbackData, prefix="gp"):
    action: str
    plan_id: int = 0
    page: int = 0
    item: Optional[str] = None


class TplBotApplyCb(CallbackData, prefix="tba"):
    tpl_id: int = 0  # 0 = preset, >0 = user template id
    bot_id: int = 0  # target managed bot
    preset_key: Optional[str] = None  # 'asset_type__preset_id' for library presets


class LibCb(CallbackData, prefix="lib"):
    action: str
    asset_type: Optional[str] = None
    preset_key: Optional[str] = (
        None  # 'channel__news_channel'  (__ avoids aiogram3 separator clash)
    )
    page: int = 0


class ParserCb(CallbackData, prefix="prs"):
    action: str
    run_id: int = 0
    source_id: int = 0
    page: int = 0


class KwCb(CallbackData, prefix="kw"):
    action: str
    watcher_id: int = 0
    account_id: int = 0
    page: int = 0


class WarmupCb(CallbackData, prefix="wu"):
    action: str
    account_id: int = 0
    plan_id: int = 0
    session_id: int = 0
    page: int = 0


class InfraCb(CallbackData, prefix="infra"):
    action: str
    account_id: int = 0
    page: int = 0


class CleanerCb(CallbackData, prefix="cln"):
    action: str
    account_id: int = 0


class DmCb(CallbackData, prefix="dm"):
    action: str
    campaign_id: int = 0
    page: int = 0


class GiftTransferCb(CallbackData, prefix="gt"):
    action: str
    id: Optional[str] = None
    page: int = 0


class StrikeCb(CallbackData, prefix="strk"):
    action: str
    page: int = 0


class HostCb(CallbackData, prefix="host"):
    # action: menu|buy|request|grant|check_pay|market|my|new|rent|toggle|approve|reject|end|cancel|setprice|kind
    action: str
    oid: int = 0    # offering_id
    rid: int = 0    # rental_id
    page: int = 0
    val: str = ""   # вспомогательное (kind при выборе типа предложения; uid в grant)


class ScenCb(CallbackData, prefix="scen"):
    action: str  # "list", "retry", "pause", "resume"
    wf_id: Optional[int] = None


class TaskCb(CallbackData, prefix="tsk"):
    action: str  # "list", "cancel", "cancel_all"
    task_id: Optional[str] = None


class TopoCb(CallbackData, prefix="topo"):
    action: str  # "menu", "overview", "acc_view", "chan_view"
    acc_id: int = 0
    chan_id: int = 0
    page: int = 0


class PackCb(CallbackData, prefix="ppk"):
    action: str  # "menu","create","view","seed","promote","mirror","delete","confirm_delete"
    pack_id: int = 0
    page: int = 0


class BotAdminCb(CallbackData, prefix="badm"):
    action: str  # "panel","edit_reply","list_replies","stats","sync_mirrors"
    bot_id: int = 0
    reply_id: int = 0


class ApprovalCb(CallbackData, prefix="appr"):
    action: str  # "confirm", "cancel"
    op_id: int = 0


class WorkspaceCb(CallbackData, prefix="ws"):
    action: str  # menu, create, view, invite, join, members, leave, leave_yes, delete_yes
    ws_id: int = 0
    page: int = 0


class VaCb(CallbackData, prefix="va"):
    """Виртуальный администратор канала: решение по черновику поста."""
    action: str  # pub, regen, skip, why
    id: int = 0  # va_admin_drafts.id
    r: str = ""  # why: код причины отказа (channel_admin.REJECT_REASONS)


class RadarCb(CallbackData, prefix="tbr"):
    """Telegram Behavior Radar: решение админа по черновику сводки
    (services/telegram_radar)."""
    action: str  # pub, regen, rej, draft
    id: int = 0  # telegram_radar_posts.id


class CheckupCb(CallbackData, prefix="ckp"):
    """Разбор канала по @имени (services/channel_checkup.py)."""
    action: str  # ask — спросить имя канала; admin — «веди канал сам» по разбору;
    # lead — вести канал, куда добавили бота; scan — разбор этого канала
    id: int = 0  # channel_checkups.id; у lead и scan — id канала


class QuickPostCb(CallbackData, prefix="qp"):
    action: str  # start, cancel, toggle, page, sel_all, desel_all, chans_done,
    # back_to_text, back_to_chans, back_to_timing, timing, publish, save_template
    val: int = 0  # channel_id for toggle; delay_s for timing
    page: int = 0


class ErrorReportCb(CallbackData, prefix="err"):
    action: str  # "start", "cancel"
    report_id: int = 0


class EcoCb(CallbackData, prefix="eco"):
    action: str
    eco_id: int = 0
    page: int = 0


class EcoPickCb(CallbackData, prefix="ecopick"):
    """Select ecosystem object for attach/detach actions."""

    action: str  # "list" | "add"
    object_type: str  # "channel" | "group" | "bot" | "account"
    object_id: int = 0
    eco_id: int = 0


class ResourceActCb(CallbackData, prefix="ract"):
    """Resource Activity Engine callback payload."""

    action: str
    session_id: int = 0
    account_id: int = 0
    page: int = 0


class IntentCb(CallbackData, prefix="intent"):
    """Intent Engine callback payload."""

    action: str  # menu | new | preset | plan | strategy | confirm | manual | history | detail | cancel
    intent_id: int = 0
    value: Optional[str] = None  # intent_type for preset, strategy name for strategy


class InfraHCCb(CallbackData, prefix="ihc"):
    """EPOCH VI: Infrastructure Health Center."""

    action: str  # menu | anomalies | recoveries | run_recovery | health_trend | copilot | resolve_anomaly | mute_anomaly | unmute_anomaly | back
    item_id: int = 0  # anomaly_id, recovery_id, alert_id
    page: int = 0


class RegCb(CallbackData, prefix="rc"):
    """Registration / creation date checker + full entity analyzer."""

    action: str  # menu | start | exact | history | cancel | analyze | refresh | page | export | follow_toggle
    entity_id: int = 0
    entity_type: Optional[str] = None  # user | bot | channel | supergroup | group
    page: int = 0          # history page OR analyzer tab (0=overview,1=stats,2=content,3=network,4=seo,5=admins)


class BotCustomizeCb(CallbackData, prefix="btcz"):
    action: str  # "apply"
    bot_id: int = 0


class PromoCb(CallbackData, prefix="promo"):
    """Bot Promotion Platform — orders, warehouse, panels, logs."""

    action: str  # menu|orders|new_order|order_detail|order_cancel|order_delete
                 # warehouse|bot_detail|bot_delete|bot_add
                 # panels|panel_add|panel_detail|panel_delete|panel_check
                 # topcheck|logs|logs_filter|back
    item_id: int = 0   # order_id | bot_id | panel_id
    page: int = 0
    value: Optional[str] = None  # status filter, log level


class SelfPromoCb(CallbackData, prefix="sp"):
    """Self-promotion system — BotMother рекламирует себя через каналы и DM."""

    action: str  # menu|list|view|add_ask|add_style|add_skip_cta|add_skip_url
                 # del_confirm|del_do
                 # launch_channel|run_confirm|run_now
                 # share_link|history
    item_id: int = 0   # template_id | run_id
    page: int = 0
    style: str = ""    # 'direct' | 'native'


class GhostCb(CallbackData, prefix="ghst"):
    """Ghost Engine — autonomous background presence for TG accounts."""

    action: str        # menu|add|pick_acc|view|toggle|personality|set_p|hours|set_hours|cap|set_cap|logs|del|del_confirm
    profile_id: int = 0
    account_id: int = 0
    page: int = 0
    extra: str = ""    # personality slug or hours/cap value


class ContentMeshCb(CallbackData, prefix="cmesh"):
    """Content Mesh — automated content distribution network."""

    action: str        # menu|create|view|toggle|set_source|pick_account|targets|add_target|del_target|settings|logs|del|del_confirm
    mesh_id: int = 0
    page: int = 0
    extra: str = ""    # account_id (str) or target_id (str)


class CloneAdaptCb(CallbackData, prefix="cla"):
    """Clone & Adapt — clone bot profiles to multiple target bots."""

    action: str        # menu|start|source|toggle_field|suffix_ask|no_suffix|toggle_target|targets_all|targets_none|targets_page|preview|run
    bot_id: int = 0    # source bot id
    page: int = 0
    extra: str = ""    # field name or target bot id (str)


class AutoFunnelCb(CallbackData, prefix="afn"):
    """Auto-Funnel — automated message sequences for bot audience segments."""

    action: str        # menu|create|view|toggle|steps|add_step|del_step|step_no_btn|launch|launch_confirm|stats|del|del_confirm|pick_bot|pick_segment
    funnel_id: int = 0
    page: int = 0
    extra: str = ""    # bot_id or segment or step_id


class PhysicsCb(CallbackData, prefix="phys"):
    """Physics Engine — account risk scores and safety envelopes."""

    action: str         # menu|detail
    account_id: int = 0
    page: int = 0


class GraphCb(CallbackData, prefix="grph"):
    """Social Graph Engine — audience overlap and channel relationship map."""

    action: str         # menu|overlaps|my_nodes
    page: int = 0


class ApiHubCb(CallbackData, prefix="apih"):
    """Compute API Hub — per-user API key management."""

    action: str         # menu|create|revoke|revoke_confirm|docs
    item_id: int = 0


class ComplianceCb(CallbackData, prefix="cmpl"):
    """Compliance Engine — cryptographic audit trail."""

    action: str         # menu|history|export
    page: int = 0


class NarrCb(CallbackData, prefix="narr"):
    """Narrative Engine — координированные кросс-сетевые кампании для создания трендов."""

    action: str          # menu|create|detail|preview|pause|resume|cancel|confirm_cancel|channel_toggle|type_pick|spread_pick|launch
    campaign_id: int = 0


class ShieldCb(CallbackData, prefix="sh"):
    """Account Shield — proactive ban prediction and auto-cooling."""

    action: str         # menu|top10|settings|history|toggle_ap|toggle_na
    account_id: int = 0


class StarsCb(CallbackData, prefix="strs"):
    """Stars Yield Optimizer — A/B тестирование монетизации через Telegram Stars."""

    action: str         # menu|dashboard|list_experiments|detail|create_start|create_pick_bot
                        # create_ctype_*|evaluate|pause|resume|delete_confirm|delete_do|recommendations
    experiment_id: int = 0
    bot_id: int = 0


class AdIntelCb(CallbackData, prefix="adi"):
    """Ad Intelligence — разведка рекламного рынка Telegram."""

    action: str         # menu|add_channel|top_channels|recommendations|advertisers|market_report
    placement_id: int = 0
    page: int = 0


class PersonaCb(CallbackData, prefix="prsa"):
    """Persona Ecosystem — AI personas with persistent memory."""

    action: str   # menu|create|view|edit|delete|delete_confirm
    persona_id: int = 0
    page: int = 0


class MemCb(CallbackData, prefix="mem"):
    """Semantic Memory CRM — per-user per-bot conversational memory."""

    action: str         # menu|search|stats|settings|toggle_enabled|toggle_extract|set_days|view_user
    bot_id: int = 0
    user_id: int = 0


class DnaCb(CallbackData, prefix="dna"):
    """Audience DNA — deep behavioral profiling."""

    action: str         # menu|report|recs|compute|history
    bot_id: int = 0


class NodesCb(CallbackData, prefix="nd"):
    """BotMother Nodes — Telegram Forum Workspace management."""

    action: str          # menu|add|view|threads|provision|broadcast|bulk_close|remove|thread_close|enable_forum
    node_id: int = 0
    thread_id: int = 0
    entity_type: str = ""


class BoostCb(CallbackData, prefix="bst"):
    """Накрутка — просмотры, реакции, сторис, подписчики/участники, старты в ботах."""

    action: str          # menu|views|reactions|stories|subscribers|bot_starts|premium|confirm
    sub: str = ""        # views|reactions|stories|subscribers|bot_starts (for confirm)
                          # subs_yes|subs_no|bot_yes|bot_no (for premium)


class InviterCb(CallbackData, prefix="inv"):
    """Инвайтер — массовое добавление пользователей в группу."""

    action: str          # menu|start|src_parser|src_crm|src_manual|src_phones|pick_run|pick_crm|confirm
    item: str = ""       # parse_run_id | "all" | "fav" | "t<idx>" (тег CRM по индексу)


class ProfileSetterCb(CallbackData, prefix="pset"):
    """Сеттер профилей — массовое оформление аккаунтов."""

    action: str          # menu|set_name|set_avatar|set_2fa|confirm


class PhoneCheckerCb(CallbackData, prefix="phchk"):
    """Чекер номеров телефонов."""

    action: str          # menu|start


class OsintCb(CallbackData, prefix="osint"):
    """Поиск аккаунтов по нику или почте (модуль blackbird)."""

    action: str          # menu|start


class ReporterCb(CallbackData, prefix="rpt"):
    """Репортер — массовые жалобы."""

    action: str          # menu|start_peer|start_msg|reason_*|confirm
    sub: str = ""        # режим: peer|msg


class ContentClonerCb(CallbackData, prefix="ccl"):
    """Контент-клонер — копирование сообщений из канала в каналы."""

    action: str          # menu|set_source|set_targets|add_target|del_target|set_count|mode_*|confirm
    sub: str = ""        # forward|copy (режим клонирования)


class AutoRegCb(CallbackData, prefix="areg"):
    """Авторег — регистрация аккаунтов через SMS API."""

    action: str          # menu|set_service|set_country|pick_country|start|cancel_order|settings|set_key
    sub: str = ""        # service name or country code


class GrowthCb(CallbackData, prefix="gh"):
    """Growth Agent — продвижение в нише через постинг в группах."""

    action: str   # menu|create|history
    op_id: int = 0



class SpinCb(CallbackData, prefix="spin"):
    """Spintax-модуль — авто-генерация и раскрытие spintax-шаблонов."""

    action: str   # menu|new|more|expand|cancel
    idx: int = 0  # индекс шаблона (для «ещё пример»)


class GSearchCb(CallbackData, prefix="gsrch"):
    """Глобальный поиск публичных сущностей Telegram (инлайн)."""

    action: str   # open|cancel


class AiCommentCb(CallbackData, prefix="aic"):
    """AI-комментирование — контекстные LLM-комментарии под постами."""

    action: str   # open|cancel|tone
    tone: str = ""


class ComplianceScanCb(CallbackData, prefix="cscan"):
    """Проверка ресурсов на запрещённую тематику (read-only compliance scan)."""

    action: str   # open|cancel


class ContactsHubCb(CallbackData, prefix="chub"):
    """Contacts Hub — единый реестр контактов (unified_contacts)."""

    action: str   # menu|stats|search|smart_tags|graph|fav
    cid: str = ""  # UUID контакта (для fav-toggle)


class GuardCb(CallbackData, prefix="guard"):
    """Модератор чатов — авто-чистка системных сообщений + модерация."""

    action: str          # menu|how|list|view|toggle|welcome_clear|wset|wpanel|wrights|wpre (пост
    #                      активации) | nrights (заметка о правах) | pset|ppre (пульт в личке) |
    #                      pfine|pcyc|pwel|pwedit|pwdef|pwoff|pstop|pstadd|pstclr|pstclry|plink|
    #                      pwarn|pwrst (экраны пульта, chat_guard_remote)
    chat_id: int = 0     # id охраняемого чата (для view/toggle)
    key: str = ""        # ключ настройки (для toggle)


class JoinCheckCb(CallbackData, prefix="jchk"):
    """Заявитель жмёт «Я не бот» в личке — заявка в chat_id одобряется."""

    chat_id: int = 0


class JoinReqCb(CallbackData, prefix="jreq"):
    """Одобрить/отклонить заявку на вступление из уведомления владельцу."""

    action: str          # a — одобрить, d — отклонить
    bot_id: int = 0      # 0 — главный бот, иначе подключённый (managed_bots)
    chat_id: int = 0
    user_id: int = 0


class LeadCb(CallbackData, prefix="lead"):
    """Быстрые действия по новому пользователю из уведомления о нём.

    action: crm — в CRM; wb/wm — меню «написать» от бота / от менеджера;
    wt — свой текст, ta — новый шаблон (arg = b|m); tpl — показать шаблон,
    tps — отправить его (arg = «b|m-ключ», ключ d<n> встроенный, t<id> свой);
    inv/ib — выбрать ресурс; iv — ресурс выбран (arg = ключ ресурса);
    card — карточка с перепиской; setm — назначить менеджера (arg = id
    аккаунта); pick — человек из сводки, bl — назад к сводке (arg = id
    сводки); stats — аналитика; x — отменить ввод. В arg нельзя «:» —
    это разделитель самого callback_data.
    """

    action: str
    lead: int = 0
    arg: str = ""


class ManagedBotCb(CallbackData, prefix="mbot"):
    """Manager Mode — создание дочерних ботов в один тап (Telegram Managed Bots)."""

    action: str   # menu|new|cancel


class AboutCb(CallbackData, prefix="about"):
    """Экран «Что такое Infragram»: описание проекта для тех, кто спрашивает."""

    action: str          # menu | sec | share
    key: str = ""        # ключ раздела каталога


class ChainCb(CallbackData, prefix="chn"):
    """Связка модулей: следующий шаг по итогу операции (services/op_chain)."""

    action: str      # go — запустить шаг
    op_id: int = 0   # исходная операция
    s: str = ""      # id шага op_chain


class OnbCb(CallbackData, prefix="onb"):
    """Онбординг в боте: выбор цели новичка (services/onboarding.py, GOALS)."""

    action: str      # goal — запомнить цель; change — снова показать выбор
    g: str = ""      # ключ цели


class SalesOrderCb(CallbackData, prefix="sord"):
    """Статус заказа продавца из уведомления (bot/handlers/sales_desk.py)."""

    action: str      # st — сменить статус; inv — счёт файлом
    o: int = 0       # id заказа (bot_sales_orders)
    s: str = ""      # shipping | done | cancelled


class SalesDeskCb(CallbackData, prefix="sdsk"):
    """Пульт продаж у уведомления о заявке бота-продавца (bot/handlers/sales_desk.py)."""

    action: str      # ret — вернуть диалог боту; take — забрать диалог себе;
    #                  to — ответить клиенту из главного бота
    b: int = 0       # bot_id точки; у менеджера на аккаунте — минус id аккаунта
    u: int = 0       # Telegram-id клиента


class TeamCb(CallbackData, prefix="steam"):
    """Команда продаж: приглашения, роли, смены (bot/handlers/sales_team.py)."""

    action: str      # menu | inv | rm | shift
    role: str = ""   # роль приглашения (inv)
    o: int = 0       # владелец команды
    u: int = 0       # человек (rm)
    v: int = 0       # смена: 1 — на смене, 0 — нет (shift)


class KnowledgeCb(CallbackData, prefix="kbc"):
    """Куратор знаний бота-продавца (bot/handlers/sales_knowledge.py)."""

    action: str      # menu | ok | no | next | answer | all | upload | persona
    i: int = 0       # id кандидата, смещение (next) или id менеджера (persona)


class DealMsgCb(CallbackData, prefix="dmsg"):
    """«В сделку» у пересланного сообщения клиента (bot/handlers/deal_from_message.py)."""

    action: str      # add — завести сделку; st — сменить стадию
    b: int = 0       # bot_id, через которого написал клиент
    u: int = 0       # Telegram-id клиента
    s: str = ""      # стадия (для st)


class OwnSessCb(CallbackData, prefix="osess"):
    """Кнопка под тревогой о входе владельца (services/owner_sessions)."""

    action: str
    session_id: int = 0


class AccSecCb(CallbackData, prefix="asec"):
    """Кнопки под тревогой безопасности аккаунта (services/account_alarm).

    action: decline — отменить сброс пароля 2FA; twofa — поставить пароль 2FA;
    close — закрыть чужие сеансы (кроме «это я» и запасного ключа).
    """

    action: str
    account_id: int = 0


class AgentAddrCb(CallbackData, prefix="agad"):
    """Адрес представителя (services/agent_address): создание, управление,
    решения владельца по заявкам. item — id адреса, заявки или номер цели."""

    action: str
    item: int = 0


class KeepOnlineCb(CallbackData, prefix="kon"):
    """«Держать в сети» (services/keep_online, bot/handlers/keep_online).

    action: card — экран аккаунта; tog — переключить режим mode у аккаунта;
    off — выключить у аккаунта; fleet — экран флота; pick — выбрать пул или
    проект (scope); sel — флажки режимов для выбора (mask — выбранные режимы
    битами, gi — номер пула/проекта в списке); apply — применить.
    """

    action: str
    acc_id: int = 0
    mode: str = ""
    scope: str = ""
    gi: int = 0
    mask: int = 0


class SellerCb(CallbackData, prefix="slc"):
    """Проверка продавца пересылкой: ещё раз, публикация своей истории продаж."""

    action: str      # again | pub | unpub | search | unsearch | join | unjoin
    #                  evening | unevening | voice | unvoice


class ErrandCb(CallbackData, prefix="err"):
    """Поручение покупателя: снять поручение, оставить ещё одно."""

    action: str      # drop | again | list
    eid: int = 0
