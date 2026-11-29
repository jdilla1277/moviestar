// Stop the owned browser before removing its profile. Cleanup reports its own
// error so a caller can preserve an earlier startup or rendering failure.
import {rmSync, readFileSync} from 'node:fs';

export function inspectOwnedProcess(pid) {
  if (process.platform !== 'linux') return {available: false, reason: 'non_linux'};
  if (!Number.isInteger(pid) || pid <= 0) return {available: false, reason: 'no_pid'};
  try {
    const stat = readFileSync(`/proc/${pid}/stat`, 'utf8');
    // comm may contain spaces and closing parentheses; fields start after its last ')'.
    const fields = stat.slice(stat.lastIndexOf(')') + 2).trim().split(/\s+/);
    const status = readFileSync(`/proc/${pid}/status`, 'utf8');
    const signals = {};
    for (const name of ['SigPnd', 'ShdPnd', 'SigBlk', 'SigIgn', 'SigCgt', 'Threads']) {
      const line = status.split('\n').find(value => value.startsWith(name + ':'));
      if (line) signals[name] = line.slice(name.length + 1).trim();
    }
    return {pid, state: fields[0], parent_pid: Number(fields[1]),
      process_group: Number(fields[2]), start_time_ticks: fields[19], ...signals};
  } catch (error) {
    return {pid, available: false, read_error: error.code ?? error.name};
  }
}

export async function stopBrowser(child, exited, profile, removeProfile = rmSync, requestClose,
  {inspectProcess = inspectOwnedProcess, onDiagnostics} = {}) {
  const started = performance.now();
  const snapshot = () => {
    try { return inspectProcess(child.pid); }
    catch (error) { return {available: false, read_error: error.code ?? error.name}; }
  };
  const diagnostics = {pid: child.pid ?? null, platform: process.platform, node: process.version,
    initial_process: snapshot(), graceful_close: 'not_requested', exit_observed: null,
    signals: [], waits: [], profile_removed: false};
  // The existing owner promise represents 'exit', not pipe closure or a CDP reply.
  const observedExit = exited.then(() => {
    diagnostics.exit_observed = {at_ms: performance.now() - started,
      exit_code: child.exitCode, signal_code: child.signalCode};
  });
  function signal(name) {
    const sent = child.kill(name);
    diagnostics.signals.push({signal: name, sent, at_ms: performance.now() - started, process: snapshot()});
  }
  function finish() {
    Object.assign(diagnostics, {elapsed_ms: performance.now() - started,
      exit_code: child.exitCode, signal_code: child.signalCode, process: snapshot()});
    try { onDiagnostics?.(diagnostics); } catch {} // Observers cannot alter cleanup outcomes.
  }
  async function waitForExit(milliseconds) {
    let timer;
    const before = performance.now();
    try {
      const wake = await Promise.race([observedExit.then(() => 'exit'), new Promise(resolve => {
        timer = setTimeout(() => resolve('deadline'), milliseconds);
      })]);
      diagnostics.waits.push({budget_ms: milliseconds, elapsed_ms: performance.now() - before, wake});
    } finally {
      clearTimeout(timer);
    }
  }
  const deadline = performance.now() + 2000;
  if (requestClose && child.exitCode === null && child.signalCode === null) {
    // Browser.close lets Chrome drain profile writers before its parent exits.
    // A reply is not an exit acknowledgement. Wait for exit, bounded inside
    // the existing two-second termination budget, then retain forced fallback.
    diagnostics.graceful_close = 'pending';
    Promise.resolve().then(requestClose).then(
      () => { diagnostics.graceful_close = 'fulfilled'; },
      () => { diagnostics.graceful_close = 'rejected'; });
    await waitForExit(500);
  }
  if (child.exitCode === null && child.signalCode === null) signal('SIGTERM');
  await waitForExit(Math.max(0, deadline - performance.now()));
  if (child.exitCode === null && child.signalCode === null) {
    signal('SIGKILL');
    await waitForExit(1000);
  }
  if (child.exitCode === null && child.signalCode === null) {
    diagnostics.owner_process = inspectOwnedProcess(process.pid);
    finish();
    const error = new Error('Chrome did not exit after SIGKILL; shutdown=' + JSON.stringify(diagnostics));
    error.diagnostics = diagnostics;
    return error;
  }
  // Stop reading the captured pipe after its owner exits. Otherwise an inherited
  // helper descriptor can keep Node alive until the Python shutdown watchdog
  // fires. The Python owner reaps remaining descendants in its process group.
  child.stderr?.destroy();
  try {
    removeProfile(profile, {recursive: true, force: true, maxRetries: 3, retryDelay: 100});
    diagnostics.profile_removed = true;
    finish();
    return null;
  } catch (error) {
    finish();
    return error;
  }
}
