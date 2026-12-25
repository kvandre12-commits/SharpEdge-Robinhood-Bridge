# Authoritative live decision engine — explicit contract probe

Date: 2026-12-04. Branch/worktree preserved; no existing strategy code changed.

## Question

Can SharpEdge scale by operating one level above legacy trading systems: model
faster, swap providers/models safely, and make live authority an explicit,
defensible, independently verifiable contract rather than scattered control
flow?

## What exists

The live path is materially sound:

`signal -> decide -> OrderIntent -> risk_check -> plan_command ->
awaiting_operator_confirm`

The strategy has explicit negative-gamma runner / positive-gamma fade playbooks,
edge-token lifecycle precedence, tighten-only analytics and whale vetoes, tiny
risk caps, kill switch, exact command routing, and no autonomous live submit.
The full existing suite passed: **159/159** before this probe.

## Contract gap found

The strategy was explicit in Python but its authority artifact was not:

- raw unversioned dict accepted by `decide()`;
- no live signal freshness gate;
- no policy/source hash in output;
- no stable gate ID or gate trace;
- no distinction between invalid input and model abstention;
- event/FVG context not explicitly labeled non-authoritative;
- no independent structural/safety verifier.

`trade_intent.py` is also **635 lines / 56 branch nodes**. It remains cohesive,
but this is the next scaling seam: policy, lifecycle, playbooks, and execution
routing are approaching separate responsibilities.

## Smallest working contract

Added (without modifying strategy) `authoritative_contract.py`:

1. Validates `sharpedge.signal.v1`, SPY allow-list, positive finite spot,
   positive/negative gamma, timestamp age <=20m, and price/bar staleness.
2. Calls the existing `decide()` exactly once (DRY: no duplicated strategy).
3. Routes proposals through existing `prepare_trade()`.
4. Requires proposal terminal status to be `blocked_by_risk` or
   `awaiting_operator_confirm`; `ready` is independently rejected.
5. Emits hashes for exact input, provider-neutral decision projection, explicit
   policy manifest, seven engine source modules, and the final receipt.
6. Names authority precedence and labels `event_radar` / `fair_value_gaps` as
   context, not live permission gates.
7. Independent `verify_receipt()` checks identity, current policy, exact input,
   intent presence, safe terminal status, route, and operator gate without
   rerunning the model.

## Tests

Added six tests; full suite now **165/165**:

- valid runner can only become `awaiting_operator_confirm`;
- stale signal rejects before model execution;
- provider metadata change preserves decision-input identity and outcome;
- modified receipt rejected by independent verifier;
- unknown gamma + stale price authority reject explicitly;
- policy names authoritative/non-authoritative surfaces and known debt.

## Real live-signal result

The phone's actual `SharpEdge-System/outputs/signal.json` was tested:

- signal timestamp: `2026-12-04T19:36:23.811780-05:00`
- top-level `gamma_regime`: `null`
- result: **invalid_input / stand_down**
- reason code: `input_contract.rejected`
- block: `gamma_regime_not_authoritative`
- execution: none
- independent verifier: **accepted**
- policy SHA256: `9c3e417fe93dc79dae2d81509535ec1164621cccc7dc66be65a5554a3692438b`
- receipt id: `57cfdb49cdbb2a7e67e9b6056e671aec09464273c67ca158303461b8e30d6107`
- issue / verify: 13.9 / 13.2 ms

This is the key finding: **invalid evidence and strategy abstention are not the
same state.** The contract makes the difference operational.

## Honest scale verdict

Yes, this architecture can scale in *model velocity and operational trust*:
providers and models can change behind stable input/decision identities; agents
can independently verify receipts; strategy can evolve while policy/source
hashes expose exactly what changed; order authority remains fixed outside the
model.

It does not yet scale as an institution: event surprise data, exact release-time
alignment, execution-quality reconciliation, durable trust keys, native gate
traces, and larger out-of-sample validation remain missing. Scale means adding
models behind the contract, not adding autonomous authority.

No novelty claimed. This is a probe over existing architecture, not a promotion
to live trading authority.
