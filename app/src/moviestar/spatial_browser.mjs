// Browser-owned geometry for a resolved spatial frame. No user-authored HTML,
// script, remote URL, or stylesheet is loaded into the measurement page.
import {spawn} from 'node:child_process';
import {render} from './spatial_dom.mjs';
import {createInterface} from 'node:readline';
import {stopBrowser} from './spatial_browser_lifecycle.mjs';
import {mkdtempSync, readFileSync, writeFileSync, existsSync, renameSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';

const sessionMode = process.argv.includes('--session');
const requests = sessionMode ? createInterface({input: process.stdin, crlfDelay: Infinity}) : null;
// Attach the iterator before startup awaits, so early input is queued.
const requestIterator = requests?.[Symbol.asyncIterator]();
const request = sessionMode ? null : JSON.parse(readFileSync(0, 'utf8'));
const chromePath = process.argv[2];
const profile = process.argv[3] || mkdtempSync(join(tmpdir(), 'moviestar-layout-'));
const args = [
  '--headless=new', '--disable-gpu', '--hide-scrollbars',
  '--disable-background-networking', '--disable-extensions', '--no-first-run',
  '--force-device-scale-factor=1', '--remote-debugging-port=0',
  `--user-data-dir=${profile}`, 'about:blank',
];
if (process.getuid?.() === 0 || process.env.MOVIESTAR_CHROME_NO_SANDBOX === '1') {
  args.unshift('--no-sandbox');
}
// Only lifecycle metadata is recorded: no scene requests, HTML, or CDP payloads.
const diagnosticsArg = process.argv.find(arg => arg.startsWith('--startup-diagnostics='));
const diagnosticsPath = diagnosticsArg ? diagnosticsArg.slice('--startup-diagnostics='.length) : '';
const started = performance.now();
const startup = {phase: 'debugging_port', started_at: new Date().toISOString(),
  chrome_path: chromePath, flags: args, node: process.version, platform: process.platform,
  milestones: [], discovery: {attempts: 0, connection_errors: 0, http_errors: 0,
    invalid_responses: 0, empty_targets: 0, last_error: null}};
let chromeError = '';
let spawnError;
let startupReady = false;
let snapshotFrozen = false;
let requestCount = 0;
let activeRequest = null;
let requestHeartbeat = null;
let shutdownState = null;
let shutdownHeartbeat = null;
const chrome = spawn(chromePath, args, {stdio: ['ignore', 'ignore', 'pipe']});
function snapshot() {
  if (!diagnosticsPath || snapshotFrozen) return;
  Object.assign(startup, {elapsed_ms: Math.round(performance.now() - started),
    pid: chrome.pid ?? null, exit_code: chrome.exitCode, signal_code: chrome.signalCode,
    spawn_error: spawnError?.code ?? null, stderr_tail: chromeError});
  if (activeRequest) {
    startup.request = {
      index: activeRequest.index,
      id: activeRequest.id,
      stage: activeRequest.stage,
      capture_target: activeRequest.capture_target,
      elapsed_ms: activeRequest.finished_elapsed_ms ?? Math.round(performance.now() - activeRequest.started_perf),
      cdp: {...activeRequest.cdp},
      ...(activeRequest.error_kind ? {error_kind: activeRequest.error_kind} : {}),
    };
  }
  if (shutdownState) {
    startup.shutdown = {
      stage: shutdownState.stage,
      elapsed_ms: shutdownState.finished_elapsed_ms ?? Math.round(performance.now() - shutdownState.started_perf),
      ...(shutdownState.graceful_close ? {graceful_close: shutdownState.graceful_close} : {}),
      profile_removed: shutdownState.profile_removed,
      ...(shutdownState.error ? {error: shutdownState.error} : {}),
    };
  }
  try {
    // A parent watchdog may kill Node at any instruction. Atomic replacement
    // leaves the previous complete snapshot readable in that case.
    let encoded = JSON.stringify(startup);
    // Escaping arbitrary stderr can expand it substantially. Bound bytes on
    // disk, not just JavaScript character count, while retaining the tail.
    while (Buffer.byteLength(encoded) > 32768 && startup.stderr_tail.length) {
      startup.stderr_tail = startup.stderr_tail.length < 2 ? ''
        : startup.stderr_tail.slice(-Math.floor(startup.stderr_tail.length / 2));
      encoded = JSON.stringify(startup);
    }
    if (Buffer.byteLength(encoded) > 32768) return;
    writeFileSync(diagnosticsPath + '.tmp', encoded, {mode: 0o600});
    renameSync(diagnosticsPath + '.tmp', diagnosticsPath);
  } catch {} // Diagnostics cannot change rendering or cleanup outcomes.
}
function clearRequestHeartbeat() {
  if (requestHeartbeat) {
    clearInterval(requestHeartbeat);
    requestHeartbeat = null;
  }
}
function clearShutdownHeartbeat() {
  if (shutdownHeartbeat) {
    clearInterval(shutdownHeartbeat);
    shutdownHeartbeat = null;
  }
}
function beginRequest(id = null) {
  clearRequestHeartbeat();
  activeRequest = {
    index: ++requestCount,
    id,
    stage: 'emulation',
    capture_target: null,
    started_perf: performance.now(),
    finished_elapsed_ms: null,
    cdp: {
      pending_count: pending.size,
      pending_method: null,
      pending_id: null,
      last_sent_method: null,
      last_sent_id: null,
      last_completed_method: null,
      last_completed_id: null,
      last_completed_ms: null,
    },
    error_kind: null,
  };
  // Only stalled requests (>250ms) write heartbeats; fast frames do zero disk I/O.
  requestHeartbeat = setInterval(() => snapshot(), 250);
  requestHeartbeat.unref();
}
function requestStage(stage, captureTarget = null) {
  if (!activeRequest) return;
  activeRequest.stage = stage;
  activeRequest.capture_target = captureTarget;
}
function finishRequest() {
  clearRequestHeartbeat();
  if (!activeRequest) return;
  activeRequest.stage = 'complete';
  activeRequest.capture_target = null;
  activeRequest.finished_elapsed_ms = Math.round(performance.now() - activeRequest.started_perf);
}
function failRequest(error) {
  clearRequestHeartbeat();
  if (snapshotFrozen) return;
  // Never copy raw render/validation messages into the retained snapshot; they
  // can include authored scene or CSS values. Keep a controlled category only.
  const category = error?.diagnosticsKind
    || (chrome.exitCode !== null || chrome.signalCode !== null ? 'chrome_exited' : 'request_error');
  if (activeRequest && activeRequest.stage !== 'complete') {
    activeRequest.finished_elapsed_ms = Math.round(performance.now() - activeRequest.started_perf);
    activeRequest.error_kind = category;
  } else {
    startup.error_kind = category;
  }
  snapshot();
  snapshotFrozen = true;
}
function phase(name) {
  startup.phase = name;
  startup.milestones.push({phase: name, at_ms: Math.round(performance.now() - started)});
  snapshot();
}
chrome.once('error', error => { spawnError = error; snapshot(); });
chrome.once('exit', () => snapshot());
phase('debugging_port');
// A helper may inherit Chrome's stderr after the browser parent exits. The
// ChildProcess close event waits for that pipe and is not an exit signal.
const chromeExited = new Promise(resolve => {
  chrome.once('exit', resolve);
  // A failed spawn has no exit event and owns no process to terminate.
  chrome.once('error', resolve);
});
chrome.stderr.on('data', chunk => {
  chromeError = (chromeError + chunk.toString()).slice(-8192);
});
// Heartbeats retain current elapsed time/stderr if the outer caller expires.
const startupHeartbeat = setInterval(() => snapshot(), 250);
startupHeartbeat.unref();
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
let socket;
let nextId = 0;
const pending = new Map();
const pendingMeta = new Map();

function jsonAsciiLength(ch) {
  const cp = ch.codePointAt(0);
  if (cp > 0xffff) return 12;
  if (cp > 0x7f) return 6;
  return JSON.stringify(ch).length - 2;
}

function boundStderrTail(text, maxJsonChars = 256) {
  const chars = Array.from(text);
  let used = 0;
  let start = chars.length;
  while (start > 0) {
    const cost = jsonAsciiLength(chars[start - 1]);
    if (used + cost > maxJsonChars) break;
    used += cost;
    start--;
  }
  return chars.slice(start).join('').trim();
}

function startupError(reason) {
  const joined = chromeError.replace(/\0/g, '').trim()
    .split(/\r?\n/).map(line => line.trim()).filter(Boolean).slice(-2).join(' | ');
  const detail = boundStderrTail(joined, 256);
  return new Error(detail ? `${reason}: ${detail}` : reason);
}

async function waitForPort() {
  // A cold CI browser launch can take longer than warm scene measurements.
  for (let attempt = 0; attempt < 600; attempt++) {
    const path = join(profile, 'DevToolsActivePort');
    if (existsSync(path)) {
      const port = Number(readFileSync(path, 'utf8').split('\n')[0]);
      if (Number.isInteger(port) && port > 0 && port <= 65535) return port;
    }
    if (spawnError) throw startupError(`Chrome failed to spawn (${spawnError.code ?? spawnError.message})`);
    if (chrome.exitCode !== null || chrome.signalCode !== null) {
      throw startupError(`Chrome exited before opening a debugging port (exit=${chrome.exitCode}, signal=${chrome.signalCode})`);
    }
    await pause(50);
  }
  if (spawnError) throw startupError(`Chrome failed to spawn (${spawnError.code ?? spawnError.message})`);
  if (chrome.exitCode !== null || chrome.signalCode !== null) {
    throw startupError(`Chrome exited before opening a debugging port (exit=${chrome.exitCode}, signal=${chrome.signalCode})`);
  }
  throw startupError('Chrome did not open a debugging port within 30 seconds');
}

async function waitForTarget(port) {
  // Publishing DevToolsActivePort does not guarantee that discovery is already
  // accepting requests. Retry only this startup handshake, never a render.
  const deadline = Date.now() + 5000;
  let lastError = 'no page target yet';
  const discovery = startup.discovery;
  while (Date.now() < deadline) {
    if (chrome.exitCode !== null || chrome.signalCode !== null) {
      throw startupError(`Chrome exited before opening a page target (exit=${chrome.exitCode}, signal=${chrome.signalCode})`);
    }
    discovery.attempts++;
    let category = 'connection_errors';
    try {
      const response = await fetch(`http://127.0.0.1:${port}/json/list`, {
        signal: AbortSignal.timeout(Math.max(1, Math.min(500, deadline - Date.now()))),
      });
      category = response.ok ? 'invalid_responses' : 'http_errors';
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const pages = await response.json();
      if (!Array.isArray(pages)) throw new Error('invalid page target list');
      const target = pages.find(page => page?.type === 'page'
        && typeof page.webSocketDebuggerUrl === 'string' && page.webSocketDebuggerUrl);
      if (target) return target;
      discovery.empty_targets++;
      lastError = 'no page target yet';
    } catch (error) {
      discovery[category]++;
      lastError = error.cause?.code ? `${error.message} (${error.cause.code})` : error.message;
    }
    discovery.last_error = lastError.slice(0, 256);
    snapshot();
    const remaining = deadline - Date.now();
    if (remaining > 0) await pause(Math.min(50, remaining));
  }
  if (chrome.exitCode !== null || chrome.signalCode !== null) {
    throw startupError(`Chrome exited before opening a page target (exit=${chrome.exitCode}, signal=${chrome.signalCode})`);
  }
  throw startupError(`Chrome opened no page target within 5 seconds (${lastError})`);
}

function syncPendingCdp() {
  if (!activeRequest) return;
  activeRequest.cdp.pending_count = pending.size;
  const first = pendingMeta.entries().next();
  if (first.done) {
    activeRequest.cdp.pending_method = null;
    activeRequest.cdp.pending_id = null;
  } else {
    activeRequest.cdp.pending_id = first.value[0];
    activeRequest.cdp.pending_method = first.value[1].method;
  }
}
function onCdpSend(id, method) {
  pendingMeta.set(id, {method, started_perf: performance.now()});
  if (activeRequest) {
    activeRequest.cdp.last_sent_method = method;
    activeRequest.cdp.last_sent_id = id;
    syncPendingCdp();
  }
}

function send(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = ++nextId;
    pending.set(id, {resolve, reject});
    if (typeof onCdpSend === 'function') onCdpSend(id, method);
    socket.send(JSON.stringify({id, method, params}));
  });
}

async function evaluate(expression) {
  const response = await send('Runtime.evaluate', {
    expression, awaitPromise: true, returnByValue: true,
  });
  if (response.result?.exceptionDetails) {
    const detail = response.result.exceptionDetails;
    const err = new Error((detail.exception?.description || detail.text || 'browser evaluation failed').split('\n')[0]);
    err.diagnosticsKind = 'browser_evaluation_error';
    throw err;
  }
  return response.result.result.value;
}


// Keep the frozen benchmark's full-canvas captures independent of clipping.
const fullCanvasMasks = process.env.MOVIESTAR_SPATIAL_FULL_CANVAS_MASKS === '1';
let renderInstalled = false;
let cachedFontJson = null, cachedFontToken = null, fontSeq = 0;
const cachedImages = new Map();
let cachedImageChars = 0, imageSeq = 0;
const maxCachedImageChars = 32 * 1024 * 1024;
const maxCachedImages = 32;
const internalRequestFields = ['font_token', 'reset_image_cache', 'evict_image_tokens'];

function prepareWireRequest(request) {
  for (const field of internalRequestFields) {
    if (Object.hasOwn(request, field)) {
      const err = new Error(`unexpected internal wire field: ${field}`);
      err.diagnosticsKind = 'invalid_request';
      throw err;
    }
  }
  const referencedImages = new Set(), newImages = new Set();
  function inspectNodes(nodes) {
    for (const node of nodes ?? []) {
      if (node && typeof node === 'object' && Object.hasOwn(node, 'image_token')) {
        const err = new Error('unexpected internal wire field: image_token');
        err.diagnosticsKind = 'invalid_request';
        throw err;
      }
      if (typeof node?.image === 'string' && node.image.length > 1024
          && node.image.length <= maxCachedImageChars) {
        if (cachedImages.has(node.image)) referencedImages.add(node.image);
        else newImages.add(node.image);
      }
      if (node?.children?.length) inspectNodes(node.children);
    }
  }
  inspectNodes(request.nodes);

  let changed = false, resetImages = false, pendingFont = null;
  const pendingImages = [], requestImages = new Map();
  let wireFonts = request.fonts, fontToken;
  if (Array.isArray(request.fonts) && request.fonts.length > 0) {
    const fontJson = JSON.stringify(request.fonts);
    if (fontJson.length > 1024) {
      changed = true;
      if (cachedFontJson === fontJson) {
        wireFonts = undefined;
        fontToken = cachedFontToken;
      } else {
        fontToken = 'f' + (++fontSeq);
        pendingFont = {json: fontJson, token: fontToken};
      }
    }
  }

  // Keep images referenced by the current request pinned to their existing
  // tokens; evict only unreferenced entries when doing so fits a new image.
  const unreferenced = [];
  let unreferencedChars = 0;
  for (const img of cachedImages.keys()) {
    if (!referencedImages.has(img)) {
      unreferenced.push(img);
      unreferencedChars += img.length;
    }
  }
  let simChars = cachedImageChars, simCount = cachedImages.size;
  let unreferencedCount = unreferenced.length, evictIdx = 0;
  const evictedImages = [], admittedImages = new Set();
  for (const img of newImages) {
    if (simChars - unreferencedChars + img.length > maxCachedImageChars
        || simCount - unreferencedCount + 1 > maxCachedImages) {
      continue;
    }
    while (simChars + img.length > maxCachedImageChars || simCount + 1 > maxCachedImages) {
      const victim = unreferenced[evictIdx++];
      evictedImages.push(victim);
      simChars -= victim.length;
      simCount--;
      unreferencedChars -= victim.length;
      unreferencedCount--;
    }
    admittedImages.add(img);
    simChars += img.length;
    simCount++;
  }
  let evictImageTokens = null;
  if (evictedImages.length > 0) {
    changed = true;
    if (evictedImages.length === cachedImages.size) {
      resetImages = true;
    } else {
      evictImageTokens = evictedImages.map(img => cachedImages.get(img));
    }
  }

  function mapNodes(nodes) {
    if (!Array.isArray(nodes) || !nodes.length) return nodes;
    let listChanged = false;
    const mapped = nodes.map(node => {
      let nextNode = node;
      if (typeof node.image === 'string' && node.image.length > 1024
          && node.image.length <= maxCachedImageChars) {
        let token = cachedImages.get(node.image);
        if (token) {
          const copy = {...nextNode, image_token: token};
          delete copy.image;
          nextNode = copy;
        } else if (requestImages.has(node.image)) {
          const copy = {...nextNode, image_token: requestImages.get(node.image)};
          delete copy.image;
          nextNode = copy;
        } else if (admittedImages.has(node.image)) {
          token = 'i' + (++imageSeq);
          requestImages.set(node.image, token);
          pendingImages.push([node.image, token]);
          nextNode = {...nextNode, image_token: token};
        }
      }
      if (node.children?.length) {
        const nextChildren = mapNodes(node.children);
        if (nextChildren !== node.children) nextNode = {...nextNode, children: nextChildren};
      }
      if (nextNode !== node) listChanged = true;
      return nextNode;
    });
    return listChanged ? mapped : nodes;
  }
  const wireNodes = mapNodes(request.nodes);
  if (wireNodes !== request.nodes) changed = true;
  const commit = () => {
    if (pendingFont) {
      cachedFontJson = pendingFont.json;
      cachedFontToken = pendingFont.token;
    }
    for (const img of evictedImages) {
      cachedImages.delete(img);
      cachedImageChars -= img.length;
    }
    for (const img of referencedImages) {
      const tok = cachedImages.get(img);
      if (tok !== undefined) {
        cachedImages.delete(img);
        cachedImages.set(img, tok);
      }
    }
    for (const [img, tok] of pendingImages) {
      cachedImages.set(img, tok);
      cachedImageChars += img.length;
    }
  };
  if (!changed) return {wireRequest: request, commit};
  const wireRequest = {...request, nodes: wireNodes};
  if (wireFonts === undefined) delete wireRequest.fonts;
  if (fontToken) wireRequest.font_token = fontToken;
  if (resetImages) wireRequest.reset_image_cache = true;
  if (evictImageTokens) wireRequest.evict_image_tokens = evictImageTokens;
  return {wireRequest, commit};
}

async function renderRequest(request) {
  const mark = typeof requestStage === 'function' ? requestStage : () => {};
  mark('emulation');
  await send('Emulation.setDeviceMetricsOverride', {
    width: request.canvas.width, height: request.canvas.height,
    deviceScaleFactor: 1, mobile: false,
  });
  mark('render');
  const {wireRequest, commit} = prepareWireRequest(request);
  const fnExpr = renderInstalled ? 'globalThis.moviestarRender' : `(globalThis.moviestarRender = ${render.toString()})`;
  const measured = await evaluate(`(${fnExpr})(${JSON.stringify(wireRequest)})`);
  renderInstalled = true;
  commit();
  // Measure at authored CSS dimensions, then scale paint without reflowing
  // captions, responsive layouts or crops. Reports stay in logical coordinates.
  if (request.raster_canvas) {
    const {width,height}=request.raster_canvas;
    if (!Number.isInteger(width)||!Number.isInteger(height)||width<=0||height<=0||width>request.canvas.width||height>request.canvas.height) {
      const err = new Error('invalid preview raster dimensions');
      err.diagnosticsKind = 'invalid_request';
      throw err;
    }
    mark('raster_scale');
    await evaluate(`document.body.style.transformOrigin='0 0';document.body.style.transform='scale(${width/request.canvas.width},${height/request.canvas.height})'`);
  }
  const defaultClip = request.raster_canvas ? {x: 0, y: 0, ...request.raster_canvas, scale: 1} : undefined;
  async function capture(path, target, clip = defaultClip) {
    if (request.paint_dir) {
      mark('repaint', target);
      await evaluate('window.moviestarRepaint()');
    }
    mark('screenshot', target);
    const screenshot = await send('Page.captureScreenshot', {
      format: 'png', captureBeyondViewport: false, fromSurface: true,
      ...(clip ? {clip} : {}),
    });
    writeFileSync(path, Buffer.from(screenshot.result.data, 'base64'));
  }
  if (request.paint_dir) {
    await capture(join(request.paint_dir, 'base.png'), 'base');
    const raster = request.raster_canvas ?? request.canvas;
    const sx = raster.width / request.canvas.width, sy = raster.height / request.canvas.height;
    for (const plane of measured.video_planes) {
      const box = plane.clip ?? plane.rect;
      let planeClip = defaultClip;
      if (!fullCanvasMasks && box) {
        const left = Math.max(0, Math.floor(box.x * sx));
        const top = Math.max(0, Math.floor(box.y * sy));
        const right = Math.min(raster.width, Math.ceil((box.x + box.width) * sx));
        const bottom = Math.min(raster.height, Math.ceil((box.y + box.height) * sy));
        if (right <= left || bottom <= top) {
          plane.raster_clip = [0, 0, 0, 0];
          continue;
        }
        plane.raster_clip = [left, top, right, bottom];
        planeClip = {x: left, y: top, width: right - left, height: bottom - top, scale: 1};
      }
      mark('video_view', 'video_white');
      await evaluate(`window.moviestarVideoView(${JSON.stringify(plane.id)}, 'white')`);
      await capture(join(request.paint_dir, `${plane.id}-white.png`), 'video_white', planeClip);
      mark('video_view', 'black');
      await evaluate("window.moviestarVideoView(null, 'black')");
    }
    if (request.reference_path) {
      mark('video_view', 'reference');
      await evaluate("window.moviestarVideoView(null, 'reference')");
      await capture(request.reference_path, 'reference');
    }
    if (request.layout_output_path) {
      mark('label_view', 'layout');
      await evaluate('window.moviestarLabelView()');
      await capture(request.layout_output_path, 'layout');
    }
  } else if (request.output_path) {
    await capture(request.output_path, 'output');
  }
  return measured;
}

async function withDeadline(operation) {
  // The Python caller enforces the complete request budget. This independent
  // bound also releases Chrome if that caller disappears during a CDP wait.
  let timer;
  try {
    return await Promise.race([
      Promise.resolve().then(operation),
      new Promise((resolve, reject) => {
        timer = setTimeout(() => {
          const err = new Error('browser operation timed out after 60 seconds');
          err.diagnosticsKind = 'request_timeout';
          reject(err);
        }, 60000);
      }),
    ]);
  } finally {
    clearTimeout(timer);
  }
}

try {
  await withDeadline(async () => {
    if (Number(process.versions.node.split('.')[0]) < 22 || !globalThis.WebSocket) {
      throw new Error('Node.js 22 or newer is required');
    }
    const port = await waitForPort();
    phase('page_discovery');
    const target = await waitForTarget(port);
    phase('websocket');
    socket = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => {
      socket.addEventListener('open', resolve, {once: true});
      socket.addEventListener('error', reject, {once: true});
    });
    socket.addEventListener('message', event => {
      const message = JSON.parse(event.data);
      const waiter = pending.get(message.id);
      if (!waiter) return;
      pending.delete(message.id);
      const meta = pendingMeta.get(message.id);
      pendingMeta.delete(message.id);
      if (activeRequest && meta) {
        activeRequest.cdp.last_completed_method = meta.method;
        activeRequest.cdp.last_completed_id = message.id;
        activeRequest.cdp.last_completed_ms = Math.round(performance.now() - meta.started_perf);
        syncPendingCdp();
      }
      if (message.error) {
        const err = new Error(message.error.message);
        err.diagnosticsKind = 'cdp_protocol_error';
        waiter.reject(err);
      } else {
        waiter.resolve(message);
      }
    });
    const rejectPending = () => {
      for (const waiter of pending.values()) {
        const err = new Error('Chrome debugging connection closed');
        err.diagnosticsKind = 'cdp_connection_closed';
        waiter.reject(err);
      }
      pending.clear();
      pendingMeta.clear();
      syncPendingCdp();
    };
    socket.addEventListener('close', rejectPending);
    socket.addEventListener('error', rejectPending);
    phase('page_enable');
    await send('Page.enable');
    phase('runtime_enable');
    await send('Runtime.enable');
    phase('ready');
    startupReady = true;
    clearInterval(startupHeartbeat);
  });
  if (sessionMode) {
    for await (const line of requestIterator) {
      let envelope;
      try {
        try {
          envelope = JSON.parse(line);
        } catch (parseError) {
          parseError.diagnosticsKind = 'invalid_request';
          throw parseError;
        }
        if (!Number.isInteger(envelope.id) || !envelope.request) {
          const err = new Error('invalid browser session request');
          err.diagnosticsKind = 'invalid_request';
          throw err;
        }
        beginRequest(envelope.id);
        const result = await withDeadline(() => renderRequest(envelope.request));
        finishRequest();
        process.stdout.write(JSON.stringify({id: envelope.id, result}) + '\n');
      } catch (error) {
        failRequest(error);
        process.stdout.write(JSON.stringify({id: envelope?.id, error: error.message}) + '\n');
        process.exitCode = 1;
        break;
      }
    }
  } else {
    beginRequest(null);
    const result = await withDeadline(() => renderRequest(request));
    finishRequest();
    process.stdout.write(JSON.stringify(result));
  }
} catch (error) {
  const message = error?.message || String(error);
  if (!snapshotFrozen) {
    if (startupReady && activeRequest) {
      failRequest(error);
    } else {
      startup.error = message.slice(0, 512);
      snapshot();
      snapshotFrozen = true;
    }
  }
  process.stderr.write(`${message}\n`);
  process.exitCode = 1;
} finally {
  clearInterval(startupHeartbeat);
  clearRequestHeartbeat();
  requests?.close();
  if (sessionMode) process.stdin.pause();
  // Only track shutdown when startup and requests succeeded; primary failures stay frozen.
  if (!snapshotFrozen && startupReady) {
    shutdownState = {
      stage: 'stop_browser',
      started_perf: performance.now(),
      finished_elapsed_ms: null,
      graceful_close: null,
      profile_removed: false,
      error: null,
    };
    shutdownHeartbeat = setInterval(() => snapshot(), 250);
    shutdownHeartbeat.unref();
  } else {
    snapshotFrozen = true;
  }
  const cleanupChild = spawnError ? {pid: null, exitCode: 1, signalCode: null, stderr: chrome.stderr} : chrome;
  const cleanupError = await stopBrowser(cleanupChild, chromeExited, profile, undefined,
    socket?.readyState === WebSocket.OPEN ? () => send('Browser.close') : undefined,
    {onDiagnostics: diag => {
      if (!shutdownState) return;
      shutdownState.graceful_close = diag.graceful_close;
      shutdownState.profile_removed = diag.profile_removed;
    }});
  clearShutdownHeartbeat();
  if (shutdownState) {
    shutdownState.finished_elapsed_ms = Math.round(performance.now() - shutdownState.started_perf);
    if (cleanupError) {
      shutdownState.stage = 'failed';
      shutdownState.error = cleanupError.message.slice(0, 512);
      snapshot();
    }
  }
  snapshotFrozen = true;
  try { socket?.close(); } catch {}
  if (cleanupError && !process.exitCode) {
    process.stderr.write(`Chrome profile cleanup failed: ${cleanupError.message}\n`);
    process.exitCode = 1;
  }
}
