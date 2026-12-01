# Concurrent inference with a configurable cap

Let one instance run several model requests at once, up to an operator-set limit.
Topic naming, parallel conversations, scheduled work and delegated workers can then
stop waiting behind each other. The default stays at one request.

The local oMLX deployment serves up to six concurrent requests, two of which are
kept for OpenViking background processing. That leaves a cap of **4** for Solakit.

## Current behavior

- `compose()` creates one `asyncio.Semaphore(1)`. Conversation steps, compaction,
  vision, document conversion and topic naming all take it, in arrival order.
- `RunLoop.max_active` (8, not configurable) limits active runs, and
  `background.max_active` (1) limits active scheduled/proactive runs. Neither
  limits requests in flight.
- Runs release the permit while tools execute. Same-session turns stay FIFO.
- Tool calls execute one after another, so a parent runs one delegated child at a
  time and waits for it.

This changes a recorded rule: "one shared inference semaphore" in `AGENTS.md`, the
[decision register](../decisions.md) and the [runtime](../contracts/runtime.md) and
[run loop](../contracts/run-loop.md) contracts. It becomes "one shared inference
limiter with a configured capacity". One process and one event loop remain.

## Configuration

```toml
[model]
max_concurrent_requests = 1  # 1-8; leave server capacity for other clients
```

- Read at startup. A change takes effect after restart.
- Show it in `sola check --explain` and add it to `config.example.toml`, with a
  note to subtract capacity used by OpenViking or other clients.
- The cap counts every request Solakit sends, including vision on a separate
  endpoint. Per-endpoint caps can follow if that proves too tight.
- It is per instance. Solakit cannot enforce OpenViking's share, and probes,
  evaluations and live checks run with their own permit.

## Design

Keep `context.inference` as the single object passed to the adapters, sized from the
setting. Add one rule so unattended work cannot occupy every slot:

- Scheduled and proactive requests first take a background permit of size
  `max(1, cap - 1)`, then an inference permit. With a cap above one, a slot is
  always open to interactive work.
- Interactive replies, their compaction and vision steps, delegated children,
  document conversion and topic naming take only the inference permit.
- At a cap of one, behavior matches today's.

A small limiter type holding both semaphores, used by `ModelAdapter` and
`VisionAdapter` (vision already goes through `complete`), keeps the rule in one
place. No priority queue.

## Phases

### 1. Configurable cap

- Add the setting, the limiter and the background rule.
- Audit code that assumed one request at a time: preview publication, steering
  prompt refresh, compaction rechecks, model-attempt indexes and budget accounting.
  Store commits are synchronous on one loop, but any check separated from its write
  by an inference `await` needs a second look.
- Update the contracts, decision register and `AGENTS.md`.

### 2. Topic naming alongside the reply

Naming already runs as its own task, so a cap above one lets it run beside the
reply. Two follow-ups:

- The title can now arrive after the last run event, and session changes emit no
  events. While the open topic is untitled, have the browser recheck a few times
  after a run finishes, or add a session-changed event.
- Keep the 30-second timeout, which starts after the permit is acquired. If the
  server has less free capacity than the cap assumes, naming can time out in the
  server's queue and the topic stays untitled.

### 3. Parallel delegated workers (separate decision)

A higher cap lets workers in *different* conversations overlap. Fan-out within one
reply needs more work and its own review:

- Dispatch the `delegate.run` calls of one batch concurrently, keeping other tools
  sequential.
- Replace the one-child-per-parent guard with a per-parent limit.
- Reserve model-call and tool-call budget per child before admission, so siblings
  cannot spend the same remainder, and keep one call for the parent's report.
- Settle every sibling on cancellation, timeout and restart.
- Count children against `max_active`, reporting busy when no run slot is free.

Phases 1 and 2 are useful without this.

## Acceptance

- Invalid caps are rejected. The default sends at most one request at a time.
- With a cap of N, a fake model observes a peak of exactly N under load, including
  a mix of conversation, compaction, vision, conversion and naming.
- Background load leaves a slot for an interactive request when N is above one.
- Waiters proceed in arrival order, and cancellation, timeout, failure and shutdown
  release both permits.
- Concurrent runs keep separate previews, evidence, budgets and session ordering.
- `test_shared_inference_fifo_under_mixed_load` still holds at a cap of one.

Check the live oMLX setup separately at a cap of 4 while OpenViking is processing:
first-token and total latency, memory pressure, generation timeouts, and whether
prefix caching still behaves. Lower the cap if replies get materially slower.
