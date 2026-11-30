# Isolating built-in tool integrations

## Phase 1 — Email reads

An integration builds its handlers once per registry. Email owns its argument
models, settings validation, availability rules, explicit request names, and
IMAP operations under `src/solakit/tools/email/`. The application lists the
integration once in `tools/builtins.py`. The typed operator configuration and
admission snapshot retain their existing `email` field and serialized shape.

The registry validates read declarations and exposes their schemas through the
usual grant checks. Dispatch records the attempt and validates arguments before
passing a read handler its call-scoped authority and credential-registration
callbacks. The handler rechecks authority after DNS resolution and before login.
Dispatch redacts the result before an optional integration function trims it to
fit the serialized receipt. Timeouts, cancellation and durable receipts follow
the usual dispatch path. External packs continue to use SDK v1.

## Phase 2 — SMTP and durable integration records

1. Extract an email submission repository from `Store`. Give the send and reply
   handlers a bound repository and a call-scoped interface for authorization,
   effect markers, and uncertain-outcome advice. Keep the reservation, unique
   indexes and transition checks together. A pending identical request must
   block across runs. A confirmed submission must deduplicate within its run.
2. Move the `email_send` record model, its evidence/event requirements, indexes,
   and exclusion from search into an email storage declaration. Core owns the
   evidence append protocol, SQLite transaction boundaries, migration ordering,
   and backup validation. Load built-in storage declarations during startup,
   restore and search rebuild, including when execution is disabled.
3. Preserve the on-disk kind, IDs, hashes, evidence encoding and old schema
   upgrade path. Validate with pre-refactor data, restore a pending submission
   with email disabled, then re-enable it and retry. Verify zero additional SMTP
   submissions until the operator resolves uncertainty. Also exercise definite
   rejection, accepted retries, cancellation, and competing reservations.

Land the repository extraction separately from the storage registration change
so each can be checked against the current reconciliation fixtures.

## Phase 3 — A second read integration

Implement the planned Wikipedia lookup with the same read declaration. Bind its
HTTP client at registration and enforce current settings before I/O. A lookup
needs the standard tool call and receipt. Its integration package, fixtures,
operator configuration and catalog entry should cover the feature. Use the
Wikipedia plan's redirect, disambiguation, privacy and output-budget checks.
Review any required edits to the run loop, dispatcher or store before migrating
another family. [Wikipedia lookup plan](NEXT-TOOLS-WIKI.md)

## Subsequent families

Migrate one family per PR. Start with stateless web reads, then use the proven
storage contract for integrations such as letters. Keep cross-tool rules for
delegation, origin restrictions, budgets and effect tracking in core. Give each
family parity tests for disclosure, mid-call revocation and replay or recovery
where applicable before deleting the old branches.
