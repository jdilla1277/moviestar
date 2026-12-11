# Installation profiles

Moviestar requires Python 3.10 or newer. Choose dependencies for the work you
intend to run; installing the package does not connect an account or run a model.

| Task | Install | Other requirements |
| --- | --- | --- |
| Account and Cloud project metadata | `python -m pip install moviestar` | Approved account connection and an enabled service for remote operations |
| Local editing with supplied captions or no transcription | `python -m pip install moviestar` | FFmpeg and ffprobe on PATH; use `load --captions FILE.vtt` or `load --no-transcribe` |
| Spatial scene rendering and local preview | `python -m pip install 'moviestar[spatial]'` | FFmpeg/ffprobe, Node.js 22+ and Chrome; no speech model required |
| Local speech recognition | `python -m pip install 'moviestar[transcribe]'` | FFmpeg/ffprobe; model download on first use or a pre-warmed cache |
| Speaker diarization | `python -m pip install 'moviestar[diarize]'` | Includes transcription dependencies; additional model/provider access may be needed |
| Fetch captions from a video page | `python -m pip install 'moviestar[url-captions]'` | FFmpeg/ffprobe for local media work; no Whisper needed for a captions-only import |
| Local on-screen text OCR (`screenshot --ocr`, `inspect --ocr`) | `python -m pip install moviestar` | FFmpeg/ffprobe plus Tesseract OCR with English data (`brew install tesseract` on macOS, `apt-get install tesseract-ocr tesseract-ocr-eng` on Ubuntu/Debian); check with `moviestar doctor` |

Extras combine. For spatial editing with local speech recognition, use
`python -m pip install 'moviestar[spatial,transcribe]'`. Add `url-captions`
when fetching caption tracks from video pages.

The base package excludes faster-whisper, PyAV, NumPy, CTranslate2, ONNX Runtime, and
Whisper model downloads. Account commands and the Cloud metadata journey run
without FFmpeg or ffprobe. A lightweight client installation does not enable
unsupported operations on the remote service; inspect `moviestar cloud capabilities`.

For local speech recognition, `load` still transcribes by default. Without the
extra, `load`, `retranscribe`, and `models pull` return structured installation
guidance when speech recognition is needed, before replacing a workspace or
downloading a model. Videos with no audio stream load without the extra,
including with `--no-download`; dry-run reports the same `no_audio` skip. If any
input in a multi-source load needs speech recognition, the dependency check
still runs before the workspace changes. Use supplied captions or skip
transcription deliberately; the CLI does not silently change your requested
editing workflow. Transcription ranges on inputs with audio still require the
extra.

With the transcription extra installed, `load --no-download` and
`retranscribe --no-download` run the existing channel and speech checks before
requiring a cached Whisper model. Audio with no detected speech produces an
empty transcript and a `no_speech_in_audio` warning without loading or
downloading Whisper. Inputs with speech still require a cached model; the
structured error occurs before changing a workspace or transcript, including
multi-source loads and `load --force` / `--add`. The successful no-speech result
is reused, so audio is decoded and checked once per source or requested window.
`--no-speech-check` bypasses detection and always requires the model. These
checks need the transcription extra even for a silent audio track; a video
with no audio stream remains a separate path that works with the base package.
`load --dry-run` only probes metadata and reports a possible model download;
it does not decode audio or run speech detection.

The `spatial` extra supplies PyAV and NumPy for local composition and native
preview preparation; it does not install Whisper. The base CLI can still
author/read spatial documents without those libraries. Rendering without the
extra returns an installation hint. Chrome and Node.js are separate system
requirements. Upgrades do not enable spatial scenes on the Cloud service.

Run `moviestar doctor` to check local media requirements. Its FFmpeg diagnostics
do not determine whether account and Cloud metadata commands can run.

## CPU transcription tuning

Local transcription uses faster-whisper on CPU with INT8 computation. Both
`load` and `retranscribe` accept `--transcribe-threads N`, a positive integer
with a default of 4. This controls inference threads, not FFmpeg threads or the
number of independent transcription jobs. For example:

```sh
moviestar load recording.mp4 --transcribe-threads 2
moviestar retranscribe --range 00:10:00 00:12:00 --transcribe-threads 2
```

More threads can be slower, especially with other jobs running. Compare the
same model and input on your machine; omitting the option restores the default.
The option does not select a smaller model, enable a GPU, or upload audio.
For each source, multiple requested windows in one command reuse one lazily
loaded model; each window keeps its own decoding context and original-source
timestamps.
Jobs with no detected speech still skip model loading.

## Existing installations

Starting with v0.8.1, local transcription is an optional extra; see the
[v0.8.1 migration notes](releases/v0.8.1.md). Previously the base package
included local transcription. For new environments that need the same behavior,
install `moviestar[transcribe]` explicitly. The existing `av<19` compatibility
constraint is preserved in the transcription and diarization extras.

An upgrade does not uninstall dependencies already present in an environment.
To get a minimal installation, create a new virtual environment and install the
base package normally. Avoid removing shared libraries from an environment used
by other tools. No model runs or downloads merely because you add an extra;
model use remains explicit through local transcription or `models pull`.

Moviestar defaults ONNX Runtime's
[`ORT_DISABLE_TELEMETRY`](https://github.com/microsoft/onnxruntime/blob/v1.31.1/docs/Privacy.md#disabling-telemetry)
to `1` before
loading the local speech dependencies. This prevents its native telemetry
uploader from starting and potentially hanging during process shutdown after
transcription finishes. It does not change inference settings or model
downloads. An explicit value already set by the caller is preserved; changing
the setting after ONNX Runtime has initialized cannot stop an existing uploader.

For a source checkout used to develop or run the complete test suite:

```sh
python -m pip install -e './app[spatial,transcribe]' pytest
bin/preflight
```

Continue with [account connection](accounts.md), [Cloud projects](cloud-projects.md),
or the [first local edit](getting-started.md).
