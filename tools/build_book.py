"""Builds the book's pages into docs/ from the notebooks in chapters/, the walkthroughs in walkthroughs/, and book.yml.

book.yml says what goes in each chapter and in what order, the connecting text, and the "predict, then check"
cards. The notebooks stay the source of truth: each one becomes a page showing its text, code and saved outputs,
and every code cell can be run (and edited) in the browser through Pyodide. Walkthroughs become pages that frame
the demo with the chapter's text.

Everything this writes into docs/ is generated and gitignored: index.html, pygments.css, the chapter folders
(01-probability/ ...), data/ and walkthroughs/. The Pages workflow runs this before Jekyll. To preview locally,
run tools/serve.sh, or:

    pip install -r tools/book-requirements.txt
    python3 tools/build_book.py

`--check` only validates book.yml (files exist, every prediction finds the cell it's anchored to).
"""
import base64
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys

import yaml
from markdown_it import MarkdownIt
from mdit_py_plugins.anchors import anchors_plugin
from mdit_py_plugins.dollarmath import dollarmath_plugin
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import PythonLexer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = os.path.join(REPO, 'docs')
BOOK_YML = os.path.join(REPO, 'book.yml')
TITLE = 'Machine Learning, Frame by Frame'
SOURCE = 'https://github.com/chelseatroy/machine-learning-frame-by-frame/blob/main/'


def generated():
    """The paths under docs/ that this script writes (and clears before writing)."""
    paths = [os.path.join(DOCS, name) for name in ('index.html', 'pygments.css', 'data', 'walkthroughs')]
    paths += [os.path.join(DOCS, d) for d in os.listdir(DOCS) if re.match(r'\d\d-', d)]
    return paths


def clear_generated():
    for path in generated():
        if os.path.isdir(path):
            shutil.rmtree(path)
        elif os.path.exists(path):
            os.remove(path)

# Imports that can't run in Pyodide. Cells that use them keep their saved output and say to run locally.
# Keep in step with NOT_IN_BROWSER in docs/assets/book/worker.js.
NOT_IN_BROWSER = {'tensorflow', 'keras', 'torch', 'surprise', 'lifelines', 'sentence_transformers'}

# Dataset downloads whose servers don't allow requests from a web page, so they fail in the browser.
BLOCKED_DOWNLOADS = {'fetch_california_housing', 'fetch_20newsgroups'}

ANSI = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')
KATEX = 'https://cdn.jsdelivr.net/npm/katex@0.16.22/dist/'


def baseurl():
    with open(os.path.join(DOCS, '_config.yml')) as f:
        return (yaml.safe_load(f).get('baseurl') or '').rstrip('/')


BASE = baseurl()


def url(path):
    return BASE + '/' + path.lstrip('/')


def tracked(pattern):
    out = subprocess.run(['git', 'ls-files', '-z', pattern], cwd=REPO, capture_output=True, check=True).stdout
    return {p.decode() for p in out.split(b'\0') if p}


def slugify(text):
    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')


def esc(text):
    return html.escape(text, quote=True)


# ---------------------------------------------------------------- markdown

def _md():
    md = MarkdownIt('commonmark', {'html': True, 'typographer': False}).enable(['table', 'strikethrough'])
    md.use(dollarmath_plugin, allow_space=True, double_inline=True)
    md.use(anchors_plugin, min_level=1, max_level=4, permalink=False)
    return md


MD = _md()


def markdown(text):
    return MD.render(text)


def inline_markdown(text):
    return MD.renderInline(text)


# ---------------------------------------------------------------- notebooks

def source(cell):
    s = cell.get('source', '')
    return ''.join(s) if isinstance(s, list) else s


def notebook_title(nb, path):
    for cell in nb['cells']:
        if cell['cell_type'] == 'markdown' and source(cell).strip():
            first = source(cell).strip().splitlines()[0]
            m = re.match(r'#+\s*(.+)', first)
            if m:
                return re.sub(r'^Week \d+:\s*', '', m.group(1)).strip(), cell
            break
    stem = os.path.splitext(os.path.basename(path))[0].lstrip('_')
    return re.sub(r'^\d+_', '', stem).replace('_', ' ').capitalize(), None


def imports(code):
    names = set()
    for m in re.finditer(r'^\s*(?:from\s+([\w.]+)\s+import|import\s+([\w., ]+))', code, re.M):
        if m.group(1):
            names.add(m.group(1).split('.')[0])
        else:
            names.update(part.strip().split('.')[0].split(' ')[0] for part in m.group(2).split(','))
    return names


class Page:
    """One page of the book."""

    def __init__(self, chapter, slug, title, kind):
        self.chapter = chapter
        self.slug = slug
        self.title = title
        self.kind = kind
        self.path = f'{chapter.slug}/' + ('' if slug == 'index' else f'{slug}/')
        self.body = ''
        self.extra_head = ''

    @property
    def url(self):
        return url(self.path)


class Chapter:
    def __init__(self, spec):
        self.spec = spec
        self.number = spec['number']
        self.title = spec['title']
        self.slug = f'{self.number:02d}-{spec["slug"]}'
        self.pages = []


def prediction_html(pred, key):
    return (
        f'<aside class="predict" data-key="{esc(key)}">'
        '<p class="predict-label">Predict, then check</p>'
        f'<div class="predict-q">{markdown(pred["prompt"])}</div>'
        '<textarea rows="3" placeholder="Write down your prediction before you read on."></textarea>'
        '<button type="button" class="predict-lock">Lock in my prediction</button>'
        '<div class="predict-reveal" hidden><p class="predict-label">Now check</p>'
        f'{markdown(pred["check"])}'
        '<button type="button" class="predict-again">Change my prediction</button></div>'
        '</aside>'
    )


def predictions_for(predictions, page_key, where=None):
    """The cards anchored at `where` (None: the ones with no anchor)."""
    out = []
    for i, pred in enumerate(predictions or []):
        if pred.get('before') == where:
            out.append(prediction_html(pred, f'{page_key}/{i}'))
    return ''.join(out)


class NotebookRenderer:
    def __init__(self, path, page):
        self.path = path
        self.dir = os.path.dirname(path)
        self.page = page
        self.out_dir = os.path.join(DOCS, page.path)
        self.images = 0
        self.formatter = HtmlFormatter(nowrap=True)

    def asset(self, data, ext):
        self.images += 1
        name = f'out-{self.images}.{ext}'
        os.makedirs(self.out_dir, exist_ok=True)
        with open(os.path.join(self.out_dir, name), 'wb') as f:
            f.write(data)
        return name

    def markdown_cell(self, cell, text):
        attachments = cell.get('attachments') or {}

        def attach(m):
            name = m.group(1)
            for mime, data in (attachments.get(name) or {}).items():
                return f'data:{mime};base64,{data}'
            return m.group(0)

        text = re.sub(r'attachment:([^)\s"\']+)', attach, text)

        def relink(m):
            src = m.group(2)
            if re.match(r'(https?:|data:|/|#)', src):
                return m.group(0)
            full = os.path.normpath(os.path.join(REPO, self.dir, src))
            if not os.path.isfile(full):
                return m.group(0)
            ext = os.path.splitext(full)[1].lstrip('.') or 'png'
            with open(full, 'rb') as f:
                return m.group(1) + self.asset(f.read(), ext) + m.group(3)

        text = re.sub(r'(!\[[^\]]*\]\()([^)\s]+)(\))', relink, text)
        text = re.sub(r'(<img[^>]*src=")([^"]+)(")', relink, text)
        return f'<div class="nb-md">{markdown(text)}</div>'

    def output(self, out):
        kind = out.get('output_type')
        if kind == 'stream':
            name = out.get('name', 'stdout')
            cls = ' stderr' if name == 'stderr' else ''
            return f'<pre class="out-stream{cls}" data-name="{name}">{esc(ANSI.sub("", source({"source": out.get("text", "")})))}</pre>'
        if kind == 'error':
            trace = ANSI.sub('', '\n'.join(out.get('traceback', [])))
            return (f'<div class="out-error"><strong>{esc(out.get("ename", "Error"))}</strong>'
                    f'<span>: {esc(out.get("evalue", ""))}</span><pre>{esc(trace)}</pre></div>')
        data = out.get('data', {})
        if 'application/vnd.jupyter.widget-view+json' in data:
            return ('<div class="out-widget-placeholder">This cell makes interactive controls. '
                    '<strong>Run it</strong> to use them here.</div>')
        if 'image/png' in data:
            name = self.asset(base64.b64decode(source({'source': data['image/png']})), 'png')
            return f'<img class="out-image" src="{name}" alt="Plot output" loading="lazy">'
        if 'image/jpeg' in data:
            name = self.asset(base64.b64decode(source({'source': data['image/jpeg']})), 'jpg')
            return f'<img class="out-image" src="{name}" alt="Image output" loading="lazy">'
        if 'image/svg+xml' in data:
            return f'<div class="out-html">{source({"source": data["image/svg+xml"]})}</div>'
        if 'text/html' in data:
            return f'<div class="out-html">{source({"source": data["text/html"]})}</div>'
        if 'text/latex' in data:
            tex = source({'source': data['text/latex']}).strip()
            tex = re.sub(r'^\$\$?|\$\$?$', '', tex)
            return f'<div class="math block">{esc(tex)}</div>'
        if 'text/markdown' in data:
            return f'<div class="out-markdown">{markdown(source({"source": data["text/markdown"]}))}</div>'
        if 'text/plain' in data:
            return f'<pre class="out-text">{esc(ANSI.sub("", source({"source": data["text/plain"]})))}</pre>'
        return ''

    def code_cell(self, cell, n, code):
        blocked = sorted(imports(code) & NOT_IN_BROWSER)
        downloads = sorted(f for f in BLOCKED_DOWNLOADS if re.search(rf'\b{f}\(', code))
        outputs = ''.join(self.output(o) for o in cell.get('outputs', []))
        attrs = f' data-local-only="{esc(", ".join(blocked + downloads))}"' if blocked or downloads else ''
        if blocked:
            tools = f'<span class="nb-local">Runs locally only (needs {esc(", ".join(blocked))})</span>'
        elif downloads:
            tools = ('<span class="nb-local">Runs locally only (downloads a dataset the browser isn\'t allowed '
                     'to fetch)</span>')
        else:
            tools = ('<button type="button" class="nb-run" title="Run this cell, and any earlier cells that '
                     'haven\'t run yet">▶ Run</button>'
                     '<button type="button" class="nb-edit">Edit</button><span class="nb-state"></span>')
        return (
            f'<section class="nb-cell" id="cell-{n}"{attrs}>'
            f'<div class="nb-tools">{tools}</div>'
            f'<pre class="nb-code highlight"><code>{highlight(code, PythonLexer(), self.formatter)}</code></pre>'
            f'<textarea class="nb-src" hidden spellcheck="false" aria-label="Code for cell {n}">{esc(code)}</textarea>'
            f'<div class="nb-output" id="out-{n}"{" data-saved" if outputs else ""}>{outputs}</div>'
            '</section>'
        )

    def data_files(self, code_cells):
        """Local files the notebook reads (e.g. read_csv('birds.csv')), to copy into the browser's filesystem."""
        files = []
        for literal in sorted(set(re.findall(r"""['"]([\w./-]+\.\w{2,5})['"]""", '\n'.join(code_cells)))):
            full = os.path.normpath(os.path.join(REPO, self.dir, literal))
            if not full.startswith(REPO + os.sep) or not os.path.isfile(full) or full.endswith('.ipynb'):
                continue
            rel = os.path.relpath(full, REPO)
            dest = os.path.join(DOCS, 'data', rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copy2(full, dest)
            files.append({'path': rel, 'url': url(f'data/{rel}')})
        return files

    def render(self, predictions, page_key):
        with open(os.path.join(REPO, self.path)) as f:
            nb = json.load(f)
        title, title_cell = notebook_title(nb, self.path)
        parts = []
        anchors = {i: pred['before'] for i, pred in enumerate(predictions or []) if pred.get('before')}
        placed = set()
        code_sources = []
        n = 0
        local_only = set()
        for cell in nb['cells']:
            text = source(cell)
            if not text.strip():
                continue
            for i, needle in anchors.items():
                if i not in placed and needle in text:
                    placed.add(i)
                    parts.append(prediction_html(predictions[i], f'{page_key}/{i}'))
            if cell['cell_type'] == 'markdown':
                if cell is title_cell:
                    text = '\n'.join(text.strip().splitlines()[1:])
                    if not text.strip():
                        continue
                parts.append(self.markdown_cell(cell, text))
            elif cell['cell_type'] == 'code':
                n += 1
                code_sources.append(text)
                local_only |= imports(text) & NOT_IN_BROWSER
                parts.append(self.code_cell(cell, n, text))
        missing = [anchors[i] for i in anchors if i not in placed]
        if missing:
            raise SystemExit(f'{self.path}: no cell contains the prediction anchor(s) {missing}')
        files = self.data_files(code_sources)
        cwd = self.dir
        note = ''
        if local_only:
            note = (f'<p class="nb-note">Cells that use {esc(", ".join(sorted(local_only)))} can\'t run in the '
                    'browser. They show the output from when the notebook was last run, and the cells after them '
                    'may need those results. To run everything, open the notebook locally.</p>')
        toolbar = (
            '<div class="nb-toolbar">'
            '<button type="button" data-action="run-all">▶ Run all</button>'
            '<button type="button" data-action="restart">Restart Python</button>'
            '<span class="nb-status" data-kernel-status>Outputs below are from the last time this notebook ran. '
            'Press ▶ Run on any cell to run it yourself.</span>'
            '</div>'
        )
        source_link = (f'<p class="nb-source">From <a href="{SOURCE}{esc(self.path)}">'
                       f'<code>{esc(self.path)}</code></a></p>')
        body = (f'{source_link}{note}{predictions_for(predictions, page_key)}{toolbar}'
                f'<script type="application/json" id="nb-files">{json.dumps({"files": files, "cwd": cwd})}</script>'
                + ''.join(parts))
        return title, body


# ---------------------------------------------------------------- pages

def toc_html(chapters, current):
    items = []
    for ch in chapters:
        open_ = ' open' if ch is current.chapter else ''
        links = []
        for p in ch.pages:
            label = 'Introduction' if p.slug == 'index' else p.title
            cur = ' aria-current="page"' if p is current else ''
            tag = ' <span class="tag">optional</span>' if p.optional else ''
            links.append(f'<li class="toc-{p.kind}"><a href="{p.url}"{cur}>{esc(label)}</a>{tag}</li>')
        items.append(f'<details{open_}><summary><span class="toc-num">{ch.number}</span> {esc(ch.title)}</summary>'
                     f'<ol>{"".join(links)}</ol></details>')
    return (f'<nav class="book-toc" aria-label="Book contents"><a class="toc-home" href="{url("")}">'
            f'Contents</a>{"".join(items)}</nav>')


def pager_html(prev, nxt):
    def link(p, cls, arrow):
        if p is None:
            return '<span></span>'
        label = p.chapter.title if p.slug == 'index' else p.title
        return (f'<a class="{cls}" href="{p.url}"><span>{arrow}</span>{esc(label)}</a>')
    return f'<nav class="book-pager" aria-label="Pages">{link(prev, "prev", "Previous")}{link(nxt, "next", "Next")}</nav>'


def head_assets():
    return (f'<link rel="stylesheet" href="{KATEX}katex.min.css">'
            f'<script defer src="{KATEX}katex.min.js"></script>'
            f'<link rel="stylesheet" href="{url("pygments.css")}">')


def write_page(path, title, body, chapters=None, page=None, prev=None, nxt=None):
    dest = os.path.join(DOCS, path, 'index.html') if path in ('', '/') or path.endswith('/') else os.path.join(DOCS, path)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    toc = toc_html(chapters, page) if page else ''
    pager = pager_html(prev, nxt) if page else ''
    content = (f'<div class="book{" with-toc" if toc else ""}">{toc}<article class="book-page">{body}{pager}'
               '</article></div>')
    with open(dest, 'w') as f:
        f.write('---\n' + yaml.safe_dump({'title': title, 'book': True}, sort_keys=False) + '---\n')
        f.write('{% raw %}' + head_assets() + content + '{% endraw %}\n')


def page_header(eyebrow, title, lede=''):
    lede = f'<p class="lede">{lede}</p>' if lede else ''
    return f'<header class="page-head"><p class="eyebrow">{eyebrow}</p><h1>{esc(title)}</h1>{lede}</header>'


def build(check=False):
    with open(BOOK_YML) as f:
        spec = yaml.safe_load(f)
    notebooks = tracked('chapters/**.ipynb') | tracked('chapters/*.ipynb')
    demos = tracked('walkthroughs/**.html') | tracked('walkthroughs/*.html')
    problems = []
    for ch in spec['chapters']:
        for sec in ch.get('sections', []):
            if 'notebook' in sec and sec['notebook'] not in notebooks:
                problems.append(f'chapter {ch["number"]}: notebook {sec["notebook"]} is not in the repo')
            if 'exhibit' in sec and sec['exhibit'] not in demos:
                problems.append(f'chapter {ch["number"]}: exhibit {sec["exhibit"]} is not in the repo')
    if problems:
        raise SystemExit('\n'.join(problems))

    clear_generated()
    for path in demos:
        dest = os.path.join(DOCS, path)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copy2(os.path.join(REPO, path), dest)
    with open(os.path.join(DOCS, 'pygments.css'), 'w') as f:
        light = HtmlFormatter(style='friendly').get_style_defs('.highlight')
        dark = HtmlFormatter(style='github-dark').get_style_defs('.highlight')
        f.write(light + '\n@media (prefers-color-scheme: dark) {\n' + dark + '\n}\n')

    chapters = [Chapter(c) for c in spec['chapters']]
    # First pass: decide the pages, so every page can show the full contents and its neighbours.
    for ch in chapters:
        intro = Page(ch, 'index', ch.title, 'intro')
        intro.optional = False
        ch.pages.append(intro)
        for sec in ch.spec.get('sections', []):
            if 'notebook' in sec:
                stem = os.path.splitext(os.path.basename(sec['notebook']))[0].lstrip('_')
                slug = slugify(re.sub(r'^\d+_', '', stem))
                with open(os.path.join(REPO, sec['notebook'])) as f:
                    title, _ = notebook_title(json.load(f), sec['notebook'])
                page = Page(ch, slug, sec.get('title', title), 'notebook')
            elif 'exhibit' in sec:
                page = Page(ch, sec.get('slug') or slugify(sec['title']), sec['title'], 'exhibit')
            else:
                page = Page(ch, sec['reading'], sec['title'], 'reading')
            page.spec = sec
            page.optional = bool(sec.get('optional'))
            ch.pages.append(page)
    order = [p for ch in chapters for p in ch.pages]

    for i, page in enumerate(order):
        prev = order[i - 1] if i else None
        nxt = order[i + 1] if i + 1 < len(order) else None
        ch = page.chapter
        key = page.path
        if page.kind == 'intro':
            listing = ''.join(
                f'<li><a href="{p.url}">{esc(p.title)}</a>{" <span class=tag>optional</span>" if p.optional else ""} <span class="kind">{ {"notebook": "Notebook", "exhibit": "Interactive walkthrough", "reading": "Reading"}[p.kind] }</span>'
                + (f'<span class="blurb">{inline_markdown(p.spec["blurb"])}</span>' if p.spec.get('blurb') else '')
                + '</li>' for p in ch.pages[1:])
            body = (page_header(f'Chapter {ch.number}', ch.title, inline_markdown(ch.spec.get('blurb', '')))
                    + f'<div class="prose">{markdown(ch.spec.get("intro", ""))}</div>'
                    + predictions_for(ch.spec.get('predictions'), key)
                    + (f'<h2>In this chapter</h2><ol class="chapter-list">{listing}</ol>' if listing else ''))
            if ch.spec.get('optional'):
                body += f'<div class="prose optional">{markdown(ch.spec["optional"])}</div>'
        elif page.kind == 'notebook':
            renderer = NotebookRenderer(page.spec['notebook'], page)
            _, nb_body = renderer.render(page.spec.get('predictions'), key)
            intro = f'<div class="prose section-intro">{markdown(page.spec["intro"])}</div>' if page.spec.get('intro') else ''
            body = page_header(f'Chapter {ch.number} · Notebook', page.title) + intro + nb_body
        elif page.kind == 'exhibit':
            src = url(page.spec['exhibit'])
            body = (page_header(f'Chapter {ch.number} · Interactive walkthrough', page.title)
                    + f'<div class="prose section-intro">{markdown(page.spec.get("intro", ""))}</div>'
                    + predictions_for(page.spec.get('predictions'), key)
                    + f'<div class="exhibit"><p class="exhibit-bar"><a href="{src}" target="_blank" rel="noopener">'
                      'Open full screen ↗</a></p>'
                    + f'<iframe src="{src}" title="{esc(page.title)}" loading="lazy"></iframe></div>'
                    + (f'<div class="prose section-outro">{markdown(page.spec["outro"])}</div>' if page.spec.get('outro') else ''))
        else:
            body = (page_header(f'Chapter {ch.number} · Reading', page.title)
                    + f'<div class="prose section-intro">{markdown(page.spec.get("intro", ""))}</div>'
                    + predictions_for(page.spec.get('predictions'), key)
                    + (f'<p class="reading-link"><a href="{esc(page.spec["url"])}" target="_blank" rel="noopener">'
                       f'{esc(page.spec.get("link_text", "Open the reading"))} ↗</a></p>' if page.spec.get('url') else '')
                    + (f'<div class="prose section-outro">{markdown(page.spec["outro"])}</div>' if page.spec.get('outro') else ''))
        if check:
            continue
        write_page(page.path, page.title, body, chapters, page, prev, nxt)

    if check:
        print(f'book.yml is consistent: {len(chapters)} chapters, {len(order)} pages.')
        clear_generated()
        return

    cards = ''.join(
        f'<li><a href="{ch.pages[0].url}"><span class="toc-num">{ch.number}</span>{esc(ch.title)}</a>'
        f'<span class="blurb">{inline_markdown(ch.spec.get("blurb", ""))}</span></li>' for ch in chapters)
    home = (page_header('A Frame by Frame book', TITLE)
            + f'<div class="prose">{markdown(spec.get("intro", ""))}</div>'
            + f'<ol class="book-chapters">{cards}</ol>'
            + (f'<section class="prose book-license" id="license"><h2>License</h2>{markdown(spec["license"])}</section>'
               if spec.get('license') else ''))
    write_page('', 'Contents', home)
    print(f'Built the book: {len(chapters)} chapters, {len(order)} pages, in docs/')


if __name__ == '__main__':
    build(check='--check' in sys.argv)
