# Gmail OAuth for the ComBank scraper

This page is about the older Selenium service. To deploy the working scraper, see [interactive/DEPLOY.md](interactive/DEPLOY.md).

Use a trusted Google OAuth client to authorize read-only Gmail access and obtain a matching access token and refresh token. The scraper uses these credentials internally to retrieve ComBank verification emails. It has no HTTP interface for issuing, exporting or setting credentials.

## Configure the VPS

Set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` through your deployment's secret manager. Choose the credential source for the service. It checks these sources in order.

1. **MongoDB**. Configure `MONGODB_URI` and follow the [one-time seed instructions](MONGODB_SETUP.md). This is the preferred source across container restarts.
2. **Runtime environment**. Supply both `GOOGLE_ACCESS_TOKEN` and `GOOGLE_REFRESH_TOKEN` as service secrets. The seed script uses different variable names. Changing these service secrets will have no effect while the service loads an existing MongoDB record.
3. **Local backup**. The service can load `google_tokens.json` as a last resort. Restrict access to the service account. Container-local storage may disappear on redeployment.

Keep secrets out of source files, shell history, deployment logs and container images. Redeploy the service after changing its environment. Limit access to the service to trusted callers and use HTTPS for remote requests.

## Verify the deployment

Run these checks on the VPS.

```sh
curl --fail --silent --show-error http://localhost:8000/
curl --fail --silent --show-error http://localhost:8000/auth/status
```

Check the `authenticated` field in the second response. This checks Gmail credential status only. The bank login and transaction sync run separately through `POST /scrape`.

If a refresh fails, confirm which credential source the service used and that the tokens belong to the configured OAuth client. If authorization has expired or been revoked, obtain a new grant and update the active credential source. See [credential rotation](MONGODB_SETUP.md#rotate-exposed-credentials) if the old credentials may have been exposed.
