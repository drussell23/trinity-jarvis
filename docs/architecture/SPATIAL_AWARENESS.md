# Spatial Awareness

The assistant can answer questions such as "are there flights overhead?" from
public data. It answers and does nothing else: a spatial question never enters
O+V's GENERATE, VALIDATE and Iron Gate pipeline.

## Path of a question

```
 command text
   │
   ▼
 UnifiedCommandProcessor._execute_command_pipeline
   │  after self-voice suppression, before anything can submit a goal
   ▼
 spatial/router.py ── refused ──▶ says what it won't do; ends the command
   │             ─── clarify ──▶ asks the user; ends the command
   │             ─ not_spatial ▶ the rest of the pipeline
   │ spatial
   ▼
 spatial/adapter.py  SpatialAwarenessAdapter (kinds and places, no tool names)
   ▼
 GodsEyeViewProvider  the only code naming God's Eye View's tools
   ▼
 ReadOnlyMCPView      one named server; hides every other server on the client
   ▼
 core/mcp_service.py  the shared sterile client (governance/mcp_tool_client.py)
```

## How the router decides

1. **One rule, for the hard limit.** Tracking a specific vehicle or person, and
   flying anything, are refused. This does not depend on any model.
2. **What the capabilities declare, not example sentences.** The adapter declares
   each kind of thing it reads (`adapter.DECLARED`). Every plannable action declares
   what it does (its contract), and the plan audit declares what it means to change
   the world (to communicate, delete, spend). The router holds no example sentence,
   no verb list and no similarity threshold (`core.adaptive_exemplars`). Local
   embeddings: the same text always gets the same route, nothing leaves the machine,
   and classified text cannot talk the classifier into anything.
3. **A command is answered only when both hold.** Its words are closer to what the
   spatial capability reads than to what any other capability does, and its slots
   resolve: the kind of thing, and where (a place named in the words, here, or the
   screen). Until the user's own answered turns have earned a margin at
   `spatial_route.target_precision`, the words must say where; after that, words
   that say nowhere mean around the user.
4. **Anything else passes to the pipeline.** The router asks no question of its own.
   It used to: "book me a flight to tokyo" matched the word "flight" and was answered
   with "which place, and flights, ships, satellites or hazards?" (2026-11-23).
   Unhandled text reaching the pipeline cannot become code generation; see the next
   section.
5. **It learns from outcomes.** A turn the adapter answered, that memory vouches for,
   is learned as spatial; any other clean turn as not. A turn it took for spatial and
   could not answer teaches nothing.

Each decision is logged in the `spatial_route.2` JSON schema.

## Why unhandled text no longer reaches O+V

`facade.dispatch` Tier 3 and the application launcher raise a `CapabilityGapEvent`
when nothing can handle a request. `CapabilityGapSensor` used to turn those into
O+V work, so a person's words could become a route into code generation. The sensor
now drops gaps from those two sources unless
`JARVIS_CONVERSATIONAL_GAP_SYNTHESIS_ENABLED` is set. Gaps from inside the system
are unaffected. Gating at the sensor covers both sources in one place.

Still open, and not changed here: `RuntimeTaskOrchestrator._resolve_step` can send
a step to governance when `_is_code_change` matches, and can synthesize an ephemeral
tool through J-Prime as a last resort. Neither is reached by a spatial question that
the router caught, but ordinary multi-step goals still can.

## One client

`mcp_service.shared_mcp_service()` owns one client per process. The first holder
starts it, and the last to leave stops it. **Per process, not per machine:** the
supervisor hosting O+V and `backend.main` serving the assistant are separate
processes. God's Eye View is still one container that both connect to. A true
single client across processes would need a local daemon and a new authenticated
socket, which is more attack surface than two thin stdio bridges are worth today.

## Taint

Conversational reads all use one id, `conversation:spatial`. It is never an O+V
op's id, so reading the map does not make an O+V op need a human, and a conversation
cannot fill the bounded taint record and evict a real op's entry.

## Limits

- **No model-driven or voice test yet.** Routing is tested directly, not with live
  speech.
- **Location is macOS only.** Elsewhere, self-relative questions ask for a place.
- **Rules are English.**
- **Answers are public data.** They can be late or wrong, and they are labelled so.

## Screen-to-spatial fusion: designed, not built

"What flights are over this area?" currently asks for a place. To answer it:

```
 router: where.relative_to_screen
   ▼
 core_contexts/tools/screen.py  capture_screen()
   ▼
 local OCR only  (vision/adapters/ocr.py with use_claude=False)
   ▼
 extract candidate place names; never coordinates read from free text
   ▼
 geocode through the provider, then confirm:
   "You're looking at Seattle. Checking there."
   ▼
 SpatialAwarenessAdapter, as a named place
```

The rules it must keep:

1. **Local OCR, always.** `ocr_text_from_snapshot` defaults to `use_claude=True`,
   which would send the screen to a cloud API on a question about flights.
2. **Screen text is untrusted.** Anyone can put text on a screen. It passes through
   `external_telemetry_guard`, and only an extracted place name goes on.
3. **Respect the Vision denylist.** No capture from password managers or apps the
   VisionSensor denies, and no capture while the screen is locked.
4. **Ask when unsure.** With zero or several candidates, or a place the provider
   can't resolve, it asks. A map showing two cities gets a question, not a guess.
5. **Say what it read,** so a wrong read is visible.
6. **Nothing from the screen is kept** beyond answering.

A vision model could read pixel maps with no text later. That adds a model load on
the one GPU per question, so it should wait until OCR is shown to be insufficient.
