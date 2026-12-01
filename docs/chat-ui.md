# Chat and Settings

Start `sola serve` with your normal configuration and the environment variable
named by `http.password_env` set. Open `http://127.0.0.1:8765/` (or your explicitly
configured origin) and sign in. The server serves the HTML, CSS and Lit components
from the core wheel. Components import the bundled `lit-core.min.js` locally;
icons come from the bundled Lucide `lucide.min.js` (ISC) through a light-DOM
`<sola-icon name="…">` element. Icon buttons have accessible names.
There is no frontend build, package installation or external CDN. The app shell,
conversation turns, job cards and artifact viewer use light DOM to share the
stylesheet and preserve native labels, keyboard navigation and fragment links.
See [HTTP authentication and deployment](contracts/api.md) for LAN HTTP and remote HTTPS setup.

The interface follows your system light or dark appearance through
`prefers-color-scheme`, including native controls and dialogs. Changes apply
immediately; there is no separate theme setting. On a fresh setup, **Start a
topic** creates one. Empty/whitespace drafts cannot be submitted.

Set the top-level `agent_name = "Sola"` in `config.toml` to change the name shown
throughout the UI. Restart the server and reload the page after changing it.
The name is presentation only; operator-owned identity prompts remain verbatim.

To customize appearance, create `user.css` in the configured `data_dir`. It loads
after the packaged CSS and applies to all components through their shared light
DOM. Reload the page after adding, editing or removing it; no server restart is
needed. An absent file leaves the default appearance. The file must be a regular
file, not a symbolic or hard link. Like the login shell, this stylesheet is served
before sign-in, so keep its contents free of private data. The existing Content
Security Policy still applies.

**New topic** creates an untitled topic with shared memory. Before its first
message you can change the title and memory mode in **Topic details**; an
untitled topic is named by the model from that message. Enter sends;
Shift+Enter inserts a newline. In a shared or isolated topic, a text message
under the same profile can steer the running reply. Sola waits for the current
tool to finish, then includes the new messages and the tool result in its next
model request. Calls from the earlier batch that are still waiting can be
reconsidered. Messages with attachments or a different profile, and messages
sent when an earlier turn is queued or the running reply has used its model
budget, queue as new turns. Messages sent during scheduled or proactive work
also queue. Each topic keeps its draft,
profile and selected navigation in browser session storage, across reloads in
that tab. Closing the tab clears these drafts. No credentials enter browser
storage; sign-in uses the existing HttpOnly session cookie and CSRF protocol.

Use **Attach files** or drop files anywhere in the conversation. The draft shows
each attachment so you can remove it before sending. Attach up to four UTF-8
text files with up to 24 KiB of combined text. This includes source files such as
SVG, HTML, JavaScript, and extensionless files such as a Makefile. On a sent
message, **View attachment** opens the exact text Sola received. **Download text**
saves those bytes, including extracted Markdown for converted documents.

PDF, DOCX, and PPTX are available when the configured oMLX API advertises
**MarkItDown**. In oMLX Integration Settings, turn on **Enable MarkItDown** and
**Show as model**, then reload Sola. oMLX converts those files to Markdown, which
Solakit keeps with the conversation. Scanned PDFs depend on the PDF processing
engine configured in oMLX.

When an image route is configured, you can also attach one static PNG, JPEG, or
WebP. The draft shows a thumbnail and **Remove image**. Open a draft or sent
thumbnail to see the full image and download it. From a saved image's preview,
**Use image in next message** adds it to the composer in an eligible topic. On the separate
vision route the run shows **Analyzing image…** while the vision model works.
Later questions can use the saved observation. Attach the image again when Sola
needs to look at the pixels. See [image workflows](image-workflows.md).

A lost submission receipt stays in the outbox. **Retry same submission** reuses
its original content, topic, profile, attachments and admission key. A new draft gets a new
key. Reconnect can also discover the original admission and remove the outbox
entry. A disconnection does not cancel accepted work. Avoid creating a fresh
copy of an uncertain submission if it could repeat a consequential action.

The initial conversation loads recent messages and runs, rather than walking
the topic from its beginning. **Load older conversation** prepends bounded pages
while retaining the visible turn. New tokens update a provisional preview;
pulsing dots show a run that is working before any text or tool appears.
Settled messages and tool launchers stay in place as records arrive. While at
the bottom, the view stays pinned as content grows. Scrolling
up stops automatic following; the floating **Jump to latest** button resumes it
and gains a dot when new content arrives below. Elapsed time comes from the
server's start/end timestamps and survives reconnect and navigation.

Each turn is one timeline in record order: your message, any text the model
wrote while working, its tool calls, then the reply. In-between text is muted to
distinguish it from the final reply. Each tool row shows the name, what the call
does as described by its tool (such as `files.list ~/workspace/notes/` or
`shell.exec $ git -C repo status --short`), status icon, status in words, and a
short outcome or recorded failure reason when available. A described success
leaves “succeeded” to the icon and screen-reader text; every other status stays
visible.
Open **View details** while the tool is working or **View result** once it stops.
A generated image adds a thumbnail to its tool row as soon as it is saved, even
if the recorded receipt remains uncertain.

The result dialog shows readable output first, with **Recorded details** for
arguments and receipt JSON. Use it to page through or download artifact chunks,
inspect a delegated run, or reconcile eligible memory extraction. **Open
delegated topic** remains a navigation link. An open result updates in place
through streaming and polling recovery. Close it with the X or Escape to return
focus to its launcher. The dialog also closes when you switch topics or need to
sign in again.

**Retry** appears beside the latest failed reply when it is safe to resume. It
continues the same turn: your message stays once, earlier tool results stay
visible, and **Attempt N evidence** opens each earlier attempt. The composer
draft is untouched. Retry is absent for archived topics, cancelled or
interrupted runs, saved replies and uncertain or missing tool outcomes.

Use **Cancel run** to request cancellation and **Inspect evidence** for records,
exact model-request references, receipts and verified artifact chunks. The chat
loads each run's records back to its start, then refreshes recent activity; the
evidence dialog pages through all records. Tool
results are associated with their call IDs. Tool errors, uncertain effects,
interrupted work, memory extraction state and staged notes have separate labels.
A staged note is not a claim that memory extraction succeeded. Compaction text
appears in a tinted **Context summary** card, with a result launcher for
the compaction record. The original turns remain in the conversation. Topic
details can rename, pin or archive a topic. Open them with the sliders button
in the conversation header, next to the connection indicator.
Use **Search topics** above the topic list to find topics by a partial,
case-insensitive match on the title or on your messages and the replies (tool
output and private background inputs are not searched), including topics beyond
the first page. Pinned topics
always appear first, including pins beyond the first page and pins that do not
match the search. Pins follow the Archived topics filter. **More topics**
continues the filtered results. Clearing the field restores the list; searching
keeps the current conversation and draft open. A message explains an empty result.
The sidebar lists pinned topics first, then the rest, each group ordered by its
latest message, with that date and time under the title. Archived topics appear
only in **Manage topics**.
Archived and already-used ephemeral topics explain why sending is unavailable;
their drafts remain editable. Single-use topics require a new topic for another
run. Error notices can be dismissed without removing an uncertain submission
from the outbox. On narrow screens, **Open topics** in the conversation header
opens the topic drawer. The selected topic scrolls into view there. Pick a topic
to return to the conversation, or use **Close topics** or Escape to dismiss the
drawer.

Use **Manage topics** to browse across active and archived topics. Filters combine
title or conversation text, profile, memory mode, status, creation date and last activity. A profile
matches any run that used it, including profiles removed from configuration.
Last activity uses the most recent run submission and falls back to the creation
date for topics without runs. Both date ranges include their end dates in your
browser's time zone. Click a title to open its conversation.

Select individual topics, all visible active topics, or all active topics that
match the filters. Selection persists while you load more rows and clears when
filters change. **Archive selected** confirms the count before sending the
selected IDs. If archiving pauses, the dialog shows the confirmed count and
offers to retry the remaining topics. To restore a topic, open it from the
archived results and clear **Archive topic** in Topic details.

Use **Export** on any result in **Manage topics** to download its conversation,
run evidence, artifacts, and delegated topics as a Solakit ZIP. You can also
export from Topic details. Queued and running turns must finish before export.

In an active shared or isolated topic, open **Topic details → Schedule follow-up**
to set a one-time task and date. The picker uses the background time zone.
Enter a UTC offset to disambiguate a repeated hour or use another zone.
The confirmation shows the accepted local date and offset. **View schedules**
opens Settings, where the job's occurrence shows its outcome and delivery state.
Choose **Import topics** in **Manage topics** to upload one or more ZIPs. Files
are submitted in the order provided by the file picker. Each copy keeps its original
memory mode and archive status. **Retry import** retries unfinished files using
the same request keys, so a lost response does not create a duplicate. The last
selected copy opens when the batch finishes.

Settings uses seven keyboard-accessible tabs, with a separate dialog for job
creation and editing. Use the X or Escape to close Settings. Arrow keys move
between tabs. Home and End select the first or last tab. Navigation stays visible
while section content scrolls. On small screens, the tabs form a compact grid.

- **Schedules:** create/edit, enable/disable, run now, delete and
  inspect occurrences. New jobs start disabled. Schedules use
  `cron:<five fields>` or `once:<aware ISO timestamp>`. Each job chooses its own
  profile, a shared/isolated topic or a fresh one-run target, and whether to
  publish results or retain only execution evidence. The Topic dropdown lists
  active shared and isolated topics. If a job's bound topic is archived, choose
  a new target before saving. One-run topics are archived when the run ends.
  **Permissions & limits** shows tool checkboxes for the selected profile when
  **Limit tools for this job** is checked. Unchecked tools are excluded. Leaving
  the limit off inherits the profile's tools. The path field appears when
  **Limit workspace roots for this job** is checked. An empty path list allows
  no roots. This section can also narrow all six budget fields.
  Blank limits inherit scheduled-work limits. The server enforces authority.
  **Run now** works with the job's schedule off and has its own durable retry
  key. **Pause all schedules** also suspends manual runs.
- **Memory:** readable observer/commit counts and manual reconciliation of
  failed/ambiguous extraction using the memory commit ID and a verified provider
  task ID. Run memory cards also offer reconciliation. This checks existing work
  without resubmitting content.
- **Profiles & tools:** read-only model, memory policy, workspace roots and
  available tool descriptions/schemas. Effective configuration and provenance
  remain inspectable in a disclosure. Permissions and credentials stay in
  operator-owned configuration; credential values never enter this page.
- **Search:** evidence-backed phrase search in the current topic or all topics,
  with a bounded result limit, readable snippets, topic navigation and direct
  run-evidence inspection. An empty result or failed search has explicit feedback.
- **Diagnostics:** readable runtime health, streaming/polling controls and draft
  prompt inspection, including optional hashes. Draft inspection assembles a
  request without model inference, topic history or semantic recall; it can
  include private operator prompt content.
- **Feeds:** review proposals, manage RSS and Atom subscriptions, and read
  cached items. [Reading feeds](#reading-feeds)
- **Security:** this login’s expiry and an explicit, confirmed action to revoke
  every browser/API login, including the current one.

### Reading feeds

Open **Settings → Feeds → Subscriptions** to add a public RSS or Atom URL.
Optional include and exclude keywords match the title and summary. Agent proposals
show the discovery reason and source. Approve a proposal to activate it or reject
it to remove it. Active feeds can poll on demand when polling is enabled. A
paused feed shows **Resume**, and a failed poll shows its latest failure reason.

The **Reader** defaults to unread items, newest first. Select a feed to filter the
list and enable **Mark all read** for that feed. Open a title to mark that item
read and see its plain-text excerpt. **Open article** opens the publisher's link
in a separate browser tab. **Ask Sola about this** sends your question to a new
isolated topic and attaches the labeled external excerpt with item, feed, title,
summary, and link provenance. The attachment is available in execution evidence.
Article extraction is available separately through an authorized interactive
`web.fetch` call. [Feed configuration](config.md#feeds) · [Scheduled digests](contracts/jobs.md#feed-digests)

### Inspecting run evidence

The run-evidence dialog has **All records** and **Model requests** tabs, each with
independent pagination and authorized artifact inspection. Close it with the X,
Escape, or a click or tap outside the dialog. Settings loads each section on
demand, so an unavailable diagnostic service does not block the other sections.
The header shows the current connection state. Settings → Diagnostics shows
transport details and the polling control. Streaming failure falls back to
five-second polling and retries SSE. Both transports use the same record maps
and stable IDs. Sign-in expiry retains drafts and pending submissions.

Markdown supports paragraphs, headings, emphasis, lists, quotations, code and
explicit HTTP/HTTPS/mailto links. Fenced code blocks have a **Copy code** icon and
syntax colors for Python, JavaScript, TypeScript, JSON, and shell. **Copy message**
copies the original Markdown of a sent or received message with text. Both copy
icons show a check mark after a successful copy. Raw HTML
is text. Images do not fetch remote resources. Tool output and evidence use text
nodes. Artifact inspection checks normal API authorization and downloads chunks
of at most 64 KiB. Details are collapsed and scrollable. The shell has a
restrictive Content Security Policy, labelled controls, native keyboard dialogs,
polite progress announcements,
compact 36-pixel desktop controls and 44-pixel targets when a touch pointer is
available. Conversation text stays at 16 pixels; supporting controls use relative
font sizes. Form boundaries and focus rings remain visible in both themes,
including a selected-topic outline in forced-colors mode. A skip link reaches
the composer, dialogs retain native keyboard behavior, and jumping to the latest
message keeps keyboard focus in the conversation. New settled replies have a
dedicated polite announcement; previews, timers and loaded history do not repeat
that announcement. Narrow screens reflow, and very short portrait windows allow
page scrolling so the composer stays reachable.

Delegation adds an **Open delegated topic** link in the parent turn and in its
run evidence. The child topic shows the brief, the worker's response and the
ordinary run evidence and cancellation controls. It has a read-only composer
and is excluded from the job target picker.

## Web source layout

- `app.js`, `turn.js`, `job.js`, `artifact.js`: Lit components and their rendering.
- `result.js`: the shared tool result and attachment dialog.
- `settings.js`: Settings/job-dialog templates and their API actions.
- `feeds.js`: Feed reader, proposals, subscription controls, and isolated discussions.
- `topics.js`: the filterable topic manager and bulk archive workflow.
- `evidence.js`: independently paged run records/model requests and artifact panels.
- `client.js`, `ui.js`: authenticated requests, tab storage, shared DOM/error helpers and the light-DOM base.
- `chat.js`: conversation state, topics, drafts/outbox, SSE/polling and startup wiring.

Components use explicit callbacks for conversation refresh/cancellation and job
editing/refresh. Shared requests signal authentication expiry to the conversation
controller. Imports flow toward helpers and components; components do not import
`chat.js`. Every module is packaged in the wheel and explicitly allowlisted by the
HTTP boundary. No bundler or external module source is required.

## Browser regression checks

The fixture starts a real loopback HTTP server with the real runtime/services,
a synthetic streaming model and a four-second synthetic tool. It creates 500
settled turns, uncertain tool evidence, staged/ambiguous memory, a summary marker,
an interrupted run, and a result topic with saved and late-completing images.
It uses disposable configuration and synthetic model, converter, and memory responses.
The output directory must not already exist.

```sh
uv run --locked python scripts/chat_fixture.py --output /tmp/sola-chat-fixture
```

In a second terminal, install browser-only developer tooling outside this project
and run the script. Use the fixture-only password printed by the server for manual
inspection. Never use this fixture password or configuration in production.

```sh
npm install --prefix /tmp/sola-chat-browser --no-audit --no-fund playwright @axe-core/playwright
/tmp/sola-chat-browser/node_modules/.bin/playwright install chromium
SOLA_PLAYWRIGHT_PATH=/tmp/sola-chat-browser/node_modules/playwright \
  node scripts/check_chat.mjs --fixture /tmp/sola-chat-fixture/fixture.json \
  --output /tmp/sola-chat-browser-results
```

`SOLA_BROWSER` can select an already-installed Chromium executable. Start a
fresh fixture for each full run so the late image and unreconciled memory commit
are available to exercise. The script records payload/node measurements, results
and desktop/mobile PNGs.
It checks live appearance switching, text and form-boundary contrast in both
themes, 320-pixel and 390-pixel portrait layouts, short landscape layouts,
archive/restore, single-use topics, keyboard submission and composition input.
The same script runs axe WCAG A/AA scans on login, chat, topic, Settings and
evidence surfaces, plus keyboard focus, touch target, 200% text, forced-colors
and short-window checks. The report retains axe rules needing manual review;
passing automated checks is not a claim of full WCAG conformance.
Stop the fixture with Ctrl+C when finished. Browser tooling is not a runtime or
Python dependency.
