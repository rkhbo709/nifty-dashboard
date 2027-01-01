# Nifty Dashboard

Phone-accessible dashboard for Nifty 50 advance/decline, market breadth, and PCR,
sourced from your Zerodha Kite Connect account, with a dry-run-by-default order
bot. See `.claude/plans` history or ask for the original design doc if you want
the full architecture writeup — this file is just the operational how-to.

## One-time setup

1. **GCP project**: create one (or reuse one) with billing enabled, and install/auth
   the `gcloud` CLI: `gcloud auth login` then `gcloud config set project YOUR_PROJECT_ID`.
2. **Enable APIs**: `gcloud services enable run.googleapis.com firestore.googleapis.com secretmanager.googleapis.com`
3. **Create the Firestore database** (Native mode, once per project):
   `gcloud firestore databases create --location=asia-south1`
4. **Kite Connect app**: create one at https://developers.kite.trade/apps if you
   don't already have one. Note the API key and secret. You'll set the redirect
   URL after the first deploy (see below), since it needs the Cloud Run URL.
5. **Create secrets**: `GCP_PROJECT_ID=your-project ./deploy/create_secrets.sh`
   (prompts for the Kite API secret, your chosen dashboard password, and a
   session secret — generate the latter with
   `python -c "import secrets; print(secrets.token_hex(32))"`).

## Verify the Nifty 50 list before going live

`app/config.py` hardcodes the current NIFTY50_SYMBOLS list — Kite has no
index-constituent API. NSE reconstitutes the index periodically. Cross-check
this list against the latest index circular at niftyindices.com before relying
on the breadth numbers, and update the list here if it's drifted.

## First deploy

```
GCP_PROJECT_ID=your-project KITE_API_KEY=your_kite_api_key \
  KITE_REDIRECT_URL=https://placeholder/kite/callback \
  ./deploy/cloudrun_deploy.sh
```

This prints a `*.run.app` service URL. Then:

1. Re-run with `KITE_REDIRECT_URL=https://<that-url>/kite/callback`.
2. In the Kite Connect developer console, set the app's redirect URL to the
   same value.

From then on, redeploy anytime with the same command (URL stays stable).

## Twilio WhatsApp Notifications (Optional)

Get real-time WhatsApp alerts for:
- Order placed (trade fired)
- Stop Loss hit
- Target reached

See `TWILIO_WHATSAPP_SETUP.md` for complete setup instructions. Requires:
1. Free Twilio account (https://www.twilio.com/try-twilio)
2. WhatsApp Sandbox activation
3. Environment variables in `.env`:
   ```env
   TWILIO_ACCOUNT_SID=your_sid
   TWILIO_AUTH_TOKEN=your_token
   TWILIO_WHATSAPP_FROM=whatsapp:+14155238886
   USER_WHATSAPP_TO=whatsapp:+919560333547
   ```

Test notifications with: `curl -X POST http://localhost:8000/api/notifications/test`

## Daily use

- Open the service URL on your phone, enter the dashboard password.
- If the header shows "Login with Zerodha", tap it and log in — Kite Connect
  access tokens expire daily, so this is a genuine once-a-day step, not a bug.
- Breadth and PCR refresh automatically every ~15s once logged in.
- The order bot starts in **dry run** (simulated orders, nothing sent to
  Zerodha). Flip to live trading only from the banner button on the Orders
  card, and only when you mean it — it requires a confirmation dialog and
  every order still requires the separate preview → confirm step, but there is
  no other safety net once live mode is on.
- Order sanity limits (`MAX_ORDER_QTY`, `MAX_ORDER_VALUE_INR` in `config.py`,
  overridable via env vars of the same name) reject oversized orders before
  they're even previewed - tune these to your own risk tolerance.
- WhatsApp alerts (if configured) notify you of trades and position closes in
  real-time.

## Local development

```
python -m venv .venv && source .venv/Scripts/activate   # or .venv/bin/activate on macOS/Linux
pip install -r requirements-dev.txt
cp .env.example .env   # fill in real values
gcloud auth application-default login   # so local Firestore calls succeed
export $(cat .env | xargs)              # or use a tool like direnv
uvicorn app.main:app --reload --port 8080
```

Without `gcloud auth application-default login`, any endpoint touching
Firestore (`/auth/status`, `/api/settings/dry-run`, order placement) will 500
locally — breadth/PCR still respond (with empty data) since they degrade to
an empty cache rather than erroring.

Run tests with `pytest` — they don't need real credentials or GCP access
(fixtures + mocks cover breadth/PCR math and the order safety gate).

## Cost

Cloud Run (`min-instances=0, max-instances=1`) + Firestore at single-user
volume both stay within their always-free tiers in practice — expect well
under $2/month, mostly occasional cold-start compute. Trade-off: an idle
phone visit after a while sees a few seconds of cold-start latency.
