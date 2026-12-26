# Moviestar documentation

Moviestar is a deterministic, non-destructive video editing CLI designed for
AI agents. Start with the path that matches your task:

- [Installation profiles](installation.md) — choose the base CLI, local
  transcription, supplied captions, or diarization.
- [Getting started](getting-started.md) — install Moviestar and produce a
  first verified edit.
- [Sharing with Moviestar](sharing-guide.md) — ask your agent to share a finished
  video, email its link, and manage access.
- [Leaving feedback](feedback-guide.md) — write a report with your agent, review
  what it contains, and send it to the Moviestar team.
- [Agent guide](agent-guide.md) — understand project state, time spaces,
  structured output, composition, and verification.
- [Transcription and repair](../plugins/moviestar/skills/moviestar/references/transcription.md)
  — choose a local model, correct names, repair one passage, or import timed captions.
- [Review exports](review-exports.md) — create a 720p rendition while preserving
  authored composition and typography.
- [Incremental export](spatial-model.md#incremental-export) — reuse unchanged
  scenes, inspect cache activity, or render from scratch.
- [Review evidence](review-evidence.md) — keep artifact-bound technical, source,
  visual, motion, and listening judgments separate, with coverage and staleness.
- [Caption timing audit](caption-audit.md) — inspect text visibility intervals,
  short flashes, connector-only candidates, and optional proof frames.
- [Install the Moviestar skill](install-skill.md) — add the GitHub-distributed
  Codex plugin or copy the portable skill to another compatible agent.
- [Skill validation](skill-validation.md) — review the scaffold, installation,
  and source-blind editing evidence.
- [CI media setup](ci-media-setup.md) — Ubuntu FFmpeg package provenance,
  verified download caching, setup deadlines and failure-path checks.
- [v0.9.0 release notes](releases/v0.9.0.md) — editable spatial scenes, responsive layouts and local preview.
- [v0.8.6 release notes](releases/v0.8.6.md) — reliable cut boundaries, consistent
  caption colors, bounded loudness reads and expanded Cloud workflows.
- [v0.8.5 release notes](releases/v0.8.5.md) — truthful frame clocks, complete
  picture endings, saved Cloud edits and bounded verified delivery.
- [v0.8.4 release notes](releases/v0.8.4.md) — local editing fixes, expanded
  Cloud preview inspection and asset workflows, account-linked feedback and agent guidance.
- [v0.8.2 release notes](releases/v0.8.2.md) — audio timing, scene exports,
  font-aware wrapping, and canvas undo fixes.
- [v0.8.1 release notes](releases/v0.8.1.md) — audio/font fixes, review exports
  and evidence, sharing improvements, and lightweight installation profiles.
- [v0.8.0 release notes](releases/v0.8.0.md) — private uploads, agent-directed
  sharing, recipient downloads, and hosted-video deletion.
- [v0.7.1 release notes](releases/v0.7.1.md) — the transcription fix for new
  installations.
- [v0.7.0 release notes](releases/v0.7.0.md) — preview the first open-source
  release and its upgrade notes.
- [Overlay font metrics](font-metrics.md) — font-aware wrapping, ink overhang,
  and the limits of estimated bounds.
- [Complete command guide](../app/README.md) — browse every command family and
  feature.

The CLI's built-in help is the authoritative command reference. Run
`moviestar --help`, then `moviestar COMMAND --help` or nested help such as
`moviestar scenes motion --help` before using an unfamiliar surface.

- [Accounts from the CLI](accounts.md) — terminal email verification, signup, age and terms consent, and revocable installation approval.
- [Personal API keys and remote MCP](api-keys.md) — create a key on the website and authenticate a developer-controlled MCP client.
- [Account usage and Activity](account-usage.md) — storage, monthly Cloud allowance,
  task history and support links through CLI, HTTP and hosted MCP.
- [Account assets](account-assets.md) — upload private video, audio, image and
  caption/transcript originals with your approved CLI installation.
- [Cloud asset storyboards](cloud-storyboard.md) — labeled contact sheets and durable private image retrieval.
- [Cloud visual activity](cloud-activity.md) — measure visual change and reopen timestamped evidence across API, CLI and hosted MCP.
- [Cloud asset inspection](cloud-probe.md) — probe remote media metadata and recover durable jobs.
- [Detailed Cloud video inspection](cloud-inspect.md) — extract and reopen private timestamped frames for a short section.
- [Personal Cloud projects](cloud-projects.md) — explicitly create, list, and reopen owned projects through an approved installation.

- [Sharing and download](sharing.md) — private uploads, unlisted handoffs, retries, link management, and recipient downloads.
- [Feedback and account contact](feedback.md) — user-approved reports, account
  linkage, deliberately supplied contact, and anonymous submission.

- [Cloud watch excerpts](cloud-watch.md) — request private bounded video/audio, reopen durable jobs, and retrieve through the CLI.
- [Cloud visual skims](cloud-skim.md) — timestamped private thumbnails from a ready Cloud video.

- [Cloud edits](cloud-edits.md) — inspect, validate, save and undo a bounded trim on enabled services.
- [Cloud render delivery](cloud-renders.md) — request an explicit saved revision and verify/download its preview or supported final output.
