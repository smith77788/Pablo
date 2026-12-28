"""FSM state definitions for all bot flows.

Each StatesGroup defines a sequence of states for a multi-step
user interaction flow. States are used with aiogram's FSM context.

Usage:
    from bot.states import AddBot, Broadcast

    @router.message(AddBot.waiting_token)
    async def handle_token(message: Message, state: FSMContext) -> None:
        token = message.text
        # ... process token
        await state.clear()
"""

from aiogram.fsm.state import State, StatesGroup


class AddBot(StatesGroup):
    """Flow for adding a new bot by token."""
    waiting_token = State()


class EditProfile(StatesGroup):
    """Flow for editing bot profile (name, description, photo)."""
    waiting_name = State()
    waiting_name_lang = State()
    waiting_localized_name = State()
    waiting_desc = State()
    waiting_desc_lang = State()
    waiting_localized_desc = State()
    waiting_short = State()
    waiting_short_lang = State()
    waiting_localized_short = State()
    waiting_photo = State()


class Broadcast(StatesGroup):
    """Flow for sending broadcast messages."""
    waiting_message = State()
    confirming = State()
    waiting_button_text = State()
    waiting_button_url = State()
    waiting_placeholders = State()



class BulkEdit(StatesGroup):
    waiting_name = State()
    waiting_name_lang = State()
    waiting_localized_name = State()
    waiting_desc = State()
    waiting_desc_lang = State()
    waiting_localized_desc = State()
    waiting_short = State()
    waiting_short_lang = State()
    waiting_localized_short = State()
    waiting_commands = State()
    waiting_commands_lang = State()
    waiting_localized_commands = State()


class SetCommands(StatesGroup):
    waiting_add = State()
    waiting_commands = State()


class MultigeoEdit(StatesGroup):
    waiting_name = State()
    waiting_short = State()
    waiting_desc = State()


class AddTemplate(StatesGroup):
    waiting_name = State()
    waiting_text = State()


class EditTemplate(StatesGroup):
    waiting_name = State()
    waiting_text = State()


class ScheduleBroadcast(StatesGroup):
    waiting_message = State()
    waiting_datetime = State()
    waiting_repeat = State()


class ImportBots(StatesGroup):
    waiting_tokens = State()


class AddAutoReply(StatesGroup):
    choosing_trigger = State()
    waiting_keyword = State()
    waiting_text = State()


class CreateFunnel(StatesGroup):
    waiting_name = State()
    waiting_trigger = State()
    waiting_keyword = State()
    waiting_step_text = State()
    waiting_step_delay = State()


class UpdateToken(StatesGroup):
    waiting_token = State()


class SendToUser(StatesGroup):
    waiting_user_id = State()
    waiting_message = State()


class FunnelBroadcast(StatesGroup):
    waiting_message = State()


class CreateDeepLink(StatesGroup):
    waiting_name = State()
    waiting_param = State()


class ReactivateBroadcast(StatesGroup):
    waiting_message = State()


class NetworkBroadcast(StatesGroup):
    waiting_message = State()
    confirming = State()


class CloneSettings(StatesGroup):
    picking_dest = State()


class SetRoutingWeight(StatesGroup):
    waiting_weight = State()


class AssignCluster(StatesGroup):
    waiting_name = State()


class AiChat(StatesGroup):
    chatting = State()


class NetworkBroadcastV2(StatesGroup):
    choosing_target = State()
    choosing_segment = State()
    choosing_bots = State()
    waiting_message = State()
    confirming = State()


class AddKeyword(StatesGroup):
    waiting_keyword = State()


class CreateChannelFSM(StatesGroup):
    waiting_title = State()
    waiting_about = State()
    confirming = State()


class JoinChannelFSM(StatesGroup):
    waiting_invite = State()


class PostToChannelFSM(StatesGroup):
    waiting_channel_id = State()
    waiting_text = State()


class EditChannelFSM(StatesGroup):
    waiting_value = State()


class InviteUsersFSM(StatesGroup):
    waiting_channel_id = State()
    choosing_accounts = State()
    waiting_usernames = State()
    choosing_count = State()
    waiting_custom_count = State()


class UpdateProfileFSM(StatesGroup):
    waiting_value = State()


class CreateBotFSM(StatesGroup):
    waiting_count = State()
    waiting_name = State()
    waiting_username = State()


class SendReactionFSM(StatesGroup):
    waiting_msg_id = State()
    choosing_emoji = State()


class ReportFSM(StatesGroup):
    waiting_peer = State()
    choosing_reason = State()
    waiting_comment = State()


class BulkReportFSM(StatesGroup):
    waiting_peer = State()  # одиночный target
    waiting_peers_batch = State()  # список targets (batch mode)
    choosing_reason = State()
    selecting_accounts = State()


class BulkCreateFSM(StatesGroup):
    waiting_title = State()
    waiting_about = State()
    choosing_type = State()
    waiting_count = State()
    choosing_name_mode = State()
    confirming = State()


class BulkPostChansFSM(StatesGroup):
    choosing_channels = State()
    waiting_text = State()


class BulkDmFSM(StatesGroup):
    waiting_usernames = State()
    waiting_text = State()


class BulkChanFSM(StatesGroup):
    waiting_value = State()  # ожидаем username-шаблон или текст описания
    waiting_confirm = State()  # preview — ожидаем подтверждение выполнения


class SeoFSM(StatesGroup):
    waiting_feedback = State()  # ждём правки к AI-предложению
    waiting_username = State()  # ждём желаемый username от пользователя
    waiting_edit_value = State()  # ждём ручное значение для поля (title/about/username)


class MyChannelsFSM(StatesGroup):
    choosing_account = State()
    browsing = State()
    posting = State()


class PaymentSettingsFSM(StatesGroup):
    waiting_value = State()


class PromoSettingsFSM(StatesGroup):
    waiting_discount = State()
    waiting_until = State()


class ContactInviteFSM(StatesGroup):
    entering_channel = State()
    choosing_accounts = State()
    confirming = State()


class AssetTemplateFSM(StatesGroup):
    choosing_type = State()
    waiting_name = State()
    waiting_json = State()  # ввод параметров (name, desc, etc.)
    confirming = State()


class CreateGroupFSM(StatesGroup):
    choosing_account = State()
    waiting_title = State()
    waiting_about = State()
    choosing_type = State()  # supergroup or group
    confirming = State()


class AnnounceGroupFSM(StatesGroup):
    choosing_account = State()
    waiting_text = State()
    confirming = State()


class MassPublishFSM(StatesGroup):
    choosing_targets = State()  # выбор каналов/групп
    choosing_selector = State()  # by cluster / by tag / by account / all
    waiting_text = State()  # текст поста
    choosing_timing = State()  # немедленно / с задержкой
    previewing = State()  # предпросмотр перед запуском
    confirming = State()  # финальное подтверждение


class MassPublishFSM2(StatesGroup):
    choosing_target = State()
    waiting_text = State()
    choosing_timing = State()
    previewing = State()
    confirming = State()
    waiting_schedule = State()  # ввод даты/времени отложенного запуска


class BulkBotEditFSM(StatesGroup):
    choosing_field = State()  # name | desc | short_desc | commands
    waiting_value = State()
    previewing = State()
    confirming = State()


class BotTokenImportFSM(StatesGroup):
    waiting_tokens = State()  # bulk token paste
    reviewing = State()  # review import results


class BotCloneSettingsFSM(StatesGroup):
    choosing_source = State()  # source bot
    choosing_targets = State()  # target bots
    choosing_fields = State()  # what to clone
    confirming = State()


class BotValidateFSM(StatesGroup):
    waiting_tokens = State()  # paste tokens to validate


class BotCreateFSM(StatesGroup):
    choosing_account = State()   # pick Telethon account
    waiting_count = State()      # how many bots to create
    waiting_name_tpl = State()   # display name template, e.g. "My Bot"
    waiting_uname_tpl = State()  # username template, e.g. "mybot" (suffix appended)
    confirming = State()


class ChannelFactoryFSM(StatesGroup):
    choosing_account = State()
    waiting_title = State()
    waiting_about = State()
    waiting_username = State()
    choosing_cluster = State()
    choosing_template = State()
    confirming = State()


class BulkChannelCreateFSM(StatesGroup):
    choosing_account = State()
    waiting_count = State()
    waiting_prefix = State()  # prefix for channel names: "Shop 1", "Shop 2"...
    waiting_about = State()
    confirming = State()


class EditChannelBulkFSM(StatesGroup):
    choosing_field = State()  # title | about | username
    choosing_scope = State()  # all_channels | by_account
    waiting_value = State()
    previewing = State()
    confirming = State()


class AddCompetitorFSM(StatesGroup):
    waiting_username = State()
    waiting_label = State()


class AddKeywordFSM(StatesGroup):
    choosing_bot = State()
    waiting_keyword = State()
    waiting_region = State()  # "ua" | "ru" | "en" | "skip"


class KeywordAlertFSM(StatesGroup):
    choosing_threshold = State()  # позиция-порог для алерта


class AddProxyFSM(StatesGroup):
    waiting_url = State()  # socks5://user:pass@host:port
    waiting_label = State()
    waiting_bulk = State()  # one proxy URL per line, optional "|label" suffix


class CreateClusterFSM(StatesGroup):
    waiting_name = State()
    waiting_description = State()


class OpPlannerFSM(StatesGroup):
    waiting_text = State()  # текст для mass_publish
    waiting_links = State()  # список ссылок для bulk_join/bulk_leave
    waiting_datetime = State()  # дата и время запуска


class BulkJoinFSM(StatesGroup):
    waiting_links = State()  # ссылки/юзернеймы каналов (по одному на строку)
    choosing_accounts = State()  # выбор аккаунтов


class BulkLeaveFSM(StatesGroup):
    waiting_channels = State()  # юзернеймы/ID каналов для выхода (по одному на строку)
    choosing_accounts = State()  # выбор аккаунтов


class OpBuilderFSM(StatesGroup):
    choosing_op_type = (
        State()
    )  # тип операции: mass_publish | bulk_join | bulk_leave | bulk_bot_edit
    choosing_targets = State()  # выбор целей (каналы/аккаунты/ссылки)
    entering_params = State()  # ввод дополнительных параметров (текст поста / ссылки)
    confirming = State()  # финальное подтверждение перед записью в operation_queue


class QuickPostFSM(StatesGroup):
    writing_text = State()      # шаг 1: ввод текста поста
    picking_channels = State()  # шаг 2: выбор каналов
    uploading_media = State()   # шаг 3: прикрепить медиа (фото/видео/документ) или пропустить
    picking_timing = State()    # шаг 4: задержка между постами
    confirming = State()        # шаг 5: предпросмотр и подтверждение


class GlobalPresenceFSM(StatesGroup):
    choosing_asset_type = State()
    choosing_structure = State()      # какие тематики создаём в каждом городе
    choosing_levels = State()         # федеральный / региональный / городской
    choosing_avatar = State()         # стиль генерируемых аватаров
    entering_bulk_post = State()      # текст поста для пакетного закрепа
    entering_bulk_admin = State()     # ID пользователя для назначения админом
    choosing_template = State()
    entering_name_pattern = State()
    entering_username_pattern = State()
    choosing_geo = State()
    entering_custom_geo = State()
    choosing_accounts = State()
    previewing = State()
    confirming = State()


class DmCampaignFSM(StatesGroup):
    waiting_name = State()          # название кампании
    waiting_text = State()          # текст с spintax
    choosing_target = State()       # выбор типа аудитории
    choosing_bot = State()          # выбор бота (для bot_users / cohort)
    waiting_import_text = State()   # вставить список @username / user_id


class PresencePackFSM(StatesGroup):
    entering_name = State()
    entering_description = State()
    selecting_bot = State()
    selecting_channels = State()
    selecting_groups = State()
    entering_target = State()
    previewing = State()


class WorkspaceFSM(StatesGroup):
    entering_name = State()
    entering_description = State()
    entering_invite_code = State()


class AiTemplateGenFSM(StatesGroup):
    waiting_prompt = State()  # user describes desired template
    waiting_name = State()  # user enters name after preview


class MiniStrikeFSM(StatesGroup):
    awaiting_target = State()
    awaiting_category = State()


class StrikeEmailFSM(StatesGroup):
    awaiting_email = State()  # ввод email-адреса
    awaiting_password = State()  # ввод пароля (stores email + smtp in FSM data)


class ErrorReportFSM(StatesGroup):
    awaiting_description = State()  # описание ошибки
    awaiting_screenshot = State()  # скриншот для доказательства


class EcosystemCreateFSM(StatesGroup):
    name = State()
    description = State()
    ecosystem_type = State()


class EcosystemDnaFSM(StatesGroup):
    naming = State()  # ввод имени DNA-шаблона


class EcosystemCloneFSM(StatesGroup):
    naming = State()  # ввод имени клона
    region = State()  # ввод нового региона (опционально)


class WarmupSessionFSM(StatesGroup):
    choosing_accounts = State()  # multi-select рабочих аккаунтов
    choosing_target_type = State()  # infra | manual
    picking_infra = State()  # multi-select каналов/ботов из инфраструктуры
    entering_targets = State()  # ввод username/ссылок вручную
    choosing_mode = State()  # gentle | standard | aggressive
    confirming = State()  # финальное подтверждение


class ResourceActivityFSM(StatesGroup):
    choosing_accounts = State()  # multi-select аккаунтов для активности
    choosing_profile = State()  # reader | commenter | reactor | mixed
    confirming = State()  # подтверждение перед запуском


class IntentFSM(StatesGroup):
    describing = State()  # ввод произвольного описания цели
    refining = State()  # уточнение параметров (geo, asset_type, pattern)


class RegCheckFSM(StatesGroup):
    waiting_entity = State()  # ожидание: пересланное сообщение / @username / ссылка


class GateAddFSM(StatesGroup):
    waiting_username = State()  # ввод @username канала для подписки-гейта


class AiKeyFSM(StatesGroup):
    waiting_key = State()  # ввод AI API-ключа (провайдер в FSM data)


class PromoOrderFSM(StatesGroup):
    keyword = State()           # ввод ключевого слова
    target_position = State()   # целевая позиция (1–10)
    pick_bot = State()          # выбор бота из склада
    pick_panel = State()        # выбор SMM-панели
    target_subs = State()       # целевое кол-во подписчиков
    confirm = State()           # подтверждение


class PromoAddBotFSM(StatesGroup):
    username = State()          # @username бота
    token = State()             # токен (опционально)
    reg_date = State()          # дата регистрации бота (YYYY-MM-DD или "сегодня")
    notes = State()             # заметки (опционально)


class PromoAddPanelFSM(StatesGroup):
    name = State()              # название панели
    api_url = State()           # URL API
    api_key = State()           # ключ API
    service_id = State()        # ID сервиса (подписчики Telegram)


class PromoTopCheckFSM(StatesGroup):
    keyword = State()           # ключевое слово для анализа топа


class PromoTransferFSM(StatesGroup):
    new_owner = State()         # @username нового владельца бота



class BotTplCustomizeFSM(StatesGroup):
    company_name = State()   # название компании / сервиса
    working_hours = State()  # часы работы (или /skip)
    operator = State()       # @username оператора (или /skip)


class InfragramChannelFSM(StatesGroup):
    set_channel_id = State()   # ввод ID/username канала
    write_post = State()       # текст нового поста
    confirm_post = State()     # подтверждение перед публикацией


# Обратная совместимость: старое имя после ребрендинга BotMother → Infragram.
# Не удаляем — на него могут ссылаться прочие модули/сохранённые FSM-состояния.
BotMotherChannelFSM = InfragramChannelFSM


class GhostConfigFSM(StatesGroup):
    waiting_hours = State()   # ввод окна активности "HH-HH" (напр. "09-23")
    waiting_cap = State()     # ввод суточного лимита действий (1-50)


class ContentMeshFSM(StatesGroup):
    waiting_name = State()           # название новой сетки
    waiting_source_channel = State() # @username или ID канала-источника
    waiting_source_account = State() # выбор аккаунта (handled via callback)
    waiting_target_channel = State() # @username или ID канала-цели
    waiting_delay = State()          # задержка + CTA суффикс


class CloneAdaptFSM(StatesGroup):
    waiting_suffix = State()   # необязательный суффикс к имени (напр. " [RU]")


class AutoFunnelFSM(StatesGroup):
    waiting_name        = State()  # название воронки
    picking_bot         = State()  # выбор бота (button-based)
    waiting_step_delay  = State()  # задержка шага в часах
    waiting_step_text   = State()  # текст сообщения шага
    waiting_step_button = State()  # текст|URL кнопки (опционально)


class ApiKeyFSM(StatesGroup):
    waiting_name = State()  # название нового API-ключа


class GrowthAgentFSM(StatesGroup):
    waiting_niche      = State()  # ниша/тематика (куда ищем аудиторию)
    waiting_geo        = State()  # опциональный город/регион для локального таргетинга
    waiting_promo_text = State()  # рекламный текст для постинга в чужих группах
    waiting_acc_count  = State()  # сколько аккаунтов задействовать (0 = все доступные)
    confirming         = State()  # подтверждение запуска


class StarsExperimentFSM(StatesGroup):
    choosing_bot    = State()  # выбор бота
    waiting_name    = State()  # название эксперимента
    waiting_ctype   = State()  # тип контента
    waiting_price_a = State()  # цена варианта A
    waiting_price_b = State()  # цена варианта B


class NarrativeFSM(StatesGroup):
    waiting_topic        = State()  # тема кампании
    waiting_core_message = State()  # ключевое сообщение
    choosing_channels    = State()  # выбор каналов (multi-select через callbacks)
    choosing_type        = State()  # тип кампании: trend/launch/awareness/counter
    choosing_spread      = State()  # интервал распространения (часы)
    previewing           = State()  # предпросмотр сгенерированных постов
    confirming           = State()  # финальное подтверждение


class PersonaCreateFSM(StatesGroup):
    entering_name = State()        # шаг 1: имя персоны
    entering_bio = State()         # шаг 2: биография
    entering_interests = State()   # шаг 3: интересы (через запятую)
    entering_niche = State()       # шаг 4: ниша
    entering_speech_style = State()  # шаг 5: стиль речи (кнопки)
    entering_backstory = State()   # шаг 6: предыстория (опционально)
    confirming = State()           # шаг 7: подтверждение


class NodesAddFSM(StatesGroup):
    waiting_chat_id   = State()   # шаг 1: ввод chat_id форум-группы
    waiting_name      = State()   # шаг 2: название воркспейса


class NodesProvisionFSM(StatesGroup):
    waiting_entity_type = State()   # шаг 1: выбор типа сущности
    waiting_entity_id   = State()   # шаг 2: ввод ID сущности
    waiting_topic_name  = State()   # шаг 3: название топика


class NodesBulkFSM(StatesGroup):
    waiting_entity_type = State()   # шаг 1: тип сущностей
    waiting_ids         = State()   # шаг 2: список ID через запятую


class NodesBroadcastFSM(StatesGroup):
    waiting_message = State()       # текст алерта


class SpinFlow(StatesGroup):
    waiting_script = State()   # ждём обычный текст сценария для авто-спина
    waiting_expand = State()   # ждём готовый spintax-шаблон для раскрытия
    showing = State()          # показан результат; храним шаблоны для быстрой перегенерации


class HostOfferingFSM(StatesGroup):
    """Публикация предложения аренды инфраструктуры (Host-Server)."""
    kind    = State()   # тип: proxy|server|device_compute (выбор кнопкой)
    title   = State()   # название
    price   = State()   # цена в USD за период
    period  = State()   # период: hour|day|month (кнопкой)
    consent = State()   # для device_compute — явное согласие на использование устройства


class HostPriceFSM(StatesGroup):
    """Админ меняет цену модуля Host-Server."""
    waiting_price = State()


class LeadMessageFSM(StatesGroup):
    """Текст сообщения новому пользователю из уведомления о нём.

    В данных: lead_id, via (bot|mgr), origin_chat/origin_msg — уведомление,
    в котором отметить результат.
    """
    waiting_text = State()


class KnowledgeFSM(StatesGroup):
    """Куратор знаний: ответ на вопрос, которого бот не знал, и выгрузка переписки.

    В данных: cand_id (waiting_answer) или persona_id (waiting_export).
    """
    waiting_answer = State()
    waiting_export = State()


class SellerCheckFSM(StatesGroup):
    """Проверка продавца пересылкой (bot/handlers/seller_check.py)."""

    waiting = State()


class BuyerErrandFSM(StatesGroup):
    """Поручение покупателя: ждём, что человек ищет (bot/handlers/buyer_errand.py)."""

    waiting = State()
