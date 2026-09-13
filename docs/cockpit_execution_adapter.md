# Cockpit Execution Adapter Design

## Goal

Define the clean, honest adapter between:

- `SharpEdge-System` cockpit artifacts
- `SharpEdge-Robinhood-Bridge` command/risk/approval planning
- `code_puppy` ChatGPT Robinhood delegation packaging

This is a **planning + handoff** adapter.
It is **not** a direct live-order executor.

## Why this exists

Today the seam is real but implicit:

1. `SharpEdge-System` writes `outputs/signal.json`
2. `SharpEdge-Robinhood-Bridge` reads that signal and can build a gated trade intent
3. `code_puppy` can package a ChatGPT Robinhood delegation artifact

What is missing is a stable, explicit contract that says:

- what the cockpit is asking for
- what the bridge decided
- what the downstream ChatGPT connector should receive
- what approval posture applies

## Non-goals

This adapter must not:

- submit live orders directly
- bypass `operator_confirm_required`
- move trading strategy logic into the bridge
- move ChatGPT connector packaging into `SharpEdge-System`
- pretend a local MCP server exists when it does not

## Ownership split

### `SharpEdge-System`
Owns:

- `outputs/signal.json`
- strategy state
- trade-permission artifacts
- operator-facing analytics

Does not own:

- broker command classification
- broker handoff policy
- ChatGPT delegation packaging

### `SharpEdge-Robinhood-Bridge`
Owns:

- signal-to-broker-intent planning
- command classification
- routing policy
- approval policy
- risk guardrails
- intermediate handoff contract

Does not own:

- final ChatGPT connector prompt/text packaging
- direct connector execution

### `code_puppy`
Owns:

- ChatGPT Robinhood delegation artifact generation
- agent/runtime orchestration
- connector-facing handoff prompt packaging

Does not own:

- SharpEdge strategy truth
- Robinhood Bridge command policy

## Recommended repo placement

### Core adapter lives in `SharpEdge-Robinhood-Bridge`
Add a module:

```text
src/sharpedge_robinhood_bridge/cockpit_adapter.py
```

Reason:

- the bridge already owns `trade_intent.py`
- the bridge already owns `plan_command()` policy truth
- the bridge is the correct place to turn a cockpit signal into a broker-facing, approval-gated execution plan

### Final connector packaging stays in `code_puppy`
Use the existing ChatGPT delegation plugin as the downstream packaging layer.

Reason:

- `code_puppy` already owns `chatgpt_robinhood_delegate`
- that plugin already enforces `operator_confirm_required` for live-order style tasks
- it already writes `.json` + `.txt` handoff artifacts for the ChatGPT UI flow

## Proposed bridge module surface

File:

```text
src/sharpedge_robinhood_bridge/cockpit_adapter.py
```

Functions:

### `plan_signal_handoff(...) -> dict`
Primary orchestration entrypoint.

Suggested signature:

```python
def plan_signal_handoff(
    signal_path: Path | None = None,
    *,
    command: str = "order_submit",
    test: bool = False,
) -> dict:
    ...
```

Responsibilities:

1. load `signal.json`
2. run `decide(signal, test=test)`
3. if decision is `stand_down`, emit a stand-down handoff packet
4. if decision is `trade`, run `prepare_trade(intent, command=command)`
5. normalize the result into one stable adapter contract

### `build_handoff_packet(...) -> dict`
Build the stable contract without writing files.

Suggested signature:

```python
def build_handoff_packet(
    *,
    signal: dict,
    signal_path: Path,
    decision: dict,
    trade_result: dict | None,
    command: str,
    test: bool,
) -> dict:
    ...
```

Responsibilities:

- preserve source signal context
- preserve the bridge decision and route
- preserve approval posture
- preserve downstream delegation payload
- expose a stable shape that `code_puppy` can consume

### `write_handoff_artifact(...) -> Path`
Persist the normalized handoff artifact.

Suggested signature:

```python
def write_handoff_artifact(
    handoff: dict,
    out_dir: Path | None = None,
    *,
    latest_name: str = "robinhood_execution_handoff.json",
) -> Path:
    ...
```

Responsibilities:

- write a stable latest file
- optionally also write a timestamped copy for evidence

## Proposed CLI surface in the bridge

Extend `cli.py` with two subcommands:

### 1. `signal-plan`
Read the cockpit signal and print the normalized handoff packet.

```bash
python -m sharpedge_robinhood_bridge signal-plan
python -m sharpedge_robinhood_bridge signal-plan --test
python -m sharpedge_robinhood_bridge signal-plan --signal ~/SharpEdge-System/outputs/signal.json
```

### 2. `signal-handoff`
Read the cockpit signal and write the stable handoff artifact.

```bash
python -m sharpedge_robinhood_bridge signal-handoff
python -m sharpedge_robinhood_bridge signal-handoff --test
```

Output location:

```text
~/SharpEdge-System/outputs/robinhood_execution_handoff.json
```

Optional extra evidence artifact:

```text
~/SharpEdge-System/outputs/robinhood_execution_handoff_YYYYMMDDTHHMMSSZ.json
```

## Stable artifact contract

Schema name:

```text
sharpedge.robinhood_execution_handoff.v1
```

Recommended shape:

```json
{
  "schema": "sharpedge.robinhood_execution_handoff.v1",
  "generated_at": "2026-06-27T00:00:00Z",
  "source": {
    "product": "SharpEdge System",
    "signal_path": "~/SharpEdge-System/outputs/signal.json"
  },
  "signal_summary": {
    "symbol": "SPY",
    "spot": 620.15,
    "gamma_regime": "negative",
    "setup_tag": "failed_break_reclaim",
    "trade_gate": "pass"
  },
  "decision": {
    "action": "trade",
    "reason": "confirmed bullish runner"
  },
  "command_plan": {
    "command": "order_submit",
    "route": "chatgpt_delegate",
    "approval_policy": "operator_confirm_required",
    "status": "awaiting_operator_confirm"
  },
  "trade_intent": {
    "symbol": "SPY",
    "asset": "option",
    "side": "buy",
    "quantity": 1,
    "order_type": "limit",
    "limit_price": 2.15,
    "option_legs": []
  },
  "risk": {
    "ok": true,
    "blocks": [],
    "notes": ["Notional $215.00 within $1500.00 ceiling."]
  },
  "delegation": {
    "task_type": "order_submit",
    "broker_payload": {
      "symbol": "SPY",
      "asset": "option",
      "side": "buy",
      "quantity": 1,
      "order_type": "limit",
      "limit_price": 2.15,
      "time_in_force": "day",
      "option_legs": []
    },
    "constraints": "Do not execute without explicit operator confirmation.",
    "risk_notes": "Tiny-size SPY-only bridge path. Respect risk blocks and approval gate.",
    "required_result": "Return the exact order draft, any blockers, and wait for confirmation before submit."
  },
  "operator_gate": {
    "required": true,
    "next_step": "Pass this handoff into code_puppy chatgpt_robinhood_delegate packaging, then confirm in ChatGPT."
  },
  "notes": []
}
```

## Stand-down contract behavior

If `decide()` returns `stand_down`, the adapter should still write a valid handoff packet.

That packet should contain:

- the same schema
- source signal summary
- `decision.action = "stand_down"`
- no `trade_intent`
- no live-order `broker_payload`
- `operator_gate.required = false`
- a clear reason for no trade

This matters because "do nothing" is a first-class output, not an error.

## Downstream `code_puppy` surface

No governance change is required in `code_puppy`.
The simplest safe use is:

1. load `robinhood_execution_handoff.json`
2. read `delegation.task_type`
3. read `delegation.broker_payload`
4. read `delegation.required_result`
5. read `delegation.constraints`
6. read `delegation.risk_notes`
7. feed those fields into the existing `chatgpt_robinhood_delegate` tool

### Optional helper in `code_puppy`

If we want less glue later, add a tiny helper wrapper there:

```text
code_puppy/plugins/chatgpt_robinhood_delegate/
```

Suggested helper function:

```python
def build_delegation_from_bridge_handoff(handoff_path: str) -> ChatGPTRobinhoodDelegationOutput:
    ...
```

That helper would:

- load the bridge handoff packet
- map fields into `build_delegation_packet()`
- write the normal ChatGPT `.json` and `.txt` artifacts

Important: this helper belongs in `code_puppy`, not the bridge.
The bridge should not grow connector-prompt responsibilities.

## End-to-end flow

```text
SharpEdge-System/cockpit
    -> outputs/signal.json
    -> SharpEdge-Robinhood-Bridge signal-handoff
    -> outputs/robinhood_execution_handoff.json
    -> code_puppy chatgpt_robinhood_delegate
    -> outputs/chatgpt_robinhood_delegation.json
    -> outputs/chatgpt_robinhood_delegation.txt
    -> ChatGPT session with Robinhood connector
    -> explicit operator confirmation
```

## Why not put this adapter in `SharpEdge-System`

Because that would smear broker policy into the strategy repo.

`SharpEdge-System` should say:

- here is the signal
- here is the gate
- here is the setup

The bridge should say:

- here is the broker command category
- here is the route
- here is the approval posture
- here is the downstream handoff packet

That separation is clean, testable, and less stupid.

## Why not put the whole thing in `code_puppy`

Because `code_puppy` is the runtime/orchestration layer, not the Robinhood command-governance authority.

If the bridge policy lived there, we would blur:

- broker command truth
- runtime tool plumbing
- strategy artifacts

Gross. No thanks.

## Implementation phases

### Phase 1

- add `cockpit_adapter.py`
- add `signal-plan` CLI
- add `signal-handoff` CLI
- write `robinhood_execution_handoff.json`
- keep manual invocation of `chatgpt_robinhood_delegate`

### Phase 2

- add bridge tests for trade + stand-down handoff packets
- add a tiny `code_puppy` helper to consume the handoff file directly

### Phase 3

- optionally expose the bridge handoff path in Android/operator packet summaries
- optionally add freshness/status badges for the handoff artifact

## Recommendation

Build the adapter core in `SharpEdge-Robinhood-Bridge` and keep the ChatGPT connector packaging in `code_puppy`.

That gives us:

- one source of truth for broker command policy
- one source of truth for connector handoff packaging
- one stable contract between them
- zero fake autonomous live trading claims
