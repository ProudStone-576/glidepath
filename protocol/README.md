# Glidepath protocol

`glidepath-protocol.v1.json` is the client-brain wire contract as JSON Schema
(draft 2020-12). One WebSocket per session at `ws://127.0.0.1:8765/v1/session`.
Each text frame is one JSON envelope `{type, id, session, ts, data}` and
validates against the schema; binary frames carry media with a 13-byte header
(`x-media`).

## What the file holds

- `$defs/Envelope`: the envelope, the list of event types, and which `data`
  schema each type uses. Brain frames always carry `id`, `session` and `ts`.
- One `$defs` entry per payload, with `x-events` (the event names that use it),
  `x-direction` (`client-to-brain` or `brain-to-client`) and `examples`.
- `x-media`, `x-modes` (`dry-run` is the default), `x-capabilities`,
  `x-client-errors` and `x-observed-via`: the enumerations clients share.
- `x-draw`: drawing on screen (shapes, ink, the answer card): the lines, options,
  limits and user controls. Windows and Linux
  are marked TODO there and do not send the `draw` capability yet.

Unknown fields are rejected (`additionalProperties: false`), so a field added
on one side and not here fails the tests.

## Who checks it

| Implementation | Test |
|---|---|
| Python brain | `tests/test_protocol_spec.py`: the events the brain receives and emits match the spec, emitted keyword fields are known, every frame of a fake dry-run session validates, the media header and modes match |
| Rust clients | `clients/core/tests/spec.rs`: events, media header, modes, client payload keys, brain examples parse |
| Rust brain | `clients/protocol/tests/spec.rs`: every client example decodes for each of its events, every payload accepts all of its schema's properties and rejects unknown ones |

`make test-protocol` runs all three.

## Changing the protocol

1. Edit the schema first, with an example for any new payload.
2. Update the brain and `clients/protocol/src/` (`lib.rs`
   for the clients, `brain.rs` for what the brain receives).
3. `make test-protocol`. A new optional field keeps v1; removing or renaming a
   field, or changing what a field means, needs v2 at a new path.

## Rules every client keeps

- Dry-run is the default mode: plan every event, post nothing.
- Guide mode never acts: the client itself refuses every input-posting line
  (click, press, type, element lines) in a guide session, whatever the brain sends.
- `session.create.platform` (`macos`, `windows`, `linux`; absent: the brain
  assumes its own OS) tells the brain which keyboard to plan for: ctrl
  shortcuts on Windows and Linux, where `cmd` is the Windows or Super key.
- Full-screen capture is the default; Private mode binds to one app instance
  (pid plus start time) and fails closed (no window, no frame; a foreign frame
  or a reused pid stops capture for good).
- Accessibility reads only the bound target. Secure text fields and everything
  under them are never read or listed. With a target app, another app's name
  never goes to the brain (`client.state.frontmost_app` is the target's name
  or null). On the whole screen, which the brain already sees, it is the
  frontmost app's process image name (`msedge`), never the client's own.
- Esc twice stops everything (`computer.input.nack` with scope `escape`). A client
  that draws clears its drawings on one Esc and says so (`draw.event` cleared).
- Drawings never post input and are never drawn over a password field.
- A client without UI denies every `confirm.request`.
- `client.state.front` is an opaque token for the foreground window, salted
  per client session (never a name, handle or pid); two windows of one app have
  two. The result of an `open` holds the token of the window it brought up. The
  first acting line of an answer carries the token of the window the planner was
  shown, so a window that came to the front meanwhile gets no input from it. A
  command that carries `expect`
  runs only if the foreground token and, when given, the focused element's
  role and title still match; otherwise the client refuses it with an error
  starting `context_changed` and posts nothing.
- The brain listens on loopback only unless the user opts into a remote brain.

## Saved routines

A client that owns local routines advertises `routines` in `session.create`.
Wait for `session.created.routines == true` before sending `routines.set`.
That message replaces the named plans in this session only. An empty list
clears them. Registration never starts a task or reads another client's files.

In Private mode, the last `task.updated` for a successful, user-started
planner task can include a `routine` candidate. Offer it for review before
saving. A done status alone is insufficient. Each step names a role and
label, or explicitly returns control to the planner. Roles are the client's
own names (`AXButton` on macOS, `button`, `field`, `link`, `tab`, `row` ... on
Windows and Linux). A search step references a one-based `word` in the
original request and, optionally, `words` (2 to 6): that many consecutive
plain words of it, as typed. A `submit` step (role and label of the search
field just typed into) is Return in that field: replay presses it only while
the client reports that field focused, and the submit asks as any other does.
In Drive, when the field does not have the focus after typing, the replay first
presses it by number. In Background it never does: the planner takes over.
No element numbers, coordinates, field values or raw typing commands belong
in a routine. A single left click can become a press on the named element
under it. For other gestures the element, when known, is only a hint for the
planner.

The user can type or say `run <name>` in the same target app, or `run <name>
with <words>`: one to six plain words that take the place of the request's own
in every `type` step and in the request (a plan that types nothing, or words
it could not hold, is no match, and the planner gets the sentence). Case,
punctuation, "please", "my" and "routine" around the name do not matter; the
name itself must be whole. A name that fits two routines, a routine saved for
another app, and Guide are refused with `error` code `routine` and a message for
the user; the session goes on. A realtime model gets the tool `run_routine`
with the names saved for the shared app, in an acting mode only. It takes the
same path, and the tool's answer is how the replay ended. An explicit Run
button sets `input.text.append.routine_only` to reject a missing routine
instead of treating the stale name as a new request. A unique,
enabled target in the current table goes through normal safety checks,
confirmation and client acknowledgment. An unresolved step passes the
original request and progress to the configured planner. A denial, a stop
or an uncertain acknowledgment ends the run. Guide never acts. Clients
without this capability keep the ordinary task flow.

### Conditions, outcomes and demonstrations

A client that stores conditions with a plan and counts replays also sends the
capability `routines.learn`, in a session with a target app. The brain confirms
it with `session.created.routines_learn == true`. Without it, none of the
messages below are sent, and a plan has neither `before` nor `after`.

A plan's `before` lists up to four controls that must be there before the
first step. Its `after` lists up to four that must have `appeared`, and up to
four that must be `gone`, after the last one. Each is a role and a title of a
named control, never a value. Titles with numbers, times or dates and private
names are left out. A missing `before` hands over to the planner before
anything is pressed. When `after` does not hold, the brain hands over too and
never reports the replay as done.

`routine.replayed` says how a replay ended, before the task's own end:
`{name, ok}`, with `checked: true` when `after` was seen, or with the 1-based
`step` and a `reason`:

| Reason | Meaning |
|---|---|
| `interface_changed` | No single enabled control has that role and name |
| `precondition`, `postcondition` | `before` or `after` did not hold |
| `refused` | The safety gate or the user said no to a step |
| `stopped` | The user stopped it. Not a failure |
| `planned` | The plan leaves the rest to the planner. Not a failure |
| `failed` | Anything else, such as a missing acknowledgment |
| `off` | The row said `off: true`, so the planner does the saved request |

A dry run changes nothing on the screen, so only `off` is reported for one.
When the client stops the session itself, no report may arrive. A row with
`off: true` keeps its name reserved. A verified planner run of it carries the
new plan in `task.updated.routine`, for the client to save as the next version.

`routine.demonstrated` carries what the user showed once, after agreeing to it:
the `request`, `steps` in the plan's own format, and the controls seen at the
start and the end. A client sends it only when the user ends the demonstration.
It never contains keys, field values, coordinates, or anything about another
app. Typing is word positions in the request, or a `plan` step. The brain
reads it with the rules for a saved plan and answers with one
`routine.review`: a `routine` the user may save, or a `reason` in words. It
starts no task and calls no model. A demonstration is data, never permission:
replayed steps pass the same gate and confirmations.
