const get = id => document.getElementById(id);
const node = (tag, text, cls) => {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  if (cls) el.className = cls;
  return el;
};
const role = {manager: 'Менеджер', visitor: 'Посетитель', unknown: 'Неизвестно'};
const statusLabels = {met:'Выполнено', partial:'Частично', missed:'Пропущено', not_applicable:'Не применимо', unverifiable:'Нельзя проверить', answered:'Отвечено', promised:'Обещано уточнить', unanswered:'Осталось без ответа', unclear:'Неясно', addressed:'Отработано', attempted:'Частично отработано', ignored:'Без ответа по существу', available_reported:'Доступно со слов менеджера', unavailable_reported:'Недоступно со слов менеджера', restriction_reported:'Ограничение со слов менеджера', check_needed:'Нужна техническая проверка', unknown:'Неизвестно'};
const routeLabels = {submitted:'Заявка озвучена', considering:'Решение отложено', declined:'Отказ', technical_check:'Техническая проверка', unavailable_reported:'Подключение недоступно', consultation_only:'Справочный визит', agreed_not_submitted:'Согласие есть, заявки нет', unclear:'Исход неясен'};
const componentLabels = {first_payment:'Первый платёж', recurring:'Абонплата', prepayment:'Предоплата', installation:'Монтаж', terminal:'Терминал', router:'Роутер', connection:'Подключение', extra_work:'Допработы', total:'Итого'};
let examples = [];
let lookup = new Map();
let selected = null;

function setStatus(message, isError=false) {
  get('status').textContent = message;
  get('status').classList.toggle('error', isError);
}

function showCitation(id, quote) {
  const source = lookup.get(id);
  if (!source) return;
  if (selected) {
    const prior = lookup.get(selected);
    prior.text.textContent = prior.reply.text;
    prior.row.classList.remove('selected');
  }
  selected = id;
  source.text.replaceChildren();
  const start = quote ? source.reply.text.indexOf(quote) : -1;
  if (start >= 0) {
    source.text.append(source.reply.text.slice(0, start), node('mark', quote), source.reply.text.slice(start + quote.length));
  } else {
    source.text.textContent = source.reply.text;
  }
  source.row.classList.add('selected');
  for (const button of get('findings').querySelectorAll('[data-reply]')) {
    button.setAttribute('aria-pressed', String(button.dataset.reply === id));
  }
  source.row.scrollIntoView({block:'nearest'});
  source.row.focus({preventScroll:true});
}

function finding(title, text, references, quote) {
  const box = node('article', null, 'finding');
  if (title) box.append(node('strong', title));
  if (text) box.append(node('p', text));
  const chips = node('div', null, 'chips');
  for (const id of new Set(references || [])) {
    if (!lookup.has(id)) continue;
    const button = node('button', id, 'chip');
    button.type = 'button';
    button.dataset.reply = id;
    button.setAttribute('aria-label', 'Открыть реплику ' + id);
    button.setAttribute('aria-pressed', 'false');
    button.addEventListener('click', () => showCitation(id, quote));
    chips.append(button);
  }
  if (chips.childElementCount) box.append(chips);
  return box;
}

function group(label, rows) {
  if (!rows.length) return;
  const section = node('section', null, 'group');
  section.append(node('h3', label), ...rows);
  get('findings').append(section);
}

function render(payload) {
  const card = payload.result;
  const route = card.routing?.decision;
  const review = card.review;
  get('result').hidden = false;
  get('replies').replaceChildren();
  get('findings').replaceChildren();
  lookup = new Map();
  selected = null;
  get('route').textContent = routeLabels[route?.outcome || route?.status] || 'Требуется проверка';
  get('reply-count').textContent = 'Реплик: ' + card.transcript.replies.length;
  for (const reply of card.transcript.replies) {
    const row = node('li', null, 'reply');
    row.tabIndex = -1;
    const heading = node('div', null, 'reply-h');
    heading.append(node('span', reply.id, 'reply-id'), node('strong', role[reply.role] || reply.role));
    const text = node('p', reply.text);
    row.append(heading, text);
    lookup.set(reply.id, {row, text, reply});
    get('replies').append(row);
  }
  if (route?.evidence_ids?.length) group('Исход визита', [finding(get('route').textContent, route.application_reference, route.evidence_ids)]);
  if (!review) {
    get('findings').append(node('p', 'Для этого исхода подробный разбор отсутствует.', 'muted'));
    return;
  }
  const reason = review.decision_reason;
  if (reason.claim) group('Причина решения', [finding(null, reason.claim, reason.visitor_ids, reason.decision_quote)]);
  group('Договорённости', review.commitments.map(item => finding(item.action,
    [item.responsible_as_spoken, item.deadline_as_spoken, item.channel_as_spoken].filter(Boolean).join(' · '), item.evidence_ids)));
  group('Потребности и вопросы', [
    ...review.needs.map(item => finding(null, item.text, item.evidence_ids)),
    ...review.questions.map(item => finding(item.topic, statusLabels[item.status] || item.status, [...item.question_ids, ...item.answer_ids])),
  ]);
  group('Возражения', review.barriers.map(item => finding(null, item.description,
    [...item.visitor_ids, ...item.reason_question_ids, ...item.manager_response_ids, ...item.reaction_ids])));
  group('Предложения и смета', review.offers.map(offer => {
    const title = [offer.tariff_as_spoken, offer.period_as_spoken, offer.speed_as_spoken].filter(Boolean).join(' · ') || 'Озвученный вариант';
    const detail = offer.amounts.map(item => `${componentLabels[item.component] || 'Условие'} — ${item.text}`).join(' · ');
    return finding(title, detail, [...offer.evidence_ids, ...offer.amounts.flatMap(item => item.evidence_ids)]);
  }));
  group('Доступность', review.provider_positions.map(item => finding(statusLabels[item.status],
    [item.reason_as_spoken, item.duration_as_spoken, item.alternative_as_spoken].filter(Boolean).join(' · '), item.evidence_ids)));
  const titles = new Map(card.checklist_config.criteria.map(item => [item.id, item.title]));
  group('Чек-лист', payload.checklist_for_display.map(item => finding(`${titles.get(item.id) || item.id} · ${statusLabels[item.status] || item.status}`,
    item.finding, item.evidence_ids)));
  if (review.recommendation) group('Рекомендация', [finding(null, review.recommendation.text, review.recommendation.evidence_ids)]);
}

get('pick').addEventListener('click', () => get('file').click());
get('text').addEventListener('input', () => {
  get('examples').value = '';
  get('result').hidden = true;
  setStatus('');
});
get('file').addEventListener('change', async () => {
  const [file] = get('file').files;
  if (!file) return;
  get('examples').value = '';
  get('text').value = await file.text();
  get('result').hidden = true;
  setStatus(`${file.name} загружен. Нажмите «Разобрать диалог».`);
  get('file').value = '';
});
get('examples').addEventListener('change', () => {
  const example = examples.find(item => item.id === get('examples').value);
  if (!example) return;
  get('coverage').value = example.payload.source_coverage;
  get('text').value = example.payload.result.transcript.replies.map(reply => `${reply.id} | ${role[reply.role].toUpperCase()} | ${reply.text}`).join('\n');
  render(example.payload);
  setStatus('Открыт сохранённый результат. Для нового прогона нажмите «Разобрать диалог».');
});
get('run').addEventListener('click', async () => {
  const text = get('text').value;
  if (!text.trim()) {
    setStatus('Вставьте реплики или выберите TXT.', true);
    get('text').focus();
    return;
  }
  const disabled = ['run','pick','coverage','examples','text'];
  disabled.forEach(id => { get(id).disabled = true; });
  get('result').hidden = true;
  setStatus('Агент разбирает диалог…');
  try {
    const response = await fetch('/api/analyze', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({text, source_coverage:get('coverage').value})});
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || 'Ошибка анализа');
    render(payload);
    const failed = Object.values(payload.audit || {}).some(item => item.status === 'needs_review' && item.errors);
    setStatus(failed ? 'Анализ завершился с ошибкой. Результат требует проверки.' : 'Разбор получен.', failed);
  } catch (error) {
    setStatus(error.message, true);
  } finally {
    disabled.forEach(id => { get(id).disabled = false; });
  }
});

fetch('/api/examples').then(response => response.json()).then(data => {
  examples = data.examples;
  for (const item of examples) {
    const option = node('option', item.title);
    option.value = item.id;
    get('examples').append(option);
  }
  if (examples.length && !get('text').value.trim()) {
    get('examples').value = examples[0].id;
    get('examples').dispatchEvent(new Event('change'));
  }
}).catch(() => setStatus('Не удалось загрузить готовые примеры. Можно обработать свой TXT.', true));
