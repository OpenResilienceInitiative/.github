# Put delivered work in the right test queue

A tester needs one release and one place to look. The job runs every 20 minutes in the organisation repository and searches for merges into dev over the last three hours. It does not deploy software, promote a ticket past internal QA or change the project's field type.

## Example for the QA team

Imagine a calendar change planned for v2.0.22. The backend merges first while the screen is still under review. The card stays in place. Once the final reviewed change reaches dev during the approved v2.0.21 integration window and is explicitly marked complete, the job replaces the planned version with v2.0.21 and moves the issue to QA internal. A tester still has to check the deployed build. Client acceptance stays with the client.

The job checks project access, validates the configured windows and checks GitHub’s response before posting a successful handoff. Preview mode can report read-only access. A preview alone cannot prove that the credential will be able to write issue fields.

## When to move a ticket

For a complete delivery that must stay open for acceptance, put `QA-ready: ORISO-Admin#123` on its own line with the actual repository and issue number. Start a line with a closing reference such as `Closes #123` only for complete work when closure is authorised. Exclude examples and comments. `Issue: #123`, `Refs #123` and `Part of #123` appear in the run summary for a person to check. A partial reference cannot establish delivery. If several services are involved, keep the same issue and list each remaining change in its checklist.

The issue needs an owner. A listed independent human must have approved the merged revision. An unresolved change request, missing evidence or an open linked PR prevents a move. Kio is an automation identity. It cannot provide the required human approval. Cancelled and duplicate issues, held cards and cards already in QA or Done stay where they are.

For each eligible merge, match the GitHub merge timestamp to exactly one approved integration window. The start is inclusive and the end exclusive. Use the actual integration cutover, which may differ from the staging date. Missing or overlapping matches and unknown release names stop that move. Replace all previous release choices with the one matched option, check the returned selection, then advance the card. A retry after a status failure can reuse the verified selection. GitHub does not offer a single transaction across these fields. A failed comment after a successful move requires manual follow-up.

## Activate in two steps

1. Keep writes disabled. An organisation administrator must grant the dedicated credential access to read PRs and reviews, read and update issues and their organisation fields, comment on issues and update the roadmap. Check repository access for each participating service. Keep the credential in Actions secrets only. Verify the roster against current human reviewer policy.
2. Enter the approved UTC integration windows in the repository variable. Run manually on main with preview enabled. Review the Actions summary, including partial links and rejected cases. Only enable scheduled writes after checking the preview with the team. Remove the write switch to stop further changes. Use an explicit preview for historical recovery before considering a longer lookback.

Operators can use the following **illustrative** configuration. These dates are synthetic.

```text
Secret: ORISO_PROJECT_AUTOMATION_TOKEN
Variable: ORISO_RELEASE_WINDOWS
[["2030-01-01T00:00:00Z","2030-01-15T00:00:00Z","v9.0.1"],["2030-01-15T00:00:00Z","2030-02-01T00:00:00Z","v9.0.2"]]
Variable after validation only: ORISO_QA_WRITES=enabled
```

The action deliberately excludes exploratory branches. A manually edited future ticket keeps its plan until delivery. Choosing multiple releases by hand remains possible outside this job.

## Issue ownership

The scheduled run also checks open issues created within three hours in ORISO repositories and .github. It adds known team authors without replacing existing assignees. Kio maps to Storypapst. Unknown authors stay unassigned unless someone already owns the issue. Add implementers when they take over. Preview this independently before setting `ORISO_OWNER_WRITES` to `enabled`. Manual preview overrides both switches. An ownership failure stops that run before QA moves.
