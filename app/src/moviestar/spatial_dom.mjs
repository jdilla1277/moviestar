// Shared canonical scene DOM used by raster measurement and live feasibility.
export async function render(input) {
  const {width, height} = input.canvas;
  if (input.reset_image_cache) window.moviestarImageCache = new Map();
  if (Array.isArray(input.evict_image_tokens) && window.moviestarImageCache) {
    for (const token of input.evict_image_tokens) window.moviestarImageCache.delete(token);
  }
  if (input.font_token && Array.isArray(input.fonts)) {
    window.moviestarFontCache = {token: input.font_token, fonts: input.fonts};
  }
  let resolvedFonts = input.fonts;
  if (resolvedFonts === undefined && input.font_token) {
    if (window.moviestarFontCache?.token !== input.font_token) {
      throw new Error('missing cached font token');
    }
    resolvedFonts = window.moviestarFontCache.fonts;
  }
  const fontList = resolvedFonts ?? [];
  const fontKey = input.font_token ? `token:${input.font_token}` : JSON.stringify(fontList);
  const prior = window.moviestarMountedScene;
  window.moviestarMountedScene = null;
  function flattenNodes(nodes, out = []) {
    for (const node of nodes ?? []) {
      out.push(node);
      flattenNodes(node.children, out);
    }
    return out;
  }
  const allowedTop = new Set(['scene_id', 'canvas', 'reserved_regions', 'scene_time_s',
    'result_time_s', 'root_style', 'scene_layout', 'nodes', 'diagnostics', 'fonts', 'font_token',
    'reset_image_cache', 'evict_image_tokens', 'paint_dir', 'reference_path',
    'layout_output_path', 'output_path', 'raster_canvas']);
  const allowedNode = new Set(['path', 'kind', 'content', 'style', 'rule_sources',
    'matched_format_rules', 'children', 'motion_transform', 'motion', 'media_motion',
    'caption', 'image', 'image_token', 'video', 'guide_outline', 'guide_label']);
  const allowedVideo = new Set(['id', 'width', 'height', 'black_image', 'white_image',
    'raster_image', 'reference_image']);
  const flatNodes = flattenNodes(input.nodes);
  const imageCache = (window.moviestarImageCache ||= new Map());
  for (const node of flatNodes) {
    if (node.image_token) {
      if (typeof node.image === 'string') {
        imageCache.set(node.image_token, node.image);
      } else if (node.image === undefined) {
        const cached = imageCache.get(node.image_token);
        if (cached === undefined) throw new Error('missing cached image token');
        node.image = cached;
      }
    }
  }
  function structuralSignature() {
    if (!input.paint_dir || input.live_dom || input.output_path || input.layout_output_path
        || input.reference_path || input.transition_summary) return null;
    for (const key of Object.keys(input)) if (!allowedTop.has(key)) return null;
    const nodeSpecs = [];
    for (const node of flatNodes) {
      for (const key of Object.keys(node)) if (!allowedNode.has(key)) return null;
      let videoSpec = null;
      if (node.video) {
        if (node.video.reference_image) return null;
        for (const key of Object.keys(node.video)) if (!allowedVideo.has(key)) return null;
        videoSpec = [node.video.id, node.video.width, node.video.height,
          Boolean(node.video.raster_image), node.video.black_image, node.video.white_image];
      }
      nodeSpecs.push([node.kind, node.path, (node.children ?? []).length,
        Object.entries(node.style ?? {}), node.guide_outline ?? null, node.guide_label ?? null,
        node.kind === 'text' ? node.content : null,
        node.image_token ? `token:${node.image_token}` : (node.image ?? null),
        Boolean(node.media_motion), videoSpec]);
    }
    return JSON.stringify([input.scene_id ?? null, width, height, fontKey,
      Object.entries(input.root_style ?? {}), nodeSpecs]);
  }
  const signature = structuralSignature();
  const canReuse = Boolean(signature && prior && prior.signature === signature
    && window.moviestarFontKey === fontKey && prior.entries.length === flatNodes.length
    && prior.scene.isConnected && document.body.childElementCount === 1
    && document.body.firstElementChild === prior.scene);
  function applyStyles(element, styles, where) {
    for (const [property, value] of Object.entries(styles)) {
      // Invalid setProperty calls preserve any existing preset declaration.
      if (!CSS.supports(property === '--moviestar-highlight-color' ? 'color' : property, value)) {
        throw new Error(`${where}.${property}: invalid CSS value ${JSON.stringify(value)}`);
      }
      element.style.setProperty(property, value);
    }
  }
  document.documentElement.style.cssText = 'margin:0;width:100%;height:100%';
  document.body.style.cssText = 'margin:0;width:100%;height:100%';
  const scene = canReuse ? prior.scene : document.createElement('div');
  const entries = canReuse ? prior.entries : [];
  const captionStates = canReuse ? prior.captionStates : new WeakMap();
  const baseRects = canReuse ? prior.baseRects : new Map();
  const worldScales = canReuse ? prior.worldScales : new Map([[scene, 1]]);
  const cameraFrames = canReuse ? prior.cameraFrames : new Map();
  const worldMatrices = canReuse ? prior.worldMatrices : new Map();
  const worldAffine = canReuse ? prior.worldAffine : new Map();
  const baseOpacity = canReuse ? prior.baseOpacity : new Map();
  const nativeSize = canReuse ? prior.nativeSize : new Map();
  const loadedRaster = canReuse ? prior.loadedRaster : new Map();
  const videoPlanes = [];
  const mediaPlanes = [];
  const mediaElements = [];
  function updateCaption(element, caption, path=[]) {
    element.style.visibility = caption?.hide_when_empty && !caption.visible ? 'hidden' : '';
    const cues = caption?.cues ?? [];
    if (!cues.some(cue => cue.highlight_mode === 'spoken-word' && cue.word_spans)) {
      const changed = captionStates.has(element) || element.textContent !== (caption?.text ?? '');
      if (changed) element.textContent = caption?.text ?? '';
      captionStates.delete(element);return changed;
    }
    const signature = JSON.stringify(cues.map(cue => [cue.id, cue.text, cue.highlight_mode, cue.word_spans]));
    let state = captionStates.get(element), changed = state?.signature !== signature;
    if (changed) {
      const fragment = document.createDocumentFragment(), words = [];
      cues.forEach((cue, index) => {
        if (index) fragment.append(document.createTextNode('\n'));
        if (cue.highlight_mode !== 'spoken-word' || !cue.word_spans) {fragment.append(document.createTextNode(cue.text));return;}
        let cursor = 0;
        // Python character spans count Unicode code points, not UTF-16 units.
        const letters = Array.from(cue.text), slice = (start, end) => letters.slice(start, end).join('');
        cue.word_spans.forEach((range, wordIndex) => {
          fragment.append(document.createTextNode(slice(cursor, range.start)));
          const span = document.createElement('span');span.textContent = slice(range.start, range.end);
          span.dataset.captionWord = String(wordIndex);span.dataset.captionCue = cue.id;
          fragment.append(span);words.push({span, cueId: cue.id, index: wordIndex});cursor = range.end;
        });
        fragment.append(document.createTextNode(slice(cursor)));
      });
      element.replaceChildren(fragment);state = {signature, words};captionStates.set(element, state);
    }
    const inherited = getComputedStyle(element).getPropertyValue('--moviestar-highlight-color').trim();
    const byId = new Map(cues.map(cue => [cue.id, cue]));
    for (const word of state.words) {
      const cue = byId.get(word.cueId), active = cue.active_word === word.index;
      const color = inherited || cue.highlight_color;
      if (!CSS.supports('color', color)) throw new Error(path.join('/')+'.highlight_color: invalid CSS color '+JSON.stringify(color));
      word.span.dataset.active = String(active);word.span.style.color = active ? color : '';
    }
    return changed;
  }
  function captionWords(element) {
    return [...element.querySelectorAll('[data-caption-word]')].map(span => {
      const rect = span.getBoundingClientRect(), rounded = n => Math.round(n * 1000) / 1000;
      return {cue_id: span.dataset.captionCue, word_index: Number(span.dataset.captionWord),
        text: span.textContent, active: span.dataset.active === 'true', color: getComputedStyle(span).color,
        rect: Object.fromEntries(['x','y','width','height'].map(k => [k, rounded(rect[k])]))};
    });
  }


  function addNode(node, parent) {
    const element = document.createElement('div');
    element.style.boxSizing = 'border-box';
    // Nodes default to a containing block; explicit static uses CSS ancestry.
    element.style.position = 'relative';
    element.style.minWidth = '0';
    element.style.minHeight = '0';
    if (node.kind === 'text' || node.kind === 'caption') {
      element.style.whiteSpace = 'pre-line';
      if (node.kind === 'text') element.textContent = node.content;
      element.style.paintOrder = 'stroke fill';
    } else if (!input.paint_dir && (node.kind === 'video' || node.kind === 'image')) {
      element.style.backgroundColor = node.guide_outline ? 'transparent' : '#a9bed0';
    }
    applyStyles(element, node.style, node.path.join('/'));
    parent.append(element);
    if (node.kind === 'caption') updateCaption(element, node.caption, node.path);
    entries.push({node, element});
    for (const child of node.children) addNode(child, element);
  }
  function length(value, size, where) {
    const text = String(value), n = parseFloat(text);
    const result = n * (text.endsWith('%') ? size / 100 : 1);
    if (!Number.isFinite(result)) throw Error(where + ': resolved motion length must be finite');
    return result;
  }
  const affineMotion = motion => ['rotate','scale_x','scale_y'].some(key => Object.hasOwn(motion??{},key));
  function motionTransform(motion, width, height, where) {
    const angle = (motion.rotate ?? 0) % 360;
    const x = length(motion.translate_x, width, where), y = length(motion.translate_y, height, where);
    const sx=motion.scale*(motion.scale_x??1),sy=motion.scale*(motion.scale_y??1);
    const matrix = new DOMMatrix().translate(x, y).scale(sx,sy);
    let css = `translate(${motion.translate_x}, ${motion.translate_y}) scale(${motion.scale})`;
    if (Object.hasOwn(motion,'scale_x')||Object.hasOwn(motion,'scale_y'))
      css = `translate(${motion.translate_x}, ${motion.translate_y}) scale(${sx}, ${sy})`;
    if (angle !== 0) {
      // Rightmost transform acts first: rotate about this pivot, then apply
      // existing top-left scale and parent-axis translation unchanged.
      const px = length(motion.rotate_origin_x ?? '50%', width, where + '.rotate_origin_x');
      const py = length(motion.rotate_origin_y ?? '50%', height, where + '.rotate_origin_y');
      matrix.translateSelf(px, py).rotateSelf(angle).translateSelf(-px, -py);
      css += ` translate(${px}px, ${py}px) rotate(${angle}deg) translate(${-px}px, ${-py}px)`;
    }
    if (![matrix.a, matrix.b, matrix.c, matrix.d, matrix.e, matrix.f].every(Number.isFinite))
      throw Error(where + ': resolved motion matrix must be finite');
    return {matrix, css};
  }
  function transformedQuad(matrix, x, y, width, height) {
    return [[x,y],[x+width,y],[x+width,y+height],[x,y+height]].map(([x,y]) => matrix.transformPoint({x,y}));
  }
  function quadBounds(quad) {
    const xs = quad.map(p => p.x), ys = quad.map(p => p.y), x = Math.min(...xs), y = Math.min(...ys);
    return {x,y,width:Math.max(...xs)-x,height:Math.max(...ys)-y};
  }
  const roundedQuad = quad => quad.map(p => ({x:Math.round(p.x*1000)/1000,y:Math.round(p.y*1000)/1000}));
  const hasAffine = element => worldAffine.get(element) ?? false;
  function borderQuad(element) {
    const base = baseRects.get(element);
    return roundedQuad(transformedQuad(worldMatrices.get(element), 0, 0, base.width, base.height));
  }
  function applyMotion() {
    const root = baseRects.get(scene);
    worldMatrices.set(scene, new DOMMatrix().translate(root.x, root.y));
    worldAffine.set(scene, false);
    worldScales.set(scene, 1);
    for (const {node, element} of entries) {
      const base = baseRects.get(element), parent = element.parentElement, parentBase = baseRects.get(parent);
      const transform = node.motion_transform ? motionTransform(node.motion, base.width, base.height, node.path.join('/') + '.motion')
        : {matrix:new DOMMatrix(), css:''};
      worldMatrices.set(element, worldMatrices.get(parent).translate(base.x-parentBase.x, base.y-parentBase.y).multiply(transform.matrix));
      worldAffine.set(element, hasAffine(parent) || Boolean(node.motion_transform && affineMotion(node.motion)));
      worldScales.set(element, worldScales.get(element.parentElement)
        * (node.motion_transform ? node.motion.scale : 1));
      if (!node.motion) {
        const frozen = baseOpacity.get(element);
        if (element.style.opacity !== frozen) element.style.opacity = frozen;
        if (element.style.transform) element.style.transform = '';
        if (element.style.transformOrigin) element.style.transformOrigin = '';
        continue;
      }
      const display = getComputedStyle(element).display;
      if (node.motion_transform && ['inline', 'contents', 'table-column', 'table-column-group'].includes(display)) {
        throw new Error(`${node.path.join('/')}.motion: display ${display} has no transformable box; use block or inline-block`);
      }
      // Transforming a static ancestor changes the containing block for absolute
      // descendants. Require the normal spatial default instead of silently
      // changing their base layout when motion is authored.
      if (node.motion_transform && getComputedStyle(element).position === 'static') {
        throw new Error(`${node.path.join('/')}.motion: animated targets require position relative or absolute; remove position static`);
      }
      const motion = node.motion;
      const opacity = Number(baseOpacity.get(element)) * motion.opacity;
      element.style.opacity = String(opacity);
      if (node.motion_transform) {
        // A fixed descendant originally uses the viewport as its containing
        // block. Establishing a transform would relocate it before motion even
        // begins, so surface that unsupported case instead of reporting false
        // base/visible geometry. Default relative/absolute subtrees stay stable.
        for (const descendant of entries) {
          if (descendant.element !== element && element.contains(descendant.element)
              && getComputedStyle(descendant.element).position === 'fixed') {
            throw new Error(`${descendant.node.path.join('/')}.motion: fixed descendants of transformed targets are unsupported; use absolute positioning`);
          }
        }
        element.style.transformOrigin = '0 0';
        element.style.transform = transform.css;
      } else {
        if (element.style.transform) element.style.transform = '';
        if (element.style.transformOrigin) element.style.transformOrigin = '';
      }
    }
    applyMediaMotion();
  }

  function refreshLayout() {
    for (const {element} of entries) if (element.style.transform) element.style.transform = '';
    baseRects.set(scene, scene.getBoundingClientRect());
    for (const {element} of entries) baseRects.set(element, element.getBoundingClientRect());
    applyMotion();
    refreshMediaFrames();
  }
  function contentMetrics(element) {
    const css = getComputedStyle(element), px = key => parseFloat(css.getPropertyValue(key)) || 0;
    const borderX = px('border-left-width') + px('border-right-width');
    const borderY = px('border-top-width') + px('border-bottom-width');
    const width = Math.max(0, (parseFloat(css.width) || element.clientWidth + borderX)
      - borderX - px('padding-left') - px('padding-right'));
    const height = Math.max(0, (parseFloat(css.height) || element.clientHeight + borderY)
      - borderY - px('padding-top') - px('padding-bottom'));
    let ancestor = element;
    while (ancestor && !worldScales.has(ancestor)) ancestor = ancestor.parentElement;
    const box = element.getBoundingClientRect(), scale = worldScales.get(ancestor) ?? 1;
    const left = px('border-left-width') + px('padding-left'), top = px('border-top-width') + px('padding-top');
    const matrix = worldMatrices.get(element);
    const rect = matrix && hasAffine(element) ? quadBounds(transformedQuad(matrix, left, top, width, height))
      : hasAffine(ancestor) && left === 0 && top === 0 && borderX === 0 && borderY === 0
        && px('padding-right') === 0 && px('padding-bottom') === 0
        ? {x:box.x,y:box.y,width:box.width,height:box.height}
        : {x:box.x+left*scale,y:box.y+top*scale,width:width*scale,height:height*scale};
    return {css, width, height, left, top, rect};
  }
  function positionOffset(element, position, dx, dy, where) {
    // Chrome normalizes <position> keywords/edge offsets into two components.
    // Keep calc()/min()/max() intact, and let CSS resolve their lengths against
    // the free space (which is negative for a cover crop), not the host width.
    const axes = [], parts = [];let depth = 0;
    for (const char of position.trim()) {
      if (char === '(') depth++;if (char === ')') depth--;
      if (/\s/.test(char) && depth === 0) {
        if (parts.length) {axes.push(parts.join(''));parts.length = 0;}
      } else parts.push(char);
    }
    if (parts.length) axes.push(parts.join(''));
    if (axes.length !== 2) throw Error(where+'.object_position: unresolved CSS position '+position);
    const probe = document.createElement('i');
    probe.style.cssText = 'position:absolute;visibility:hidden;pointer-events:none;width:0;height:0;font:inherit';
    element.append(probe);
    try {
      return axes.map((axis, i) => {
        const value = axis.replace(/(-?(?:\d*\.)?\d+)%/g, (_, n) => (Number(n) * [dx, dy][i] / 100)+'px');
        probe.style.left = '';probe.style.left = value;
        const offset = parseFloat(getComputedStyle(probe).left);
        if (!probe.style.left || !Number.isFinite(offset)) throw Error(where+'.object_position: unresolved CSS position '+position);
        return offset;
      });
    } finally {probe.remove();}
  }
  function mediaStyle(element, asset) {
    const {css, width, height} = contentMetrics(element);
    if (!(width > 0 && height > 0)) throw Error('Media content box '+(asset.path??[]).join('/')+' needs positive width and height; enlarge the box or reduce padding/borders');
    const px = key => parseFloat(css.getPropertyValue(key)) || 0;
    // Keep decoded pixels undecorated. Chrome clips an internal transparent
    // frame to its rounded content edge; the authored host paints the border
    // and background. This also keeps padding/borders off the video layer.
    const frame = {position:'absolute',boxSizing:'border-box',display:'block',
      left:-px('border-left-width')+'px',top:-px('border-top-width')+'px',
      width:'calc(100% + '+(px('border-left-width')+px('border-right-width'))+'px)',
      height:'calc(100% + '+(px('border-top-width')+px('border-bottom-width'))+'px)',
      objectPosition:css.objectPosition,clipPath:'content-box',
      borderRadius:css.borderRadius,borderStyle:'solid',borderColor:'transparent'};
    for (const edge of ['Top','Right','Bottom','Left']) {
      frame['padding'+edge] = css['padding'+edge];
      frame['border'+edge+'Width'] = css['border'+edge+'Width'];
    }
    const media = {position:'absolute',boxSizing:'border-box',display:'block',
      left:css.paddingLeft,top:css.paddingTop,padding:'0px',border:'0px',
      width:'calc(100% - '+(px('padding-left')+px('padding-right'))+'px)',
      height:'calc(100% - '+(px('padding-top')+px('padding-bottom'))+'px)',
      objectFit:asset.object_fit,objectPosition:asset.object_position??css.objectPosition};
    return {frame,media};
  }
  function applyMediaMotion() {
    for (const [element, camera] of cameraFrames) {
      const motion = camera.node.media_motion;
      worldScales.set(camera.canvas, worldScales.get(element) * motion.scale);
      const local = contentMetrics(element);
      const transform = motionTransform(motion, local.width, local.height, camera.node.path.join('/') + '.media_motion');
      worldMatrices.set(camera.canvas, worldMatrices.get(element).translate(local.left, local.top).multiply(transform.matrix));
      worldAffine.set(camera.canvas, hasAffine(element) || affineMotion(motion));
      camera.canvas.style.transformOrigin = '0 0';
      camera.canvas.style.transform = transform.css;
      camera.canvas.style.opacity = motion.opacity;
    }
  }
  function refreshMediaFrames() {
    for (const [element, camera] of cameraFrames) {
      const styles = mediaStyle(element, {path:camera.node.path,object_fit:'fill',object_position:'50% 50%'});
      for (const [target, style] of [[camera.frame,styles.frame],[camera.canvas,styles.media]])
        for (const [name,value] of Object.entries(style)) if(target.style[name]!==value)target.style[name]=value;
      if (!camera.intrinsic) continue;
      const {css,width,height} = contentMetrics(element), [nw,nh] = camera.intrinsic;
      const contain = Math.min(width/nw,height/nh), cover = Math.max(width/nw,height/nh);
      const factor = css.objectFit==='contain'?contain:css.objectFit==='cover'?cover:
        css.objectFit==='none'?1:css.objectFit==='scale-down'?Math.min(1,contain):null;
      const w=factor===null?width:nw*factor,h=factor===null?height:nh*factor;
      const [x,y]=positionOffset(element,css.objectPosition,width-w,height-h,camera.node.path.join('/'));
      Object.assign(camera.plane.style,{position:'absolute',boxSizing:'border-box',left:x+'px',top:y+'px',
        width:w+'px',height:h+'px',objectFit:'fill',objectPosition:'50% 50%'});
    }
    applyMediaMotion();
  }
  function setMediaIntrinsic(element,width,height) {
    const camera=cameraFrames.get(element);if(!camera)return;
    if(!(width>0&&height>0))throw Error(camera.node.path.join('/')+': invalid intrinsic media size');
    camera.intrinsic=[width,height];refreshMediaFrames();
  }
  function mediaTarget(element) {return cameraFrames.get(element)?.plane??element;}
  function mediaBox(element) {
    const local=contentMetrics(element),{css,rect}=local,camera=cameraFrames.get(element);
    const affine=hasAffine(element)||(camera && affineMotion(camera.node.media_motion));
    const roundedRect=r=>Object.fromEntries(['x','y','width','height'].map(k=>[k,Math.round(r[k]*1000)/1000]));
    return {object_fit:css.objectFit,object_position:css.objectPosition,content_rect:roundedRect(rect),
      ...(affine?{content_quad:roundedQuad(transformedQuad(worldMatrices.get(element),local.left,local.top,local.width,local.height))}:{}),
      ...(camera?{camera_rect:roundedRect(contentMetrics(camera.canvas).rect),media_opacity:Number(getComputedStyle(camera.canvas).opacity),
        ...(affine?{camera_quad:(()=>{const m=contentMetrics(camera.canvas);return roundedQuad(transformedQuad(worldMatrices.get(camera.canvas),0,0,m.width,m.height));})()}:{} )}: {})};
  }
  function computeMediaPlanes() {
    videoPlanes.length = 0;
    mediaPlanes.length = 0;
    mediaElements.length = 0;
    if (!input.paint_dir) return;
    for (const {node, element} of entries) {
      if (!node.video && !node.image) continue;
      const [nativeWidth, nativeHeight] = nativeSize.get(element);
      setMediaIntrinsic(element,nativeWidth,nativeHeight);
      const target=mediaTarget(element), metrics=contentMetrics(target), computed=metrics.css;
      const {width,height}=metrics;
      if(node.video&&!(width>0&&height>0))throw Error(`${node.path.join('/')}: unresolved video geometry`);
      const worldScale=worldScales.get(cameraFrames.get(element)?.canvas??element);
      const left=metrics.rect.x,top=metrics.rect.y;
      const fit = computed.objectFit;
      const contain = Math.min(width / nativeWidth, height / nativeHeight);
      const cover = Math.max(width / nativeWidth, height / nativeHeight);
      const factor = fit === 'contain' ? contain : fit === 'cover' ? cover
        : fit === 'none' ? 1 : fit === 'scale-down' ? Math.min(1, contain) : null;
      let fittedWidth = factor === null ? width : nativeWidth * factor;
      let fittedHeight = factor === null ? height : nativeHeight * factor;
      let x, y, backgroundWidth, backgroundHeight, backgroundX, backgroundY;
      if (hasAffine(cameraFrames.get(element)?.canvas ?? element)) {
        // Paint in local space and let Chrome transform/clip the source pixels.
        // This retains orientation and independent axis sampling.
        // Keep local fitting at zero too: switching to rounded world pixels
        // there would visibly jump as the angle crosses zero.
        if (node.video && !node.video.raster_image)
          throw Error(node.path.join('/') + ': affine media motion requires canonical raster preparation');
        const offsets = positionOffset(target, computed.objectPosition, width-fittedWidth, height-fittedHeight, node.path.join('/'));
        backgroundWidth=fittedWidth;backgroundHeight=fittedHeight;backgroundX=offsets[0];backgroundY=offsets[1];
        const camera=cameraFrames.get(element);
        const matrix=camera?worldMatrices.get(camera.canvas).translate(parseFloat(camera.plane.style.left)||0,parseFloat(camera.plane.style.top)||0)
          :worldMatrices.get(element);
        const bounds=quadBounds(transformedQuad(matrix,metrics.left+offsets[0],metrics.top+offsets[1],fittedWidth,fittedHeight));
        ({x,y}=bounds);fittedWidth=bounds.width;fittedHeight=bounds.height;
      } else {
        // Preserve existing pixel rounding for the ordinary axis-aligned path.
        fittedWidth *= worldScale;fittedHeight *= worldScale;
        const offsets=positionOffset(target,computed.objectPosition,width-fittedWidth/worldScale,height-fittedHeight/worldScale,node.path.join('/'));
        x=left+offsets[0]*worldScale;y=top+offsets[1]*worldScale;
        if(node.video){x=Math.round(x);y=Math.round(y);fittedWidth=Math.round(fittedWidth);fittedHeight=Math.round(fittedHeight);}
        backgroundWidth=fittedWidth/worldScale;backgroundHeight=fittedHeight/worldScale;
        backgroundX=(x-left)/worldScale;backgroundY=(y-top)/worldScale;
      }
      if (node.video) {
        if (!(fittedWidth > 0 && fittedHeight > 0)) throw Error(node.path.join('/') + ': unresolved video geometry');
        const plane={node,host:element,plane:target,rect:{x,y,width:fittedWidth,height:fittedHeight}};
        mediaPlanes.push(plane);if(!node.video.raster_image)videoPlanes.push(plane);
      }
      // Paint in the media element's content box. Background paint creates no
      // containing block or flow item, so authored static positioning, z-order,
      // ancestor clips, and normal-flow geometry remain intact.
      const bgUrl = `url(${JSON.stringify(node.image || node.video.raster_image || node.video.black_image)}), none`;
      if (target.style.backgroundImage !== bgUrl) target.style.backgroundImage = bgUrl;
      // The final empty layer keeps the authored background color over the
      // padding/border box while only the media layer is clipped to content.
      target.style.backgroundOrigin = 'content-box, border-box';
      target.style.backgroundClip = 'content-box, border-box';
      target.style.backgroundRepeat = 'no-repeat';
      target.style.backgroundSize = `${backgroundWidth}px ${backgroundHeight}px`;
      target.style.backgroundPosition = `${backgroundX}px ${backgroundY}px`;
      mediaElements.push(target);
    }
  }
  if (canReuse) {
    let captionLayoutChanged = false, motionChanged = false, mediaMotionChanged = false;
    for (let index = 0; index < entries.length; index++) {
      const entry = entries[index], prevNode = entry.node, nextNode = flatNodes[index], element = entry.element;
      if (Boolean(prevNode.motion_transform) !== Boolean(nextNode.motion_transform)
          || JSON.stringify(prevNode.motion ?? null) !== JSON.stringify(nextNode.motion ?? null)) {
        motionChanged = true;
      }
      if (JSON.stringify(prevNode.media_motion ?? null) !== JSON.stringify(nextNode.media_motion ?? null)) {
        mediaMotionChanged = true;
      }
      entry.node = nextNode;
      const camera = cameraFrames.get(element);
      if (camera) camera.node = nextNode;
      if (nextNode.kind === 'caption') {
        captionLayoutChanged = updateCaption(element, nextNode.caption, nextNode.path) || captionLayoutChanged;
      }
      if (nextNode.video) {
        const nextRaster = nextNode.video.raster_image ?? null;
        if (loadedRaster.get(element) !== nextRaster) {
          if (nextRaster) {
            const preload = new Image();
            preload.src = nextRaster;
            await preload.decode();
          }
          loadedRaster.set(element, nextRaster);
        }
      }
    }
    if (captionLayoutChanged) {
      refreshLayout();
    } else if (motionChanged || mediaMotionChanged) {
      applyMotion();
      refreshMediaFrames();
    }
    computeMediaPlanes();
  } else {
    document.body.replaceChildren();
    if (window.moviestarFontKey !== fontKey) {
      document.fonts.clear();window.moviestarFontKey = undefined;
      await Promise.all(fontList.map(async entry => {
        const face = new FontFace(entry.family, `url("${entry.url}")`, {weight:entry.weight});
        await face.load();document.fonts.add(face);
      }));
      window.moviestarFontKey = fontKey;
    }
    scene.style.cssText = 'box-sizing:border-box;position:relative;overflow:hidden';
    applyStyles(scene, input.root_style, 'scene.layout');
    // The requested canvas owns the outer size, regardless of scene rules.
    scene.style.width = `${width}px`;
    scene.style.height = `${height}px`;
    document.body.append(scene);
    for (const node of input.nodes) addNode(node, scene);
    await document.fonts.ready;
    await new Promise(resolve => requestAnimationFrame(resolve));
    // Measure the responsive layout before any visual transform. Motion never
    // changes flow sizing, text wrapping, or a sibling's layout position.
    baseRects.set(scene, scene.getBoundingClientRect());
    for (const {element} of entries) baseRects.set(element, element.getBoundingClientRect());
    // Freeze resolved base opacity before modifying any ancestor. Inherited
    // opacity must not re-inherit an already animated multiplier and apply it
    // twice inside a subtree.
    for (const {element} of entries) {
      const frozen = getComputedStyle(element).opacity;
      baseOpacity.set(element, frozen);
      element.style.opacity = frozen;
    }
    applyMotion();
    for (const {node, element} of entries) if (node.media_motion) {
      if (getComputedStyle(element).position === 'static') throw Error(node.path.join('/') + '.media_motion: use position relative or absolute for the media viewport');
      if (!CSS.supports('clip-path', 'content-box')) throw Error(node.path.join('/') + ': media motion needs content-box clipping');
      const frame = document.createElement('div'), canvas = document.createElement('div'), plane = document.createElement('div');
      frame.append(canvas); canvas.append(plane); element.prepend(frame);
      cameraFrames.set(element, {node, frame, canvas, plane});
    }
    refreshMediaFrames();
    if (input.paint_dir) {
      for (const {node, element} of entries) {
        if (!node.video && !node.image) continue;
        if (node.image) {
          const image = new Image();
          image.src = node.image;
          await image.decode();
          nativeSize.set(element, [image.naturalWidth, image.naturalHeight]);
        } else {
          for (const source of [node.video.black_image, node.video.white_image, node.video.reference_image, node.video.raster_image].filter(Boolean)) {
            const preload = new Image();
            preload.src = source;
            await preload.decode();
          }
          nativeSize.set(element, [node.video.width, node.video.height]);
          loadedRaster.set(element, node.video.raster_image ?? null);
        }
      }
      computeMediaPlanes();
    }
  }

  // Let Chrome resolve clipping through actual containing blocks, transforms,
  // overflow edges, and the viewport. Walking DOM parents would incorrectly
  // clip absolute/fixed descendants that escape a static overflow ancestor.
  const visibleRects = input.reserved_regions?.length ? await new Promise(resolve => {
    const rectangles = new Map();
    if (!entries.length) { resolve(rectangles); return; }
    const observer = new IntersectionObserver(changes => {
      for (const change of changes) rectangles.set(change.target, change.intersectionRect);
      if (rectangles.size === entries.length) { observer.disconnect(); resolve(rectangles); }
    });
    for (const {element} of entries) observer.observe(element);
  }) : null;
  function layoutTextLines(element) {
    const range = document.createRange();
    const fragments = [], walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {range.selectNodeContents(walker.currentNode);fragments.push(...range.getClientRects());}
    const lines = [];
    for (const fragment of fragments) {
      if (fragment.width <= 0) continue; // newline caret, not a glyph line
      const line = lines.find(item => Math.abs(item.y - fragment.y) < 0.5);
      if (line) {
        const right = Math.max(line.x + line.width, fragment.right);
        line.x = Math.min(line.x, fragment.x);
        line.width = right - line.x;
        line.height = Math.max(line.height, fragment.height);
      } else {
        lines.push({x: fragment.x, y: fragment.y,
                    width: fragment.width, height: fragment.height});
      }
    }
    return lines;
  }
  function withLayoutPose(element, read) {
    // Keep transform containing blocks while measuring untransformed layout.
    const transforms=[];
    for(let ancestor=element;ancestor;ancestor=ancestor.parentElement){
      if(ancestor.style.transform && ancestor.style.transform!=='none'){
        transforms.push([ancestor,ancestor.style.transform]);ancestor.style.transform='translate(0px, 0px) scale(1)';
      }
    }
    try{return read();}finally{for(const[ancestor,transform]of transforms)ancestor.style.transform=transform;}
  }
  function textLines(element) {
    if(!hasAffine(element))return layoutTextLines(element);
    return withLayoutPose(element,()=>{
      const base=element.getBoundingClientRect(),matrix=worldMatrices.get(element);
      return layoutTextLines(element).map(line=>quadBounds(transformedQuad(matrix,line.x-base.x,line.y-base.y,line.width,line.height)));
    });
  }
  function inspectCaption(element) {
    // Overflow remains a layout constraint, independent of sampled rotation.
    return withLayoutPose(element,()=>{
      const rect=element.getBoundingClientRect(),css=getComputedStyle(element);
      const px=key=>parseFloat(css.getPropertyValue(key))||0;
      const left=rect.left+px('border-left-width')+px('padding-left');
      const top=rect.top+px('border-top-width')+px('padding-top');
      const right=rect.right-px('border-right-width')-px('padding-right');
      const bottom=rect.bottom-px('border-bottom-width')-px('padding-bottom');
      const stroke=px('-webkit-text-stroke-width')/2;
      const lines=layoutTextLines(element),round=n=>Math.round(n*1000000)/1000000;
      const bounds=(x,y,width,height)=>Object.fromEntries(Object.entries({x,y,width,height}).map(([k,v])=>[k,round(v)]));
      const glyph=lines.length?lines.reduce((b,l)=>({left:Math.min(b.left,l.x),top:Math.min(b.top,l.y),
        right:Math.max(b.right,l.x+l.width),bottom:Math.max(b.bottom,l.y+l.height)}),
        {left:Infinity,top:Infinity,right:-Infinity,bottom:-Infinity}):null;
      const edges={};
      for(const [edge,distance] of Object.entries(glyph?{
        left:left-glyph.left,top:top-glyph.top,right:glyph.right-right,bottom:glyph.bottom-bottom
      }:{left:-Infinity,top:-Infinity,right:-Infinity,bottom:-Infinity})){
        const content=Math.max(0,distance),paint=Math.max(0,distance+stroke);
        edges[edge]={content_overflow_px:round(content),overflow_px:round(paint),
          stroke_contribution_px:round(paint-content),content_exceeds_tolerance:content>1,exceeds_tolerance:paint>1};
      }
      const overflow=Object.values(edges).some(e=>e.exceeds_tolerance);
      return {overflow,details:{coordinate_space:'untransformed_canvas_px',measurement:'dom_range_with_css_stroke',
        tolerance_px:1,line_count:lines.length,content_bounds:bounds(left,top,right-left,bottom-top),
        glyph_bounds:glyph?bounds(glyph.left,glyph.top,glyph.right-glyph.left,glyph.bottom-glyph.top):null,
        paint_bounds:glyph?bounds(glyph.left-stroke,glyph.top-stroke,glyph.right-glyph.left+2*stroke,glyph.bottom-glyph.top+2*stroke):null,
        stroke_expansion_px:stroke,font_size_px:px('font-size'),line_height_css:css.lineHeight,
        line_height_px:Number.isFinite(parseFloat(css.lineHeight))?parseFloat(css.lineHeight):null,edges,
        stroke_caused_overflow:Object.values(edges).some(e=>e.exceeds_tolerance&&!e.content_exceeds_tolerance)}};
    });
  }
  function captionDiagnostic(node, inspection) {
    const d=inspection.details;
    const exceeded=Object.entries(d.edges).filter(([,e])=>e.exceeds_tolerance);
    const suggestions=[];
    if(d.edges.top.exceeds_tolerance)suggestions.push('Increase line_height to make room above and below the glyphs; increasing box height alone may not fix top overflow.');
    if(d.stroke_caused_overflow){
      suggestions.push('Reduce stroke_width, or allow more room for its half-width expansion.');
      if(d.edges.left.exceeds_tolerance||d.edges.right.exceeds_tolerance)suggestions.push('Use text_align center with sufficient width to leave room beside the stroked text.');
    }
    suggestions.push('Enlarge the caption region or reduce font_size; reduce padding if it unnecessarily restricts the content box.');
    const message='Caption exceeds its content box: '+exceeded.map(([edge,e])=>edge+' '+e.overflow_px+'px').join(', ')
      +' (tolerance '+d.tolerance_px+'px). Stroke expands each glyph edge by '+d.stroke_expansion_px+'px'
      +(d.stroke_caused_overflow?' and makes an otherwise-fitting edge exceed tolerance.':'.')+' '+suggestions.join(' ');
    return {code:'caption_overflow',severity:'error',path:node.path,track:node.caption.track,
      line_count:d.line_count,
      overflow_details:d,suggestions,message,reason:message};
  }
  const boxes = [];
  const diagnostics = [];
  for (let index = 0; index < entries.length; index++) {
    const {node, element} = entries[index];
    const rect = element.getBoundingClientRect();
    const rounded = value => Math.round(value * 1000) / 1000;
    const box = {
      path: node.path, kind: node.kind, dom_order: index,
      rect: {x: rounded(rect.x), y: rounded(rect.y),
             width: rounded(rect.width), height: rounded(rect.height)},
      ...(node.kind === 'video' || node.kind === 'image' ? {media_box: (() => {
        return mediaBox(element);
      })()} : {}),
      ...(hasAffine(element) ? {quad:borderQuad(element)} : {}),
      base_rect: Object.fromEntries(['x', 'y', 'width', 'height'].map(key => [key, rounded(baseRects.get(element)[key])])),
      layout_rule: node.style,
      rule_sources: node.rule_sources, matched_format_rules: node.matched_format_rules,
    };
    if (node.motion) box.motion = node.motion;
    if (node.media_motion) box.media_motion = node.media_motion;
    let opacity = 1;
    for (let ancestor = element; ancestor; ancestor = ancestor.parentElement) {
      opacity *= Number(getComputedStyle(ancestor).opacity);
    }
    box.effective_opacity = rounded(opacity);
    if (visibleRects) {
      box.occupies_layout = opacity > 0;
      const visible = visibleRects.get(element);
      box.visible_rect = Object.fromEntries(['x', 'y', 'width', 'height']
        .map(key => [key, rounded(visible[key])]));
    }
    if (node.kind === 'text' || node.kind === 'caption') {
      const lines = textLines(element);
      box.text_lines = lines.map(line => ({x: rounded(line.x), y: rounded(line.y),
                                           width: rounded(line.width), height: rounded(line.height)}));
      if (node.kind === 'caption') {
        box.caption = node.caption;
        box.caption_words = captionWords(element);
        const inspection=inspectCaption(element);
        box.overflow = inspection.overflow;
        box.overflow_details = inspection.details;
        if (box.overflow) diagnostics.push(captionDiagnostic(node,inspection));
      }
    }
    boxes.push(box);
    if (rect.width <= 0 || rect.height <= 0) {
      diagnostics.push({code: 'unresolved_geometry', path: node.path,
                        reason: 'measured box has zero width or height'});
    }
  }
  // Outline and labels are added after measurement, so the layout view cannot
  // move any measured box. It uses the exact page that supplied the rectangles.
  function labelView() {
    window.moviestarMountedScene = null;
    for (const element of mediaElements) {
      element.style.backgroundImage = 'none';
      element.style.backgroundClip = 'border-box';
    }
    for (const {node, element} of entries) {
      element.style.outline = node.guide_outline ?? '1px solid #ffb000';
      if (node.kind === 'text' || node.kind === 'caption') {
        element.style.color = 'transparent';element.style.webkitTextStrokeColor = 'transparent';
        for (const span of element.querySelectorAll('[data-caption-word]')) span.style.color = 'transparent';
      }
      if (node.kind === 'video' || node.kind === 'image') {
        element.style.backgroundColor = node.guide_outline ? 'transparent' : '#a9bed0';
      }
    }
    for (const box of boxes) {
      if(box.media_box?.camera_rect){
        const r=box.media_box.camera_rect,guide=document.createElement('div');
        guide.dataset.mediaCameraGuide=box.path.join('/');
        guide.style.cssText='position:absolute;box-sizing:border-box;outline:1px dashed #00c8ff;pointer-events:none;z-index:2147483646';
        Object.assign(guide.style,{left:r.x+'px',top:r.y+'px',width:r.width+'px',height:r.height+'px'});
        document.body.append(guide);
      }
      const label = document.createElement('div');
      label.textContent = `${box.media_motion?'media zoom '+box.media_motion.scale+' ':''}${box.kind}: ${box.path.join('/')} ${entries[box.dom_order].node.guide_label ?? ''}`.trim();
      label.style.cssText = 'position:absolute;z-index:2147483647;background:#13263a;color:white;'
        + 'font:12px monospace;padding:2px 4px;max-width:95%;white-space:nowrap;'
        + 'overflow:hidden;text-overflow:ellipsis;pointer-events:none';
      if (box.kind === 'component') {
        label.style.left = `${Math.min(width, Math.max(0, box.rect.x + box.rect.width))}px`;
        label.style.top = `${Math.max(0, box.rect.y + box.rect.height - 18)}px`;
        label.style.transform = 'translateX(-100%)';
      } else {
        label.style.left = `${Math.max(0, box.rect.x)}px`;
        label.style.top = `${Math.max(0, box.rect.y)}px`;
      }
      document.body.append(label);
    }
    for (const region of input.reserved_regions ?? []) {
      const path = JSON.stringify([input.scene_id, ...region.target]);
      const box = boxes.find(box => JSON.stringify(box.path) === path);
      if (!box) continue;
      const rect = box.visible_rect;
      const guide = document.createElement('div');
      guide.style.cssText = 'position:absolute;box-sizing:border-box;border:2px dashed #00d4ff;'
        + 'pointer-events:none;z-index:2147483647;color:#00d4ff;font:12px monospace';
      Object.assign(guide.style, {left: `${rect.x}px`, top: `${rect.y}px`,
        width: `${rect.width}px`, height: `${rect.height}px`});
      const label = document.createElement('span');
      label.textContent = `reserved: ${region.id}`;
      label.style.cssText = 'background:#13263a;position:absolute;bottom:0;left:0;white-space:nowrap';
      guide.append(label);
      document.body.append(guide);
    }
    if (input.transition_summary) {
      const label = document.createElement('div');
      label.textContent = input.transition_summary;
      label.style.cssText = 'position:absolute;left:0;top:0;z-index:2147483647;background:#13263a;'
        + 'color:white;font:12px monospace;padding:3px;max-width:100%;box-sizing:border-box';
      document.body.append(label);
    }
  }
  if (input.live_dom) window.moviestarScene = {scene, entries, applyMotion, refreshLayout, mediaStyle, contentMetrics, mediaTarget, mediaBox, hasAffine, borderQuad, setMediaIntrinsic, refreshMediaFrames, updateCaption, captionWords, inspectCaption, captionDiagnostic, textLines};
  window.moviestarLabelView = labelView;
  window.moviestarRepaint = async () => {
    // Partial repaint can reuse rounded-clip edge pixels from a prior capture.
    // Rebuilding paint keeps the black/white calibration and reference aligned.
    document.body.style.display = 'none';
    void document.body.offsetHeight;
    document.body.style.display = 'block';
    await new Promise(resolve => requestAnimationFrame(resolve));
  };
  window.moviestarVideoView = (id, mode) => {
    if (mode === 'reference') window.moviestarMountedScene = null;
    for (const entry of videoPlanes) {
      const image = mode === 'reference' ? entry.node.video.reference_image
        : mode === 'white' && entry.node.video.id === id ? entry.node.video.white_image : entry.node.video.black_image;
      entry.plane.style.backgroundImage = `url(${JSON.stringify(image)}), none`;
    }
  };
  if (input.output_path && !input.paint_dir) labelView();
  function planeClip(host, rect) {
    const box = host.getBoundingClientRect();
    const x0 = Math.max(0, rect.x, box.x);
    const y0 = Math.max(0, rect.y, box.y);
    const x1 = Math.min(width, rect.x + rect.width, box.x + box.width);
    const y1 = Math.min(height, rect.y + rect.height, box.y + box.height);
    return x1 > x0 && y1 > y0 ? {x: x0, y: y0, width: x1 - x0, height: y1 - y0}
      : {x: 0, y: 0, width: 0, height: 0};
  }
  const videoPlaneReport = videoPlanes.map(entry => ({
    id: entry.node.video.id, path: entry.node.path, rect: entry.rect,
    clip: planeClip(entry.host, entry.rect),
  }));
  if (signature !== null) {
    window.moviestarMountedScene = {signature, fontKey, scene, entries, captionStates,
      baseRects, worldScales, cameraFrames, worldMatrices, worldAffine,
      baseOpacity, nativeSize, loadedRaster};
  }
  return {boxes, diagnostics, scene_layout: input.scene_layout,
    media_planes: mediaPlanes.map(entry => ({id: entry.node.video.id, path: entry.node.path, rect: entry.rect})),
    video_planes: videoPlaneReport};
}
