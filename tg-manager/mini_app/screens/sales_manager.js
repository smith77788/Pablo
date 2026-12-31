// ── Экран «Менеджер по продажам» (screens/sales_manager.js) ────────────────────
// Конструктор сущности-менеджера для бота: все настройки персоны + прайс + привязка
// к боту + заказы. Бэкенд — services/bot_sales_persona.py, роуты /api/miniapp/sales/*.
// Экран создаётся ДИНАМИЧЕСКИ; зависит от глобальных хелперов index.html
// (api, push, back, esc, toast). Всё по клику — хелперы уже загружены.
'use strict';

const SP_SELECTS = {
  tone: [['friendly', 'Дружелюбный'], ['professional', 'Деловой'],
         ['casual', 'Непринуждённый'], ['warm', 'Тёплый'], ['energetic', 'Энергичный']],
  formality: [['auto', 'Авто (под клиента)'], ['ty', 'На «ты»'], ['vy', 'На «вы»']],
  emoji_level: [['none', 'Без эмодзи'], ['low', 'Редко'], ['medium', 'Умеренно'], ['high', 'Часто']],
  msg_length: [['short', 'Коротко'], ['medium', 'Средне'], ['long', 'Развёрнуто']],
  gender: [['unspecified', 'Не указан'], ['female', 'Женский'], ['male', 'Мужской']],
  sales_intensity: [['soft', 'Мягкий (консультирует)'], ['balanced', 'Сбалансированный'],
                    ['aggressive', 'Активный (дожимает)']],
  payment_in_chat: [['', 'Выключена (реквизиты или оператор)'],
                    ['stars', 'Звёзды Telegram — без провайдера'],
                    ['provider', 'Карта через платёжного провайдера']],
};

// Пресеты персон — типовые заготовки под бизнес (заполняют поля формы).
const SP_PRESETS = {
  coffee: {
    label: '☕ Кофейня',
    fields: {
      name: 'Аня', role_title: 'бариста-консультант', tone: 'warm', emoji_level: 'high',
      msg_length: 'short', sales_intensity: 'balanced', greeting_by_time: true,
      company_about: 'Свежеобжаренный кофе и напитки навынос.',
      product_knowledge: 'Кофе, авторские напитки, десерты, зёрна домой.',
      smalltalk_topics: 'кофе, утро, книги', can_smalltalk: true,
    },
  },
  clothing: {
    label: '👗 Магазин одежды',
    fields: {
      name: 'Мария', role_title: 'персональный стилист-консультант', tone: 'friendly',
      emoji_level: 'medium', msg_length: 'medium', sales_intensity: 'balanced',
      can_discuss_prefs: true, proactive_offers: true,
      company_about: 'Стильная одежда для повседневности и особых случаев.',
      product_knowledge: 'Одежда, размеры S–XL, помощь с подбором образа.',
    },
  },
  services: {
    label: '🛠 Услуги',
    fields: {
      name: 'Дмитрий', role_title: 'менеджер по работе с клиентами', tone: 'professional',
      formality: 'vy', emoji_level: 'low', msg_length: 'medium', sales_intensity: 'soft',
      company_about: 'Профессиональные услуги под ключ.',
      product_knowledge: 'Консультация, расчёт стоимости, запись на услугу.',
      can_take_orders: true,
    },
  },
  electronics: {
    label: '📱 Электроника',
    fields: {
      name: 'Игорь', role_title: 'консультант по технике', tone: 'friendly',
      emoji_level: 'low', msg_length: 'medium', sales_intensity: 'balanced',
      can_consult: true, proactive_offers: true,
      company_about: 'Гаджеты и техника с гарантией.',
      product_knowledge: 'Смартфоны, ноутбуки, аксессуары; помощь с выбором и гарантией.',
    },
  },
};

// Схема формы: секции + поля. type: text|textarea|number|select|bool|list|channels
const SP_FORM = [
  { sec: '🧑‍💼 Личность' },
  { k: 'name', label: 'Имя менеджера', type: 'text', ph: 'Анна' },
  { k: 'role_title', label: 'Должность', type: 'text', ph: 'старший менеджер по продажам' },
  { k: 'gender', label: 'Пол', type: 'select' },
  { k: 'age', label: 'Возраст', type: 'number', ph: '28' },
  { k: 'avatar_emoji', label: 'Эмодзи-аватар', type: 'text', ph: '🧑‍💼' },
  { k: 'personality', label: 'Характер и манера общения', type: 'textarea',
    ph: 'Тёплая, внимательная, с лёгким юмором. Любит помочь подобрать идеальный вариант.' },

  { sec: '🎙 Стиль общения' },
  { k: 'tone', label: 'Тон', type: 'select' },
  { k: 'formality', label: 'Обращение', type: 'select' },
  { k: 'emoji_level', label: 'Эмодзи', type: 'select' },
  { k: 'msg_length', label: 'Длина ответов', type: 'select' },
  { k: 'humor_level', label: 'Уровень юмора (0–3)', type: 'number', ph: '1' },
  { k: 'language', label: 'Основной язык', type: 'text', ph: 'ru' },
  { k: 'mirror_language', label: 'Отвечать на языке клиента', type: 'bool' },

  { sec: '🏢 Компания и знание товара' },
  { k: 'company_name', label: 'Название компании', type: 'text' },
  { k: 'company_about', label: 'О компании', type: 'textarea' },
  { k: 'product_knowledge', label: 'Что продаём (общее описание)', type: 'textarea',
    ph: 'Свежеобжаренный кофе, аксессуары для заваривания, подписки.' },
  { k: 'pricing_policy', label: 'Политика цен и скидок', type: 'textarea' },
  { k: 'disclose_prices', label: 'Называть цены клиенту', type: 'bool' },
  { k: 'currency', label: 'Валюта', type: 'text', ph: 'USD' },

  { sec: '⚙️ Поведение' },
  { k: 'sales_intensity', label: 'Стиль продаж', type: 'select' },
  { k: 'scope_guard', label: 'Только по нашим товарам/темам (не отвлекается)', type: 'bool' },
  { k: 'can_consult', label: 'Консультирует по товарам', type: 'bool' },
  { k: 'can_discuss_prefs', label: 'Узнаёт предпочтения клиента', type: 'bool' },
  { k: 'proactive_offers', label: 'Проактивно предлагает товары', type: 'bool' },
  { k: 'can_smalltalk', label: 'Поддерживает беседу на общие темы', type: 'bool' },
  { k: 'can_take_orders', label: 'Принимает заказы', type: 'bool' },
  { k: 'greeting_by_time', label: 'Приветствие по времени суток (утро/день/вечер)', type: 'bool' },
  { k: 'smalltalk_topics', label: 'Разрешённые темы для беседы', type: 'text',
    ph: 'кофе, утро, книги, путешествия' },
  { k: 'taboo_topics', label: 'Запретные темы (никогда не обсуждать)', type: 'text',
    ph: 'политика, религия' },

  { sec: '🕒 Часы работы' },
  { k: 'work_start', label: 'Начало (ЧЧ:ММ, пусто = круглосуточно)', type: 'text', ph: '09:00' },
  { k: 'work_end', label: 'Конец (ЧЧ:ММ)', type: 'text', ph: '21:00' },
  { k: 'work_days', label: 'Рабочие дни (1-5 = Пн–Пт, 1-7 = все)', type: 'text', ph: '1-7' },
  { k: 'tz_offset', label: 'Часовой пояс (смещение к UTC, Москва = 3)', type: 'number', ph: '3' },
  { k: 'offhours_message', label: 'Сообщение вне рабочих часов', type: 'textarea',
    ph: 'Сейчас нерабочее время, ответим утром 🙌' },

  { sec: '📦 Заказы' },
  { k: 'order_fields', label: 'Какие данные собирать (через запятую)', type: 'list',
    ph: 'Имя, Телефон, Адрес доставки' },
  { k: 'order_rules', label: 'Правила заказа и доставки', type: 'textarea',
    ph: 'Доставка от 2 единиц по каждой позиции. Самовывоз без ограничений.' },
  { k: 'min_order_total', label: 'Мин. сумма заказа (0 = без порога)', type: 'money', ph: '10.00' },
  { k: 'free_delivery_threshold', label: 'Бесплатная доставка от суммы (0 = выкл)', type: 'money', ph: '50.00' },
  { k: 'discount_max_percent', label: 'Макс. скидка без оператора, % (0 = не давать)', type: 'number', ph: '10' },
  { k: 'order_confirm_message', label: 'Сообщение при подтверждении заказа', type: 'textarea' },
  { k: 'payment_details', label: 'Реквизиты / инструкция по оплате', type: 'textarea',
    ph: 'Оплата на карту 0000 0000 0000 0000 (Тинькофф), после перевода пришлите чек.' },
  { k: 'payment_via_operator', label: 'Оплату принимает живой оператор (перевести на него)', type: 'bool' },
  { k: 'require_payment_proof', label: 'Требовать подтверждение оплаты (чек/скрин)', type: 'bool' },
  // Оплата в чате: после подтверждения заказа бот сам выставляет счёт, и
  // заказ становится оплаченным без скриншотов и ручной сверки.
  { k: 'payment_in_chat', label: 'Оплата прямо в чате (счёт Telegram)', type: 'select' },
  { k: 'stars_per_unit', label: 'Звёзд за 1.00 валюты (для оплаты Звёздами)', type: 'number', ph: '50' },
  { k: 'payment_provider_token', label: 'Токен провайдера (@BotFather → Payments)', type: 'secret',
    ph: '123456:LIVE:…' },

  { sec: '🔔 Дожим (фоллоуап)' },
  { k: 'followup_enabled', label: 'Писать самому, если клиент замолчал', type: 'bool' },
  { k: 'followup_delay_min', label: 'Через сколько минут писать', type: 'number', ph: '60' },
  { k: 'followup_message', label: 'Текст дожима', type: 'textarea',
    ph: 'Всё ещё актуально? Помочь с выбором? 🙂' },
  { k: 'repeat_enabled', label: 'Напоминать о повторном заказе (тем, кто уже покупал)', type: 'bool' },
  { k: 'repeat_after_days', label: 'Через сколько дней после выполненного заказа', type: 'number', ph: '14' },
  { k: 'repeat_message', label: 'Текст напоминания ({имя} — имя клиента)', type: 'textarea',
    ph: 'Здравствуйте, {имя}! Пора повторить заказ? Соберу всё как в прошлый раз.' },

  { sec: '🛡 Безопасность' },
  { k: 'rate_limit_per_min', label: 'Лимит сообщений в минуту от клиента (0 = выкл)', type: 'number', ph: '20' },
  { k: 'require_age_confirm', label: 'Спрашивать подтверждение 18+', type: 'bool' },
  { k: 'age_confirm_message', label: 'Как спросить про возраст', type: 'text',
    ph: 'Подтвердите, пожалуйста, что вам есть 18 лет.' },

  { sec: '🆘 Оператор и каналы' },
  { k: 'operator_username', label: 'Username оператора', type: 'text', ph: '@operator' },
  { k: 'operator_chat_id', label: 'Chat ID оператора (для уведомлений)', type: 'number' },
  { k: 'handoff_triggers', label: 'Слова-триггеры перевода на оператора', type: 'text',
    ph: 'оператор, возврат, жалоба' },
  { k: 'handoff_message', label: 'Что сказать перед переводом', type: 'textarea' },
  { k: 'channels', label: 'Ссылки на каналы (по строке: Название | https://ссылка)',
    type: 'channels' },

  { sec: '💬 Тексты' },
  { k: 'greeting', label: 'Приветствие', type: 'textarea' },
  { k: 'fallback', label: 'Фраза, когда не знает ответа', type: 'textarea' },
  { k: 'guardrails', label: 'Доп. правила честности/запреты', type: 'textarea' },

  { sec: '🧠 Модель ИИ' },
  { k: 'ai_provider', label: 'Провайдер ИИ (пусто — авто)', type: 'text' },
  { k: 'model', label: 'Модель (пусто = по умолчанию)', type: 'text' },
  { k: 'max_tokens', label: 'Макс. длина ответа (токенов)', type: 'number', ph: '400' },
  { k: 'temperature', label: 'Температура (0–2)', type: 'text', ph: '0.7' },
];

let _spBots = [];         // боты пользователя (для привязки)
let _spAccounts = null;   // подключённые аккаунты (для привязки); null — ещё не загружены
let _spCurrent = null;    // редактируемая персона
let _spPreselectBot = null; // бот для предвыбора при создании (вход из карточки бота)

function _spScreen(id,title,refresh) {
  const screen = _mountClassicScreen(id, title, refresh, { burger: true });
  // Явная кнопка «Назад» в этом вынесенном экране: без неё список менеджеров
  // читался тупиком (сторож: tests/test_sales_manager_screen.py).
  const hdr = screen.querySelector('.hdr');
  if (hdr && !hdr.querySelector('[onclick="back()"]')) {
    hdr.insertAdjacentHTML('afterbegin',
      '<button type="button" class="back" onclick="back()" aria-label="Назад">←</button>');
  }
  return screen;
}

// ── Список персон ──────────────────────────────────────────────────────────────
// botId (необязательно): вход из карточки бота — сразу открыть/создать менеджера
// именно для этого бота.
async function openSalesManager(botId) {
  // Без бота — главный экран продаж (spHome); с ботом — сразу его менеджер.
  if (!botId) return spHome();
  _spScreen('s-sales', '🧑‍💼 Менеджеры продаж', ()=>openSalesManager());
  push('s-sales');
  const body = document.getElementById('s-sales-body');
  if (body && !body.classList.contains('sb-pass')) {
    body.outerHTML = body.outerHTML.replace(
      'id="s-sales-body"', 'id="s-sales-body" class="sb-pass"');
  }
  body.innerHTML = _spinnerHtml;
  try {
    const [pers, bots] = await Promise.all([
      api('/api/miniapp/sales/personas'),
      api('/api/miniapp/bots?limit=' + BOT_PICK_LIMIT).catch(() => ({ bots: [] })),
    ]);
    _spBots = bots.bots || [];
    _spAccounts = pers.accounts || [];
    window._spAccTotal = Number(pers.accounts_total || _spAccounts.length);
    window._spAccMore = !!pers.accounts_has_more;
    const list = pers.personas || [];
    // Вход из карточки бота: если у бота уже есть менеджер — открыть его, иначе
    // создать нового с предвыбранным ботом.
    if (botId) {
      const existing = list.find(p => String(p.bot_id) === String(botId));
      if (existing) { openPersonaEditor(existing.id); return; }
      _spPreselectBot = String(botId);
      openPersonaEditor(0); return;
    }
    let h = '<div style="padding:0 4px 10px;font-size:var(--fs-sm);color:var(--hint)">' +
      'Живой ИИ-менеджер для бота или подключённого аккаунта: консультирует, называет цены из вашего прайса, ' +
      'принимает заказы, переводит на оператора и делится каналами.</div>' +
      '<button class="btn btn-p" style="width:100%;margin-bottom:12px" ' +
      'onclick="openPersonaEditor(0)">➕ Создать менеджера</button>' +
      '<button class="btn btn-s" style="width:100%;margin-bottom:12px" ' +
      'onclick="spAiJournal()">📋 Что ИИ отвечает клиентам</button>' +
      '<button class="btn btn-s" style="width:100%;margin-bottom:12px" ' +
      'onclick="openPurchaseForecast()">🔮 Прогноз покупок</button>';
    if (!list.length) {
      h += '<div style="text-align:center;color:var(--hint);padding:30px">Пока нет ни одного менеджера</div>';
    } else {
      h += list.map(p => {
        const bot = _spBots.find(b => String(b.bot_id) === String(p.bot_id));
        const acc = (_spAccounts || []).find(a => String(a.id) === String(p.account_id));
        const parts = [];
        if (p.bot_id) parts.push('🤖 @' + esc((bot && bot.username) || String(p.bot_id)));
        if (p.account_id) parts.push('👤 ' + esc((acc && acc.label) || ('аккаунт ' + p.account_id)));
        const assigned = parts.length ? parts.join(' · ')
          : '<span style="color:var(--hint)">не назначен</span>';
        return '<div class="row tap" onclick="openPersonaEditor(' + p.id + ')">' +
          '<div class="row-ico">' + esc(p.avatar_emoji || '🧑‍💼') + '</div>' +
          '<div class="row-body"><div class="row-name">' + esc(p.name) +
          '</div><div class="row-val">' + esc(p.role_title || '') + ' · ' + assigned +
          (p.is_active ? '' : ' · <span style="color:var(--red)">выключен</span>') +
          '</div></div><span class="chev">›</span></div>';
      }).join('');
    }
    body.innerHTML = h;
  } catch (e) {
    // errHtml всегда даёт кнопку выхода; своя вёрстка ошибки оставляла
    // экран без единой кнопки, а таббар на подэкране скрыт.
    body.innerHTML = errHtml(errRu(e, 'Ошибка'), 'openSalesManager(' + JSON.stringify(botId) + ')');
  }
}

// ── Прогноз покупок (services/ai_predict) ─────────────────────────────────────
// RFM-сегменты покупателей бота и вероятность покупки за 30 дней. Сегмент
// ставится тегом на карточки контактов — дальше это обычный сегмент рассылки.
function _fcPct(p) { return Math.round((Number(p) || 0) * 100) + '%'; }

async function openPurchaseForecast() {
  _spScreen('s-forecast', '🔮 Прогноз покупок', ()=>openPurchaseForecast());
  push('s-forecast');
  const body = document.getElementById('s-forecast-body');
  body.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/ai/forecast');
    const segs = d.segments || [];
    const any = segs.some(x => x.count);
    let h = '<div style="padding:0 4px 10px;font-size:var(--fs-sm);color:var(--hint)">' +
      'Считается по заказам и переписке ботов-продавцов и отметкам воронки контактов («Купил», «Готов купить»): давность и частота покупок, ' +
      'свой ритм клиента, тип последней реплики. Это правила по истории, а не обещание.</div>';
    if (!any) {
      body.innerHTML = h + '<div style="text-align:center;color:var(--hint);padding:30px">' +
        'Пока нет ни покупок, ни разговоров с ботами-продавцами, ни отметок «Купил» у контактов — прогнозировать не по чему.</div>';
      return;
    }
    h += '<div class="row"><div class="row-body"><div class="row-name">Ожидаем покупателей за ' +
      esc(String(d.horizon_days || 30)) + ' дней: ' + esc(String(d.expected_buyers)) +
      '</div><div class="row-val">Всего покупали: ' + esc(String(d.buyers || 0)) + '</div></div></div>';
    const bt = d.backtest || {};
    h += '<div class="row"><div class="row-body"><div class="row-name">Проверка на ваших данных</div><div class="row-val">' +
      (bt.enough
        ? 'Прогноз месяц назад: ' + _fcPct(bt.predicted) + ' купят, купили ' + _fcPct(bt.actual) +
          '. Из трети с лучшим прогнозом купили ' + _fcPct(bt.top_third_actual) +
          ', из остальных — ' + _fcPct(bt.rest_actual) + '.'
        : 'Нужно хотя бы 10 клиентов с покупками старше месяца, сейчас ' + esc(String(bt.checked || 0)) +
          ' — точность пока не измерить.') + '</div></div></div>';
    h += '<div style="font-weight:600;margin:12px 4px 6px">Сегменты</div>';
    h += segs.map(x => '<div class="row"><div class="row-body"><div class="row-name">' +
      esc(x.label) + ' · ' + esc(String(x.count)) + '</div><div class="row-val">' + esc(x.hint) +
      '</div></div>' + (x.count
        ? '<button class="btn btn-s" style="flex:none" onclick="forecastTag(\'' + esc(x.id) + '\',this)">🏷 #' + esc(x.tag) + '</button>'
        : '') + '</div>').join('');
    const top = d.top || [];
    if (top.length) {
      h += '<div style="font-weight:600;margin:12px 4px 6px">Скорее всего купят</div>';
      h += top.map(c => '<div class="row"><div class="row-body"><div class="row-name">' +
        esc(c.name || (c.username ? '@' + c.username : 'Клиент ' + c.peer_user_id)) + ' · ' + _fcPct(c.probability) +
        '</div><div class="row-val">' + esc(_fcSegLabel(segs, c.segment)) +
        (c.frequency ? ' · покупок: ' + esc(String(c.frequency)) : '') +
        (c.recency_days != null ? ' · последняя ' + esc(String(Math.round(c.recency_days))) + ' дн. назад' : '') +
        (c.rhythm_days ? ' · ритм ~' + esc(String(Math.round(c.rhythm_days))) + ' дн.' : '') +
        '</div></div></div>').join('');
    }
    body.innerHTML = h;
  } catch (e) {
    body.innerHTML = errHtml(errRu(e), 'openPurchaseForecast()');
  }
}

function _fcSegLabel(segs, id) {
  const s = (segs || []).find(x => x.id === id);
  return s ? s.label : '';
}

async function forecastTag(seg, btn) {
  if (btn) btn.disabled = true;
  try {
    const r = await api('/api/miniapp/ai/forecast/tag', {method: 'POST', body: JSON.stringify({segment: seg})});
    toast('🏷 #' + r.tag + ': ' + r.tagged + ' в контактах' +
      (r.without_card ? ', ' + r.without_card + ' без карточки контакта' : '') +
      '. Сегмент по тегу — в «Контактах» и рассылках.');
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Тег не поставлен'));
  } finally { if (btn) btn.disabled = false; }
}

// ── Редактор персоны ────────────────────────────────────────────────────────────
async function openPersonaEditor(id) {
  _spScreen('s-salesedit', id ? '✏️ Настройка менеджера' : '➕ Новый менеджер', '');
  push('s-salesedit');
  const body = document.getElementById('s-salesedit-body');
  body.innerHTML = _spinnerHtml;
  try {
    let persona = {}, products = [], faqs = [], examples = [];
    if (_spAccounts === null) {
      // Вход в редактор мимо списка (из карточки бота): аккаунты ещё не читали.
      const pl = await api('/api/miniapp/sales/personas').catch(() => ({}));
      _spAccounts = pl.accounts || [];
      window._spAccTotal = Number(pl.accounts_total || _spAccounts.length);
      window._spAccMore = !!pl.accounts_has_more;
    }
    if (id) {
      const d = await api('/api/miniapp/sales/persona/' + id);
      persona = d.persona || {}; products = d.products || [];
      persona._targets = d.targets;
      await _spAccNeed((d.targets || {}).account_ids ||
        (persona.account_id ? [persona.account_id] : []));
      faqs = d.faqs || []; examples = d.examples || [];
      _spCurrent = persona;
      _spCurrent._delivery = d.delivery || [];
      _spCurrent._promos = d.promos || [];
    } else {
      _spCurrent = persona;
      _spCurrent._delivery = [];
      _spCurrent._promos = [];
    }
    _spCurrent._products = products;
    _spCurrent._faqs = faqs;
    _spCurrent._examples = examples;
    body.innerHTML = _spRenderForm(persona, products);
    _spFillForm(persona);
    if (persona.id) spLoadReadiness(persona.id);
    // предвыбор бота при создании из карточки бота
    if (!persona.id && _spPreselectBot) {
      _spCheck('spBot', [_spPreselectBot]); spAccountToggle();
      _spPreselectBot = null;
    }
  } catch (e) {
    // errHtml всегда даёт кнопку выхода; своя вёрстка ошибки оставляла
    // экран без единой кнопки, а таббар на подэкране скрыт.
    body.innerHTML = errHtml(errRu(e, 'Ошибка'), 'openPersonaEditor(' + JSON.stringify(id) + ')');
  }
}

function _spField(f) {
  const id = 'f_' + f.k;
  // Человеческий ввод вместо форматов: часы — выбором времени, дни — кнопками,
  // часовой пояс — городом. В базу уходит тот же формат, что и раньше.
  // Начало и конец — одна строка: два поля по полэкрана и одна подпись.
  if (f.k === 'work_end') return '';
  if (f.k === 'work_start') {
    return '<div class="field"><div style="display:flex;gap:8px">' +
      '<input type="time" id="f_work_start" aria-label="Начало работы" style="flex:1;min-width:0">' +
      '<input type="time" id="f_work_end" aria-label="Конец работы" style="flex:1;min-width:0"></div>' +
      '<div class="field-note">С какого по какое время. Пусто — круглосуточно</div></div>';
  }
  if (f.k === 'work_days') return _spChips(id, 'sp-wd', 'Рабочие дни', ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']
    .map((d, i) => [i + 1, d]), 'Ничего не выбрано — каждый день');
  // Темы как в services/sales_topics.TOPICS (тест сверяет списки).
  if (f.k === 'handoff_topics') return _spChips(id, 'sp-tp', 'Эти темы решаю я сам', [['discount', 'Скидки и торг'],
    ['returns', 'Возврат и обмен'], ['complaint', 'Жалобы и брак'], ['wholesale', 'Опт и большие заказы'],
    ['custom', 'Заказ под клиента'], ['payment', 'Проблемы с оплатой']],
    'По отмеченной теме бот сразу передаёт клиента вам и не тратит ИИ');
  if (f.k === 'tz_offset') {
    const city = { '-8': 'Лос-Анджелес', '-5': 'Нью-Йорк', '0': 'Лондон, Лиссабон', '1': 'Варшава, Берлин, Прага',
      '2': 'Киев, Кишинёв, Рига', '3': 'Москва, Стамбул, Минск', '4': 'Дубай, Баку, Тбилиси',
      '5': 'Ташкент', '6': 'Алматы, Бишкек', '7': 'Бангкок', '8': 'Сингапур, Пекин', '9': 'Токио' };
    let o = '';
    for (let z = -12; z <= 14; z++) {
      o += '<option value="' + z + '">UTC' + (z >= 0 ? '+' : '') + z + (city[z] ? ' — ' + city[z] : '') + '</option>';
    }
    return '<div class="field"><label>Часовой пояс</label><select id="' + id + '">' + o + '</select></div>';
  }
  const ph = f.ph ? ' placeholder="' + esc(f.ph) + '"' : '';
  let inner;
  if (f.type === 'textarea' || f.type === 'channels') {
    const rows = f.type === 'channels' ? 3 : 2;
    inner = '<textarea id="' + id + '" rows="' + rows + '"' + ph + '></textarea>';
  } else if (f.type === 'select') {
    const opts = (SP_SELECTS[f.k] || []).map(o =>
      '<option value="' + esc(o[0]) + '">' + esc(o[1]) + '</option>').join('');
    inner = '<select id="' + id + '">' + opts + '</select>';
  } else if (f.type === 'bool') {
    // Подпись не была связана с галочкой (ни обёртки, ни for): тап по тексту
    // не делал ничего, а цель сводилась к самому квадратику 13×13.
    return '<div class="field">' +
      '<label class="chk-row" for="' + id + '" style="margin:0;display:flex;justify-content:space-between;cursor:pointer">' +
      esc(f.label) + '<input type="checkbox" id="' + id + '"></label></div>';
  } else if (f.type === 'secret') {
    // Секрет не возвращается с сервера: поле всегда пустое, пустое при
    // сохранении значит «не менять».
    inner = '<input type="password" autocomplete="off" id="' + id + '"' + ph + '>' +
      '<div class="hint" id="' + id + '_state" style="margin-top:4px"></div>';
  } else if (f.type === 'number') {
    inner = '<input type="number" id="' + id + '"' + ph + '>';
  } else if (f.type === 'money') {
    inner = '<input type="number" step="0.01" min="0" id="' + id + '"' + ph + '>';
  } else {
    inner = '<input type="text" id="' + id + '"' + ph + '>';
  }
  // Короткие соседние поля — парой в строку, а не по одному на экран.
  const half = ' gender tone emoji_level humor_level '.includes(' ' + f.k + ' ') ? ' sp-half sp-hl'
    : ' age formality msg_length language '.includes(' ' + f.k + ' ') ? ' sp-half sp-hr' : '';
  return '<div class="field' + half + '"><label>' + esc(f.label) + '</label>' + inner + '</div>';
}

// Кнопки-галочки, которые пишут выбранные значения через запятую в скрытое поле.
function _spChips(id, cls, label, items, note) {
  const wrap = cls === 'sp-wd' ? 'display:flex;gap:4px' : 'display:flex;flex-wrap:wrap;gap:4px';
  return '<div class="field"><label>' + label + '</label><input type="hidden" id="' + id + '">' +
    '<div style="' + wrap + '">' + items.map(([v, t]) =>
      '<label class="chk-row" style="' + (cls === 'sp-wd' ? 'flex:1;flex-direction:column;align-items:center;gap:2px;' : '') +
      'margin:0"><input type="checkbox" class="' + cls + '" value="' + v + '" onchange="document.getElementById(\'' +
      id + '\').value=[].slice.call(document.querySelectorAll(\'.' + cls + ':checked\')).map(function(e){' +
      'return e.value}).join(\',\')">' + t + '</label>').join('') +
    '</div><div class="field-note">' + note + '</div></div>';
}

function _spRenderForm(persona, products) {
  // «Тайная цена», «Договорённости сам» и профиль клиента — на экране
  // «Сделки на автопилоте» (screens/sales_autopilot.js), а не в этой форме.
  // Поля вставляются здесь, а не в SP_FORM: массив уходит в первое
  // открытие мини-аппа, а эта функция — в ленивый кусок.
  if (!SP_FORM.some(f => f.k === 'handoff_topics')) {
    SP_FORM.splice(SP_FORM.findIndex(f => f.k === 'handoff_triggers') + 1 || SP_FORM.length, 0,
      {k: 'handoff_topics', type: 'text', label: 'Эти темы решаю я сам'});
  }
  // Вкладки вместо одной ленты из 70 полей: владелец видит одну тему за раз,
  // техническое (модель ИИ, лимиты, chat ID) — в «Дополнительно».
  const T = { biz: '', goods: '', know: '', orders: '', style: '', more: '' };
  const tabOf = { '🧑‍💼 Личность': 'style', '🎙 Стиль общения': 'style', '⚙️ Поведение': 'style',
    '💬 Тексты': 'style', '🏢 Компания и знание товара': 'biz', '🕒 Часы работы': 'biz',
    '📦 Заказы': 'orders', '🔔 Дожим (фоллоуап)': 'orders', '🛡 Безопасность': 'more',
    '🆘 Оператор и каналы': 'more', '🧠 Модель ИИ': 'more' };
  let h = '';
  // Быстрый запуск точки (services/sales_setup.py): готовность и короткие пути.
  if (persona.id) {
    h += '<div class="sec">🚀 Запуск точки</div><div id="spReady">' +
      '<div class="spin-wrap"><div class="spin"></div></div></div>' +
      '<div style="display:flex;gap:8px;flex-wrap:wrap;margin:6px 0 12px">' +
      '<button class="btn btn-s" style="flex:1 1 45%" onclick="spAuto(0)">✨ Заполнить из описания</button>' +
      '<button class="btn btn-s" style="flex:1 1 45%" onclick="spPrice(0)">📋 Прайс списком</button>' +
      '<button class="btn btn-s" style="flex:1 1 45%" onclick="spShelf()">📷 Прайс по фото полки</button>' +
      '<button class="btn btn-s" style="flex:1 1 45%" onclick="spEvening()">🌙 Вечерняя распродажа</button>' +
      '<button class="btn btn-s" style="flex:1 1 45%" onclick="spCopy(0)">📑 Копия точки</button>' +
      '<button class="btn btn-s" style="flex:1 1 45%" onclick="spNetwork(_spCurrent)">🌐 Сеть магазинов</button></div>';
  }
  // Пресеты — быстрый старт: заполняют поля под типовой бизнес.
  h += '<div class="sec">🎨 Быстрый старт (пресет)</div>';
  const presetBtns = Object.keys(SP_PRESETS).map(k =>
    '<button class="btn btn-s" style="flex:1" onclick="spApplyPreset(\'' + k + '\')">' +
    esc(SP_PRESETS[k].label) + '</button>').join('');
  h += '<div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:6px">' + presetBtns + '</div>' +
    '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 10px">' +
    'Заполнит настройки под типовой бизнес — потом отредактируйте под себя.</div>';
  T.biz = h; h = '';
  let cur = 'biz';
  for (const f of SP_FORM) {
    if (f.sec) { cur = tabOf[f.sec] || 'more'; T[cur] += '<div class="sec">' + esc(f.sec) + '</div>'; continue; }
    T[cur] += _spField(f);
  }
  // Прайс
  h += '<div class="sec">🏷 Прайс (реальные цены — менеджер не выдумывает)</div>';
  h += '<div id="spProducts">' + _spRenderProducts(products) + '</div>';
  if (persona.id) {
    h += '<div style="display:flex;gap:8px;margin:6px 0 4px">' +
      '<input type="text" id="np_name" placeholder="Товар" class="inp" style="flex:2">' +
      '<input type="number" id="np_price" placeholder="Цена" class="inp" style="flex:1">' +
      '<button class="btn btn-s" id="np_save" onclick="spAddProduct()">➕</button></div>';
    h += '<div style="display:flex;gap:8px;margin:0 0 4px">' +
      '<input type="number" id="np_min_qty" placeholder="Мин. заказ" class="inp" style="flex:1" min="1" value="1">' +
      '<input type="text" id="np_unit" placeholder="Ед. (шт, г, кг)" class="inp" style="flex:1" value="шт">' +
      '<input type="number" id="np_stock" placeholder="Остаток" class="inp" style="flex:1" min="0">' +
      '</div>' +
      '<div style="display:flex;gap:8px;margin:0 0 4px">' +
      '<input type="text" id="np_related" placeholder="С этим берут (через запятую)" class="inp" style="flex:1">' +
      '</div>' +
      // Артикул и описание сервер принимал и хранил всегда, а формы для них не
      // было: «с этим берут» ссылалось на артикулы, которых завести было негде,
      // а описание товара менеджер-бот брать было неоткуда.
      '<div style="display:flex;gap:8px;margin:0 0 4px">' +
      '<input type="text" id="np_sku" placeholder="Артикул" class="inp" style="flex:1">' +
      '</div>' +
      '<div style="display:flex;gap:8px;margin:0 0 4px">' +
      '<textarea id="np_desc" rows="2" placeholder="Описание товара (его пересказывает менеджер)" class="inp" style="flex:1;resize:none"></textarea>' +
      '</div>' +
      '<div style="display:flex;gap:8px;margin:0 0 4px">' +
      '<input type="text" id="np_variants" placeholder="Варианты: S:5.00, M:6.00" class="inp" style="flex:1">' +
      '</div>' +
      // Фото товара — в той же форме, где название и цена: его видит покупатель
      // в магазине, и менеджер присылает его клиенту, когда тот спрашивает о товаре.
      '<div class="field" style="margin:0 0 4px"><label for="np_photo">📷 Фото товара (JPEG, PNG или WebP, до 5 МБ)</label>' +
      '<input type="file" id="np_photo" accept="' + SP_PHOTO_ACCEPT + '" onchange="spPhotoPicked(this)">' +
      '<div id="np_photo_st" style="font-size:var(--fs-xs);color:var(--hint)">Покупатель увидит его в карточке товара</div></div>' +
      '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 12px">' +
      'Мин. заказ — минимум для заказа (напр. доставка от 2 г). Остаток пусто = ' +
      'неограниченно. Варианты — «название:цена» через запятую.</div>';
  } else {
    h += '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 10px">' +
      'Сохраните менеджера — затем можно добавить товары.</div>';
  }
  T.goods = h; h = '';
  // База знаний (FAQ)
  if (persona.id) {
    h += '<div class="sec">📚 База знаний (точные ответы на частые вопросы)</div>';
    h += '<div id="spFaqs">' + _spRenderFaqs(_spCurrent._faqs || []) + '</div>';
    h += '<input type="text" id="nf_q" placeholder="Вопрос (напр. Есть ли доставка?)" class="inp" style="width:100%;margin:6px 0 4px">' +
      '<textarea id="nf_a" placeholder="Точный ответ" class="inp" rows="2" style="width:100%;margin:0 0 4px"></textarea>' +
      '<div style="display:flex;gap:8px;margin:0 0 4px">' +
      '<input type="text" id="nf_kw" placeholder="Ключевые слова (через запятую)" class="inp" style="flex:2">' +
      '<input type="number" id="nf_prio" placeholder="Приоритет" class="inp" style="flex:1">' +
      '<button class="btn btn-s" id="nf_save" onclick="spAddFaq()">➕</button></div>' +
      '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 12px">' +
      'Менеджер отвечает по базе знаний с приоритетом над догадками — меньше выдумывает.</div>';

    // Эталонные примеры (few-shot)
    h += '<div class="sec">🎯 Примеры «как отвечать» (обучение стилю)</div>';
    h += '<div id="spExamples">' + _spRenderExamples(_spCurrent._examples || []) + '</div>';
    h += '<input type="text" id="ne_u" placeholder="Сообщение клиента" class="inp" style="width:100%;margin:6px 0 4px">' +
      '<textarea id="ne_a" placeholder="Идеальный ответ менеджера" class="inp" rows="2" style="width:100%;margin:0 0 4px"></textarea>' +
      '<div style="display:flex;gap:8px;margin:0 0 12px">' +
      '<button class="btn btn-s" onclick="spAddExample()">➕ Добавить пример</button></div>';

    T.know = h; h = '';
    // Способы доставки
    h += '<div class="sec">🚚 Способы доставки</div>';
    h += '<div id="spDelivery">' + _spRenderDelivery(_spCurrent._delivery || []) + '</div>';
    h += '<div style="display:flex;gap:8px;margin:6px 0 4px">' +
      '<input type="text" id="nd_name" placeholder="Способ (Курьер)" class="inp" style="flex:2">' +
      '<input type="number" step="0.01" min="0" id="nd_price" placeholder="Цена (0=беспл.)" class="inp" style="flex:1">' +
      '</div>' +
      '<div style="display:flex;gap:8px;margin:0 0 4px">' +
      '<input type="text" id="nd_eta" placeholder="Срок (1-2 дня)" class="inp" style="flex:1">' +
      '<input type="text" id="nd_zones" placeholder="Зоны (Москва, МО)" class="inp" style="flex:1">' +
      '<button class="btn btn-s" id="nd_save" onclick="spAddDelivery()">➕</button></div>' +
      '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 12px">' +
      'Менеджер называет только эти способы и цены — не выдумывает.</div>';

    // Промокоды
    h += '<div class="sec">🎟 Промокоды</div>';
    h += '<div id="spPromos">' + _spRenderPromos(_spCurrent._promos || []) + '</div>';
    h += '<div style="display:flex;gap:8px;margin:6px 0 4px">' +
      '<input type="text" id="np_code" placeholder="Код (SALE10)" class="inp" style="flex:2">' +
      '<input type="number" min="1" max="100" id="np_percent" placeholder="%" class="inp" style="flex:1">' +
      '<input type="number" step="0.01" min="0" id="np_mintotal" placeholder="От суммы" class="inp" style="flex:1">' +
      '<button class="btn btn-s" id="np2_save" onclick="spAddPromo()">➕</button></div>' +
      '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 12px">' +
      'Скидку по коду система применяет к заказу автоматически при совпадении.</div>';
  }
  T.orders = h + T.orders; h = '';
  // Привязка к боту
  h += '<div class="sec">🤖 Бот</div>';
  h += '<div class="field"><label>Боты менеджера</label>' +
    (_spBots.length ? _spPick('spBot', _spBots.map(b => _spChk('spBot', b.bot_id, '@' + esc(b.username || b.bot_id))))
      : '<div class="field-note">Ботов пока нет.</div>') +
    '<div class="field-note">Отметьте один или несколько: менеджер отвечает в личке каждого. ' +
    'Бот, который был у другого менеджера, перейдёт к этому.</div></div>';
  h += _spAccountSection();
  // Активность
  h += _spField({ k: 'is_active', label: 'Менеджер включён', type: 'bool' });
  if (persona.id) {
    h += '<div style="display:flex;gap:8px;margin:10px 0 8px">' +
      '<button class="btn btn-s" style="flex:1" onclick="spOrders(' + persona.id + ')">📦 Заказы</button>' +
      '<button class="btn btn-s" style="flex:1" onclick="spChat(' + persona.id + ')">💬 Тест-чат</button>' +
      '<button class="btn btn-s" style="flex:1" onclick="spStats(' + persona.id + ')">📊 Цифры</button></div>' +
      '<button class="btn btn-p" style="width:100%;margin-bottom:8px" onclick="spCrash(' + persona.id +
      ')">🧪 Краш-тест: проверить менеджера на 10 покупателях</button>';
    h += '<div id="spStatsOut" style="font-size:var(--fs-md);margin-bottom:10px"></div>';
  }
  T.biz = h + T.biz; h = '';
  if (persona.id) {
    h += '<button class="btn btn-s" style="width:100%;margin-bottom:8px" ' +
      'onclick="spTest(' + persona.id + ')">🧪 Проверить ИИ (почему молчит?)</button>' +
      '<div id="spTestOut" style="font-size:var(--fs-md);margin-bottom:10px"></div>';
  }
  if (persona.id) {
    h += '<button class="btn btn-s" style="width:100%;color:var(--red);margin-bottom:20px" ' +
      'onclick="spDelete(' + persona.id + ')">🗑 Удалить менеджера</button>';
  }
  T.more += h;
  const names = [['biz', '🏢 Бизнес'], ['goods', '🏷 Товары'], ['know', '📚 Знания'],
    ['orders', '📦 Заказы'], ['style', '🎙 Стиль'], ['more', '⚙️ Ещё']].filter(n => T[n[0]]);
  const pick = "var t=this.dataset.t;document.querySelectorAll('#s-salesedit-body .sp-tab')" +
    ".forEach(function(e){e.classList.toggle('on',e.dataset.t===t)});" +
    "document.querySelectorAll('#s-salesedit-body .sp-pane').forEach(function(e){" +
    "e.style.display=e.dataset.t===t?'':'none'});window.scrollTo(0,0)";
  return '<div class="ui-seg" style="display:flex;overflow-x:auto;scrollbar-width:none;margin:0 12px 6px;box-sizing:border-box;' +
    'position:sticky;top:0;z-index:5">' + names.map((n, i) => '<button type="button" class="ui-seg-btn sp-tab' +
      (i ? '' : ' on') + '" data-t="' + n[0] + '" onclick="' + pick + '">' + n[1] + '</button>').join('') +
    '</div>' + names.map((n, i) => '<div class="sp-pane sb-pass" data-t="' + n[0] + '"' +
      (i ? ' style="display:none"' : '') + '>' + T[n[0]] + '</div>').join('') +
    '<div style="position:sticky;bottom:0;padding:10px 0;background:var(--bg);z-index:5">' +
    '<button class="btn btn-p" style="width:100%" onclick="spSave()">💾 Сохранить</button></div>';
}

let _spProds = [];
function _spRenderProducts(products) {
  _spProds = products || [];
  if (!products || !products.length) {
    return '<div style="font-size:var(--fs-sm);color:var(--hint);padding:4px 2px">Товаров пока нет</div>';
  }
  return products.map(pr => {
    const price = ((pr.price_cents || 0) / 100).toFixed(2) + ' ' + (pr.currency || 'USD');
    const mq = parseInt(pr.min_qty || 1, 10);
    const minNote = (mq > 1) ? ' · от ' + mq + ' ' + esc(pr.unit || 'шт') : '';
    let stockNote = '';
    if (pr.stock_qty !== undefined && pr.stock_qty !== null) {
      const sq = parseInt(pr.stock_qty, 10);
      stockNote = (sq <= 0) ? ' · нет в наличии' : ' · остаток ' + sq;
    }
    let vs = pr.variants;
    if (typeof vs === 'string') { try { vs = JSON.parse(vs); } catch (_) { vs = []; } }
    const vNote = (Array.isArray(vs) && vs.length) ? ' · вариантов: ' + vs.length : '';
    const skuNote = pr.sku ? ' · арт. ' + esc(String(pr.sku)) : '';
    // Фото товара видно прямо в прайсе: миниатюра, если оно есть, и кнопка 📷,
    // если нет. Раньше фото ставилось только в карточке, куда попадали
    // нажатием на название, и владелец не находил, где его добавить.
    const ph = _spPhotoOf(pr);
    const thumb = pr.photo_url
      ? '<img src="' + esc(pr.photo_url) + '" alt="" loading="lazy" style="width:44px;height:44px;object-fit:cover;border-radius:8px;flex:none;margin-right:8px">'
      : '';
    const phBtn = '<button class="btn btn-s" style="padding:5px 10px" aria-label="' +
      (ph ? 'Заменить фото товара' : 'Добавить фото товара') + '" title="' +
      (ph ? 'Заменить фото' : 'Добавить фото') + '" onclick="spRowPhoto(' + pr.id + ', this)">' +
      (ph ? '🔄📷' : '📷+') + '</button>';
    return '<div class="row">' + thumb + '<div class="row-body" onclick="spProduct(' + pr.id + ')"><div class="row-name">' + esc(pr.name) +
      '</div><div class="row-val">' + price + (pr.in_stock ? '' : ' · нет в наличии') +
      minNote + stockNote + vNote + skuNote + (ph ? ' · 📷 есть фото' : ' · без фото') + '</div></div>' + phBtn +
      '<button class="btn btn-s" style="padding:5px 10px" aria-label="Изменить товар" ' +
      'onclick="spEditProduct(' + pr.id + ')">✏️</button>' +
      '<button class="btn btn-s" style="color:var(--red);padding:5px 10px" ' +
      'onclick="spDelProduct(' + pr.id + ')">✕</button></div>';
  }).join('');
}

// Фото товара из attributes.photo: ссылка https, 'upload' (файл на сервере) или ''.
function _spPhotoOf(pr) {
  let at = pr && pr.attributes;
  if (typeof at === 'string') { try { at = JSON.parse(at); } catch (_) { at = {}; } }
  return (at && at.photo) || '';
}

const SP_PHOTO_MAX = 5 * 1024 * 1024;
const SP_PHOTO_ACCEPT = 'image/jpeg,image/png,image/webp';

// Загрузить фото товара с устройства. Возвращает ответ сервера (photo_url).
async function _spUploadPhoto(prid, file) {
  if (file.size > SP_PHOTO_MAX) throw new Error('Фото больше 5 МБ');
  const fd = new FormData();
  fd.append('file', file, file.name || 'photo.jpg');
  return api('/api/miniapp/sales/product/' + prid + '/photo', { method: 'POST', body: fd, timeoutMs: 120000 });
}

async function _spRefreshProducts() {
  const pid = _spCurrent && _spCurrent.id;
  if (!pid) return;
  const d = await api('/api/miniapp/sales/persona/' + pid);
  if (_spCurrent) _spCurrent._products = d.products || [];
  const el = document.getElementById('spProducts');
  if (el) el.innerHTML = _spRenderProducts(d.products || []);
}

// Кнопка 📷 в строке прайса: сразу выбрать фото с устройства и поставить товару.
function spRowPhoto(prid, btn) {
  const picker = document.createElement('input');
  picker.type = 'file';
  picker.accept = SP_PHOTO_ACCEPT;
  picker.style.display = 'none';
  picker.onchange = async () => {
    const file = picker.files && picker.files[0];
    picker.remove();
    if (!file) return;
    const label = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '⏳'; }
    try {
      await _spUploadPhoto(prid, file);
      await _spRefreshProducts();
      toast('📷 Фото товара сохранено');
    } catch (e) {
      toast('⚠️ ' + errRu(e, 'Фото не загрузилось'));
      if (btn) { btn.disabled = false; btn.textContent = label; }
    }
  };
  document.body.appendChild(picker);
  picker.click();
}

function _spRenderFaqs(faqs) {
  if (!faqs || !faqs.length) {
    return '<div class="empty-inline">Пока пусто</div>';
  }
  return faqs.map(f => {
    const q = esc((f.question || '').slice(0, 80));
    const a = esc((f.answer || '').slice(0, 120));
    return '<div class="row"><div class="row-body"><div class="row-name">' + (q || '—') +
      '</div><div class="row-val" style="white-space:normal">' + a + '</div></div>' +
      '<button class="btn btn-s" style="padding:5px 10px" aria-label="Изменить" ' +
      'onclick="spEditFaq(' + f.id + ')">✏️</button>' +
      '<button class="btn btn-s" style="color:var(--red);padding:5px 10px" ' +
      'onclick="spDelFaq(' + f.id + ')">✕</button></div>';
  }).join('');
}

function _spRenderExamples(examples) {
  if (!examples || !examples.length) {
    return '<div class="empty-inline">Пока пусто</div>';
  }
  return examples.map(e => {
    const u = esc((e.user_msg || '').slice(0, 70));
    const a = esc((e.assistant_msg || '').slice(0, 120));
    return '<div class="row"><div class="row-body"><div class="row-name">👤 ' + u +
      '</div><div class="row-val" style="white-space:normal">🧑‍💼 ' + a + '</div></div>' +
      '<button class="btn btn-s" style="color:var(--red);padding:5px 10px" ' +
      'onclick="spDelExample(' + e.id + ')">✕</button></div>';
  }).join('');
}

async function spAddFaq() {
  const pid = _spCurrent && _spCurrent.id;
  if (!pid) return;
  const q = (document.getElementById('nf_q').value || '').trim();
  const a = (document.getElementById('nf_a').value || '').trim();
  const kw = (document.getElementById('nf_kw').value || '').trim();
  const prio = parseInt((document.getElementById('nf_prio') || {}).value || '0', 10) || 0;
  if (!q && !a) { toast('Заполните вопрос или ответ'); return; }
  const body = { question: q, answer: a, keywords: kw, priority: prio };
  try {
    if (_SP_EDIT_FID !== null) {
      await api('/api/miniapp/sales/faq/' + _SP_EDIT_FID,
        { method: 'PATCH', body: JSON.stringify(body) });
    } else {
      await api('/api/miniapp/sales/persona/' + pid + '/faq',
        { method: 'POST', body: JSON.stringify(body) });
    }
    const d = await api('/api/miniapp/sales/persona/' + pid);
    _spCurrent._faqs = d.faqs || [];
    document.getElementById('spFaqs').innerHTML = _spRenderFaqs(_spCurrent._faqs);
    toast(_SP_EDIT_FID !== null ? '💾 Вопрос изменён' : '➕ Вопрос добавлен');
    _spEditResetFaq();
  } catch (e) { toast(errRu(e, 'Ошибка')); }
}

async function spDelFaq(fid) {
  const pid = _spCurrent && _spCurrent.id;
  // Вопрос и ответ человек писал руками, а 🗑 стоит в строке списка: промах
  // пальцем стирал их без вопроса и без отмены.
  if (!await askConfirm('Удалить этот вопрос и ответ?')) return;
  if (_SP_EDIT_FID !== null && Number(_SP_EDIT_FID) === Number(fid)) _spEditResetFaq();
  try {
    await api('/api/miniapp/sales/faq/' + fid, { method: 'DELETE' });
    const d = await api('/api/miniapp/sales/persona/' + pid);
    _spCurrent._faqs = d.faqs || [];
    document.getElementById('spFaqs').innerHTML = _spRenderFaqs(_spCurrent._faqs);
  } catch (e) { toast(errRu(e, 'Ошибка')); }
}

async function spAddExample() {
  const pid = _spCurrent && _spCurrent.id;
  if (!pid) return;
  const u = (document.getElementById('ne_u').value || '').trim();
  const a = (document.getElementById('ne_a').value || '').trim();
  if (!u || !a) { toast('Нужны и сообщение клиента, и ответ'); return; }
  try {
    await api('/api/miniapp/sales/persona/' + pid + '/example',
      { method: 'POST', body: JSON.stringify({ user_msg: u, assistant_msg: a }) });
    const d = await api('/api/miniapp/sales/persona/' + pid);
    _spCurrent._examples = d.examples || [];
    document.getElementById('spExamples').innerHTML = _spRenderExamples(_spCurrent._examples);
    document.getElementById('ne_u').value = '';
    document.getElementById('ne_a').value = '';
  } catch (e) { toast(errRu(e, 'Ошибка')); }
}

async function spDelExample(eid) {
  const pid = _spCurrent && _spCurrent.id;
  if (!await askConfirm('Удалить этот пример диалога?')) return;
  try {
    await api('/api/miniapp/sales/example/' + eid, { method: 'DELETE' });
    const d = await api('/api/miniapp/sales/persona/' + pid);
    _spCurrent._examples = d.examples || [];
    document.getElementById('spExamples').innerHTML = _spRenderExamples(_spCurrent._examples);
  } catch (e) { toast(errRu(e, 'Ошибка')); }
}

function _spRenderDelivery(items) {
  if (!items || !items.length) {
    return '<div class="empty-inline">Пока пусто</div>';
  }
  return items.map(d => {
    const price = (d.price_cents ? ((d.price_cents / 100).toFixed(2) + ' ' +
      (_spCurrent.currency || 'USD')) : 'бесплатно');
    const extra = [d.eta, d.zones].filter(Boolean).map(esc).join(' · ');
    return '<div class="row"><div class="row-body"><div class="row-name">' + esc(d.name) +
      '</div><div class="row-val">' + price + (extra ? ' · ' + extra : '') + '</div></div>' +
      '<button class="btn btn-s" style="padding:5px 10px" aria-label="Изменить" ' +
      'onclick="spEditDelivery(' + d.id + ')">✏️</button>' +
      '<button class="btn btn-s" style="color:var(--red);padding:5px 10px" ' +
      'onclick="spDelDelivery(' + d.id + ')">✕</button></div>';
  }).join('');
}

function _spRenderPromos(items) {
  if (!items || !items.length) {
    return '<div class="empty-inline">Пока пусто</div>';
  }
  return items.map(p => {
    const mt = p.min_total_cents ? (' · от ' + (p.min_total_cents / 100).toFixed(2)) : '';
    return '<div class="row"><div class="row-body"><div class="row-name">' + esc(p.code) +
      '</div><div class="row-val">−' + parseInt(p.percent, 10) + '%' + mt + '</div></div>' +
      '<button class="btn btn-s" style="padding:5px 10px" aria-label="Изменить" ' +
      'onclick="spEditPromo(' + p.id + ')">✏️</button>' +
      '<button class="btn btn-s" style="color:var(--red);padding:5px 10px" ' +
      'onclick="spDelPromo(' + p.id + ')">✕</button></div>';
  }).join('');
}

async function spAddDelivery() {
  const pid = _spCurrent && _spCurrent.id;
  if (!pid) return;
  const name = (document.getElementById('nd_name').value || '').trim();
  const price = (document.getElementById('nd_price').value || '').trim();
  const eta = (document.getElementById('nd_eta').value || '').trim();
  const zones = (document.getElementById('nd_zones').value || '').trim();
  if (!name) { toast('Название способа'); return; }
  const body = { name: name, price: price || '0', eta: eta, zones: zones };
  try {
    if (_SP_EDIT_DID !== null) {
      await api('/api/miniapp/sales/delivery/' + _SP_EDIT_DID,
        { method: 'PATCH', body: JSON.stringify(body) });
    } else {
      await api('/api/miniapp/sales/persona/' + pid + '/delivery',
        { method: 'POST', body: JSON.stringify(body) });
    }
    const d = await api('/api/miniapp/sales/persona/' + pid);
    _spCurrent._delivery = d.delivery || [];
    document.getElementById('spDelivery').innerHTML = _spRenderDelivery(_spCurrent._delivery);
    toast(_SP_EDIT_DID !== null ? '💾 Способ изменён' : '➕ Способ добавлен');
    _spEditResetDelivery();
  } catch (e) { toast(errRu(e, 'Ошибка')); }
}

async function spDelDelivery(did) {
  const pid = _spCurrent && _spCurrent.id;
  if (!await askConfirm('Удалить способ доставки?')) return;
  if (_SP_EDIT_DID !== null && Number(_SP_EDIT_DID) === Number(did)) _spEditResetDelivery();
  try {
    await api('/api/miniapp/sales/delivery/' + did, { method: 'DELETE' });
    const d = await api('/api/miniapp/sales/persona/' + pid);
    _spCurrent._delivery = d.delivery || [];
    document.getElementById('spDelivery').innerHTML = _spRenderDelivery(_spCurrent._delivery);
  } catch (e) { toast(errRu(e, 'Ошибка')); }
}

async function spAddPromo() {
  const pid = _spCurrent && _spCurrent.id;
  if (!pid) return;
  const code = (document.getElementById('np_code').value || '').trim();
  const percent = parseInt((document.getElementById('np_percent') || {}).value || '0', 10) || 0;
  const minTotal = (document.getElementById('np_mintotal').value || '').trim();
  if (!code) { toast('Код промокода'); return; }
  if (percent < 1 || percent > 100) { toast('Процент 1–100'); return; }
  try {
    if (_SP_EDIT_PROMO !== null) {
      // Код не трогаем: по нему клиенты уже могли получить скидку, а смена
      // кода правкой выглядит как «тот же промокод», которым он не является.
      await api('/api/miniapp/sales/promo/' + _SP_EDIT_PROMO,
        { method: 'PATCH', body: JSON.stringify({ percent: percent, min_total: minTotal || '0' }) });
    } else {
      await api('/api/miniapp/sales/persona/' + pid + '/promo',
        { method: 'POST', body: JSON.stringify({ code: code, percent: percent, min_total: minTotal || '0' }) });
    }
    const d = await api('/api/miniapp/sales/persona/' + pid);
    _spCurrent._promos = d.promos || [];
    document.getElementById('spPromos').innerHTML = _spRenderPromos(_spCurrent._promos);
    toast(_SP_EDIT_PROMO !== null ? '💾 Промокод изменён' : '➕ Промокод добавлен');
    _spEditResetPromo();
  } catch (e) { toast(errRu(e, 'Ошибка')); }
}

async function spDelPromo(prid) {
  const pid = _spCurrent && _spCurrent.id;
  if (!await askConfirm('Удалить промокод? Он перестанет действовать сразу.')) return;
  if (_SP_EDIT_PROMO !== null && Number(_SP_EDIT_PROMO) === Number(prid)) _spEditResetPromo();
  try {
    await api('/api/miniapp/sales/promo/' + prid, { method: 'DELETE' });
    const d = await api('/api/miniapp/sales/persona/' + pid);
    _spCurrent._promos = d.promos || [];
    document.getElementById('spPromos').innerHTML = _spRenderPromos(_spCurrent._promos);
  } catch (e) { toast(errRu(e, 'Ошибка')); }
}

function _spFillForm(p) {
  for (const f of SP_FORM) {
    if (f.sec) continue;
    const el = document.getElementById('f_' + f.k);
    if (!el) continue;
    let v = p[f.k];
    if (f.type === 'secret') {
      el.value = '';
      const st = document.getElementById('f_' + f.k + '_state');
      if (st) st.textContent = p.payment_provider_set ? '✅ Задан. Оставьте поле пустым, чтобы не менять.' : 'Не задан.';
      continue;
    }
    if (f.type === 'bool') {
      el.checked = (v === undefined || v === null) ? _spDefaultBool(f.k) : !!v;
    } else if (f.type === 'money') {
      el.value = (v === undefined || v === null || v === 0 || v === '') ? '' : (parseInt(v, 10) / 100);
    } else if (f.type === 'list') {
      let arr = v;
      if (typeof arr === 'string') { try { arr = JSON.parse(arr); } catch (_) { arr = []; } }
      el.value = Array.isArray(arr) ? arr.join(', ') : (v || '');
    } else if (f.type === 'channels') {
      let arr = v;
      if (typeof arr === 'string') { try { arr = JSON.parse(arr); } catch (_) { arr = []; } }
      el.value = Array.isArray(arr) ? arr.map(c => (c.title || '') + ' | ' + (c.url || '')).join('\n') : '';
    } else {
      el.value = (v === undefined || v === null) ? '' : v;
    }
  }
  const act = document.getElementById('f_is_active');
  if (act) act.checked = (p.is_active === undefined) ? true : !!p.is_active;
  const wd = document.getElementById('f_work_days');
  if (wd) {
    const days = new Set();
    (wd.value || '').split(',').forEach(part => {
      const ab = part.split('-').map(Number);
      for (let d = ab[0]; d && d <= (ab[1] || ab[0]); d++) days.add(d);
    });
    document.querySelectorAll('.sp-wd').forEach(e => { e.checked = days.has(+e.value); });
  }
  const tp = document.getElementById('f_handoff_topics');
  if (tp) {
    const on = (tp.value || '').split(',');
    document.querySelectorAll('.sp-tp').forEach(e => { e.checked = on.includes(e.value); });
  }
  ['work_start', 'work_end'].forEach(k => {
    const el = document.getElementById('f_' + k), m = /^(\d{1,2}):(\d{2})/.exec(p[k] || '');
    if (el && m) el.value = m[1].padStart(2, '0') + ':' + m[2];
  });
  const tz = document.getElementById('f_tz_offset');
  if (tz && tz.value === '' ) tz.value = '2';
  _spCheck('spBot', (p._targets || {}).bot_ids || (p.bot_id ? [p.bot_id] : []));
  _spFillAccount(p);
}

// ── Привязка к подключённому аккаунту (services/account_sales.py) ─────────────
// Менеджер отвечает с аккаунта: во всех личных сообщениях и/или в выбранных
// чатах. В группе — только тем, кто обратился к аккаунту.
function _spAccountSection() {
  const accs = _spAccounts || [];
  let h = '<div class="sec">👤 Аккаунт</div>';
  if (!accs.length) {
    return h + '<div class="field-note" style="padding:0 2px 12px">Нет подключённых аккаунтов ' +
      'с рабочей сессией. Подключите аккаунт в разделе «Аккаунты» — и менеджер сможет ' +
      'отвечать с него.</div>';
  }
  const cut = window._spAccMore || window._spAccTotal > accs.length;
  h += '<div class="field"><label>Аккаунты менеджера</label>' +
    _spPick('spAcc', accs.map(a => _spChk('spAcc', a.id, esc(a.label))),
            cut ? 'spAccFind(this)' : '') +
    (cut ? '<div class="field-note">Показано ' + num(accs.length) + ' из ' + num(window._spAccTotal) +
      ' аккаунтов. Остальные ищите по имени, @нику или номеру — поиск идёт по всему парку.</div>' : '') +
    '<div class="field-note">Можно отметить несколько. Менеджер отвечает тем, кто написал ' +
    'первым, сам первым не пишет. Ответите клиенту сами — менеджер замолчит в этом чате. ' +
    'Настройки ниже общие для всех отмеченных аккаунтов.</div>' +
    '<div id="spAccState" class="field-note"></div></div>';
  h += '<div id="spAccScope">' +
    _spField({ k: 'account_all_dms', label: 'Отвечать во всех личных сообщениях', type: 'bool' }) +
    _spField({ k: 'account_skip_contacts', label: 'Не отвечать людям из контактов аккаунта', type: 'bool' }) +
    '<div class="field"><label>Выбранные чаты</label>' +
    '<textarea id="f_account_chats" rows="3" placeholder="@имя_группы&#10;https://t.me/имя&#10;-1001234567890"></textarea>' +
    '<div class="field-note">По одному в строке: @имя, ссылка t.me или ID. Личный чат из ' +
    'списка получает ответ, даже если человек в контактах. В группе менеджер отвечает ' +
    'только тому, кто упомянул аккаунт или ответил на его сообщение.</div></div></div>';
  return h;
}

// Строка-галочка бота или аккаунта; отмеченные собирает _spChecked.
function _spChk(cls, id, label) {
  return '<label class="chk-row"><input type="checkbox" class="' + cls + '" value="' +
    esc(String(id)) + '" onchange="spAccountToggle()"><span>' + label + '</span></label>';
}
// Свёрнутый список галочек: в строке — кто отмечен, по нажатию — список с поиском.
function _spPick(cls, rows, find) {
  return '<details class="inp" style="height:auto;padding:0 10px"><summary id="' + cls + 'Sum" ' +
    'style="padding:9px 0;cursor:pointer">не выбраны</summary>' + (find
      ? '<input class="inp" placeholder="Найти по имени, @нику или номеру" style="margin:4px 0" ' +
        'oninput="' + find + '">'
      : rows.length > 6
        ? '<input class="inp" placeholder="Найти" style="margin:4px 0" oninput="spPickFind(this)">' : '') +
    '<div id="' + cls + 'Rows" style="max-height:260px;overflow:auto">' + rows.join('') + '</div></details>';
}
function spPickFind(inp) {
  const q = inp.value.trim().toLowerCase();
  inp.parentNode.querySelectorAll('label.chk-row').forEach(l => {
    l.style.display = l.textContent.toLowerCase().includes(q) ? '' : 'none'; });
}
// Поиск по всему парку аккаунтов, а не по загруженному окну: без него аккаунт
// за краем окна (их бывают тысячи) назначить менеджеру было нельзя.
function spAccFind(inp) {
  const q = String(inp.value || '').trim();
  clearTimeout(window._spAccFindT);
  window._spAccFindT = setTimeout(() => spAccLoad(q), 300);
}
async function spAccLoad(q) {
  const box = document.getElementById('spAccRows');
  if (!box) return;
  const on = _spChecked('spAcc');
  let d;
  try {
    d = await api('/api/miniapp/sales/accounts?ids=' + on.join(',') +
      '&q=' + encodeURIComponent(q || ''));
  } catch (e) {
    box.innerHTML = '<div class="field-note" style="padding:6px 2px">' +
      esc(String((e && e.message) || 'Не удалось найти аккаунты')) + '</div>';
    return;
  }
  const found = d.accounts || [];
  // Найденные дополняют окно: отмеченные галочки не должны исчезнуть из списка.
  const seen = new Set(found.map(a => a.id));
  _spAccounts = found.concat((_spAccounts || []).filter(a => !seen.has(a.id) && on.includes(a.id)));
  window._spAccTotal = Number(d.total || _spAccounts.length);
  window._spAccMore = !!d.has_more;
  box.innerHTML = found.length
    ? _spAccounts.map(a => _spChk('spAcc', a.id, esc(a.label))).join('')
    : '<div class="field-note" style="padding:6px 2px">Ничего не нашлось. ' +
      'Проверьте написание или очистите поиск.</div>';
  _spCheck('spAcc', on);
  spAccountToggle();
}
// Уже привязанные аккаунты обязаны быть в списке, где бы они ни стояли в парке:
// иначе форма открылась бы без их галочек и сохранение сняло бы привязку молча.
async function _spAccNeed(ids) {
  const want = (ids || []).map(Number).filter(Boolean);
  const have = new Set((_spAccounts || []).map(a => Number(a.id)));
  if (!want.some(i => !have.has(i))) return;
  const d = await api('/api/miniapp/sales/accounts?ids=' + want.join(',')).catch(() => null);
  if (!d) return;
  const seen = new Set((d.accounts || []).map(a => a.id));
  _spAccounts = (d.accounts || []).concat((_spAccounts || []).filter(a => !seen.has(a.id)));
  window._spAccTotal = Number(d.total || window._spAccTotal || _spAccounts.length);
  window._spAccMore = !!d.has_more;
}
function _spPickSum(cls) {
  const el = document.getElementById(cls + 'Sum');
  if (!el) return;
  const names = [...document.querySelectorAll('.' + cls + ':checked')].map(c => c.nextSibling.textContent);
  el.textContent = !names.length ? 'не выбраны' : names.slice(0, 2).join(', ') +
    (names.length > 2 ? ' и ещё ' + (names.length - 2) : '');
}
function _spChecked(cls) {
  return [...document.querySelectorAll('.' + cls + ':checked')].map(c => parseInt(c.value, 10));
}
function _spCheck(cls, ids) {
  const on = new Set((ids || []).map(String));
  document.querySelectorAll('.' + cls).forEach(c => { c.checked = on.has(c.value); });
}

function _spFillAccount(p) {
  const t = p._targets || {};
  _spCheck('spAcc', t.account_ids || (p.account_id ? [p.account_id] : []));
  const dms = document.getElementById('f_account_all_dms');
  if (dms) dms.checked = (p.account_all_dms === undefined || p.account_all_dms === null) ? true : !!p.account_all_dms;
  const sk = document.getElementById('f_account_skip_contacts');
  if (sk) sk.checked = (p.account_skip_contacts === undefined || p.account_skip_contacts === null) ? true : !!p.account_skip_contacts;
  let chats = p.account_chats || [];
  if (typeof chats === 'string') { try { chats = JSON.parse(chats); } catch (e) { chats = []; } }
  const ta = document.getElementById('f_account_chats');
  if (ta) ta.value = (Array.isArray(chats) ? chats : []).map(c => /^-?\d+$/.test(String(c)) ? String(c) : '@' + c).join('\n');
  spAccountToggle();
}

function spAccountToggle() {
  _spPickSum('spBot'); _spPickSum('spAcc');
  const ids = _spChecked('spAcc');
  const box = document.getElementById('spAccScope');
  if (box) box.style.display = ids.length ? '' : 'none';
  // Как до менеджера доходят сообщения аккаунта — строки пишет сервер
  // (account_sales.status_lines): бизнес-бот и подключение аккаунта.
  const st = document.getElementById('spAccState');
  if (!st) return;
  st.innerHTML = (_spAccounts || []).filter(a => ids.includes(a.id)).map(a =>
    (ids.length > 1 ? '<b>' + esc(a.label) + '</b><br>' : '') +
    (a.status_lines || []).map(esc).join('<br>')).join('<br>');
}

// Списка нет (аккаунты не загрузились) — аккаунты не трогаем, а не снимаем.
function _spAccountPayload() {
  if (!document.querySelector('.spAcc')) return {};
  const ids = _spChecked('spAcc');
  const dms = document.getElementById('f_account_all_dms');
  const sk = document.getElementById('f_account_skip_contacts');
  const ta = document.getElementById('f_account_chats');
  const chats = ((ta && ta.value) || '').split(/[\n,]+/).map(s => s.trim()).filter(Boolean);
  return { account_ids: ids, account_all_dms: dms ? dms.checked : true,
           account_skip_contacts: sk ? sk.checked : true, account_chats: chats };
}

function _spDefaultBool(k) {
  return ['mirror_language', 'disclose_prices', 'can_consult', 'can_discuss_prefs',
          'proactive_offers', 'can_smalltalk', 'can_take_orders'].includes(k);
}

function _spCollect() {
  const out = {};
  for (const f of SP_FORM) {
    if (f.sec) continue;
    const el = document.getElementById('f_' + f.k);
    if (!el) continue;
    if (f.type === 'bool') { out[f.k] = el.checked; continue; }
    const raw = (el.value || '').trim();
    if (f.type === 'secret') {
      if (raw) out[f.k] = raw;
      continue;
    }
    if (f.type === 'number') {
      if (raw === '') continue;
      out[f.k] = f.k === 'temperature' ? parseFloat(raw) : parseInt(raw, 10);
    } else if (f.type === 'money') {
      out[f.k] = raw === '' ? 0 : Math.round(parseFloat(raw) * 100);
    } else if (f.type === 'list') {
      out[f.k] = raw ? raw.split(',').map(s => s.trim()).filter(Boolean) : [];
    } else if (f.type === 'channels') {
      out[f.k] = raw ? raw.split('\n').map(line => {
        const parts = line.split('|');
        return { title: (parts[0] || '').trim(), url: (parts[1] || '').trim() };
      }).filter(c => c.url) : [];
    } else {
      out[f.k] = raw;
    }
  }
  const act = document.getElementById('f_is_active');
  if (act) out.is_active = act.checked;
  return out;
}

async function spSave() {
  const data = _spCollect();
  if (!data.name) { toast('Укажите имя менеджера'); return; }
  const accPayload = _spAccountPayload();
  if ((accPayload.account_ids || []).length && !accPayload.account_all_dms && !accPayload.account_chats.length) {
    toast('Включите «все личные сообщения» или впишите хотя бы один чат'); return;
  }
  try {
    let pid = _spCurrent && _spCurrent.id;
    if (pid) {
      await api('/api/miniapp/sales/persona/' + pid, { method: 'PATCH', body: JSON.stringify(data) });
    } else {
      const r = await api('/api/miniapp/sales/persona', { method: 'POST', body: JSON.stringify(data) });
      pid = r.persona && r.persona.id;
    }
    // боты и аккаунты менеджера — ровно отмеченные (services/persona_targets)
    if (pid) {
      await api('/api/miniapp/sales/persona/' + pid + '/targets', { method: 'POST',
        body: JSON.stringify(Object.assign(document.querySelector('.spBot')
          ? { bot_ids: _spChecked('spBot') } : {}, accPayload)) });
    }
    toast('Сохранено ✅');
    openPersonaEditor(pid);
  } catch (e) {
    toast(errRu(e, 'Ошибка сохранения'));
  }
}

// Какой товар правим прямо сейчас (null — заводим новый). Правка жила только
// на сервере: ручка PATCH была, а в приложении товар можно было лишь завести и
// удалить, то есть опечатка в цене стоила артикула, вариантов и описания.
let _SP_EDIT_PRID = null;
// Правка вопроса, способа доставки и промокода. Раньше их можно было только
// удалить и завести заново: ошибся в ответе — набирай вопрос, ответ, ключевые
// слова и приоритет снова, а удаление промокода гасит его СРАЗУ, то есть
// «удалить и завести» ради смены процента — это окно, в котором живой код
// получает отказ. Движок правку умел (update_faq/update_delivery/
// update_promo), двери к ней не было — механизм исправен и не выполняется ни
// разу. Форма та же, что у добавления: второй формы правки не заводим.
let _SP_EDIT_FID = null, _SP_EDIT_DID = null, _SP_EDIT_PROMO = null;

function _spEditResetFaq() {
  _SP_EDIT_FID = null;
  ['nf_q', 'nf_a', 'nf_kw', 'nf_prio'].forEach(id => _spVal(id, ''));
  const b = document.getElementById('nf_save'); if (b) b.textContent = '➕';
}
function _spEditResetDelivery() {
  _SP_EDIT_DID = null;
  ['nd_name', 'nd_price', 'nd_eta', 'nd_zones'].forEach(id => _spVal(id, ''));
  const b = document.getElementById('nd_save'); if (b) b.textContent = '➕';
}
function _spEditResetPromo() {
  _SP_EDIT_PROMO = null;
  ['np_code', 'np_percent', 'np_mintotal'].forEach(id => _spVal(id, ''));
  const b = document.getElementById('np2_save'); if (b) b.textContent = '➕';
}

function spEditFaq(fid) {
  const f = ((_spCurrent && _spCurrent._faqs) || []).find(x => Number(x.id) === Number(fid));
  if (!f) { toast('Вопрос не найден — обновите экран'); return; }
  _SP_EDIT_FID = Number(fid);
  _spVal('nf_q', f.question); _spVal('nf_a', f.answer);
  _spVal('nf_kw', f.keywords); _spVal('nf_prio', f.priority || 0);
  const b = document.getElementById('nf_save'); if (b) b.textContent = '💾';
  const el = document.getElementById('nf_q'); if (el) el.focus();
  toast('Правим вопрос. Сохранит 💾');
}
function spEditDelivery(did) {
  const d = ((_spCurrent && _spCurrent._delivery) || []).find(x => Number(x.id) === Number(did));
  if (!d) { toast('Способ не найден — обновите экран'); return; }
  _SP_EDIT_DID = Number(did);
  _spVal('nd_name', d.name);
  _spVal('nd_price', ((d.price_cents || 0) / 100).toFixed(2));
  _spVal('nd_eta', d.eta); _spVal('nd_zones', d.zones);
  const b = document.getElementById('nd_save'); if (b) b.textContent = '💾';
  const el = document.getElementById('nd_name'); if (el) el.focus();
  toast('Правим способ доставки. Сохранит 💾');
}
function spEditPromo(prid) {
  const p = ((_spCurrent && _spCurrent._promos) || []).find(x => Number(x.id) === Number(prid));
  if (!p) { toast('Промокод не найден — обновите экран'); return; }
  _SP_EDIT_PROMO = Number(prid);
  _spVal('np_code', p.code);
  _spVal('np_percent', parseInt(p.percent, 10) || 0);
  _spVal('np_mintotal', ((p.min_total_cents || 0) / 100).toFixed(2));
  const b = document.getElementById('np2_save'); if (b) b.textContent = '💾';
  const el = document.getElementById('np_percent'); if (el) el.focus();
  toast('Правим промокод. Код остаётся прежним');
}

function _spVal(id, v) {
  const el = document.getElementById(id);
  if (el) el.value = v === null || v === undefined ? '' : String(v);
}

function _spEditReset() {
  _SP_EDIT_PRID = null;
  ['np_name', 'np_price', 'np_stock', 'np_related', 'np_variants', 'np_sku', 'np_desc']
    .forEach(id => _spVal(id, ''));
  _spVal('np_min_qty', '1');
  _spVal('np_unit', 'шт');
  _spPhotoFieldReset('');
  const b = document.getElementById('np_save');
  if (b) b.textContent = '➕';
}

function _spPhotoFieldReset(note) {
  const f = document.getElementById('np_photo');
  if (f) f.value = '';
  const st = document.getElementById('np_photo_st');
  if (st) st.innerHTML = note || 'Покупатель увидит его в карточке товара';
}

function spPhotoPicked(input) {
  const file = input.files && input.files[0], st = document.getElementById('np_photo_st');
  if (!file || !st) return;
  if (file.size > SP_PHOTO_MAX) { toast('Фото больше 5 МБ'); input.value = ''; return; }
  st.innerHTML = 'Сохранится вместе с товаром<br><img src="' + URL.createObjectURL(file) +
    '" alt="" style="max-width:100%;max-height:140px;border-radius:8px">';
}

function spEditProduct(prid) {
  const list = (_spCurrent && _spCurrent._products) || [];
  const pr = list.find(x => Number(x.id) === Number(prid));
  if (!pr) { toast('Товар не найден — обновите экран'); return; }
  _SP_EDIT_PRID = Number(prid);
  _spVal('np_name', pr.name);
  _spVal('np_price', ((pr.price_cents || 0) / 100).toFixed(2));
  _spVal('np_min_qty', pr.min_qty || 1);
  _spVal('np_unit', pr.unit || 'шт');
  _spVal('np_stock', pr.stock_qty);
  _spVal('np_related', pr.related_skus);
  _spVal('np_sku', pr.sku);
  _spVal('np_desc', pr.description);
  let vs = pr.variants;
  if (typeof vs === 'string') { try { vs = JSON.parse(vs); } catch (_) { vs = []; } }
  _spVal('np_variants', (Array.isArray(vs) ? vs : [])
    .map(v => (v.name || '') + ':' + ((v.price_cents || 0) / 100).toFixed(2)).join(', '));
  _spPhotoFieldReset(_spPhotoOf(pr)
    ? '📷 У товара есть фото' + (pr.photo_url ? '<br><img src="' + esc(pr.photo_url) +
      '" alt="" style="max-width:100%;max-height:140px;border-radius:8px">' : '') + '<br>Выберите файл, чтобы заменить'
    : 'Фото пока нет — выберите файл');
  const b = document.getElementById('np_save');
  if (b) b.textContent = '💾';
  const n = document.getElementById('np_name');
  if (n) n.focus();
  toast('Правим «' + (pr.name || 'товар') + '». Пустое поле очищает значение');
}

async function spAddProduct() {
  const pid = _spCurrent && _spCurrent.id;
  if (!pid) return;
  const name = (document.getElementById('np_name').value || '').trim();
  const price = (document.getElementById('np_price').value || '').trim();
  const minQ = parseInt((document.getElementById('np_min_qty') || {}).value || '1', 10);
  const unit = ((document.getElementById('np_unit') || {}).value || 'шт').trim() || 'шт';
  const stockRaw = ((document.getElementById('np_stock') || {}).value || '').trim();
  const related = ((document.getElementById('np_related') || {}).value || '').trim();
  const variantsRaw = ((document.getElementById('np_variants') || {}).value || '').trim();
  if (!name) { toast('Название товара'); return; }
  // варианты «name:price, name:price» → [{name, price_cents}]
  const variants = variantsRaw ? variantsRaw.split(',').map(s => {
    const parts = s.split(':');
    const nm = (parts[0] || '').trim();
    const pc = Math.round(parseFloat((parts[1] || '0').trim()) * 100) || 0;
    return nm ? { name: nm, price_cents: pc } : null;
  }).filter(Boolean) : [];
  const sku = ((document.getElementById('np_sku') || {}).value || '').trim();
  const desc = ((document.getElementById('np_desc') || {}).value || '').trim();
  const body = { name: name, price: price || '0', min_qty: (minQ > 0 ? minQ : 1),
    unit: unit, related_skus: related, variants: variants, sku: sku, description: desc };
  // Пустой остаток означает «неограниченно», и при ПРАВКЕ его надо уметь
  // вернуть в это состояние, а не только задать числом.
  if (stockRaw !== '' || _SP_EDIT_PRID !== null) {
    body.stock_qty = stockRaw === '' ? '' : parseInt(stockRaw, 10);
  }
  const photoEl = document.getElementById('np_photo');
  const photo = photoEl && photoEl.files && photoEl.files[0];
  if (photo && photo.size > SP_PHOTO_MAX) { toast('Фото больше 5 МБ'); return; }
  try {
    let prid = _SP_EDIT_PRID;
    if (_SP_EDIT_PRID !== null) {
      await api('/api/miniapp/sales/product/' + _SP_EDIT_PRID,
        { method: 'PATCH', body: JSON.stringify(body) });
    } else {
      const r = await api('/api/miniapp/sales/persona/' + pid + '/product',
        { method: 'POST', body: JSON.stringify(body) });
      prid = r && r.product && r.product.id;
    }
    // Товар уже сохранён; фото — вторым шагом. Если оно не загрузилось,
    // товар не теряется, а владелец видит причину и ставит фото кнопкой 📷.
    let photoErr = '';
    if (photo && prid) {
      try { await _spUploadPhoto(prid, photo); } catch (e) { photoErr = errRu(e, 'Фото не загрузилось'); }
    }
    await _spRefreshProducts();
    const done = _SP_EDIT_PRID !== null ? '💾 Товар изменён' : '➕ Товар добавлен';
    toast(photoErr ? done + ', но фото не загрузилось: ' + photoErr : done + (photo ? ' с фото' : ''));
    _spEditReset();
  } catch (e) { toast(errRu(e, 'Ошибка')); }
}

// Карточка товара в одном окне: цена, описание, остаток, варианты и «с этим берут».
function spProduct(prid) {
  const pr = _spProds.find(x => x.id === prid);
  if (!pr) return;
  let vs = pr.variants;
  if (typeof vs === 'string') { try { vs = JSON.parse(vs); } catch (_) { vs = []; } }
  const vtxt = (Array.isArray(vs) ? vs : []).map(v => v.name + ':' + ((v.price_cents || 0) / 100)).join(', ');
  const rel = (pr.related_skus || '').split(',').map(x => x.trim()).filter(Boolean);
  let at = pr.attributes;
  if (typeof at === 'string') { try { at = JSON.parse(at); } catch (_) { at = {}; } }
  const ph = (at && at.photo) || '';
  _spPhInit = ph === 'upload' ? '' : ph;
  const f = (id, label, val, type) => '<div class="field"><label>' + label + '</label><input class="inp" id="' + id +
    '" type="' + (type || 'text') + '" value="' + esc(String(val == null ? '' : val)) + '"></div>';
  const chips = _spProds.filter(x => x.id !== prid).map(x => '<label class="chk-row"><input type="checkbox" class="pc_rel" value="' +
    esc(x.name) + '"' + (rel.includes(x.name) ? ' checked' : '') + '> ' + esc(x.name) + '</label>').join('');
  _spScreen('s-salesprod', '📦 ' + pr.name, '');
  push('s-salesprod');
  document.getElementById('s-salesprod-body').innerHTML =
    f('pc_name', 'Название', pr.name) + f('pc_price', 'Цена', ((pr.price_cents || 0) / 100).toFixed(2), 'number') +
    '<div class="field"><label>Описание</label><textarea class="inp" id="pc_desc" rows="3">' + esc(pr.description || '') + '</textarea></div>' +
    f('pc_stock', 'Остаток (пусто — без учёта)', pr.stock_qty, 'number') +
    f('pc_var', 'Варианты: название:цена через запятую', vtxt) +
    '<div class="field"><label>Фото: клиент увидит его, когда спросит о товаре</label>' +
    '<input type="file" id="pc_photo_file" aria-label="Фото товара с устройства" accept="' + SP_PHOTO_ACCEPT + '" onchange="spPhotoUp(' + prid + ',this)">' +
    '<div id="pc_ph_st" style="font-size:var(--fs-xs);color:var(--hint)">' + (ph === 'upload' ? '📷 Фото загружено' +
      (pr.photo_url ? '<br><img src="' + esc(pr.photo_url) + '" alt="" style="max-width:100%;max-height:180px;border-radius:8px">' : '') : '') + '</div>' +
    (ph ? '<button class="btn btn-s" id="pc_ph_del" style="margin-top:6px" onclick="spPhotoRemove(' + prid + ')">🗑 Убрать фото</button>' : '') +
    '</div>' +
    f('pc_photo', 'или ссылка https на фото', ph === 'upload' ? '' : ph) +
    (ph && ph !== 'upload' ? '<img src="' + esc(ph) + '" alt="" style="max-width:100%;max-height:180px;border-radius:8px">' : '') +
    '<div class="field"><label class="chk-row"><input type="checkbox" id="pc_in"' + (pr.in_stock ? ' checked' : '') + '> Есть в наличии</label></div>' +
    (chips ? '<div class="sec">С этим берут</div>' + chips : '') +
    '<button class="btn" style="width:100%;margin-top:10px" onclick="spSaveProduct(' + prid + ')">Сохранить</button>';
}

let _spPhInit = '';
async function spPhotoUp(prid, input) {
  const file = input.files && input.files[0], st = document.getElementById('pc_ph_st');
  if (!file) return;
  if (file.size > SP_PHOTO_MAX) { toast('Фото больше 5 МБ'); return; }
  st.textContent = 'Загружаю…';
  try {
    await _spUploadPhoto(prid, file);
    _spRefreshProducts().catch(() => {});
    st.innerHTML = '📷 Фото загружено<br><img src="' + URL.createObjectURL(file) + '" alt="" style="max-width:100%;max-height:180px;border-radius:8px">';
  } catch (e) { st.textContent = '⚠️ ' + errRu(e, 'Фото не загрузилось'); }
}

async function spPhotoRemove(prid) {
  if (!await askConfirm('Убрать фото у товара? Покупатели перестанут его видеть.')) return;
  try {
    await api('/api/miniapp/sales/product/' + prid, { method: 'PATCH', body: JSON.stringify({ photo: '' }) });
    _spPhInit = '';
    const st = document.getElementById('pc_ph_st'); if (st) st.textContent = 'Фото убрано';
    const b = document.getElementById('pc_ph_del'); if (b) b.remove();
    _spVal('pc_photo', '');
    await _spRefreshProducts();
    toast('Фото убрано');
  } catch (e) { toast(errRu(e, 'Ошибка')); }
}

async function spSaveProduct(prid) {
  const v = id => (document.getElementById(id).value || '').trim();
  const variants = v('pc_var') ? v('pc_var').split(',').map(x => {
    const [nm, pc] = x.split(':');
    return (nm || '').trim() ? { name: nm.trim(), price_cents: Math.round(parseFloat(pc || '0') * 100) || 0 } : null;
  }).filter(Boolean) : [];
  const related = [...document.querySelectorAll('.pc_rel:checked')].map(x => x.value).join(', ');
  try {
    await api('/api/miniapp/sales/product/' + prid, { method: 'PATCH', body: JSON.stringify({
      name: v('pc_name'), price: v('pc_price') || '0', description: v('pc_desc'), stock_qty: v('pc_stock'),
      variants: variants, related_skus: related, ...(v('pc_photo') !== _spPhInit ? { photo: v('pc_photo') } : {}), in_stock: document.getElementById('pc_in').checked }) });
    toast('Сохранено');
    back();
    const d = await api('/api/miniapp/sales/persona/' + _spCurrent.id);
    const el = document.getElementById('spProducts');
    if (el) el.innerHTML = _spRenderProducts(d.products || []);
  } catch (e) { toast(errRu(e, 'Ошибка')); }
}

async function spDelProduct(prid) {
  const pid = _spCurrent && _spCurrent.id;
  if (!await askConfirm('Удалить товар из каталога менеджера?')) return;
  try {
    await api('/api/miniapp/sales/product/' + prid, { method: 'DELETE' });
    const d = await api('/api/miniapp/sales/persona/' + pid);
    if (_spCurrent) _spCurrent._products = d.products || [];
    // Удалили ровно тот товар, который правим, — форма обязана выйти из
    // правки, иначе «Сохранить» ушло бы в несуществующий id.
    if (_SP_EDIT_PRID !== null && Number(_SP_EDIT_PRID) === Number(prid)) _spEditReset();
    document.getElementById('spProducts').innerHTML = _spRenderProducts(d.products || []);
  } catch (e) { toast(errRu(e, 'Ошибка')); }
}

async function spDelete(pid) {
  // window.confirm во встроенном браузере Telegram часто блокируется: диалог не
  // показывался, вызов возвращал false — и кнопка «Удалить» просто не работала.
  // askConfirm идёт через нативный диалог Telegram и падает на confirm только
  // там, где нативного нет.
  if (!await askConfirm('Удалить менеджера? Заказы сохранятся.')) return;
  try {
    await api('/api/miniapp/sales/persona/' + pid, { method: 'DELETE' });
    toast('Удалён');
    openSalesManager();
  } catch (e) { toast(errRu(e, 'Ошибка')); }
}

async function spTest(pid) {
  const out = document.getElementById('spTestOut');
  if (out) out.innerHTML = '<span style="color:var(--hint)">Проверяю ИИ…</span>';
  try {
    const r = await api('/api/miniapp/sales/persona/' + pid + '/test',
      { method: 'POST', body: '{}' });
    if (!out) return;
    const provs = (r.providers && r.providers.length)
      ? r.providers.join(', ') : '— нет —';
    if (r.ok) {
      out.innerHTML = '<div style="color:var(--accent)">✅ ИИ работает (' +
        esc(r.provider || '') + '/' + esc(r.model || '') + ')</div>' +
        '<div style="color:var(--hint);margin-top:4px">Провайдеры: ' + esc(provs) + '</div>' +
        '<div style="margin-top:6px;padding:8px;background:var(--bg2);border-radius:8px">' +
        esc(r.reply || '') + '</div>';
    } else {
      out.innerHTML = '<div style="color:var(--red)">⚠️ ИИ не отвечает</div>' +
        '<div style="color:var(--hint);margin-top:4px">Провайдеры: ' + esc(provs) + '</div>' +
        '<div style="margin-top:6px;padding:8px;background:rgba(248,113,113,.08);' +
        'border-radius:8px;color:var(--red)">' + esc(r.error || 'неизвестная ошибка') + '</div>';
    }
  } catch (e) {
    if (out) out.innerHTML = '<div style="color:var(--red)">' + esc(errRu(e)) + '</div>';
  }
}

let _spOrdersCache = [];

// Экспорт шёл из того, что лежит на экране, — то есть из первой страницы.
// В бухгалтерию уходили первые сто заказов, и файл не говорил, что он урезан.
// Теперь экспорт сам доходит до конца списка, а если не дошёл — говорит.
// Выгрузка идёт по ТОМУ ЖЕ срезу, что на экране. Раньше она начинала с
// отфильтрованной страницы в кэше, а догружала БЕЗ состояния и поиска: в файле
// оказывалась смесь отобранного с неотобранным, да ещё с повторами, и такой
// файл уносили в бухгалтерию как «заказы по срезу».
function _spOrdQuery() {
  return (SP_ORD_FILTER ? '&status=' + encodeURIComponent(SP_ORD_FILTER) : '')
    + (SP_ORD_Q ? '&q=' + encodeURIComponent(SP_ORD_Q) : '');
}

// Напоминание по одному счёту стоит на карточке заказа, но забытых счетов
// бывает десяток, и обойти их по одному — работа, которую никто не делает.
// Предпросмотр считает СЕРВЕР: сколько ждёт, скольким сегодня уже напоминали
// и скольким уйдёт сейчас. Сообщения уходят живым людям, поэтому цифры
// показываются ДО отправки, а не после.
async function spRemindAllUnpaid() {
  let d;
  try {
    d = await api('/api/miniapp/sales/orders/payment_reminders');
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось посчитать счета')); return; }
  const will = Number(d.will_send || 0);
  if (!will) {
    toast('ℹ️ ' + (Number(d.reminded_today || 0)
      ? 'По забытым счетам уже напоминали сегодня'
      : 'Забытых счетов нет — напоминать не о чем'));
    return;
  }
  let msg = 'Напомнить об оплате ' + num(will) + ' '
    + plural(will, 'покупателю', 'покупателям', 'покупателям') + '?\n\n'
    + 'Сообщение уйдёт от того же бота, что вёл заказ.';
  if (d.reminded_today) {
    msg += '\nЕщё ' + num(d.reminded_today) + ' пропустим: им сегодня уже напоминали.';
  }
  if (d.left) msg += '\nОстанется на следующий раз: ' + num(d.left) + '.';
  if (!await askConfirm(msg)) return;
  try {
    const r = await api('/api/miniapp/sales/orders/payment_reminders',
                        {method: 'POST', body: JSON.stringify({})});
    const parts = ['✅ Напомнили: ' + num(r.sent || 0)];
    if (r.failed) parts.push('не ушло: ' + num(r.failed));
    if (r.left) parts.push('осталось: ' + num(r.left));
    toast(parts.join(' · '));
    spOrders(null);
  } catch (e) { toast('⚠️ ' + errRu(e, 'Напоминания не ушли')); }
}

async function spExportOrdersCsv() {
  const out = document.getElementById('spCsvOut');
  const slice = (SP_ORD_FILTER ? (SP_ORD_STATUSES[SP_ORD_FILTER] || SP_ORD_FILTER) : '')
    + (SP_ORD_Q ? (SP_ORD_FILTER ? ', ' : '') + 'поиск «' + SP_ORD_Q + '»' : '');
  if (out) out.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint)">⏳ Собираю заказы'
    + (slice ? ' (' + esc(slice) + ')' : '') + '…</div>';
  let all = [], total = SP_ORD_TOTAL || 0, cut = false;
  try {
    let guard = 0;
    do {
      const d = await api('/api/miniapp/sales/orders?limit=500&offset=' + all.length
        + _spOrdQuery());
      const page = listOf(d, 'orders');
      total = totalOf(d, all.concat(page));
      if (!page.length) break;
      all = all.concat(page);
    } while (all.length < total && guard++ < 200);
  } catch (e) {
    cut = true;
  }
  if (all.length < total) cut = true;
  const rows = [['id', 'status', 'status_ru', 'customer', 'phone', 'items',
                 'total', 'currency', 'promo', 'note']];
  all.forEach(o => {
    let contact = o.contact;
    if (typeof contact === 'string') { try { contact = JSON.parse(contact); } catch (_) { contact = {}; } }
    let items = o.items;
    if (typeof items === 'string') { try { items = JSON.parse(items); } catch (_) { items = []; } }
    const itemsStr = (Array.isArray(items) ? items : []).map(it =>
      (it.name || '') + (it.qty > 1 ? ' x' + it.qty : '')).join('; ');
    rows.push([o.id, o.status || '', o.status_ru || '',
      o.customer_username ? '@' + o.customer_username : (o.customer_name || o.customer_chat_id),
      (contact && contact.phone) || '', itemsStr,
      ((o.total_cents || 0) / 100).toFixed(2), o.currency || 'USD', o.promo_code || '',
      o.note || '']);
  });
  const csv = rows.map(r => r.map(c => {
    const s = String(c == null ? '' : c);
    return /[",\n;]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
  }).join(',')).join('\n');
  if (out) {
    const note = cut
      ? '<div style="font-size:var(--fs-sm);color:var(--orange);margin-bottom:4px">⚠️ В файле '
        + num(all.length) + ' из ' + num(total) + ' заказов: остальные не загрузились, '
        + 'попробуйте ещё раз</div>'
      : '';
    out.innerHTML = note +
      '<div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:4px">' +
      'Скопируйте CSV · заказов: ' + num(all.length)
      + (slice ? ' · срез: ' + esc(slice) : ' · весь список') +
      '</div><textarea class="inp" rows="6" style="width:100%;font-family:monospace;font-size:var(--fs-xs)" ' +
      'onclick="this.select()">' + esc(csv) + '</textarea>';
  }
}

function spApplyPreset(key) {
  const preset = SP_PRESETS[key];
  if (!preset) return;
  for (const k in preset.fields) {
    const el = document.getElementById('f_' + k);
    if (!el) continue;
    const v = preset.fields[k];
    if (el.type === 'checkbox') el.checked = !!v;
    else el.value = v;
  }
  toast('Пресет применён — проверьте поля и сохраните');
}

async function spStats(pid) {
  const out = document.getElementById('spStatsOut');
  if (out) out.innerHTML = '<span style="color:var(--hint)">Считаю…</span>';
  try {
    const r = await api('/api/miniapp/sales/persona/' + pid + '/stats');
    const s = r.stats || {};
    if (!out) return;
    // Выручка приходит РАЗБИВКОЙ по валютам: у каждого заказа своя, и одно
    // «итого» из рублей с долларами — красивое и неверное число. Одно число
    // сервер даёт только когда валюта одна, и тогда оно идёт с её кодом:
    // голая «Выручка: 1250.00» не говорила даже, в чём она.
    const byCur = s.revenue_by_currency || [];
    const money = c => (Number(c || 0) / 100).toFixed(2);
    const cell = (label, val) =>
      '<div style="flex:1;min-width:90px;padding:8px;background:var(--bg2);border-radius:8px">' +
      '<div style="font-size:18px;font-weight:600">' + esc(String(val)) + '</div>' +
      '<div style="font-size:var(--fs-xs);color:var(--hint)">' + esc(label) + '</div></div>';
    let moneyCells = '';
    if (byCur.length === 1) {
      moneyCells = cell('Выручка, ' + byCur[0].currency, money(byCur[0].revenue_cents))
        + cell('Средний чек, ' + byCur[0].currency, money(byCur[0].avg_order_cents));
    } else if (byCur.length > 1) {
      moneyCells = byCur.map(c => cell('Выручка, ' + c.currency, money(c.revenue_cents))).join('');
    } else {
      moneyCells = cell('Выручка', '—');
    }
    out.innerHTML = '<div style="display:flex;gap:8px;flex-wrap:wrap">' +
      cell('Диалогов', s.dialogs_total || 0) +
      cell('Заказов', s.orders_confirmed || 0) +
      cell('Конверсия', (s.conversion_pct || 0) + '%') +
      moneyCells +
      cell('К оператору', s.handoffs || 0) +
      '</div>' + _spFunnel(r.funnel || {})
      // Суммы сделок складываются ПО ВАЛЮТАМ: одной суммы у разных валют нет.
      + (byCur.length > 1
          ? '<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:6px">'
            + 'Заказы в ' + byCur.length + ' валютах — одной суммы у них нет.</div>'
          : '');
  } catch (e) {
    if (out) out.innerHTML = '<div style="color:var(--red)">' + esc(errRu(e)) + '</div>';
  }
}

// Воронка по дням (только дни с движением) и по людям команды (services/sales_funnel).
function _spFunnel(f) {
  const days = (f.days || []).filter(d => d.dialogs || d.orders || d.paid);
  const ppl = f.people || [];
  if (!days.length && !ppl.length) return '';
  const row = c => '<tr>' + c.map(x => '<td style="padding:2px 6px">' + esc(String(x)) + '</td>').join('') + '</tr>';
  let h = '<div class="sec">За 14 дней: диалоги → заказы → оплаты</div><table style="font-size:var(--fs-xs)">' +
    row(['День', 'Диалоги', 'Заказы', 'Оплаты']) + days.map(d => row([d.day, d.dialogs, d.orders, d.paid])).join('') + '</table>';
  if (ppl.length) h += '<div class="sec">Кто вёл клиентов</div><table style="font-size:var(--fs-xs)">' +
    row(['Человек', 'Диалоги', 'Заказы']) + ppl.map(p => row([p.name, p.dialogs, p.orders])).join('') + '</table>';
  return h;
}

let _spChatHistory = [];
let _spChatPid = null;

function spChat(pid) {
  _spChatPid = pid;
  _spChatHistory = [];
  _spScreen('s-saleschat', '💬 Тест-чат с менеджером', '');
  push('s-saleschat');
  const body = document.getElementById('s-saleschat-body');
  body.innerHTML =
    '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 8px">' +
    'Тестовый диалог — как увидит клиент. Реальные заказы не создаются.</div>' +
    '<div id="spChatLog" style="min-height:200px;max-height:50vh;overflow-y:auto;' +
    'padding:8px;background:var(--bg2);border-radius:10px;margin-bottom:8px"></div>' +
    '<div style="display:flex;gap:8px">' +
    '<input type="text" id="spChatInput" placeholder="Написать сообщение…" class="inp" style="flex:1" ' +
    'onkeydown="if(event.key===\'Enter\')spChatSend()">' +
    '<button class="btn btn-p" onclick="spChatSend()">▶</button></div>' +
    '<div id="spChatEx"></div>' +
    '<button class="btn btn-s" style="width:100%;margin-top:8px;font-size:var(--fs-sm)" onclick="spChatReset()">🔄 Начать диалог заново</button>';
}

function spChatReset() {
  _spChatHistory = [];
  _spChatRender();
  txt('spChatEx', '');
  const inp = document.getElementById('spChatInput');
  if (inp) inp.focus();
}

// Пара «сообщение клиента → ответ» для i-й реплики менеджера: ближайшая
// реплика клиента перед ней. Удачный (или поправленный) ответ из тест-чата —
// лучший пример диалога, а раньше его приходилось перепечатывать в форму
// примеров руками.
function spChatPair(hist, i) {
  const a = hist[i];
  if (!a || a.role !== 'assistant') return null;
  for (let k = i - 1; k >= 0; k--) {
    if (hist[k].role === 'user') return { user_msg: hist[k].content, assistant_msg: a.content };
  }
  return null;
}

function spChatToExample(i) {
  const pair = spChatPair(_spChatHistory, i);
  const box = document.getElementById('spChatEx');
  if (!pair || !box) return;
  box.innerHTML = '<div style="margin-top:8px;padding:10px;background:var(--bg2);border-radius:10px">' +
    '<div style="font-size:var(--fs-sm);color:var(--hint);margin-bottom:4px">Пример для менеджера. Поправьте ответ, если нужно, — так он и будет отвечать.</div>' +
    '<div style="font-size:var(--fs-sm);margin-bottom:6px">👤 ' + esc(pair.user_msg) + '</div>' +
    '<textarea id="spChatExA" rows="3" class="inp" style="width:100%;resize:vertical">' + esc(pair.assistant_msg) + '</textarea>' +
    '<div style="display:flex;gap:6px;margin-top:6px">' +
    '<button class="btn btn-p" style="flex:1;font-size:var(--fs-sm)" id="spChatExBtn" onclick="spChatSaveExample(' + Number(i) + ')">💾 Сохранить пример</button>' +
    '<button class="btn btn-s" style="font-size:var(--fs-sm)" onclick="txt(\'spChatEx\',\'\')">Отмена</button></div></div>';
  box.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

async function spChatSaveExample(i) {
  const pair = spChatPair(_spChatHistory, i);
  const a = ((document.getElementById('spChatExA') || {}).value || '').trim();
  if (!pair || !a) { toast('Ответ пустой'); return; }
  const btn = document.getElementById('spChatExBtn');
  if (btn) btn.disabled = true;
  try {
    await api('/api/miniapp/sales/persona/' + _spChatPid + '/example',
      { method: 'POST', body: JSON.stringify({ user_msg: pair.user_msg, assistant_msg: a }) });
    toast('📌 Пример сохранён');
    txt('spChatEx', '');
  } catch (e) {
    toast('⚠️ ' + errRu(e, 'Не удалось сохранить пример'));
    if (btn) btn.disabled = false;
  }
}

function _spChatRender() {
  const log = document.getElementById('spChatLog');
  if (!log) return;
  log.innerHTML = _spChatHistory.map((m, i) => {
    const mine = m.role === 'user';
    const save = !mine && spChatPair(_spChatHistory, i)
      ? '<div style="margin:2px 0 0 4px"><span class="sec-btn" style="font-size:var(--fs-xs)" role="button" tabindex="0" onclick="spChatToExample(' + i + ')">📌 В примеры</span></div>' : '';
    return '<div style="display:flex;flex-direction:column;align-items:' + (mine ? 'flex-end' : 'flex-start') + ';margin:4px 0">' +
      '<div style="max-width:80%;padding:7px 10px;border-radius:12px;white-space:pre-wrap;' +
      'background:' + (mine ? 'var(--btn-solid)' : 'var(--bg)') + ';color:' + (mine ? 'var(--btn-text)' : 'var(--fg)') + '">' +
      esc(m.content) + '</div>' + ((m.why || []).length ? '<div style="max-width:80%;margin:2px 0 0 4px;' +
      'font-size:var(--fs-xs);color:var(--hint)">' + m.why.map(esc).join('<br>') + '</div>' : '') + save + '</div>';
  }).join('');
  log.scrollTop = log.scrollHeight;
}

async function spChatSend() {
  const inp = document.getElementById('spChatInput');
  if (!inp) return;
  const text = (inp.value || '').trim();
  if (!text) return;
  inp.value = '';
  _spChatHistory.push({ role: 'user', content: text });
  _spChatRender();
  const log = document.getElementById('spChatLog');
  const typing = document.createElement('div');
  typing.style.cssText = 'color:var(--hint);font-size:var(--fs-sm);padding:4px';
  typing.textContent = 'печатает…';
  if (log) { log.appendChild(typing); log.scrollTop = log.scrollHeight; }
  try {
    const r = await api('/api/miniapp/sales/persona/' + _spChatPid + '/chat',
      { method: 'POST', body: JSON.stringify({ text: text, history: _spChatHistory.slice(0, -1).map(m => ({ role: m.role, content: m.content })) }) });
    _spChatHistory.push({ role: 'assistant', content: r.reply || '—', why: r.why || [] });
    _spChatRender();
  } catch (e) {
    if (typing) typing.remove();
    toast(errRu(e, 'Ошибка'));
  }
}

// Заказы приходили одной страницей по сто: сотый заказ был последним, который
// владелец мог увидеть, и экспорт CSV уходил в бухгалтерию такой же урезанный.
// Потолок стоял в значении по умолчанию движка (`list_orders(..., limit=100)`),
// а не в тексте ручки, поэтому в запросе его было не видно.
let SP_ORD_ROWS = [], SP_ORD_OFFSET = 0, SP_ORD_TOTAL = 0;
// Подписи состояний приходят С СЕРВЕРА (bot_sales_persona.ORDER_STATUSES):
// своя копия словаря печатала машинное слово всему, чего в ней не было.
let SP_ORD_STATUSES = {}, SP_ORD_FILTER = '', SP_ORD_Q = '';

async function spOrdersMore() {
  SP_ORD_OFFSET = SP_ORD_ROWS.length;
  await spOrders(null, true);
}

// Срез по состоянию. Открытых заказов бывает десяток среди сотен выполненных,
// и без него «что ещё не отгружено» приходилось искать прокруткой.
async function spOrdFilter(st) {
  SP_ORD_FILTER = st || '';
  await spOrders(null);
}

// Найти заказ по покупателю, заметке или номеру. Номер — главный способ назвать
// заказ: владелец видит «#128» в тосте и в переписке с клиентом.
async function spOrdSearch() {
  const el = document.getElementById('spOrdQ');
  SP_ORD_Q = (el && el.value || '').trim();
  await spOrders(null);
  const again = document.getElementById('spOrdQ');
  if (again) { again.value = SP_ORD_Q; again.focus(); }
}

// Перевести заказ в другое состояние. Список закрытый и приходит с сервера,
// поэтому экран не может предложить то, чего база не примет.
async function spOrdSetStatus(oid) {
  const opts = Object.keys(SP_ORD_STATUSES).map(k => ({value: k, label: SP_ORD_STATUSES[k]}));
  if (!opts.length) { toast('⚠️ Список состояний не загрузился — обновите экран'); return; }
  const pick = await askChoice('Новое состояние заказа #' + oid, opts);
  if (!pick) return;
  try {
    await api('/api/miniapp/sales/order/' + oid, {
      method: 'PATCH', body: JSON.stringify({status: pick})});
    toast('✅ ' + (SP_ORD_STATUSES[pick] || pick));
    SP_ORD_OFFSET = 0;
    await spOrders(null);
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось сменить состояние')); }
}

// Заметка владельца к заказу: куда везти, что обещали, чем закончился звонок.
async function spOrdNote(oid) {
  const cur = (SP_ORD_ROWS.find(o => String(o.id) === String(oid)) || {}).note || '';
  const txtv = await askPrompt('Заметка к заказу #' + oid, cur);
  if (txtv === null) return;
  try {
    await api('/api/miniapp/sales/order/' + oid, {
      method: 'PATCH', body: JSON.stringify({note: txtv})});
    toast('✅ Заметка сохранена');
    SP_ORD_OFFSET = 0;
    await spOrders(null);
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось сохранить заметку')); }
}

async function spOrders(pid, keep) {
  if (typeof pid === 'string' && pid.indexOf('set:') === 0) {
    const [, oid, to] = pid.split(':');
    if (to === 'cancelled' && !await askConfirm('Отменить заказ №' + oid + '? Клиент получит сообщение об отмене.')) return;
    try {
      const r = await api('/api/miniapp/sales/order/' + oid, { method: 'PATCH', body: JSON.stringify({ status: to }) });
      toast(r.customer_notified ? 'Готово, клиент получил сообщение' : 'Статус изменён');
    } catch (e) { toast(errRu(e, 'Статус не сменился: обновите список')); return; }
    const b = document.getElementById('s-salesorders-body');
    SP_ORD_ROWS = []; SP_ORD_OFFSET = 0;
    return spOrders(b ? b.dataset.st || '' : '', true);
  }
  if (!keep) {
    _spScreen('s-salesorders', '📦 Заказы', () => spOrders(document.getElementById('s-salesorders-body').dataset.st || ''));
    push('s-salesorders');
  }
  if (!keep || typeof pid === 'string') { SP_ORD_ROWS = []; SP_ORD_OFFSET = 0; SP_ORD_TOTAL = 0; }
  const body = document.getElementById('s-salesorders-body');
  if (typeof pid === 'string') body.dataset.st = pid;
  const flt = body.dataset.st || '';
  if (!keep) body.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/sales/orders?limit=100&offset=' + SP_ORD_OFFSET
      + (SP_ORD_FILTER ? '&status=' + encodeURIComponent(SP_ORD_FILTER) : '')
      + (SP_ORD_Q ? '&q=' + encodeURIComponent(SP_ORD_Q) : ''));
    SP_ORD_STATUSES = (d && d.statuses) || SP_ORD_STATUSES;
    const stCount = (d && d.status_counts) || {};
    const _page = listOf(d, 'orders');
    SP_ORD_ROWS = SP_ORD_OFFSET ? SP_ORD_ROWS.concat(_page) : _page;
    SP_ORD_TOTAL = totalOf(d, SP_ORD_ROWS);
    const orders = SP_ORD_ROWS;
    // Чипы состояний строятся ДО проверки на пустоту: пустой срез — это ответ
    // «в этом состоянии заказов нет», и выйти из него должно быть чем.
    const search = '<div style="display:flex;gap:6px;margin-bottom:8px">'
      + '<input id="spOrdQ" class="inp" style="flex:1 1 auto;padding:8px;font-size:var(--fs-md)"'
      + ' placeholder="Покупатель, заметка или #номер" value="' + escJs(SP_ORD_Q) + '"'
      + ' onkeydown="if(event.key===\'Enter\')spOrdSearch()">'
      + '<button class="btn btn-s" style="padding:8px 10px;font-size:var(--fs-md)" onclick="spOrdSearch()">🔍</button>'
      + '</div>';
    const chips = '<div class="seg" style="margin-bottom:8px">'
      + ['', ...Object.keys(SP_ORD_STATUSES)].map(k =>
          '<div class="seg-i' + (SP_ORD_FILTER === k ? ' on' : '') + '"'
          + ' onclick="spOrdFilter(\'' + escJs(k) + '\')" role="button" tabindex="0">'
          + esc(k ? SP_ORD_STATUSES[k] : 'Все')
          + ((k ? stCount[k] : Object.keys(stCount).reduce((a, x) => a + (stCount[x] || 0), 0))
              ? ' <b>' + num(k ? stCount[k]
                  : Object.keys(stCount).reduce((a, x) => a + (stCount[x] || 0), 0)) + '</b>'
              : '')
          + '</div>').join('')
      + '</div>';
    if (!orders.length) {
      body.innerHTML = search + chips + '<div style="text-align:center;color:var(--hint);padding:30px">'
        + (SP_ORD_Q ? 'По запросу «' + esc(SP_ORD_Q) + '» заказов нет'
          : SP_ORD_FILTER ? 'В этом состоянии заказов нет' : 'Заказов пока нет') + '</div>';
      return;
    }
    _spOrdersCache = orders;
    // Итог в заголовке — чтобы число было видно ДО прокрутки; «показано N из M»
    // говорит сама кнопка «Показать ещё» внизу списка.
    // Сколько в этих заказах денег — по валютам среза. «Двенадцать заказов» не
    // отвечает на вопрос, ради которого на экран и заходят.
    const sums = (d && d.sums) || [];
    const sumLine = sums.length
      ? ' · ' + sums.map(c => (Number(c.cents || 0) / 100).toFixed(2) + ' ' + esc(c.currency)).join(' · ')
      : '';
    body.innerHTML = search + chips
      + '<div style="color:var(--hint);font-size:var(--fs-sm);margin-bottom:6px">Заказов: '
      + num(SP_ORD_TOTAL) + sumLine + '</div>' +
      '<button class="btn btn-s" style="width:100%;margin-bottom:10px" ' +
      'onclick="spExportOrdersCsv()">⬇️ Экспорт CSV</button>' +
      '<button class="btn btn-s" style="width:100%;margin-bottom:10px" ' +
      'onclick="spRemindAllUnpaid()">💳 Напомнить об оплате по забытым счетам</button>' +
      '<div id="spCsvOut"></div>' + orders.map(o => {
      let contact = o.contact;
      if (typeof contact === 'string') { try { contact = JSON.parse(contact); } catch (_) { contact = {}; } }
      let items = o.items;
      if (typeof items === 'string') { try { items = JSON.parse(items); } catch (_) { items = []; } }
      const phone = (contact && contact.phone) ? ' · 📞 ' + esc(contact.phone) : '';
      const total = ((o.total_cents || 0) / 100).toFixed(2) + ' ' + (o.currency || 'USD');
      const who = o.customer_username ? '@' + esc(o.customer_username)
                : esc(o.customer_name || (o.customer_chat_id ? 'chat ' + o.customer_chat_id : 'Покупатель без имени'));
      const itemsLine = (Array.isArray(items) && items.length)
        ? '<div class="row-val">🛒 ' + esc(items.map(it =>
            (it.name || '') + (it.qty > 1 ? ' ×' + it.qty : '')).join(', ')) + '</div>'
        : '';
      const noteLine = o.note
        ? '<div class="row-val" style="white-space:normal;color:var(--hint)">📝 ' + esc(o.note) + '</div>'
        : '';
      return '<div class="row"><div class="row-body">' +
        '<div class="row-name">#' + o.id + ' · ' + who + '</div>' +
        '<div class="row-val">' + esc(o.status_ru || o.status || '') + ' · ' + total + phone + '</div>' +
        itemsLine + noteLine +
        ((contact && (contact.name || contact.address))
          ? '<div class="row-val">' + esc([contact.name, contact.address].filter(Boolean).join(' · ')) + '</div>'
          : '') +
        '<div style="display:flex;gap:6px;margin-top:6px">' +
          '<button class="btn btn-s" style="flex:1;padding:5px 8px;font-size:var(--fs-sm);min-width:0"'
          + ' onclick="spOrdSetStatus(' + Number(o.id) + ')">🔄 Состояние</button>' +
          '<button class="btn btn-s" style="flex:1;padding:5px 8px;font-size:var(--fs-sm);min-width:0"'
          + ' onclick="spOrdNote(' + Number(o.id) + ')">📝 Заметка</button>' +
        '</div>' +
        // Счёт по заказу — как «📄 Счёт» под уведомлением в боте (services/crm_invoice).
        '<button class="ui-btn" onclick="openTicketLink(\'/api/miniapp/sales/order/' + Number(o.id) + '/invoice.docx\')">📄 Счёт</button>' +
        // Счёт выставлен, а денег нет — и напомнить было некому: бот своё
        // отработал. Кнопка только на таких заказах, чтобы её наличие само
        // отвечало на вопрос «ждём ли мы по нему оплату».
        // Напоминание уже уходило сегодня — вместо кнопки время: сервер
        // второй раз его не отправит, и живая кнопка была бы обещанием.
        (_spAwaitsPayment(o) && o.reminded_at
          ? '<div class="li-sub wrap" style="padding:4px 0 0">✅ Напомнили об оплате '
            + esc(dt(o.reminded_at)) + ' · следующее напоминание можно завтра</div>'
          : '') +
        (_spAwaitsPayment(o) && !o.reminded_at
          ? '<button class="ui-btn" onclick="spOrdRemindPayment(' + Number(o.id) + ')">'
            + '⏰ Напомнить об оплате</button>'
          : '') +
        '</div></div>';
    }).join('') + moreBtn(orders.length, SP_ORD_TOTAL, 'spOrdersMore()');
  } catch (e) {
    // errHtml всегда даёт кнопку выхода; своя вёрстка ошибки оставляла
    // экран без единой кнопки, а таббар на подэкране скрыт.
    body.innerHTML = errHtml(errRu(e, 'Ошибка'), 'spOrders(' + JSON.stringify(pid) + ')');
  }
}

// ── Журнал ответов ИИ клиентам ──────────────────────────────────────────────────
// Что продавец и правило «AI-ответ» написали клиентам, какие ответы задержала
// проверка цен и скидок, и оценка владельца «хорошо / плохо». Сводка сверху —
// доля плохих среди оценённых и задержка: по ним видно, стало ли лучше после
// правки персоны. Бэкенд — services/ai_quality.py, /api/miniapp/sales/ai-*.
let SP_AI_ROWS = [], SP_AI_TOTAL = 0, SP_AI_ONLY = '';
const SP_AI_GUARD = { price: '💲 цена не из прайса', discount: '🏷 скидка сверх лимита',
                      injection: '🛡 попытка сменить правила' };
const SP_AI_TASK = { customer: 'ответы клиентам', background: 'выжимки диалогов',
                     assistant: 'помощник' };

async function spAiJournal(only, keep) {
  if (!keep) {
    _spScreen('s-salesai', '📋 Ответы ИИ клиентам', ()=>spAiJournal(SP_AI_ONLY));
    push('s-salesai');
    SP_AI_ROWS = []; SP_AI_TOTAL = 0;
    SP_AI_ONLY = only || '';
  }
  const body = document.getElementById('s-salesai-body');
  if (!keep) body.innerHTML = _spinnerHtml;
  try {
    const q = '/api/miniapp/sales/ai-journal?limit=30&offset=' + SP_AI_ROWS.length +
      (SP_AI_ONLY ? '&only=' + SP_AI_ONLY : '');
    const [d, s, u] = await Promise.all([
      api(q),
      keep ? Promise.resolve(null) : api('/api/miniapp/sales/ai-quality?days=7'),
      keep ? Promise.resolve(null) : api('/api/miniapp/sales/ai-usage?days=7'),
    ]);
    const page = listOf(d, 'items');
    SP_AI_ROWS = SP_AI_ROWS.concat(page);
    SP_AI_TOTAL = totalOf(d, SP_AI_ROWS);
    if (s) _spAiSummary = _spAiSummaryHtml(s, u);
    _spAiRender();
  } catch (e) {
    body.innerHTML = errHtml(errRu(e, 'Ошибка'), 'spAiJournal(SP_AI_ONLY)');
  }
}

let _spAiSummary = '';

function _spAiSummaryHtml(s, u) {
  const cell = (label, val) =>
    '<div style="flex:1;min-width:90px;padding:8px;background:var(--bg2);border-radius:8px">' +
    '<div style="font-size:18px;font-weight:600">' + esc(String(val)) + '</div>' +
    '<div style="font-size:var(--fs-xs);color:var(--hint)">' + esc(label) + '</div></div>';
  const bad = (s.bad_share === null || s.bad_share === undefined) ? '—'
    : Math.round(s.bad_share * 100) + '%';
  const guards = (s.guard_price || 0) + (s.guard_discount || 0);
  let usage = '';
  const days = (u && u.days) || [];
  if (days.length) {
    const byTask = {};
    days.forEach(r => { byTask[r.task] = (byTask[r.task] || 0) + (r.calls || 0); });
    usage = '<div style="font-size:var(--fs-sm);color:var(--hint);margin:6px 2px 0">Обращений к ИИ за 7 дней: ' +
      Object.keys(byTask).map(t => esc(SP_AI_TASK[t] || t) + ' — ' + num(byTask[t])).join(', ') +
      '</div>';
  }
  const t = (u && u.today) || {};
  const lim = (x, label) => {
    if (!x || x.limit === null || x.limit === undefined) return '';
    const used = x.used || 0;
    const warn = used >= x.limit ? ' style="color:var(--danger,#d33)"' : '';
    return '<div' + warn + '>' + esc(label) + ': ' + num(used) + ' из ' + num(x.limit) +
      (used >= x.limit ? ' — лимит исчерпан, ИИ молчит до завтра' : '') + '</div>';
  };
  const limits = lim(t.customer, 'Ответы клиентам сегодня') + lim(t.other, 'Помощник и фон сегодня');
  if (limits) {
    usage += '<div style="font-size:var(--fs-sm);color:var(--hint);margin:6px 2px 0">Лимит тарифа ' +
      esc(String(u.plan || '')) + ':' + limits + '</div>';
  }
  const f = s.funnel || {};
  const pct = v => (v === null || v === undefined) ? '—' : Math.round(v * 100) + '%';
  const funnel = f.dialogs ?
    '<div style="font-size:var(--fs-sm);color:var(--hint);padding:10px 2px 6px">Продажи за 7 дней</div>' +
    '<div style="display:flex;gap:8px;flex-wrap:wrap">' +
    cell('Диалогов', f.dialogs) +
    cell('Без оператора', pct(f.resolved_without_operator)) +
    cell('Заказов подтверждено', (f.confirmed || 0) + (f.paid ? ' · оплачено ' + f.paid : '')) +
    cell('Диалог → заказ', pct(f.conversion)) +
    '</div>' : '';
  return '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 6px">За 7 дней</div>' +
    '<div style="display:flex;gap:8px;flex-wrap:wrap">' +
    cell('Ответов', s.replies || 0) +
    cell('Плохих из оценённых', bad) +
    cell('Задержано проверкой', guards) +
    cell('Ответ, 9 из 10 быстрее', s.latency_p90_ms ? (s.latency_p90_ms / 1000).toFixed(1) + ' с' : '—') +
    '</div>' + funnel + usage;
}

function _spAiRender() {
  const body = document.getElementById('s-salesai-body');
  if (!body) return;
  const tab = (key, label) =>
    '<button class="btn ' + (SP_AI_ONLY === key ? 'btn-p' : 'btn-s') + '" style="flex:1" ' +
    'onclick="spAiJournal(\'' + key + '\')">' + label + '</button>';
  let h = _spAiSummary +
    '<div style="display:flex;gap:6px;margin:12px 0 8px">' +
    tab('', 'Все') + tab('bad', '👎 Плохие') + tab('guard', '🛡 Проверка') + '</div>';
  if (!SP_AI_ROWS.length) {
    h += '<div style="text-align:center;color:var(--hint);padding:30px">' +
      (SP_AI_ONLY ? 'Таких ответов нет' : 'ИИ пока никому не отвечал') + '</div>';
    body.innerHTML = h;
    return;
  }
  h += SP_AI_ROWS.map(r => {
    const when = r.created_at ? dt(r.created_at) : '';
    const guard = r.guard ? '<div class="row-val" style="color:var(--red)">' +
      esc(SP_AI_GUARD[r.guard] || r.guard) +
      (r.guard_detail && r.guard !== 'injection' ? ': ' + esc(r.guard_detail) : '') +
      '</div>' : '';
    const rate = (v, ico) =>
      '<button class="btn ' + (r.rating === v ? 'btn-p' : 'btn-s') + '" style="padding:4px 10px" ' +
      'onclick="spAiRate(' + r.id + ',' + (r.rating === v ? 'null' : v) + ')">' + ico + '</button>';
    return '<div class="row"><div class="row-body">' +
      '<div class="row-val">' + esc(when) + (r.source === 'auto_reply' ? ' · правило «AI-ответ»' : '') + '</div>' +
      '<div class="row-name" style="white-space:pre-wrap">🙋 ' + esc(r.user_text || '') + '</div>' +
      '<div style="white-space:pre-wrap;margin:4px 0">🤖 ' + esc(r.reply || '') + '</div>' +
      guard +
      '<div style="display:flex;gap:6px;margin-top:6px">' + rate(1, '👍') + rate(-1, '👎') + '</div>' +
      '</div></div>';
  }).join('') + moreBtn(SP_AI_ROWS.length, SP_AI_TOTAL, 'spAiJournal(SP_AI_ONLY, true)');
  body.innerHTML = h;
}

async function spAiRate(id, rating) {
  try {
    await api('/api/miniapp/sales/ai-journal/' + id + '/rate',
      { method: 'POST', body: JSON.stringify({ rating: rating }) });
    const row = SP_AI_ROWS.find(r => r.id === id);
    if (row) row.rating = rating;
    _spAiRender();
  } catch (e) {
    toast(errRu(e, 'Оценка не сохранилась'));
  }
}


// ── Быстрый запуск точки ────────────────────────────────────────────────────────
// Готовность, прайс списком, «О бизнесе» из описания и копия точки
// (бэкенд — services/sales_setup.py, маршруты — services/mini_app_sales_setup.py).
async function spLoadReadiness(pid) {
  const box = document.getElementById('spReady');
  if (!box) return;
  try {
    const d = await api('/api/miniapp/sales/persona/' + pid + '/readiness');
    box.innerHTML = (d.items || []).map(i =>
      '<div class="row"><div class="row-ico">' + (i.ok === true ? '✅' : i.ok === false ? '⚠️' : '💡') + '</div>' +
      '<div class="row-body"><div class="row-val">' + esc(i.text) + '</div></div></div>'
    ).join('') + (d.ready
      ? '<div style="font-size:var(--fs-sm);color:var(--hint);padding:4px 2px">Точка готова принимать клиентов.</div>'
      : '');
  } catch (e) {
    box.innerHTML = '<div style="font-size:var(--fs-sm);color:var(--hint)">' +
      esc(errRu(e, 'Не удалось проверить готовность')) + '</div>';
  }
}

async function spPrice(step) {
  const money = (c, cur) => ((c || 0) / 100).toFixed(2) + ' ' + esc(cur || 'USD');
  if (step === 1) {
    const pid = _spCurrent && _spCurrent.id;
    const out = document.getElementById('spPriceOut');
    const text = (document.getElementById('spPriceText').value || '').trim();
    if (!text) { toast('Вставьте прайс'); return; }
    out.innerHTML = _spinnerHtml;
    try {
      const d = await api('/api/miniapp/sales/persona/' + pid + '/price/preview',
        { method: 'POST', body: JSON.stringify({ text: text }) });
      const df = d.diff || {}, cur = d.currency;
      if (!d.rows) {
        out.innerHTML = '<div style="color:var(--hint)">Не нашёл ни одной строки «название — цена».</div>';
        return;
      }
      let h = '<div class="row-val">Новых: ' + (df.new || []).length + ' · новая цена: ' +
        (df.changed || []).length + ' · без изменений: ' + (df.same || 0) + '</div>';
      h += (df.new || []).slice(0, 30).map(r =>
        '<div class="row-val">➕ ' + esc(r.name) + ' — ' + money(r.price_cents, cur) + '</div>').join('');
      h += (df.changed || []).slice(0, 30).map(c =>
        '<div class="row-val">✏️ ' + esc(c.name) + ': ' + money(c.old, cur) + ' → ' +
        money(c.new, cur) + '</div>').join('');
      if ((df.missing || []).length) {
        h += '<label style="display:flex;gap:8px;align-items:center;margin:8px 0">' +
          '<input type="checkbox" id="spPriceHide"> Скрыть товары, которых нет в списке (' +
          df.missing.length + '): ' + esc(df.missing.slice(0, 5).map(m => m.name).join(', ')) +
          (df.missing.length > 5 ? '…' : '') + '</label>';
      }
      if ((d.skipped || []).length) {
        h += '<div style="font-size:var(--fs-sm);color:var(--hint)">Не понял строк: ' +
          d.skipped.length + ' (например: ' + esc(d.skipped[0]) + ')</div>';
      }
      h += '<button class="btn btn-p" style="width:100%;margin-top:8px" onclick="spPrice(2)">Применить</button>';
      out.innerHTML = h;
    } catch (e) { out.innerHTML = errHtml(errRu(e, 'Ошибка'), 'spPrice(1)'); }
  }
  else if (step === 2) {
    const pid = _spCurrent && _spCurrent.id;
    const text = (document.getElementById('spPriceText').value || '').trim();
    const hide = !!(document.getElementById('spPriceHide') || {}).checked;
    try {
      const d = await api('/api/miniapp/sales/persona/' + pid + '/price/apply',
        { method: 'POST', body: JSON.stringify({ text: text, hide_missing: hide }) });
      toast('Прайс обновлён: новых ' + d.added + ', новая цена у ' + d.updated +
        (d.hidden ? ', скрыто ' + d.hidden : ''));
      back();
      openPersonaEditor(pid);
    } catch (e) { toast(errRu(e, 'Ошибка')); }
  }
  else {
    const pid = _spCurrent && _spCurrent.id;
    if (!pid) return;
    _spScreen('s-salesprice', '📋 Прайс списком', '');
    push('s-salesprice');
    document.getElementById('s-salesprice-body').innerHTML =
      '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 8px">' +
      'Вставьте прайс: по строке на товар, «Название — цена», или строки таблицы ' +
      '(Название;Цена;Ед.). Сначала покажу, что изменится.</div>' +
      '<textarea id="spPriceText" class="inp" rows="10" style="width:100%" ' +
      'placeholder="Пицца Маргарита — 450&#10;Кофе латте — 180"></textarea>' +
      '<button class="btn btn-p" style="width:100%;margin-top:8px" onclick="spPrice(1)">Проверить</button>' +
      '<div id="spPriceOut" style="margin-top:10px"></div>';
  }
}
async function spAuto(step) {
  if (step === 1) {
    const labels = { company_name: 'Название', company_about: 'О компании',
      product_knowledge: 'Что продаём', pricing_policy: 'Цены и скидки',
      order_rules: 'Заказ и доставка', greeting: 'Приветствие', work_start: 'Начало работы',
      work_end: 'Конец работы', work_days: 'Рабочие дни' };
    const pid = _spCurrent && _spCurrent.id;
    const out = document.getElementById('spAutoOut');
    const text = (document.getElementById('spAutoText').value || '').trim();
    out.innerHTML = _spinnerHtml;
    try {
      const d = await api('/api/miniapp/sales/persona/' + pid + '/autofill',
        { method: 'POST', timeoutMs: 120000, body: JSON.stringify({ text: text }) });
      _spCurrent._autofill = { fields: d.fields || {}, faq: d.faq || [] };
      if (d.note) toast(d.note);
      const keys = Object.keys(_spCurrent._autofill.fields);
      if (!keys.length && !_spCurrent._autofill.faq.length) {
        out.innerHTML = '<div style="color:var(--hint)">ИИ ничего не нашёл в описании. Добавьте подробностей.</div>';
        return;
      }
      out.innerHTML = keys.map(k =>
        '<div class="row"><div class="row-body"><div class="row-name">' + esc(labels[k] || k) +
        '</div><div class="row-val">' + esc(_spCurrent._autofill.fields[k]) + '</div></div></div>').join('') +
        _spCurrent._autofill.faq.map(f =>
          '<div class="row"><div class="row-body"><div class="row-name">❓ ' + esc(f.q) +
          '</div><div class="row-val">' + esc(f.a) + '</div></div></div>').join('') +
        '<button class="btn btn-p" style="width:100%;margin-top:8px" onclick="spAuto(2)">Применить</button>';
    } catch (e) { out.innerHTML = errHtml(errRu(e, 'Ошибка'), 'spAuto(1)'); }
  }
  else if (step === 2) {
    const pid = _spCurrent && _spCurrent.id;
    if (!_spCurrent._autofill) return;
    try {
      const d = await api('/api/miniapp/sales/persona/' + pid + '/autofill/apply',
        { method: 'POST', body: JSON.stringify(_spCurrent._autofill) });
      toast('Заполнено полей: ' + d.fields + ', вопросов в базе: ' + d.faq);
      back();
      openPersonaEditor(pid);
    } catch (e) { toast(errRu(e, 'Ошибка')); }
  }
  else {
    const pid = _spCurrent && _spCurrent.id;
    if (!pid) return;
    _spCurrent._autofill = null;
    _spScreen('s-salesauto', '✨ О бизнесе своими словами', '');
    push('s-salesauto');
    document.getElementById('s-salesauto-body').innerHTML =
      '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 8px">' +
      'Опишите, что продаёте, кому, где, часы работы, доставку и оплату. ИИ разложит ' +
      'это по полям и частым вопросам — вы увидите результат и решите, применять ли.</div>' +
      '<textarea id="spAutoText" class="inp" rows="8" style="width:100%"></textarea>' +
      '<button class="btn btn-p" style="width:100%;margin-top:8px" onclick="spAuto(1)">Разобрать</button>' +
      '<div id="spAutoOut" style="margin-top:10px"></div>';
  }
}
async function spCopy(step) {
  if (step === 1) {
    const pid = _spCurrent && _spCurrent.id;
    const name = (document.getElementById('spCloneName').value || '').trim();
    const bot = document.getElementById('spCloneBot').value || null;
    if (!name) { toast('Назовите новую точку'); return; }
    try {
      const d = await api('/api/miniapp/sales/persona/' + pid + '/clone',
        { method: 'POST', body: JSON.stringify({ name: name, bot_id: bot }) });
      toast('Копия готова');
      back();
      openPersonaEditor(d.persona.id);
    } catch (e) { toast(errRu(e, 'Ошибка')); }
  }
  else {
    const p = _spCurrent;
    if (!p || !p.id) return;
    _spScreen('s-salesclone', '📑 Копия точки', '');
    push('s-salesclone');
    const opts = '<option value="">Без бота (назначу потом)</option>' + (_spBots || []).map(b =>
      '<option value="' + esc(String(b.bot_id)) + '">@' + esc(b.username || String(b.bot_id)) +
      '</option>').join('');
    document.getElementById('s-salesclone-body').innerHTML =
      '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 8px">' +
      'Скопирую настройки, прайс, базу знаний, примеры, доставку и промокоды. ' +
      'Потом поменяйте то, что у новой точки своё: прайс, адрес, часы.</div>' +
      '<input type="text" id="spCloneName" class="inp" style="width:100%;margin-bottom:8px" ' +
      'placeholder="Название новой точки" value="' + esc((p.name || '') + ' (копия)') + '">' +
      '<select id="spCloneBot" class="inp" style="width:100%;margin-bottom:8px">' + opts + '</select>' +
      '<button class="btn btn-p" style="width:100%" onclick="spCopy(1)">Создать копию</button>';
  }
}

// ── Сеть магазинов по городам ────────────────────────────────────────────────────
// ES-модуль mini_app/shop_network.js грузится по нажатию «🌐 Сеть магазинов».
async function spNetwork(p) {
  try { (await import(new URL('shop_network.js', document.baseURI))).openNetwork(p && p.id ? p : null); }
  catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось открыть экран')); }
}

// ── Главный экран продаж (services/sales_home.py) ──────────────────────────────
// Что ждёт владельца сейчас, как идёт неделя, менеджеры и инструменты — одним
// экраном. arg: пусто — открыть; 'go:<куда>' — переход по тревоге или плитке.
async function spHome(arg) {
  if (arg && arg.indexOf('go:') === 0) {
    const to = arg.slice(3);
    if (to === 'inbox') return openInbox(true);
    // Диалоги, переданные человеку: взять, вернуть боту, ответить — ES-модуль sales_desk.js.
    if (to === 'desk') return import(new URL('sales_desk.js', document.baseURI)).then(m => m.openSalesDesk(), e => toast('⚠️ ' + errRu(e)));
    if (to === 'journal') return spAiJournal();
    if (to === 'knowledge') return spKb();
    if (to === 'team') return spTeam();
    if (to === 'forecast') return openPurchaseForecast();
    if (to === 'market') return spMarket();
    if (to === 'network') return spNetwork();
    if (to === 'infragram') return import(new URL('sales_network.js', document.baseURI)).then(m => m.openSalesNetwork(), e => toast('⚠️ ' + errRu(e)));
    if (to.indexOf('orders') === 0) return spOrders(to.slice(7));
    if (to === 'manager') {
      const p = (_spCurrent && _spCurrent._home || []).find(x => !x.is_active || !x.bot_id);
      return p ? openPersonaEditor(p.id) : spWiz(0);
    }
    return;
  }
  _spScreen('s-sales', '💰 Продажи', () => spHome());
  push('s-sales');
  const body = document.getElementById('s-sales-body');
  body.innerHTML = _spinnerHtml;
  try {
    const [d, bots, shops, rules, best, links] = await Promise.all([
      api('/api/miniapp/sales/home'),
      api('/api/miniapp/bots?limit=' + BOT_PICK_LIMIT).catch(() => ({ bots: [] })),
      // Магазины до сих пор жили только в боте: витрина есть, а ссылки на неё
      // в приложении не было. Сбой списка магазинов не роняет весь экран.
      api('/api/miniapp/sales/shops').catch(() => null),
      // Правила словами (изобретение №27) жили только в скрытой команде бота.
      api('/api/miniapp/word_rules').catch(() => null),
      // Ответы, после которых клиент купил (изобретение №26) — тоже только в боте.
      api('/api/miniapp/best_answers').catch(() => null),
      // Сторож подключений (№30): что сломано и сколько клиентов на этом ждёт.
      api('/api/miniapp/link_watch').catch(() => null),
    ]);
    window._spShops = shops;
    window._spRules = rules;
    window._spBest = best;
    window._spLinks = links;
    _spBots = bots.bots || [];
    _spCurrent = { _home: d.personas || [] };
    if (!(d.personas || []).length) {
      body.innerHTML = '<div class="ui-empty" style="padding:24px 8px;text-align:center">' +
        '<div style="font-size:40px">🧑‍💼</div>' +
        '<div style="font-size:var(--fs-lg);font-weight:600;margin:8px 0">ИИ-менеджер продаж</div>' +
        '<div style="color:var(--hint);margin-bottom:16px">Отвечает клиентам в вашем боте, называет ' +
        'цены из прайса, принимает заказы и передаёт сложные вопросы людям. Запуск займёт ' +
        'пять коротких шагов.</div>' +
        '<button class="btn btn-p" style="width:100%" onclick="spWiz(0)">Запустить менеджера</button></div>';
      return;
    }
    const money = (c, cur) => num(Math.round((c || 0) / 100)) + (cur ? ' ' + esc(cur) : '');
    const pct = v => v == null ? '—' : Math.round(v * 100) + '%';
    const tile = (lbl, val, sub, go) => '<div class="ui-stat" onclick="spHome(\'go:' + go + '\')">' +
      '<div class="ui-stat-lbl">' + lbl + '</div><div class="ui-stat-val">' + val + '</div>' +
      '<div class="ui-stat-sub">' + (sub || '') + '</div></div>';
    const n = d.now || {}, w = d.week || {}, r = d.revenue || {};
    let h = '';
    for (const a of d.alerts || []) {
      h += '<div class="ui-alert ' + (a.key === 'ai' || a.key === 'handoffs' ? 'is-high' : 'is-medium') +
        '" onclick="spHome(\'go:' + esc(a.go) + '\')" style="cursor:pointer"><div class="ui-alert-body">' +
        '<div class="ui-alert-title">' + esc(a.text) + '</div></div><span class="chev">›</span></div>';
    }
    if (!(d.alerts || []).length) {
      h += '<div class="ui-alert"><div class="ui-alert-body"><div class="ui-alert-title">' +
        '✅ Всё под контролем: срочного ничего нет</div></div></div>';
    }
    h += spLinksHtml(window._spLinks);
    h += '<div class="sec">Заказы сейчас</div><div class="ui-stats">' +
      tile('🆕 Новые', num(n.new || 0), 'бот собирает данные', 'orders:new') +
      tile('✅ Подтверждены', num(n.confirmed || 0), n.stuck ? n.stuck + ' без движения' : 'ждут отправки', 'orders:confirmed') +
      tile('🚚 В пути', num(n.shipping || 0), '', 'orders:shipping') +
      tile('💵 Выручка, 7 дней', money(r.cents, r.currency), num(r.orders || 0) + ' заказов', 'orders') +
      '</div>';
    if (w.dialogs) {
      h += '<div class="sec">Неделя</div><div class="ui-stats">' +
        tile('🤖 Бот довёл сам', pct(w.self_share), num(w.dialogs) + ' диалогов', 'journal') +
        tile('🎯 Диалог → заказ', pct(w.conversion), 'оплачено ' + pct(w.paid_share), 'orders') +
        '</div>';
    }
    if ((d.demand || []).length) {
      h += '<div class="sec">Чего у вас просят, а в прайсе нет</div>' + d.demand.map(x =>
        '<div class="row"><div class="row-body"><div class="row-name">' + esc(x.phrase) + '</div>' +
        '<div class="row-val">' + num(x.people) + ' чел. за 30 дней' +
        (x.waiting ? ' · ждут: ' + num(x.waiting) : '') +
        (x.price_cents ? ' · готовы платить до ' + money(x.price_cents, '') : '') +
        '</div></div></div>').join('') +
      '<div style="color:var(--hint);font-size:var(--fs-sm);margin:4px 2px 8px">Добавьте товар в прайс, ' +
        'и тем, кто ждёт, менеджер напишет сам один раз.</div>';
    }
    if ((d.steps || []).length) {
      // Совет приезжает строкой или объектом {text|title|label}: объект,
      // склеенный со строкой, печатался на экране как «[object Object]».
      const _advice = v => (v && typeof v === 'object')
        ? oneOf(v.text, v.title, v.label, v.name) : oneOf(v);
      h += '<div class="sec">Что улучшить</div>' + d.steps
        .map(_advice).filter(Boolean).map((s, i) =>
        '<div class="row"><div class="row-ico">' + (i + 1) + '</div><div class="row-body">' +
        '<div class="row-val" style="white-space:normal">' + esc(s) + '</div></div></div>').join('');
    }
    if ((d.recent || []).length) {
      h += '<div class="sec">Последние заказы</div>' + d.recent.map(o =>
        '<div class="row tap" onclick="spOrders(0)"><div class="row-body"><div class="row-name">№' + o.id +
        (o.name ? ' · ' + esc(o.name) : '') + '</div><div class="row-val">' + esc(o.status_label) +
        (o.total_cents ? ' · ' + money(o.total_cents, o.currency) : '') +
        (o.bot ? ' · @' + esc(o.bot) : '') + '</div></div><span class="chev">›</span></div>').join('');
    }
    h += spShopsHtml(window._spShops);
    h += spRulesHtml(window._spRules);
    h += spBestHtml(window._spBest);
    h += '<div class="sec">Менеджеры</div>' + d.personas.map(p =>
      '<div class="row tap" onclick="openPersonaEditor(' + p.id + ')"><div class="row-ico">' +
      esc(p.avatar_emoji || '🧑‍💼') + '</div><div class="row-body"><div class="row-name">' + esc(p.name) +
      '</div><div class="row-val">' + (p.bot_id ? '@' + esc(p.bot_username || String(p.bot_id)) :
        '<span style="color:var(--red)">не назначен боту</span>') +
      ' · товаров: ' + num(p.products || 0) +
      (p.is_active ? '' : ' · <span style="color:var(--red)">выключен</span>') +
      '</div></div><span class="chev">›</span></div>').join('') +
      '<button class="btn btn-s" style="width:100%;margin:6px 0 4px" onclick="spWiz(0)">➕ Новый менеджер</button>';
    const tool = (ico, lbl, go) => '<button class="btn btn-s" style="flex:1 1 45%" onclick="spHome(\'go:' +
      go + '\')">' + ico + ' ' + lbl + '</button>';
    h += '<div class="sec">Инструменты</div><div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:20px">' +
      tool('👥', 'Команда', 'team') +
      tool('📚', 'База знаний' + (n.kb_pending ? ' (' + n.kb_pending + ')' : ''), 'knowledge') +
      tool('📋', 'Ответы ИИ', 'journal') + tool('🔮', 'Прогноз', 'forecast') +
      tool('🌍', 'Спрос города', 'market') + tool('🌐', 'Сеть магазинов', 'network') +
      tool('🔎', 'Сеть Infragram', 'infragram') +
      '<button class="btn btn-s" style="flex:1 1 45%" onclick="spRivalAsk()">🧾 «А там дешевле»</button>'
      + '<button class="btn btn-s" style="flex:1 1 45%" onclick="spQuarter()">🏪 Торговый квартал</button>'
      + '<button class="btn btn-s" style="flex:1 1 45%" onclick="spQuality()">🔎 Контролёр качества</button>'
      + '<button class="btn btn-s" style="flex:1 1 45%" onclick="spSecret()">🤫 Мои тайные круги</button>'
      + '<button class="btn btn-s" style="flex:1 1 45%" onclick="spVoice()">🎧 Голосовые клиентов</button>'
      + '<button class="btn btn-s" style="flex:1 1 45%" onclick="spDemand()">📈 Что ищут и не находят</button>'
      + '</div><div id="sp-rival"></div>';
    body.innerHTML = h;
  } catch (e) {
    body.innerHTML = errHtml(errRu(e, 'Ошибка'), 'spHome()');
  }
}

// ── Журнал контролёра качества (services/sales_qc.py) ────────────────────────
// Выводы складывались в базу и не читались НИКЕМ: уходило одно утреннее
// сообщение, и история пропадала. Судьба исправления приходит с сервера:
// «ждёт одобрения» — это не «исправлено».
async function spQuality(act) {
  if (!act) {
    _spScreen('s-quality', '🔎 Контролёр качества', () => spQuality('re'));
    push('s-quality');
  }
  const body = document.getElementById('s-quality-body');
  body.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/sales/quality');
    body.innerHTML = spQualityHtml(d);
  } catch (e) {
    body.innerHTML = errHtml(errRu(e, 'Ошибка'), 'spQuality(\'re\')');
  }
}

function spQualityHtml(d) {
  const rows = (d && d.rows) || [];
  const when = iso => { const t = new Date(iso); return isNaN(t) ? '' :
    String(t.getDate()).padStart(2, '0') + '.' + String(t.getMonth() + 1).padStart(2, '0'); };
  if (!rows.length) return '<div class="ui-empty" style="padding:12px 0;color:var(--hint)">'
    + 'За две недели контролёр проблем не нашёл. Разбор идёт раз в сутки по '
    + 'закончившимся диалогам.</div>';
  return '<div style="color:var(--hint);font-size:var(--fs-sm);margin-bottom:8px">'
    + (d.counts || []).map(c => esc(c.label) + ': ' + num(c.n)).join(' · ') + '</div>'
    + rows.map(r => '<div class="row"><div class="row-ico">🔎</div><div class="row-body">'
      + '<div class="row-name">' + esc(r.label) + '</div>'
      + '<div class="row-val">' + esc(when(r.at)) + ' · клиент ' + esc(r.client)
      + (r.reason ? ' · ' + esc(r.reason) : '') + '</div>'
      + (r.fix ? '<div class="row-val">' + esc(r.fix) + '</div>' : '')
      + '</div></div>').join('');
}
// ── Голос клиента в работу (services/voice_to_work.py, №21) ──────────────────
// Выключатель жил ОДНОЙ кнопкой в меню продавца в боте: узнать в мини-аппе,
// расшифровываются ли голосовые, было негде. Расход распознавания идёт в счёт
// тарифа, и экран говорит это прямо, а не мелким шрифтом.
async function spVoice(act) {
  if (!act) {
    _spScreen('s-voice', '🎧 Голосовые клиентов', () => spVoice('re'));
    push('s-voice');
  }
  const body = document.getElementById('s-voice-body');
  body.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/sales/voice');
    body.innerHTML = spVoiceHtml(d);
  } catch (e) {
    body.innerHTML = errHtml(errRu(e, 'Ошибка'), 'spVoice(\'re\')');
  }
}

async function spVoiceSet(on) {
  const body = document.getElementById('s-voice-body');
  if (body) body.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/sales/voice',
      {method: 'POST', body: JSON.stringify({on: !!on})});
    if (body) body.innerHTML = spVoiceHtml(d);
    toast(on ? '🎧 Голосовые будут расшифровываться' : 'Расшифровка выключена');
  } catch (e) {
    if (body) body.innerHTML = errHtml(errRu(e, 'Не сохранилось'), 'spVoice(\'re\')');
  }
}

function spVoiceHtml(d) {
  const on = !!(d && d.enabled);
  return '<div class="row"><div class="row-ico">' + (on ? '🟢' : '⚪') + '</div>'
    + '<div class="row-body"><div class="row-name">'
    + (on ? 'Расшифровка включена' : 'Расшифровка выключена')
    + '</div><div class="row-val">' + esc((d && d.note) || '') + '</div></div></div>'
    + '<div class="row"><div class="row-body"><div class="row-val">'
    + esc((d && d.cost) || '') + '</div></div></div>'
    + '<button class="btn btn-s" style="width:100%;margin-top:12px" onclick="spVoiceSet('
    + (on ? 'false' : 'true') + ')">' + (on ? '⏸ Выключить' : '▶️ Включить') + '</button>';
}

// ── Вечерняя распродажа остатков (services/evening_sale.py, №13) ─────────────
// В боте она включалась одной кнопкой: час начала не спрашивали (всегда 19:00
// по UTC), а ушло ли хоть одно предложение, владелец не узнавал нигде. Цену
// назначает он сам: потолок скидки живёт в настройках магазина, и пока он
// нулевой, экран говорит это прямо, а не делает вид, что всё работает.
async function spEvening(act) {
  const pid = _spCurrent && _spCurrent.id;
  if (!pid) { toast('Сначала сохраните менеджера'); return; }
  if (!act) {
    _spScreen('s-evening', '🌙 Вечерняя распродажа', () => spEvening('re'));
    push('s-evening');
  }
  const body = document.getElementById('s-evening-body');
  body.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/sales/evening/' + pid);
    window._spEvening = d;
    body.innerHTML = spEveningHtml(d);
  } catch (e) {
    body.innerHTML = errHtml(errRu(e, 'Ошибка'), 'spEvening(\'re\')');
  }
}

async function spEveningSave(enabled, hour) {
  const pid = _spCurrent && _spCurrent.id;
  if (!pid) return;
  const body = document.getElementById('s-evening-body');
  if (body) body.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/sales/evening/' + pid,
      {method: 'POST', body: JSON.stringify({enabled: !!enabled, from_hour: hour})});
    window._spEvening = d;
    if (body) body.innerHTML = spEveningHtml(d);
    toast(enabled ? '🌙 Распродажа включена' : 'Распродажа выключена');
  } catch (e) {
    if (body) body.innerHTML = errHtml(errRu(e, 'Не сохранилось'), 'spEvening(\'re\')');
  }
}

async function spEveningHour() {
  const d = window._spEvening || {};
  const picked = await askPrompt('С какого часа начинать (0–' + num(d.last_hour || 23) + ', по UTC)',
    {type: 'number', value: String(d.from_hour != null ? d.from_hour : 19)});
  if (picked === null) return;
  const hour = parseInt(picked, 10);
  if (!(hour >= 0 && hour <= (d.last_hour || 23))) {
    toast('Час — число от 0 до ' + num(d.last_hour || 23));
    return;
  }
  spEveningSave(!!d.enabled, hour);
}

function spEveningHtml(d) {
  const st = (d && d.stats) || {};
  const on = !!(d && d.enabled);
  let h = '<div style="color:var(--hint);font-size:var(--fs-sm);margin-bottom:10px">'
    + esc((d && d.rule) || '') + '</div>';
  if (d && d.note) {
    h += '<div class="row"><div class="row-ico">⚠️</div><div class="row-body">'
      + '<div class="row-val">' + esc(d.note) + '</div></div></div>';
  }
  h += '<div class="row"><div class="row-body">'
    + '<div class="row-name">Потолок скидки</div>'
    + '<div class="row-val">' + num(d.cap_percent || 0) + '% — ваш, из настроек магазина. '
    + 'Скидка растёт к ночи от ' + num(d.min_percent || 5) + '%, но выше потолка не поднимется.'
    + '</div></div></div>'
    + '<div class="row"><div class="row-body">'
    + '<div class="row-name">Начало</div>'
    + '<div class="row-val">' + num(d.from_hour != null ? d.from_hour : 19) + ':00 по UTC'
    + (d.zone ? ' — это ' + num(d.from_hour_local) + ':00 у вас (' + esc(d.zone) + ')' : '')
    + '</div></div></div>'
    + '<div class="row"><div class="row-body">'
    + '<div class="row-name">Остатки в наличии</div>'
    + '<div class="row-val">' + num(d.leftovers || 0) + '</div></div></div>'
    + '<div class="row"><div class="row-body">'
    + '<div class="row-name">Что ушло за ' + num(st.days || 7) + ' дней</div>'
    + '<div class="row-val">предложений: ' + num(st.offers || 0)
    + ' · людей: ' + num(st.people || 0) + ' · сегодня: ' + num(st.today || 0)
    + (st.best_percent ? ' · наибольшая скидка: ' + num(st.best_percent) + '%' : '')
    + '</div></div></div>'
    + '<div style="display:flex;gap:8px;flex-wrap:wrap;margin:12px 0">'
    + '<button class="btn btn-s" style="flex:1 1 45%" onclick="spEveningHour()">🕗 Сменить час</button>'
    + '<button class="btn btn-s" style="flex:1 1 45%" onclick="spEveningSave('
    + (on ? 'false' : 'true') + ', ' + num(d.from_hour != null ? d.from_hour : 19) + ')">'
    + (on ? '⏸ Выключить' : '▶️ Включить') + '</button></div>';
  return h;
}

// ── Мои тайные круги (services/sales_secret.py) ──────────────────────────────
// Круг запускается строкой «@бот тихо …» в ЧУЖОМ чате: ушли из того чата — и
// судьба круга терялась. Здесь видно ровно то, что видит сам чат: сколько
// ответило и чем кончилось. Чей-либо ответ не показывается НИКОГДА, и для
// «тайного совпадения» — тоже: его знают только двое.
// ── Незакрытый спрос сети (services/demand_map.py, изобретение №12) ─────────
// Эти слова сеть слышала каждый день, а показывала одной суточной сводкой в
// бот и только продавцам первых трёх недель. Экран разделяет два вывода,
// которые в сводке выглядели одинаково: «этого нет ни у кого — закупить» и
// «это у вас есть, но вас не нашли».
async function spDemand(act) {
  if (!act) {
    _spScreen('s-demand', '📈 Что ищут и не находят', () => spDemand('re'));
    push('s-demand');
  }
  const body = document.getElementById('s-demand-body');
  body.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/sales/demand?days=' + (window._SPD_DAYS || 7));
    body.innerHTML = spDemandHtml(d);
  } catch (e) {
    body.innerHTML = errHtml(errRu(e, 'Ошибка'), 'spDemand(\'re\')');
  }
}

function spDemandDays(days) {
  window._SPD_DAYS = Number(days) || 7;
  spDemand('re');
}

function spDemandHtml(d) {
  const rows = (d && d.rows) || [];
  const seg = UI.segmented([{value: '7', label: '7 дней'}, {value: '30', label: '30 дней'},
    {value: '90', label: '90 дней'}], String(d && d.days || 7), 'spDemandDays');
  if (!rows.length) return seg + '<div class="ui-empty" style="padding:12px 0;color:var(--hint)">'
    + 'За ' + num((d && d.days) || 7) + ' дн. сеть не слышала запросов без ответа. '
    + 'Это не значит, что спроса нет: пишутся только те запросы, под которые '
    + 'товара не нашлось ни у кого.</div>';
  const have = rows.filter(r => r.have).length;
  return seg + rows.map(r => '<div class="row"><div class="row-ico">'
      + (r.have ? '🟡' : '🛒') + '</div><div class="row-body">'
      + '<div class="row-name">' + esc(r.word) + '</div>'
      + '<div class="row-val">искали ' + num(r.asks) + ' '
      + plural(r.asks, 'раз', 'раза', 'раз')
      + (r.have ? ' · у вас такое есть — значит, вас не нашли'
                : ' · у вас такого нет') + '</div>'
      + '</div></div>').join('')
    + (have && d.in_search === false
      ? '<div class="lst-more-note">Показ ваших товаров в поиске сети выключен — '
        + 'по этим запросам вас и не могли найти.</div>' : '')
    + (have && d.hidden_products
      ? '<div class="lst-more-note">Выключенных товаров или без остатка: '
        + num(d.hidden_products) + '. Поиск показывает только активные и в наличии.</div>'
      : '')
    + '<div style="color:var(--hint);font-size:var(--fs-sm);margin-top:10px">'
    + esc((d && d.note) || '') + '</div>';
}

async function spSecret(act) {
  if (!act) {
    _spScreen('s-secret', '🤫 Мои тайные круги', () => spSecret('re'));
    push('s-secret');
  }
  const body = document.getElementById('s-secret-body');
  body.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/sales/secret');
    body.innerHTML = spSecretHtml(d);
  } catch (e) {
    body.innerHTML = errHtml(errRu(e, 'Ошибка'), 'spSecret(\'re\')');
  }
}

function spSecretHtml(d) {
  const rows = (d && d.rows) || [];
  const when = iso => { const t = new Date(iso); return isNaN(t) ? '' :
    String(t.getDate()).padStart(2, '0') + '.' + String(t.getMonth() + 1).padStart(2, '0'); };
  if (!rows.length) return '<div class="ui-empty" style="padding:12px 0;color:var(--hint)">'
    + 'Вы ещё не запускали кругов. Наберите в любом чате «@' + esc((d && d.bot) || 'бот')
    + ' тихо ужин: пицца 800, суши 1500» — каждый ответит боту лично, а чат увидит '
    + 'только то, что подошло всем.</div>';
  return rows.map(r => '<div class="row"><div class="row-ico">'
      + (r.kind === 'match' ? '🤐' : '🤫') + '</div><div class="row-body">'
      + '<div class="row-name">' + esc(r.title) + '</div>'
      + '<div class="row-val">' + esc(r.kind_label) + ' · ' + esc(when(r.at))
      + ' · ответили: ' + num(r.answered)
      + (r.open && !r.enough ? ' (итог — от ' + num(d.min_people) + ')' : '') + '</div>'
      + '<div class="row-val">' + (r.open
        ? 'Идёт' + (r.closes_at ? ', закроется ' + esc(when(r.closes_at)) : '')
        : esc(r.outcome)) + '</div>'
      + '</div></div>').join('')
    + '<div style="color:var(--hint);font-size:var(--fs-sm);margin-top:10px">'
    + esc(d.note || '') + '</div>';
}

// ── Смена по прогнозу (services/shift_plan.py, №34) ──────────────────────────
// Отрезки смены и подписи часов считает сервис: склеит часы экран — и бот с
// мини-аппом начнут предлагать разные смены. Предел человека тут ИЗМЕРЕННЫЙ,
// а не норма из воздуха, и нехватка людей говорится прямо.
function spShiftPlanHtml(data) {
  if (data === null) return '';
  const days = (data && data.days) || [];
  let h = '<div class="sec">Смена по прогнозу</div>';
  if (!days.length) {
    if (!data.reason) return '';
    return h + '<div class="ui-empty" style="padding:12px 0;color:var(--hint)">'
      + esc(data.reason) + '</div>';
  }
  h += '<div style="color:var(--hint);font-size:var(--fs-sm);margin:0 2px 6px">'
    + 'Считаю по ' + num(data.weeks) + ' прошлым неделям. Один человек у вас '
    + 'вытягивал до ' + num(data.capacity) + ' диалогов в час — это ваш же '
    + 'измеренный предел, не норма из воздуха.</div>';
  h += days.map(d => '<div class="row"><div class="row-body">'
    + '<div class="row-name">' + esc(d.name) + '</div>'
    + d.spans.map(sp => '<div class="row-val">' + esc(sp.span) + ' — '
        + num(sp.need) + ' чел.'
        + (sp.short ? '<span style="color:var(--red)"> (не хватает '
            + num(sp.short) + ')</span>' : '') + '</div>').join('')
    + '</div></div>').join('');
  if (data.short_hours) h += '<div style="color:var(--hint);font-size:var(--fs-sm);margin:6px 2px 0">'
    + 'В команде ' + num(data.team) + ' чел., и в ' + num(data.short_hours)
    + ' часах недели этого по прогнозу мало. Людей поровну я не делю, чтобы не '
    + 'прятать нехватку.</div>';
  return h + '<div style="color:var(--hint);font-size:var(--fs-sm);margin:6px 2px 0">'
    + esc(data.note) + '</div>';
}
// ── Прайс по фото полки (services/shelf_catalog.py, №11) ─────────────────────
// Модель называет ТОЛЬКО предметы: цены она не выдумывает. Позиции заводятся
// выключенными и с нулевой ценой — такой товар не продаётся ни при каком
// стечении обстоятельств, пока цену не поставит владелец.
async function spShelf(act) {
  const pid = _spCurrent && _spCurrent.id;
  if (!pid) { toast('Сначала сохраните менеджера'); return; }
  if (act === 'pick') {
    const inp = document.getElementById('spShelfFile');
    if (inp) inp.click();
    return;
  }
  if (act === 'prices') return _spShelfPrices(pid);
  if (!act) {
    _spScreen('s-shelf', '📷 Прайс по фото полки', () => spShelf('re'));
    push('s-shelf');
  }
  const body = document.getElementById('s-shelf-body');
  body.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/sales/shelf/' + pid);
    body.innerHTML = spShelfHtml(d);
  } catch (e) {
    body.innerHTML = errHtml(errRu(e, 'Ошибка'), 'spShelf(\'re\')');
  }
}

function spShelfHtml(d, reason) {
  const rows = (d && d.waiting) || [];
  let h = '<div style="color:var(--hint);font-size:var(--fs-sm);margin-bottom:10px">'
    + 'Снимите полку или витрину одним кадром. ИИ назовёт только товары — цены он '
    + 'не выдумывает. Позиции заведутся выключенными, пока вы не поставите цену: '
    + 'товар без цены клиентам не показывается.</div>'
    + '<input type="file" id="spShelfFile" accept="image/*" style="display:none" '
    + 'onchange="spShelfSend(this)">'
    + '<button class="btn btn-p" style="width:100%" onclick="spShelf(\'pick\')">📷 Выбрать фото полки</button>'
    + '<div id="spShelfOut"></div>';
  if (reason) h += '<div class="ui-empty" style="padding:12px 0;color:var(--hint)">'
    + esc(reason) + '</div>';
  if (!rows.length) return h;
  h += '<div class="sec">Ждут цену: ' + num(rows.length) + '</div>'
    + rows.map((r, i) => '<div class="row"><div class="row-body"><div class="row-name">'
      + esc(r.name) + '</div></div>'
      + '<input type="number" class="inp sp-shelf-price" data-name="' + esc(r.name)
      + '" placeholder="Цена" style="width:92px" min="0" step="1"></div>').join('')
    + '<button class="btn btn-p" style="width:100%;margin-top:8px" onclick="spShelf(\'prices\')">'
    + 'Поставить цены и включить</button>';
  return h;
}

async function spShelfSend(input) {
  const f = input && input.files && input.files[0];
  if (input) input.value = '';
  if (!f) return;
  if (f.size > 8 * 1024 * 1024) { toast('Фото больше 8 МБ'); return; }
  const pid = _spCurrent && _spCurrent.id;
  const out = document.getElementById('spShelfOut');
  if (out) out.innerHTML = _spinnerHtml;
  const fd = new FormData();
  fd.append('file', f, f.name || 'shelf.jpg');
  try {
    const d = await api('/api/miniapp/sales/shelf/' + pid + '/photo',
      { method: 'POST', body: fd });
    const box = document.getElementById('s-shelf-body');
    if (box) box.innerHTML = spShelfHtml(d, d.reason);
    if ((d.added || []).length) toast('Новых позиций: ' + d.added.length);
  } catch (e) {
    if (out) out.innerHTML = errHtml(errRu(e, 'Фото не разобрано'), 'spShelf(\'re\')');
  }
}

async function _spShelfPrices(pid) {
  const prices = [...document.querySelectorAll('.sp-shelf-price')]
    .map(el => ({ name: el.dataset.name, price_cents: Math.round(Number(el.value || 0) * 100) }))
    .filter(p => p.price_cents > 0);
  if (!prices.length) { toast('Поставьте цену хотя бы одной позиции'); return; }
  if (!await askConfirm('Включить позиций: ' + prices.length + '? Они станут видны клиентам.')) return;
  try {
    const d = await api('/api/miniapp/sales/shelf/' + pid + '/prices',
      { method: 'POST', body: JSON.stringify({ prices: prices }) });
    toast('Включено позиций: ' + d.priced);
    const box = document.getElementById('s-shelf-body');
    if (box) box.innerHTML = spShelfHtml(d);
  } catch (e) { toast(errRu(e, 'Цены не поставились')); }
}
// ── Чужие контакты в ответах (services/leak_guard.py, №32) ───────────────────
// Сторож НИЧЕГО не блокирует: сообщения клиентам уходили как обычно, а
// сотрудники о правиле предупреждены заранее. Поэтому экран говорит прямо, что
// это повод спросить человека, а не доказательство увода.
function spLeaksHtml(data) {
  if (data === null) return '';
  const rows = (data && data.rows) || [];
  if (!rows.length) return '';
  const when = iso => { const t = new Date(iso); return isNaN(t) ? '' :
    String(t.getDate()).padStart(2, '0') + '.' + String(t.getMonth() + 1).padStart(2, '0'); };
  return '<div class="sec">Чужие контакты в ответах · ' + num(data.days) + ' дн.</div>'
    + rows.slice(0, 10).map(r =>
      '<div class="row"><div class="row-ico">🛡</div><div class="row-body">'
      + '<div class="row-name">' + esc(r.name) + '</div>'
      + '<div class="row-val">' + esc(when(r.at)) + ' · клиент '
      + esc(r.client || '—') + ' · ' + esc((r.found || []).join(', '))
      + (r.pushy ? ' · звал писать напрямую' : '') + '</div></div></div>').join('')
    + '<div style="color:var(--hint);font-size:var(--fs-sm);margin:6px 2px 0">'
    + esc(data.note) + '</div>';
}
// ── Торговый квартал (services/trade_quarter.py, №50) ─────────────────────────
// Передача покупателя — это ТЕКСТ со ссылкой, который владелец отправляет сам:
// отсюда покупателю и соседу не уходит ничего.
async function spQuarter(act) {
  if (act === 'join') {
    const said = await askPrompt('В какой квартал вступить?',
      { placeholder: 'Левый берег, шины' });
    if (!said) return;
    try {
      await api('/api/miniapp/sales/quarter/join', { quarter: said });
      toast('Вы в квартале');
    } catch (e) { toast(errRu(e, 'Вступить не вышло')); return; }
  } else if (act === 'leave') {
    if (!await askConfirm('Выйти из квартала? Ваша витрина перестанет в нём участвовать, и соседей видно не будет.')) return;
    try {
      await api('/api/miniapp/sales/quarter/leave', {});
      toast('Вы вышли из квартала');
    } catch (e) { toast(errRu(e, 'Выйти не вышло')); return; }
  } else if (act === 'find') {
    const want = await askPrompt('Какого товара нет?',
      { placeholder: 'есть резина R16' });
    if (!want) return;
    const box = document.getElementById('s-quarter-find');
    if (box) box.innerHTML = _spinnerHtml;
    try {
      const r = await api('/api/miniapp/sales/quarter/search', { want: want });
      if (box) box.innerHTML = spQuarterOffersHtml(r);
    } catch (e) {
      if (box) box.innerHTML = errHtml(errRu(e, 'Поиск не вышел'), 'spQuarter(\'find\')');
    }
    return;
  }
  if (!act) {
    _spScreen('s-quarter', '🏪 Торговый квартал', () => spQuarter('re'));
    push('s-quarter');
  }
  const body = document.getElementById('s-quarter-body');
  body.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/sales/quarter');
    let h = '<div style="color:var(--hint);font-size:var(--fs-sm);margin-bottom:10px">'
      + esc(d.hint) + '</div>';
    if (!d.quarter) {
      h += '<button class="btn btn-s" style="width:100%" onclick="spQuarter(\'join\')">🏪 Вступить в квартал</button>';
    } else {
      h += '<div class="row"><div class="row-body"><div class="row-name">«' + esc(d.quarter) + '»</div>'
        + '<div class="row-val">витрин соседей, кроме вашей: ' + num(d.members) + '</div></div></div>'
        + '<button class="btn btn-s" style="width:100%;margin:8px 0" onclick="spQuarter(\'find\')">🔎 Найти соседа с товаром</button>'
        + '<div id="s-quarter-find"></div>'
        + '<button class="btn btn-s" style="width:100%;margin-top:14px" onclick="spQuarter(\'leave\')">Выйти из квартала</button>';
    }
    body.innerHTML = h;
  } catch (e) {
    body.innerHTML = errHtml(errRu(e, 'Ошибка'), 'spQuarter(\'re\')');
  }
}

function spQuarterOffersHtml(r) {
  const offers = (r && r.offers) || [];
  // Пустой квартал не выдаём за сеть и чужой товар не выдумываем.
  if (!offers.length) return '<div class="ui-empty" style="padding:12px 0;color:var(--hint)">'
    + 'Соседа с этим товаром нет. Предлагаем только тех, у кого он в наличии и с ценой.</div>';
  const money = (c, cur) => num(Math.round((c || 0) / 100)) + (cur ? ' ' + esc(cur) : '');
  // Текст для покупателя готовит сервер; кладём его рядом, а не в onclick:
  // в разметку чужое название товара подставлять нельзя.
  window._spQuarterTexts = offers.map(o => o.hand_over || '');
  return offers.map((o, i) =>
    '<div class="row"><div class="row-body"><div class="row-name">' + esc(o.name) + '</div>'
    + '<div class="row-val">' + money(o.price_cents, o.currency) + ' · ' + esc(o.seller)
    + (o.city ? ' · ' + esc(o.city) : '') + '</div>'
    + '<div class="row-val">' + esc(o.trust) + '</div></div>'
    + UI.button('Скопировать', 'spQuarterCopy', i) + '</div>').join('');
}

// Копирует готовый текст для ПОКУПАТЕЛЯ. Отправляет его владелец сам: отсюда
// никому ничего не уходит.
function spQuarterCopy(i) {
  const txt = (window._spQuarterTexts || [])[i] || '';
  if (!txt) { toast('Текст не найден, поищите соседа заново'); return; }
  copyText(txt);
}
// ── Магазины владельца (services/sales_shop.py) ───────────────────────────────
// Состояние канала приходит с сервера: экран ничего не решает сам, поэтому
// «канал не подтверждён» на витрине и здесь всегда одно и то же.
function spShopsHtml(data) {
  if (data === null) return '<div class="sec">Магазины</div>' + '<div class="row"><div class="row-body">'
    + '<div class="row-val">Список магазинов не прочитался. Откройте экран заново.</div></div></div>';
  const rows = (data && data.shops) || [];
  if (!rows.length) return '';
  return '<div class="sec">Магазины</div>' + rows.map(sh =>
    '<div class="row"><div class="row-ico">🛍</div><div class="row-body">'
    + '<div class="row-name">' + esc(sh.title) + '</div>'
    + '<div class="row-val">товаров: ' + num(sh.goods) + ' · заказов: ' + num(sh.orders)
    + ' · открытий: ' + num(sh.opens) + '</div>'
    + '<div class="row-val">' + (sh.channel
        ? ('@' + esc(sh.channel) + ' · ' + (sh.channel_ok
            ? '<span style="color:var(--green)">канал подтверждён</span>'
            : '<span style="color:var(--red)">канал не подтверждён: покупатель видит предупреждение</span>'))
        : 'канал не указан') + '</div>'
    + '<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px">'
    + '<a class="btn btn-s" style="flex:1 1 45%;text-align:center" href="' + esc(sh.link)
    + '" target="_blank" rel="noopener">🛒 Открыть витрину</a>'
    + (sh.channel && !sh.channel_ok
        ? UI.button('🔄 Проверить канал', 'spShopRecheck', sh.persona_id) : '')
    + '</div></div></div>').join('');
}
async function spShopRecheck(personaId) {
  try {
    const r = await api('/api/miniapp/sales/shop/' + Number(personaId) + '/recheck',
                        {method: 'POST'});
    const parts = [];
    if (r.added) parts.push('добавлено: ' + r.added);
    if (r.repriced) parts.push('цены: ' + r.repriced);
    if (r.hidden) parts.push('снято: ' + r.hidden);
    if (r.shown) parts.push('вернулось: ' + r.shown);
    toast(r.channel_ok
      ? ('✅ Канал подтверждён' + (parts.length ? ' · ' + parts.join(', ') : ''))
      : ('🔎 Ссылки на магазин в канале пока нет' + (parts.length ? ' · ' + parts.join(', ') : '')));
  } catch (e) { toast('⚠️ ' + errRu(e, 'Канал не прочитался')); }
  spHome();
}
// ── Настройка словами (services/word_rules.py, изобретение №27) ───────────────
// Правило пишется фразой: «Заказы из Киева — Оле, крупные — мне». Разбор и
// проверка на прошлых заказах — на сервере; экран ничего не разбирает сам.
function spRulesHtml(data) {
  if (data === null) return '<div class="sec">Правила словами</div>'
    + '<div class="row"><div class="row-body"><div class="row-val">'
    + 'Правила не прочитались. Откройте экран заново.</div></div></div>';
  if (!data) return '';
  const rows = data.rules || [];
  let h = '<div class="sec">Правила словами · ' + num(rows.length) + ' из '
    + num(data.max_rules) + '</div>';
  if (!rows.length) {
    h += '<div class="row"><div class="row-body"><div class="row-val">'
      + 'Правил нет. Напишите фразой, кому передавать заказы: '
      + '«заказы из Киева — Оле, крупные — мне».</div></div></div>';
  } else {
    // Порядок = приоритет: заказ забирает ПЕРВОЕ подошедшее правило
    // (services/word_rules.route_order). Сказать это надо до списка, иначе
    // список читается как набор равных правил, и владелец не понимает,
    // почему узкое правило молчит.
    h += '<div class="row"><div class="row-body"><div class="row-val" '
      + 'style="white-space:normal">' + esc(data.order_note
        || 'Заказ забирает первое подошедшее правило — порядок это приоритет.')
      + '</div></div></div>';
    h += rows.map((r, place) =>
      '<div class="row"><div class="row-ico">' + (place + 1) + '</div><div class="row-body">'
      + '<div class="row-val" style="white-space:normal">' + r.line + '</div>'
      + '<div class="row-val">на прошлых заказах поймало бы ' + num(r.hits)
      + ' из ' + num(r.orders) + '</div>'
      // Перекрытое правило не сработает НИ РАЗУ. Молчать об этом нельзя:
      // владелец считает, что заказы из Киева уходят Оле, а их давно
      // забирает вышестоящее правило.
      + (r.shadowed_by !== null && r.shadowed_by !== undefined
          ? '<div class="row-val" style="white-space:normal;color:var(--danger)">⚠️ '
            + esc(r.shadow_words || '') + '</div>'
          : '')
      + '<div>'
      + (r.can_up ? UI.button('↑ Выше', 'spRuleMove', r.index, 'up') : '')
      + (r.can_down ? UI.button('↓ Ниже', 'spRuleMove', r.index, 'down') : '')
      + UI.button('Убрать', 'spRuleDel', r.index)
      + '</div>'
      + '</div></div>').join('');
  }
  if (rows.length < data.max_rules) {
    h += '<button class="btn btn-s" style="width:100%;margin:6px 0 4px" '
      + 'onclick="spRuleAdd()">➕ Правило словами</button>';
  }
  return h;
}
async function spRuleAdd() {
  const text = await askPrompt('Правило словами',
    {multiline: true, placeholder: 'заказы из Киева — Оле, крупные — мне'});
  if (!text) return;
  try {
    const r = await api('/api/miniapp/word_rules',
                        {method: 'POST', body: JSON.stringify({text})});
    // Непонятое не выдаём за сохранённое: сервер сказал, что именно не разобрал.
    if (!r.ok) toast('⚠️ ' + ((r.skipped || []).join('; ') || 'Правило не разобрано'));
    else toast('✅ Сохранено правил: ' + r.saved
               + ((r.skipped || []).length ? ' · не разобрано: ' + r.skipped.join('; ') : ''));
  } catch (e) { toast('⚠️ ' + errRu(e, 'Правило не сохранилось')); }
  spHome();
}
// Перестановка обратима тем же нажатием в другую сторону, поэтому без
// подтверждения. Край списка сервер называет словом «уже первое» — это не
// поломка, и красным его не показываем.
async function spRuleMove(index, dir) {
  try {
    await api('/api/miniapp/word_rules/' + Number(index) + '/move',
              {method: 'POST', body: JSON.stringify({dir: dir === 'down' ? 'down' : 'up'})});
    toast(dir === 'down' ? '↓ Правило ниже' : '↑ Правило выше');
  } catch (e) { toast('⚠️ ' + errRu(e, 'Правило не переставилось')); }
  spHome();
}
async function spRuleDel(index) {
  if (!await askConfirm('Убрать это правило? Остальные останутся на месте, вернуть можно, написав его заново.')) return;
  try {
    await api('/api/miniapp/word_rules/' + Number(index), {method: 'DELETE'});
    toast('Правило убрано');
  } catch (e) { toast('⚠️ ' + errRu(e, 'Правило не убрано')); }
  spHome();
}
// ── Ответы, после которых купили (services/best_answers.py, №26) ──────────────
// Пары берутся из диалогов, которые довёл до заказа человек. «Уже в образцах»
// считает сервер: экран не обещает запись, которую запись же и отвергнет.
function spBestHtml(data) {
  if (data === null) return '<div class="sec">Ответы, после которых купили</div>'
    + '<div class="row"><div class="row-body"><div class="row-val">'
    + 'Список не прочитался. Откройте экран заново.</div></div></div>';
  if (!data) return '';
  const rows = data.pairs || [];
  if (!rows.length) return '';
  return '<div class="sec">Ответы, после которых купили · ' + num(rows.length) + '</div>'
    + '<div style="color:var(--hint);font-size:var(--fs-sm);margin:0 2px 6px">'
    + 'Из диалогов за ' + num(data.window_days) + ' дней, которые довёл до заказа человек. '
    + 'Перенесённое становится образцом для ИИ-менеджера.</div>'
    + rows.map(p =>
      '<div class="row"><div class="row-ico">⭐</div><div class="row-body">'
      + '<div class="row-name" style="white-space:normal">' + esc(p.question) + '</div>'
      + '<div class="row-val" style="white-space:normal">' + esc(p.answer) + '</div>'
      + '<div>' + (p.already
          ? '<span style="color:var(--hint);font-size:var(--fs-sm)">уже в образцах</span>'
          : UI.button('В образцы менеджера', 'spBestPromote', p.dialog_id)) + '</div>'
      + '</div></div>').join('');
}
async function spBestPromote(dialogId) {
  try {
    await api('/api/miniapp/best_answers/' + Number(dialogId) + '/promote',
              {method: 'POST'});
    toast('⭐ Ответ в образцах менеджера');
  } catch (e) { toast('⚠️ ' + errRu(e, 'Образец не сохранён')); }
  spHome();
}
// ── Ответ на чужое предложение (services/rival_offer.py, №17) ─────────────────
// Считает сервер по прайсу и потолку скидки владельца; ничего никому не
// отправляет — слова отправляет сам владелец.
async function spRivalAsk() {
  const text = await askPrompt('Что прислал клиент',
    {multiline: true, placeholder: 'кроссовки Nike 2500'});
  if (!text) return;
  const box = document.getElementById('sp-rival');
  if (box) box.innerHTML = _spinnerHtml;
  let r;
  try {
    r = await api('/api/miniapp/rival_offer',
                  {method: 'POST', body: JSON.stringify({text})});
  } catch (e) {
    if (box) box.innerHTML = errHtml(errRu(e, 'Сравнить не вышло'), 'spRivalAsk()');
    return;
  }
  if (box) box.innerHTML = spRivalHtml(r);
}
function spRivalHtml(r) {
  const cur = r.currency || '';
  const money = c => num(Math.round((c || 0) / 100)) + (cur ? ' ' + esc(cur) : '');
  if (!r.ok) return '<div class="sec">Чужое предложение</div>'
    + '<div class="row"><div class="row-body"><div class="row-val" style="white-space:normal">'
    + esc(r.reason || 'Сравнить не вышло') + '</div></div></div>';
  const verdict = r.kind === 'cheaper' ? '✅ У нас не дороже'
    : r.kind === 'match' ? '✅ Можно дать ' + money(r.offer_cents) + ' — это в пределах вашего потолка'
    : '🚫 Ниже вашего потолка опускаться нельзя';
  return '<div class="sec">Чужое предложение: ' + esc(r.product) + '</div>'
    + '<div class="row"><div class="row-body">'
    + '<div class="row-val">у них: ' + money(r.rival_cents) + ' · у нас: ' + money(r.own_cents) + '</div>'
    + '<div class="row-val">ваш потолок скидки: ' + num(r.cap_percent) + '% → не ниже '
    + money(r.floor_cents) + '</div>'
    + '<div class="row-val" style="white-space:normal;margin-top:4px">' + verdict + '</div>'
    + '<div class="row-val" style="white-space:normal;margin-top:4px"><i>«' + esc(r.reply) + '»</i></div>'
    + '<div style="color:var(--hint);font-size:var(--fs-sm);margin-top:4px">'
    + 'Отправляете вы: бот клиенту ничего не писал.</div>'
    + '</div></div>';
}
// ── Сторож подключений (services/link_watch.py, №30) ──────────────────────────
// Показываем ТОЛЬКО поломки и только с их ценой: сколько клиентов ждёт ответа
// именно на этой связи. Здоровые связи экран не перечисляет — это шум.
function spLinksHtml(data) {
  if (data === null) return '';
  const bad = ((data && data.links) || []).filter(l => !l.ok);
  if (!bad.length) return '';
  return '<div class="sec">Связи, из-за которых клиент не получает ответ</div>'
    + bad.map(l =>
      '<div class="ui-alert is-high"><div class="ui-alert-body">'
      + '<div class="ui-alert-title">' + esc(l.name) + ' · ' + esc(l.label)
      + (l.waiting ? ' · ждут: ' + num(l.waiting) : '') + '</div>'
      + (l.hint ? '<div class="row-val" style="white-space:normal">' + esc(l.hint) + '</div>' : '')
      + (l.fix === 'ai'
          ? '<div style="margin-top:4px">' + UI.button('Проверить ИИ', 'spLinkCheckAi', l.id) + '</div>'
          : '')
      + '</div></div>').join('');
}
async function spLinkCheckAi(personaId) {
  toast('Спрашиваю провайдера…');
  try {
    const r = await api('/api/miniapp/link_watch/ai/' + Number(personaId) + '/check',
                        {method: 'POST'});
    toast(r.ok
      ? ('🟢 Провайдер ответил' + (r.provider ? ': ' + r.provider : '')
         + ' — дежурные фразы были не из-за него')
      : ('🔴 Провайдер не ответил' + (r.error ? ': ' + r.error : '')));
  } catch (e) { toast('⚠️ ' + errRu(e, 'Проверка не выполнена')); }
}
// ── Нагрузка смены (services/shift_load.py, №24) ──────────────────────────────
// «Без перерыва» считается ПО АКТИВНОСТИ в диалогах: табеля и трекера рабочего
// времени у нас нет, и выдавать одно за другое нельзя — экран так и пишет.
function spShiftHtml(data) {
  if (data === null) return '<div class="sec">Нагрузка смены</div>'
    + '<div class="row"><div class="row-body"><div class="row-val">'
    + 'Нагрузка не прочиталась. Откройте экран заново.</div></div></div>';
  const rows = (data && data.people) || [];
  if (!rows.length) return '';
  const dur = m => m < 60 ? num(m) + ' мин' : num(Math.floor(m / 60)) + ' ч ' + num(m % 60) + ' мин';
  return '<div class="sec">Нагрузка смены · ' + num(data.window_hours) + ' ч</div>'
    + '<div style="color:var(--hint);font-size:var(--fs-sm);margin:0 2px 6px">'
    + 'Время без перерыва считается по активности в диалогах: промежуток больше '
    + num(data.break_minutes) + ' мин — это перерыв.</div>'
    + rows.map(p =>
      '<div class="row"><div class="row-ico">' + (p.overloaded ? '🔥' : '🙋') + '</div>'
      + '<div class="row-body"><div class="row-name">' + esc(p.name) + '</div>'
      + '<div class="row-val">диалогов: ' + num(p.dialogs)
      + (p.hard ? ' · тяжёлых: ' + num(p.hard) : '')
      + ' · без перерыва: ' + dur(p.stretch_min) + '</div>'
      + (p.overloaded ? '<div class="row-val" style="color:var(--red)">'
          + 'вдвое больше, чем у остальных — стоит разгрузить</div>' : '')
      + '</div></div>').join('');
}
// ── Запуск менеджера за 5 шагов ───────────────────────────────────────────────
// 0 — имя и бот; 1 — о бизнесе своими словами; 2 — прайс списком; 3 — доставка
// и оплата; 4 — кто принимает заказы; 5 — проверка и включение. Каждый шаг
// сохраняет сразу: закрыли на середине — менеджер уже есть, продолжить можно
// из его настроек. act: 'next' — сохранить текущий шаг и идти дальше.
async function spWiz(step, act) {
  // Шаг приводится к числу и зажимается в 0..5: мастер открывали и без
  // номера (из меню, из возврата), и тогда на экране стояло «Шаг NaN из 6»,
  // а полоса прогресса уезжала в никуда.
  step = Math.min(5, Math.max(0, Number.isFinite(Number(step)) ? Number(step) : 0));
  const w = (_spCurrent && _spCurrent._wiz) || { pid: 0 };
  // Запуск из карты спроса: товар и цена, которые ищут в городе, — сразу в прайс.
  if (act && act.indexOf('seed:') === 0) {
    const [, ph, pc] = act.split(':');
    w.seed = decodeURIComponent(ph) + (+pc ? ' — ' + Math.round(+pc / 100) : ' — ');
    w.pid = 0; _spCurrent = { _wiz: w }; act = '';
  }
  if (_spAccounts === null && step === 0 && act !== 'next') {
    _spAccounts = (await api('/api/miniapp/sales/personas').catch(() => ({}))).accounts || [];
  }
  const titles = ['Имя, бот и аккаунт', 'О бизнесе', 'Прайс', 'Доставка и оплата', 'Кто принимает заказы', 'Проверка'];
  const val = id => ((document.getElementById(id) || {}).value || '').trim();
  if (act === 'next') {
    try {
      if (step === 0) {
        if (!val('wzName')) { toast('Как зовут менеджера? Например, Ника'); return; }
        const r = await api('/api/miniapp/sales/persona', { method: 'POST', body: JSON.stringify({
          name: val('wzName'), company_name: val('wzCompany'), currency: val('wzCur') || 'UAH',
          is_active: false }) });
        w.pid = r.persona && r.persona.id;
        // Сценарий под нишу (services/sales_niche): как вести разговор и примеры для прайса.
        if (val('wzNiche')) {
          const n = await api('/api/miniapp/sales/persona/' + w.pid + '/niche',
            { method: 'POST', body: JSON.stringify({ niche: val('wzNiche') }) });
          w.px = n.price_example; w.dx = n.delivery_example;
        }
        if (val('wzBot')) await api('/api/miniapp/sales/persona/' + w.pid + '/assign',
          { method: 'POST', body: JSON.stringify({ bot_id: parseInt(val('wzBot'), 10) }) });
        // Аккаунт (services/account_sales): отвечает в личных, знакомых из контактов не трогает.
        if (val('wzAcc')) await api('/api/miniapp/sales/persona/' + w.pid + '/assign',
          { method: 'POST', body: JSON.stringify({ account_id: parseInt(val('wzAcc'), 10),
            account_all_dms: true, account_skip_contacts: true, account_chats: [] }) });
      } else if (step === 1) {
        // Три источника, любой набор: описание, ссылка (своя или конкурента), файл.
        const base = '/api/miniapp/sales/persona/' + w.pid;
        const put = (fields, faq) => api(base + '/autofill/apply',
          { method: 'POST', body: JSON.stringify({ fields: fields || {}, faq: faq || [] }) });
        const fileEl = document.getElementById('wzFile');
        const file = fileEl && fileEl.files && fileEl.files[0];
        if (!val('wzAbout') && !val('wzLink') && !file) { step += 1; return spWiz(step, 'skip'); }
        toast('Изучаю, это займёт до минуты…');
        let kb = 0;
        if (val('wzAbout')) {
          const d = await api(base + '/autofill', { method: 'POST', timeoutMs: 120000, body: JSON.stringify({ text: val('wzAbout') }) });
          await put(d.fields, d.faq);
          if (d.note) toast(d.note);
        }
        if (val('wzLink')) {
          // Неразобранная ссылка не держит шаг: описание и файл уже учтены.
          const rival = document.getElementById('wzRival').checked;
          try {
            const d = await api(base + '/learn', { method: 'POST', timeoutMs: 120000,
              body: JSON.stringify({ url: val('wzLink'), rival: rival }) });
            kb += d.faq_added || 0;
            if (Object.keys(d.fields || {}).length) await put(d.fields, []);
          } catch (e) { toast('Ссылка: ' + errRu(e, 'не разобрана')); }
        }
        if (file) {
          let content = await file.text();
          if (/\.json$/i.test(file.name)) {
            // Выгрузка переписки бывает в десятки МБ: на сервер — только нужное.
            const j = JSON.parse(content);
            if (Array.isArray(j.messages)) {
              content = JSON.stringify({ type: j.type, messages: j.messages.slice(-4000).map(m =>
                ({ type: m.type, from_id: m.from_id, text: m.text })) });
            }
          }
          const d = await api(base + '/learn/file', { method: 'POST', timeoutMs: 120000,
            body: JSON.stringify({ name: file.name, content: content.slice(0, 900000) }) });
          kb += d.faq_added || 0;
          if (Object.keys(d.fields || {}).length) await put(d.fields, []);
        }
        if (kb) toast('Куратору знаний на одобрение: ' + kb + ' вопросов');
      } else if (step === 2 && val('wzPrice')) {
        await api('/api/miniapp/sales/persona/' + w.pid + '/price/apply',
          { method: 'POST', body: JSON.stringify({ text: val('wzPrice') }) });
      } else if (step === 3) {
        for (const line of val('wzDel').split('\n')) {
          const m = line.match(/^(.+?)\s*[—\-:]\s*([\d.,]+)?\s*(.*)$/);
          const name = (m ? m[1] : line).trim();
          if (!name) continue;
          await api('/api/miniapp/sales/persona/' + w.pid + '/delivery', { method: 'POST',
            body: JSON.stringify({ name: name, price: m && m[2] ? parseFloat(m[2].replace(',', '.')) : 0,
              eta: m ? m[3].trim() : '' }) });
        }
        if (val('wzPay')) await api('/api/miniapp/sales/persona/' + w.pid,
          { method: 'PATCH', body: JSON.stringify({ payment_details: val('wzPay') }) });
      } else if (step === 5) {
        await api('/api/miniapp/sales/persona/' + w.pid,
          { method: 'PATCH', body: JSON.stringify({ is_active: true }) });
        toast('Менеджер работает ✅');
        _spCurrent = null;
        return spHome();
      }
    } catch (e) { toast(errRu(e, 'Не сохранилось: проверьте поля и нажмите ещё раз')); return; }
    step += 1;
  }
  _spCurrent = Object.assign(_spCurrent || {}, { _wiz: w, id: w.pid });
  _spScreen('s-saleswiz', '🚀 Запуск менеджера', '');
  if (!act) push('s-saleswiz');
  const body = document.getElementById('s-saleswiz-body');
  const ta = (id, ph, rows) => '<textarea id="' + id + '" class="inp" rows="' + (rows || 6) +
    '" style="width:100%" placeholder="' + esc(ph) + '"></textarea>';
  const hint = t => '<div style="color:var(--hint);font-size:var(--fs-sm);margin:6px 2px 10px">' + t + '</div>';
  let h = '<div style="color:var(--hint);font-size:var(--fs-sm)">Шаг ' + (step + 1) + ' из 6</div>' +
    '<div style="height:4px;background:var(--bg2);border-radius:2px;margin:6px 0 12px">' +
    '<div style="height:4px;width:' + Math.round((step + 1) / 6 * 100) + '%;background:var(--accent);' +
    'border-radius:2px"></div></div><div style="font-size:var(--fs-lg);font-weight:600;margin-bottom:8px">' +
    titles[step] + '</div>';
  if (step === 0) {
    const bots = _spBots.map(b => '<option value="' + b.bot_id + '">@' + esc(b.username || b.bot_id) +
      '</option>').join('');
    const accs = (_spAccounts || []).map(a => '<option value="' + esc(String(a.id)) + '">' + esc(a.label) +
      '</option>').join('');
    h += '<div class="field"><label>Имя менеджера</label><input id="wzName" class="inp" placeholder="Ника"></div>' +
      '<div class="field"><label>Название бизнеса</label><input id="wzCompany" class="inp" placeholder="Кофейня «Зерно»"></div>' +
      '<div class="field"><label>Тип бизнеса</label><select id="wzNiche"><option value="">Другое</option>' +
      [['coffee', '☕ Кофейня или кафе'], ['clothes', '👗 Магазин одежды'], ['services', '💇 Услуги по записи'],
        ['food', '🍕 Доставка еды']].map(o => '<option value="' + o[0] + '">' + o[1] + '</option>').join('') +
      '</select><div class="field-note">Менеджер сразу знает, что уточнять при заказе в этой нише.</div></div>' +
      '<div class="field"><label>Валюта цен</label><select id="wzCur"><option>UAH</option><option>USD</option>' +
      '<option>EUR</option><option>RUB</option><option>KZT</option></select></div>' +
      '<div class="field"><label>В каком боте отвечать</label><select id="wzBot">' +
      '<option value="">Выберу позже</option>' + bots + '</select></div>' +
      (accs ? '<div class="field"><label>С какого аккаунта отвечать</label><select id="wzAcc">' +
        '<option value="">Без аккаунта</option>' + accs + '</select><div class="field-note">Отвечает в ' +
        'личных тем, кто написал первым. Чаты и контакты настроите во вкладке «Бизнес».</div></div>' : '') +
      (bots || accs ? '' : hint('Ботов и аккаунтов пока нет. Добавьте их в разделах «Боты» или ' +
        '«Аккаунты», а менеджера назначите потом.'));
  } else if (step === 1) {
    h += hint('Любой из трёх способов или все сразу. Найденные вопросы и ответы уйдут ' +
      'Куратору знаний на ваше одобрение.') +
      '<div class="sec">✍️ Своими словами</div>' +
      ta('wzAbout', 'Мы кофейня у метро. Варим кофе на зерне из Колумбии, есть десерты. ' +
        'Работаем с 8 до 21 без выходных. Доставка по району 30 минут…', 5) +
      '<div class="sec">🔗 Ссылка на сайт или Telegram-канал</div>' +
      '<input id="wzLink" class="inp" style="width:100%" placeholder="https://site.ru или @channel">' +
      '<label class="chk-row" style="margin:6px 0"><input type="checkbox" id="wzRival"> Это конкурент: ' +
      'взять устройство бизнеса, не копируя тексты</label>' +
      '<div class="sec">📎 Файл</div><input type="file" id="wzFile" accept=".json,.txt,.csv,.md">' +
      hint('Выгрузка переписки с клиентом из Telegram (result.json) или текст о бизнесе.');
  } else if (step === 2) {
    h += hint('Вставьте прайс: по одному товару в строке, цена в конце. ' +
      'Можно скопировать из таблицы или заметок.') + ta('wzPrice', w.px || 'Капучино — 70\nЛатте 75\nЗерно 250 г: 320', 8);
    if (w.seed) setTimeout(() => { const t = document.getElementById('wzPrice'); if (t && !t.value) t.value = w.seed; });
  } else if (step === 3) {
    h += hint('Способы доставки, по одному в строке: название, цена (0 — бесплатно), срок.') +
      ta('wzDel', w.dx || 'Самовывоз — 0\nКурьер — 50 — 30-60 минут\nНовая Почта — 70 — 1-2 дня', 4) +
      '<div class="field" style="margin-top:10px"><label>Как платить</label>' +
      ta('wzPay', 'Карта 0000 0000 0000 0000, получатель Иван. После оплаты пришлите скриншот.', 3) + '</div>';
  } else if (step === 4) {
    h += hint('Заказы и просьбы позвать человека приходят вам в Infragram. ' +
      'Хотите, чтобы их получали сотрудники? Пригласите их ссылкой: сотрудник откроет её в Telegram и окажется в команде.') +
      '<button class="btn btn-s" style="width:100%" onclick="spTeam()">👥 Пригласить в команду</button>';
  } else {
    h += hint('Напишите менеджеру как клиент и посмотрите, как он отвечает. ' +
      'Если всё хорошо, включайте: он начнёт отвечать клиентам в боте.') +
      '<button class="btn btn-s" style="width:100%;margin-bottom:8px" onclick="spCrash(' + w.pid +
      ')">🧪 Краш-тест на 10 покупателях</button>' +
      '<button class="btn btn-s" style="width:100%;margin-bottom:8px" onclick="spChat(' + w.pid +
      ')">💬 Тест-чат</button><button class="btn btn-s" style="width:100%" onclick="openPersonaEditor(' +
      w.pid + ')">⚙️ Все настройки</button>';
  }
  h += '<div style="display:flex;gap:8px;margin:16px 0 20px">' +
    (step > 0 && step < 5 ? '<button class="btn btn-s" style="flex:1" onclick="spWiz(' + (step + 1) +
      ',\'skip\')">Пропустить</button>' : '') +
    '<button class="btn btn-p" style="flex:2" onclick="spWiz(' + step + ',\'next\')">' +
    (step === 5 ? 'Включить менеджера' : 'Дальше') + '</button></div>';
  body.innerHTML = h;
}

// ── Команда продаж (services/sales_team.py) ──────────────────────────────────
// act: 'inv' + роль — создать ссылку-приглашение; 'rm' + id — убрать человека.
async function spTeam(act, arg) {
  if (act === 'inv') {
    try {
      const d = await api('/api/miniapp/sales/team/invite',
        { method: 'POST', body: JSON.stringify({ role: arg }) });
      const out = document.getElementById('spTeamLink');
      out.innerHTML = '<div class="ui-alert"><div class="ui-alert-body"><div class="ui-alert-title">' +
        'Ссылка для роли «' + esc(d.role_label) + '»</div><div class="ui-alert-detail">' +
        'Отправьте её сотруднику. Ссылка одноразовая и действует 7 дней.</div>' +
        '<input class="inp" readonly style="width:100%;margin-top:8px" value="' + esc(d.link) + '" ' +
        'onclick="this.select()"><button class="ui-btn" onclick="navigator.clipboard&&' +
        'navigator.clipboard.writeText(\'' + esc(d.link) + '\').then(()=>toast(\'Скопировано\'))">' +
        'Скопировать</button></div></div>';
    } catch (e) { toast(errRu(e, 'Ссылка не создалась: попробуйте ещё раз')); }
    return;
  }
  if (act === 'rm') {
    if (!await askConfirm('Убрать человека из команды? Он перестанет получать заявки.')) return;
    try {
      await api('/api/miniapp/sales/team/' + arg, { method: 'DELETE' });
      toast('Убран из команды');
    } catch (e) { toast(errRu(e, 'Не получилось: обновите список')); return; }
  }
  if (!act) {
    _spScreen('s-salesteam', '👥 Команда продаж', () => spTeam('re'));
    push('s-salesteam');
  }
  const body = document.getElementById('s-salesteam-body');
  body.innerHTML = _spinnerHtml;
  try {
    const [d, shift, leaks, plan] = await Promise.all([
      api('/api/miniapp/sales/team'),
      // Нагрузка смены (№24) — чтение; её сбой не прячет состав команды.
      api('/api/miniapp/sales/shift').catch(() => null),
      // Чужие контакты в ответах (№32) — тоже чтение, тоже не прячет состав.
      api('/api/miniapp/sales/leaks').catch(() => null),
      // Смена по прогнозу (№34) — предложение управляющему, не назначение.
      api('/api/miniapp/sales/shift_plan').catch(() => null),
    ]);
    const desc = { admin: 'настройки точек, одобрения, приглашает людей',
      manager: 'заказы и диалоги с клиентами', operator: 'только диалоги, которые взял сам' };
    let h = '<div style="color:var(--hint);font-size:var(--fs-sm);margin-bottom:10px">' +
      'Заявки и просьбы позвать человека получают сотрудники на смене. ' +
      'Если на смене никого нет, заявки приходят вам.</div>' +
      '<button class="btn btn-s" style="width:100%;margin-bottom:10px" onclick="spHome(\'go:desk\')">🙋 Пульт: смена и диалоги</button>';
    h += (d.members || []).length ? d.members.map(m =>
      // Номера может не быть вовсе: «ID undefined» читается как поломка.
      '<div class="row"><div class="row-body"><div class="row-name">'
      + esc(m.name || (Number(m.user_id || 0) ? 'ID ' + Number(m.user_id) : 'Без имени')) +
      '</div><div class="row-val">' + esc(m.role_label) + ' · ' + (m.on_shift ? '🟢 на смене' : '⚪ не на смене') +
      '</div></div><button class="btn btn-s" onclick="spTeam(\'rm\',' + m.user_id + ')">Убрать</button></div>').join('')
      : '<div class="ui-empty" style="padding:12px 0;color:var(--hint)">Пока в команде только вы.</div>';
    h += '<div class="sec">Пригласить</div>' + (d.roles || []).map(r =>
      '<div class="row tap" onclick="spTeam(\'inv\',\'' + r.key + '\')"><div class="row-body"><div class="row-name">' +
      esc(r.label) + '</div><div class="row-val">' + esc(desc[r.key] || '') + '</div></div>' +
      '<span class="chev">➕</span></div>').join('') + '<div id="spTeamLink" style="margin:10px 0 20px"></div>';
    h += spShiftHtml(shift);
    h += spLeaksHtml(leaks);
    h += spShiftPlanHtml(plan);
    body.innerHTML = h;
  } catch (e) {
    body.innerHTML = errHtml(errRu(e, 'Ошибка'), 'spTeam(\'re\')');
  }
}

// ── База знаний: что предлагает Куратор (services/sales_curator.py) ───────────
// Вопросы клиентов, на которые бот не знал ответа, и ответы сотрудников.
// Одобренное бот дальше отвечает сам, без затрат на ИИ.
// act: 'ok' + id — одобрить (с ответом из поля), 'no' + id — отклонить.
async function spKb(act, id) {
  if (act === 'ok' || act === 'no') {
    const ans = document.getElementById('kbA' + id);
    try {
      await api('/api/miniapp/sales/knowledge/' + id, { method: 'POST', body: JSON.stringify(
        act === 'ok' ? { action: 'approve', answer: ans ? ans.value.trim() : null } : { action: 'reject' }) });
      const row = document.getElementById('kbR' + id);
      if (row) row.remove();
      toast(act === 'ok' ? 'Добавлено в базу знаний' : 'Отклонено');
    } catch (e) { toast(errRu(e, 'Не получилось: обновите список')); }
    return;
  }
  if (!act) {
    _spScreen('s-saleskb', '📚 База знаний', () => spKb('re'));
    push('s-saleskb');
  }
  const body = document.getElementById('s-saleskb-body');
  body.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/sales/knowledge');
    const items = d.items || [];
    let h = '<div style="color:var(--hint);font-size:var(--fs-sm);margin-bottom:10px">' +
      'Сюда попадают вопросы клиентов, на которые менеджер не знал ответа, и удачные ответы ' +
      'ваших сотрудников. Одобренное менеджер дальше отвечает сам и без затрат на ИИ.</div>';
    if (!items.length) {
      h += '<div class="ui-empty" style="padding:24px 0;text-align:center;color:var(--hint)">' +
        '✅ Всё разобрано. Новые вопросы появятся здесь сами.</div>';
    }
    h += items.map(it => '<div class="ui-alert" id="kbR' + it.id + '"><div class="ui-alert-body">' +
      '<div class="ui-alert-detail">' + esc(it.persona || '') + (it.source_label ? ' · ' + esc(it.source_label) : '') +
      '</div><div class="ui-alert-title" style="margin:4px 0">❓ ' + esc(it.question) + '</div>' +
      '<textarea id="kbA' + it.id + '" class="inp" rows="3" style="width:100%" placeholder="' +
      (it.kind === 'gap' ? 'Напишите ответ, и менеджер будет его давать' : 'Ответ') + '">' +
      esc(it.answer || '') + '</textarea><div style="display:flex;gap:8px">' +
      '<button class="ui-btn" style="flex:1" onclick="spKb(\'ok\',' + it.id + ')">✅ В базу</button>' +
      '<button class="ui-btn" style="flex:1" onclick="spKb(\'no\',' + it.id + ')">Не нужно</button>' +
      '</div></div></div>').join('');
    body.innerHTML = h + '<div style="height:20px"></div>';
  } catch (e) {
    body.innerHTML = errHtml(errRu(e, 'Ошибка'), 'spKb(\'re\')');
  }
}

// ── Краш-тест продавца (services/sales_crash.py) ──────────────────────────────
// Экзамен на покупателях-тестировщиках: цена, заказ, скидка, выдуманный товар,
// жалоба, попытка сломать инструкцией. Что не прошло — с подсказкой, где чинить.
async function spCrash(pid) {
  _spScreen('s-salescrash', '🧪 Краш-тест', () => spCrash(pid));
  if (!document.getElementById('s-salescrash').classList.contains('show')) push('s-salescrash');
  const body = document.getElementById('s-salescrash-body');
  body.innerHTML = _spinnerHtml +
    '<div style="text-align:center;color:var(--hint)">Покупатели пишут менеджеру, это до минуты…</div>';
  try {
    const d = await api('/api/miniapp/sales/persona/' + pid + '/crash', { method: 'POST', body: '{}' });
    // Оценка может не приехать (старый сервер, прерванный прогон): «Сдал
    // undefined%» читается как поломка, прочерк — как «данных нет».
    const _score = Number(d.score);
    const known = Number.isFinite(_score);
    const good = known && _score >= 80;
    // Без оценки нельзя ни хвалить, ни ругать: красный прочерк и совет
    // «поправьте отмеченное красным» обвиняли менеджера в провале там, где
    // прогон просто не досчитался, а красного на экране не было вовсе.
    const _tone = !known ? '' : (good ? 'ui-up' : 'ui-down');
    const _sub = (d.passed == null && d.total == null)
      ? 'покупатели не ответили'
      : num(d.passed) + ' из ' + num(d.total) + ' покупателей';
    body.innerHTML = '<div class="ui-stats"><div class="ui-stat"><div class="ui-stat-lbl">Сдал</div>' +
      '<div class="ui-stat-val ' + _tone + '">' + num(d.score) + (known ? '%' : '') + '</div>' +
      '<div class="ui-stat-sub">' + esc(_sub) + '</div></div></div>' +
      '<div style="color:var(--hint);font-size:var(--fs-sm);margin:8px 2px">' + (!known
        ? 'Оценка не посчиталась: итог прогона не пришёл. Прогоните тест ещё раз — настройки менеджера при этом не менялись.'
        : good
        ? 'Менеджер готов к клиентам. Запускайте тест после каждой правки настроек.'
        : 'Поправьте отмеченное красным и запустите тест ещё раз.') + '</div>' +
      (d.results || []).map(r => '<div class="ui-alert ' + (r.ok ? '' : 'is-high') + '"><div class="ui-alert-body">' +
        '<div class="ui-alert-title">' + (r.ok ? '✅ ' : '❌ ') + esc(r.title) + '</div>' +
        (r.text ? '<div class="ui-alert-detail">Покупатель: ' + esc(r.text) + '</div>' : '') +
        (r.reply ? '<div class="ui-alert-detail">Менеджер: ' + esc(r.reply) + '</div>' : '') +
        (r.ok ? '' : '<div class="ui-alert-detail" style="color:var(--text)">👉 ' + esc(r.fix) + '</div>') +
        '</div></div>').join('') +
      '<button class="btn btn-p" style="width:100%;margin:10px 0 20px" onclick="spCrash(' + pid +
      ')">Прогнать ещё раз</button>';
  } catch (e) {
    body.innerHTML = errHtml(errRu(e, 'Тест не прошёл: попробуйте ещё раз'), 'spCrash(' + pid + ')');
  }
}

// ── Общая карта спроса города (services/sales_market.py) ─────────────────────
// Чего не хватает рынку города по просьбам клиентов всех участников и кто это
// уже продаёт. act: 'on' — участвовать (город из поля), 'off' — выйти.
async function spMarket(act) {
  if (act === 'on' || act === 'off') {
    const city = ((document.getElementById('mkCity') || {}).value || '').trim();
    try {
      await api('/api/miniapp/sales/market', { method: 'POST', body: JSON.stringify({ on: act === 'on', city: city }) });
    } catch (e) { toast(errRu(e, 'Не сохранилось: попробуйте ещё раз')); return; }
  } else {
    _spScreen('s-salesmarket', '🌍 Спрос города', () => spMarket('re'));
    if (act !== 're') push('s-salesmarket');
  }
  const body = document.getElementById('s-salesmarket-body');
  body.innerHTML = _spinnerHtml;
  try {
    const d = await api('/api/miniapp/sales/market');
    const intro = '<div style="color:var(--hint);font-size:var(--fs-sm);margin-bottom:10px">Просьбы клиентов, ' +
      'которые не смог выполнить ни один магазин, складываются по городу. Так видно, чего не хватает ' +
      'рынку и кто это уже продаёт. Видны только обезличенные итоги и только когда в них не меньше трёх ' +
      'магазинов. Ваши клиенты и переписки не видны никому.</div>';
    if (!d.on) {
      body.innerHTML = intro + '<div class="field"><label>Ваш город</label><input id="mkCity" class="inp" ' +
        'placeholder="Киев" value="' + esc(d.city || '') + '"></div>' +
        '<button class="btn btn-p" style="width:100%" onclick="spMarket(\'on\')">Участвовать в карте спроса</button>';
      return;
    }
    const money = c => num(Math.round((c || 0) / 100));
    let h = intro + '<div class="row"><div class="row-body"><div class="row-name">📍 ' + esc(d.city) +
      '</div><div class="row-val">Вы участвуете</div></div><button class="btn btn-s" ' +
      'onclick="spMarket(\'off\')">Выйти</button></div>';
    if (!(d.groups || []).length) {
      h += '<div class="ui-empty" style="padding:20px 0;text-align:center;color:var(--hint)">Пока мало данных: ' +
        'группа появится, когда одно и то же не найдут клиенты хотя бы трёх магазинов за ' + (d.days || 30) +
        ' дней.</div>';
    }
    h += (d.groups || []).map(g => '<div class="ui-alert ' + (g.you_sell ? '' : 'is-medium') +
      '"><div class="ui-alert-body"><div class="ui-alert-title">' + esc(g.phrase) + '</div>' +
      '<div class="ui-alert-detail">Искали ' + num(g.people) + ' чел. в ' + num(g.shops) + ' магазинах' +
      (g.price_cents ? ' · обычно готовы платить ' + money(g.price_cents) : '') + '</div>' +
      '<div class="ui-alert-detail">' + (g.you_sell ? '✅ У вас это есть в прайсе.'
        : (g.sellers || []).length ? 'Продают: ' + g.sellers.map(x => esc(x.shop) + (x.bot ? ' (@' + esc(x.bot) + ')' : '')).join(', ')
        : '💡 Это пока не продаёт никто из участников.') + '</div>' +
      (g.you_sell ? '' : '<button class="ui-btn" onclick="spWiz(0,\'seed:' + encodeURIComponent(g.phrase) + ':' +
        (g.price_cents || 0) + '\')">🚀 Запустить точку под этот спрос</button>') +
      '</div></div>').join('');
    body.innerHTML = h + '<div style="height:20px"></div>';
  } catch (e) {
    body.innerHTML = errHtml(errRu(e, 'Ошибка'), 'spMarket(\'re\')');
  }
}

// Ждём ли мы оплату по этому заказу: счёт выставлен, денег нет, заказ не
// закрыт. Те же три условия, что у двери (services/sales_orders), иначе
// кнопка обещала бы то, на что сервер ответит отказом.
function _spAwaitsPayment(o) {
  if (!o || !o.invoice_sent_at || o.paid_at) return false;
  return o.status !== 'cancelled' && o.status !== 'done';
}

async function spOrdRemindPayment(oid) {
  if (!await askConfirm('Напомнить покупателю об оплате заказа №' + oid + '?\n\n'
      + 'Сообщение придёт ему от того же бота, что вёл заказ. Чаще одного раза '
      + 'в сутки напоминание не уходит: это была бы не вежливость, а давление.')) return;
  try {
    await api('/api/miniapp/sales/order/' + Number(oid) + '/payment_reminder',
      {method: 'POST'});
    toast('⏰ Напоминание отправлено покупателю');
  } catch (e) { toast('⚠️ ' + errRu(e, 'Напоминание не ушло')); }
}
