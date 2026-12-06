"""Bounded startup evidence kept outside the disposable Chrome profile."""
from pathlib import Path
import json
import shutil
from tempfile import mkdtemp


class StartupDiagnostics:
    def __init__(self):
        self.directory = None
        self.path = None
        try:
            # Preview workers deliberately point TMPDIR at disposable request
            # storage. Failure evidence must survive that supervisor's cleanup.
            root = Path.home() / '.moviestar' / 'diagnostics' / 'startup'
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.directory = Path(mkdtemp(prefix='moviestar-startup-', dir=root))
            self.path = self.directory / 'startup.json'
            self.path.write_text(json.dumps({'phase': 'driver_spawn'}))
        except OSError:
            self.discard()
            self.path = None

    @property
    def argument(self):
        return '--startup-diagnostics=' + (str(self.path) if self.path else '')

    def discard(self):
        if self.directory is not None:
            shutil.rmtree(self.directory, ignore_errors=True)

    def failure_detail(self):
        if self.path is None:
            return '; startup diagnostics unavailable'
        # Never replace the original failure with an observer/read/parse error.
        try:
            with self.path.open('rb') as source:
                raw = source.read(32769)
            data = json.loads(raw) if len(raw) <= 32768 else {}
            phase = str(data.get('phase', 'unknown'))[:80]
            elapsed = str(data.get('elapsed_ms', 'unknown'))[:40]
            stderr = str(data.get('stderr_tail', ''))[-2048:].strip()
            detail = f'; startup phase={phase}, elapsed_ms={elapsed}'
            if stderr:
                detail += '; Chrome stderr: ' + stderr
        except (OSError, ValueError, TypeError, AttributeError):
            detail = '; startup evidence unavailable'
        return detail + f'; startup diagnostics: {self.path}'
