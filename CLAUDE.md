# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Conventions

- Talk to the owner in Russian: short, specific, no calques. Log and CLI messages are in English.
- Commit only when asked. Don't run linters or formatters unless asked.
- Domain operations are methods of model managers or querysets: no `services.py` or `reports.py` modules.
- Use Django's `ValidationError`, not custom exception classes.
- No dataclasses for internal state. No trivial helpers or factories. Fold a single-use helper into its caller.
- Prefer Django's standard hooks to new attributes, for example `success_url` / `get_success_url`.
- Tests use pytest-django, never `django.test.TestCase`. URLs come from `reverse()` in `url_*` fixtures.
- Every `urls.py` sets `app_name` and nests routes with `include([...])`.

## Commands

The app and PostgreSQL 19 run in Docker; `justfile` wraps `docker compose`. Run tests and `manage.py` in the `web` container: `psycopg[c]` does not build on the host without `pg_config`.

```shell
just build && just up                     # build and start web + db; web runs migrate, then runserver_plus on 127.0.0.1:8000
just manage load_demo                     # task data: receipts + simulated Ozon/WB import; idempotent
just pytest                               # all tests
just pytest djangoapp/inventory/tests.py::test_return_puts_last_written_off_units_back
just pytest --create-db                   # after migration changes: addopts has --reuse-db
just manage makemigrations --check
```

- `just` pins the Docker context `default`. With another context, run the same commands through `docker compose run --rm web …`.
- Pytest options live in `pyproject.toml`: `--ds=wbozon.settings.testing`, `pythonpath = djangoapp`. Tests sit in each app's `tests.py`.
- CI (`.github/workflows/ci.yml`) runs pre-commit, then in Docker runs `makemigrations --check`, `migrate` and `pytest`.
- `uv.lock` is tracked. Update it with the current `uv`: an older uv rewrites the lock format.

## Architecture

Django project `wbozon` laid out like cookiecutter-django: `manage.py` at the root, the project package and apps in `djangoapp/`. Settings are split into `base`, `development`, `testing` and `production` and read through `django-environ`. Auth, sessions, admin and messages are deliberately not installed: the prototype has no login.

Apps and dependency direction: `dashboard → finance → inventory → catalog`. `integrations` writes into `inventory` and `finance`.

- **Writes go through managers.** `Receipt.objects.register`, `Sale.objects.register` and `SaleReturn.objects.register` validate, lock the product row (`select_for_update`), save, then call `FifoAllocation.objects.rebuild(product)`, all in one transaction. The forms (`dashboard/forms.py`, whose `save()` calls `register`) and the import both use these paths. A manual sale beyond stock fails with a `quantity` field error. An imported sale passes `allow_shortage=True` and stores `shortage_quantity`.
- **FIFO is materialized and rebuilt in full.** `FifoAllocation` rows say which receipt each sold unit came from. A return writes negative rows, putting back the last-taken units first. `rebuild()` deletes a product's rows and replays its operations ordered by `(date, StockMovement, pk)`: receipts, then sales, then returns within a day. That replay is what makes backdated changes exact.
  - `Sale.objects.get_available_quantity` must follow the same replay rules.
  - Stock on a date is `Receipt.objects.filter_in_stock(as_of)`: receipt quantity minus allocations dated up to that date.
- **Reporting is one SQL file.** `djangoapp/finance/sql/profit_by_product_marketplace.sql` uses `GROUPING SETS` to produce pair, product, marketplace and total rows. `Expense.objects.get_profit_report()` runs it. Revenue is sales minus returns, each on its own date. Cost is the allocations dated in the period. Margin is NULL when revenue ≤ 0. Drill-down views filter the same tables with the ORM.
- **Import.** Each client in `integrations/clients.py` (`OzonClient`, `WildberriesClient`) turns a marketplace response into plain operation dicts: `sale`, `return`, `expense` or `rejected`. In the prototype the responses come from `integrations/responses/*.json`.
  - `ImportRun.objects.run()` matches a marketplace product ID through `Listing` and a record through `external_id`, unique per marketplace. An unchanged record is skipped, a changed one is updated, a new one is created. FIFO is rebuilt once per affected product.
  - A malformed response (`KeyError`, `TypeError`, `ValueError`) rolls back the whole run but keeps the `ImportRun` row. Other errors mark the run failed and re-raise. Per-operation `ValidationError`s make the run "incomplete".
  - Known import limitations are listed in `docs/operations.md`, section 1.
- **Dashboard.** Class-based views in `dashboard/views.py`. `PeriodMixin` reads `date_from`/`date_to` from GET. With no period, or an invalid one, it falls back to the span of all dated operations. Templates use Tailwind 4 and flatpickr from jsDelivr, version-pinned with SRI `integrity` hashes: when changing a version, recompute the hash. Dates show as dd/mm/yyyy but are sent as ISO.
- `djangoapp/conftest.py` has the `demo_data` fixture: it runs `load_demo` and exposes the task's products and sales. Expected totals for December 2026:

  | Revenue | Cost | Expenses | Profit | Stock |
  |---|---|---|---|---|
  | 6 900 | 4 000 | 1 290 | 1 610 | 2 800 |

## Docs and planning

- `docs/architecture.md` — answers to task 1: diagrams and DB schema.
- `docs/operations.md` — answers to task 3 and the known limitations.
- Requirements are OpenSpec specs in `openspec/specs/`. The original change is archived under `openspec/changes/archive/`. Plan new work as an OpenSpec change.
- Deployment is Dokku with `dokku-postgres` (`Procfile`, `app.json`, `README.md`). Production requires `DJANGO_SECRET_KEY` and `DJANGO_ALLOWED_HOSTS`; `DATABASE_URL` comes from `postgres:link`.
