"""Convenience planners that save ordinary, editable spatial motion tracks."""
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory


def number(value, label, *, minimum=0):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not isfinite(value) or value<minimum:
        raise ValueError(f'{label}: expected a finite number >= {minimum}')
    return value


def bounce_axis(origin, bound, velocity, duration):
    if bound<0 or origin<-.001 or origin>bound+.001:
        raise ValueError('bounce: the initial element must fit inside the canvas')
    if bound==0:return [{'at':0,'value':0}]
    first=(bound-origin)/velocity
    times=[0,duration]
    index=0
    while first+index*bound/velocity<duration:
        t=first+index*bound/velocity
        if t>0:times.append(t)
        index+=1
        if index>4096:raise ValueError('bounce: more than 4096 wall hits; shorten the scene or reduce speed')
    return [{'at':t,'value':abs((velocity*t+origin+bound)%(2*bound)-bound)-origin}
            for t in sorted(set(times))]


def animate(spec,project,request,*,project_root):
    from moviestar.resolved import resolve_project
    from moviestar.spatial_model import compile_spatial_frame, spatial_state_id
    from moviestar.spatial_edit import edit_spatial_model
    from moviestar.spatial_layout import measure_spatial_layout
    from moviestar.spatial_render import render_spatial_frame

    if not isinstance(request,dict):raise ValueError('animation: expected a JSON object')
    kind=request.get('kind')
    allowed={'kind','target','expected_state_id'}|({'speed'} if kind=='bounce' else
        {'box','padding','place','at_s','move_in_s','hold_s','move_out_s','easing'} if kind=='zoom' else set())
    if kind not in {'bounce','zoom'} or set(request)-allowed:raise ValueError('animation: choose bounce or zoom and its documented fields')
    current=spatial_state_id(spec)
    if request.get('expected_state_id',current)!=current:raise ValueError('expected_state_id: project changed')
    target=request.get('target')
    path=target.get('occurrence_path') if isinstance(target,dict) else None
    if not isinstance(path,list) or len(path)<2 or any(not isinstance(p,str) or not p for p in path):
        raise ValueError('animation.target: use a stable occurrence_path including scene and element')
    timeline=resolve_project(project,spec)
    scene=next((s for s in timeline.spans if s.scene_id==path[0]),None)
    if scene is None:raise ValueError('animation.target: unknown scene')
    duration=scene.scene_end_s-scene.scene_start_s
    dimensions=timeline.canvas
    durations={s['id']:s['duration']['seconds'] for s in project['sources']}
    frame=compile_spatial_frame(spec,timeline,scene.scene_start_s,source_durations=durations)
    if frame.get('kind')=='transition':
        frame=next((layer['frame'] for layer in frame['layers'] if layer['scene_id']==path[0]),None)
    if frame is None or frame.get('kind')=='preset':raise ValueError('animation: choose a spatial scene')
    def walk(nodes):
        for node in nodes:
            yield node
            yield from walk(node.get('children',[]))
    nodes=list(walk(frame['children']))
    node=next((n for n in nodes if n['occurrence_path']==path),None)
    if node is None:raise ValueError('animation.target: unknown occurrence')
    for n in nodes:
        if path[:len(n['occurrence_path'])]==n['occurrence_path'] and (n.get('motion') or n.get('media_motion')):
            raise ValueError('animation: reset existing target/ancestor motion before generating a new move')
    if kind=='bounce':
        report=measure_spatial_layout(frame,dimensions,project_root=project_root)
        rect=next(b['rect'] for b in report['boxes'] if b['path']==path)
        speed=request.get('speed','medium')
        if not isinstance(speed,str) or speed not in {'slow','medium','fast'}:raise ValueError('speed: choose slow, medium, or fast')
        multiplier={'slow':.5,'medium':1,'fast':1.5}[speed]
        short=min(dimensions['width'],dimensions['height'])
        tracks={f'translate_{axis}':bounce_axis(rect[axis],dimensions[dim]-rect[dim],
                  short*factor*multiplier,duration)
                for axis,dim,factor in [('x','width',5/9),('y','height',7/18)]}
        group='motion'
    else:
        if node.get('type')!='video':raise ValueError('zoom: target a video element inside the stationary frame')
        box=request.get('box')
        if not isinstance(box,list) or len(box)!=4:raise ValueError('box: use normalized [left,top,right,bottom] source edges')
        for value in box:number(value,'box')
        left,top,right,bottom=box
        if not (0<=left<right<=1 and 0<=top<bottom<=1):raise ValueError('box: source edges must lie in 0..1 and enclose positive area')
        padding=number(request.get('padding',.15),'padding')
        place=request.get('place',[.5,.5])
        if not isinstance(place,list) or len(place)!=2:raise ValueError('place: use [x,y] inside the viewport')
        for value in place:
            if not 0<number(value,'place')<1:raise ValueError('place: use fractions strictly between 0 and 1')
        at=number(request.get('at_s'), 'at_s')
        move_in=number(request.get('move_in_s',1),'move_in_s',minimum=.000001)
        hold=number(request.get('hold_s',1),'hold_s',minimum=.000001)
        move_out=number(request.get('move_out_s',move_in),'move_out_s',minimum=.000001)
        times=[at-move_in,at,at+hold,at+hold+move_out]
        if times[0]<0 or times[-1]>duration+1e-9:raise ValueError('zoom: move-in, hold, and move-out must fit inside the scene')
        with TemporaryDirectory(prefix='moviestar-zoom-plan-') as directory:
            report=render_spatial_frame(spec,frame,dimensions,output_path=Path(directory)/'frame.png',project_root=project_root)
        viewport=next(b['media_box']['content_rect'] for b in report['boxes'] if b['path']==path)
        plane=next((m['rect'] for m in report['media'] if m['path']==path),None)
        if plane is None:raise ValueError('zoom: target media is not visible')
        scale=min(2*min(place[0],1-place[0])*viewport['width']/((right-left)*plane['width']*(1+2*padding)),
                  2*min(place[1],1-place[1])*viewport['height']/((bottom-top)*plane['height']*(1+2*padding)))
        values={'scale':scale,
            'translate_x':place[0]*viewport['width']-scale*(plane['x']+(left+right)/2*plane['width']-viewport['x']),
            'translate_y':place[1]*viewport['height']-scale*(plane['y']+(top+bottom)/2*plane['height']-viewport['y'])}
        easing=request.get('easing','ease-in-out')
        tracks={key:[{'at':t,'value':v,'easing':easing} for t,v in zip(times,[1 if key=='scale' else 0,value,value,1 if key=='scale' else 0])]
                for key,value in values.items()}
        group='media_motion'
    result=spec;edits=[]
    for prop,track in tracks.items():
        edit={'op':'instance.customize','target':target,'property':group+'.'+prop,'value':track}
        result,_=edit_spatial_model(result,edit)
        edits.append(edit)
    return result,{'writes_spec':False,'kind':kind,'state_id_before':current,
                   'state_id_after':spatial_state_id(result),'generated_edits':edits,
                   'canvas':dimensions,'scene_duration_s':duration}
