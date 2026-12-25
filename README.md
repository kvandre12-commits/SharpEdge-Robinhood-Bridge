# SharpEdge Robinhood Bridge

Focused Robinhood app-command logic for SharpEdge.

This repo exists to keep broker-facing command logic out of the wrong places.
It separates:

- capability registry
- command alias normalization
- approval-gated execution routing
- custom-logic candidates that are not yet source-verified

## Why a separate repo

`SharpEdge-System` should stay focused on trading-system artifacts and workflows.
`code_puppy` should stay focused on agent runtime, plugins, and OAuth plumbing.

This repo is the middle layer:

- **What command did the app ask for?**
- **Is it read-only research, active trading, or custom logic we still need to build?**
- **Should it route to public MCP read logic, approval-gated delegation, or a future custom handler?**

## Current command buckets

- `research_read`
- `active_trading_preview`
- `active_trading_write`
- `custom_logic_candidate`
- `unknown`

## Current route buckets

- `public_mcp_read`
- `chatgpt_delegate`
- `custom_logic_local`
- `custom_logic_required`
- `unknown`

## Example commands

Verified public research reads:

- `get_portfolio`
- `get_positions`
- `get_watchlist`
- `get_quote`

Approval-gated trading intents:

- `order_draft`
- `order_submit`
- `order_cancel`
- `order_replace`

Implemented custom logic:

- `create_watchlist` — create a workflow-state watchlist for organizing trading ideas
- `get_watchlists` — retrieve all local workflow-state watchlists available to the user
- `snapshot_credit_spreads` — capture the close-side 1DTE call/put credit-spread universe from a chain snapshot
- `bucket_credit_spreads` — score the next-open chain vs. the stored close snapshot and bucket the overnight slashers (default -90 / -75 / -45)

Custom-logic candidates we can build next:

- `update_watchlist`
- `get_option_watchlist`
- `get_option_chains`
- `get_option_instruments`

## Repo guidance

- `AGENTS.md`
- `docs/architecture.md`
- `docs/command_policy.md`
- `docs/governance_model.md`
- `docs/watchlist_workflow.md`
- `docs/cockpit_execution_adapter.md`
- `docs/app_ready_v0_1_0.md`
- `docs/roadmap.md`

Those files define what belongs here, what does not, and how command support should be classified without lying to ourselves. `docs/cockpit_execution_adapter.md` is the source of truth for wiring cockpit signal artifacts into approval-gated broker handoff planning. `docs/app_ready_v0_1_0.md` is the cleanest source for early app-conversion wording.

## CLI

Classify a command:

```bash
python -m sharpedge_robinhood_bridge classify create_watchlist
```

Run a local custom-logic command:

```bash
python -m sharpedge_robinhood_bridge run create_watchlist --payload '{"name":"Candidate","symbols":["AAPL","MSFT"]}'
```

List current workflow-state watchlists:

```bash
python -m sharpedge_robinhood_bridge run get_watchlists
```

Build a command plan:

```bash
python -m sharpedge_robinhood_bridge plan order_submit --payload '{"symbol":"SPY"}'
```

Plan a broker handoff directly from the current cockpit signal:

```bash
python -m sharpedge_robinhood_bridge signal-plan
python -m sharpedge_robinhood_bridge signal-plan --test
```

Write the stable cockpit-to-broker handoff artifact:

```bash
python -m sharpedge_robinhood_bridge signal-handoff
```

## Dev test

```bash
PYTHONPATH=src python -m unittest discover -s tests -p 'test_*.py'
```
