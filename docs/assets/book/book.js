// The interactive parts of a book page: runnable notebook cells, the widgets they draw, math, and the
// "predict, then check" cards. Python runs in worker.js; see nbshim.py for the messages it sends.
(function () {
  const here = document.currentScript.src;
  const assets = here.slice(0, here.lastIndexOf('/') + 1);

  // ------------------------------------------------------------ math

  function renderMath(root) {
    if (!window.katex) return;
    root.querySelectorAll('.math:not([data-done])').forEach((el) => {
      el.setAttribute('data-done', '');
      try {
        katex.render(el.textContent, el, {
          displayMode: el.classList.contains('block'), throwOnError: false, trust: false,
        });
      } catch (e) { /* leave the TeX source visible */ }
    });
  }

  function latexToNodes(tex) {
    // Outputs like "$\displaystyle x$" or "$$x$$" or "\begin{align}..."
    const div = document.createElement('div');
    div.className = 'math block';
    div.textContent = tex.trim().replace(/^\$\$?|\$\$?$/g, '');
    return div;
  }

  // ------------------------------------------------------------ output areas ("sinks")

  const sinks = new Map(); // sink id -> element
  const pending = new Map(); // sink id -> items that arrived before the element existed
  const clearOnNext = new Set();

  function registerSink(id, el) {
    sinks.set(id, el);
    for (const item of pending.get(id) || []) appendItem(el, item, id);
    pending.delete(id);
  }

  function clearSink(id, wait) {
    if (wait) { clearOnNext.add(id); return; }
    const el = sinks.get(id);
    if (el) el.replaceChildren();
    pending.delete(id);
  }

  function deliver(id, item) {
    const el = sinks.get(id);
    if (!el) {
      if (!pending.has(id)) pending.set(id, []);
      pending.get(id).push(item);
      return;
    }
    appendItem(el, item, id);
  }

  function appendItem(el, item, id) {
    if (clearOnNext.has(id)) { clearOnNext.delete(id); el.replaceChildren(); }
    if (el.dataset.saved !== undefined) { delete el.dataset.saved; el.replaceChildren(); }
    let node;
    switch (item.kind) {
      case 'stream': {
        const last = el.lastElementChild;
        if (last && last.classList.contains('out-stream') && last.dataset.name === item.name) {
          last.textContent += item.text;
          return;
        }
        node = document.createElement('pre');
        node.className = 'out-stream' + (item.name === 'stderr' ? ' stderr' : '');
        node.dataset.name = item.name;
        node.textContent = item.text;
        break;
      }
      case 'text':
        node = document.createElement('pre');
        node.className = 'out-text';
        node.textContent = item.text;
        break;
      case 'html':
        node = document.createElement('div');
        node.className = 'out-html';
        node.innerHTML = item.text;
        break;
      case 'markdown':
        node = document.createElement('div');
        node.className = 'out-markdown';
        node.textContent = item.text;
        break;
      case 'latex':
        node = latexToNodes(item.text);
        break;
      case 'image':
        node = document.createElement('img');
        node.className = 'out-image';
        node.alt = 'Plot output';
        node.src = `data:${item.mime};base64,${item.data}`;
        break;
      case 'error':
        node = document.createElement('div');
        node.className = 'out-error';
        node.innerHTML = '<strong></strong><span></span><pre></pre>';
        node.querySelector('strong').textContent = item.ename;
        node.querySelector('span').textContent = item.evalue ? ': ' + item.evalue : '';
        node.querySelector('pre').textContent = item.trace;
        if (!item.trace) node.querySelector('pre').remove();
        break;
      case 'widget':
        node = renderWidget(item.spec);
        break;
      default:
        return;
    }
    el.appendChild(node);
    renderMath(el);
  }

  // ------------------------------------------------------------ widgets

  const widgetEls = new Map(); // widget id -> element
  const inFlight = new Map(); // widget id -> {latest value waiting to be sent} while Python is busy with one

  function sendWidget(id, value) {
    if (inFlight.has(id)) { inFlight.set(id, { value }); return; }
    inFlight.set(id, null);
    kernel.post({ type: 'widget_event', id, value });
  }

  function widgetEventDone(id) {
    const next = inFlight.get(id);
    inFlight.delete(id);
    if (next) sendWidget(id, next.value);
  }

  function fmt(spec, v) {
    if (spec.integer) return String(v);
    const m = /\.(\d+)f/.exec(spec.format || '');
    const digits = m ? +m[1] : Math.max(0, Math.min(4, -Math.floor(Math.log10(spec.step || 0.1))));
    return Number(v).toFixed(digits);
  }

  function labelFor(spec, control) {
    const wrap = document.createElement('label');
    wrap.className = 'w-row';
    if (spec.description) {
      const d = document.createElement('span');
      d.className = 'w-desc';
      d.innerHTML = spec.description; // descriptions sometimes carry HTML or math
      wrap.appendChild(d);
    }
    wrap.appendChild(control);
    return wrap;
  }

  function renderWidget(spec) {
    let el;
    switch (spec.kind) {
      case 'slider':
      case 'logslider': {
        const log = spec.kind === 'logslider';
        const input = document.createElement('input');
        input.type = 'range';
        input.min = spec.min; input.max = spec.max; input.step = spec.step;
        input.value = log ? Math.log(spec.value) / Math.log(spec.base) : spec.value;
        input.disabled = spec.disabled;
        const out = document.createElement('output');
        const value = () => (log ? Math.pow(spec.base, +input.value) : +input.value);
        const show = () => { out.textContent = fmt(log ? { format: '.3g' } : spec, value()); };
        if (log) out.textContent = Number(value().toPrecision(3)); else show();
        input.addEventListener('input', () => {
          if (log) out.textContent = Number(value().toPrecision(3)); else show();
          if (spec.continuous) sendWidget(spec.id, value());
        });
        input.addEventListener('change', () => { if (!spec.continuous) sendWidget(spec.id, value()); });
        const control = document.createElement('span');
        control.className = 'w-slider';
        control.append(input, out);
        el = labelFor(spec, control);
        break;
      }
      case 'number': {
        const input = document.createElement('input');
        input.type = 'number'; input.value = spec.value; input.step = spec.step;
        input.addEventListener('change', () => sendWidget(spec.id, +input.value));
        el = labelFor(spec, input);
        break;
      }
      case 'dropdown': {
        const select = document.createElement('select');
        spec.labels.forEach((label, i) => {
          const o = document.createElement('option');
          o.value = i; o.textContent = label;
          if (i === spec.index) o.selected = true;
          select.appendChild(o);
        });
        select.disabled = spec.disabled;
        select.addEventListener('change', () => sendWidget(spec.id, +select.value));
        el = labelFor(spec, select);
        break;
      }
      case 'checkbox': {
        const input = document.createElement('input');
        input.type = 'checkbox'; input.checked = spec.value; input.disabled = spec.disabled;
        input.addEventListener('change', () => sendWidget(spec.id, input.checked));
        el = labelFor(spec, input);
        el.classList.add('w-check');
        break;
      }
      case 'text':
      case 'textarea': {
        const input = document.createElement(spec.kind === 'text' ? 'input' : 'textarea');
        input.value = spec.value; input.placeholder = spec.placeholder || '';
        input.addEventListener('change', () => sendWidget(spec.id, input.value));
        el = labelFor(spec, input);
        break;
      }
      case 'label':
        el = document.createElement('div');
        el.className = 'w-label';
        el.textContent = spec.value;
        break;
      case 'html':
        el = document.createElement('div');
        el.className = 'w-html';
        el.innerHTML = spec.value;
        break;
      case 'button':
        el = document.createElement('button');
        el.type = 'button';
        el.className = 'w-button' + (spec.style ? ' ' + spec.style : '');
        el.textContent = spec.description || 'Run';
        el.disabled = spec.disabled;
        el.addEventListener('click', () => sendWidget(spec.id, true));
        break;
      case 'output':
        el = widgetEls.get(spec.id) || document.createElement('div');
        el.className = 'w-output';
        registerSink(spec.id, el);
        break;
      case 'box':
        el = document.createElement('div');
        el.className = 'w-box ' + spec.direction;
        spec.children.forEach((c) => el.appendChild(renderWidget(c)));
        break;
      default:
        el = document.createElement('div');
    }
    el.dataset.widget = spec.id;
    if (spec.width) el.style.width = spec.width;
    widgetEls.set(spec.id, el);
    return el;
  }

  function updateWidget(spec) {
    const old = widgetEls.get(spec.id);
    if (!old || !old.isConnected) return;
    if (spec.kind === 'output') return;
    const fresh = renderWidget(spec);
    old.replaceWith(fresh);
    renderMath(fresh);
  }

  // ------------------------------------------------------------ the Python worker

  const statusEls = () => document.querySelectorAll('[data-kernel-status]');
  const kernel = {
    worker: null,
    ready: null,
    runs: new Map(),
    nextId: 1,
    start() {
      if (this.worker) return this.ready;
      setStatus('Starting Python (the first time takes about 20 seconds)…', 'busy');
      this.worker = new Worker(assets + 'worker.js');
      this.ready = new Promise((resolve, reject) => { this._resolve = resolve; this._reject = reject; });
      this.worker.onmessage = (e) => this.receive(e.data);
      this.worker.onerror = (e) => { setStatus('Python failed to start: ' + e.message, 'error'); };
      const page = pageFiles();
      this.post({ type: 'init', files: page.files, cwd: page.cwd });
      return this.ready;
    },
    post(msg) { this.worker.postMessage(msg); },
    run(code, sink, quiet) {
      const id = this.nextId++;
      return new Promise((resolve) => {
        this.runs.set(id, resolve);
        this.post({ type: 'run', id, code, sink, quiet: !!quiet });
      });
    },
    restart() {
      if (this.worker) this.worker.terminate();
      this.worker = null;
      for (const resolve of this.runs.values()) resolve(false);
      this.runs.clear();
      inFlight.clear();
      ran.clear();
      document.querySelectorAll('.nb-cell').forEach((c) => setCellState(c, ''));
      setStatus('Python stopped. Run a cell to start it again.', '');
    },
    receive(data) {
      const msg = typeof data === 'string' ? JSON.parse(data) : data;
      switch (msg.type) {
        case 'status': setStatus(msg.text === 'Ready' ? 'Python is ready.' : msg.text, msg.text === 'Ready' ? 'ready' : 'busy'); break;
        case 'ready': this._resolve(); break;
        case 'failed': this._reject(new Error(msg.error)); break;
        case 'done': { const r = this.runs.get(msg.id); this.runs.delete(msg.id); if (r) r(msg.ok); break; }
        case 'event_done': widgetEventDone(msg.id); break;
        case 'output': deliver(msg.sink, msg.item); break;
        case 'clear': clearSink(msg.sink, msg.wait); break;
        case 'widget_update': updateWidget(msg.spec); break;
      }
    },
  };

  function setStatus(text, state) {
    statusEls().forEach((el) => { el.textContent = text; el.dataset.state = state; });
  }

  function pageFiles() {
    const el = document.getElementById('nb-files');
    return el ? JSON.parse(el.textContent) : { files: [], cwd: '' };
  }

  // ------------------------------------------------------------ cells

  const ran = new Set(); // cell ids run since Python started
  let chain = Promise.resolve();

  function setCellState(cell, state, text) {
    cell.dataset.state = state;
    const s = cell.querySelector('.nb-state');
    if (s) s.textContent = text || { running: 'Running…', queued: 'Waiting…', ok: '✓', error: 'Error' }[state] || '';
  }

  function cellSource(cell) {
    return cell.querySelector('textarea.nb-src').value;
  }

  function runnable(cell) {
    return !cell.hasAttribute('data-local-only');
  }

  // A "runs locally only" cell still runs, quietly and without its unavailable imports, so the imports and
  // variables it sets up exist for the cells after it. Its saved output stays on the page.
  async function runQuietly(cell) {
    setCellState(cell, 'running', 'Setting up…');
    await kernel.run(cellSource(cell), 'quiet', true);
    sinks.delete('quiet');
    pending.delete('quiet');
    ran.add(cell.id);
    setCellState(cell, '', '');
    return true;
  }

  async function runOne(cell) {
    if (!runnable(cell)) return runQuietly(cell);
    const out = cell.querySelector('.nb-output');
    const sink = out.id;
    registerSink(sink, out);
    out.dataset.saved = ''; // cleared by the first new output
    setCellState(cell, 'running');
    const ok = await kernel.run(cellSource(cell), sink);
    if (out.dataset.saved !== undefined) { delete out.dataset.saved; out.replaceChildren(); }
    ran.add(cell.id);
    setCellState(cell, ok ? 'ok' : 'error');
    if (!ok) explainMissingName(cell, out);
    return ok;
  }

  // A NameError after a "runs locally only" cell almost always means the name came from that cell.
  function explainMissingName(cell, out) {
    const err = out.querySelector('.out-error');
    if (!err || !/^NameError/.test(err.textContent)) return;
    const cells = [...document.querySelectorAll('.nb-cell')];
    const local = cells.slice(0, cells.indexOf(cell)).filter((c) => !runnable(c));
    if (!local.length) return;
    const hint = document.createElement('p');
    hint.className = 'out-hint';
    hint.textContent = 'This cell probably needs something from a cell above that runs locally only ' +
      `(it needs ${local[local.length - 1].dataset.localOnly}). To run it, open the notebook on your own computer.`;
    err.appendChild(hint);
  }

  // Runs any earlier cells that haven't run yet, then this one, the way "Run All Above" would.
  function runThrough(target) {
    const cells = [...document.querySelectorAll('.nb-cell')];
    const upto = cells.indexOf(target);
    const todo = cells.slice(0, upto).filter((c) => !ran.has(c.id));
    todo.push(target);
    todo.forEach((c) => setCellState(c, 'queued'));
    chain = chain.then(async () => {
      try { await kernel.start(); } catch (e) { todo.forEach((c) => setCellState(c, 'error', 'Python failed to start')); return; }
      for (const c of todo) {
        const ok = await runOne(c);
        if (!ok && c !== target) {
          todo.slice(todo.indexOf(c) + 1).forEach((rest) => setCellState(rest, '', 'Not run: an earlier cell failed'));
          return;
        }
      }
    });
    return chain;
  }

  function runAll() {
    const cells = [...document.querySelectorAll('.nb-cell')].filter(runnable);
    if (cells.length) runThrough(cells[cells.length - 1]);
  }

  function toggleEdit(cell) {
    const pre = cell.querySelector('pre.nb-code');
    const ta = cell.querySelector('textarea.nb-src');
    const editing = ta.hidden;
    ta.hidden = !editing;
    pre.hidden = editing;
    cell.querySelector('.nb-edit').textContent = editing ? 'Done' : 'Edit';
    if (editing) {
      autosize(ta);
      ta.focus();
    } else if (ta.value !== ta.defaultValue) {
      pre.textContent = ta.value; // drop the highlighting rather than show stale code
    }
  }

  function autosize(ta) {
    ta.style.height = 'auto';
    ta.style.height = ta.scrollHeight + 4 + 'px';
  }

  function setUpCells() {
    document.querySelectorAll('.nb-cell').forEach((cell) => {
      const run = cell.querySelector('.nb-run');
      if (run) run.addEventListener('click', () => runThrough(cell));
      const edit = cell.querySelector('.nb-edit');
      if (edit) edit.addEventListener('click', () => toggleEdit(cell));
      const ta = cell.querySelector('textarea.nb-src');
      ta.addEventListener('input', () => autosize(ta));
      ta.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && e.shiftKey) { e.preventDefault(); runThrough(cell); }
        if (e.key === 'Tab' && !e.shiftKey) {
          e.preventDefault();
          ta.setRangeText('    ', ta.selectionStart, ta.selectionEnd, 'end');
        }
      });
    });
    document.querySelectorAll('[data-action="run-all"]').forEach((b) => b.addEventListener('click', runAll));
    document.querySelectorAll('[data-action="restart"]').forEach((b) => b.addEventListener('click', () => kernel.restart()));
  }

  // ------------------------------------------------------------ predict, then check

  function setUpPredictions() {
    document.querySelectorAll('.predict').forEach((card) => {
      const key = 'asl-predict:' + card.dataset.key;
      const ta = card.querySelector('textarea');
      const lock = card.querySelector('.predict-lock');
      const reveal = card.querySelector('.predict-reveal');
      const again = card.querySelector('.predict-again');
      const show = (locked) => {
        reveal.hidden = !locked;
        ta.readOnly = locked;
        lock.hidden = locked;
        card.classList.toggle('locked', locked);
        if (locked) renderMath(reveal);
      };
      const saved = localStorage.getItem(key);
      if (saved !== null) { ta.value = saved; show(true); }
      ta.addEventListener('input', () => { lock.disabled = !ta.value.trim(); });
      lock.disabled = !ta.value.trim();
      lock.addEventListener('click', () => {
        localStorage.setItem(key, ta.value);
        show(true);
      });
      again.addEventListener('click', () => {
        localStorage.removeItem(key);
        show(false);
        ta.focus();
      });
    });
  }

  function start() {
    renderMath(document.body);
    setUpCells();
    setUpPredictions();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
  window.addEventListener('load', () => renderMath(document.body));
})();
