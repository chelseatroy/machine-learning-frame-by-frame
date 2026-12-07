// Runs Python for a book page, in a Web Worker so the page stays responsive while code runs.
// Messages in:  {type:'init', files:[{path,url}], cwd}, {type:'run', id, code, sink}, {type:'widget_event', id, value}
// Messages out: {type:'status', text}, {type:'ready'}, {type:'done', id, ok}, {type:'event_done', id}, and the
//               JSON strings nbshim.py posts (outputs, clears, widget updates).
const PYODIDE = 'https://cdn.jsdelivr.net/pyodide/v0.29.0/full/';
importScripts(PYODIDE + 'pyodide.js');

// Pure-Python packages that aren't in the Pyodide distribution but install from PyPI.
const FROM_PYPI = { seaborn: 'seaborn' };
// Packages that need native code Pyodide doesn't have. Cells that import these only run locally.
const NOT_IN_BROWSER = ['tensorflow', 'keras', 'torch', 'surprise', 'lifelines', 'sentence_transformers'];

let pyodide = null;
let shim = null;
const queue = [];
let busy = false;

const status = (text) => postMessage({ type: 'status', text });

async function boot(files, cwd) {
  status('Loading Python…');
  pyodide = await loadPyodide({ indexURL: PYODIDE });
  status('Loading Python packages…');
  await pyodide.loadPackage(['micropip', 'pyodide-http']);
  pyodide.runPython('import pyodide_http; pyodide_http.patch_all()');
  const shimUrl = new URL('nbshim.py', self.location.href);
  pyodide.FS.writeFile('/home/pyodide/nbshim.py', await (await fetch(shimUrl)).text());
  for (const f of files || []) {
    const bytes = new Uint8Array(await (await fetch(f.url)).arrayBuffer());
    const full = '/home/pyodide/' + f.path;
    pyodide.FS.mkdirTree(full.slice(0, full.lastIndexOf('/')));
    pyodide.FS.writeFile(full, bytes);
  }
  // Run each notebook from its own folder, as Jupyter would, so relative paths like 'birds.csv' work.
  const dir = '/home/pyodide/' + (cwd || '');
  pyodide.FS.mkdirTree(dir);
  pyodide.runPython(`import os, sys; os.chdir(${JSON.stringify(dir)}); sys.path.insert(0, '/home/pyodide')`);
  shim = pyodide.pyimport('nbshim');
  postMessage({ type: 'ready' });
}

async function ensurePackages(code) {
  const wanted = shim.imported_modules(code).toJs();
  const blocked = wanted.filter((m) => NOT_IN_BROWSER.includes(m));
  if (blocked.length) {
    throw new Error(`${blocked.join(', ')} can't run in the browser. Run this notebook locally to try this cell.`);
  }
  await pyodide.loadPackagesFromImports(code, { messageCallback: (m) => /Loading/.test(m) && status(m) });
  const missing = shim.missing_modules(code).toJs();
  if (missing.length) {
    const micropip = pyodide.pyimport('micropip');
    for (const m of missing) {
      if (!FROM_PYPI[m]) continue;
      status(`Installing ${m}…`);
      await micropip.install(FROM_PYPI[m]);
    }
  }
}

async function handle(msg) {
  if (msg.type === 'init') {
    await boot(msg.files, msg.cwd);
  } else if (msg.type === 'run') {
    let ok = false;
    try {
      await ensurePackages(msg.code);
      status('Running…');
      ok = shim.run_cell(msg.code, msg.sink);
    } catch (err) {
      postMessage(JSON.stringify({
        type: 'output', sink: msg.sink,
        item: { kind: 'error', ename: err.type || 'Unavailable', evalue: String(err.message || err), trace: '' },
      }));
    }
    postMessage({ type: 'done', id: msg.id, ok });
  } else if (msg.type === 'widget_event') {
    shim.handle_widget_event(msg.id, msg.value);
    postMessage({ type: 'event_done', id: msg.id });
  }
}

async function drain() {
  if (busy) return;
  busy = true;
  while (queue.length) {
    const msg = queue.shift();
    try {
      await handle(msg);
    } catch (err) {
      status('Python failed to start: ' + (err.message || err));
      postMessage({ type: 'failed', error: String(err.message || err) });
    }
  }
  busy = false;
  status('Ready');
}

onmessage = (e) => {
  queue.push(e.data);
  drain();
};
