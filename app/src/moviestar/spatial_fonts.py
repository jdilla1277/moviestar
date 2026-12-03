"""Carry resolved local font bytes into the shared spatial browser page."""
import base64
from pathlib import Path
from moviestar.spatial_format import _css_parts
from moviestar.fonts import resolve_font, FontResolutionError

_GENERICS = {'serif','sans-serif','monospace','cursive','fantasy','system-ui',
             'ui-serif','ui-sans-serif','ui-monospace','ui-rounded','emoji','math','fangsong'}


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


def font_faces(prepared, project_root=None):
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
                        data=Path(font['path']).read_bytes()
                        if len(data)>8*1024*1024:raise ValueError('Spatial font exceeds 8 MiB')
                        faces[key]={'family':name,'weight':weight,
                            'url':'data:font/ttf;base64,'+base64.b64encode(data).decode('ascii')}
            visit(node['children'],style)
    visit(prepared['nodes'],cascade(prepared['root_style'],{}))
    if sum(len(face['url']) for face in faces.values())>12*1024*1024:
        raise ValueError('Spatial font payload exceeds 12 MiB')
    return list(faces.values())
