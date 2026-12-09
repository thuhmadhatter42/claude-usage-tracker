### Agent export, format v1 (any agent system -> jusage)

One JSON file that tells jusage which calls an agent system made on which Claude account and when. jusage turns it into one line on the meter: how many points of Session or Weekly that system used. The line shows on the Mac that has the file as a source (`jusage agents add <path>`), is never written into a shared report and never reaches another person's Mac.

The writer owns the file and its delivery to the Mac that reads it. jusage owns this format.

```json
{"format": "jusage-agent-export", "version": 1,
 "source": "my-agents", "label": "My agents", "host": "Server",
 "generated": "2026-12-09T12:35:00-08:00", "covers_from": "2026-12-01T12:35:00-08:00",
 "spans": [
  {"account": "11111111-1111-1111-1111-111111111111", "kind": "responder", "model": "claude-sonnet-5-5",
   "start": "2026-12-09T11:20:02-08:00", "end": "2026-12-09T11:22:31-08:00",
   "input": 12, "cache_5m": 0, "cache_1h": 40211, "cache_read": 380112, "output": 2210}]}
```

| Field | Rule |
|---|---|
| `format`, `version` | Exactly `jusage-agent-export` and `1`. Any other version is refused. A change of meaning is version 2. |
| top level and span keys | Exactly the keys above. An unknown or missing key is refused. |
| `source` | Short id, `[a-z0-9-]{1,32}`. |
| `label` | What the person sees: 1 to 16 characters, one line. |
| `host` | Short host name of the Mac the calls ran on (`socket.gethostname().split(".")[0]`, the `host` of that Mac's jusage report). |
| `generated` | When the file was built. Rewritten on every pass even when nothing changed: it is the freshness proof. jusage greys the line when it is 15 minutes old or more. |
| `covers_from` | Every call that started at or after it is in `spans`. A meter whose period starts earlier gets no line. |
| times | ISO 8601 with an offset, always. A time without one is refused. |
| `spans[]` | One per call with any tokens. `end` is after `start`. A long-running session is one span from its start to its last message. |
| `account` | The claude.ai account uuid the call ran under (`accountUuid` in that config folder's `.claude.json`). A call with no known uuid is left out. |
| `kind` | `judge`, `probe`, `responder` or `handed`; shown by `jusage agents`. |
| `model` | Full model id as Claude reports it. jusage prices it from its own table; an unpriced model counts as $0 on both sides of the share. |
| count fields | Whole numbers, 0 or more, jusage's ledger columns. `cache_1h` is `ephemeral_1h_input_tokens` (0 if absent). `cache_5m` is `ephemeral_5m_input_tokens` if present, else the total cache write minus `cache_1h`, never below 0. |
| never in the file | Titles, prompts, run ids, session ids, paths, dollar amounts. |
| size | At most 2 MB; a bigger file is refused. |
| writing | Temp file, then rename. One writer per Mac. Keep it outside every synced or shared folder; `jusage agents add` refuses a path inside the shared reports folder. |

The share is points of the meter: `meter % x agent $ / account $` over the meter's period, all at API rates from jusage's price table. `account $` is every reporting Mac's spend on the account plus whatever the agent system spent that the reports do not yet hold (the report from the agent's own `host` is trusted up to its `generated`). The number is an estimate and always shows with `~`.

Refusal kinds (`jusage agents`, `jusage doctor`, the panel banner): `missing`, `unreadable`, `bad_format` (names the field), `version` (names the version).
