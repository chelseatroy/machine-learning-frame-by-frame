// Runs Python for a book page, in a Web Worker so the page stays responsive while code runs.
// Messages in:  {type:'init', files:[{path,url}], cwd}, {type:'run', id, code, sink, quiet}, {type:'widget_event', id, value}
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
  // numpy up front: almost every notebook needs it, and loading it before any cell runs means a cell that
  // calls help() first can't leave an empty 'numpy' module behind.
  await pyodide.loadPackage(['micropip', 'pyodide-http', 'numpy']);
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

async function ensurePackages(code, quiet) {
  // Magics like %matplotlib inline aren't Python, and would hide the cell's imports from Pyodide.
  const clean = shim.strip_magics(code);
  const wanted = shim.imported_modules(clean).toJs();
  const blocked = wanted.filter((m) => NOT_IN_BROWSER.includes(m));
  if (blocked.length && !quiet) {
    throw new Error(`${blocked.join(', ')} can't run in the browser. Run this notebook locally to try this cell.`);
  }
  // scikit-learn hands back pandas objects (e.g. as_frame=True) without the cell importing pandas.
  const extra = wanted.includes('sklearn') ? 'import pandas\n' : '';
  await pyodide.loadPackagesFromImports(extra + clean, { messageCallback: (m) => /Loading/.test(m) && status(m) });
  const missing = shim.missing_modules(clean).toJs();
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
      await ensurePackages(msg.code, msg.quiet);
      status('Running…');
      // A quiet run is a "runs locally only" cell run for its side effects (its numpy/pandas imports, its
      // variables) with the unavailable imports skipped. Its output is thrown away.
      const code = msg.quiet ? shim.skip_imports(msg.code, NOT_IN_BROWSER) : msg.code;
      ok = shim.run_cell(code, msg.sink);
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
