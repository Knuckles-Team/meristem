# Seam: a computer-use session on a person's or an operator's host

Provider: systems-manager CONN-SYSTEMS-MANAGER-COMPUTER-USE-R002
Consumer: meristem MERISTEM-RUN-R022.2
Provider: systems-manager CONN-SYSTEMS-MANAGER-COMPUTER-USE-R003
Consumer: meristem MERISTEM-RUN-R022.3
Provider: systems-manager CONN-SYSTEMS-MANAGER-COMPUTER-USE-R016
Consumer: meristem MERISTEM-RUN-R022.12
Provider: scion-sdk SCION-COMPUTER-USE-R001.1
Consumer: meristem MERISTEM-RUN-R022.11

## Wire shape

The host opens the session, asks for approval and consent, and binds the driver. The run receives `target_class` and `session_id` in the task. The driver takes both ids on each call. The harness calls observe, act and stop; it never calls open.

## Refusal codes

`STALE_OBSERVATION` leads to one new observation. `HUMAN_CONTROL` suspends the task. `SESSION_ENDED`, `SESSION_SCOPE_EXCEEDED` and `SECURE_FIELD` fail it. The loop passes each code on unchanged.

## Authoritative types

The target classes and the session machine are in the shared session contract of the connector SDK. The received task fields are in `meristem/graph/state.py`.

## Test vectors

`tests/test_computer_use_loop.py` (planned) holds one vector for each code and class.
