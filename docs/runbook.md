# Runbook

## 1. First-time setup

### 1.1 Bootstrap (once, with administrator credentials)

```bash
cd infra/bootstrap
terraform init
terraform apply \
  -var 'github_repository=<owner>/streaming-top-series-br' \
  -var "github_subject_prefix=$(gh api repos/<owner>/streaming-top-series-br/actions/oidc/customization/sub --jq .sub_claim_prefix)"
# Add -var 'existing_github_oidc_provider_arn=arn:aws:iam::<account>:oidc-provider/token.actions.githubusercontent.com'
# when the account already has a GitHub OIDC provider (only one is allowed per account).
```

Newer repositories use GitHub's immutable OIDC subjects (`repo:owner@<id>/name@<id>`). The role trusts
both that form and the legacy `repo:owner/name` form. Back up `infra/bootstrap/terraform.tfstate` to
`s3://<state_bucket>/bootstrap/terraform.tfstate`, since this stack keeps its state locally.

Outputs: `state_bucket` and `deploy_role_arn`.

### 1.2 Secrets

Create the parameters **outside Terraform** so that the values never reach the state file:

```bash
aws ssm put-parameter --name /streaming-top-series/tmdb_api_key    --type SecureString --value '<TMDB key>'
aws ssm put-parameter --name /streaming-top-series/mdblist_api_key --type SecureString --value '<MDBList key>'
```

To rotate a key, run the same command with `--overwrite`. Running containers pick up the new value
on their next cold start.

### 1.3 GitHub configuration

| Kind | Name | Value |
| --- | --- | --- |
| Variable | `AWS_REGION` | `sa-east-1` |
| Variable | `AWS_DEPLOY_ROLE_ARN` | bootstrap output `deploy_role_arn` |
| Variable | `TF_STATE_BUCKET` | bootstrap output `state_bucket` |
| Secret | `ALERT_EMAIL` | address that receives alarms (optional) |
| Secret | `TRAKT_CLIENT_ID` | application ID for direct public reviews (optional) |
| Variable | `FEEDS_BASE_URL` | Terraform output `feeds_base_url` (enables the Pages workflow) |
| Environment | `production` | add required reviewers to gate deployments if desired |

For direct reviews, set the Trakt application ID in the GitHub `production` environment and
run **Deploy**. Only the Client ID is needed. The workflow passes it to the Lambda environment
as a sensitive Terraform input, so the identifier is in the encrypted state. To keep it out
of state, omit that input and set `app_env.TRAKT_CLIENT_ID_PARAM` to a SecureString path under
the project's SSM prefix. The site works without a Trakt ID using TMDB and MDBList.

Check the `trakt_comments` log event for the number of titles with eligible comments.
For a public check, look for `"via":"Trakt"` in the website JSON. If Trakt rejects a key
or rate limits requests, the job stops new Trakt calls for that invocation and uses the
fallback. Check `trakt_comments_failed` for the status code.

### 1.4 First deployment

Push to `main`, or run the **Deploy** workflow manually. For the first days, consider setting
`DRY_RUN = "true"` in `app_env` and checking the logged diffs before going live.

To deploy from a workstation instead:

```bash
cd infra/terraform
cp backend.hcl.example backend.hcl && cp terraform.tfvars.example terraform.tfvars   # edit both
make tf-init tf-plan tf-apply
```

## 2. Day-to-day operations

### Run on demand

```bash
aws lambda invoke --function-name streaming-top-series-sync \
  --cli-binary-format raw-in-base64-out --payload '{"dry_run": true}' /dev/stdout
# One job / one provider:  --payload '{"job": "movies", "providers": ["hbo"]}'
```

### Useful Logs Insights queries

```
fields @timestamp, event, provider, selected, add, remove, error
| filter event in ["selection_completed", "list_synced", "provider_failed", "removals_skipped"]
| sort @timestamp desc
```

### Inspect a snapshot

```bash
aws s3 cp s3://streaming-top-series-snapshots-<account>/snapshots/series/$(date +%F).json - | jq '.results[] | {provider, added, removed}'
aws s3 cp s3://streaming-top-series-snapshots-<account>/snapshots/movies/$(date +%F).json - | jq '{status, added, removed}'
```

### Renew the genre picks early

The horror and science fiction picks are renewed every seven days, at most 25 titles at a time. To
rebuild all of them on the next run, delete the stored set. This also clears the record of titles
already suggested:

```bash
aws s3 rm s3://<site bucket>/data/genre-picks.json
```

The job stops without changing the list if `horror` or `science-fiction` is missing or empty in MDBList.

## 3. Alarms and troubleshooting

| Alarm | Likely cause | Action |
| --- | --- | --- |
| `*-sync-errors` | A provider failed: TMDB/MDBList outage, invalid key or timeout | Filter the logs on `provider_failed`. HTTP 401 means rotate the key (§1.2); 429/5xx are usually transient, so re-run on demand |
| `*-sync-missed` | Schedule disabled, throttling, or the function was not deployed | Check the schedule state and Lambda throttles; invoke manually |
| `*-sync-dlq` | Async retries exhausted | Inspect the DLQ message, fix the cause, re-run, then purge the queue |
| `removals_skipped` (log warning) | The catalog returned fewer titles than `SAFETY_MIN_SELECTED`, or (movies) a provider failed | Usually upstream degradation; resolves on its own the next day. Confirm with a dry run |
| `provider_failed` mentioning `POST /graphql` with status 429 | JustWatch is rate limiting the job | The list and the site keep the previous titles. Wait before running it again; repeated runs extend the block |
| `provider_failed` mentioning `title.ratings` | IMDb dataset download failed | Transient: the job retries on the next schedule. Disable temporarily with `IMDB_RATINGS=false` (TMDB-only scores) |

## 4. Changing the selection criteria

All rules are environment variables (see `.env.example`). In AWS, change `app_env` in
`terraform.tfvars` (or the pipeline variables) and redeploy. No code changes are required.

## 5. Local scheduler (optional)

Before the AWS deployment, or as a fallback, the sync can run on a workstation with a systemd user
timer. Keep secrets outside the repository, in a file with mode 600:

```ini
# ~/.config/systemd/user/streaming-top-series-movies.timer
[Timer]
OnCalendar=*-*-* 06:15:00
Persistent=true

# ~/.config/systemd/user/streaming-top-series-movies.service
[Service]
Type=oneshot
ExecStart=%h/.config/streaming-top-series/run.sh movies
```

```bash
systemctl --user enable --now streaming-top-series-movies.timer
journalctl --user -u streaming-top-series-movies.service -n 50
```
