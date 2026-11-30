// Стиль аватаров для создаваемых объектов присутствия.
//
// Вынесено из index.html отдельным файлом не ради порядка: страница целиком
// грузится при ПЕРВОМ открытии мини-аппа, и сторож
// tests/test_miniapp_lazy.test_first_open_budget это считает. Код, нужный
// только в форме создания присутствия, в первых килобайтах не нужен.
// Стиль аватаров для создаваемых объектов. `services/avatar_factory` рисует
// их в пяти стилях, у каждого свой набор фонов и рамок; в боте стиль выбирают
// из меню и смотрят контактный лист из двенадцати примеров ДО запуска. Дверь
// мини-аппа `avatar_style` принимала, а экран её никогда не отправлял.
let GP_AVATAR_STYLES = null;
async function gpAvatarStylesLoad() {
  const sel = document.getElementById('gpAvatarStyle');
  if (!sel) return;
  if (GP_AVATAR_STYLES) { gpAvatarPreview(); return; }
  let d;
  try {
    d = await api('/api/miniapp/presence/avatar_styles');
  } catch (e) {
    txt('gpAvatarNote', 'Стили аватаров не загрузились — создадим стилем по умолчанию.');
    return;
  }
  GP_AVATAR_STYLES = d;
  sel.innerHTML = listOf(d, 'styles').map(st =>
    '<option value="' + esc(st.key) + '"' + (st.key === d.default ? ' selected' : '') + '>'
    + esc(st.label) + ' · ' + num(st.variants) + ' '
    + plural(st.variants, 'вариант', 'варианта', 'вариантов') + '</option>').join('');
  // Без шрифтов аватары рисуются без надписей: молчать нельзя, иначе пустые
  // плашки прочитаются как поломка.
  txt('gpAvatarNote', d.fonts_available
    ? 'Примеры ниже — ровно то, что получится: двенадцать разных аватаров одного стиля.'
    : '⚠️ Шрифты на сервере недоступны — аватары будут без надписей.');
  gpAvatarPreview();
}
async function gpAvatarPreview() {
  const box = document.getElementById('gpAvatarPreview');
  const sel = document.getElementById('gpAvatarStyle');
  if (!box || !sel || !sel.value) return;
  // Картинку нельзя взять тегом img: двери мини-аппа требуют initData, а img
  // его не пошлёт. Поэтому PNG приходит data-URI внутри JSON.
  const pat = (document.getElementById('gpNamePattern') || {}).value || '';
  box.innerHTML = '<div class="spin-wrap"><div class="spin"></div></div>';
  try {
    const d = await api('/api/miniapp/presence/avatar_preview?style='
      + encodeURIComponent(sel.value) + (pat ? '&text=' + encodeURIComponent(pat) : ''));
    box.innerHTML = '<img src="' + esc(d.png) + '" alt="Примеры аватаров выбранного стиля"'
      + ' style="width:100%;border-radius:10px;display:block">';
  } catch (e) {
    // Из ошибки обязателен выход: экран грузится сам, и текст без кнопки —
    // тупик (сторож tests/test_miniapp_error_does_not_invent).
    box.innerHTML = errHtml(errRu(e, 'Примеры не нарисовались'), 'gpAvatarPreview()');
  }
}
