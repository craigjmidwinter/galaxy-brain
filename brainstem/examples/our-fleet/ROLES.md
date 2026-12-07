# The roles in our fleet, and the generic words the docs use for them

The shipped docs describe primitives and name roles generically. Where a doc says one of the
words on the left, this is who filled that role in the fleet that built Brainstem. Nothing in
the stack reads this file, and nothing requires these roles: they are one way to divide the work.

| Generic word in the docs | Our fleet | What it does here |
|---|---|---|
| the Conductor, the Director | `conductor` | the one supervising session that drains the bus, dispatches within each project's granted autonomy, and decides what reaches the operator |
| the infrastructure owner, the panel owner, the security review | the platform steward (`platform-steward`) | the platform and infrastructure steward: the gate hosts, the Overview panel platform, the fleet secret store and its push config, TLS certificates, and security and privacy reviews |
| the reviewer, the portfolio reviewer, the correctness review, the brief's author | the portfolio steward (`oss-reviewer`) | the open-source portfolio steward: writes the specs and planning briefs, owns the stack-boundaries map, and gives correctness review and rulings under the operator's delegation |
| a project owner, a supervising session (for one product) | e.g. `product-steward` | a steward session that owns a product's roadmap and posts its project notes (`stem-note`) |

Citations such as "review condition C3" or "review item F1" in the docs are the numbered findings
of these reviews. The reviews themselves live outside the shipped repositories.
