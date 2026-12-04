/* factory dashboard: the simple board page. No dependencies.
   Every string from the board goes in through textContent or a fixed-name attribute,
   never through markup. The board computes everything (board.simple); this file only draws it.
   Level 1 is the first screen, Level 2 opens under a line, Level 3 is "Show technical details". */
(function () {
  'use strict';

  var ROOT_ID = 'fx-root', VIEW_ID = 'view-factory';
  var FAST_MS = 3000, SLOW_MS = 10000, RETRY_MS = 3000;
  var EMPTY = 'No builds yet. In Claude Code, say: Use the factory to build <what you want>.';
  var ANSWER_HOW = 'To answer, go back to your Claude Code chat and say what you want.';
  var PLAN_SUB = 'Pieces run top to bottom. Pieces in the same row run side by side. Each piece is built by one AI and checked by another.';
  var ACTIVITY_SUB = 'Everything Factory and its AI agents did in this build. Newest first. Click a row to see the detail.';
  var HOW_BUILT = 'Show how it was built';

  /* The words of the word guide (Level 3, inside "Show how it was built"). */
  var LEGEND = [
    ['Waiting', 'This piece cannot start yet because it needs other pieces to finish first.'],
    ['Building', 'A builder is making this piece right now.'],
    ['Being checked', "A different AI is reading the builder's work and looking for problems."],
    ['Sent back', 'The checker found problems. The builder will fix them in a new try.'],
    ['Done', 'The checker is satisfied. Nothing more is needed on this piece.'],
    ['Stopped', 'This try ended early, on purpose or because something ran out or got stuck. The note says which and what happens next.'],
    ["Didn't finish (shown as 'failed' in technical details)", 'This try ended with a problem it could not fix by itself, such as hitting a usage limit. The note says why, and another try follows.'],
    ['Waiting for you', 'A decision only you can make. It appears at the top of the page.'],
    ['Try 2', 'How many times the builder has tried this piece. A piece sent back gets a new try. Writing the tests first is not counted.'],
    ['Built, not reviewed yet', 'The builder finished this piece. No checker has started on it yet.']
  ];
  /* The one word next to each build in the build list (simple_word on the board). */
  var BUILD_WORDS = [
    ['Working', 'The AI is working on this build, or it was busy a short time ago.'],
    ['Needs you', 'A question or a decision waits for you, or some things you asked for still need a fix or a test.'],
    ['Stuck', 'A part stopped early because something ran out or got stuck, or nothing has run for a long time.'],
    ['Done', 'The build is closed and everything you asked for works. Nothing is left to do.'],
    ['Old, not finished', 'Nothing has happened in this build for more than 7 days (you can change this in the settings), and it was never finished. Old builds are listed last, and hidden until you show them.'],
    ['Made with an older Factory', 'Factory made this build before it began to seal its records. Its word and line are read from what was saved, as it is, and they are not verified.']
  ];
  var MEANING = {waiting: 0, building: 1, checking: 2, sent_back: 3, done: 4, stopped: 5, needs_you: 7, built: 9};
  var STATE_WORD = {
    waiting: 'Waiting', building: 'Building', checking: 'Being checked', built: 'Built, not reviewed yet',
    sent_back: 'Sent back for fixes', stopped: 'Stopped', done: 'Done', needs_you: 'Waiting for you',
    replaced: 'Replaced by a later try'
  };
  var ICON = {works: '✓', broken: '✕', untested: '?', choice: '−', person: '!', try: '!', you: '✓', ai: '✓',
    done: '✓', working: '•', stopped: '•', waiting: '…', needs: '!', fixing: '•', review: '…', replaced: '−',
    needs_person: '!', approved: '✓', sent_back: '•', not_yet: '…'};
  var RESULT_WORD = {ok: 'Ok', failed: 'Failed', refused: 'Refused', noresult: 'No result', running: 'Running'};
  var FILTERS = [
    ['all', 'All', function () { return true; }],
    ['errors', 'Errors only', function (r) { return r.result === 'failed' || r.result === 'refused' || r.result === 'noresult'; }],
    ['tests', 'Tests', function (r) { return r.kind === 'Test run'; }],
    ['ai', 'AI service calls', function (r) { return r.kind === 'AI service call'; }],
    ['tools', 'Agent tool calls', function (r) { return r.group === 'tools'; }]
  ];

  var st = {
    chosen: null,       // build the person picked (null: follow the most recent)
    builds: [],
    selected: null,
    board: null,        // last good board
    boardKey: '',
    banner: '',
    stale: false,
    empty: false,
    goodAt: 0,
    nextAt: 0,
    inflight: false,
    seq: 0,
    built: false,
    tech: false,        // technical details switch of the drawer (memory only)
    legendOpen: false,
    folds: {},          // open state of folded parts, by key
    drawer: null,       // {kind: 'piece', id}
    drawerKey: '',
    view: 'build',      // 'build', 'activity' or 'builds'
    item: '',           // the open line on the first screen
    itemTech: false,    // its technical details open
    agent: '',          // the open agent in "Right now"
    filter: 'all',
    row: '',            // the open row in the Activity view
    showOld: false,     // the build list shows the old builds (memory only)
    showHidden: false   // the build list shows the builds the owner hid (factory hide; memory only)
  };
  var el = {};

  /* ---------- small helpers ---------- */
  function h(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function add(parent) {
    for (var i = 1; i < arguments.length; i++) if (arguments[i]) parent.appendChild(arguments[i]);
    return parent;
  }
  function attr(n, name, value) { n.setAttribute(name, String(value)); return n; }
  function plain(n) { return n.textContent ? attr(n, 'data-plain', '1') : n; }        // one owner-facing sentence
  function label(n) { return n.textContent ? attr(n, 'data-label', '1') : n; }        // a short label
  function exempt(n, kind) { attr(n, 'data-plain-exempt', '1'); return attr(n, 'data-exempt-kind', kind); }
  function deep(n) { return attr(n, 'data-deep', '1'); }                               // Level 3: technical words allowed
  function fx(n, name) { return attr(n, 'data-fx', name); }
  function str(v, fallback) { return (typeof v === 'string' && v) ? v : fallback; }
  function num(v) { return (typeof v === 'number' && isFinite(v)) ? v : null; }
  function arr(v) { return Array.isArray(v) ? v : []; }
  function obj(v) { return (v && typeof v === 'object' && !Array.isArray(v)) ? v : {}; }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }
  function text(parent, value) { parent.appendChild(document.createTextNode(value)); }
  function sep() { return h('span', 'fx2-dot', ' · '); }
  function btn(cls, words) { var b = h('button', cls, words); b.type = 'button'; return b; }

  /* A build name is project/id: letters, digits, dot, underscore and dash, no . or .. part. */
  function validBuild(key) {
    if (typeof key !== 'string' || key.length > 200 || !/^[A-Za-z0-9._-]+\/[A-Za-z0-9._-]+$/.test(key)) return false;
    var parts = key.split('/');
    return parts[0] !== '.' && parts[0] !== '..' && parts[1] !== '.' && parts[1] !== '..';
  }

  function visible() {
    var v = document.getElementById(VIEW_ID);
    return !!v && !v.classList.contains('hidden') && !document.hidden;
  }

  function running() {
    var s = st.board && st.board.build && st.board.build.state;
    return s === 'running' || s === 'waiting';
  }

  function clockOf(when, seconds) {
    var d = new Date(when);
    if (isNaN(d.getTime())) return '';
    var hr = d.getHours(), mn = d.getMinutes(), sc = d.getSeconds();
    var ap = hr >= 12 ? 'pm' : 'am';
    hr = hr % 12 || 12;
    return hr + ':' + (mn < 10 ? '0' : '') + mn + (seconds ? ':' + (sc < 10 ? '0' : '') + sc : '') + ' ' + ap;
  }

  function simple() { return obj(obj(st.board).simple); }

  /* ---------- page skeleton (built once) ---------- */
  function build() {
    var root = document.getElementById(ROOT_ID);
    if (!root || st.built) return !!root;
    st.built = true;
    el.root = root;
    el.page = h('div', 'fx2-page');
    el.data = h('div', 'fx2-data');
    el.emptyMsg = fx(h('div', 'fx2-empty', EMPTY), 'empty');
    el.emptyMsg.style.display = 'none';
    el.warn = deep(fx(h('details', 'fx2-warn fs-notes'), 'warnings'));
    el.warn.style.display = 'none';
    el.warn.addEventListener('toggle', function () { st.folds.notes = el.warn.open; });
    el.foot = fx(h('div', 'fx2-foot'), 'footer');
    el.footAge = h('div', 'fx2-foot-age', '');
    add(el.foot, el.footAge);
    add(el.page, el.data, el.emptyMsg, el.foot);
    root.appendChild(el.page);
    buildDrawer();
    return true;
  }

  function buildDrawer() {
    if (el.drawer) return;
    el.scrim = fx(h('div', 'fx2-scrim'), 'scrim');
    el.scrim.addEventListener('click', function () { closeDrawer(false); });
    el.drawer = deep(fx(h('div', 'fx2-drawer'), 'drawer'));
    attr(el.drawer, 'aria-hidden', 'true');
    attr(el.drawer, 'role', 'dialog');
    attr(el.drawer, 'aria-label', 'Details');
    el.close = h('button', 'fx2-pill fx2-x', 'Close');
    el.close.type = 'button';
    el.close.addEventListener('click', function () { closeDrawer(false); });
    el.dhead = h('div', 'fx2-dhead');
    var tg = h('label', 'fx2-tgl');
    el.tech = fx(h('input'), 'tech-switch');
    el.tech.type = 'checkbox';
    el.tech.checked = st.tech;
    el.tech.addEventListener('change', function () {
      st.tech = el.tech.checked;
      el.drawer.classList.toggle('fx2-showtech', st.tech);
    });
    add(tg, el.tech, h('span', '', 'Show technical details'));
    el.dbody = h('div', 'fx2-dbody');
    add(el.drawer, el.close, el.dhead, tg, el.dbody);
    document.body.appendChild(el.scrim);
    document.body.appendChild(el.drawer);
    el.drawer.addEventListener('keydown', trapTab);
  }

  function trapTab(ev) {
    if (ev.key !== 'Tab' || !st.drawer) return;
    var items = el.drawer.querySelectorAll('button, input, a[href], [tabindex="0"]');
    var list = [];
    for (var i = 0; i < items.length; i++) {
      var n = items[i];
      if (n.offsetParent !== null || n === document.activeElement) list.push(n);
    }
    if (!list.length) return;
    var first = list[0], last = list[list.length - 1];
    if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
  }

  function setBanner(msg) {
    st.banner = msg || '';
    if (el.banner && el.banner.parentNode) el.banner.parentNode.removeChild(el.banner);
    el.banner = null;
    if (st.banner) {
      el.banner = fx(h('div', 'fx2-banner', st.banner), 'banner');
      el.banner.setAttribute('role', 'alert');
      el.page.insertBefore(el.banner, el.page.firstChild);
    }
  }

  function setStale(on) {
    st.stale = !!on;
    el.data.classList.toggle('fx2-stale', st.stale);
  }

  /* ---------- where the page is: ?build=project/id&view=activity|builds ---------- */
  function buildKey(b) { return b.project + '/' + b.id; }

  function currentEntry() {
    for (var i = 0; i < st.builds.length; i++) if (buildKey(st.builds[i]) === st.selected) return st.builds[i];
    return null;
  }

  function titleOf() {
    var entry = currentEntry();
    return entry ? str(entry.title_plain, str(entry.title, st.selected)) : str(obj(obj(st.board).build).title, 'Factory build');
  }

  function writeUrl() {
    try {
      var key = st.chosen || st.selected || '';
      var q = [];
      if (key) q.push('build=' + encodeURIComponent(key));
      if (st.view !== 'build') q.push('view=' + st.view);
      history.replaceState(null, '', '?' + q.join('&'));
    } catch (e) { /* keep going */ }
  }

  function go(view) {
    st.view = view;
    st.row = '';
    st.filter = view === 'activity' ? st.filter : 'all';
    writeUrl();
    render(true);
    try { window.scrollTo(0, 0); } catch (e) { /* keep going */ }
    var target = el.data.querySelector(view === 'builds' ? '[data-fx="build-row"]' :
      (view === 'activity' ? '[data-fx="activity-back"]' : '[data-fx="all-builds"]'));
    if (target) target.focus();
  }

  function choose(key) {
    var same = key === st.selected && !!st.board;
    st.chosen = key;
    st.view = 'build';
    st.item = '';
    st.itemTech = false;
    st.agent = '';
    writeUrl();
    if (same) { render(true); return; }
    st.nextAt = 0;
    closeDrawer(true);
    st.folds = {};
    render(true);
    load();
  }

  function pill(key, word) {
    var p = label(fx(h('span', 'fs-pill fs-p-' + str(key, 'working'), str(word, 'Working')), 'build-word'));
    attr(p, 'data-word', str(key, ''));
    return p;
  }

  /* ---------- copy a sentence to say to Claude ---------- */
  function copyButton(words) {
    var b = label(fx(btn('fs-copy', 'Copy'), 'copy'));
    b.addEventListener('click', function (ev) {
      ev.stopPropagation();
      var done = function (ok) {
        b.textContent = ok ? 'Copied' : 'Select the words and copy them';
        setTimeout(function () { b.textContent = 'Copy'; }, 1400);
      };
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(words).then(function () { done(true); }, function () { done(false); });
        } else done(false);
      } catch (e) { done(false); }
    });
    return b;
  }

  function sayBox(words, cls) {
    var box = fx(h('div', cls || 'fs-say'), 'say');
    var t = h('span', 'fs-say-t');
    add(t, label(h('span', 'fs-say-l', 'Say to Claude: ')),
        exempt(fx(h('span', 'fs-say-w', '“' + words + '”'), 'say-words'), 'say-to-claude'));
    add(box, t, copyButton(words));
    return box;
  }

  function tag(words) { return label(fx(h('span', 'fs-tag', words), 'not-recorded')); }

  /* ---------- Level 1: the first screen of one build ---------- */
  function topRow(s) {
    var row = h('div', 'fs-bhead');
    var left = h('div', 'fs-buildname');
    add(left, exempt(fx(h('span', 'fs-bn', titleOf()), 'build-name'), 'build-title'), pill(s.word_key, s.word));
    var act = label(fx(btn('fs-actbtn', 'Activity'), 'activity'));
    act.addEventListener('click', function () { go('activity'); });
    add(row, left, act);
    return row;
  }

  function askedLine(s) {
    var a = obj(s.asked);
    var p = fx(h('p', 'fs-youasked'), 'asked');
    p.appendChild(label(h('b', '', 'You asked: ')));
    if (str(a.text, '')) {
      p.appendChild(exempt(fx(h('span', '', a.text), 'asked-text'), 'owner-request'));
    } else {
      add(p, plain(fx(h('span', 'fs-missing', str(a.missing, 'Factory did not save your own words for this build.')), 'asked-missing')),
          document.createTextNode(' '), tag(str(s.not_recorded_tag, 'not recorded')));
    }
    return p;
  }

  function answerBlock(s) {
    var a = obj(s.answer);
    var h1 = fx(h('h1', 'fs-answer'), 'answer');
    arr(a.parts).forEach(function (part) {
      if (part.break) { h1.appendChild(document.createTextNode(' ')); h1.appendChild(h('br')); }
      h1.appendChild(h('span', part.tone ? 'fs-t-' + part.tone : '', str(part.text, '')));
    });
    /* The whole answer is one plain sentence group: checked as one. */
    attr(h1, 'aria-label', str(a.text, ''));
    return plain(h1);
  }

  function goalsOf(board) { return obj(obj(board).goals); }
  function findGoal(id) {
    var list = arr(goalsOf(st.board).items);
    for (var i = 0; i < list.length; i++) if (list[i].id === id) return list[i];
    return null;
  }

  function thingRow(it) {
    var open = st.item === it.id;
    var box = fx(h('div', 'fs-item fs-k-' + str(it.kind, 'untested') + (open ? ' fs-open' : '') + (open && st.itemTech ? ' fs-tech-on' : '')), 'thing');
    attr(box, 'data-thing', str(it.id, ''));
    attr(box, 'data-kind', str(it.kind, ''));
    attr(box, 'data-result', str(it.result, ''));
    var row = fx(btn('fs-row'), 'thing-row');
    attr(row, 'aria-expanded', open ? 'true' : 'false');
    var mid = h('span', 'fs-mid');
    var name = h('span', 'fs-what', str(it.name, ''));
    mid.appendChild(str(it.name_from, '') === 'plain_name' ? exempt(fx(name, 'thing-name'), 'thing-name') :
      exempt(fx(name, 'thing-name'), 'contract-claim'));
    if (str(it.live, '')) {
      mid.appendChild(plain(fx(h('span', 'fs-why fs-live', it.live), 'thing-live')));
    } else if (str(it.owner_words, '')) {
      var w = fx(h('span', 'fs-why'), 'thing-why');
      add(w, label(h('span', '', 'You said: ')), exempt(fx(h('q', 'fs-owner', it.owner_words), 'owner-words'), 'owner-reason'));
      mid.appendChild(w);
    } else if (str(it.why, '')) {
      mid.appendChild(plain(fx(h('span', 'fs-why', it.why), 'thing-why')));
    }
    /* Factory 5: who checked it, said plainly (Factory ran it, AI tried it like a person, You checked it) */
    if (str(it.check_label, '') && str(it.check_label, '') !== str(it.word, '')) {
      mid.appendChild(label(fx(h('span', 'fs-why fs-checkkind', it.check_label), 'thing-check')));
    }
    add(row, h('span', 'fs-icon', ICON[it.kind] || '?'), mid,
        label(fx(h('span', 'fs-word', str(it.word, '')), 'thing-word')), h('span', 'fs-chev', '›'));
    attr(box, 'data-check', str(it.check_kind, 'factory'));
    row.addEventListener('click', function () {
      st.item = st.item === it.id ? '' : it.id;
      st.itemTech = false;
      render(true);
    });
    box.appendChild(row);
    if (open) box.appendChild(thingMore(it));
    return box;
  }

  /* ---------- Level 2: how Factory knows ---------- */
  function thingMore(it) {
    var more = fx(h('div', 'fs-more'), 'thing-more');
    more.appendChild(label(h('h3', '', 'How Factory knows')));
    var ul = h('ul', 'fs-facts');
    arr(it.facts).forEach(function (f) { ul.appendChild(plain(fx(h('li', '', f), 'fact'))); });
    more.appendChild(ul);
    more.appendChild(label(h('h3', '', 'What you asked for')));
    more.appendChild(str(it.asked, '') ? exempt(fx(h('p', 'fs-asked', it.asked), 'thing-asked'), 'contract-claim') :
      plain(fx(h('p', 'fs-asked', 'The words for this are not saved.'), 'thing-asked')));
    more.appendChild(plain(fx(h('p', 'fs-agreed', str(it.agreed, '')), 'thing-agreed')));
    if (str(it.say, '')) more.appendChild(sayBox(it.say));
    var tb = label(fx(btn('fs-techbtn', st.itemTech ? 'Hide technical details ‹' : 'Show technical details ›'), 'tech-toggle'));
    attr(tb, 'aria-expanded', st.itemTech ? 'true' : 'false');
    tb.addEventListener('click', function (ev) {
      ev.stopPropagation();
      st.itemTech = !st.itemTech;
      render(true);
    });
    more.appendChild(tb);
    if (st.itemTech) {
      var g = findGoal(it.id);
      if (g) more.appendChild(thingTech(g));
    }
    return more;
  }

  /* ---------- Level 3: technical details of one thing ---------- */
  var RESULT_TONE = {passed: 'ok', failed: 'bad', couldnt_tell: 'warn', not_checked: 'dim', undecided: 'dim', not_yet: 'dim'};

  function evidenceHref(file) {
    return '/api/evidence?build=' + encodeURIComponent(st.selected || '') + '&file=' + encodeURIComponent(file);
  }

  function badgeChip(b, withTip) {
    var chip = fx(h('span', 'fx2-badge fx2-badge-' + str(b.key, 'x').replace(/_/g, '')), 'badge');
    attr(chip, 'data-badge', str(b.key, ''));
    chip.appendChild(label(h('span', 'fx2-badge-l', str(b.label, ''))));
    if (withTip) {
      attr(chip, 'tabindex', '0');
      attr(chip, 'title', str(b.label, '') + ': ' + str(b.tip, ''));
      attr(chip, 'aria-label', str(b.label, '') + ': ' + str(b.tip, ''));
      chip.appendChild(plain(fx(h('span', 'fx2-tip', str(b.tip, '')), 'badge-tip')));
    }
    return chip;
  }

  function resultLine(g, cls) {
    var tone = RESULT_TONE[str(g.result, '')] || 'dim';
    var line = fx(h('span', (cls || 'fx2-gres') + ' fx2-gres-' + tone), 'goal-result');
    attr(line, 'data-result', str(g.result, ''));
    line.appendChild(label(h('span', '', str(g.result_label, 'No result yet'))));
    if (str(g.result_tip, '')) {
      attr(line, 'title', str(g.result_label, '') + ': ' + g.result_tip);
      attr(line, 'aria-label', str(g.result_label, '') + ': ' + g.result_tip);
    }
    return line;
  }

  function techTitle(words) { return label(h('div', 'fs-tl', words)); }

  function thingTech(g) {
    var t = deep(fx(h('div', 'fs-tech'), 'thing-tech'));
    attr(t, 'data-goal', str(g.id, ''));
    t.appendChild(techTitle('Labels'));
    var chips = fx(h('div', 'fx2-badges'), 'badges');
    add(chips, fx(h('span', 'fs-chip', 'Goal ' + str(g.id, '')), 'tech'),
        str(g.piece_name, '') ? label(h('span', 'fs-chip', 'Piece: ' + g.piece_name)) : null, resultLine(g));
    arr(g.badges).forEach(function (b) { chips.appendChild(badgeChip(b, true)); });
    t.appendChild(chips);
    t.appendChild(plain(fx(h('div', 'fs-tline', str(g.result_text, '')), 'goal-text')));
    if (g.result === 'couldnt_tell') {
      arr(g.reasons).forEach(function (r) {
        t.appendChild(plain(fx(h('div', 'fs-tline', r.charAt(0).toUpperCase() + r.slice(1) + '.'), 'goal-why')));
      });
    }
    if (g.result === 'not_checked') {
      var reason = str(obj(g.waiver).reason, '');
      var w = fx(h('div', 'fs-tline'), 'goal-waiver');
      add(w, label(h('span', '', 'Your reason: ')), reason ? exempt(h('span', 'fx2-owner', reason), 'owner-reason') :
        plain(h('span', '', 'No reason was written down.')));
      t.appendChild(w);
    }
    var badges = arr(g.badges).filter(function (b) { return str(b.behind, ''); });
    badges.forEach(function (b) { t.appendChild(plain(fx(h('div', 'fs-tline', b.behind), 'badge-behind'))); });
    t.appendChild(techTitle('The contract'));
    t.appendChild(plain(fx(h('div', 'fs-tline', str(obj(g.approval).text, '')), 'goal-approval')));
    if (str(g.claim, '')) t.appendChild(exempt(fx(h('div', 'fs-tline', g.claim), 'goal-claim'), 'contract-claim'));
    if (str(g.not_claimed, '')) {
      var nc = h('div', 'fs-tline');
      add(nc, label(h('span', '', 'Not claimed: ')), exempt(fx(h('span', '', g.not_claimed), 'goal-not-claimed'), 'contract-claim'));
      t.appendChild(nc);
    }
    var runs = arr(g.runs);
    t.appendChild(techTitle('Every run'));
    if (!runs.length) t.appendChild(plain(h('div', 'fs-tline', 'Factory has not run this check.')));
    runs.forEach(function (r) { t.appendChild(runBlock(r)); });
    if (num(g.earlier_runs)) {
      t.appendChild(plain(h('div', 'fs-tline', 'Earlier runs not shown: ' + g.earlier_runs + '. They came before this result.')));
    }
    var notes = arr(g.count_lines).concat(arr(g.notes));
    if (notes.length) {
      t.appendChild(techTitle('Notes'));
      arr(g.count_lines).forEach(function (line) { t.appendChild(plain(fx(h('div', 'fs-tline', line), 'goal-count'))); });
      arr(g.notes).forEach(function (n) { t.appendChild(plain(fx(h('div', 'fx2-gc-note', n), 'goal-note'))); });
    }
    var sb = obj(goalsOf(st.board).sandbox);
    if (runs.length && str(sb.label, '')) {
      t.appendChild(techTitle('Where tests ran'));
      var box = fx(h('div', 'fs-tline fx2-sandbox'), 'sandbox-note');
      box.appendChild(label(h('b', '', sb.label)));
      if (arr(sb.blocks).length) box.appendChild(label(h('div', '', 'It blocks:')));
      arr(sb.blocks).forEach(function (x) { box.appendChild(plain(fx(h('div', '', str(x, '')), 'sandbox-blocks'))); });
      if (arr(sb.does_not_block).length) box.appendChild(label(h('div', '', 'It does not block:')));
      arr(sb.does_not_block).forEach(function (x) { box.appendChild(plain(fx(h('div', '', str(x, '')), 'sandbox-open'))); });
      t.appendChild(box);
    }
    t.appendChild(techLine('goal: ' + str(g.id, '') + ' · result on the record: ' + str(g.result_raw, '(none)') +
      ' · badges on the record: ' + (arr(g.recorded_badges).join(', ') || '(none)') + ' · claim from: ' + str(g.claim_from, '(none)')));
    return t;
  }

  function runBlock(r) {
    var b = fx(h('div', 'fx2-run'), 'goal-run');
    attr(b, 'data-mode', str(r.mode, ''));
    attr(b, 'data-outcome', str(r.outcome, ''));
    var top = h('div', 'fx2-run-a');
    add(top, label(h('b', '', str(r.mode_label, 'Run'))),
        label(fx(h('span', 'fx2-res fx2-rt-' + str(r.tone, 'dim'), str(r.short, '')), 'run-short')));
    b.appendChild(top);
    b.appendChild(plain(fx(h('div', 'fx2-run-t', str(r.text, '')), 'run-text')));
    if (str(r.break_detail, '')) {
      var bd = h('div', 'fx2-run-d');
      add(bd, label(h('span', 'fx2-run-dl', 'What Factory changed: ')),
          exempt(fx(h('span', 'fx2-mono', r.break_detail), 'break-detail'), 'break-detail'));
      b.appendChild(bd);
    }
    if (str(r.duration_label, '')) b.appendChild(label(h('div', 'fx2-run-m', 'Took ' + r.duration_label)));
    if (r.evidence_ok === false) {
      b.appendChild(plain(fx(h('div', 'fx2-gc-note', 'The saved evidence of this run was changed after it was sealed, so it is not shown.'), 'evidence-broken')));
    }
    var ev = arr(r.evidence);
    if (ev.length) {
      var links = fx(h('div', 'fx2-evs'), 'evidence');
      var main = ev.slice(0, 3), more = ev.slice(3);
      main.forEach(function (e) { links.appendChild(evidenceLink(e)); });
      if (more.length) {
        var d = fx(h('details', 'fx2-evmore'), 'evidence-more');
        d.appendChild(label(h('summary', '', 'Other files from this run (' + more.length + ')')));
        var inner = h('div', 'fx2-evs');
        more.forEach(function (e) { inner.appendChild(evidenceLink(e)); });
        d.appendChild(inner);
        links.appendChild(d);
      }
      b.appendChild(links);
    }
    b.appendChild(techLine('run: ' + str(r.run_id, '(none)') + ' · mode: ' + str(r.mode, '') + ' · outcome: ' +
      str(r.outcome, '') + ' · expected: ' + str(r.expected, '')));
    if (str(r.raw_reason, '')) b.appendChild(techLine('reason on the record: ' + r.raw_reason));
    if (str(r.commit, '')) b.appendChild(techLine('commit: ' + r.commit));
    return b;
  }

  /* A link only for a plain evidence name, always under the fixed /api/evidence address (never a link
     taken from the record as it is). The server checks the name again before it answers. */
  var EVIDENCE_NAME = /^evidence\/[A-Za-z0-9._-]{1,120}\/[A-Za-z0-9._-]{1,120}$/;
  function evidenceLink(e) {
    var file = str(e.file, '');
    if (!EVIDENCE_NAME.test(file)) return label(h('span', 'fx2-ev', str(e.label, 'Evidence')));
    var a = fx(label(h('a', 'fx2-ev', str(e.label, 'Evidence'))), 'evidence-link');
    a.href = evidenceHref(file);
    attr(a, 'target', '_blank');
    attr(a, 'rel', 'noopener noreferrer');
    attr(a, 'data-file', str(e.file, ''));
    return a;
  }

  /* ---------- the parts list (a build without things to test) ---------- */
  function partRow(it) {
    var box = fx(h('div', 'fs-item fs-k-' + str(it.kind, 'waiting')), 'part');
    attr(box, 'data-part', str(it.id, ''));
    attr(box, 'data-kind', str(it.kind, ''));
    var row = fx(btn('fs-row'), 'part-row');
    var mid = h('span', 'fs-mid');
    mid.appendChild(label(fx(h('span', 'fs-what', str(it.name, '')), 'part-name')));
    if (str(it.live, '')) mid.appendChild(plain(fx(h('span', 'fs-why fs-live', it.live), 'part-live')));
    else if (str(it.why, '')) mid.appendChild(plain(fx(h('span', 'fs-why', it.why), 'part-why')));
    add(row, h('span', 'fs-icon', ICON[it.kind] || '•'), mid,
        label(fx(h('span', 'fs-word', str(it.word, '')), 'part-word')), h('span', 'fs-chev', '›'));
    row.addEventListener('click', function () { openDrawer('piece', it.id); });
    box.appendChild(row);
    return box;
  }

  function listBlock(s) {
    var l = obj(s.list);
    var wrap = fx(h('section', 'fs-listwrap'), l.kind === 'goals' ? 'things' : 'parts');
    var head = h('div', 'fs-lhead');
    add(head, label(h('h2', '', str(l.title, ''))), plain(h('span', 'fs-hint', str(l.hint, ''))));
    var list = h('div', 'fs-list');
    arr(l.items).forEach(function (it) { list.appendChild(l.kind === 'goals' ? thingRow(it) : partRow(it)); });
    if (!arr(l.items).length) list.appendChild(plain(h('div', 'fs-emptyrow', 'Nothing has been planned yet.')));
    add(wrap, head, list);
    if (arr(s.looks).length) wrap.appendChild(lookBlock(s));
    return wrap;
  }

  /* ---------- the look of web parts (the design step): never a pass, the owner decides ---------- */
  function lookBlock(s) {
    var wrap = fx(h('div', 'fs-looks'), 'looks');
    var head = h('div', 'fs-lhead');
    add(head, label(h('h2', '', 'The look')), plain(h('span', 'fs-hint', 'Only you can say the look is right. Click a line to see the notes.')));
    var list = h('div', 'fs-list');
    arr(s.looks).forEach(function (it) { list.appendChild(lookRow(it)); });
    add(wrap, head, list);
    return wrap;
  }

  function lookRow(it) {
    var open = st.look === it.id;
    var box = fx(h('div', 'fs-item fs-k-' + (it.state === 'approved' ? 'works' : it.state === 'needs_person' ? 'person' : 'untested') +
      (open ? ' fs-open' : '') + (open && st.lookTech ? ' fs-tech-on' : '')), 'look');
    attr(box, 'data-look', str(it.id, ''));
    attr(box, 'data-kind', str(it.state, ''));
    var row = fx(btn('fs-row'), 'look-row');
    attr(row, 'aria-expanded', open ? 'true' : 'false');
    var mid = h('span', 'fs-mid');
    mid.appendChild(label(fx(h('span', 'fs-what', str(it.name, '')), 'look-name')));
    mid.appendChild(plain(fx(h('span', 'fs-why', str(it.line, '')), 'look-line')));
    if (str(it.owner_note, '')) {
      var w = fx(h('span', 'fs-why'), 'look-owner');
      add(w, label(h('span', '', 'Your note: ')), exempt(fx(h('q', 'fs-owner', it.owner_note), 'look-owner-note'), 'owner-reason'));
      mid.appendChild(w);
    }
    add(row, h('span', 'fs-icon', ICON[it.state] || '?'), mid,
        label(fx(h('span', 'fs-word', str(it.word, '')), 'look-word')), h('span', 'fs-chev', '›'));
    row.addEventListener('click', function () {
      st.look = st.look === it.id ? '' : it.id;
      st.lookTech = false;
      render(true);
    });
    box.appendChild(row);
    if (open) box.appendChild(lookMore(it));
    return box;
  }

  /* Level 2 of the look: how Factory knows, and every note as a note (never a pass or a fail). */
  function lookMore(it) {
    var more = fx(h('div', 'fs-more'), 'look-more');
    more.appendChild(label(h('h3', '', 'How Factory knows')));
    var ul = h('ul', 'fs-facts');
    arr(it.facts).forEach(function (f) { ul.appendChild(plain(fx(h('li', '', f), 'look-fact'))); });
    more.appendChild(ul);
    if (arr(it.review_notes).length) {
      more.appendChild(label(h('h3', '', 'Notes from the second AI')));
      arr(it.review_notes).forEach(function (n) {
        var d = fx(h('div', 'fs-tline fs-lnote'), 'look-note');
        add(d, label(h('b', '', str(n.about, 'Note') + ': ')), exempt(fx(h('span', '', str(n.text, '')), 'look-note-text'), 'review-note'));
        more.appendChild(d);
      });
    }
    if (arr(it.fix_first).length) {
      more.appendChild(label(h('h3', '', 'What it would change first')));
      arr(it.fix_first).forEach(function (n) {
        more.appendChild(exempt(fx(h('div', 'fs-tline fs-lnote', n), 'look-fix'), 'review-note'));
      });
    }
    if (arr(it.check_notes).length) {
      more.appendChild(label(h('h3', '', 'Notes from the check of the main button')));
      arr(it.check_notes).forEach(function (n) {
        more.appendChild(exempt(fx(h('div', 'fs-tline fs-lnote', n), 'look-check-note'), 'design-check-note'));
      });
    }
    var tb = label(fx(btn('fs-techbtn', st.lookTech ? 'Hide technical details ‹' : 'Show technical details ›'), 'look-tech-toggle'));
    attr(tb, 'aria-expanded', st.lookTech ? 'true' : 'false');
    tb.addEventListener('click', function (ev) {
      ev.stopPropagation();
      st.lookTech = !st.lookTech;
      render(true);
    });
    more.appendChild(tb);
    if (st.lookTech) more.appendChild(lookTech(it));
    return more;
  }

  /* Level 3 of the look: the pictures Factory took, served only when the sealed review names them. */
  var LOOK_SHOT = /^design\/[A-Za-z0-9._-]{1,120}\/[A-Za-z0-9._-]{1,120}\/[A-Za-z0-9._-]{1,120}\.png$/;
  function lookTech(it) {
    var t = deep(fx(h('div', 'fs-tech'), 'look-tech'));
    t.appendChild(techTitle('Pictures of the pages'));
    var shots = arr(it.shots).filter(function (x) { return LOOK_SHOT.test(str(x.file, '')); });
    if (!shots.length) t.appendChild(plain(h('div', 'fs-tline', 'No pictures were taken.')));
    shots.forEach(function (x) {
      var fig = fx(h('figure', 'fs-shot'), 'look-shot');
      var img = h('img', 'fs-shot-img');
      img.src = '/api/look-shot?build=' + encodeURIComponent(st.selected || '') + '&file=' + encodeURIComponent(x.file);
      img.alt = 'The page ' + str(x.page, '/');
      attr(img, 'data-file', x.file);
      fig.appendChild(img);
      fig.appendChild(label(fx(h('figcaption', '', 'The page ' + str(x.page, '/')), 'look-shot-page')));
      t.appendChild(fig);
    });
    t.appendChild(techLine('part: ' + str(it.id, '') + ' · review file: ' + str(it.review_file, '(none)') +
      ' · look on the record: ' + str(it.state, '')));
    return t;
  }

  /* ---------- What should I do next? ---------- */
  function nextBox(s) {
    var n = obj(s.next);
    var box = fx(h('section', 'fs-next'), 'next');
    box.appendChild(label(h('h2', '', str(n.title, 'What should I do next?'))));
    if (str(n.text, '')) box.appendChild(plain(fx(h('div', 'fs-nexttext', n.text), 'next-text')));
    arr(n.actions).forEach(function (a, i) {
      var step = fx(h('div', 'fs-step'), 'next-step');
      var body = h('div', '');
      add(body, plain(fx(h('div', 'fs-step-t', str(a.title, '')), 'next-title')));
      if (str(a.how, '')) {
        /* the contract's own words for what to try (Factory 5): the owner's words, shown as given */
        body.appendChild(exempt(fx(h('div', 'fs-how', a.how), 'next-how'), 'owner-reason'));
      }
      if (str(a.say, '')) {
        var q = fx(h('div', 'fs-quote'), 'say');
        add(q, exempt(fx(h('span', '', '“' + a.say + '”'), 'say-words'), 'say-to-claude'), copyButton(a.say));
        body.appendChild(q);
      }
      arr(a.commands).forEach(function (c) {
        body.appendChild(plain(fx(h('div', 'fs-cmd-l', str(c.label, '')), 'command-label')));
        var q = fx(h('div', 'fs-quote fs-cmd'), 'command');
        add(q, exempt(fx(h('code', '', str(c.text, '')), 'command-words'), 'owner-command'), copyButton(str(c.text, '')));
        body.appendChild(q);
      });
      add(step, h('div', 'fs-num', String(i + 1)), body);
      box.appendChild(step);
    });
    if (str(n.later, '')) box.appendChild(plain(fx(h('div', 'fs-later', n.later), 'next-later')));
    return box;
  }

  /* ---------- Time and cost (Factory 5) ---------- */
  function meterBox(s) {
    var m = s.meter;
    if (!m || typeof m !== 'object') return document.createTextNode('');
    var box = fx(h('section', 'fs-meter'), 'meter');
    box.appendChild(label(h('h2', '', str(m.title, 'Time and cost'))));
    arr(m.lines).forEach(function (t) { box.appendChild(plain(fx(h('div', 'fs-meterline', t), 'meter-line'))); });
    arr(m.roles).forEach(function (t) { box.appendChild(plain(fx(h('div', 'fs-meterrole', t), 'meter-role'))); });
    return box;
  }

  /* ---------- Right now ---------- */
  function nowPanel(s) {
    var n = obj(s.now);
    var box = fx(h('section', 'fs-now'), 'now');
    attr(box, 'aria-label', 'Right now');
    var head = h('div', 'fs-nowhead');
    var see = label(fx(btn('fs-link', 'See all activity ›'), 'see-activity'));
    see.addEventListener('click', function () { go('activity'); });
    add(head, label(h('h2', '', 'Right now')), see);
    box.appendChild(head);
    if (!arr(n.agents).length) {
      var idle = h('div', 'fs-idle');
      add(idle, h('span', 'fs-dot fs-grey'), plain(fx(h('span', '', str(n.idle, 'Nothing is running.')), 'now-idle')));
      box.appendChild(idle);
      return box;
    }
    arr(n.agents).forEach(function (a) {
      var open = st.agent === a.key;
      var ag = fx(h('div', 'fs-agent' + (open ? ' fs-open' : '')), 'agent');
      attr(ag, 'data-agent', str(a.key, ''));
      var row = fx(btn('fs-arow'), 'agent-row');
      attr(row, 'aria-expanded', open ? 'true' : 'false');
      var mid = h('span', 'fs-amid');
      add(mid, label(fx(h('b', 'fs-who', str(a.who, '')), 'agent-who')),
          plain(fx(h('span', 'fs-l1', str(a.doing, '')), 'agent-doing')));
      var l2 = h('span', 'fs-l2');
      if (str(a.part, '')) l2.appendChild(label(fx(h('span', '', a.part), 'agent-part')));
      if (str(a.part, '') && str(a.model, '')) l2.appendChild(sep());
      if (str(a.model, '')) l2.appendChild(exempt(fx(h('span', '', a.model), 'agent-model'), 'model-name'));
      mid.appendChild(l2);
      add(row, h('span', 'fs-dot fs-live'), mid, label(fx(h('span', 'fs-dur', str(a.took, '')), 'agent-took')));
      row.addEventListener('click', function () {
        st.agent = st.agent === a.key ? '' : a.key;
        render(true);
      });
      ag.appendChild(row);
      if (open) {
        var steps = fx(h('div', 'fs-steps'), 'agent-steps');
        arr(a.steps).forEach(function (x) {
          var line = fx(h('div', 'fs-stp' + (x.result === 'Refused' ? ' fs-refused' : (x.result === 'Failed' ? ' fs-failed' : ''))), 'agent-step');
          add(line, label(h('span', 'fs-tm', clockOf(x.when, false))),
              exempt(h('span', '', str(x.text, '')), 'agent-step'),
              x.result ? label(h('span', 'fs-rs', x.result)) : h('span', ''));
          steps.appendChild(line);
        });
        var note = h('div', 'fs-stepsnote');
        if (!a.steps_recorded) { note.appendChild(tag(str(s.not_recorded_tag, 'not recorded'))); text(note, ' '); }
        note.appendChild(plain(fx(h('span', '', str(a.note, '')), 'agent-note')));
        steps.appendChild(note);
        ag.appendChild(steps);
      }
      box.appendChild(ag);
    });
    return box;
  }

  /* ---------- the stuck screen: one question, a suggested answer, what to say ---------- */
  function stuckCard(s) {
    var k = obj(s.stuck);
    var card = fx(h('section', 'fs-ask'), 'stuck');
    attr(card, 'data-kind', str(k.kind, ''));
    card.appendChild(plain(fx(h('p', 'fs-happened', str(k.happened, '')), 'stuck-happened')));
    var q = fx(h('p', 'fs-q', str(k.question, '')), 'stuck-question');
    card.appendChild(k.question_exempt ? exempt(q, 'gate-question') : plain(q));
    if (str(k.note, '')) {
      var nt = h('div', 'fs-sugg fs-note');
      add(nt, label(h('div', 'fs-lab', 'The note it left')), exempt(fx(h('div', 'fs-r', k.note), 'stop-note'), 'stop-note'));
      card.appendChild(nt);
    }
    var sg = obj(k.suggested);
    if (str(sg.answer, '')) {
      var sug = fx(h('div', 'fs-sugg'), 'suggested');
      var ans = fx(h('div', 'fs-a', sg.answer), 'suggested-answer');
      add(sug, label(h('div', 'fs-lab', 'Suggested answer')), sg.exempt ? exempt(ans, 'gate-suggestion') : plain(ans));
      if (str(sg.reason, '')) sug.appendChild(plain(fx(h('div', 'fs-r', sg.reason), 'suggested-reason')));
      card.appendChild(sug);
    }
    if (str(k.say, '')) card.appendChild(sayBox(k.say));
    /* How to answer is plain text, not a button: the page cannot answer for the owner. */
    if (str(k.how, '')) card.appendChild(exempt(fx(h('p', 'fx2-answer fs-how', k.how), 'answer-how'), 'answer-how'));
    if (str(k.stop_say, '')) {
      var other = fx(h('div', 'fs-other'), 'stop-say');
      add(other, label(h('span', '', 'To stop here, say: ')), plain(h('b', '', '“' + k.stop_say + '”')));
      card.appendChild(other);
    }
    if (str(k.when, '')) card.appendChild(label(fx(h('div', 'fs-when', k.when), 'stuck-when')));
    return card;
  }

  function safetyLine(s) {
    var sf = obj(s.safety);
    var line = fx(h('div', 'fs-safe fs-safe-' + str(sf.tone, 'none')), 'safety');
    attr(line, 'data-tone', str(sf.tone, 'none'));
    add(line, h('span', 'fs-lock', sf.tone === 'boxed' ? '✓' : (sf.tone === 'open' ? '!' : '•')),
        plain(h('span', '', str(sf.text, ''))));
    return line;
  }

  function howBuiltBlock(b) {
    var d = deep(fx(h('details', 'fs-howbuilt'), 'how-built'));
    d.open = !!st.folds.howBuilt;
    d.addEventListener('toggle', function () { st.folds.howBuilt = d.open; });
    d.appendChild(label(h('summary', '', HOW_BUILT)));
    var inner = h('div', 'fs-howbody');
    inner.appendChild(planBlock(b));
    d.appendChild(inner);
    return d;
  }

  function buildView(b) {
    var s = simple();
    var frag = document.createDocumentFragment();
    var back = label(fx(btn('fs-back', '‹ All builds'), 'all-builds'));
    back.addEventListener('click', function () { go('builds'); });
    frag.appendChild(back);
    frag.appendChild(topRow(s));
    frag.appendChild(askedLine(s));
    if (str(s.alert, '')) frag.appendChild(plain(fx(h('div', 'fs-alert', s.alert), 'alert')));
    if (s.older && typeof s.older === 'object') {
      var ob = fx(h('div', 'fs-olderbox'), 'older');
      add(ob, label(fx(h('b', 'fs-oldertag', str(s.older.label, 'Made with an older Factory')), 'older-label')),
          document.createTextNode(' '), exempt(fx(h('span', '', str(s.older.note, '')), 'older-note'), 'older-record'));
      frag.appendChild(ob);
    }
    if (s.stuck) {
      frag.appendChild(stuckCard(s));
      var below = h('div', 'fs-below');
      add(below, listBlock(s), nowPanel(s));
      frag.appendChild(below);
    } else {
      frag.appendChild(answerBlock(s));
      var cols = h('div', 'fs-cols');
      var side = h('div', 'fs-side');
      add(side, nextBox(s), nowPanel(s), meterBox(s));
      add(cols, listBlock(s), side);
      frag.appendChild(cols);
    }
    frag.appendChild(el.warn);
    frag.appendChild(howBuiltBlock(b));
    frag.appendChild(safetyLine(s));
    return frag;
  }

  /* ---------- the Activity view ---------- */
  function activityView() {
    var s = simple(), act = obj(s.activity);
    var rows = arr(act.rows);
    var frag = document.createDocumentFragment();
    var back = fx(btn('fs-back'), 'activity-back');
    add(back, label(h('span', '', '‹ Back to ')), exempt(h('span', '', titleOf()), 'build-title'));
    back.addEventListener('click', function () { go('build'); });
    frag.appendChild(back);
    frag.appendChild(label(fx(h('h1', 'fs-acth', 'Activity'), 'activity-title')));
    frag.appendChild(plain(h('p', 'fs-actsub', ACTIVITY_SUB)));
    var filters = fx(h('div', 'fs-filters'), 'filters');
    var fn = FILTERS[0];
    FILTERS.forEach(function (f) {
      if (f[0] === st.filter) fn = f;
      var count = rows.filter(f[2]).length;
      var b = fx(btn('fs-fbtn' + (f[0] === 'errors' ? ' fs-err' : '') + (st.filter === f[0] ? ' fs-on' : '')), 'filter');
      attr(b, 'data-filter', f[0]);
      attr(b, 'aria-pressed', st.filter === f[0] ? 'true' : 'false');
      add(b, label(h('span', '', f[1])), label(fx(h('span', 'fs-c', String(count)), 'filter-count')));
      b.addEventListener('click', function () { st.filter = f[0]; st.row = ''; render(true); });
      filters.appendChild(b);
    });
    frag.appendChild(filters);
    if (str(act.missing, '')) {
      var legend = fx(h('p', 'fs-legend'), 'activity-missing');
      add(legend, tag(str(act.tag, 'not recorded')), document.createTextNode(' '), plain(h('span', '', act.missing)));
      frag.appendChild(legend);
    }
    var table = fx(h('table', 'fs-atable'), 'activity-table');
    var head = h('thead'), hr = h('tr');
    [['Time', 'fs-w-tm'], ['Who', 'fs-w-who'], ['What happened', ''], ['For', 'fs-w-for'], ['Result', 'fs-w-res'], ['Took', 'fs-w-took']].forEach(function (c) {
      hr.appendChild(label(h('th', c[1], c[0])));
    });
    head.appendChild(hr);
    var body = h('tbody');
    var shown = rows.filter(fn[2]);
    shown.forEach(function (r) {
      var cls = r.result === 'failed' ? ' fs-bad' : (r.result === 'refused' ? ' fs-ref' : (r.result === 'noresult' ? ' fs-nores' : ''));
      var tr = fx(h('tr', 'fs-r' + cls), 'activity-row');
      attr(tr, 'data-row', str(r.id, ''));
      attr(tr, 'data-result', str(r.result, ''));
      attr(tr, 'data-kind', str(r.kind, ''));
      attr(tr, 'tabindex', '0');
      attr(tr, 'aria-expanded', st.row === r.id ? 'true' : 'false');
      var what = h('td', '');
      what.appendChild(label(h('span', 'fs-kind', str(r.kind, ''))));
      var w = fx(h('span', '', str(r.what, '')), 'activity-what');
      what.appendChild(r.what_plain ? plain(w) : exempt(w, 'agent-step'));
      var forCell = h('td', 'fs-for');
      if (str(r['for'], '')) {
        var fspan = h('span', '', r['for']);
        forCell.appendChild(r.for_exempt ? exempt(fspan, 'contract-claim') : label(fspan));
      }
      add(tr, label(h('td', 'fs-tm', clockOf(r.when, true))), label(h('td', 'fs-who', str(r.who, ''))), what, forCell,
          add(h('td', ''), label(fx(h('span', 'fs-res fs-res-' + str(r.result, 'noresult'), RESULT_WORD[r.result] || 'No result'), 'activity-result'))),
          label(h('td', 'fs-took', str(r.took, ''))));
      var toggle = function () { st.row = st.row === r.id ? '' : r.id; render(true); };
      tr.addEventListener('click', toggle);
      tr.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter' || ev.key === ' ' || ev.key === 'Spacebar') { ev.preventDefault(); toggle(); }
      });
      body.appendChild(tr);
      if (st.row === r.id) {
        var dr = fx(h('tr', 'fs-d'), 'activity-detail');
        var td = h('td', '');
        attr(td, 'colspan', '6');
        var dt = fx(h('div', 'fs-dtext', str(r.detail, '')), 'activity-detail-text');
        td.appendChild(r.detail_exempt ? exempt(dt, 'model-name') : plain(dt));
        if (arr(r.log).length) td.appendChild(deep(exempt(fx(h('div', 'fs-log', arr(r.log).join('\n')), 'activity-log'), 'log-lines')));
        td.appendChild(plain(fx(h('div', 'fs-dsrc', str(r.source, '')), 'activity-source')));
        dr.appendChild(td);
        body.appendChild(dr);
      }
    });
    if (!shown.length) {
      var none = h('tr'), ntd = plain(h('td', 'fs-emptyrow', 'Nothing here.'));
      attr(ntd, 'colspan', '6');
      none.appendChild(ntd);
      body.appendChild(none);
    }
    add(table, head, body);
    frag.appendChild(table);
    return frag;
  }

  /* ---------- the build list ---------- */
  function isHidden(b) { return b && b.hidden === true; }
  function isOld(b) { return b && b.old === true && !isHidden(b); }

  function countLine() {
    var c = {needs: 0, working: 0, done: 0};
    var active = st.builds.filter(function (b) { return !isOld(b) && !isHidden(b); });
    if (!active.length && st.builds.length) return 'No build is active right now.';
    active.forEach(function (b) {
      var k = str(b.simple_key, 'working');
      if (k === 'stuck' || k === 'needs') c.needs += 1; else if (k === 'done') c.done += 1; else c.working += 1;
    });
    var parts = [];
    [['needs', ['%d build needs you.', '%d builds need you.'], ['%d needs you.', '%d need you.']],
     ['working', ['%d build is working.', '%d builds are working.'], ['%d is working.', '%d are working.']],
     ['done', ['%d build is done.', '%d builds are done.'], ['%d is done.', '%d are done.']]].forEach(function (x) {
      var n = c[x[0]];
      if (!n) return;
      var words = parts.length ? x[2] : x[1];
      parts.push((n === 1 ? words[0] : words[1]).replace('%d', String(n)));
    });
    return parts.join(' ') || 'No builds yet.';
  }

  /* One line per project: its plain name and its builds by word, always with the whole count. */
  function projectLine(name, builds) {
    var c = {needs: 0, working: 0, done: 0};
    builds.forEach(function (b) {
      var k = str(b.simple_key, 'working');
      if (k === 'stuck' || k === 'needs') c.needs += 1; else if (k === 'done') c.done += 1; else c.working += 1;
    });
    if (builds.length === 1) {
      return name + ': ' + (c.needs ? '1 build needs you.' : c.done ? '1 build. It is done.' : '1 build. It is working.');
    }
    var parts = [];
    if (c.needs) parts.push(c.needs + (c.needs === 1 ? ' needs you' : ' need you'));
    if (c.working) parts.push(c.working + (c.working === 1 ? ' is working' : ' are working'));
    if (c.done) parts.push(c.done + (c.done === 1 ? ' is done' : ' are done'));
    return name + ': ' + builds.length + ' builds. ' + parts.join(', ') + '.';
  }

  function buildsView() {
    var frag = document.createDocumentFragment();
    frag.appendChild(label(h('h2', 'fs-yb', 'Your builds')));
    frag.appendChild(plain(fx(h('p', 'fs-lead', countLine()), 'builds-count')));
    var list = fx(h('div', 'fs-builds'), 'builds');
    var old = st.builds.filter(isOld);
    function addRow(b) {
      var key = buildKey(b);
      var row = fx(btn('fs-brow' + (key === st.selected ? ' fs-sel' : '') + (isOld(b) ? ' fs-old' : '')), 'build-row');
      attr(row, 'data-build', key);
      if (isOld(b)) attr(row, 'data-old', '1');
      if (isHidden(b)) attr(row, 'data-hidden', '1');
      var left = h('span', 'fs-bleft');
      add(left, exempt(fx(h('span', 'fs-bname', str(b.title_plain, str(b.title, key))), 'build-row-name'), 'build-title'),
          plain(fx(h('span', 'fs-bline', str(b.simple_line, '')), 'build-row-line')));
      if (isHidden(b)) left.appendChild(label(fx(h('span', 'fs-hiddentag', 'Hidden'), 'hidden-label')));
      if (b.older === true) {
        var older = fx(h('span', 'fs-bolder'), 'build-row-older');
        add(older, label(fx(h('span', 'fs-oldertag', str(b.older_label, 'Made with an older Factory')), 'older-label')),
            exempt(fx(h('span', 'fs-oldernote', str(b.older_note, '')), 'older-note'), 'older-record'));
        left.appendChild(older);
      }
      add(row, left, pill(b.simple_key, b.simple_word), h('span', 'fs-chev', '›'));
      row.addEventListener('click', function () { choose(key); });
      list.appendChild(row);
    }
    /* grouped under their project (display only): a project with something that needs you first, then the
       others in the order of their newest build; builds keep the existing order; hidden and older builds stay out
       of the groups, and a project with no build shown here has no heading */
    var groups = [], byProject = {};
    st.builds.filter(function (b) { return !isOld(b) && !isHidden(b); }).forEach(function (b) {
      var p = str(b.project, '');
      if (!byProject[p]) { byProject[p] = {project: p, name: str(b.project_name, p), builds: []}; groups.push(byProject[p]); }
      byProject[p].builds.push(b);
    });
    function needsYou(g) {
      return g.builds.some(function (b) { var k = str(b.simple_key, ''); return k === 'needs' || k === 'stuck'; });
    }
    groups = groups.filter(needsYou).concat(groups.filter(function (g) { return !needsYou(g); }));
    groups.forEach(function (g) {
      var head = plain(fx(h('h3', 'fs-proj', projectLine(g.name, g.builds)), 'project'));
      attr(head, 'data-project', g.project);
      attr(head, 'data-name', g.name);
      list.appendChild(head);
      g.builds.forEach(addRow);
    });
    if (old.length) {
      var more = label(fx(btn('fs-showold', st.showOld ? 'Hide the older builds' :
        (old.length === 1 ? 'Show 1 older build' : 'Show ' + old.length + ' older builds')), 'show-old'));
      attr(more, 'aria-expanded', st.showOld ? 'true' : 'false');
      more.addEventListener('click', function () { st.showOld = !st.showOld; render(true); });
      list.appendChild(more);
      if (st.showOld) old.forEach(addRow);
    }
    var hid = st.builds.filter(isHidden);
    if (hid.length) {
      var reveal = label(fx(btn('fs-showold', st.showHidden ? 'Stop showing the hidden builds' :
        (hid.length === 1 ? 'Show 1 hidden build' : 'Show ' + hid.length + ' hidden builds')), 'show-hidden'));
      attr(reveal, 'aria-expanded', st.showHidden ? 'true' : 'false');
      reveal.addEventListener('click', function () { st.showHidden = !st.showHidden; render(true); });
      list.appendChild(reveal);
      if (st.showHidden) hid.forEach(addRow);
    }
    frag.appendChild(list);
    var d = deep(fx(h('details', 'fs-howbuilt fs-wordguide'), 'build-words'));
    d.appendChild(label(h('summary', '', 'What do these words mean?')));
    var box = h('div', 'fs-howbody');
    BUILD_WORDS.forEach(function (row) {
      var r = fx(h('div', 'fx2-lg'), 'build-word-row');
      add(r, label(h('b', '', row[0])), plain(h('span', '', row[1])));
      box.appendChild(r);
    });
    d.appendChild(box);
    frag.appendChild(d);
    return frag;
  }

  /* ---------- Level 3: the plan of pieces (inside "Show how it was built") ---------- */
  function goalWords() {
    if (!arr(goalsOf(st.board).items).length) return [];
    return arr(goalsOf(st.board).words).map(function (w) { return [str(w.word, ''), str(w.meaning, '')]; });
  }

  function legendBlock() {
    var d = fx(h('details', 'fx2-legend'), 'legend');
    if (st.legendOpen) d.open = true;
    d.addEventListener('toggle', function () { st.legendOpen = d.open; });
    d.appendChild(h('summary', '', 'What do these words mean?'));
    var box = h('div', 'fx2-glass fx2-legend-box');
    function rows(list) {
      list.forEach(function (row) {
        var r = fx(h('div', 'fx2-lg'), 'legend-row');
        add(r, exempt(fx(h('b', '', row[0]), 'legend-title'), 'legend-title'), plain(h('span', '', row[1])));
        box.appendChild(r);
      });
    }
    rows(LEGEND);
    box.appendChild(label(fx(h('div', 'fx2-lg-h', 'Words in the build list'), 'legend-group')));
    rows(BUILD_WORDS);
    var gw = goalWords();
    if (gw.length) {
      box.appendChild(label(fx(h('div', 'fx2-lg-h', 'Words about goals'), 'legend-group')));
      rows(gw);
    }
    d.appendChild(box);
    return d;
  }

  function stageHead(s, folded) {
    var hd = h('div', 'fx2-shd');
    var nm = h('span', 'fx2-t', str(s.name, 'Stage'));
    add(hd, h('span', 'fx2-n', s.n), label(folded ? nm : fx(nm, 'stage-name')));
    if (str(s.purpose, '')) hd.appendChild(plain(h('span', 'fx2-w', s.purpose)));
    var count = arr(s.pieces).length;
    if (s.parallel === true || count > 1) {
      hd.appendChild(label(h('span', 'fx2-par', count + ' pieces side by side')));
    }
    return hd;
  }

  function stageAttrs(n, s) {
    attr(n, 'data-stage', s.n);
    attr(n, 'data-stage-state', str(s.state, ''));
    return fx(n, 'stage');
  }

  function stageBody(s, byId) {
    var cards = h('div', 'fx2-cards');
    arr(s.pieces).forEach(function (id) {
      var p = byId[id];
      if (p) cards.appendChild(card(p));
    });
    return cards;
  }

  function foldOpen(d, key) {
    if (st.folds[key]) d.open = true;
    d.addEventListener('toggle', function () { st.folds[key] = d.open; });
  }

  function stageNode(s, byId, inFold) {
    var allDone = s.state === 'done';
    if (allDone && !inFold) {
      var d = stageAttrs(h('details', 'fx2-mat fx2-fold'), s);
      foldOpen(d, 'stage:' + s.n);
      var sm = h('summary');
      var count = str(s.count_label, arr(s.pieces).length + ' pieces');
      /* The folded stage's name stays on the visible summary line, so the hook is readable while folded. */
      var sumt = add(h('span', 'fx2-sumt'), document.createTextNode(s.n + '. '),
        fx(h('span', '', str(s.name, 'Stage')), 'stage-name'));
      add(sm, h('span', 'fx2-ck', '✓'), label(sumt),
          label(h('span', 'fx2-sumd', count + ' done · Show')));
      add(d, sm, add(h('div', 'fx2-foldbody'), stageHead(s, true), stageBody(s, byId)));
      return d;
    }
    return add(stageAttrs(h('section', 'fx2-stage'), s), stageHead(s), stageBody(s, byId));
  }

  function flow(stages, byId, inFold) {
    var box = h('div', 'fx2-flow');
    stages.forEach(function (s, i) {
      if (i) box.appendChild(h('div', 'fx2-conn'));
      box.appendChild(stageNode(s, byId, inFold));
    });
    return box;
  }

  function pieceGoalLine(p) {
    var list = arr(p.goals).map(findGoal).filter(function (g) { return !!g; });
    if (!list.length) return null;
    var passed = list.filter(function (g) { return g.result === 'passed'; }).length;
    var words = 'Goals: ' + passed + ' of ' + list.length + (list.length === 1 ? ' passed its check' : ' passed their checks');
    return label(fx(h('div', 'fx2-pgl' + (passed === list.length ? ' fx2-pgl-ok' : ''), words), 'piece-goals'));
  }

  function planBlock(board) {
    var plan = obj(board.plan), owner = obj(board.owner), counts = obj(owner.counts);
    var stages = arr(plan.stages), pieces = arr(plan.pieces);
    var byId = {};
    pieces.forEach(function (p) { byId[p.id] = p; });
    var total = num(counts.total) || pieces.length;
    var box = fx(h('section', 'fx2-plan'), 'plan');
    var ph = h('div', 'fx2-plan-h');
    add(ph, h('div', 'fx2-h2', 'The plan'), legendBlock());
    box.appendChild(ph);
    if (!stages.length) {
      box.appendChild(h('div', 'fx2-none', 'No pieces yet.'));
      return box;
    }
    box.appendChild(plain(fx(h('div', 'fx2-sub', str(owner.sentence, '')), 'sentence')));
    box.appendChild(plain(h('div', 'fx2-sub', PLAN_SUB)));
    attr(box, 'data-total', total);
    box.appendChild(flow(stages, byId, false));
    return box;
  }

  /* ---------- a piece card ---------- */
  function stateLine(p, cls) {
    var state = str(p.state, 'waiting');
    var line = h('div', cls + ' fx2-st-' + state.replace(/_/g, ''));
    add(line, label(h('span', 'fx2-st-w', str(p.state_label, STATE_WORD[state] || 'Status not recorded'))));
    var att = str(p.attempt_label, '');
    if (att && state !== 'waiting' && state !== 'done' && state !== 'needs_you') {
      add(line, sep(), label(h('span', 'fx2-try', att)));
    }
    return line;
  }

  function rolesBlock(p) {
    var roles = obj(p.roles), names = ['builder', 'checker'], box = h('div', 'fx2-roles');
    var any = false;
    names.forEach(function (k) {
      var r = roles[k];
      if (!r) return;
      any = true;
      var state = p.state;
      var on = (k === 'builder' && state === 'building') || (k === 'checker' && state === 'checking');
      var row = h('div', 'fx2-role' + (on ? ' fx2-on' : ''));
      add(row, label(h('b', '', str(r.name, k))), label(h('span', 'fx2-role-n', str(r.note, ''))));
      box.appendChild(row);
    });
    return any ? box : null;
  }

  function chipsBlock(p) {
    var c = obj(p.chips), items = arr(c.items);
    if (!items.length) return null;
    var box = h('div', 'fx2-chips');
    var earlier = num(c.earlier) || 0;
    if (earlier > 0) add(box, h('span', 'fx2-ar', '+' + earlier + ' earlier ›'));
    items.forEach(function (it, i) {
      if (i) box.appendChild(h('span', 'fx2-ar', '›'));
      var tone = str(it.tone, '');
      box.appendChild(label(h('span', 'fx2-chip' + (tone ? ' fx2-chip-' + tone : ''), str(it.text, ''))));
    });
    return box;
  }

  function card(p) {
    var state = str(p.state, 'waiting');
    var cls = {needs_you: 'fx2-act', building: 'fx2-act', checking: 'fx2-act', sent_back: 'fx2-sb',
      stopped: 'fx2-sb', waiting: 'fx2-wt', built: 'fx2-wt', done: 'fx2-dn'}[state] || '';
    var c = h('div', 'fx2-mat fx2-pc ' + cls);
    fx(c, 'piece');
    attr(c, 'data-piece', p.id);
    attr(c, 'data-state', state);
    attr(c, 'data-call-count', arr(p.calls).length);
    attr(c, 'role', 'button');
    attr(c, 'tabindex', '0');
    add(c, stateLine(p, 'fx2-st'),
        label(h('div', 'fx2-nm', str(p.name, 'A piece without a plain name'))),
        plain(h('div', 'fx2-ds', str(p.purpose, ''))), pieceGoalLine(p));
    var now = str(p.now, '');
    if (state === 'waiting') {
      if (now) c.appendChild(plain(h('div', 'fx2-after', now)));
    } else if (state === 'done') {
      if (str(p.summary, '')) c.appendChild(label(h('div', 'fx2-after', p.summary)));
    } else if (state === 'needs_you') {
      if (now) c.appendChild(plain(h('div', 'fx2-now', now)));
      c.appendChild(h('div', 'fx2-after fx2-ask', 'Answer at the top of this page.'));
    } else {
      if (now) c.appendChild(plain(h('div', 'fx2-now', now)));
      var last = obj(p.last);
      if (str(last.text, '')) {
        var lb = h('div', 'fx2-last'), inner = h('span', 'fx2-last-in');
        add(inner, label(h('b', '', str(last.label, 'Last') + ':')), document.createTextNode(' '),
            plain(h('span', 'fx2-last-t', last.text)));
        c.appendChild(add(lb, inner));
      }
      add(c, rolesBlock(p), chipsBlock(p));
      if (str(p.quiet_text, '')) c.appendChild(plain(h('div', 'fx2-quiet', p.quiet_text)));
    }
    c.addEventListener('click', function () { openDrawer('piece', p.id); });
    c.addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter' || ev.key === ' ' || ev.key === 'Spacebar') {
        ev.preventDefault();
        openDrawer('piece', p.id);
      }
    });
    return c;
  }

  /* ---------- the piece drawer (Level 3) ---------- */
  function findPiece(id) {
    var list = arr(obj(obj(st.board).plan).pieces);
    for (var i = 0; i < list.length; i++) if (list[i].id === id) return list[i];
    return null;
  }

  function techLine(words) { return fx(h('div', 'fx2-techline', words), 'tech'); }

  function callBlock(c) {
    var state = str(c.state, '');
    var b = fx(h('div', 'fx2-call'), 'call');
    var res = state === 'done' ? 'fx2-ok' : (state === 'running' ? 'fx2-go' : 'fx2-warn-t');
    var top = h('div', 'fx2-call-a');
    add(top, label(h('b', '', str(c.label, 'Attempt'))), label(h('span', 'fx2-res ' + res, str(c.result, ''))));
    var who = str(c.who, str(c.role_name, 'Worker') + ', ' + str(c.model_name, 'Model not recorded'));
    var start = str(c.start_label, '');
    if (start) {
      if (state === 'running') who += ' · ' + start + ' to now';
      else if (str(c.end_label, '')) who += ' · ' + start + ' to ' + c.end_label +
        (str(c.duration_label, '') ? ' (' + c.duration_label + ')' : '');
      else who += ' · ' + start;
    }
    add(b, top, exempt(h('div', 'fx2-who', who), 'who-line'),
        plain(h('div', 'fx2-pn', str(c.plain, ''))));
    if (str(c.note, '')) {
      var nt = h('div', 'fx2-note');
      add(nt, h('span', 'fx2-note-l', 'The note it left: '), exempt(fx(h('span', '', c.note), 'stop-note'), 'stop-note'));
      b.appendChild(nt);
    }
    var then = str(c.then, '');
    if (then) b.appendChild(plain(h('div', 'fx2-th', /^Next:/.test(then) ? then : 'Then: ' + then)));
    b.appendChild(techLine('entry: ' + str(c.key, '(none)') + ' · call: ' + str(c.call, '(none)')));
    b.appendChild(techLine('role: ' + str(c.role, '(none)') + ' · model: ' + str(c.model, '(none)') +
      ' · loop: ' + (c.loop === null || c.loop === undefined ? 'none' : c.loop) +
      ' · state: ' + str(c.state, '(none)')));
    if (str(c.stop_reason, '')) b.appendChild(techLine('stop reason: ' + c.stop_reason));
    b.appendChild(techLine('plain source: ' + str(c.plain_source, '(none)')));
    b.appendChild(techLine('raw note: ' + str(c.raw_note, '(empty)')));
    return b;
  }

  function fillPieceDrawer(p) {
    var state = str(p.state, 'waiting');
    attr(el.drawer, 'data-piece', p.id);
    add(el.dhead, label(h('h2', '', str(p.name, 'A piece without a plain name'))),
        plain(h('div', 'fx2-pur', str(p.purpose, ''))));
    var wrap = h('div', 'fx2-dst');
    wrap.appendChild(stateLine(p, 'fx2-st fx2-dst-line'));
    el.dhead.appendChild(wrap);
    if (MEANING[state] !== undefined) el.dhead.appendChild(plain(h('div', 'fx2-mean', LEGEND[MEANING[state]][1])));
    var calls = arr(p.calls);
    var tech = h('div', 'fx2-techblock');
    fx(tech, 'tech');
    var deps = arr(p.depends_on);
    add(tech, h('div', '', 'piece id: ' + p.id),
        h('div', '', 'waits for: ' + (deps.length ? deps.join(', ') : 'nothing')),
        h('div', '', 'name in the log: ' + str(p.tech_name, '(none)')));
    el.dbody.appendChild(tech);
    if (!calls.length) {
      el.dbody.appendChild(h('div', 'fx2-sec', 'Nobody has started on this piece yet.'));
      var names = arr(p.waits_for_names);
      if (names.length) el.dbody.appendChild(plain(h('div', 'fx2-mean', 'It starts after: ' + names.join(', ') + '.')));
    } else {
      el.dbody.appendChild(h('div', 'fx2-sec', 'What happened, in order'));
      calls.forEach(function (c) { el.dbody.appendChild(callBlock(c)); });
    }
    var goals = arr(p.goals).map(findGoal).filter(function (g) { return !!g; });
    if (goals.length) {
      el.dbody.appendChild(h('div', 'fx2-sec fx2-sec-big', 'Goals this piece must meet'));
      goals.forEach(function (g) {
        var box = fx(h('div', 'fx2-pgoal'), 'piece-goal');
        attr(box, 'data-goal', g.id);
        var claim = str(g.claim, '') ? exempt(fx(h('div', 'fx2-pgoal-claim', g.claim), 'goal-claim'), 'contract-claim') :
          plain(fx(h('div', 'fx2-pgoal-claim fx2-dimtext', 'The claim is not in the record.'), 'goal-claim'));
        add(box, resultLine(g), claim, thingTech(g));
        el.dbody.appendChild(box);
      });
    }
  }

  function renderDrawer() {
    if (!st.drawer) return;
    var piece = findPiece(st.drawer.id);
    var key = JSON.stringify([st.drawer, piece, arr(piece && piece.goals).map(findGoal)]);
    if (key === st.drawerKey) return;
    if (!piece) { closeDrawer(true); return; }
    st.drawerKey = key;
    clear(el.dhead);
    clear(el.dbody);
    fillPieceDrawer(piece);
  }

  function openDrawer(kind, id) {
    buildDrawer();
    st.drawer = {kind: kind, id: id};
    st.drawerKey = '';
    renderDrawer();
    if (!st.drawer) return;
    el.drawer.classList.toggle('fx2-showtech', st.tech);
    el.tech.checked = st.tech;
    el.drawer.setAttribute('aria-hidden', 'false');
    el.drawer.classList.add('fx2-open');
    el.scrim.classList.add('fx2-open');
    el.close.focus();
  }

  function closeDrawer(quiet) {
    if (!el.drawer) return;
    var was = st.drawer;
    st.drawer = null;
    st.drawerKey = '';
    el.drawer.setAttribute('aria-hidden', 'true');
    el.drawer.removeAttribute('data-piece');
    el.drawer.classList.remove('fx2-open');
    el.scrim.classList.remove('fx2-open');
    if (was && !quiet) focusOpener(was);
  }

  function focusOpener(was) {
    var nodes = document.querySelectorAll('[data-fx="part"], [data-fx="piece"]');
    for (var i = 0; i < nodes.length; i++) {
      var n = nodes[i];
      if ((n.getAttribute('data-part') || n.getAttribute('data-piece')) === was.id && n.offsetParent !== null) {
        var b = n.getAttribute('data-fx') === 'part' ? n.querySelector('button') : n;
        if (b) { b.focus(); return; }
      }
    }
  }

  /* ---------- rendering ---------- */
  var KEEP_ATTRS = ['data-thing', 'data-part', 'data-piece', 'data-agent', 'data-filter', 'data-row', 'data-build'];

  function focusKey() {
    var a = document.activeElement;
    if (!a || !el.data.contains(a) || !a.getAttribute) return null;
    var holder = a.closest ? a.closest('[data-fx]') : null;
    if (!holder) return null;
    var key = {fx: a.getAttribute('data-fx') || '', holderFx: holder.getAttribute('data-fx'), attrs: {}};
    var n = a;
    while (n && n !== el.data) {
      KEEP_ATTRS.forEach(function (name) { if (n.getAttribute && n.getAttribute(name) !== null && !key.attrs[name]) key.attrs[name] = n.getAttribute(name); });
      n = n.parentNode;
    }
    return key;
  }

  function refocus(key) {
    if (!key) return;
    var list = el.data.querySelectorAll(key.fx ? '[data-fx="' + key.fx + '"]' : '[data-fx="' + key.holderFx + '"]');
    for (var i = 0; i < list.length; i++) {
      var n = list[i], ok = true;
      Object.keys(key.attrs).forEach(function (name) {
        var m = n, found = null;
        while (m && m !== el.data && found === null) { found = m.getAttribute ? m.getAttribute(name) : null; m = m.parentNode; }
        if (found !== key.attrs[name]) ok = false;
      });
      if (ok) { n.focus(); return; }
    }
  }

  function render(force) {
    if (!build()) return;
    el.emptyMsg.style.display = st.empty ? '' : 'none';
    el.data.style.display = st.board && !st.empty ? '' : 'none';
    if (st.board && !st.empty) {
      var b = st.board;
      var warns = arr(b.warnings);
      clear(el.warn);
      /* Notes about the record are technical (Level 3): one closed line says how many there are. */
      if (warns.length) el.warn.appendChild(label(fx(h('summary', 'fs-notes-h', 'Notes from Factory (' + warns.length + ')'), 'warnings-title')));
      warns.forEach(function (w) { el.warn.appendChild(plain(fx(h('div', 'fs-note-line', w), 'warning'))); });
      el.warn.open = !!st.folds.notes;
      el.warn.style.display = warns.length ? '' : 'none';
      if (force || el.renderedKey !== st.boardKey) {
        el.renderedKey = st.boardKey;
        var keep = focusKey();
        var frag = st.view === 'activity' ? activityView() : (st.view === 'builds' ? buildsView() : buildView(b));
        clear(el.data);
        attr(el.data, 'data-view', st.view);
        el.data.appendChild(frag);
        refocus(keep);
        renderDrawer();
      }
    } else {
      el.warn.style.display = 'none';
    }
    footer();
    setTitle();
  }

  function setTitle() {
    var name = (st.board && !st.empty) ? titleOf() : '';
    if (st.view === 'builds' && st.board && !st.empty) name = 'Your builds';
    document.title = name ? name + ' · factory' : 'factory';
  }

  function footer() {
    if (!el.foot) return;
    el.foot.style.display = st.board && !st.empty ? '' : 'none';
    if (!st.goodAt) { el.footAge.textContent = ''; return; }
    var s = Math.max(0, Math.round((Date.now() - st.goodAt) / 1000));
    el.footAge.textContent = 'Updated ' + s + ' s ago';
  }

  /* ---------- talking to the server ---------- */
  function good(p) {
    st.empty = !p.builds || !p.builds.length;
    st.builds = p.builds || [];
    st.selected = p.selected;
    st.board = p.board || null;
    st.boardKey = JSON.stringify([st.builds, st.selected, st.board]);
    st.goodAt = Date.now();
    setBanner('');
    setStale(false);
  }

  function schedule(ms) { st.nextAt = Date.now() + ms; }

  function load() {
    if (!build()) return;
    // A request that is still waiting when the next one is due is dropped, so a slow
    // answer never blocks the page from asking again.
    if (st.ctl) { try { st.ctl.abort(); } catch (e) { /* already done */ } }
    st.ctl = (typeof AbortController === 'function') ? new AbortController() : null;
    st.inflight = true;
    var mine = ++st.seq;
    schedule(st.board ? (running() ? FAST_MS : SLOW_MS) : RETRY_MS);
    var q = st.chosen ? '?build=' + encodeURIComponent(st.chosen) : '';
    var opts = {cache: 'no-store'};
    if (st.ctl) opts.signal = st.ctl.signal;
    fetch('/api/factory' + q, opts).then(function (r) {
      return r.json();
    }).then(function (p) {
      if (mine !== st.seq) return;
      if (p && p.ok === true) {
        good(p);
        schedule(running() ? FAST_MS : SLOW_MS);
      } else {
        setBanner(str(p && p.error, 'Something went wrong while loading this build.'));
        setStale(!!st.board);
        schedule(running() ? FAST_MS : SLOW_MS);
      }
      render(false);
    }).catch(function () {
      if (mine !== st.seq) return;
      setBanner("Can't reach the dashboard. Trying again.");
      setStale(!!st.board);
      schedule(RETRY_MS);
      render(false);
    }).then(function () {
      if (mine === st.seq) st.inflight = false;
    });
  }

  function tick() {
    if (!visible()) return;
    footer();
    if (Date.now() >= st.nextAt) load();
  }

  function wake() {
    if (!visible()) {
      closeDrawer(true);
      return;
    }
    build();
    render(false);
    if (Date.now() >= st.nextAt) st.nextAt = 0;
    tick();
  }

  function onKey(ev) {
    if (ev.key !== 'Escape' || !visible()) return;
    if (st.drawer) { closeDrawer(false); return; }
    if (st.legendOpen) {
      var lg = el.data && el.data.querySelector('[data-fx="legend"]');
      st.legendOpen = false;
      if (lg) lg.open = false;
    }
  }

  function onClick(ev) {
    if (!visible()) return;
    var t = ev.target;
    if (st.legendOpen && !(t.closest && t.closest('.fx2-legend'))) {
      var lg = el.data && el.data.querySelector('[data-fx="legend"]');
      st.legendOpen = false;
      if (lg) lg.open = false;
    }
  }

  function buildFromUrl() {
    try {
      var params = new URLSearchParams(location.search);
      var q = params.get('build');
      if (q && validBuild(q)) st.chosen = q;
      var v = params.get('view');
      if (v === 'activity' || v === 'builds') st.view = v;
    } catch (e) { /* no URL state: follow the most recent build */ }
  }

  function start() {
    if (!build()) return;
    buildFromUrl();
    document.addEventListener('visibilitychange', wake);
    document.addEventListener('keydown', onKey);
    document.addEventListener('click', onClick);
    load();
    setInterval(tick, 500);
  }

  /* ---------- intro (dashboard only) ---------- */
  /* Long enough to read: the word and its line hold for about 3 seconds before the page fades in. */
  var INTRO_OUT_MS = 3000, INTRO_END_MS = 3400, INTRO_MAX_MS = 4000, INTRO_SKIP_MS = 150;
  var INTRO_SHEEN_MS = 1200;
  var INTRO_KEY = 'factory-intro';

  /* Plays by itself once per browser tab: the word, one line under it, then the page fades in.
     Selecting the word "factory" at the top of the page plays it again (replay is true).
     Decoration only: any failure removes the overlay and shows the page. */
  function intro(replay) {
    var over = null, view = null, mark = null, timers = [], ended = false, skipped = false;

    function later(fn, ms) { timers.push(setTimeout(fn, ms)); }

    function lock(on) {
      [view, mark].forEach(function (n) {
        if (!n) return;
        if (on) { n.setAttribute('inert', ''); n.setAttribute('aria-hidden', 'true'); }
        else { n.removeAttribute('inert'); n.removeAttribute('aria-hidden'); }
      });
    }

    function reveal() { if (view) view.classList.remove('fd-pre'); }

    function finish() {
      if (ended) return;
      ended = true;
      timers.forEach(function (t) { clearTimeout(t); });
      timers = [];
      document.removeEventListener('keydown', onIntroKey, true);
      if (over) {
        over.removeEventListener('pointerdown', skip);
        over.removeEventListener('click', skip);
        if (over.parentNode) over.parentNode.removeChild(over);
      }
      reveal();
      lock(false);
      if (replay && replay.focus) replay.focus();
    }

    function skip(ev) {
      if (ev && ev.stopPropagation) ev.stopPropagation();
      if (ended || skipped) return;
      skipped = true;
      timers.forEach(function (t) { clearTimeout(t); });
      timers = [];
      if (over) over.classList.add('fd-skip');
      reveal();
      later(finish, INTRO_SKIP_MS);
    }

    function onIntroKey(ev) {
      if (ended) return;
      ev.preventDefault();
      ev.stopPropagation();
      skip();
    }

    try {
      if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
      if (document.getElementById('fd-intro')) return;
      var seen = false;
      try { seen = window.sessionStorage.getItem(INTRO_KEY) === 'seen'; } catch (e) { seen = false; }
      if (seen && !replay) return;
      try { window.sessionStorage.setItem(INTRO_KEY, 'seen'); } catch (e) { /* not remembered */ }

      view = document.getElementById(VIEW_ID);
      mark = document.querySelector('[data-fx=watermark]');
      over = fx(h('div', 'fd-intro'), 'intro');
      over.id = 'fd-intro';
      attr(over, 'aria-hidden', 'true');
      var word = fx(h('div', 'fd-intro-word'), 'intro-word');
      'factory'.split('').forEach(function (ch) { word.appendChild(h('span', 'fd-intro-l', ch)); });
      var by = fx(h('div', 'fd-intro-by', 'by Nayan Kanaparthi'), 'intro-by');
      add(over, word, by);
      if (view) { view.classList.add('fd-pre'); }
      lock(true);
      document.body.insertBefore(over, document.body.firstChild);

      /* Each letter learns where it sits in the word, so one light can cross all of them together. */
      var width = word.offsetWidth;
      var letters = word.childNodes;
      for (var i = 0; i < letters.length; i++) {
        letters[i].style.setProperty('--fd-lx', letters[i].offsetLeft + 'px');
        letters[i].style.setProperty('--fd-ww', width + 'px');
      }

      over.addEventListener('pointerdown', skip);
      over.addEventListener('click', skip);
      document.addEventListener('keydown', onIntroKey, true);

      later(function () { if (over) over.classList.add('fd-sheen'); }, INTRO_SHEEN_MS);
      later(function () { if (over) over.classList.add('fd-out'); reveal(); }, INTRO_OUT_MS);
      later(finish, INTRO_END_MS);
      later(finish, INTRO_MAX_MS);
    } catch (e) {
      finish();
    }
  }
  /* The word "factory" at the top becomes a button that plays the intro again. */
  function replayButton() {
    try {
      if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
      var old = document.querySelector('.fd-wordmark');
      if (!old || !old.parentNode) return;
      var b = fx(h('button', 'fd-wordmark fd-replay', 'factory'), 'replay');
      attr(b, 'type', 'button');
      attr(b, 'title', 'Play the intro again');
      attr(b, 'aria-label', 'factory, play the intro again');
      b.addEventListener('click', function (ev) {
        if (ev && ev.stopPropagation) ev.stopPropagation();
        intro(b);
      });
      old.parentNode.replaceChild(b, old);
    } catch (e) { /* the plain word stays */ }
  }
  replayButton();
  intro();
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
