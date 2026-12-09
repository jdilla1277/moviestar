# Inspect a frame of a Cloud asset

The screenshot service must be enabled on the connected service. Use an existing ready
video asset owned by the connected account. Finished video outputs can be
inspected when they are available as ready account assets. Unrendered edits are
not supported. Ordinary `moviestar screenshot --file FILE --at TIMESTAMP`
continues to work locally without an account.

Connect your installation to the service using the existing account flow, then:

```sh
moviestar cloud screenshot ASSET_ID --at 0:20:00.000 --idempotency-key retained-frame-1200
moviestar cloud screenshot-show ASSET_ID JOB_ID
moviestar cloud screenshot-show ASSET_ID JOB_ID --out frame-1200.jpg
```

Pass repeated or comma-separated `--at` values (up to 24 timestamps) to extract
a multi-timestamp batch in one job, and save the batch with `--out-dir`:

```sh
moviestar cloud screenshot ASSET_ID --at 2:14,7:40,18:42 --ocr
moviestar cloud screenshot-show ASSET_ID JOB_ID --out-dir ./frames
```

Add `--ocr` to run opt-in Tesseract OCR (English `eng` by default) and return
grouped text `blocks`, `lines`, child `words`, normalized `0–1` bounding boxes,
and confidence alongside clean images. Add `--ocr-boxed` (which implies `--ocr`)
to replace each clean image with a boxed/annotated image (1 image per frame).
Out-of-range timestamps fail fast up front before extraction. If no OCR-capable
worker is enrolled, OCR requests return `ocr_unavailable`.

The first command returns the durable job ID. Poll `screenshot-show` until
`job.state` is `succeeded`; then `--out` retrieves its private JPEG. Existing
files are never overwritten. A failed or cancelled job includes `failure_code`.
Timestamp inputs have millisecond precision, from zero through the source duration, and must
identify a frame within the video. Frames are bounded to 4096 pixels on each
axis and 1 MiB. Qualified account-budget workers have no separate 1 GiB input or first-day timestamp ceiling. Image envelopes remain bounded for native client delivery.

Keep the same asset, timestamp and key after an uncertain reply. If the key is
omitted, the CLI saves one before sending the request and retains it across
invocations, including successful ones. Pass a new key only to deliberately
request a fresh execution. Reopen a completed job after reconnecting with its
asset and job IDs. Image reads recheck account access; job IDs are not sharing
links. Job and attempt execution appear in Activity. Missing provider cost
receipts remain unknown.

Integrations use `POST /api/v1/assets/ASSET_ID/screenshot` with JSON
`{"at_ms":1200000}` (or `{"at_ms_list":[134000,460000,1122000]}` for a batch of
up to 24 timestamps, plus optional `"ocr":true` / `"ocr_boxed":true`) and an
`Idempotency-Key` header. Read status at
`GET /api/v1/assets/ASSET_ID/screenshots/JOB_ID` (with optional
`?start_index=N` for batch metadata), single-frame JPEG bytes at `/image`, and
batch frame JPEG bytes at `/images/FRAME_INDEX`. Personal API keys use a Bearer
header; approved CLI installation credentials additionally require
`x-moviestar-client: moviestar-cli-v1`. Keep credentials out of chat. OAuth
clients use the hosted MCP tools directly: `moviestar_screenshot_asset` and
`moviestar_get_asset_screenshot`. Once a job succeeds,
`moviestar_get_asset_screenshot` returns native MCP image content (1 image for
single-timestamp jobs, or paged 4 frames at a time via `start_index` /
`image_page.next_index` for multi-timestamp batches) plus structured OCR JSON
when OCR was requested.

Cloud timestamps refer to the selected file's own timeline, including for a
finished render. The end boundary is exclusive: a timestamp at the duration is
rejected. When a valid timestamp falls after the final frame's presentation
time, current local extraction recovers that displayed frame using bounded
decoded timing evidence, for JPEG as well as PNG. Cloud workers need a runtime
containing this recovery behavior; updating the CLI alone does not update a
remote worker. A failed job remains failed under its retained key after a
worker upgrade; use a new key for a deliberate new execution.

Cloud returns JPEG only, with no platform overlay or unrendered project edits.
Local file screenshots can also produce PNG and platform previews. The requested
time is reported; it should not be interpreted as an independently measured
presentation timestamp. Retained images are streamed through account-authorized
reads, so there is no image URL to renew or reason to re-extract just to reopen.
