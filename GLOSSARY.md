# agentworks

**agentworks** helps developers explore a change, agree on its scope and deliver it for human review.

## Planning and delivery

**Source repository** — The repository containing the product a developer wants to change. Its team instructions guide implementation and review.

**Repository onboarding** — An optional review of a **source repository** with the developer to fill gaps in planning, testing and delivery guidance for both **delivery tracks**.

**Approved spec** — The exact specification, **ticket breakdown** and supporting documents a developer has approved for delivery.

**Ticket breakdown** — A plan identifying each independently reviewable change, its target repository, its intended pull request, contributing work and dependencies.

**Delivery track** — One of two ways to coordinate work on an **approved spec**. The developer retains final review, merge and issue closure authority in both tracks.

**Guided** — The **delivery track** coordinated in a developer’s local session. The developer approves the work and separately approves publication of each pull request.

**Automated** — The **delivery track** in which submitting an **approved spec** authorizes unattended implementation, publication and review within the approved scope.

**Run** — One **Automated** delivery of an **approved spec**. It can span several **source repositories**, pull requests and approved revisions.

**Private Actions repository** — A developer’s private repository for coordinating **Automated** work and retaining the approved files, progress and verification evidence for each **run**.

**Playground** — A private **source repository** reserved for live acceptance exercises across both **delivery tracks**.

**Final review** — The developer’s assessment of the latest changes, verification evidence and outstanding findings before deciding whether to merge.

## Skills

**Skill** — Reusable instructions that guide a workflow or provide a method used within one.

**Organization skill** — A **skill** that an organization maintains separately and imports into agentworks to apply its engineering practices.

**Delivery capability** — A responsibility in a delivery workflow, such as reviewing architecture, preparing commits, managing issues or publishing pull requests. Each capability maps to an **organization skill**.

**Worker skill set** — The public **skills** and selected **organization skills** available to agents and subagents delivering work in **Automated**.
