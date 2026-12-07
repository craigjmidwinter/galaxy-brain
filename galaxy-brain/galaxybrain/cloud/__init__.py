"""Cloud runners: machines that come and go on a cloud account (katra epic `cloud-runners`).

Slice 1, part (a): the provider interface, an in-memory fake, and the spend guards (a cost cap and a TTL) that wrap ANY provider. Nothing here talks to a
network, reads a credential or imports a cloud SDK; a real adapter is a separate module that implements `provider.Provider` and is wrapped by
`budget.Governor` exactly as the fake is.

DEFAULT OFF. Importing this package starts nothing and creates nothing; `gb cloud` (a later part) refuses to act until the operator turns it on.
"""
from __future__ import annotations
