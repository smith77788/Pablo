"""Языки Community Builder: язык сообщества и язык каждого раздела.

МОДЕЛЬ. У конфигурации сообщества есть `lang` — язык, на котором оно ведётся
(названия, описания, правила, стартовые материалы, навигация, команды бота,
ответы ИИ). У раздела может быть свой `lang` — тогда раздел ведётся на своём
языке (например, «🇬🇧 English lounge» в русскоязычном сообществе); пустой
`lang` раздела значит «как у сообщества».

ЧТО ЗДЕСЬ. Список поддерживаемых языков (подписи для экрана — по-русски) и
СИСТЕМНЫЕ строки, которые движок развёртывания печатает сам, а не берёт из
конфигурации: подписи в первом сообщении раздела, заголовок навигации,
описания команд бота, заголовки дайджеста. Тексты, написанные владельцем или
ИИ, сюда не попадают — их переводит `community_translate`.

Русские строки совпадают с теми, что печатались до появления языков, слово в
слово: отпечатки содержимого в журнале развёртывания от них зависят, и
сообщество, которое уже развёрнуто по-русски, не должно получить «изменения»
на пустом месте.
"""
from __future__ import annotations

from typing import Any

DEFAULT_LANG = "ru"

# код → (флаг, подпись по-русски, самоназвание, название для модели)
LANGS: dict[str, tuple[str, str, str, str]] = {
    "ru": ("🇷🇺", "Русский", "Русский", "русский"),
    "en": ("🇬🇧", "Английский", "English", "английский"),
    "uk": ("🇺🇦", "Украинский", "Українська", "украинский"),
    "kk": ("🇰🇿", "Казахский", "Қазақша", "казахский"),
    "uz": ("🇺🇿", "Узбекский", "Oʻzbekcha", "узбекский (латиница)"),
    "es": ("🇪🇸", "Испанский", "Español", "испанский"),
    "pt": ("🇧🇷", "Португальский", "Português", "португальский (бразильский)"),
    "de": ("🇩🇪", "Немецкий", "Deutsch", "немецкий"),
    "fr": ("🇫🇷", "Французский", "Français", "французский"),
    "it": ("🇮🇹", "Итальянский", "Italiano", "итальянский"),
    "tr": ("🇹🇷", "Турецкий", "Türkçe", "турецкий"),
    "pl": ("🇵🇱", "Польский", "Polski", "польский"),
    "ar": ("🇸🇦", "Арабский", "العربية", "арабский"),
    "zh": ("🇨🇳", "Китайский", "中文", "китайский (упрощённый)"),
}


def norm_lang(v: Any, default: str = "") -> str:
    """Код языка из того, что пришло с экрана/из импорта; неизвестный — default.

    Принимает и региональные формы Telegram (`pt-br`, `en_US`)."""
    s = str(v or "").strip().lower().replace("_", "-").split("-", 1)[0]
    return s if s in LANGS else default


def flag(lang: str) -> str:
    return LANGS.get(lang, ("", "", "", ""))[0]


def label(lang: str) -> str:
    """«🇬🇧 Английский» — подпись для экрана владельца."""
    f, ru, _, _ = LANGS.get(lang, ("", lang, "", ""))
    return f"{f} {ru}".strip()


def model_name(lang: str) -> str:
    """Как назвать язык в задании модели."""
    return LANGS.get(lang, LANGS[DEFAULT_LANG])[3]


def catalog() -> list[dict[str, str]]:
    """Список языков для экрана: код, флаг, подпись по-русски, самоназвание."""
    return [{"code": k, "flag": v[0], "label": v[1], "native": v[2],
             # подписи первого сообщения раздела — для предпросмотра на экране
             "purpose": t(k, "purpose"), "section_rules": t(k, "section_rules")}
            for k, v in LANGS.items()]


def community_lang(cfg: dict[str, Any] | None) -> str:
    return norm_lang((cfg or {}).get("lang"), DEFAULT_LANG)


def section_lang(cfg: dict[str, Any] | None, section: dict[str, Any] | None) -> str:
    """Язык раздела: свой, если задан, иначе язык сообщества."""
    return norm_lang((section or {}).get("lang")) or community_lang(cfg)


def used_langs(cfg: dict[str, Any] | None) -> list[str]:
    """Все языки сообщества: сначала основной, потом языки разделов."""
    main = community_lang(cfg)
    out = [main]
    for s in (cfg or {}).get("sections") or []:
        if not s.get("enabled", True):
            continue
        lg = norm_lang(s.get("lang"))
        if lg and lg not in out:
            out.append(lg)
    return out


# ── Системные строки ─────────────────────────────────────────────────────────
# Порядок значений в каждой строке — порядок LANGS. Таблица держится целиком:
# сторож (tests/test_community_i18n.py) требует перевод для каждого языка.

_ORDER = tuple(LANGS)

_T: dict[str, tuple[str, ...]] = {
    "purpose": ("Назначение", "Purpose", "Призначення", "Мақсаты", "Maqsad", "Propósito",
                "Finalidade", "Zweck", "Objectif", "Scopo", "Amaç", "Cel", "الغرض", "用途"),
    "section_rules": ("Правила раздела", "Topic rules", "Правила розділу", "Бөлім ережелері",
                      "Bo‘lim qoidalari", "Reglas del tema", "Regras do tópico", "Regeln dieses Themas",
                      "Règles du sujet", "Regole della sezione", "Bölüm kuralları", "Zasady działu",
                      "قواعد القسم", "本版块规则"),
    "nav_title": ("🧭 Навигация", "🧭 Navigation", "🧭 Навігація", "🧭 Навигация", "🧭 Navigatsiya",
                  "🧭 Navegación", "🧭 Navegação", "🧭 Navigation", "🧭 Navigation", "🧭 Navigazione",
                  "🧭 Gezinme", "🧭 Nawigacja", "🧭 التنقل", "🧭 导航"),
    "community": ("Сообщество", "Community", "Спільнота", "Қауымдастық", "Hamjamiyat", "Comunidad",
                  "Comunidade", "Community", "Communauté", "Community", "Topluluk", "Społeczność",
                  "المجتمع", "社区"),
    # ── команды бота в группе
    "cmd_help": ("Команды сообщества", "Community commands", "Команди спільноти",
                 "Қауымдастық командалары", "Hamjamiyat buyruqlari", "Comandos de la comunidad",
                 "Comandos da comunidade", "Befehle der Community", "Commandes de la communauté",
                 "Comandi della community", "Topluluk komutları", "Polecenia społeczności",
                 "أوامر المجتمع", "社区命令"),
    "cmd_me": ("Мой профиль в каталоге", "My profile in the directory", "Мій профіль у каталозі",
               "Каталогтағы профилім", "Katalogdagi profilim", "Mi perfil en el directorio",
               "Meu perfil no diretório", "Mein Profil im Verzeichnis", "Mon profil dans l’annuaire",
               "Il mio profilo nella directory", "Dizindeki profilim", "Mój profil w katalogu",
               "ملفي في الدليل", "我在名录中的资料"),
    "cmd_find": ("Найти специалиста или компанию", "Find an expert or a company",
                 "Знайти фахівця або компанію", "Маман немесе компания табу",
                 "Mutaxassis yoki kompaniya topish", "Buscar un experto o una empresa",
                 "Encontrar um especialista ou empresa", "Experten oder Firma finden",
                 "Trouver un expert ou une entreprise", "Trova un esperto o un’azienda",
                 "Uzman veya şirket bul", "Znajdź specjalistę lub firmę", "ابحث عن خبير أو شركة",
                 "寻找专家或公司"),
    "cmd_offer": ("Опубликовать предложение", "Post an offer", "Опублікувати пропозицію",
                  "Ұсыныс жариялау", "Taklif e’lon qilish", "Publicar una oferta", "Publicar uma oferta",
                  "Angebot veröffentlichen", "Publier une offre", "Pubblica un’offerta", "Teklif yayınla",
                  "Opublikuj ofertę", "انشر عرضًا", "发布报价"),
    "cmd_request": ("Опубликовать запрос", "Post a request", "Опублікувати запит", "Сұраныс жариялау",
                    "So‘rov e’lon qilish", "Publicar una solicitud", "Publicar um pedido",
                    "Anfrage veröffentlichen", "Publier une demande", "Pubblica una richiesta",
                    "Talep yayınla", "Opublikuj zapytanie", "انشر طلبًا", "发布需求"),
    "cmd_job": ("Опубликовать вакансию", "Post a job", "Опублікувати вакансію", "Бос орын жариялау",
                "Vakansiya e’lon qilish", "Publicar una vacante", "Publicar uma vaga",
                "Stellenangebot veröffentlichen", "Publier une offre d’emploi",
                "Pubblica un annuncio di lavoro", "İş ilanı yayınla", "Opublikuj ofertę pracy",
                "انشر وظيفة", "发布职位"),
    "cmd_cv": ("Опубликовать резюме", "Post your CV", "Опублікувати резюме", "Түйіндеме жариялау",
               "Rezyume e’lon qilish", "Publicar tu CV", "Publicar seu currículo",
               "Lebenslauf veröffentlichen", "Publier votre CV", "Pubblica il tuo CV",
               "Özgeçmiş yayınla", "Opublikuj CV", "انشر سيرتك الذاتية", "发布简历"),
    "cmd_project": ("Предложить совместный проект", "Propose a joint project",
                    "Запропонувати спільний проєкт", "Бірлескен жоба ұсыну", "Qo‘shma loyiha taklif qilish",
                    "Proponer un proyecto conjunto", "Propor um projeto conjunto",
                    "Gemeinsames Projekt vorschlagen", "Proposer un projet commun",
                    "Proponi un progetto comune", "Ortak proje öner", "Zaproponuj wspólny projekt",
                    "اقترح مشروعًا مشتركًا", "提议合作项目"),
    "cmd_partner": ("Предложить партнёрство", "Propose a partnership", "Запропонувати партнерство",
                    "Серіктестік ұсыну", "Hamkorlik taklif qilish", "Proponer una alianza",
                    "Propor uma parceria", "Partnerschaft vorschlagen", "Proposer un partenariat",
                    "Proponi una partnership", "Ortaklık öner", "Zaproponuj partnerstwo",
                    "اقترح شراكة", "提议合作伙伴关系"),
    "cmd_rep": ("Поблагодарить участника (ответом)", "Thank a member (as a reply)",
                "Подякувати учаснику (відповіддю)", "Қатысушыға алғыс айту (жауап ретінде)",
                "Ishtirokchiga rahmat aytish (javob sifatida)", "Agradecer a un miembro (respondiendo)",
                "Agradecer a um membro (respondendo)", "Einem Mitglied danken (als Antwort)",
                "Remercier un membre (en réponse)", "Ringrazia un membro (in risposta)",
                "Üyeye teşekkür et (yanıtla)", "Podziękuj uczestnikowi (odpowiedzią)",
                "اشكر عضوًا (بالرد على رسالته)", "感谢成员（回复其消息）"),
    "cmd_kb": ("Поиск по базе знаний", "Search the knowledge base", "Пошук у базі знань",
               "Білім қорынан іздеу", "Bilimlar bazasidan qidirish", "Buscar en la base de conocimiento",
               "Pesquisar na base de conhecimento", "Wissensdatenbank durchsuchen",
               "Rechercher dans la base de connaissances", "Cerca nella knowledge base",
               "Bilgi tabanında ara", "Szukaj w bazie wiedzy", "ابحث في قاعدة المعرفة", "搜索知识库"),
    "cmd_top": ("Рейтинг участников", "Member leaderboard", "Рейтинг учасників", "Қатысушылар рейтингі",
                "Ishtirokchilar reytingi", "Ranking de miembros", "Ranking de membros",
                "Mitglieder-Rangliste", "Classement des membres", "Classifica dei membri",
                "Üye sıralaması", "Ranking uczestników", "ترتيب الأعضاء", "成员排行榜"),
    # ── дайджест
    "digest_daily": ("🗞 Дайджест дня", "🗞 Daily digest", "🗞 Дайджест дня", "🗞 Күн дайджесті",
                     "🗞 Kun dayjesti", "🗞 Resumen del día", "🗞 Resumo do dia", "🗞 Tagesrückblick",
                     "🗞 Résumé du jour", "🗞 Riepilogo del giorno", "🗞 Günün özeti", "🗞 Podsumowanie dnia",
                     "🗞 ملخص اليوم", "🗞 每日摘要"),
    "digest_weekly": ("🗞 Дайджест недели", "🗞 Weekly digest", "🗞 Дайджест тижня", "🗞 Апта дайджесті",
                      "🗞 Hafta dayjesti", "🗞 Resumen de la semana", "🗞 Resumo da semana",
                      "🗞 Wochenrückblick", "🗞 Résumé de la semaine", "🗞 Riepilogo della settimana",
                      "🗞 Haftanın özeti", "🗞 Podsumowanie tygodnia", "🗞 ملخص الأسبوع", "🗞 每周摘要"),
    "digest_active": ("💬 Где обсуждали больше всего:", "💬 Most active topics:",
                      "💬 Де обговорювали найбільше:", "💬 Ең белсенді талқылаулар:",
                      "💬 Eng faol muhokamalar:", "💬 Temas más activos:", "💬 Tópicos mais ativos:",
                      "💬 Die aktivsten Themen:", "💬 Sujets les plus actifs :", "💬 Sezioni più attive:",
                      "💬 En çok konuşulan bölümler:", "💬 Najaktywniejsze działy:",
                      "💬 الأقسام الأكثر نشاطًا:", "💬 最活跃的版块："),
    "digest_msgs": ("сообщ.", "msgs", "повід.", "хабар", "xabar", "mens.", "msgs", "Nachr.", "msgs",
                    "msg", "mesaj", "wiad.", "رسالة", "条消息"),
    "digest_listings": ("🛒 Предложения и возможности с сохранённым подтверждением публикации:",
                        "🛒 Offers and opportunities with a saved publication receipt:",
                        "🛒 Пропозиції та можливості зі збереженим підтвердженням публікації:",
                        "🛒 Бұрын жарияланғаны расталған ұсыныстар мен мүмкіндіктер:",
                        "🛒 Nashr etilgani tasdiqlangan takliflar va imkoniyatlar:",
                        "🛒 Ofertas y oportunidades con publicación previa confirmada:",
                        "🛒 Ofertas e oportunidades com publicação anterior confirmada:",
                        "🛒 Angebote und Möglichkeiten mit bestätigter früherer Veröffentlichung:",
                        "🛒 Offres et opportunités dont la publication antérieure est confirmée :",
                        "🛒 Offerte e opportunità con precedente pubblicazione confermata:",
                        "🛒 Daha önce yayımlandığı doğrulanan teklifler ve fırsatlar:",
                        "🛒 Oferty i możliwości z potwierdzoną wcześniejszą publikacją:",
                        "🛒 عروض وفرص سبق تأكيد نشرها:", "🛒 有已保存发布确认的报价与机会："),
    "digest_members": ("👋 Новые участники ({joined} всего, публичных профилей в выборке — {profiles}):",
                       "👋 New members ({joined} total, public profiles selected: {profiles}):",
                       "👋 Нові учасники ({joined} усього, публічних профілів у вибірці — {profiles}):",
                       "👋 Жаңа қатысушылар (барлығы {joined}, таңдалған ашық профильдер — {profiles}):",
                       "👋 Yangi ishtirokchilar (jami {joined}, tanlangan ochiq profillar — {profiles}):",
                       "👋 Nuevos miembros ({joined} en total, perfiles públicos seleccionados: {profiles}):",
                       "👋 Novos membros ({joined} no total, perfis públicos selecionados: {profiles}):",
                       "👋 Neue Mitglieder ({joined} insgesamt, ausgewählte öffentliche Profile: {profiles}):",
                       "👋 Nouveaux membres ({joined} au total, profils publics sélectionnés : {profiles}) :",
                       "👋 Nuovi membri ({joined} in totale, profili pubblici selezionati: {profiles}):",
                       "👋 Yeni üyeler (toplam {joined}, seçilen herkese açık profiller: {profiles}):",
                       "👋 Nowi uczestnicy ({joined} łącznie, wybrane profile publiczne: {profiles}):",
                       "👋 أعضاء جدد (الإجمالي {joined}، الملفات العامة المختارة: {profiles}):",
                       "👋 新成员（共 {joined} 人，选取公开资料 {profiles} 份）："),
    "digest_member": ("участник", "member", "учасник", "қатысушы", "ishtirokchi", "miembro", "membro",
                      "Mitglied", "membre", "membro", "üye", "uczestnik", "عضو", "成员"),
    "digest_kb": ("🧠 Обновлено в базе знаний:", "🧠 Updated in the knowledge base:",
                  "🧠 Оновлено в базі знань:", "🧠 Білім қорында жаңартылды:",
                  "🧠 Bilimlar bazasida yangilandi:", "🧠 Actualizado en la base de conocimiento:",
                  "🧠 Atualizado na base de conhecimento:", "🧠 Neu in der Wissensdatenbank:",
                  "🧠 Mis à jour dans la base de connaissances :", "🧠 Aggiornato nella knowledge base:",
                  "🧠 Bilgi tabanında güncellendi:", "🧠 Zaktualizowano w bazie wiedzy:",
                  "🧠 تم التحديث في قاعدة المعرفة:", "🧠 知识库更新："),
    "digest_footer": ("Найти специалиста — /find, опубликовать предложение — /offer.",
                      "Find an expert — /find, post an offer — /offer.",
                      "Знайти фахівця — /find, опублікувати пропозицію — /offer.",
                      "Маман табу — /find, ұсыныс жариялау — /offer.",
                      "Mutaxassis topish — /find, taklif e’lon qilish — /offer.",
                      "Buscar un experto — /find, publicar una oferta — /offer.",
                      "Encontrar um especialista — /find, publicar uma oferta — /offer.",
                      "Experten finden — /find, Angebot veröffentlichen — /offer.",
                      "Trouver un expert — /find, publier une offre — /offer.",
                      "Trova un esperto — /find, pubblica un’offerta — /offer.",
                      "Uzman bul — /find, teklif yayınla — /offer.",
                      "Znajdź specjalistę — /find, opublikuj ofertę — /offer.",
                      "ابحث عن خبير — /find، انشر عرضًا — /offer.",
                      "寻找专家 — /find，发布报价 — /offer。"),
}

# Подписи видов публикаций в дайджесте (ключи — community_society.LISTING_KINDS).
_LISTING: dict[str, tuple[str, ...]] = {
    "offer": ("Предложение", "Offer", "Пропозиція", "Ұсыныс", "Taklif", "Oferta", "Oferta", "Angebot",
              "Offre", "Offerta", "Teklif", "Oferta", "عرض", "报价"),
    "request": ("Запрос", "Request", "Запит", "Сұраныс", "So‘rov", "Solicitud", "Pedido", "Anfrage",
                "Demande", "Richiesta", "Talep", "Zapytanie", "طلب", "需求"),
    "service": ("Услуга", "Service", "Послуга", "Қызмет", "Xizmat", "Servicio", "Serviço", "Dienstleistung",
                "Service", "Servizio", "Hizmet", "Usługa", "خدمة", "服务"),
    "job": ("Вакансия", "Job", "Вакансія", "Бос орын", "Vakansiya", "Vacante", "Vaga", "Stelle",
            "Offre d’emploi", "Lavoro", "İş ilanı", "Praca", "وظيفة", "职位"),
    "project": ("Проект", "Project", "Проєкт", "Жоба", "Loyiha", "Proyecto", "Projeto", "Projekt",
                "Projet", "Progetto", "Proje", "Projekt", "مشروع", "项目"),
    "partnership": ("Партнёрство", "Partnership", "Партнерство", "Серіктестік", "Hamkorlik", "Alianza",
                    "Parceria", "Partnerschaft", "Partenariat", "Partnership", "Ortaklık", "Partnerstwo",
                    "شراكة", "合作"),
}


def t(lang: str, key: str, **kw: Any) -> str:
    """Системная строка на языке; неизвестный язык — русская строка."""
    row = _T[key]
    lang = norm_lang(lang, DEFAULT_LANG)
    s = row[_ORDER.index(lang)] if len(row) == len(_ORDER) else row[0]
    return s.format(**kw) if kw else s


def listing_kind(lang: str, kind: str) -> str:
    row = _LISTING.get(kind)
    if not row:
        return ""
    return row[_ORDER.index(norm_lang(lang, DEFAULT_LANG))]


def is_default_nav_title(title: str) -> bool:
    """Заголовок навигации — системный (любого языка), а не написанный владельцем."""
    return (title or "").strip() in _T["nav_title"]


# Команды бота в группе: (команда, ключ подписи). Порядок — порядок меню.
COMMANDS: tuple[tuple[str, str], ...] = (
    ("help", "cmd_help"), ("me", "cmd_me"), ("find", "cmd_find"), ("offer", "cmd_offer"),
    ("request", "cmd_request"), ("job", "cmd_job"), ("cv", "cmd_cv"), ("project", "cmd_project"),
    ("partner", "cmd_partner"), ("rep", "cmd_rep"), ("kb", "cmd_kb"), ("top", "cmd_top"),
)


def commands(lang: str) -> list[tuple[str, str]]:
    return [(c, t(lang, k)) for c, k in COMMANDS]
