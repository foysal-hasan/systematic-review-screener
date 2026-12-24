# API of Systematic review screener

Create a key on the account page and send it as `Authorization: Bearer <key>`. Errors have a `code` and a `message` that can be shown to people. A running service describes every field at `/docs`.

| Status | Meaning |
|---|---|
| 202 | Accepted; the result follows in the background |
| 401, 403 | Not signed in, or not allowed |
| 402 | A limit of the plan is reached |
| 404 | Not found, also for things of other customers |
| 409 | Somebody else changed it first |
| 422 | The input cannot be used; the message says why |
| 429 | Too many requests; `Retry-After` says how long to wait |

## Systematic review screener

| Route | What it does |
|---|---|
| `POST /api/v1/systematic-review-screener/reviews` | A review question with its criteria. They cannot be changed later. |
| `GET /api/v1/systematic-review-screener/reviews` | Newest first, with the number of records in each. |
| `POST /api/v1/systematic-review-screener/reviews/example` | An invented review with 70 invented records from two databases. |
| `GET /api/v1/systematic-review-screener/reviews/{review_id}` | A review with its criteria. `I` marks inclusion and `E` exclusion. |
| `DELETE /api/v1/systematic-review-screener/reviews/{review_id}` | Also deletes its records and votes. |
| `POST /api/v1/systematic-review-screener/reviews/{review_id}/imports` | Reads the file in the background and marks duplicates. Read the imports until none is `working`. |
| `GET /api/v1/systematic-review-screener/reviews/{review_id}/imports` | Newest first, with counts of records, duplicates and skipped rows. |
| `GET /api/v1/systematic-review-screener/reviews/{review_id}/records` | In import order, with your own votes. Votes of others appear once a stage is decided. |
| `GET /api/v1/systematic-review-screener/reviews/{review_id}/search` | Finds records by words and by meaning. |
| `GET /api/v1/systematic-review-screener/reviews/{review_id}/records/{record_id}` | One record, with your own votes. Votes of others appear once a stage is decided. |
| `DELETE /api/v1/systematic-review-screener/reviews/{review_id}/records/{record_id}/duplicate` | Say that a record is not a duplicate after all, so that it gets screened. |
| `GET /api/v1/systematic-review-screener/reviews/{review_id}/next` | The next abstract for you. |
| `POST /api/v1/systematic-review-screener/reviews/{review_id}/records/{record_id}/vote` | Two equal votes decide a record. You can change your vote until then. The reply never says whether somebody else has voted, unless your vote decided the record. |
| `GET /api/v1/systematic-review-screener/reviews/{review_id}/conflicts` | Records on which two other people disagree. You are not told how they voted before you decide. |
| `POST /api/v1/systematic-review-screener/reviews/{review_id}/records/{record_id}/opinion` | Asks the AI about an abstract conflict that you can decide. It never decides anything. Read the conflicts until its status is no longer `working`. |
| `POST /api/v1/systematic-review-screener/reviews/{review_id}/records/{record_id}/decision` | Decide a conflict between two other people, or correct a decision. |
| `GET /api/v1/systematic-review-screener/reviews/{review_id}/fulltexts` | Records that passed abstract screening. |
| `PUT /api/v1/systematic-review-screener/reviews/{review_id}/records/{record_id}/retrieved` | Says whether the full text was found. `false` counts as not retrieved in the PRISMA diagram. |
| `GET /api/v1/systematic-review-screener/reviews/{review_id}/progress` | Counts decided records only, so that no number reveals a vote. |
| `POST /api/v1/systematic-review-screener/reviews/{review_id}/check` | Draws a random sample of undecided records to estimate recall. It comes first in every queue. |
| `GET /api/v1/systematic-review-screener/reviews/{review_id}/export.csv` | Every record. Decisions and votes appear once a record is decided. |

## Sign in

| Route | What it does |
|---|---|
| `POST /api/v1/auth/register` | Create an account and an organization. Always answers the same, also when the address is known. |
| `POST /api/v1/auth/verify` | Confirm an email address with the token from the message. |
| `POST /api/v1/auth/login` | Sign in and get the session cookie. |
| `POST /api/v1/auth/logout` | End this session. |
| `POST /api/v1/auth/request-reset` | Send a link for a new password, if the account exists. |
| `POST /api/v1/auth/reset` | Choose a new password with the token from the message. Ends every session. |
| `POST /api/v1/auth/accept-invitation` | Join an organization with the token from the invitation. |

## Account

| Route | What it does |
|---|---|
| `GET /api/v1/account/me` | Who is signed in, and for which organization. |
| `GET /api/v1/account/members` | The people in your organization. |
| `POST /api/v1/account/invitations` | Invite somebody by email. Needs the admin role. |
| `DELETE /api/v1/account/members/{user_id}` | Remove somebody from your organization. Needs the admin role. |
| `GET /api/v1/account/api-keys` | Your organization's API keys, without the keys themselves. |
| `POST /api/v1/account/api-keys` | Create a key for your own programs. It is shown only once. |
| `DELETE /api/v1/account/api-keys/{key_id}` | Make a key useless at once. |
| `GET /api/v1/account/ai-usage` | AI cost of your organization this month, and its limit. |
| `GET /api/v1/account/history` | The latest 100 changes to members, keys and plan. |
| `GET /api/v1/products` | The products of this service. |
