# MongoDB token storage

The scraper reads the Gmail OAuth grant from MongoDB first. It falls back to `GOOGLE_ACCESS_TOKEN` and `GOOGLE_REFRESH_TOKEN` in the service environment, then to a local `google_tokens.json` backup. The service can refresh expired access tokens and save updated credentials to MongoDB and a local backup. Protect both locations as secrets.

## Configure the database

Use a restricted MongoDB account with access to the token collection. Allow connections only from the service and trusted administrative hosts. Supply the following values through your secret manager or a private, untracked `.env` file on the host running the seed script.

```dotenv
MONGODB_URI=<your-mongodb-connection-string>
GOOGLE_CLIENT_ID=<your-google-oauth-client-id>
GOOGLE_CLIENT_SECRET=<your-google-oauth-client-secret>
MONGODB_DB_NAME=combank_scraper
MONGODB_COLLECTION_NAME=google_tokens
```

The last two settings show the defaults. Configure the service with the same database, collection and OAuth client. Keep credentials out of Git, Compose files, shell history, build contexts and logs.

## Seed the grant

1. Use a trusted Google OAuth flow with the configured client and the `gmail.readonly` scope to obtain an access token and refresh token.
2. On a trusted machine with access to the database, supply the pair as `ACCESS_TOKEN` and `REFRESH_TOKEN` in the seed process environment. Both values are required. These names are specific to the seed script.
3. Run the script from the repository with its Python dependencies installed.

```sh
python3 seed_tokens.py
```

The script writes the document with ID `google_oauth_tokens`. Check the target database before confirming an overwrite. Remove the temporary token variables from the administrative environment after seeding.

## Verify the setup

After deploying, check the service locally on the server.

```sh
curl --fail --silent --show-error http://localhost:8000/auth/status
```

Look for `"authenticated": true`. Because the service also supports fallback sources, verify the source in service logs or check for the document ID in MongoDB without printing its contents. Gmail authentication alone cannot confirm a successful bank login.

## Troubleshooting

- **Database connection failed.** Check the URI, database permissions, TLS configuration and network access from both the service and the seed host.
- **Missing credentials.** Confirm the deployment and the seed script use the same database and collection. Check that the seed operation completed.
- **Refresh failed.** Confirm the stored grant belongs to the configured Google OAuth client. If the grant has been revoked or expired, reauthorize and run the seed script with the new values. A stale database record can take precedence over newer service environment values.

## Rotate exposed credentials

Removing a public route or editing a committed file does not invalidate previously exposed credentials. If credentials appeared in source history, logs or an unauthenticated response, treat them as compromised.

1. Close the exposure and revoke the affected application's Gmail grant in the Google account. This interrupts Gmail access until reauthorization.
2. Rotate any exposed OAuth client secret in Google Cloud and replace its value in the service and seed environment. Rotate any exposed MongoDB credentials as well.
3. Authorize a fresh Gmail grant, reseed the database and replace or remove stale fallback credentials, including local backups. Updating the service environment alone leaves the database record unchanged.
4. Restart the deployment with the new settings, verify Gmail status and review access logs for unexpected activity. Avoid logging token values during the investigation.
