
# AGENTS.md

## Engineering Principles

- Follow SOLID, DRY, KISS, and YAGNI principles.
- Prioritize correctness, readability, maintainability, and simplicity.
- Follow PEP 8 and idiomatic Python practices.
- Avoid unnecessary abstractions and overengineering.
- Implement only the requested requirements.
- Make reasonable assumptions explicit.

## Architecture

- Choose an architecture appropriate to the project size.
- Maintain separation of concerns.
- Separate business logic from HTTP handlers and persistence when applicable.
- Keep functions and classes focused on a single responsibility.
- Use dependency injection where it provides meaningful benefits.
- Prefer composition over inheritance when appropriate.

## Python Code Quality

- Use descriptive variable, function, and class names.
- Use type hints for function parameters and return values.
- Avoid magic numbers, duplicated logic, and dead code.
- Prefer early returns over deeply nested conditions.
- Use docstrings and comments where they provide meaningful context.
- Follow framework-specific conventions when applicable.

## Validation and Error Handling

- Validate external input at application boundaries.
- Handle expected exceptions explicitly.
- Never silently swallow exceptions.
- Return clear and consistent error messages.
- Do not expose sensitive information or internal implementation details.

## Security and Data Integrity

- Never hardcode credentials, API keys, or secrets.
- Use environment variables for sensitive configuration.
- Prevent injection vulnerabilities and unauthorized access.
- Use database constraints and transactions where appropriate.
- Consider concurrency and race conditions when relevant.

## Performance

- Avoid unnecessary computations and database queries.
- Prevent N+1 query problems when using an ORM.
- Use pagination for potentially large collections when required.
- Consider time and space complexity.
- Avoid premature optimization.

## Testing

- Write meaningful automated tests using pytest or the framework's testing tools.
- Cover expected behavior, validation failures, and edge cases.
- Keep tests deterministic and independent.
- Run focused tests after each implementation phase.
- Keep test output concise.
- Inspect detailed logs only when failures occur.
- Resolve test failures before proceeding.
- Run the full test suite during final verification.
- Report actual test and verification results.
- Never weaken tests merely to make them pass.
- Never claim successful verification without execution.

## Dependencies

- Prefer the Python standard library when sufficient.
- Introduce third-party packages only when justified.
- Declare actual project dependencies.
- Avoid unused dependencies.

## Documentation

- Provide a README with setup, execution, and testing instructions.
- Document important architectural decisions and assumptions.
- Clearly communicate known limitations and trade-offs.

## AI Collaboration Workflow

- Read and understand all requirements before implementation.
- Propose a concise implementation plan.
- Document implementation phases in IMPLEMENTATION_PLAN.md.
- Keep the implementation plan updated as work progresses.
- Prioritize mandatory requirements over optional enhancements.
- Implement incrementally and verify each meaningful change.
- Explain significant technical decisions and their trade-offs.
- Report unresolved issues honestly.
- Keep changes focused and respect the exercise time limit.
- Never fabricate implementation or test results.
