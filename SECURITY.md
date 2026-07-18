# Waraba FlowKit Fork — Security Baseline

This fork treats FlowKit as a replaceable local generation provider. The Waraba runtime must use only the authenticated `/api/waraba/v1/*` interface and must never read FlowKit's SQLite database directly.

## Pinned baseline

- Upstream: `crisng95/flowkit`
- Initial upstream commit: `387a4a08cf459494484e46b59fa0f37edd652d00`
- Waraba interface: `waraba-flowkit/v1`
- Fork version: `1.4.1-waraba.1`

Upstream changes are never promoted automatically. Fetch them into a separate branch, run the complete test suite and the Waraba contract probe, then approve the update explicitly.

## Required configuration

Generate a local key:

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(48))'
```

Export it as `WARABA_LOCAL_API_KEY`. The value is sent by the Waraba runtime in the `X-Waraba-Key` header. Missing configuration fails closed with HTTP 503; missing or invalid caller credentials return 401 or 403.

Copy `.env.example` to an untracked local configuration file and set:

- `FLOW_AGENT_DIR` to a local, non-Dropbox directory;
- `FLOWKIT_UPLOAD_ROOTS` to the only directories from which FlowKit may read upload files;
- `FLOWKIT_ALLOWED_ORIGINS` to the exact browser origins that need access;
- `API_HOST=127.0.0.1` and `WS_HOST=127.0.0.1`.

Do not expose ports 8100 or 9222 to the LAN or Internet.

## Security guarantees

### Waraba HTTP interface

Every `/api/waraba/v1/*` route requires `X-Waraba-Key`. Comparison uses a constant-time operation. The capabilities probe reports the exact contract and fork versions, generation features, output limit, model and extension state.

```bash
curl -s http://127.0.0.1:8100/api/waraba/v1/capabilities \
  -H "X-Waraba-Key: $WARABA_LOCAL_API_KEY"
```

The capabilities response advertises the exact supported image ratios: `16:9`,
`4:3`, `1:1`, `3:4` and `9:16`. The generation request transports one of those
ratios unchanged. FlowKit maps it to the corresponding Google Flow enum; it must
never reduce an exact ratio to a generic portrait or landscape orientation.
The current Flow client uses word-based enum suffixes for the intermediate
ratios: `IMAGE_ASPECT_RATIO_LANDSCAPE_FOUR_THREE` and
`IMAGE_ASPECT_RATIO_PORTRAIT_THREE_FOUR`.

The Waraba adapter must reject the provider if:

- `contract_version` is not `waraba-flowkit/v1`;
- `max_outputs_per_generation` is not `1`;
- `extension_connected` is false;
- any required capability is absent;
- the response contains unknown incompatible semantics.

`POST /api/waraba/v1/images/generate` accepts one governed prompt, one Trial ID,
one Flow project ID, one exact `aspect_ratio` and `output_count: 1`. It returns the
requested ratio and the exact provider enum with the stable media UUID and
ephemeral HTTPS download URL. Multiple outputs and unsupported ratios are
rejected by the request model.

`POST /api/waraba/v1/videos/generate` is a separate fail-closed evaluation path.
It accepts only one 8-second, 16:9, non-upscaled Veo 3.1 Fast operation at a
20-credit ceiling. The request must carry the exact human decision, model, tier
and pre-execution credit snapshot. The gateway rechecks the snapshot, consumes
the decision in a persistent local one-time ledger before provider submission,
submits exactly once, polls the same operation without resubmitting, and records
the observed post-execution balance. A consumed decision cannot be replayed,
including when the original submission or download fails.

Flow's legacy `operations` and current `workflows` response schemas pass through
one shared normalizer. Before polling, the gateway writes a sanitized immutable
submission receipt below `FLOW_AGENT_DIR/waraba-video-submissions`; raw provider
payloads are not persisted. `POST /api/waraba/v1/videos/recover` may resume only
a matching consumed decision and receipt. It resolves or serves that same
submission and contains no call to the generation method. Workflow MP4 bytes are
kept below `FLOW_AGENT_DIR/waraba-video-content` and served through an
authenticated loopback-only download URL.

The one-time ledger lives below `FLOW_AGENT_DIR/waraba-video-authorizations`.
Keep `FLOW_AGENT_DIR` on local storage, outside Dropbox and GitHub, and preserve
it across service restarts. Deleting a marker does not authorize a retry; a new
human decision is required.

### Extension callback

The Python agent generates an ephemeral callback secret and sends it to the connected extension over the loopback WebSocket. Every HTTP callback must return that value in `X-Callback-Secret`. Missing and invalid secrets are rejected before the payload is processed.

### Upload confinement

`POST /api/flow/upload-image` resolves the real filesystem path before reading it. A file must be regular and contained in one of `FLOWKIT_UPLOAD_ROOTS`. Symlinks that escape an allowed root are rejected.

### Browser access

CORS no longer accepts every origin. Only `FLOWKIT_ALLOWED_ORIGINS` receives browser permission. CORS is not authentication; the Waraba interface still requires its key.

### Dependency reproducibility

Direct runtime dependencies are pinned in `requirements.txt`. Test dependencies are pinned in `requirements-dev.txt`.

## Test commands

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -p no:cacheprovider
```

Expected baseline: `126 passed`.

## Remaining trust assumptions

- The Chrome extension handles a sensitive Google bearer token. Use a dedicated Chrome profile and never log or export this token.
- Google Flow endpoints and response formats are not controlled by Waraba Studios. Contract probing and fail-closed behavior reduce, but cannot remove, this dependency.
- Existing non-Waraba FlowKit routes remain available to trusted local processes for backward compatibility. They must stay bound to loopback.
- Google account policy, quotas and automated-abuse controls remain external operational constraints.
