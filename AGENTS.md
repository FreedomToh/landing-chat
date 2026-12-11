## Quality Assurance

Deterministic tools are the source of truth for
formatting, linting, type checking, and automated tests.

### Implementation workflow

1. Implement the requested changes.
2. Run `make fix`.
3. Run `make check`.
4. Resolve reported failures.
5. Submit the changes for review.

### Restrictions

- Do not manually review formatting or import ordering.
- Do not manually perform static type analysis.
- Do not duplicate automated linting checks.
- Do not inspect dependencies for known CVEs manually.
- Do not run expensive checks repeatedly without changes.
- Do not disable checks or weaken their configuration
  to make the implementation pass.
- Do not modify quality gate configuration unless
  explicitly requested.

### Token efficiency

- Use concise command output.
- Inspect only failed checks.
- Do not summarize successful checks.
- Do not read complete logs if targeted diagnostics
  are sufficient.
- Never delegate deterministic checks to another agent.
