# LifeLink — Emergency Blood Donor Coordination Backend

When a patient needs blood urgently, families often spend precious hours phoning around or posting on WhatsApp groups.
**LifeLink** is a serverless AWS backend that matches a blood request with *compatible, eligible, nearby* donors and
notifies them automatically — while protecting donor and patient privacy.

> Built as a portfolio project to show production-minded cloud engineering: auth, event-driven design,
> least-privilege IAM, idempotency, observability, IaC, tests and CI.

## Architecture

```mermaid
flowchart LR
  C[Client app] -->|JWT| APIGW[API Gateway<br/>throttled]
  APIGW -->|authorize| COG[Cognito User Pool]
  APIGW --> API[Lambda: API router]
  API <--> DDB[(DynamoDB<br/>single table + 2 GSIs)]
  API -->|new request| Q[SQS queue]
  Q --> N[Lambda: Notifier]
  Q -. 3 failed tries .-> DLQ[Dead-letter queue]
  N --> DDB
  N -->|SMS| SNS[Amazon SNS]
  EB[EventBridge<br/>every 6h] --> X[Lambda: Expirer]
  X --> DDB
  DLQ --> AL[CloudWatch alarms] --> OPS[Email]
```

**Why async?** Creating a request must be fast and reliable; fanning out to up to 50 donors is slower and can fail.
SQS decouples the two, gives retries, and a DLQ + alarm means nothing fails silently.

## Request lifecycle
1. A signed-in user `POST /requests` (blood group, units, hospital, city, contact).
2. The API stores it and enqueues a message.
3. The **Notifier** finds donors in that city whose blood group is *compatible* (ABO/Rh matrix), who are
   *available* and past the donation **cool-down** (default 90 days), exact-group matches first, capped at 50.
4. A donor `POST /requests/{id}/respond` → they receive the hospital/contact details; the requester sees the donor's
   name and phone (the donor consents to this by responding).
5. The requester `POST /requests/{id}/fulfill`, or the **Expirer** auto-closes it after 72 h.

## API
All routes need `Authorization: <Cognito ID token>` except `/health`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Public health check |
| PUT | `/donors/me` | Create/update my donor profile |
| GET | `/donors/me` | My profile + eligibility |
| POST | `/donors/me/donations` | Record a donation (starts cool-down) |
| POST | `/requests` | Create a blood request |
| GET | `/requests?city=&blood_group=` | Open requests (use `%2B` for `+`) |
| GET | `/requests/{id}` | Details (owner also sees responders) |
| POST | `/requests/{id}/respond` | Pledge to donate |
| POST | `/requests/{id}/fulfill` | Owner closes the request |

## Data model (single-table DynamoDB)

| Entity | PK | SK | GSI1 (PK / SK) | GSI2 (PK / SK) |
|---|---|---|---|---|
| Donor | `DONOR#<userId>` | `PROFILE` | `DONOR#<city>#<group>` / `<userId>` | — |
| Request | `REQUEST#<id>` | `META` | `REQ#<city>#<group>` / `<STATUS>#<created>` | `STATUS#OPEN` / `<created>` *(sparse)* |
| Response | `REQUEST#<id>` | `RESP#<userId>` | — | — |

| Access pattern | How |
|---|---|
| My profile | GetItem `DONOR#me` |
| Donors to notify (city + group) | Query GSI1 per compatible group |
| Open requests in city for a group | Query GSI1, `begins_with OPEN#`, newest first |
| Request + its responders | Query PK `REQUEST#id` |
| Requests to expire | Query GSI2 `STATUS#OPEN` with `SK < cutoff` — no table scan |

Closing a request removes `GSI2PK`, so the "open" index stays small (sparse index).

## Security & privacy by design
- **Cognito** authentication on every route; user identity comes from the verified JWT claim, never from the request body.
- **Need-to-know data:** patient name and contact phone are hidden from the public listing; donors never expose their
  phone until they choose to respond; SMS text contains no patient name; logs mask phone numbers.
- **Least-privilege IAM** via SAM policy templates (the one `sns:Publish` on `*` is required for direct-to-phone SMS).
- Input validation (E.164 phones, enum blood groups, bounded units/lengths); conditional writes prevent double
  responses and double closing; DynamoDB encryption + point-in-time recovery; encrypted queues; API throttling.

## Reliability & observability
- At-least-once SQS delivery handled with idempotency (`notified_at` guard).
- Partial batch failure reporting → only failed messages are retried, then sent to the DLQ.
- Structured JSON logs (query with CloudWatch Logs Insights), X-Ray tracing enabled, alarms on DLQ depth and API 5xx.

## Run the tests (no AWS account needed)
```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
pytest -v          # unit + end-to-end flow using moto-mocked AWS
cfn-lint template.yaml
```

## Deploy
Requires AWS credentials and the [SAM CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html).
```bash
sam build
sam deploy --guided                     # optionally set AlarmEmail
# Real SMS later:  sam deploy --parameter-overrides NotifyMode=sns
```
Notifications are **simulated in logs by default** (`NotifyMode=log`), so deploying costs nothing for SMS.

## Try it
```bash
STACK=lifelink
out() { aws cloudformation describe-stacks --stack-name $STACK \
  --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
API=$(out ApiUrl); POOL=$(out UserPoolId); CLIENT=$(out UserPoolClientId)

# create + confirm a user, get a token
aws cognito-idp sign-up --client-id $CLIENT --username donor@example.com --password 'Passw0rd!x'
aws cognito-idp admin-confirm-sign-up --user-pool-id $POOL --username donor@example.com
TOKEN=$(aws cognito-idp initiate-auth --auth-flow USER_PASSWORD_AUTH --client-id $CLIENT \
  --auth-parameters USERNAME=donor@example.com,PASSWORD='Passw0rd!x' \
  --query AuthenticationResult.IdToken --output text)

curl $API/health
curl -X PUT $API/donors/me -H "Authorization: $TOKEN" -H "Content-Type: application/json" \
  -d '{"name":"Asha","phone":"+919876543210","blood_group":"O+","city":"Karur"}'
curl -X POST $API/requests -H "Authorization: $TOKEN" -H "Content-Type: application/json" \
  -d '{"patient_name":"Ravi","blood_group":"A+","units":2,"city":"Karur","hospital":"Govt Hospital","contact_phone":"+919000000001","urgency":"CRITICAL"}'
curl "$API/requests?city=Karur&blood_group=A%2B" -H "Authorization: $TOKEN"
```
Create a second user to respond to / fulfil the request. Notification output appears in the
`NotifyFunction` CloudWatch log group.

Clean up everything: `sam delete`.

## Honest limitations (good interview talking points)
- **Not a medical system.** Cool-down (90 days) and compatibility rules are configurable defaults; real deployments
  must follow local blood-bank/health-authority guidance and verify donors.
- **SMS in India** requires DLT sender/template registration; that's why SMS is opt-in via `NotifyMode`.
- City matching is exact-name based. Next step: geohash / location index for radius search.
- `GSI2` uses one constant partition key — fine at this scale; shard the key (e.g. `STATUS#OPEN#<0-9>`) for heavy load.
- No account deletion / consent-management endpoints yet (needed for DPDP/GDPR-style compliance).

## Roadmap
Geo-radius search • push notifications (FCM/SNS) • hospital/blood-bank verified accounts • admin dashboard •
account deletion & data export • CI/CD deploy with GitHub OIDC • load test with k6

## Resume bullets (adapt to what you actually build)
- Designed and built a serverless, event-driven blood-donor matching backend on AWS (API Gateway, Cognito, Lambda,
  DynamoDB, SQS, EventBridge) defined with SAM/IaC.
- Modelled a single-table DynamoDB schema with sparse GSIs to serve all access patterns without table scans.
- Implemented idempotent async notification fan-out with SQS partial-batch retries, DLQ and CloudWatch alarms.
- Applied privacy-by-design (need-to-know data exposure, PII-masked logs) and least-privilege IAM; added pytest/moto
  tests, cfn-lint and GitHub Actions CI.
