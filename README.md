# Homicide Research

A Streamlit research workspace deployed on Databricks Apps. Researchers start investigations, review sources and coding decisions in shared cases, and approve records for the Dataset. Shared investigations, evidence, cases, approvals, and usage live in Postgres; source captures and private issue diagnostics live in a Unity Catalog volume.

## Source of truth

`main` is the source for both localhost and deployment. The deployed application was recovered into this checkout on 2026-11-25; do not develop against an older exported deployment directory. Local recovery backups and diagnostics under `local-audit/` are ignored by Git.

## Run locally

Install Python dependencies and authenticate to the configured Databricks workspace:

```sh
python -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
databricks auth login --profile pc
.venv/bin/python scripts/run_deployed_local.py
```

Open http://localhost:8501. The launcher reads `app.yaml`, resolves the deployed app's resource bindings, and uses your Databricks login for database access. Provider secrets remain in process memory. Localhost uses the shared research database and configured jobs: submitted investigations, edits, and issue reports are real. It binds only to the loopback interface and disables hosted proxy identity checks locally.

On WSL, keep the Python environment on the Linux filesystem, outside `/mnt/c` and OneDrive. Python imports and Streamlit's first-render source inspection perform thousands of filesystem checks; a Windows-mounted environment can add tens of seconds before the form appears. For example, create `~/.venvs/homicide-research`, install `requirements.txt` there, and use that environment's Python to run the launcher. The source checkout can remain here.

For an isolated local Postgres workflow, see `scripts/local_workflow.py`; that launcher requires a disposable Postgres database on port 55439.

## Deploy from main

Use the committed revision as the release artifact. The same `--ref` can be used for each target.

```sh
python scripts/release.py github
python scripts/release.py render
python scripts/release.py databricks-worker --workspace-root "$DATABRICKS_RELEASE_ROOT"
python scripts/release.py databricks --workspace-root "$DATABRICKS_RELEASE_ROOT"
```

GitHub uses the current Git login. Render uses the Render CLI login, deploys the exact commit, and checks the service health endpoint. Databricks uses the `pc` profile and the app's existing resource bindings. Set `DATABRICKS_RELEASE_ROOT` to the workspace folder that holds versioned releases. Apply any database migrations before activating a release that requires them.

Use a clean, verified `main` checkout. Check for newer workspace edits before synchronizing; recover any outstanding changes into Git first. For a coordinated app/worker release, upload to a new versioned workspace directory and verify its file hashes before activation. Point both the research job's `spark_python_task.python_file` and its environment's requirements dependency at that directory, then deploy the app snapshot from the same directory. Keep the previous job settings for rollback if the app deployment fails; do not overwrite source files underneath running workers.

```sh
databricks sync . /Workspace/Users/wcia013twe@gmail.com/homicide-research-releases/RELEASE --profile pc
# Update the research worker job's entry point and requirements path to RELEASE.
databricks apps deploy homocide-ai-research --source-code-path /Workspace/Users/wcia013twe@gmail.com/homicide-research-releases/RELEASE --mode SNAPSHOT --profile pc
```

Database migrations and app-role grants are applied explicitly through `hosting/setup_database.py` with the existing worker configuration. The database and case history are separate from the app filesystem. Researcher snapshot upload/download controls have been removed.

The investigation archive action requires `sql/postgres/008_archive_investigations.sql`, included in that setup step. Apply the migration before activating the updated app and worker. Archiving hides the investigation for the team, excludes its evidence from Review, and clears saved review choices referencing it. Saved snapshots, usage records, and past Dataset publications remain intact. Cases with only archived investigations are hidden from the library.

## Verify

```sh
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m compileall -q app.py research_app scripts hosting
```

Database integration tests require an explicit disposable `HR_COLLABORATION_TEST_DSN`. See `docs/search-testing-checklist.md` for research workflow checks and `docs/issue-reporting.md` for private diagnostics and GitHub issue delivery.
