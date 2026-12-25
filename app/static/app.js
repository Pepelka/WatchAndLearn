/* WatchAndLearn MVP v1.4 — mobile-first vanilla JS */
(function () {
  'use strict';

  const app = document.getElementById('app');
  const toastEl = document.getElementById('toast');
  const page = document.body.dataset.page;
  const movieId = document.body.dataset.movieId ? Number(document.body.dataset.movieId) : null;

  // ---------- helpers ----------
  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  let toastTimer = null;
  function toast(msg, ms) {
    toastEl.textContent = msg;
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toastEl.hidden = true; }, ms || 2800);
  }
  function sleep(ms) { return new Promise((r) => setTimeout(r, ms)); }
  const ERR = { 409: 'Конфликт состояния', 404: 'Не найдено', 422: 'Некорректные данные' };
  async function api(path, opts) {
    const o = Object.assign({ headers: {} }, opts || {});
    if (o.body && !(o.body instanceof FormData)) {
      o.headers['Content-Type'] = 'application/json';
      if (typeof o.body !== 'string') o.body = JSON.stringify(o.body);
    }
    const res = await fetch(path, o);
    let data = null;
    const ct = res.headers.get('content-type') || '';
    if (res.status !== 204) {
      if (ct.includes('application/json')) data = await res.json();
      else data = await res.text();
    }
    if (!res.ok) {
      const err = new Error((data && data.detail) || ERR[res.status] || ('Ошибка ' + res.status));
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }
  function qs(obj) {
    const p = new URLSearchParams();
    Object.keys(obj).forEach((k) => { if (obj[k] !== undefined && obj[k] !== null && obj[k] !== '') p.set(k, obj[k]); });
    const s = p.toString();
    return s ? '?' + s : '';
  }

  // ---------- audio ----------
  let unlocked = false;
  let currentAudio = null;
  function unlockAudio() {
    if (unlocked) return;
    unlocked = true;
    try {
      const a = new Audio('data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQAAAAA=');
      a.play().catch(() => {});
    } catch (e) { /* ignore */ }
  }
  function playAudio(url) {
    if (!url) return;
    if (currentAudio) { try { currentAudio.pause(); } catch (e) {} }
    currentAudio = new Audio(url);
    currentAudio.play().catch(() => {});
  }
  async function pollAudio(cardId, kind, tries) {
    const n = tries == null ? 8 : tries;
    for (let i = 0; i < n; i++) {
      await sleep(1500);
      try {
        const c = await api('/api/cards/' + cardId);
        const a = c.audio[kind];
        if (a && a.audio_url) return a;
        if (a && a.attempts >= 3 && !a.pending) return a;
        if (a && a.attempts >= 3 && a.pending && a.error) return a;
      } catch (e) { return null; }
    }
    return null;
  }
  async function requestAudio(cardId, kind) {
    const res = await fetch('/api/cards/' + cardId + '/audio', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ kind }),
    });
    const data = await res.json();
    if (res.status === 200 && data.audio_url) { playAudio(data.audio_url); return data; }
    toast('Генерируется озвучка…');
    const a = await pollAudio(cardId, kind, 8);
    if (a && a.audio_url) { playAudio(a.audio_url); toast('Озвучка готова'); }
    else toast('Озвучка пока не готова, попробуйте позже');
    return a || data;
  }
  async function requestWordAudio(movieId, lemma, text) {
    unlockAudio();
    const base = '/api/movies/' + movieId + '/words/' + encodeURIComponent(lemma) + '/audio';
    const surface = text || lemma;
    let res = await fetch(base, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text: surface }),
    });
    let data = await res.json();
    if (res.status === 200 && data.audio_url) { playAudio(data.audio_url); return data; }
    if (res.status !== 202) {
      throw new Error((data && data.detail) || (data && data.error) || ('Ошибка ' + res.status));
    }
    toast('Генерируется озвучка…');
    for (let i = 0; i < 12; i++) {
      await sleep(1000);
      res = await fetch(base + qs({ text: surface }));
      data = await res.json();
      if (res.status === 200 && data.audio_url) { playAudio(data.audio_url); return data; }
      if (res.status !== 202) {
        throw new Error((data && data.detail) || (data && data.error) || ('Ошибка ' + res.status));
      }
    }
    throw new Error('Озвучка пока не готова, попробуйте позже');
  }

  // ================================================================ MOVIES
  async function initMovies() {
    app.innerHTML =
      '<h1>Фильмы</h1>' +
      '<div class="card">' +
        '<div class="row between"><strong>Загрузить субтитры</strong></div>' +
        '<label>Файл (.srt / .vtt)</label><input id="imp-file" type="file" accept=".srt,.vtt" class="wide">' +
        '<label>Язык</label><select id="imp-lang"><option value="en">English</option><option value="es">Español</option></select>' +
        '<label>Название (по желанию)</label><input id="imp-title" class="wide" placeholder="Из имени файла">' +
        '<div class="row" style="margin-top:10px"><button class="primary" id="imp-btn">Импортировать</button></div>' +
      '</div>' +
      '<div class="card" id="search-card">' +
        '<div class="row between"><strong>Найти субтитры онлайн</strong><span class="muted">TMDB + OpenSubtitles</span></div>' +
        '<form id="search-form" hx-get="/movies/search" hx-target="#search-results" hx-swap="innerHTML" ' +
          'hx-indicator="#search-spin" hx-trigger="submit">' +
          '<label>Название фильма или сериала</label>' +
          '<input id="search-q" name="q" class="wide" placeholder="Например, Inception" autocomplete="off" required>' +
          '<div class="row" style="margin-top:8px">' +
            '<select id="search-lang" name="lang"><option value="en">English</option><option value="es">Español</option></select>' +
            '<button class="primary" type="submit" id="search-btn">Искать</button>' +
            '<span id="search-spin" class="htmx-indicator muted">Поиск…</span>' +
          '</div>' +
        '</form>' +
        '<div id="search-results" class="search-results"></div>' +
      '</div>' +
      '<h2>Мои фильмы</h2><div id="movies-list"><div class="list-empty">Загрузка…</div></div>';

    document.getElementById('imp-btn').addEventListener('click', async () => {
      const f = document.getElementById('imp-file').files[0];
      if (!f) { toast('Выберите файл'); return; }
      const fd = new FormData();
      fd.append('file', f);
      fd.append('language', document.getElementById('imp-lang').value);
      const t = document.getElementById('imp-title').value.trim();
      if (t) fd.append('title', t);
      try {
        const m = await api('/api/movies/import', { method: 'POST', body: fd });
        toast('Импортировано: ' + m.title + ' (' + m.lines_count + ' реплик)');
        document.getElementById('imp-file').value = '';
        document.getElementById('imp-title').value = '';
        loadMovies();
      } catch (e) { toast(e.message, 4000); }
    });

    // Онлайн-поиск субтитров (HTMX-фрагменты рендерит сервер: /movies/search и /movies/import-remote).
    const searchResults = document.getElementById('search-results');
    if (searchResults) {
      searchResults.addEventListener('htmx:afterSwap', (ev) => {
        const t = ev.target;
        if (t && t.id === 'search-status' && t.textContent && t.querySelector('.badge.ok')) {
          toast(t.textContent.trim(), 3500);
          loadMovies();
        }
      });
      searchResults.addEventListener('htmx:responseError', () => {
        toast('Поиск недоступен: проверьте ключи TMDB_API_KEY и OPENSUBTITLES_API_KEY', 4500);
      });
    }

    async function loadMovies() {
      const box = document.getElementById('movies-list');
      try {
        const movies = await api('/api/movies');
        if (!movies.length) { box.innerHTML = '<div class="list-empty">Фильмов пока нет</div>'; return; }
        box.innerHTML = movies.map((m) =>
          '<div class="card" data-id="' + m.id + '">' +
            '<div class="row between">' +
              '<div><strong>' + esc(m.title) + '</strong> <span class="badge">' + esc(m.language) + '</span>' +
              (m.watched ? ' <span class="badge pend">просмотрен</span>' : '') +
              '<div class="muted">' + m.lines_count + ' реплик</div></div>' +
            '</div>' +
            '<div class="row" style="margin-top:8px">' +
              '<a class="btn" href="/movies/' + m.id + '">До просмотра</a>' +
              '<a class="btn" href="/movies/' + m.id + '/script">Читалка</a>' +
              '<button data-act="watched">' + (m.watched ? 'Не просмотрен' : 'Фильм просмотрен') + '</button>' +
              '<button data-act="rename">Переименовать</button>' +
              '<button class="danger" data-act="delete">Удалить</button>' +
            '</div>' +
          '</div>').join('');
      } catch (e) { box.innerHTML = '<div class="list-empty">' + esc(e.message) + '</div>'; }
    }
    document.getElementById('movies-list').addEventListener('click', async (ev) => {
      const btn = ev.target.closest('button[data-act]');
      if (!btn) return;
      const card = btn.closest('.card');
      const id = Number(card.dataset.id);
      const act = btn.dataset.act;
      try {
        if (act === 'watched') {
          const watched = btn.textContent.indexOf('Не просмотрен') === 0 ? 0 : 1;
          await api('/api/movies/' + id, { method: 'PATCH', body: { watched } });
          loadMovies();
        } else if (act === 'rename') {
          const cur = card.querySelector('strong').textContent;
          const title = prompt('Новое название:', cur);
          if (title == null) return;
          await api('/api/movies/' + id, { method: 'PATCH', body: { title } });
          loadMovies();
        } else if (act === 'delete') {
          if (!confirm('Удалить фильм? Карточки и снимки контекста сохранятся.')) return;
          await api('/api/movies/' + id, { method: 'DELETE' });
          loadMovies();
        }
      } catch (e) { toast(e.message, 4000); }
    });
    loadMovies();
  }

  // ============================================================== PREWATCH
  async function initPrewatch() {
    app.innerHTML =
      '<div class="row between"><h1 id="pw-title">До просмотра</h1>' +
      '<a class="btn" href="/movies/' + movieId + '/script">Читалка</a></div>' +
      '<div class="row" id="pw-meta" style="margin-bottom:8px"></div>' +
      '<div class="card" id="pw-filter">' +
        '<div class="row between"><strong>Лексический фильтр</strong><span id="pw-zipf-val" class="badge pend">—</span></div>' +
        '<input id="pw-zipf" type="range" min="3" max="5.5" step="0.1" value="4.3" class="wide zipf-range">' +
        '<div class="row" id="pw-presets" style="margin-top:4px"></div>' +
        '<div id="pw-funnel" class="funnel muted" style="margin-top:8px"></div>' +
        '<div class="row" style="margin-top:8px">' +
          '<button id="pw-know-all" type="button">Знаю всё показанное</button>' +
          '<span class="muted">порог: чем ниже, тем больше слов; редкие слова — первыми</span>' +
        '</div>' +
      '</div>' +
      '<div class="card" id="pw-wrap"><div id="pw-list"><div class="list-empty">Загрузка…</div></div>' +
      '<div class="row" style="margin-top:10px"><button id="pw-more" class="hidden">Показать ещё</button></div></div>';

    const state = {
      movie: null, items: [], total: null, hasMore: false, busy: false,
      zipf: null, lang: 'en', presets: [], filter: false, funnel: null, requestId: 0,
    };

    function applyLexicon(data) {
      state.lang = data.language || state.lang;
      state.zipf = data.zipf_cutoff;
      state.presets = data.presets || [];
      state.filter = true;
      const slider = document.getElementById('pw-zipf');
      slider.min = data.zipf_min != null ? data.zipf_min : 3;
      slider.max = data.zipf_max != null ? data.zipf_max : 5.5;
      slider.step = data.zipf_step != null ? data.zipf_step : 0.1;
      slider.value = data.zipf_cutoff;
      document.getElementById('pw-zipf-val').textContent = 'Zipf ≤ ' + Number(data.zipf_cutoff).toFixed(1);
      renderPresets(data.preset);
      if (data.funnel) { state.funnel = data.funnel; renderFunnel(); }
    }
    function renderPresets(activeId) {
      const box = document.getElementById('pw-presets');
      box.innerHTML = state.presets.map((p) =>
        '<button type="button" class="preset' + (p.id === activeId ? ' active' : '') + '" data-preset="' + esc(p.id) + '" data-cutoff="' + esc(p.zipf_cutoff) + '">' +
        esc(p.id) + ' <span class="muted">' + esc(p.label || '') + '</span></button>'
      ).join('');
    }
    function presetById(id) {
      return state.presets.find((p) => p.id === id) || null;
    }
    function renderFunnel() {
      const el = document.getElementById('pw-funnel');
      const f = state.funnel;
      if (!f) { el.textContent = ''; return; }
      const parts = [
        'лемм в фильме: ' + f.total,
        'знакомые (−' + f.known + ')',
        'карточки (−' + f.cards + ')',
        'не та часть речи (−' + f.pos + ')',
        'имена/сущности (−' + f.proper_entity + ')',
        'слишком частые по Zipf (−' + f.zipf + ')',
        'осталось: ' + f.kept + ' (из них повторяются ' + f.repeated + ')',
      ];
      el.innerHTML = parts.map((p) => '<span class="funnel-part">' + esc(p) + '</span>').join(' → ');
    }

    async function loadMovie() {
      try {
        state.movie = await api('/api/movies/' + movieId);
        state.lang = state.movie.language;
        document.getElementById('pw-title').textContent = state.movie.title;
        renderMeta();
      } catch (e) { toast(e.message); }
      try {
        const lex = await api('/api/movies/' + movieId + '/lexicon');
        applyLexicon(lex);
      } catch (e) {
        // Сервер без /lexicon — работаем в прежнем режиме «До просмотра».
        state.filter = false;
        document.getElementById('pw-filter').classList.add('hidden');
      }
      loadPage(true);
    }
    function renderMeta() {
      const m = state.movie;
      document.getElementById('pw-meta').innerHTML =
        '<span class="badge">' + esc(m.language) + '</span>' +
        (m.watched ? '<span class="badge pend">просмотрен</span>' : '<span class="badge">не просмотрен</span>') +
        '<button id="pw-watched">' + (m.watched ? 'Отметить непросмотренным' : 'Фильм просмотрен') + '</button>';
      document.getElementById('pw-watched').addEventListener('click', async () => {
        try {
          state.movie = await api('/api/movies/' + movieId, { method: 'PATCH', body: { watched: state.movie.watched ? 0 : 1 } });
          renderMeta();
        } catch (e) { toast(e.message); }
      });
    }
    async function loadPage(reset) {
      if (state.busy) return;
      state.busy = true;
      const myReq = ++state.requestId;
      try {
        const offset = reset ? 0 : state.items.length;
        const params = { offset, limit: 25 };
        if (state.filter && state.zipf != null) params.zipf = state.zipf;
        const data = await api('/api/movies/' + movieId + '/prewatch' + qs(params));
        if (myReq !== state.requestId) { state.busy = false; return; }
        // При перезагрузке с нуля старые элементы уже не относятся к новой выдаче.
        const known = reset ? new Set() : new Set(state.items.map((w) => w.lemma));
        const fresh = data.items.filter((w) => !known.has(w.lemma));
        state.items = reset ? fresh : state.items.concat(fresh);
        state.total = data.total;
        state.hasMore = data.has_more;
        if (data.funnel) { state.funnel = data.funnel; renderFunnel(); }
        if (data.zipf_cutoff != null) {
          document.getElementById('pw-zipf-val').textContent = 'Zipf ≤ ' + Number(data.zipf_cutoff).toFixed(1);
        }
        renderList();
      } catch (e) {
        toast(e.message, 4000);
        if (reset && !state.items.length) {
          state.hasMore = false;
          document.getElementById('pw-list').innerHTML = '<div class="list-empty">' + esc(e.message) + '</div>';
        }
      }
      state.busy = false;
    }
    let zipfTimer = null;
    let prefsTimer = null;
    function setZipf(value, persist) {
      const v = Math.round(Math.max(3, Math.min(5.5, Number(value))) * 10) / 10;
      state.zipf = v;
      const slider = document.getElementById('pw-zipf');
      if (Number(slider.value) !== v) slider.value = v;
      document.getElementById('pw-zipf-val').textContent = 'Zipf ≤ ' + v.toFixed(1);
      const exact = state.presets.find((p) => Math.abs(Number(p.zipf_cutoff) - v) < 0.05);
      renderPresets(exact ? exact.id : null);
      clearTimeout(zipfTimer);
      zipfTimer = setTimeout(() => { loadPage(true); }, 220);
      if (persist) {
        clearTimeout(prefsTimer);
        prefsTimer = setTimeout(async () => {
          try {
            await api('/api/lexicon/prefs/' + encodeURIComponent(state.lang), { method: 'PUT', body: { zipf_cutoff: v } });
          } catch (e) { /* настройка не критична для просмотра */ }
        }, 500);
      }
    }
    const zipfSlider = document.getElementById('pw-zipf');
    if (zipfSlider) {
      zipfSlider.addEventListener('input', () => setZipf(zipfSlider.value, false));
      zipfSlider.addEventListener('change', () => setZipf(zipfSlider.value, true));
    }
    const presetsBox = document.getElementById('pw-presets');
    if (presetsBox) {
      presetsBox.addEventListener('click', (ev) => {
        const btn = ev.target.closest('button[data-preset]');
        if (!btn) return;
        const p = presetById(btn.dataset.preset);
        if (p) setZipf(p.zipf_cutoff, true);
      });
    }
    const knowAllBtn = document.getElementById('pw-know-all');
    if (knowAllBtn) {
      knowAllBtn.addEventListener('click', async () => {
        if (state.busy || !state.items.length) { toast('Показанных слов нет'); return; }
        const lemmas = state.items.map((w) => w.lemma);
        state.busy = true;
        knowAllBtn.disabled = true;
        try {
          const res = await api('/api/movies/' + movieId + '/known-all', { method: 'POST', body: { lemmas } });
          state.items = state.items.filter((w) => lemmas.indexOf(w.lemma) < 0);
          state.busy = false;
          toast('Отмечено известными: ' + (res.added != null ? res.added : lemmas.length));
          renderList();
          await loadPage(true);
        } catch (e) { toast(e.message, 4000); state.busy = false; }
        knowAllBtn.disabled = false;
      });
    }
    function renderList() {
      const list = document.getElementById('pw-list');
      if (!state.items.length) {
        list.innerHTML = state.hasMore
          ? '<div class="list-empty">Загрузка следующей группы…</div>'
          : '<div class="list-empty">Новых слов для изучения нет</div>';
        document.getElementById('pw-more').classList.add('hidden');
        return;
      }
      list.innerHTML = state.items.map((w) =>
        '<div class="word-row" data-lemma="' + esc(w.lemma) + '">' +
          '<div class="word-main"><div class="lemma">' + esc(w.surface_top) + '</div>' +
          '<div class="muted">' + esc(w.lemma) +
            (w.lemma_pos ? ' · ' + esc(w.lemma_pos) : '') +
            ' · ' + w.frequency + '×' +
            (w.zipf != null ? ' · zipf ' + Number(w.zipf).toFixed(1) : '') + '</div></div>' +
          '<button type="button" class="audio-btn" data-act="say" title="Озвучить слово" aria-label="Озвучить слово">🔊</button>' +
          '<button class="primary" data-act="learn">Учить</button>' +
          '<button data-act="known">Знаю</button>' +
        '</div>').join('');
      const more = document.getElementById('pw-more');
      if (state.hasMore) { more.classList.remove('hidden'); more.textContent = 'Показать ещё (' + state.items.length + ' из ' + state.total + ')'; }
      else more.classList.add('hidden');
    }
    document.getElementById('pw-more').addEventListener('click', () => loadPage(false));
    document.getElementById('pw-list').addEventListener('click', async (ev) => {
      const btn = ev.target.closest('button[data-act]');
      if (!btn) return;
      const row = btn.closest('.word-row');
      if (!row) return;
      const lemma = row.dataset.lemma;
      const w = state.items.find((x) => x.lemma === lemma);
      if (!w) return;
      const act = btn.dataset.act;
      if (act === 'say') {
        if (btn.dataset.busy === '1') return;
        btn.dataset.busy = '1';
        btn.disabled = true;
        const label = btn.textContent;
        btn.textContent = '…';
        try {
          await requestWordAudio(movieId, lemma, w.surface_top);
        } catch (e) { toast(e.message, 4000); }
        btn.disabled = false;
        btn.dataset.busy = '';
        btn.textContent = label;
        return;
      }
      if (state.busy) return;
      state.busy = true;
      btn.disabled = true;
      try {
        if (act === 'known') {
          await api('/api/movies/' + movieId + '/words/' + encodeURIComponent(lemma) + '/known', { method: 'POST' });
          state.items = state.items.filter((x) => x.lemma !== lemma);
          renderList();
          toast('Слово отмечено как известное');
        } else {
          const res = await api('/api/movies/' + movieId + '/words/' + encodeURIComponent(lemma) + '/learn', { method: 'POST' });
          state.items = state.items.filter((x) => x.lemma !== lemma);
          renderList();
          const c = res.card;
          if (c.translation_status === 'ok') toast('Карточка: ' + c.phrase + ' — ' + c.translation, 4000);
          else if (c.translation_status === 'pending') toast('Карточка создана, перевод можно повторить позже', 4000);
          else toast('Карточка создана, но перевод не получен (' + (c.translation_error || 'ошибка') + ')', 4500);
        }
        state.busy = false;
        // Все слова показанной группы отмечены — автоматически грузим следующую.
        if (!state.items.length && state.hasMore) await loadPage(true);
      } catch (e) {
        toast(e.message, 4000);
        state.busy = false;
      }
    });
    loadMovie();
  }

  // ================================================================ READER
  function tokenizeLine(text) {
    const re = /[\p{L}\p{N}]+(?:['’][\p{L}\p{N}]+)*|[^\s\p{L}\p{N}]+|\s+/gu;
    const out = [];
    let m;
    let wi = 0;
    while ((m = re.exec(text)) !== null) {
      const tok = m[0];
      if (/^[\p{L}\p{N}]/u.test(tok)) {
        out.push({ type: 'word', text: tok, wi: wi++, start: m.index, end: m.index + tok.length });
      } else {
        out.push({ type: 'other', text: tok });
      }
    }
    return out;
  }
  function renderLineHtml(line) {
    const parts = tokenizeLine(line.text);
    return parts.map((p) => p.type === 'word'
      ? '<span class="word" data-wi="' + p.wi + '">' + esc(p.text) + '</span>'
      : esc(p.text)).join('');
  }

  async function initReader() {
    app.innerHTML =
      '<div class="row between"><h1 id="rd-title">Читалка</h1>' +
      '<a class="btn" href="/movies/' + movieId + '">До просмотра</a></div>' +
      '<div class="row" id="rd-meta" style="margin-bottom:8px"></div>' +
      '<div id="rd-lines"><div class="list-empty">Загрузка…</div></div>' +
      '<div class="row" style="margin-top:10px"><button id="rd-more" class="hidden">Показать ещё</button></div>' +
      '<div id="rd-panel" class="card" style="position:sticky;bottom:10px;margin-top:10px" hidden></div>';

    let movie = null;
    const lines = [];
    let selected = null; // {line, lo, hi, words, text}
    let panelLine = null;

    try { movie = await api('/api/movies/' + movieId); } catch (e) { toast(e.message); }
    if (movie) {
      document.getElementById('rd-title').textContent = movie.title;
      document.getElementById('rd-meta').innerHTML = '<span class="badge">' + esc(movie.language) + '</span><span class="muted">Тап по слову — перевод; тап по двум словам — фраза</span>';
    }
    async function loadLines(afterSeq) {
      try {
        const data = await api('/api/movies/' + movieId + '/script' + qs({ after_seq: afterSeq || 0, limit: 300 }));
        const box = document.getElementById('rd-lines');
        if (!afterSeq) box.innerHTML = '';
        data.items.forEach((ln) => {
          lines.push(ln);
          const div = document.createElement('div');
          div.className = 'reader-line';
          div.dataset.lineId = ln.id;
          div.innerHTML = '<span class="seq">' + ln.seq_num + '</span>' + renderLineHtml(ln);
          box.appendChild(div);
        });
        const more = document.getElementById('rd-more');
        if (data.has_more) {
          more.classList.remove('hidden');
          more.onclick = () => loadLines(data.items.length ? data.items[data.items.length - 1].seq_num : afterSeq);
        } else more.classList.add('hidden');
      } catch (e) { document.getElementById('rd-lines').innerHTML = '<div class="list-empty">' + esc(e.message) + '</div>'; }
    }

    function findLine(lineId) { return lines.find((l) => l.id === lineId); }
    function clearSelection() {
      selected = null;
      document.querySelectorAll('.word.selected').forEach((el) => el.classList.remove('selected'));
      document.querySelectorAll('.reader-line.active').forEach((el) => el.classList.remove('active'));
    }
    function applySelection() {
      document.querySelectorAll('.word.selected').forEach((el) => el.classList.remove('selected'));
      document.querySelectorAll('.reader-line.active').forEach((el) => el.classList.remove('active'));
      if (!selected) return;
      const lineEl = document.querySelector('.reader-line[data-line-id="' + selected.line.id + '"]');
      if (!lineEl) return;
      lineEl.classList.add('active');
      lineEl.querySelectorAll('.word').forEach((el) => {
        const wi = Number(el.dataset.wi);
        if (wi >= selected.lo && wi <= selected.hi) el.classList.add('selected');
      });
    }
    function computeSelection(line, lo, hi) {
      const words = tokenizeLine(line.text).filter((p) => p.type === 'word');
      const a = words[lo], b = words[hi];
      if (!a || !b) return null;
      return { line, lo, hi, words, text: line.text.slice(a.start, b.end) };
    }

    async function showPanel(mode) {
      const panel = document.getElementById('rd-panel');
      panel.hidden = false;
      if (mode === 'line') {
        panelLine = { line: selected ? selected.line : panelLine && panelLine.line, text: panelLine && panelLine.line ? panelLine.line.text : '' };
      } else {
        panelLine = { line: selected.line, text: selected.text };
      }
      panel.innerHTML =
        '<div class="row between"><strong>' + (mode === 'line' ? 'Строка целиком' : esc(panelLine.text)) + '</strong>' +
        '<button data-act="close">✕</button></div>' +
        '<div id="rd-trans" class="muted" style="margin:8px 0">Перевод…</div>' +
        '<div class="row">' +
          (mode === 'line' ? '' : '<button class="primary" data-act="card">В карточки</button>') +
          '<button data-act="line">Перевести всю строку</button>' +
          '<button data-act="sound">Озвучить</button>' +
        '</div>';
      const transEl = document.getElementById('rd-trans');
      panel.querySelector('[data-act="close"]').onclick = () => { panel.hidden = true; clearSelection(); };
      panel.querySelector('[data-act="line"]').onclick = () => { selected = selected || { line: (panelLine && panelLine.line) || lines[0], lo: 0, hi: 0 }; showPanel('line'); };
      panel.querySelector('[data-act="sound"]').onclick = () => {
        try {
          const u = new SpeechSynthesisUtterance(panelLine.text);
          u.lang = movie.language === 'en' ? 'en-US' : 'es-ES';
          speechSynthesis.speak(u);
        } catch (e) { toast('Синтез речи недоступен'); }
      };
      const cardBtn = panel.querySelector('[data-act="card"]');
      if (cardBtn) cardBtn.onclick = async () => {
        if (!selected) return;
        cardBtn.disabled = true;
        try {
          const res = await api('/api/cards', {
            method: 'POST',
            body: { language: movie.language, text: selected.text, movie_id: movieId, context_line_id: selected.line.id },
          });
          const c = res.card;
          if (res.created) toast('Карточка: ' + c.phrase + ' — ' + (c.translation || 'перевод не получен'), 4000);
          else toast(res.context_filled ? 'Карточка уже есть, контекст дополнен' : 'Карточка уже есть: ' + c.phrase, 3500);
          panel.hidden = true;
          clearSelection();
        } catch (e) { toast(e.message, 4000); }
        cardBtn.disabled = false;
      };
      try {
        const res = await api('/api/translate', {
          method: 'POST',
          body: { source_lang: movie.language, text: panelLine.text, context: panelLine.line ? panelLine.line.text : null },
        });
        if (panel.hidden) return;
        transEl.textContent = res.status === 'ok' && res.translation ? res.translation : ('Нет перевода: ' + (res.error_code || res.status));
      } catch (e) { if (!panel.hidden) transEl.textContent = 'Ошибка перевода: ' + e.message; }
    }

    document.getElementById('rd-lines').addEventListener('click', (ev) => {
      const el = ev.target.closest('.word');
      if (!el) return;
      const lineEl = el.closest('.reader-line');
      const line = findLine(Number(lineEl.dataset.lineId));
      if (!line) return;
      const wi = Number(el.dataset.wi);
      let lo, hi;
      if (selected && selected.line.id === line.id) {
        if (selected.lo === selected.hi && selected.lo === wi) { clearSelection(); document.getElementById('rd-panel').hidden = true; return; }
        if (wi >= selected.lo && wi <= selected.hi) { lo = hi = wi; }
        else { lo = Math.min(selected.lo, wi); hi = Math.max(selected.hi, wi); }
      } else { lo = hi = wi; }
      selected = computeSelection(line, lo, hi);
      if (!selected) return;
      applySelection();
      showPanel('phrase');
    });

    document.getElementById('rd-lines').addEventListener('dblclick', (ev) => {
      const lineEl = ev.target.closest('.reader-line');
      if (!lineEl) return;
      const line = findLine(Number(lineEl.dataset.lineId));
      if (!line) return;
      selected = { line, lo: 0, hi: 0, text: line.text, words: [] };
      applySelection();
      showPanel('line');
    });

    loadLines(0);
  }

  // ================================================================= CARDS
  const STATE_LABEL = { new: 'новые', learning: 'изучаются', review: 'повторение', relearning: 'переучивание' };
  const TSTATUS_BADGE = { ok: 'ok', pending: 'pend', error: 'err' };

  async function initCards() {
    app.innerHTML =
      '<h1>Карточки</h1>' +
      '<div class="card">' +
        '<div class="row">' +
          '<select id="f-lang"><option value="">Все языки</option><option value="en">en</option><option value="es">es</option></select>' +
          '<select id="f-state"><option value="">Все статусы</option><option value="new">new</option><option value="learning">learning</option><option value="review">review</option><option value="relearning">relearning</option></select>' +
          '<select id="f-ts"><option value="">Перевод: любой</option><option value="ok">ok</option><option value="pending">pending</option><option value="error">error</option></select>' +
          '<label class="row" style="margin:0;gap:4px"><input type="checkbox" id="f-audio" style="min-height:auto"> озвучка pending</label>' +
        '</div>' +
        '<div class="row" style="margin-top:8px">' +
          '<input id="f-q" class="wide" placeholder="Поиск по фразе или переводу" style="flex:1">' +
          '<button class="primary" id="f-go">Найти</button>' +
        '</div>' +
      '</div>' +
      '<div id="cards-list"><div class="list-empty">Загрузка…</div></div>';

    let items = [];
    let busy = false;
    async function loadCards() {
      const box = document.getElementById('cards-list');
      box.innerHTML = '<div class="list-empty">Загрузка…</div>';
      try {
        const data = await api('/api/cards' + qs({
          language: document.getElementById('f-lang').value,
          state: document.getElementById('f-state').value,
          translation_status: document.getElementById('f-ts').value,
          audio_pending: document.getElementById('f-audio').checked ? 1 : '',
          q: document.getElementById('f-q').value.trim(),
          limit: 100,
        }));
        items = data.items;
        renderCards();
      } catch (e) { box.innerHTML = '<div class="list-empty">' + esc(e.message) + '</div>'; }
    }
    function audioBadge(c, kind) {
      const a = c.audio[kind];
      if (!a) return '';
      if (a.audio_url) return ' <span class="badge ok" data-audio-ready="1">✓</span>';
      if (a.pending) return ' <span class="badge pend">… ' + a.attempts + '/3</span>';
      return '';
    }
    function renderCards() {
      const box = document.getElementById('cards-list');
      if (!items.length) { box.innerHTML = '<div class="list-empty">Карточек не найдено</div>'; return; }
      box.innerHTML = items.map((c) =>
        '<div class="card" data-id="' + c.id + '">' +
          '<div class="row between">' +
            '<div style="flex:1;min-width:0">' +
              '<div class="row"><strong style="font-size:18px">' + esc(c.phrase) + '</strong>' +
                '<span class="badge">' + esc(c.language) + '</span>' +
                '<span class="badge">' + esc(c.card_type) + '</span>' +
                '<span class="badge">' + esc(STATE_LABEL[c.state] || c.state) + '</span>' +
                '<span class="badge ' + (TSTATUS_BADGE[c.translation_status] || '') + '">перевод: ' + esc(c.translation_status) + '</span>' +
              '</div>' +
              '<div style="margin-top:6px">' + (c.translation ? esc(c.translation) : '<span class="muted">— нет перевода —</span>') + '</div>' +
              (c.lemma ? '<div class="muted">lemma: ' + esc(c.lemma) + '</div>' : '') +
              '<div class="context-box muted" data-context="' + (c.context_line ? esc(c.context_line) : '') + '" style="margin-top:6px">' +
                (c.context_line ? esc(c.context_line) : (c.context_line_id ? '<button data-act="reveal">Показать контекст</button>' : '<span>без контекста</span>')) +
              '</div>' +
              (c.translation_error ? '<div class="muted">ошибка: ' + esc(c.translation_error) + '</div>' : '') +
            '</div>' +
          '</div>' +
          '<div class="row" style="margin-top:10px">' +
            '<button class="audio-btn" data-act="audio-phrase" title="Озвучить фразу">🔊 ' + esc(c.phrase.slice(0, 14)) + audioBadge(c, 'phrase') + '</button>' +
            (c.context_line_id ? '<button class="audio-btn" data-act="audio-context" title="Озвучить контекст">🔊 контекст' + audioBadge(c, 'context') + '</button>' : '') +
            (c.translation_status !== 'ok' ? '<button class="blue" data-act="translate">Перевести</button>' : '') +
            '<button data-act="edit">Изменить перевод</button>' +
            '<button data-act="reset">Сбросить прогресс</button>' +
            '<button data-act="retire">Уже знаю</button>' +
            '<button class="danger" data-act="delete">Удалить</button>' +
          '</div>' +
        '</div>').join('');
    }
    document.getElementById('f-go').addEventListener('click', loadCards);
    document.getElementById('f-lang').addEventListener('change', loadCards);
    document.getElementById('f-state').addEventListener('change', loadCards);
    document.getElementById('f-ts').addEventListener('change', loadCards);
    document.getElementById('f-audio').addEventListener('change', loadCards);
    document.getElementById('cards-list').addEventListener('click', async (ev) => {
      const btn = ev.target.closest('button[data-act]');
      if (!btn) return;
      const cardEl = btn.closest('.card');
      const id = Number(cardEl.dataset.id);
      const c = items.find((x) => x.id === id);
      const act = btn.dataset.act;
      if (!c || busy) return;
      try {
        if (act === 'audio-phrase' || act === 'audio-context') {
          const kind = act === 'audio-phrase' ? 'phrase' : 'context';
          const a = c.audio[kind];
          if (a && a.audio_url) { playAudio(a.audio_url); return; }
          if (a && a.pending && a.attempts >= 3) {
            busy = true; await requestAudio(id, kind); busy = false; loadCards(); return;
          }
          busy = true; const res = await requestAudio(id, kind); busy = false; loadCards();
        } else if (act === 'reveal') {
          const full = await api('/api/cards/' + id);
          cardEl.querySelector('.context-box').innerHTML = full.context_line ? esc(full.context_line) : '<span class="muted">контекст недоступен</span>';
        } else if (act === 'translate') {
          busy = true; btn.disabled = true;
          const res = await api('/api/cards/' + id + '/translate', { method: 'POST' });
          Object.assign(c, res.card);
          if (c.translation_status === 'ok') toast('Перевод: ' + c.translation, 4000);
          else toast('Перевод не получен: ' + (c.translation_error || c.translation_status), 4000);
          busy = false; renderCards();
        } else if (act === 'edit') {
          const val = prompt('Перевод:', c.translation || '');
          if (val == null) return;
          busy = true;
          const res = await api('/api/cards/' + id, { method: 'PATCH', body: { translation: val } });
          Object.assign(c, res.card); busy = false; renderCards(); toast('Перевод сохранён');
        } else if (act === 'reset') {
          if (!confirm('Сбросить прогресс карточки? История повторений сохранится.')) return;
          busy = true;
          const res = await api('/api/cards/' + id + '/reset', { method: 'POST' });
          Object.assign(c, res.card); busy = false; renderCards(); toast('Прогресс сброшен');
        } else if (act === 'retire') {
          if (!confirm('Пометить «Уже знаю» и удалить карточку?')) return;
          busy = true;
          await api('/api/cards/' + id, { method: 'PATCH', body: { retire: true } });
          items = items.filter((x) => x.id !== id); busy = false; renderCards(); toast('Карточка удалена, слово отмечено как известное');
        } else if (act === 'delete') {
          if (!confirm('Удалить карточку? История повторений сохранится.')) return;
          busy = true;
          await api('/api/cards/' + id, { method: 'DELETE' });
          items = items.filter((x) => x.id !== id); busy = false; renderCards(); toast('Карточка удалена');
        }
      } catch (e) { busy = false; toast(e.message, 4000); renderCards(); }
    });
    loadCards();
  }

  // ================================================================ REVIEW
  async function initReview() {
    app.innerHTML =
      '<h1>Повторение</h1>' +
      '<div id="rv-root"><div class="card">' +
        '<label>Язык</label>' +
        '<div class="row"><button class="primary" id="rv-start-en">Начать сессию: English</button>' +
        '<button class="primary" id="rv-start-es">Начать сессию: Español</button></div>' +
        '<div class="muted" style="margin-top:8px">Кнопка запуска разблокирует автопроигрывание аудио.</div>' +
      '</div></div>';

    let language = 'en';
    let current = null; // card
    let revealed = false;
    let busy = false;
    let earlyMode = false;
    let pollingToken = 0;

    function root() { return document.getElementById('rv-root'); }
    function playCardAudio(card) {
      const a = card.audio && card.audio.phrase;
      if (a && a.audio_url) { playAudio(a.audio_url); return; }
      if (a && a.pending) {
        const token = ++pollingToken;
        pollAudio(card.id, 'phrase', 6).then((res) => {
          if (token !== pollingToken) return;
          if (res && res.audio_url) playAudio(res.audio_url);
        });
      }
    }
    async function loadNext(useEarly) {
      try {
        const data = await api('/api/review/next' + qs({ language, early: useEarly ? 1 : 0 }));
        if (data.status === 'card') {
          current = data.card;
          revealed = false;
          earlyMode = !!data.early;
          playCardAudio(current);
          renderCard();
        } else if (data.status === 'waiting') {
          current = null;
          renderWaiting(data);
        } else {
          current = null;
          renderDone(data);
        }
      } catch (e) { root().innerHTML = '<div class="list-empty">' + esc(e.message) + '</div>'; }
    }
    function start(lang) {
      unlockAudio();
      language = lang;
      earlyMode = false;
      loadNext(false);
    }
    document.getElementById('rv-start-en').addEventListener('click', () => start('en'));
    document.getElementById('rv-start-es').addEventListener('click', () => start('es'));

    function renderWaiting(data) {
      root().innerHTML =
        '<div class="card" style="text-align:center">' +
          '<h2>На сейчас всё</h2>' +
          '<p>Следующая карточка через <strong>' + data.next_in_minutes + ' мин</strong></p>' +
          (data.early_available ? '<button class="primary" id="rv-early">Показать досрочно</button>' : '<div class="muted">Досрочный показ доступен для карточек со сроком ≤ 30 мин</div>') +
          '<div class="muted" style="margin-top:8px">Язык: ' + esc(language) + '</div>' +
        '</div>';
      const e = document.getElementById('rv-early');
      if (e) e.addEventListener('click', () => loadNext(true));
    }
    function renderDone(data) {
      root().innerHTML =
        '<div class="card" style="text-align:center">' +
          '<h2>На сегодня всё</h2>' +
          (data.new_limit_reached ? '<p class="muted">Лимит новых карточек на сегодня исчерпан (' + data.limits.new_done + '/' + data.limits.new_limit + ').</p>' : '<p class="muted">Очередь пуста.</p>') +
          '<div class="muted">Язык: ' + esc(language) + ' · новых сегодня: ' + data.limits.new_done + '/' + data.limits.new_limit + '</div>' +
          '<button style="margin-top:10px" id="rv-home">Выбрать язык</button>' +
        '</div>';
      document.getElementById('rv-home').addEventListener('click', () => location.reload());
    }
    function renderCard() {
      const c = current;
      const a = c.audio || {};
      const phraseAudio = a.phrase || {};
      const contextAudio = a.context || {};
      root().innerHTML =
        '<div class="flashcard">' +
          '<div class="row between"><span class="badge">' + esc(c.language) + '</span>' +
          '<span class="muted">' + (c.state === 'new' ? 'новая' : esc(c.state)) + (earlyMode ? ' · досрочно' : '') + '</span></div>' +
          '<div class="front">' + esc(c.phrase) + '</div>' +
          '<div class="row" style="justify-content:center">' +
            '<button class="audio-btn" id="rv-audio-phrase">🔊 Озвучить</button>' +
            (c.context_line_id ? '<button id="rv-show-ctx">Показать контекст</button>' : '') +
          '</div>' +
          '<div id="rv-context" class="context" hidden></div>' +
          '<div id="rv-answer" hidden>' +
            '<hr style="border-color:#243140;margin:14px 0">' +
            '<div class="translation" id="rv-trans"></div>' +
            '<div class="row" style="justify-content:center" id="rv-trans-actions"></div>' +
            (c.context_line ? '<div class="context" id="rv-context-text">' + esc(c.context_line) + '</div>' : '') +
            (c.context_line ? '<div class="row" style="justify-content:center;margin-top:8px"><button id="rv-audio-context">🔊 Озвучить контекст</button><button id="rv-line-translate">Перевести строку</button></div>' : '') +
            '<div id="rv-line-result" class="context" hidden></div>' +
            '<div class="ratings">' +
              '<button class="r1" data-rating="1">1<br><span class="muted">Снова</span></button>' +
              '<button class="r2" data-rating="2">2<br><span class="muted">Трудно</span></button>' +
              '<button class="r3" data-rating="3">3<br><span class="muted">Хорошо</span></button>' +
              '<button class="r4" data-rating="4">4<br><span class="muted">Легко</span></button>' +
            '</div>' +
          '</div>' +
          '<button class="primary" id="rv-show" style="width:100%;margin-top:14px;min-height:52px">Показать ответ</button>' +
        '</div>';

      const showBtn = document.getElementById('rv-show');
      showBtn.addEventListener('click', () => {
        revealed = true;
        document.getElementById('rv-answer').hidden = false;
        showBtn.hidden = true;
        renderTranslation();
      });
      document.getElementById('rv-audio-phrase').addEventListener('click', () => {
        unlockAudio();
        if (phraseAudio.audio_url) playAudio(phraseAudio.audio_url);
        else requestAudio(c.id, 'phrase');
      });
      const showCtx = document.getElementById('rv-show-ctx');
      if (showCtx) showCtx.addEventListener('click', async () => {
        const box = document.getElementById('rv-context');
        if (!box.hidden) { box.hidden = true; return; }
        if (c.context_line) { box.innerHTML = esc(c.context_line); box.hidden = false; return; }
        if (c.context_hidden) {
          if (!confirm('Фильм не просмотрен — контекст может содержать спойлеры. Показать?')) return;
          try {
            const full = await api('/api/cards/' + c.id);
            c.context_line = full.context_line;
            c.context_line_id = full.context_line_id;
            box.innerHTML = esc(full.context_line || 'Контекст недоступен');
            box.hidden = false;
            if (full.context_line && full.audio) c.audio = full.audio;
          } catch (e) { toast(e.message); }
        } else {
          box.innerHTML = '<span class="muted">Контекст отсутствует</span>'; box.hidden = false;
        }
      });
      const ctxAudioBtn = document.getElementById('rv-audio-context');
      if (ctxAudioBtn) ctxAudioBtn.addEventListener('click', () => {
        unlockAudio();
        const ca = (c.audio && c.audio.context) || {};
        if (ca.audio_url) playAudio(ca.audio_url);
        else requestAudio(c.id, 'context');
      });
      const lineBtn = document.getElementById('rv-line-translate');
      if (lineBtn) lineBtn.addEventListener('click', async () => {
        const resBox = document.getElementById('rv-line-result');
        resBox.hidden = false; resBox.textContent = 'Перевод…';
        try {
          const res = await api('/api/translate', { method: 'POST', body: { source_lang: c.language, text: c.context_line, context: c.context_line } });
          resBox.textContent = res.status === 'ok' && res.translation ? res.translation : 'Нет перевода: ' + (res.error_code || res.status);
        } catch (e) { resBox.textContent = 'Ошибка: ' + e.message; }
      });
      root().querySelectorAll('[data-rating]').forEach((b) => b.addEventListener('click', () => rate(Number(b.dataset.rating))));
      renderTranslation();
    }
    function renderTranslation() {
      const c = current;
      const transEl = document.getElementById('rv-trans');
      const actions = document.getElementById('rv-trans-actions');
      if (!transEl) return;
      if (c.translation_status === 'ok' && c.translation) {
        transEl.textContent = c.translation;
        actions.innerHTML = '';
        return;
      }
      transEl.innerHTML = '<span class="muted">Перевод: ' + esc(c.translation_status) + (c.translation_error ? ' (' + esc(c.translation_error) + ')' : '') + '</span>';
      actions.innerHTML = '<button class="blue" id="rv-translate">Перевести</button><button id="rv-manual">Ввести вручную</button>';
      document.getElementById('rv-translate').addEventListener('click', async (ev) => {
        ev.target.disabled = true;
        try {
          const res = await api('/api/cards/' + c.id + '/translate', { method: 'POST' });
          Object.assign(c, res.card);
        } catch (e) { toast(e.message, 4000); }
        renderTranslation();
      });
      document.getElementById('rv-manual').addEventListener('click', async () => {
        const val = prompt('Перевод:', '');
        if (val == null) return;
        try {
          const res = await api('/api/cards/' + c.id, { method: 'PATCH', body: { translation: val } });
          Object.assign(c, res.card);
        } catch (e) { toast(e.message, 4000); }
        renderTranslation();
      });
    }
    async function rate(rating) {
      if (!current || busy) return;
      busy = true;
      const c = current;
      try {
        const res = await api('/api/review/' + c.id + '/rate', {
          method: 'POST',
          body: { rating, state_before: c.state, expected_revision: c.revision },
        });
        busy = false;
        toast(rating === 1 ? 'Снова' : rating === 2 ? 'Трудно' : rating === 3 ? 'Хорошо' : 'Легко');
        await loadNext(earlyMode);
      } catch (e) {
        busy = false;
        if (e.status === 409) {
          toast(e.data && e.data.error_code === 'new_limit_reached' ? 'Лимит новых карточек исчерпан' : 'Карточка уже изменилась — обновляем', 3500);
          await loadNext(earlyMode);
        } else toast(e.message, 4000);
      }
    }
  }

  // ================================================================= STATS
  async function initStats() {
    app.innerHTML = '<h1>Статистика</h1><div id="st-root"><div class="list-empty">Загрузка…</div></div>';
    async function load() {
      try {
        const s = await api('/api/stats');
        const q = s.deepl_quota || {};
        const quota = q.character_limit != null
          ? (q.remaining != null ? q.remaining + ' / ' + q.character_limit : '—')
          : (q.character_count != null ? String(q.character_count) : 'нет данных');
        const ret = s.retention_30d == null ? '—' : Math.round(s.retention_30d * 1000) / 10 + '%';
        document.getElementById('st-root').innerHTML =
          '<div class="stat-grid">' +
            '<div class="stat"><div class="val">' + s.reviews_today.total + '</div><div class="lbl">Повторений сегодня (en: ' + s.reviews_today.en + ', es: ' + s.reviews_today.es + ')</div></div>' +
            '<div class="stat"><div class="val">' + s.streak_days + '</div><div class="lbl">Серия дней (общая)</div></div>' +
            '<div class="stat"><div class="val">' + ret + '</div><div class="lbl">Успешных за 30 учебных дней</div></div>' +
            '<div class="stat"><div class="val">' + s.translation_cache_size + '</div><div class="lbl">Кеш переводов</div></div>' +
            '<div class="stat"><div class="val">' + s.new_today.en.done + '/' + s.new_today.en.limit + '</div><div class="lbl">Новые сегодня: English</div></div>' +
            '<div class="stat"><div class="val">' + s.new_today.es.done + '/' + s.new_today.es.limit + '</div><div class="lbl">Новые сегодня: Español</div></div>' +
            '<div class="stat"><div class="val">' + (s.card_audio_pending.phrase + s.card_audio_pending.context) + '</div><div class="lbl">Озвучка pending (phrase: ' + s.card_audio_pending.phrase + ', context: ' + s.card_audio_pending.context + ')</div></div>' +
            '<div class="stat"><div class="val">' + s.translation_not_ok + '</div><div class="lbl">Карточек без перевода</div></div>' +
            '<div class="stat"><div class="val">' + s.cards_total + '</div><div class="lbl">Всего карточек</div></div>' +
            '<div class="stat"><div class="val">' + quota + '</div><div class="lbl">Квота DeepL (осталось / лимит)</div></div>' +
          '</div>' +
          '<div class="row" style="margin-top:12px"><button id="st-reload">Обновить</button></div>';
        document.getElementById('st-reload').addEventListener('click', load);
      } catch (e) { document.getElementById('st-root').innerHTML = '<div class="list-empty">' + esc(e.message) + '</div>'; }
    }
    load();
  }

  // ================================================================== INIT
  if ('serviceWorker' in navigator) {
    const hadController = !!navigator.serviceWorker.controller;
    // Новый SW взял управление — перезагружаем открытую вкладку, чтобы подхватить свежие app.js/app.css.
    navigator.serviceWorker.addEventListener('controllerchange', () => {
      if (!hadController) return;
      if (window.__wlSwReloading) return;
      window.__wlSwReloading = true;
      window.location.reload();
    });
    window.addEventListener('load', () => {
      navigator.serviceWorker
        .register('/sw.js', { updateViaCache: 'none' })
        .then((reg) => reg.update().catch(() => {}))
        .catch(() => {});
    });
  }
  const init = { movies: initMovies, prewatch: initPrewatch, reader: initReader, cards: initCards, review: initReview, stats: initStats }[page];
  if (init) init().catch((e) => { app.innerHTML = '<div class="list-empty">Ошибка: ' + esc(e.message) + '</div>'; });
})();
