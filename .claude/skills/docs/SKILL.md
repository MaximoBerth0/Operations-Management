---
name: docs
description: Bring docs/ back in line with the code after a change to routes, permissions, errors, models, settings or module structure. Compares the live app against docs/modules and the overview pages, then edits only what drifted.
disable-model-invocation: true
---

# /docs

Optional argument: a module (`/docs orders`). Without one, cover the modules changed in the worktree and since the last commit that touched `docs/`; if there are none, all of them.

Invoking `/docs` is the explicit request CLAUDE.md requires to touch `docs/`. It does not cover `README.md`: report drift there, do not edit it. `app/assistant/design.md` is a design record, leave it alone too.

## Steps

1. Find the scope:

   ```bash
   git status --short app/
   git log -1 --format=%h -- docs/            # last docs commit
   git diff --stat <that commit> -- app/
   ```

2. List the real routes with their gates (permission, JWT, `X-Location-Id`, rate limit policy):

   ```bash
   .venv/bin/python -W ignore .claude/skills/docs/routes.py
   ```

   It imports the app with placeholder settings, no database needed. If the import fails, the API does not boot: report the error and stop, do not work around it.

3. Compare each module in scope against its page. The code is the source of truth, and every claim you write must be read in the code first.

   | In the docs | Source |
   |---|---|
   | "Endpoints" tables in `docs/modules/<module>.md` | the route list above |
   | "Error cases" tables | `app/<module>/exceptions.py` (class, status, `error_code`) |
   | flows and state diagrams | the service first, then the model: a guard in the service can be stricter than the model's |
   | roles and what each can do (`system_map.md`, `rbac.md`) | `app/common/constants/` |
   | file paths and folder tree (`system_map.md`, `architecture.md`) | the tree itself |
   | tables and constraints (`database_design.md`) | the models and `alembic/versions/` |
   | settings (`deployment.md`) | `app/infra/config.py`, `env.example` |
   | fixtures and commands (`testing.md`) | `tests/conftest.py`, `docker/docker-compose-test.yml` |

4. Edit only what is wrong or missing. Keep each page's structure, table format and tone; do not rewrite paragraphs that are still true. A new module gets a page with the same sections as its siblings (Purpose, Architecture, Flow, Endpoints, Error cases) and a row in `system_map.md`.

5. If the code looks wrong rather than the docs (a route without a permission, a transition the docs forbid), do not document the bug as intended. Leave that line and report it.

6. Review with `git diff docs/` and report, short: pages changed and why, drift found in `README.md` or `CLAUDE.md`, and suspected bugs. If nothing drifted, say so.

Do not commit.
