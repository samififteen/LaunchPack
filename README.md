# LaunchPack

**Turn one product URL into a launch-directory submission pack.**

A buyer enters a public product URL, sees a free preview (product name, one tagline, the rest blurred), pays **$8 one time** through Dodo Payments hosted checkout, and gets a private results page with copy buttons and a ZIP download.

Built as brand-new code with **Python, FastAPI, Jinja templates, Tailwind via CDN, Three.js via CDN for the 3D landing scene, MongoDB Atlas** and a Render blueprint. All keys come from environment variables.

---

## Contents

- [What the pack contains](#what-the-pack-contains)
- [Flow](#flow)
- [Project layout](#project-layout)
- [Run locally](#run-locally)
- [Environment variables](#environment-variables)
- [Provider setup](#provider-setup)
- [Test each step](#test-each-step)
- [Deploy to Render](#deploy-to-render)
- [Directories checklist](#directories-checklist)
- [Security notes](#security-notes)
- [Docs used](#docs-used)
- [Limits and notes](#limits-and-notes)

---

## What the pack contains

- 5 taglines, each under 60 characters
- Descriptions capped at 50, 150 and 500 characters
- Logo and brand colours from the Context.dev brand API (called only after payment)
- Screenshot from Context.dev (called only after payment)
- Suggested categories and tags
- Maker's first comment
- Submission checklist read from `directories.json`
- ZIP with the copy, JSON, brand data, screenshot, logo and checklist

Copy uses only facts found on the submitted page. Every number in generated copy must also appear in the site text or facts, and common unbacked marketing claims (for example "trusted by" or "award-winning") are rejected unless the same phrase appears on the site. Anything ungrounded is replaced with grounded fallback text. The LLM prompt forbids inventing features, users, numbers or claims, and treats page text as untrusted data.

---

## Flow

1. **Landing page** `/`: one headline, URL input, sample pack, price $8 one time, legal links.
2. **Free preview** `POST /preview`: validates the URL (public HTTP/HTTPS only), rate-limits per IP, runs **one** Context.dev markdown scrape, generates one tagline, stores the site text, redirects to `/preview/{id}`. The page shows the product name, one tagline and a blurred view of the rest.
3. **Unlock** `POST /preview/{id}/checkout`: creates a pending order and a Dodo Payments checkout session (`POST {test|live}.dodopayments.com/checkouts`) with `metadata.order_id` and `metadata.preview_id`, then redirects to the hosted `checkout_url`.
4. **Webhook** `POST /webhooks/dodo`: verifies the Standard Webhooks signature (`webhook-id`, `webhook-timestamp`, `webhook-signature`, `whsec_` secret), records the order once, and schedules pack generation.
5. **Pack generation**: Context.dev screenshot + brand lookup, grounded copy, checklist from `directories.json`. Success sets the order to ready.
6. **Private results page** `/pack/{token}`: copy buttons, screenshot, brand colours, checklist and `/pack/{token}/download.zip`. The token is random and unguessable. If generation fails, the page offers a free retry; no new checkout or order is created.
7. **Admin** `/admin` and `/admin/orders.csv`: HTTP Basic auth with `ADMIN_PASSWORD`. CSV columns: order ID, date, amount, currency, status, pack status, payment ID, product URL, preview ID.

Payment status comes from the webhook, not the browser redirect. The redirect page `/checkout/success?order_id=...` only polls order status.

---

## Project layout

```text
LaunchPack/
├── app/
│   ├── main.py            # FastAPI routes and app factory
│   ├── config.py          # Environment settings
│   ├── db.py              # MongoStore (Atlas) + MemoryStore (dev/tests)
│   ├── security.py        # URL/SSRF validation, webhook signatures, admin auth
│   ├── context_client.py  # Context.dev scrape/screenshot/brand client
│   ├── dodo.py            # Dodo Payments checkout client + webhook field parsing
│   ├── llm.py             # Swappable LLM module + grounded fallback + validation
│   ├── pack.py            # Facts, brand cleanup, checklist, pack markdown
│   └── templates/         # Jinja + Tailwind CDN pages, Three.js 3D landing (mobile friendly)
├── scripts/
│   ├── setup_dodo_test.py # Creates the $8 test product + webhook, writes .env
│   └── setup_dodo_live.py # Creates the $8 live product + webhook, writes .env
├── tests/                 # 79 pytest tests covering every flow step
├── directories.json       # Empty template entry; add your real directories
├── .env.example
├── requirements.txt
├── requirements-dev.txt
├── render.yaml            # Render Blueprint
└── README.md
```

---

## Run locally

```bash
cd LaunchPack
python -m venv .venv
source .venv/Scripts/activate        # Windows Git Bash
# source .venv/bin/activate          # macOS / Linux
pip install -r requirements-dev.txt
cp .env.example .env                 # then edit values
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>.

Local behaviour without keys:

- **Preview works without keys** if `CONTEXT_DEV_API_KEY` is empty: the app calls Context.dev's documented keyless markdown scrape (rate limited by Context.dev). Add a key for production use.
- **No `MONGODB_URI`**: the app uses an in-memory store and logs a warning. Data is lost on restart.
- **No `GROQ_API_KEY`**: the LLM module falls back to the grounded `rules` provider. Copy is built from site sentences, headings and keywords.
- **No Dodo keys**: the "Unlock full pack" button shows a clear "Payments are not configured" message. Checkout cannot start until keys are set.

Run the tests:

```bash
.venv/Scripts/python.exe -m pytest -q     # Windows
# .venv/bin/python -m pytest -q           # macOS / Linux
```

No network or real API keys are needed for the tests. They use a fake Context.dev client, the grounded rules provider, a mock HTTP transport for Dodo, and signed Standard Webhooks payloads.

---

## Environment variables

Copy `.env.example` to `.env`. On Render, set these in the service's Environment tab.

| Variable | Default | Notes |
| --- | --- | --- |
| `ENVIRONMENT` | `development` | Runtime label. |
| `APP_BASE_URL` | `http://127.0.0.1:8000` | Public URL. Used in Dodo `return_url`. Set to your Render URL in production. |
| `CONTACT_EMAIL` | empty | Shown on `/contact` and linked from legal pages. Set a real inbox. |
| `ADMIN_PASSWORD` | empty | Password for `/admin` and `/admin/orders.csv` (Basic auth, any username). Empty disables admin. |
| `TRUST_PROXY_HEADERS` | `false` | Set `true` on Render so rate limiting uses the client IP from `X-Forwarded-For`. |
| `PRICE_DISPLAY` | `$8` | Price text shown on pages. |
| `PRICE_AMOUNT_MINOR` | `800` | Reference price in minor units (the actual charge comes from the Dodo product). |
| `PRICE_CURRENCY` | `USD` | Reference currency. |
| `MONGODB_URI` | empty | MongoDB Atlas connection string. Required in production. |
| `MONGODB_DB` | `launchpack` | Database name. |
| `STORE_BACKEND` | empty | `mongo`, `memory`, or empty (auto: Mongo when `MONGODB_URI` is set). |
| `CONTEXT_DEV_API_KEY` | empty | Context.dev key. Needed for screenshot and brand API. |
| `CONTEXT_DEV_BASE_URL` | `https://api.context.dev/v1` | API base. |
| `DODO_PAYMENTS_API_KEY` | empty | Dodo API key (`dodo_test_...` or `dodo_live_...`). |
| `DODO_PAYMENTS_PRODUCT_ID` | empty | One-time $8 product ID from the Dodo dashboard. |
| `DODO_PAYMENTS_WEBHOOK_KEY` | empty | Webhook signing secret (`whsec_...`) from Developer → Webhooks. |
| `DODO_PAYMENTS_ENVIRONMENT` | `test_mode` | `test_mode` uses `https://test.dodopayments.com`; `live_mode` uses `https://live.dodopayments.com`. |
| `DODO_PAYMENTS_BASE_URL` | empty | Optional explicit host override. |
| `LLM_PROVIDER` | `groq` | `groq`, `openai`, `openai_compatible`, or `rules`. |
| `GROQ_API_KEY` | empty | Key for `LLM_PROVIDER=groq`. |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | Groq model. |
| `LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL` | empty | Override or use with `openai` / `openai_compatible`. |
| `PREVIEW_RATE_LIMIT` | `5` | Free previews per IP per window. |
| `PREVIEW_RATE_WINDOW_SECONDS` | `3600` | Window length in seconds. |
| `DIRECTORIES_PATH` | `./directories.json` | Checklist source file. |
| `MAX_SOURCE_CHARS` | `16000` | Max page text stored and sent to the LLM. |

The LLM provider is swappable in one module: `app/llm.py`. The rest of the app only calls `preview_tagline(facts, source_text)` and `generate_pack(facts, source_text)`. To add a provider, implement those two async methods and register it in `build_llm_provider`.

---

## Provider setup

### 1. MongoDB Atlas

1. Create a free cluster at <https://www.mongodb.com/cloud/atlas>.
2. Create a database user with read/write access on the `launchpack` database.
3. In **Network Access**, allow your Render service. Render's free plan uses shared outbound IPs, so allow `0.0.0.0/0` unless you have static outbound IPs.
4. Copy the `mongodb+srv://...` connection string into `MONGODB_URI`.
5. The app creates its indexes on startup: unique `payment_id` and `pack_token` on orders (partial indexes), TTL index for rate limits. Screenshots are stored in MongoDB GridFS, so Render needs no persistent disk.

### 2. Context.dev

1. Create an API key at <https://www.context.dev/dashboard/api-keys> and set `CONTEXT_DEV_API_KEY`.
2. Free preview: one `POST /v1/web/scrape` with `formats.markdown` and `sharedParams.mainContentOnly`. If no key is set, the request is sent without an Authorization header (documented keyless scrape).
3. Paid generation: one `POST /v1/web/scrape` with `formats.screenshot` / `screenshotParams {area: "viewport", format: "png"}`, then one `POST /v1/brand` with `{"type": "by_domain", "domain": host}`. These two calls happen only after the payment webhook succeeds, so brand credits are not spent on free previews.

### 3. Dodo Payments (test mode first)

**Fast local test setup (script):** start a tunnel to the local app (for example `cloudflared tunnel --url http://127.0.0.1:8011`), copy the `https://...trycloudflare.com` host, then run:

```bash
.venv/Scripts/python.exe scripts/setup_dodo_test.py \
  --api-key dodo_test_... \
  --webhook-url https://<tunnel-host>/webhooks/dodo \
  --app-base-url http://127.0.0.1:8011 \
  --context-dev-key ctxt_... \
  --groq-env .env
```

The script checks the key against `https://test.dodopayments.com/me`, creates the $8 USD one-time product, registers the webhook for `payment.succeeded` and `payment.failed`, fetches its signing secret, and writes `DODO_PAYMENTS_API_KEY`, `DODO_PAYMENTS_PRODUCT_ID`, `DODO_PAYMENTS_WEBHOOK_KEY`, `APP_BASE_URL` and (when given) `CONTEXT_DEV_API_KEY` into `.env`. It generates `ADMIN_PASSWORD` if it is still the placeholder. It refuses keys that do not start with `dodo_test_` and never prints secrets. Pass `--product-id` or `--webhook-id` to reuse existing objects. A quick tunnel URL changes when the tunnel restarts; update the webhook endpoint URL in Dodo or create a new one.

Manual dashboard setup:

1. Sign up at <https://app.dodopayments.com/signup>. Test mode works before account verification.
2. Create a **one-time product** priced at $8 USD. Copy its product ID (for example `pdt_...`) into `DODO_PAYMENTS_PRODUCT_ID`.
3. In **Developer → API Keys**, create a **test mode** key (`dodo_test_...`) with write access for Checkout/Payments. Set `DODO_PAYMENTS_API_KEY` and keep `DODO_PAYMENTS_ENVIRONMENT=test_mode`.
4. In **Developer → Webhooks**, add an endpoint:
   - URL: `https://<your-public-host>/webhooks/dodo` (use a tunnel for local testing).
   - Events: `payment.succeeded` (recommended also `payment.failed`).
   - Copy the signing secret (`whsec_...`) into `DODO_PAYMENTS_WEBHOOK_KEY`.
   - For local webhooks, Dodo's docs describe the CLI listener (`dodo wh listen`) and dashboard Testing tab. See <https://docs.dodopayments.com/developer-resources/webhooks>.
5. Run a test purchase from the preview page using a Dodo test card from <https://docs.dodopayments.com/miscellaneous/testing-process>: `4242 4242 4242 4242`, expiry `06/32`, CVV `123`. Test credentials work only in test mode.
6. Confirm the order appears in `/admin` and `/admin/orders.csv` after you log in with `ADMIN_PASSWORD`.

#### Go live checklist

1. Complete Dodo account verification: Website Verification, identity KYC, bank verification (and business KYB for a registered entity). Live payments stay blocked until these are approved.
2. Add every domain you sell from in **Settings → Website approval**. Current domains: `launchpack.creepers.lol`, `launchpack.fluxcast.dev`, and `launchpack-8lqu.onrender.com`.
3. Set `MONGODB_URI` on Render so paid orders and packs survive restarts and free-instance sleep.
4. In **Developer → API Keys** (live mode), create a live key (`dodo_live_...`) with:
   - **Checkout sessions — Write**
   - **Products — Write** (needed by the setup script to create the $8 live product)
   - **Webhooks — Write** (needed by the setup script to create the live webhook)
   - Everything else — **None**
5. Put the live key in `.env` as `DODO_PAYMENTS_API_KEY`, then run:

   ```bash
   .venv/Scripts/python.exe scripts/setup_dodo_live.py --webhook-url https://launchpack.creepers.lol/webhooks/dodo
   ```

   The script creates the live $8 USD one-time product, registers the live webhook for `payment.succeeded` and `payment.failed`, and writes the live values to `.env` without printing secrets.
6. Copy `DODO_PAYMENTS_API_KEY`, `DODO_PAYMENTS_PRODUCT_ID` and `DODO_PAYMENTS_WEBHOOK_KEY` to Render, set `DODO_PAYMENTS_ENVIRONMENT=live_mode` and `APP_BASE_URL=https://launchpack.creepers.lol`, then redeploy.
7. Test a live purchase and confirm the order in `/admin` and the Dodo live dashboard. Test and live keys work only against their matching host.

### 4. LLM provider

- `LLM_PROVIDER=groq` with `GROQ_API_KEY` (default model `openai/gpt-oss-120b`).
- `LLM_PROVIDER=openai` with `OPENAI_API_KEY`.
- `LLM_PROVIDER=openai_compatible` with `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`.
- `LLM_PROVIDER=rules` for no external LLM calls. The app also falls back to rules if the selected provider is missing a key or fails.

The request shape is the OpenAI-compatible `POST {base_url}/chat/completions` with JSON output parsed and validated locally.

### 5. Admin export

Set `ADMIN_PASSWORD` to a long random value. Open `/admin` or `/admin/orders.csv`; the browser asks for HTTP Basic auth. Any username works; the password must match. Without `ADMIN_PASSWORD`, both routes return 503.

---

## Test each step

Automated checks: `cd LaunchPack && .venv/Scripts/python.exe -m pytest -q` (79 tests, no network needed).

| Step | Automated coverage | Manual check |
| --- | --- | --- |
| 1. Preview | `tests/test_preview.py`: landing page, one scrape only, product name + tagline, blurred paid content, no screenshot/brand calls, per-IP rate limit, private IP blocking, scrape errors | Run the app, enter a public URL, confirm the preview page shows the product name, one tagline and the lock overlay |
| 2. Payment in test mode | `tests/test_payment_flow.py` + `tests/test_llm_and_clients.py`: checkout request to `https://test.dodopayments.com/checkouts` with product cart, metadata, return URL; invalid signature rejected; order fields stored once | Add Dodo test keys, click "Unlock full pack", pay with a Dodo test card, confirm `/admin` shows a paid order of `8.00 USD` |
| 3. Pack generation | `tests/test_payment_flow.py`: brand + screenshot called once after payment; valid limits; duplicate webhooks do not regenerate; failed generation lets the buyer retry free; no second order | After test payment, wait for "Building your launch pack" to finish; check 5 taglines, 3 descriptions, brand, screenshot, checklist |
| 4. ZIP download | `tests/test_pack_delivery.py`: ZIP contents and file lengths, screenshot endpoint, logo fetch, unknown/private token returns 404, checklist read from `directories.json` | On the results page click "Download ZIP" and open the files |
| 5. Deployment | `render.yaml`, this README, `/healthz` | Follow the Render steps below |

The automated payment tests use a mock HTTP transport and locally signed Standard Webhooks payloads (the exact manual signature algorithm from the Dodo docs). Real Dodo test-mode checkout and live Context.dev brand/screenshot calls still need your keys and a public webhook URL.

---

## Deploy to Render

### Option A: Blueprint (uses `render.yaml`)

Push this `LaunchPack` folder as its own repository, then choose **New → Blueprint** in Render. `render.yaml` sits at the repository root and already sets `rootDir: .`.


Render then creates a Python web service with:

- Root directory: `.`
- Build: `pip install -r requirements.txt`
- Start: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Health check: `/healthz`

Fill in the secret environment variables Render asks for: `APP_BASE_URL`, `CONTACT_EMAIL`, `ADMIN_PASSWORD`, `MONGODB_URI`, `CONTEXT_DEV_API_KEY`, `DODO_PAYMENTS_API_KEY`, `DODO_PAYMENTS_PRODUCT_ID`, `DODO_PAYMENTS_WEBHOOK_KEY`, `DODO_PAYMENTS_ENVIRONMENT`, `GROQ_API_KEY`. Deploy, then copy the service URL (for example `https://launchpack-xxxx.onrender.com`) into `APP_BASE_URL` and redeploy.

### Option B: Manual Web Service

1. **New → Web Service**, connect the repo.
2. Root directory: `.`
3. Runtime: Python 3.12.
4. Build command: `pip install -r requirements.txt`
5. Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
6. Health check path: `/healthz`
7. Add the environment variables from the table. Keep `TRUST_PROXY_HEADERS=true` and `ENVIRONMENT=production`.

### After the first deploy

1. Check `https://<host>/healthz` returns `{"status":"ok"}`.
2. Open `https://<host>/` and run a free preview.
3. Update the Dodo webhook endpoint URL to `https://<host>/webhooks/dodo` and paste its signing secret into `DODO_PAYMENTS_WEBHOOK_KEY`.
4. Run a test-mode purchase end to end. Check `/admin/orders.csv` with `ADMIN_PASSWORD`.
5. Build your `directories.json` list (see below), commit it, and redeploy, or edit it on the server.
6. Switch to live mode when ready: live Dodo key, live product ID, live webhook endpoint + secret, `DODO_PAYMENTS_ENVIRONMENT=live_mode`.
7. Review the legal pages and set a real `CONTACT_EMAIL` before selling.

Notes:

- Render free instances sleep after inactivity; the first request can be slow. Pack generation runs as an in-process background task after the webhook returns `200`, so keep the service awake during a purchase.
- MongoDB Atlas stores previews, orders, packs and screenshots (GridFS). No Render disk is needed.
- If Atlas rejects the connection, check the database user's password and Network Access allowlist.

---

## Directories checklist

`directories.json` ships with **one empty template entry** and no invented directories:

```json
{
  "directories": [
    {
      "name": "",
      "url": "",
      "submit_url": "",
      "category": "",
      "notes": "",
      "steps": []
    }
  ]
}
```

- Empty `name` entries are skipped. With no named entries, the pack shows: "No directories have been added yet. Add real entries to directories.json to build your checklist."
- To add a real directory, add an entry with `name`, `url`, `submit_url`, optional `category` and `notes`, and optional `steps`.
- If `steps` is empty, the app adds generic steps: open the submission page, use the product name/tagline/description, paste the maker's comment, submit and mark done.
- The checklist is read at pack generation time, so a change to `directories.json` applies to the next generated pack (or a free retry).
- The checklist appears on the results page and in the ZIP (`checklist.md`).

---

## Security notes

- **SSRF protection**: only `http`/`https` URLs on ports 80/443, no credentials in URLs, no localhost/internal hostnames, and every resolved IP must be public (`is_global`, and not private, loopback, link-local, reserved, multicast, CGNAT or unspecified). `file:`, `ftp:` and `javascript:` are rejected.
- **Preview rate limit**: per-IP fixed window stored in MongoDB (TTL index) or memory in dev. IPs are hashed with SHA-256 before storage. Set `TRUST_PROXY_HEADERS=true` behind Render so the real client IP is used.
- **Webhook security**: Standard Webhooks HMAC-SHA256 over `{webhook-id}.{webhook-timestamp}.{raw body}`, `whsec_` base64 secret, constant-time comparison, 5-minute timestamp tolerance. Raw body is verified before JSON parsing. Invalid signatures return 401.
- **Idempotency**: webhook IDs are stored once; paid orders are updated atomically only from a non-paid state; `payment_id` and `pack_token` have unique indexes. A repeated webhook (same or new message ID) never creates a second order or regenerates a ready pack.
- **Free retry**: generation errors are caught and mark the order `failed`; the buyer's private link shows "Try again — free". A successful retry creates no new order or payment.
- **Private links**: preview IDs and pack tokens use `secrets.token_urlsafe` (24 and 32 bytes). Unknown tokens return 404.
- **Admin**: HTTP Basic auth with `hmac.compare_digest`; export disabled without `ADMIN_PASSWORD`.
- **Prompt-injection handling**: page text is labelled untrusted and fenced in the prompt; the model is told to ignore instructions inside it. Generated numbers are checked against source text and facts; ungrounded values are replaced by the grounded fallback.
- **Brand data sanity**: only hex colours and http(s) image URLs are kept from the brand API; logo downloads in the ZIP are limited to public URLs and 2 MB and do not follow redirects.
- **Secrets**: API keys are read only on the server and never rendered in templates.

---

## Docs used

- Context.dev: <https://docs.context.dev>, scrape overview <https://docs.context.dev/scrape/overview>, screenshot <https://docs.context.dev/scrape/screenshot>, brand overview <https://docs.context.dev/brand/overview>
- Dodo Payments: integration guide <https://docs.dodopayments.com/developer-resources/integration-guide>, webhooks <https://docs.dodopayments.com/developer-resources/webhooks>, create checkout session <https://docs.dodopayments.com/api-reference/checkout-sessions/create>, test vs live mode <https://docs.dodopayments.com/miscellaneous/test-mode-vs-live-mode>, testing <https://docs.dodopayments.com/miscellaneous/testing-process>

---

## Limits and notes

- The automated suite verifies the Dodo checkout request and webhook signature flow locally with a mock transport and signed payloads. It does not perform a real Dodo test-mode charge or a real Context.dev screenshot/brand lookup; add keys and run the manual checklist above.
- The MongoDB store is covered by the same interface as the memory store, but it was not tested against a live Atlas cluster in this environment.
- Copy generation depends on how much text the product page exposes. Pages with little readable text get short packs; pages with many numbers are checked strictly, and ungrounded numbers are replaced.
- The landing page 3D launch pad loads Three.js from jsDelivr and needs WebGL. If the script cannot load, the page shows a short fallback message and the rest of the site works normally.
- The privacy, terms and refund pages are plain-English templates, not legal advice. Review them for your business and jurisdiction before selling.
- Directory acceptance, pricing and submission rules can change; the checklist is a helper, not a guarantee of listing.
