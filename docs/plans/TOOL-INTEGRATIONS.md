# Isolating built-in tool integrations

## Phase 1 — Email reads (implemented)

An integration builds its handlers once per registry. Email owns its argument
models, settings validation, availability rules, explicit request names, and
its IMAP and SMTP transport (`transport.py`) under `src/solakit/tools/email/`. The application lists the
integration once in `tools/catalog.py`. The typed operator configuration and
admission snapshot retain their existing `email` field and serialized shape.

The registry validates read declarations and exposes their schemas through the
usual grant checks. Dispatch records the attempt and validates arguments before
passing a read handler its call-scoped authority and credential-registration
callbacks. The handler rechecks authority after DNS resolution and before login.
Dispatch redacts the result before an optional integration function trims it to
fit the serialized receipt. Timeouts, cancellation and durable receipts follow
the usual dispatch path. External packs continue to use SDK v1.

## Phase 2 — SMTP and durable integration records (implemented)

Send and reply receive an `EmailRepository` bound to the active store and a
call-scoped `EffectContext`. The sender rechecks authority before SMTP
authentication and again before reserving and submitting the message. A pending
reservation blocks an identical send across runs. A confirmed submission supplies
the original result on a retry within the same run. An ambiguous outcome keeps
its reservation until the operator reconciles it.

Email declares the `email_send` evidence model, its event and search policies,
and the schema version 4 indexes in `tools/email/schema.py`. The core orders
migrations and commits the projection and evidence outbox together. Startup,
restore, search rebuild, and the operator reconciliation script use this catalog
even when email execution is disabled. Existing state databases and JSONL
evidence retain their on-disk formats.

The email tests cover account changes before login, competing reservations,
definite rejection, lost acknowledgement, cancellation, and restored pending
sends with email disabled and subsequently re-enabled.

## Phase 2b — Web search and page fetch (implemented)

`web.search` and `web.fetch` are read declarations in `src/solakit/tools/web/`,
listed as two catalog entries because each owns its own settings table. The
package owns the argument models, `[web_search]` and `[web_fetch]` settings, and
availability rules. Each handler binds its HTTP client at registration, reads
current settings through the call's authority after the client exists and before
I/O, registers the credential and redacts provider text through the read context.
A read without a `trim` function keeps the standard receipt truncation and
artifact retention. Because `[web_search]` is always present, its integration
withdraws the tool on a changed credential without clearing the admitted section.
Admission snapshots, receipts and tool schemas are unchanged.

## Phase 2c — Blog and dreams (implemented)

`blog.*` and `dreams.*` live in `src/solakit/tools/blog/` as two catalog entries
that share one publication service. The package owns the argument models,
frontmatter handling, the build/commit/push workflow, worker-readable tools,
request topics and the tools that write the checkout. Both are declared as
`WorkspaceTool`s and receive a `WorkspaceContext` from core: call authority, the
guarded file service (including `check_path`, `exists` and `scan_directory`),
the shared checkout lock used by `git.*`, and scoped lookup and verified loading
of recorded artifacts for generated covers. They add no settings section: core
still resolves `[blog] repository`, freezes it at admission and withdraws the
content writes while letters reserve that checkout. Git, file and image tools
stay in core. The internal SDK `Services.blog` hook is removed; tool names,
schemas, receipts and admission snapshots are unchanged.

## Phase 3 — A second read integration

Implement the planned Wikipedia lookup with the same read declaration. Bind its
HTTP client at registration and enforce current settings before I/O. A lookup
needs the standard tool call and receipt. Its integration package, fixtures,
operator configuration and catalog entry should cover the feature. Use the
Wikipedia plan's redirect, disambiguation, privacy and output-budget checks.
Review any required edits to the run loop, dispatcher or store before migrating
another family. [Wikipedia lookup plan](NEXT-TOOLS-WIKI.md)

## Subsequent families

Migrate one family per PR. Use the proven storage contract for integrations
such as letters. Image generation needs artifact recording and a service lifecycle
in the effect contract first, and the `files.*` tools stay in core because shell,
blog and SDK packs share their guarded workspace service. Keep cross-tool rules for
delegation, origin restrictions, budgets and effect tracking in core. Give each
family parity tests for disclosure, mid-call revocation and replay or recovery
where applicable before deleting the old branches.
