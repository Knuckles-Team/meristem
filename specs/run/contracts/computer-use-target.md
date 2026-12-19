# Seam: computer-use target and approval in a run

Provider: arbora ARBORA-OPS-R898.4
Consumer: meristem MERISTEM-RUN-R022.4

## Wire shape

Arbora binds the host ports a computer-use run needs before `iterate_run`: the target driver (`HostPorts.computer_use`, the `ComputerUseDriver` protocol of `meristem/runtime/computer_use_tier.py`), the target sandbox lifecycle (`HostPorts.target_sandbox`) and the approval waiter (`HostPorts.approval`). The loop dispatches `ComputerUseAction` envelopes through the bound driver and reads the effect marker the target surface declares on each action descriptor. A state-changing or unmarked action waits at the approval step through `ApprovalWaiter`, which arbora resolves through the existing approval state machine (`ARBORA-OPS-R898.4`); an approve dispatches the action, a reject fails the task and a timeout fails it. The target machine's action surface, observations, state ids, STALE_OBSERVATION, effect markers and per-OS behaviour belong to the systems-manager owner; meristem consumes them and derives none of them. No served record crosses this seam: the run stays in-process and meristem serves no MCP, server, API, A2A or store operation.

## Refusal codes

Harness: `COMPUTER_USE_DRIVER_UNAVAILABLE`, `COMPUTER_USE_SANDBOX_UNAVAILABLE`, `ApprovalWaiterUnavailable`, `ApprovalRejected`, `ApprovalTimedOut`, `SANDBOX_LIFECYCLE_INVALID`, `GOAL_CHECK_INCOMPLETE`. Target surface: `STALE_OBSERVATION`, propagated by the loop unchanged.

## Authoritative types

`ComputerUseDriver` and `TargetSandboxLifecycle` in `meristem/runtime/computer_use_tier.py`; `ComputerUseAction`, the observation envelopes and the state-id field in `meristem/runtime/events.py`; `ApprovalWaiter` and `ApprovalOutcome` in `meristem/host_ports.py`; the effect marker and the phase budgets in the received action descriptor and `ComputerUseConfig` (`meristem/graph/state.py`).

## Test vectors

The tests named by the `MERISTEM-RUN-R022` rows in `test-spec.md` hold the vectors: the approval wait, the stale propagation and the unbound-port refusals are asserted through `tests/test_computer_use_loop.py`.
