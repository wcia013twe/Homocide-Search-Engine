# Render deployment

Render runs the existing Streamlit UI as a free web service. It sleeps after idle periods and wakes when a researcher opens the URL. Streamlit records investigation requests in Lakebase and calls the existing Databricks research job. The job runs independently and retains its scheduled queue pickup. The Render service uses the production Lakebase database, so investigation and case actions affect shared data.

## 1. Prepare Databricks access

- Create a workspace service principal for Render and generate a Databricks OAuth secret. Use the workspace URL, application ID, and OAuth secret for `DATABRICKS_HOST`, `DATABRICKS_CLIENT_ID`, and `DATABRICKS_CLIENT_SECRET`.
- Create or map the principal's Lakebase Postgres login and use its role name as `PGUSER`. Use the existing endpoint's DNS hostname as `PGHOST`. As the database owner, apply the app's existing schema, table, and sequence grants for the new role. [Database setup and grant list](../hosting/setup_database.py)
- Grant `CAN_MANAGE_RUN` on the research worker and issue reporter and `CAN_USE` on the SQL warehouse. Grant `USE CATALOG` and `USE SCHEMA` for `homicide_research.research`, `SELECT` on `homicide_gold`, and `READ VOLUME` and `WRITE VOLUME` on `sources_documents`. Check the old app principal's grants if enabling any additional UI paths. The worker retains its own runtime identity and provider credentials.
- Check that workspace and Lakebase network policies permit the Render service to connect. If access is restricted by IP, use the service's outbound addresses and keep the existing storage access controls.

## 2. Deploy Streamlit and configure sign-in

1. Publish a reviewed release that matches the deployed worker's queue and database contracts to the Git repository connected to Render. In Render, create a Blueprint from `render.yaml` and supply the five prompted environment values. The service uses a free instance and manual deploys.
2. Create a Google OAuth web client. Register the exact deployed URL plus `/oauth2callback` as its authorized redirect URI. Use the Render-assigned URL or your configured custom domain.
3. Add a Render secret file named `secrets.toml`, then deploy. The startup command uses this file for Streamlit authentication. Use a random cookie secret. The values below are placeholders.

   ```toml
   [auth]
   redirect_uri = "https://YOUR-HOST/oauth2callback"
   cookie_secret = "REPLACE_WITH_A_RANDOM_SECRET"
   client_id = "YOUR_GOOGLE_CLIENT_ID"
   client_secret = "YOUR_GOOGLE_CLIENT_SECRET"
   server_metadata_url = "https://accounts.google.com/.well-known/openid-configuration"

   [researchers]
   "GOOGLE_ACCOUNT_SUBJECT" = "EXACT_EXISTING_DATABRICKS_RESEARCHER_ID"
   ```

4. A signed-in user with a verified email and no mapping sees their account ID and cannot enter the workspace. Confirm the account ID with the researcher before adding it. Map it to their exact existing application actor ID, which is the identity stored with their Databricks-hosted investigations. Deploy the updated secret file. Keep this mapping and OAuth credentials out of Git.

## 3. Verify and cut over

1. Check that `/_stcore/health` returns success. Verify that an anonymous session sees sign-in and an unmapped account cannot see research data.
2. Sign in as a mapped researcher and check that their existing cases open and the Dataset view loads. Submit one agreed test investigation and confirm that the Databricks worker starts immediately and the results become visible in Render.
3. Repeat the test while the Databricks-hosted Streamlit app is stopped. Have the researcher confirm they can return to their investigation from the Render URL.
4. Share the Render URL with researchers. Pause the Databricks UI's start and stop schedules after the cutover. Keep the old app available for rollback. If rollback is needed, start the old app and direct users to its URL. Both UIs use the same shared Lakebase data.
