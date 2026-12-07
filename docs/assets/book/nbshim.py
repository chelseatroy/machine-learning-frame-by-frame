"""Just enough of Jupyter for the course notebooks to run in the browser (Pyodide, in a Web Worker).

Provides stand-ins for IPython.display, IPython.core.interactiveshell and ipywidgets, captures stdout and
matplotlib figures, and runs a cell the way Jupyter does (displaying the value of the last expression).
Everything the page shows arrives as JSON messages posted to the main thread (book.js), each addressed to a
"sink": a cell's output area, or a widgets.Output area.
"""
import ast
import base64
import builtins
import html
import inspect
import io
import json
import os
import sys
import traceback
import types

os.environ.setdefault('MPLBACKEND', 'agg')

import js  # the worker's global scope

_ns = {'__name__': '__main__', '__builtins__': builtins}
_sink_stack = ['log']


def _post(msg):
    js.postMessage(json.dumps(msg))


def _sink():
    return _sink_stack[-1]


# ---------------------------------------------------------------- stdout / stderr

class _Stream(io.TextIOBase):
    def __init__(self, name):
        self.name = name
        self.buf = []
        self.size = 0

    def writable(self):
        return True

    def write(self, text):
        if text:
            self.buf.append(text)
            self.size += len(text)
            if self.size > 8000:
                self.flush()
        return len(text)

    def flush(self):
        if self.buf:
            text = ''.join(self.buf)
            self.buf, self.size = [], 0
            _post({'type': 'output', 'sink': _sink(), 'item': {'kind': 'stream', 'name': self.name, 'text': text}})


sys.stdout = _Stream('stdout')
sys.stderr = _Stream('stderr')


def _flush():
    sys.stdout.flush()
    sys.stderr.flush()


class _SinkContext:
    def __init__(self, sink):
        self.sink = sink

    def __enter__(self):
        _flush()
        _sink_stack.append(self.sink)

    def __exit__(self, *exc):
        _flush_figures()
        _flush()
        _sink_stack.pop()


# ---------------------------------------------------------------- display

def _emit(item):
    _flush()
    _post({'type': 'output', 'sink': _sink(), 'item': item})


def _figure_png(fig):
    buf = io.BytesIO()
    fig.savefig(buf, format='png', bbox_inches='tight')
    return base64.b64encode(buf.getvalue()).decode()


def _flush_figures():
    """Shows every open matplotlib figure and closes it, as the inline backend does at the end of a cell."""
    plt = sys.modules.get('matplotlib.pyplot')
    if plt is None:
        return
    for num in plt.get_fignums():
        fig = plt.figure(num)
        _emit({'kind': 'image', 'mime': 'image/png', 'data': _figure_png(fig)})
    plt.close('all')


def _patch_matplotlib():
    plt = sys.modules.get('matplotlib.pyplot')
    if plt is not None and getattr(plt.show, '__module__', '') != __name__:
        plt.show = lambda *args, **kwargs: _flush_figures()


def display(*objs, **kwargs):
    for obj in objs:
        _display_one(obj, raw=kwargs.get('raw', False))


def _display_one(obj, raw=False):
    if obj is None:
        return
    if isinstance(obj, Widget):
        obj._show()
        return
    if hasattr(obj, '_ipython_display_'):
        obj._ipython_display_()
        return
    mpl_figure = sys.modules.get('matplotlib.figure')
    if mpl_figure is not None and isinstance(obj, mpl_figure.Figure):
        _emit({'kind': 'image', 'mime': 'image/png', 'data': _figure_png(obj)})
        return
    for method, kind in (('_repr_html_', 'html'), ('_repr_markdown_', 'markdown'), ('_repr_latex_', 'latex')):
        fn = getattr(obj, method, None)
        if fn is not None and not isinstance(obj, type):
            try:
                value = fn()
            except Exception:
                value = None
            if value:
                _emit({'kind': kind, 'text': value if isinstance(value, str) else value[0]})
                return
    for method, mime in (('_repr_png_', 'image/png'), ('_repr_jpeg_', 'image/jpeg'), ('_repr_svg_', 'image/svg+xml')):
        fn = getattr(obj, method, None)
        if fn is not None and not isinstance(obj, type):
            value = fn()
            if value:
                if mime == 'image/svg+xml':
                    _emit({'kind': 'html', 'text': value})
                else:
                    data = value if isinstance(value, str) else base64.b64encode(value).decode()
                    _emit({'kind': 'image', 'mime': mime, 'data': data})
                return
    _emit({'kind': 'text', 'text': repr(obj)})


def clear_output(wait=False):
    _flush()
    _post({'type': 'clear', 'sink': _sink(), 'wait': bool(wait)})


class _Rich:
    def __init__(self, data=None, url=None, filename=None, **kwargs):
        self.data = data
        self.url = url
        self.filename = filename
        self.kwargs = kwargs


class HTML(_Rich):
    def _repr_html_(self):
        return self.data or ''


class Markdown(_Rich):
    def _repr_markdown_(self):
        return self.data or ''


class Latex(_Rich):
    def _repr_latex_(self):
        return self.data or ''


class Math(_Rich):
    def _repr_latex_(self):
        return '$$' + (self.data or '') + '$$'


class Pretty(_Rich):
    def __repr__(self):
        return str(self.data)


class Image(_Rich):
    def __init__(self, data=None, url=None, filename=None, format=None, width=None, height=None, **kwargs):
        super().__init__(data, url, filename)
        self.format = format
        self.width = width
        if isinstance(data, str) and not filename and os.path.exists(data):
            self.filename = data
            self.data = None

    def _ipython_display_(self):
        if self.url and not self.data:
            width = f' width="{self.width}"' if self.width else ''
            _emit({'kind': 'html', 'text': f'<img src="{html.escape(self.url)}"{width}>'})
            return
        data = self.data
        if data is None and self.filename:
            with open(self.filename, 'rb') as f:
                data = f.read()
        fmt = (self.format or (self.filename or '').rsplit('.', 1)[-1] or 'png').lower()
        mime = 'image/jpeg' if fmt in ('jpg', 'jpeg') else 'image/' + fmt
        _emit({'kind': 'image', 'mime': mime, 'data': base64.b64encode(data).decode()})


class _InteractiveShell:
    ast_node_interactivity = 'last_expr'

    def __bool__(self):
        # matplotlib (and others) check `if get_ipython():` to hook into a real IPython. Saying no keeps them out,
        # while notebook code that calls get_ipython().run_line_magic(...) still works.
        return False

    @classmethod
    def instance(cls):
        return cls

    def run_line_magic(self, *args, **kwargs):
        pass

    def run_cell_magic(self, *args, **kwargs):
        pass

    magic = run_line_magic


def get_ipython():
    return _InteractiveShell()


# ---------------------------------------------------------------- widgets

class _Change(dict):
    __getattr__ = dict.get


class Layout:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


class Style(Layout):
    pass


_next_id = [0]
_widgets = {}


class Widget:
    _kind = 'widget'
    _traits = ('description', 'disabled')
    _ready = False
    _echo = True  # False while applying a change that came from the page, so it isn't sent back

    def __init__(self, **kwargs):
        object.__setattr__(self, '_ready', False)
        _next_id[0] += 1
        self.model_id = f'w{_next_id[0]}'
        _widgets[self.model_id] = self
        self._observers = []
        self._click_handlers = []
        self._home = None
        self.layout = kwargs.pop('layout', None) or Layout()
        self.style = kwargs.pop('style', None) or Style()
        self.description = kwargs.pop('description', '')
        self.disabled = kwargs.pop('disabled', False)
        for key, value in kwargs.items():
            setattr(self, key, value)
        object.__setattr__(self, '_ready', True)

    def __setattr__(self, name, value):
        old = getattr(self, name, None)
        object.__setattr__(self, name, value)
        if not self._ready or name not in self._traits:
            return
        if self._home is not None and self._echo:
            _post({'type': 'widget_update', 'spec': self._spec()})
        if old is not value and old != value:
            self._notify(name, old, value)

    def _notify(self, name, old, new):
        change = _Change(name=name, old=old, new=new, owner=self, type='change')
        for handler, names in list(self._observers):
            if names is None or name in names:
                with _SinkContext(self._home or _sink()):
                    _call_reporting_errors(handler, change)

    def observe(self, handler, names=None, type='change'):
        if isinstance(names, str):
            names = [names]
        self._observers.append((handler, names))

    def unobserve(self, handler, names=None, type='change'):
        self._observers = [(h, n) for h, n in self._observers if h is not handler]

    def unobserve_all(self, name=None):
        self._observers = []

    def _spec(self):
        spec = {'id': self.model_id, 'kind': self._kind, 'description': str(self.description or ''),
                'disabled': bool(self.disabled)}
        width = getattr(self.layout, 'width', None)
        if width:
            spec['width'] = str(width)
        return spec

    def _adopt(self, sink):
        self._home = sink

    def _show(self):
        self._adopt(_sink())
        _emit({'kind': 'widget', 'spec': self._spec()})

    def _ipython_display_(self):
        self._show()

    def _from_frontend(self, value):
        self.value = value

    def _apply_from_frontend(self, value):
        object.__setattr__(self, '_echo', False)
        try:
            self._from_frontend(value)
        finally:
            object.__setattr__(self, '_echo', True)

    def close(self):
        pass


class _Value(Widget):
    _traits = Widget._traits + ('value',)


class _Number(_Value):
    _kind = 'slider'
    _traits = _Value._traits + ('min', 'max', 'step')
    _defaults = {'value': 0, 'min': 0, 'max': 100, 'step': 1}
    _cast = int

    def __init__(self, value=None, min=None, max=None, step=None, continuous_update=True, readout=True,
                 readout_format=None, orientation='horizontal', **kwargs):
        d = self._defaults
        kwargs.update(min=d['min'] if min is None else min, max=d['max'] if max is None else max,
                      step=d['step'] if step is None else step)
        kwargs['value'] = d['value'] if value is None else value
        kwargs['continuous_update'] = continuous_update
        kwargs['readout_format'] = readout_format
        super().__init__(**kwargs)

    def _spec(self):
        spec = super()._spec()
        spec.update(value=self.value, min=self.min, max=self.max, step=self.step,
                    integer=self._cast is int, continuous=bool(self.continuous_update),
                    format=self.readout_format)
        return spec

    def _from_frontend(self, value):
        self.value = self._cast(value)


class IntSlider(_Number):
    pass


class FloatSlider(_Number):
    _defaults = {'value': 0.0, 'min': 0.0, 'max': 10.0, 'step': 0.1}
    _cast = float


class FloatLogSlider(_Number):
    _traits = _Number._traits + ('base',)
    _defaults = {'value': 1.0, 'min': 0.0, 'max': 4.0, 'step': 0.1}
    _cast = float

    def __init__(self, value=None, base=10.0, **kwargs):
        object.__setattr__(self, 'base', base)
        super().__init__(value=value, **kwargs)

    def _spec(self):
        spec = super()._spec()
        spec.update(kind='logslider', base=self.base)
        return spec


class IntText(_Number):
    _kind = 'number'


class FloatText(FloatSlider):
    _kind = 'number'


BoundedIntText = IntText
BoundedFloatText = FloatText


def _option_pairs(options):
    if isinstance(options, dict):
        return [(str(k), v) for k, v in options.items()]
    pairs = []
    for opt in options:
        if isinstance(opt, (tuple, list)) and len(opt) == 2:
            pairs.append((str(opt[0]), opt[1]))
        else:
            pairs.append((str(opt), opt))
    return pairs


class Dropdown(_Value):
    _kind = 'dropdown'
    _traits = _Value._traits + ('options',)

    def __init__(self, options=(), value=None, label=None, index=None, **kwargs):
        pairs = _option_pairs(options)
        if value is None and pairs:
            if index is not None:
                value = pairs[index][1]
            elif label is not None:
                value = dict(pairs).get(label)
            else:
                value = pairs[0][1]
        super().__init__(options=options, value=value, **kwargs)

    @property
    def index(self):
        for i, (_, v) in enumerate(_option_pairs(self.options)):
            if v is self.value or v == self.value:
                return i
        return None

    @property
    def label(self):
        i = self.index
        return None if i is None else _option_pairs(self.options)[i][0]

    def _spec(self):
        spec = super()._spec()
        spec.update(labels=[label for label, _ in _option_pairs(self.options)], index=self.index)
        return spec

    def _from_frontend(self, index):
        self.value = _option_pairs(self.options)[int(index)][1]


RadioButtons = ToggleButtons = Select = SelectionSlider = Dropdown


class Checkbox(_Value):
    _kind = 'checkbox'

    def __init__(self, value=False, **kwargs):
        super().__init__(value=value, **kwargs)

    def _spec(self):
        spec = super()._spec()
        spec['value'] = bool(self.value)
        return spec


ToggleButton = Checkbox


class Text(_Value):
    _kind = 'text'
    _traits = _Value._traits + ('placeholder',)

    def __init__(self, value='', placeholder='', continuous_update=True, **kwargs):
        super().__init__(value=value, placeholder=placeholder, **kwargs)

    def _spec(self):
        spec = super()._spec()
        spec.update(value=str(self.value), placeholder=str(self.placeholder))
        return spec


class Textarea(Text):
    _kind = 'textarea'


class Label(_Value):
    _kind = 'label'

    def __init__(self, value='', **kwargs):
        super().__init__(value=value, **kwargs)

    def _spec(self):
        spec = super()._spec()
        spec['value'] = str(self.value)
        return spec


class HTML_(Label):  # exposed as widgets.HTML
    _kind = 'html'


class Button(Widget):
    _kind = 'button'
    _traits = Widget._traits + ('button_style', 'icon', 'tooltip')

    def __init__(self, description='', button_style='', icon='', tooltip='', **kwargs):
        super().__init__(description=description, button_style=button_style, icon=icon, tooltip=tooltip, **kwargs)

    def on_click(self, callback, remove=False):
        if remove:
            self._click_handlers = [c for c in self._click_handlers if c is not callback]
        else:
            self._click_handlers.append(callback)

    def _spec(self):
        spec = super()._spec()
        spec['style'] = self.button_style
        return spec

    def _from_frontend(self, value):
        for callback in list(self._click_handlers):
            with _SinkContext(self._home or _sink()):
                _call_reporting_errors(callback, self)


class Output(Widget):
    _kind = 'output'

    def __enter__(self):
        _flush()
        _sink_stack.append(self.model_id)
        return self

    def __exit__(self, etype, evalue, tb):
        if etype is not None and not issubclass(etype, KeyboardInterrupt):
            _report_error(etype, evalue, tb)
        _flush_figures()
        _flush()
        _sink_stack.pop()
        return etype is not None

    def clear_output(self, wait=False):
        with _SinkContext(self.model_id):
            clear_output(wait)

    def append_stdout(self, text):
        with _SinkContext(self.model_id):
            print(text, end='')

    def append_stderr(self, text):
        with _SinkContext(self.model_id):
            print(text, end='', file=sys.stderr)

    def append_display_data(self, obj):
        with _SinkContext(self.model_id):
            display(obj)

    def capture(self, clear_output=False, wait=False):
        def decorator(fn):
            def wrapper(*args, **kwargs):
                with self:
                    if clear_output:
                        globals()['clear_output'](wait)
                    return fn(*args, **kwargs)
            return wrapper
        return decorator


class Box(Widget):
    _kind = 'box'
    _traits = Widget._traits + ('children',)
    _direction = 'column'

    def __init__(self, children=(), **kwargs):
        super().__init__(children=tuple(children), **kwargs)

    def _adopt(self, sink):
        super()._adopt(sink)
        for child in self.children:
            child._adopt(sink)

    def _spec(self):
        spec = super()._spec()
        spec.update(direction=self._direction, children=[c._spec() for c in self.children])
        return spec


class VBox(Box):
    pass


class HBox(Box):
    _direction = 'row'


GridBox = AppLayout = Tab = Accordion = VBox


class fixed:
    def __init__(self, value):
        self.value = value


def _widget_from_abbrev(abbrev, default=inspect.Parameter.empty):
    has_default = default is not inspect.Parameter.empty
    if isinstance(abbrev, (Widget, fixed)):
        return abbrev
    if isinstance(abbrev, bool):
        return Checkbox(value=default if has_default else abbrev)
    if isinstance(abbrev, str):
        return Text(value=default if has_default else abbrev)
    if isinstance(abbrev, dict):
        return Dropdown(options=abbrev, **({'value': default} if has_default else {}))
    if isinstance(abbrev, (tuple, list)):
        if 2 <= len(abbrev) <= 3 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in abbrev):
            lo, hi = abbrev[0], abbrev[1]
            is_int = all(isinstance(x, int) for x in abbrev)
            step = abbrev[2] if len(abbrev) == 3 else (1 if is_int else (hi - lo) / 100)
            value = default if has_default else ((lo + hi) // 2 if is_int else (lo + hi) / 2)
            cls = IntSlider if is_int else FloatSlider
            return cls(value=value, min=lo, max=hi, step=step)
        return Dropdown(options=abbrev, **({'value': default} if has_default else {}))
    if isinstance(abbrev, int):
        lo, hi = (-abbrev, 3 * abbrev) if abbrev > 0 else (3 * abbrev, -abbrev) if abbrev < 0 else (0, 1)
        return IntSlider(value=abbrev, min=lo, max=hi)
    if isinstance(abbrev, float):
        lo, hi = (-abbrev, 3 * abbrev) if abbrev > 0 else (3 * abbrev, -abbrev) if abbrev < 0 else (0.0, 1.0)
        return FloatSlider(value=abbrev, min=lo, max=hi, step=(hi - lo) / 100)
    return fixed(abbrev)


class interactive(VBox):
    def __init__(self, __interact_f, __options=None, **kwargs):
        options = dict(__options or {})
        self.f = __interact_f
        self.result = None
        controls = {}
        try:
            params = inspect.signature(__interact_f).parameters
        except (TypeError, ValueError):
            params = {}
        for name, param in params.items():
            if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
                continue
            if name in kwargs:
                controls[name] = _widget_from_abbrev(kwargs[name], param.default)
            elif param.default is not param.empty:
                controls[name] = _widget_from_abbrev(param.default)
        for name, abbrev in kwargs.items():
            if name not in controls:
                controls[name] = _widget_from_abbrev(abbrev)
        self.kwargs_widgets = []
        children = []
        for name, w in controls.items():
            if isinstance(w, Widget):
                if not w.description:
                    object.__setattr__(w, 'description', name)
                w._param = name
                self.kwargs_widgets.append(w)
                children.append(w)
        self._fixed = {name: w.value for name, w in controls.items() if isinstance(w, fixed)}
        self.manual = options.get('manual', False)
        if self.manual:
            button = Button(description=options.get('manual_name', 'Run Interact'))
            button.on_click(lambda b: self.update())
            children.append(button)
        self.out = Output()
        children.append(self.out)
        super().__init__(children=children, layout=kwargs.pop('layout', None))
        if not self.manual:
            for w in self.kwargs_widgets:
                w.observe(lambda change: self.update(), names='value')

    @property
    def kwargs(self):
        values = {w._param: w.value for w in self.kwargs_widgets}
        values.update(self._fixed)
        return values

    def update(self, *args):
        with self.out:
            clear_output(wait=True)
            self.result = self.f(**self.kwargs)
            if self.result is not None:
                display(self.result)

    def _show(self):
        super()._show()
        if not self.manual:
            self.update()

    @classmethod
    def factory(cls):
        return cls


class _Interact:
    def __init__(self, options=None):
        self.opts = options or {}

    def __call__(self, __interact_f=None, **kwargs):
        if __interact_f is None:
            return lambda f: self(f, **kwargs)
        w = interactive(__interact_f, self.opts, **kwargs)
        display(w)
        try:
            __interact_f.widget = w
        except AttributeError:
            pass
        return __interact_f

    def options(self, **options):
        merged = dict(self.opts)
        merged.update(options)
        return _Interact(merged)


interact = _Interact()
interact_manual = _Interact({'manual': True})


def interactive_output(f, controls):
    out = Output()

    def update(*args):
        with out:
            clear_output(wait=True)
            f(**{k: w.value for k, w in controls.items()})

    for w in controls.values():
        w.observe(update, names='value')
    update()
    return out


def handle_widget_event(model_id, value):
    widget = _widgets.get(model_id)
    if widget is not None:
        with _SinkContext(widget._home or 'log'):
            _call_reporting_errors(widget._apply_from_frontend, value)


# ---------------------------------------------------------------- the fake modules

def _module(name, **attrs):
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod
    return mod


_display_attrs = dict(display=display, clear_output=clear_output, HTML=HTML, Markdown=Markdown, Latex=Latex,
                      Math=Math, Image=Image, Pretty=Pretty)
_ipy = _module('IPython', get_ipython=get_ipython, display=_module('IPython.display', **_display_attrs))
_core = _module('IPython.core')
_ipy.core = _core
_core.interactiveshell = _module('IPython.core.interactiveshell', InteractiveShell=_InteractiveShell)
_core.display = _module('IPython.core.display', **_display_attrs)

_widget_attrs = dict(
    Widget=Widget, DOMWidget=Widget, ValueWidget=_Value, Layout=Layout, IntSlider=IntSlider, FloatSlider=FloatSlider,
    FloatLogSlider=FloatLogSlider, IntText=IntText, FloatText=FloatText, BoundedIntText=BoundedIntText,
    BoundedFloatText=BoundedFloatText, Dropdown=Dropdown, RadioButtons=RadioButtons, ToggleButtons=ToggleButtons,
    Select=Select, SelectionSlider=SelectionSlider, Checkbox=Checkbox, ToggleButton=ToggleButton, Text=Text,
    Textarea=Textarea, Label=Label, HTML=HTML_, HTMLMath=HTML_, Button=Button, Output=Output, Box=Box, VBox=VBox,
    HBox=HBox, GridBox=GridBox, AppLayout=AppLayout, Tab=Tab, Accordion=Accordion, fixed=fixed,
    interact=interact, interactive=interactive, interact_manual=interact_manual,
    interactive_output=interactive_output, __version__='8.1.0')
_widgets_mod = _module('ipywidgets', widgets=None, **_widget_attrs)
_widgets_mod.widgets = _module('ipywidgets.widgets', **_widget_attrs)


# ---------------------------------------------------------------- running a cell

def _report_error(etype, evalue, tb):
    frames = [f for f in traceback.extract_tb(tb) if not f.filename.endswith('nbshim.py')]
    lines = []
    for f in frames[-6:]:
        where = 'this cell' if f.filename == '<cell>' else f.filename.rsplit('/', 2)[-2:] and '/'.join(f.filename.rsplit('/', 2)[-2:])
        lines.append(f'  {where}, line {f.lineno}' + (f': {f.line}' if f.line else ''))
    _emit({'kind': 'error', 'ename': etype.__name__, 'evalue': str(evalue), 'trace': '\n'.join(lines)})


def _call_reporting_errors(fn, *args):
    try:
        fn(*args)
    except Exception:
        _report_error(*sys.exc_info())


def strip_magics(code):
    out = []
    for line in code.split('\n'):
        stripped = line.lstrip()
        if stripped.startswith(('%', '!')):
            indent = line[:len(line) - len(stripped)]
            out.append(f'{indent}pass  # {stripped}')
        else:
            out.append(line)
    return '\n'.join(out)


def _forget_empty_namespaces():
    """Drops packages that were imported as empty namespace modules before their files were installed.

    help() walks site-packages, so a notebook that calls it before importing numpy ends up with an empty
    `numpy` namespace module in sys.modules, which shadows the real numpy once Pyodide installs it.
    """
    for name, mod in list(sys.modules.items()):
        if '.' in name or getattr(mod, '__file__', None) is not None:
            continue
        paths = list(getattr(mod, '__path__', None) or [])
        if paths and any(os.path.exists(os.path.join(p, '__init__.py')) for p in paths):
            for sub in [k for k in sys.modules if k == name or k.startswith(name + '.')]:
                del sys.modules[sub]


def run_cell(code, sink):
    """Runs one cell. Returns True if it finished without an error."""
    import importlib
    import linecache
    # Packages may have just been installed into site-packages. Without this, a finder that listed the folder
    # earlier (help() does) can import a package as an empty namespace module.
    importlib.invalidate_caches()
    _forget_empty_namespaces()
    _sink_stack.append(sink)
    ok = True
    try:
        code = strip_magics(code)
        linecache.cache['<cell>'] = (len(code), None, code.splitlines(True), '<cell>')
        tree = ast.parse(code, '<cell>')
        mode = _InteractiveShell.ast_node_interactivity
        body = tree.body
        quiet = code.rstrip().endswith(';')
        for i, node in enumerate(body):
            last = i == len(body) - 1
            show = isinstance(node, ast.Expr) and (mode == 'all' or (last and not quiet))
            if show:
                value = eval(compile(ast.Expression(node.value), '<cell>', 'eval'), _ns)
                if value is not None:
                    _ns['_'] = value
                    display(value)
            else:
                exec(compile(ast.Module([node], []), '<cell>', 'exec'), _ns)
            _patch_matplotlib()
        _flush_figures()
    except BaseException:
        ok = False
        _flush_figures()
        _report_error(*sys.exc_info())
    finally:
        _flush()
        _sink_stack.pop()
    return ok


def imported_modules(code):
    """Top-level names of the modules a cell imports, so the worker can install what's missing."""
    try:
        tree = ast.parse(strip_magics(code))
    except SyntaxError:
        return []
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name.split('.')[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module.split('.')[0])
    return sorted(names)


def missing_modules(code):
    import importlib.util
    missing = []
    for name in imported_modules(code):
        if name in sys.modules:  # includes the stand-ins above, which have no import spec
            continue
        try:
            found = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError):
            found = False
        if not found:
            missing.append(name)
    return missing


def skip_imports(code, modules):
    """The cell with every import of `modules` replaced by `pass`, for running a "runs locally only" cell for
    whatever else it sets up."""
    blocked = set(modules)
    try:
        tree = ast.parse(strip_magics(code))
    except SyntaxError:
        return 'pass'
    lines = strip_magics(code).split('\n')
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name.split('.')[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module.split('.')[0]]
        if names and set(names) & blocked:
            first, last = node.lineno - 1, node.end_lineno - 1
            indent = lines[first][:len(lines[first]) - len(lines[first].lstrip())]
            lines[first] = indent + 'pass'
            for i in range(first + 1, last + 1):
                lines[i] = ''
    return '\n'.join(lines)
