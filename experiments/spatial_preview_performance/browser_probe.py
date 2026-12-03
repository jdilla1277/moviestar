"""Opt-in diagnostic copy of the installed browser driver; no package edits.

Only fixed-size aggregate counters cross the diagnostic boundary. Request/node
contents, filenames, pixels, and CDP payloads are never recorded in the report.
"""
from hashlib import sha256
import json
from pathlib import Path


JS_METRICS = r'''
// Browser probe aggregates: fixed labels, no per-frame samples or payloads.
const probe = {schema_version: 1, requests: 0, failures: 0, stages: {}, canvas: null};
let probeWriteErrorReported = false;
function probeRecord(name, start) {
  const elapsed = performance.now() - start;
  const row = probe.stages[name] ||= {calls: 0, total_ms: 0, max_ms: 0};
  row.calls++; row.total_ms += elapsed; row.max_ms = Math.max(row.max_ms, elapsed);
}
function probeLabel(method, params) {
  if (method === 'Page.captureScreenshot') return 'screenshot';
  if (method === 'Emulation.setDeviceMetricsOverride') return 'viewport';
  if (method !== 'Runtime.evaluate') return 'other_cdp';
  const expression = params.expression || '';
  if (expression === 'window.moviestarRepaint()') return 'repaint_wait';
  if (expression.startsWith('window.moviestarVideoView(')) return 'video_view';
  if (expression === 'window.moviestarLabelView()') return 'label_view';
  return 'layout_evaluate';
}
async function send(method, params = {}) {
  const start = performance.now();
  try { return await probeSend(method, params); }
  finally { probeRecord(probeLabel(method, params), start); }
}
function probeWriteCapture(path, screenshot) {
  const start = performance.now();
  try { writeFileSync(path, Buffer.from(screenshot.result.data, 'base64')); }
  finally { probeRecord('capture_decode_write', start); }
}
async function renderRequest(request) {
  probe.requests++; probe.canvas = {width: request.canvas.width, height: request.canvas.height};
  const start = performance.now();
  try { return await probeRenderRequest(request); }
  catch (error) { probe.failures++; throw error; }
  finally {
    probeRecord('request', start);
    const reportStart = performance.now();
    try { writeFileSync(probeReportPath, JSON.stringify(probe)); }
    catch (error) {
      if (!probeWriteErrorReported) process.stderr.write('Browser probe report write failed\n');
      probeWriteErrorReported = true;
    }
    finally { probeRecord('report_write', reportStart); }
  }
}
'''


def instrument_driver(source, package, report_path):
    """Fail closed on unknown source; keep actual CDP operations unmodified."""
    replacements = [
        ("'./spatial_dom.mjs'", json.dumps((package/'spatial_dom.mjs').as_uri())),
        ("'./spatial_browser_lifecycle.mjs'", json.dumps((package/'spatial_browser_lifecycle.mjs').as_uri())),
        ('function send(method, params = {}) {', 'function probeSend(method, params = {}) {'),
        ('async function renderRequest(request) {', 'async function probeRenderRequest(request) {'),
        ("writeFileSync(path, Buffer.from(screenshot.result.data, 'base64'));", 'probeWriteCapture(path, screenshot);'),
    ]
    for old, new in replacements:
        if source.count(old) != 1:
            raise ValueError(f'unsupported browser driver: expected one {old!r}')
        source = source.replace(old, new, 1)
    # Helpers use existing imports; local file imports resolve to the original
    # installed implementation, not a second checkout's DOM/lifecycle code.
    marker = 'function probeSend('
    return source.replace(marker, JS_METRICS + '\nconst probeReportPath = '
                          + json.dumps(str(report_path)) + ';\n' + marker, 1)


def paint_key_reasons(cache, request):
    """Describe real eligibility without changing admission or cache state.

    Flags can overlap. These describe key rejection, not every possible cache
    miss (visual changes, first request, budgets or diagnostics).
    """
    if cache.key(request) is not None:
        return ['eligible']
    flags = set()
    def visit(nodes):
        for node in nodes:
            for name in ('motion', 'media_motion'):
                if node.get(name):
                    flags.add(name)
            for name in ('raster_image', 'reference_image'):
                if node.get('video', {}).get(name):
                    flags.add(name)
            visit(node.get('children', []))
    visit(request.get('nodes', []))
    return sorted(flags) or ['other_ineligible']


class BrowserProbe:
    """Redirect only this experiment worker's lazy browser launch."""
    def __init__(self, folder):
        self.folder = Path(folder)

    def install(self):
        from moviestar import spatial_session
        self.session = spatial_session
        self.original_files = spatial_session.files
        package = Path(str(self.original_files('moviestar'))).resolve()
        source = (package/'spatial_browser.mjs').read_text()
        self.driver = self.folder/'browser-probe.mjs'
        self.report_path = self.folder/'browser-stages.json'
        patched = instrument_driver(source, package, self.report_path)
        self.driver.write_text(patched)
        original_files, driver = self.original_files, self.driver
        class Resources:
            def __init__(self, original):
                self.original = original
            def joinpath(self, name):
                return driver if name == 'spatial_browser.mjs' else self.original.joinpath(name)
        spatial_session.files = lambda package: Resources(original_files(package))
        self.manifest = {'source_driver_sha256': sha256(source.encode()).hexdigest(),
                         'instrumented_driver_sha256': sha256(patched.encode()).hexdigest()}

    def close(self):
        self.session.files = self.original_files

    def report(self):
        return {**self.manifest, 'browser': json.loads(self.report_path.read_text())
                if self.report_path.exists() else None}
