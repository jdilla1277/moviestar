# Installation guidance

Do not change the user's Python environment or install a large dependency
without permission. Prefer a dedicated virtual environment for the editing
task.

Moviestar needs Python 3.10 or newer. Local media operations also need
`ffmpeg` and `ffprobe`; account and Cloud metadata commands do not. If FFmpeg is
missing, identify the platform package-manager command and ask the user before
installing it.

Install the current Moviestar release from PyPI:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install moviestar
# Add local speech recognition when the task needs it:
python -m pip install 'moviestar[transcribe]'
```

### Enable a requested feature on an existing install

For Scene Composer, local spatial rendering, or local spatial preview, use
the Python environment that runs the CLI. Check its Moviestar version first:

```bash
python -m moviestar --version
```

For an unpinned 0.8.6 install, upgrade to the 0.9.0 release with Scene
Composer support:

```bash
python -m pip install 'moviestar[spatial]==0.9.0'
```

An extras-only install can leave 0.8.6 in place and still exit successfully.
For a supported release that already has Scene Composer commands (0.9.0 or
later), add only the missing libraries in the same environment:

```bash
python -m pip install 'moviestar[spatial]'
```

Honor explicit pins. Use `moviestar[spatial]==VERSION` for a compatible pinned
release. If the pinned release lacks Scene Composer, explain the incompatibility
and ask before changing the pin. Use `moviestar[spatial,transcribe]` with the
same version selection when the workflow also needs local speech recognition.

Check both the command and the libraries before retrying the requested edit:

```bash
python -m moviestar --version
python -m moviestar composition model layouts
python -c 'import av, numpy'
```

A ready `doctor` result covers FFmpeg readiness, not the Python imports, Node,
or Chrome. Before spending time on a full export, render a representative
still or short window. If setup is permitted, resolve missing dependencies and
continue the requested workflow. If an installation needs permission, give
the user the exact command and resume after setup.

Confirm that `moviestar --version` reports v0.7.0 or newer before using v0.7
commands.

The base installation can edit with supplied `--captions FILE.vtt` or
`--no-transcribe`. The `transcribe` extra is required for speech recognition,
including `retranscribe --range` and `models pull`; `diarize` includes it.
Upgrading an existing environment keeps already installed transcription
dependencies; a new environment needs the extra explicitly.

Spatial rendering also requires Node.js 22+ and Chrome or chrome-headless-shell.
The `spatial` extra installs PyAV/NumPy, not a speech model; extras can combine
as `moviestar[spatial,transcribe]`. If an agent sandbox blocks Chrome startup or
local preview server binding, request approval for the specific command or
give the user the command to run in Terminal. Do not disable Chrome sandboxing
as a workaround.

Run `moviestar doctor` before local media work. Treat blocked features in its JSON
response as setup failures to resolve or report before editing. Whisper models
download on first transcription; use `moviestar models pull MODEL` only after
the user approves the download, or use an already cached model. `--no-download`
guarantees a hermetic load.
