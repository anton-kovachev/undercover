# Code standards

1. Keep it simple, do not overcomplicate.
2. Follow the SOLID patterns strictly focusing on Single Responsibility principle.
3. Comments only when necessary. Focus on self describing code.
4. Be concise: a short README and no emojis.
5. IMPORTANT: avoid overly defensive code. Handle exceptions only when necessary.
6. Use uv: ALWAYS `uv run`, NEVER `python3`.
7. TypeScript: strict mode, never `any`. Always assign and define types to variables
8. Python: same pattern as TypeScript promote heavy usage of typing annotations PEP 3107.
9. Add configuration and command support for runnng the project on different environments: local, development, production
10. Heavily usage on unit tests targeting at least 80% of the codebase.
11. Add also a higher level of integration tests verify the coordination between the project's modules
12. And finally we would like comprehensive suite of e2e (end-to-end) tests using playwright.
