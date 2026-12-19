"""Carry resolved local font bytes into the shared spatial browser page."""
import base64
from collections import OrderedDict
from hashlib import sha256
from pathlib import Path
from threading import Lock
from moviestar.spatial_format import _css_parts
from moviestar.fonts import resolve_font, FontResolutionError

_GENERICS = {'serif','sans-serif','monospace','cursive','fantasy','system-ui',
             'ui-serif','ui-sans-serif','ui-monospace','ui-rounded','emoji','math','fangsong'}
_MAX_FONT_BYTES = 8 * 1024 * 1024
_MAX_CACHE_ENTRIES = 16
_MAX_CACHE_CHARS = 32 * 1024 * 1024
_FONT_URI_CACHE: OrderedDict[tuple[str, int, int, int, int, int], "_TaggedFontUri"] = OrderedDict()
_FONT_URI_CACHE_CHARS = 0
_FONT_URI_CACHE_LOCK = Lock()


class _TaggedFontUri(str):
    __slots__ = ('digest',)


def _font_data_uri(path: Path) -> _TaggedFontUri:
    global _FONT_URI_CACHE_CHARS
    resolved = path.resolve()
    st = resolved.stat()
    if st.st_size > _MAX_FONT_BYTES:
        raise ValueError('Spatial font exceeds 8 MiB')
    stamp = (str(resolved), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
    with _FONT_URI_CACHE_LOCK:
        cached = _FONT_URI_CACHE.get(stamp)
        if cached is not None:
            _FONT_URI_CACHE.move_to_end(stamp)
            return cached
        data = resolved.read_bytes()
        if len(data) > _MAX_FONT_BYTES:
            raise ValueError('Spatial font exceeds 8 MiB')
        raw_uri = 'data:font/ttf;base64,' + base64.b64encode(data).decode('ascii')
        tagged = _TaggedFontUri(raw_uri)
        tagged.digest = sha256(raw_uri.encode('ascii')).hexdigest()
        # Drop stale stamps for this path before inserting the updated stamp.
        for old_key in [key for key in _FONT_URI_CACHE if key[0] == stamp[0]]:
            _FONT_URI_CACHE_CHARS -= len(_FONT_URI_CACHE.pop(old_key))
        if _MAX_CACHE_ENTRIES > 0 and len(tagged) <= _MAX_CACHE_CHARS:
            while _FONT_URI_CACHE and (
                len(_FONT_URI_CACHE) >= _MAX_CACHE_ENTRIES
                or _FONT_URI_CACHE_CHARS + len(tagged) > _MAX_CACHE_CHARS
            ):
                _, evicted = _FONT_URI_CACHE.popitem(last=False)
                _FONT_URI_CACHE_CHARS -= len(evicted)
            _FONT_URI_CACHE[stamp] = tagged
            _FONT_URI_CACHE_CHARS += len(tagged)
        return tagged


def font_input_paths(root, *documents):
    """Watch font resolution inputs as well as the currently selected files.

    The registry/directories stay watched when a named face is unavailable,
    so adding or remapping that face can recover an already open preview.
    Watch both weights: inherited/responsive styling can select either face.
    File stamps include ctime, detecting byte replacement even with preserved
    size and mtime, without hashing font files on each idle watcher poll.
    """
    from moviestar.fonts import project_font_dir, user_font_dir
    from moviestar.project import get_project_dir

    families=set()
    def collect(value):
        if isinstance(value,dict):
            for key,item in value.items():
                if key in {'font_family','font-family'} and isinstance(item,str):
                    for name in _css_parts(item,','):
                        name=name.strip().strip('"\'')
                        if name.lower() not in _GENERICS | {'inherit','initial','unset','revert','revert-layer'}:
                            families.add(name)
                else:collect(item)
        elif isinstance(value,list):
            for item in value:collect(item)
    for document in documents:collect(document)
    if not families:return set()
    project_dir=get_project_dir(Path(root))
    paths=set()
    for directory in (project_font_dir(project_dir),user_font_dir()):
        if directory is not None:
            paths.update((directory,directory/'fonts.json'))
    for family in sorted(families):
        for weight in ('normal','bold'):
            try:
                paths.add(Path(resolve_font(family,weight,project_dir=project_dir)['path']))
            except FontResolutionError:
                # Keep registry watches; rendering will report the missing face.
                pass
    return paths


def font_faces(prepared, project_root=None, *, on_font=None):
    faces={}
    project_dir=Path(project_root)/'moviestar' if project_root is not None else None
    def cascade(own,inherited):
        style={**inherited,**own}
        for key,default in [('font-family','serif'),('font-weight','400')]:
            if style.get(key) in {'inherit','unset'}:style[key]=inherited.get(key,default)
            if style.get(key) in {'initial','revert','revert-layer'}:style[key]=default
        weight=style.get('font-weight','400')
        if weight in {'bolder','lighter'}:
            parent=inherited.get('font-weight','400')
            parent=float({'normal':400,'bold':700}.get(parent,parent))
            style['font-weight']=str((400 if parent<350 else 700 if parent<550 else 900) if weight=='bolder'
                else (100 if parent<550 else 400 if parent<750 else 700))
        return style
    def visit(nodes, inherited):
        for node in nodes:
            style=cascade(node['style'],inherited)
            if node['kind'] in {'text','caption'}:
                family=style.get('font-family','serif')
                weight=style.get('font-weight','400')
                # Named families must resolve, rather than quietly falling back.
                for name in _css_parts(family, ','):
                    name=name.strip().strip('"\'')
                    if name.lower() in _GENERICS | {'initial','unset','revert','revert-layer'}:continue
                    key=(name,weight)
                    if key not in faces:
                        try:
                            font=resolve_font(name,weight,project_dir=project_dir)
                        except FontResolutionError as exc:
                            raise ValueError(str(exc)) from exc
                        path = Path(font['path'])
                        if on_font is not None:
                            on_font(path)
                        faces[key]={'family':name,'weight':weight,
                            'url':_font_data_uri(path)}
            visit(node['children'],style)
    visit(prepared['nodes'],cascade(prepared['root_style'],{}))
    if sum(len(face['url']) for face in faces.values())>12*1024*1024:
        raise ValueError('Spatial font payload exceeds 12 MiB')
    return list(faces.values())
