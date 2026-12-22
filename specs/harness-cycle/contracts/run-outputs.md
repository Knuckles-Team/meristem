# Contract: the outputs of a completed run

Provider: meristem MERISTEM-HARNESS-CYCLE-R106
Consumer: arbora ARBORA-OPS-R021.4.11

The harness names what a completed run made. The host stores it.

## Wire shape

- Input: `ToolStepResult.outputs`, a tuple of `{title, uri, server, digest, media_type?, kind?}`. The host fills it for a tool that writes and leaves it empty for a read.
- Output: `result.outputs` of the terminal `graph_complete` event: `[{title, digest, media_type, kind?, uri?, server?, step_index?}]` with at most 64 entries, and `result.outputs_dropped`, an integer of 0 or more. The first entry is the final answer. It has no `uri`, no `server` and no `step_index`.

## Refusal codes

The harness refuses nothing here. A run that does not complete carries neither field.

## Authoritative types

- `ToolStepResult` in `meristem/host_ports.py` and `RunResult` in `meristem/graph/state.py`.

## Test vectors

- `tests/harness/test_run_outputs.py` (new).
