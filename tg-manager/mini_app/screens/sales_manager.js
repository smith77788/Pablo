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
  _spScreen('s-sales', '🧑‍💼 Менеджеры продаж', ()=>openSalesManager());
  push('s-sales');
  const body = document.getElementById('s-sales-body');
  if (body && !body.classList.contains('sb-pass')) {
    body.outerHTML = body.outerHTML.replace(
      'id="s-sales-body"', 'id="s-sales-body" class="sb-pass"');
  }
  body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const [pers, bots] = await Promise.all([
      api('/api/miniapp/sales/personas'),
      api('/api/miniapp/bots').catch(() => ({ bots: [] })),
    ]);
    _spBots = bots.bots || [];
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
      'Живой ИИ-менеджер для бота: консультирует, называет цены из вашего прайса, ' +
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
        const assigned = p.bot_id
          ? '🤖 @' + esc((bot && bot.username) || String(p.bot_id))
          : '<span style="color:var(--hint)">не назначен боту</span>';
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
  body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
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
  body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    let persona = {}, products = [], faqs = [], examples = [];
    if (id) {
      const d = await api('/api/miniapp/sales/persona/' + id);
      persona = d.persona || {}; products = d.products || [];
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
    // предвыбор бота при создании из карточки бота
    if (!persona.id && _spPreselectBot) {
      const bs = document.getElementById('f_bot_id');
      if (bs) bs.value = _spPreselectBot;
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
    return '<div class="field" style="display:flex;align-items:center;gap:10px;justify-content:space-between">' +
      '<label class="chk-row" for="' + id + '" style="margin:0;flex:1;justify-content:space-between;cursor:pointer">' +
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
  return '<div class="field"><label>' + esc(f.label) + '</label>' + inner + '</div>';
}

function _spRenderForm(persona, products) {
  let h = '';
  // Пресеты — быстрый старт: заполняют поля под типовой бизнес.
  h += '<div class="sec">🎨 Быстрый старт (пресет)</div>';
  const presetBtns = Object.keys(SP_PRESETS).map(k =>
    '<button class="btn btn-s" style="flex:1" onclick="spApplyPreset(\'' + k + '\')">' +
    esc(SP_PRESETS[k].label) + '</button>').join('');
  h += '<div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:6px">' + presetBtns + '</div>' +
    '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 10px">' +
    'Заполнит настройки под типовой бизнес — потом отредактируйте под себя.</div>';
  let curSec = '';
  for (const f of SP_FORM) {
    if (f.sec) { h += '<div class="sec">' + esc(f.sec) + '</div>'; continue; }
    h += _spField(f);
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
      '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 12px">' +
      'Мин. заказ — минимум для заказа (напр. доставка от 2 г). Остаток пусто = ' +
      'неограниченно. Варианты — «название:цена» через запятую.</div>';
  } else {
    h += '<div style="font-size:var(--fs-sm);color:var(--hint);padding:0 2px 10px">' +
      'Сохраните менеджера — затем можно добавить товары.</div>';
  }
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
  // Привязка к боту
  h += '<div class="sec">🤖 Бот</div>';
  const botOpts = ['<option value="">— не назначен —</option>'].concat(
    _spBots.map(b => '<option value="' + b.bot_id + '">@' +
      esc(b.username || b.bot_id) + '</option>')).join('');
  h += '<div class="field"><label>Назначить менеджера боту</label>' +
    '<select id="f_bot_id">' + botOpts + '</select>' +
    '<div class="field-note">Один активный менеджер на бота. Он будет отвечать в личке этого бота.</div></div>';
  // Активность
  h += _spField({ k: 'is_active', label: 'Менеджер включён', type: 'bool' });
  // Кнопки
  h += '<div style="display:flex;gap:8px;margin:14px 0 8px">' +
    '<button class="btn btn-p" style="flex:2" onclick="spSave()">💾 Сохранить</button>';
  if (persona.id) {
    h += '<button class="btn btn-s" style="flex:1" onclick="spOrders(' + persona.id + ')">📦 Заказы</button>';
  }
  h += '</div>';
  if (persona.id) {
    h += '<div style="display:flex;gap:8px;margin-bottom:8px">' +
      '<button class="btn btn-s" style="flex:1" onclick="spChat(' + persona.id + ')">💬 Тест-чат</button>' +
      '<button class="btn btn-s" style="flex:1" onclick="spStats(' + persona.id + ')">📊 Статистика</button></div>';
    h += '<div id="spStatsOut" style="font-size:var(--fs-md);margin-bottom:10px"></div>';
    h += '<button class="btn btn-s" style="width:100%;margin-bottom:8px" ' +
      'onclick="spTest(' + persona.id + ')">🧪 Проверить ИИ (почему молчит?)</button>' +
      '<div id="spTestOut" style="font-size:var(--fs-md);margin-bottom:10px"></div>';
  }
  if (persona.id) {
    h += '<button class="btn btn-s" style="width:100%;color:var(--red);margin-bottom:20px" ' +
      'onclick="spDelete(' + persona.id + ')">🗑 Удалить менеджера</button>';
  }
  return h;
}

function _spRenderProducts(products) {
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
    return '<div class="row"><div class="row-body"><div class="row-name">' + esc(pr.name) +
      '</div><div class="row-val">' + price + (pr.in_stock ? '' : ' · нет в наличии') +
      minNote + stockNote + vNote + skuNote + '</div></div>' +
      '<button class="btn btn-s" style="padding:5px 10px" aria-label="Изменить товар" ' +
      'onclick="spEditProduct(' + pr.id + ')">✏️</button>' +
      '<button class="btn btn-s" style="color:var(--red);padding:5px 10px" ' +
      'onclick="spDelProduct(' + pr.id + ')">✕</button></div>';
  }).join('');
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
  const bot = document.getElementById('f_bot_id');
  if (bot && p.bot_id) bot.value = String(p.bot_id);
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
  const botSel = document.getElementById('f_bot_id');
  const botId = botSel ? botSel.value : '';
  try {
    let pid = _spCurrent && _spCurrent.id;
    if (pid) {
      await api('/api/miniapp/sales/persona/' + pid, { method: 'PATCH', body: JSON.stringify(data) });
    } else {
      const r = await api('/api/miniapp/sales/persona', { method: 'POST', body: JSON.stringify(data) });
      pid = r.persona && r.persona.id;
    }
    // привязка/отвязка бота
    if (pid) {
      if (botId) {
        await api('/api/miniapp/sales/persona/' + pid + '/assign',
          { method: 'POST', body: JSON.stringify({ bot_id: parseInt(botId, 10) }) });
      } else if (_spCurrent && _spCurrent.bot_id) {
        await api('/api/miniapp/sales/persona/' + pid + '/unassign', { method: 'POST', body: '{}' });
      }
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
  const b = document.getElementById('np_save');
  if (b) b.textContent = '➕';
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
  try {
    if (_SP_EDIT_PRID !== null) {
      await api('/api/miniapp/sales/product/' + _SP_EDIT_PRID,
        { method: 'PATCH', body: JSON.stringify(body) });
    } else {
      await api('/api/miniapp/sales/persona/' + pid + '/product',
        { method: 'POST', body: JSON.stringify(body) });
    }
    const d = await api('/api/miniapp/sales/persona/' + pid);
    if (_spCurrent) _spCurrent._products = d.products || [];
    document.getElementById('spProducts').innerHTML = _spRenderProducts(d.products || []);
    toast(_SP_EDIT_PRID !== null ? '💾 Товар изменён' : '➕ Товар добавлен');
    _spEditReset();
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
      '</div>'
      + (byCur.length > 1
          ? '<div style="font-size:var(--fs-xs);color:var(--hint);margin-top:6px">'
            + 'Заказы в ' + byCur.length + ' валютах — одной суммы у них нет.</div>'
          : '');
  } catch (e) {
    if (out) out.innerHTML = '<div style="color:var(--red)">' + esc(errRu(e)) + '</div>';
  }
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
      esc(m.content) + '</div>' + save + '</div>';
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
      { method: 'POST', body: JSON.stringify({ text: text, history: _spChatHistory.slice(0, -1) }) });
    _spChatHistory.push({ role: 'assistant', content: r.reply || '—' });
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
  if (!keep) {
    _spScreen('s-salesorders', '📦 Заказы менеджера', '');
    push('s-salesorders');
    SP_ORD_ROWS = []; SP_ORD_OFFSET = 0; SP_ORD_TOTAL = 0;
  }
  const body = document.getElementById('s-salesorders-body');
  if (!keep) body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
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
        '<div style="display:flex;gap:6px;margin-top:6px">' +
          '<button class="btn btn-s" style="flex:1;padding:5px 8px;font-size:var(--fs-sm);min-width:0"'
          + ' onclick="spOrdSetStatus(' + Number(o.id) + ')">🔄 Состояние</button>' +
          '<button class="btn btn-s" style="flex:1;padding:5px 8px;font-size:var(--fs-sm);min-width:0"'
          + ' onclick="spOrdNote(' + Number(o.id) + ')">📝 Заметка</button>' +
        '</div>' +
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
  if (!keep) body.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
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
    const when = r.created_at ? new Date(r.created_at).toLocaleString('ru-RU') : '';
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
